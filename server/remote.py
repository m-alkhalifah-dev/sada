"""Remote access: Tailscale serve (your devices) / funnel (public internet) + admin & guest keys."""
import asyncio
import hashlib
import hmac
import json
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path

from config import IS_WIN, load_settings, save_settings

ADMIN_ONLY = [
    ("PUT", "/api/settings"), ("*", "/api/brain/"), ("*", "/api/packs/"), ("*", "/api/engines/"),
    ("POST", "/api/shutdown"), ("*", "/api/remote"), ("POST", "/api/avatars"), ("POST", "/api/voices/clone"),
    ("PATCH", "/api/voices/"), ("DELETE", "/api/voices/"), ("DELETE", "/api/personas/"), ("DELETE", "/api/scenes/"),
    ("DELETE", "/api/memory/"), ("GET", "/api/sysstats"),
    ("GET", "/api/voices/"), ("GET", "/api/library"),
    ("POST", "/api/personas"), ("PUT", "/api/personas/"), ("POST", "/api/scenes"), ("PUT", "/api/scenes/"),
]
COOKIE = "sada_auth"


def cfg():
    s = load_settings()
    r = s.get("remote") or {}
    changed = False
    if not r.get("secret"):
        r["secret"] = secrets.token_hex(16); changed = True
    if not r.get("admin_key"):
        r["admin_key"] = secrets.token_urlsafe(18); changed = True
    if not r.get("guest_pin"):
        r["guest_pin"] = f"{secrets.randbelow(10**6):06d}"; changed = True
    r.setdefault("mode", "tailnet")        # off | tailnet | public
    r.setdefault("guests", True)
    if changed:
        s["remote"] = r
        save_settings(s)
    return r


def regenerate():
    s = load_settings()
    r = s.get("remote") or {}
    r.update(secret=secrets.token_hex(16), admin_key=secrets.token_urlsafe(18), guest_pin=f"{secrets.randbelow(10**6):06d}")
    s["remote"] = r
    save_settings(s)
    return r


def _sign(role, r):
    return role + "." + hmac.new(r["secret"].encode(), role.encode(), hashlib.sha256).hexdigest()[:32]


def cookie_for(role):
    return _sign(role, cfg())


def is_local(headers: dict, client_host: str) -> bool:
    """Direct browser on this PC. Anything coming through the Tailscale proxy carries X-Forwarded-* headers."""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        return False
    if any(k in headers for k in ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "tailscale-user-login",
                                  "forwarded")):
        return False
    host = headers.get("host", "").split(":")[0]
    return host in ("127.0.0.1", "localhost", "[::1]")


def role_of(headers: dict, cookies: dict, client_host: str, query_key: str | None = None):
    if is_local(headers, client_host):
        return "admin"
    r = cfg()
    if query_key:
        if hmac.compare_digest(query_key, r["admin_key"]):
            return "admin"
    c = cookies.get(COOKIE, "")
    for role in ("admin", "guest"):
        if c and hmac.compare_digest(c, _sign(role, r)):
            if role == "guest" and not r.get("guests", True):
                return None   # guests switched off: old guest cookies stop working
            return role
    return None


def login(pin: str, allow_guest: bool = True):
    r = cfg()
    pin = (pin or "").strip()
    if pin and hmac.compare_digest(pin, r["admin_key"]):
        return "admin"
    if allow_guest and r.get("guests", True) and pin and hmac.compare_digest(pin, r["guest_pin"]):
        return "guest"
    return None


class LoginGuard:
    """Failed-login throttle. A 6-digit PIN has 10^6 values; 50 failures per 15 min caps an attacker at ~4,800
    guesses/day. The admin key (~144 random bits) is not guessable, so it is never locked out globally."""
    PER_IP_MAX = 8
    GLOBAL_MAX = 50
    WINDOW = 900
    MAX_TRACKED = 10_000

    def __init__(self, now=time.monotonic):
        self.now = now
        self.reset()

    def reset(self):
        self.ips: dict = {}      # ip -> [failures, window start]
        self.glob = [0, 0.0]

    @staticmethod
    def client_ip(headers: dict, client_host: str) -> str:
        """Only the proxy on this PC (Tailscale) is trusted; its entry is the RIGHTMOST one in X-Forwarded-For."""
        xff = headers.get("x-forwarded-for")
        if client_host in ("127.0.0.1", "::1", "localhost") and xff:
            return xff.split(",")[-1].strip() or client_host
        return client_host

    def _live(self, e):
        return e and self.now() - e[1] < self.WINDOW

    def blocked(self, ip) -> bool:
        e = self.ips.get(ip)
        return bool(self._live(e) and e[0] >= self.PER_IP_MAX)

    def guest_locked(self) -> bool:
        return bool(self._live(self.glob) and self.glob[0] >= self.GLOBAL_MAX)

    def fail(self, ip):
        t = self.now()
        e = self.ips.get(ip)
        if not self._live(e):
            e = self.ips[ip] = [0, t]
        e[0] += 1
        if not self._live(self.glob):
            self.glob = [0, t]
        self.glob[0] += 1
        if len(self.ips) > self.MAX_TRACKED:
            for k in [k for k, v in self.ips.items() if not self._live(v)]:
                del self.ips[k]
            while len(self.ips) > self.MAX_TRACKED:
                del self.ips[min(self.ips, key=lambda k: self.ips[k][1])]

    def ok(self, ip):
        self.ips.pop(ip, None)


guard = LoginGuard()


def allowed(role, method, path):
    if role == "admin":
        return True
    for m, p in ADMIN_ONLY:
        if (m == "*" or m == method) and path.startswith(p):
            return False
    return True


# ------------------------------------------------------------------ tailscale
def ts_exe():
    for p in (shutil.which("tailscale"), r"C:\Program Files\Tailscale\tailscale.exe",
              r"C:\Program Files (x86)\Tailscale\tailscale.exe"):
        if p and Path(p).exists():
            return p
    return None


async def _ts(*args, timeout=25):
    exe = ts_exe()
    if not exe:
        return 127, "tailscale not installed"
    flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0

    def run():
        try:
            p = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout, creationflags=flags)
            return p.returncode, (p.stdout + p.stderr).strip()
        except subprocess.TimeoutExpired as e:
            out = ((e.stdout or b"") + (e.stderr or b"")) if isinstance(e.stdout, bytes) else (e.stdout or "") + (e.stderr or "")
            return 124, out.decode(errors="ignore") if isinstance(out, bytes) else out
    return await asyncio.to_thread(run)


async def status():
    r = cfg()
    out = {"installed": bool(ts_exe()), "mode": r["mode"], "guests": r.get("guests", True)}
    if not out["installed"]:
        return out
    rc, txt = await _ts("status", "--json", timeout=8)
    try:
        j = json.loads(txt)
        dns = j["Self"]["DNSName"].rstrip(".")
        out.update(dns=dns, url=f"https://{dns}", online=j.get("BackendState") == "Running",
                   ip=(j["Self"].get("TailscaleIPs") or [""])[0])
    except Exception:
        out["error"] = txt[:200]
    rc, st = await _ts("serve", "status", timeout=8)
    out["serve_status"] = st[:400]
    return out


async def apply(mode, port=7860):
    """off | tailnet (only your Tailscale devices) | public (anyone with the link, via Funnel)."""
    target = f"http://127.0.0.1:{port}"
    logs = []
    if mode in ("off", "tailnet", "public"):
        for a in (("funnel", "--https=443", "off"), ("serve", "--https=443", "off")):
            rc, t = await _ts(*a, timeout=12)
            logs.append(t)
    rc = 0
    if mode == "tailnet":
        rc, t = await _ts("serve", "--bg", "--https=443", target)
        logs.append(t)
    elif mode == "public":
        rc, t = await _ts("funnel", "--bg", "--https=443", target)
        logs.append(t)
    s = load_settings()
    s.setdefault("remote", {})["mode"] = mode
    save_settings(s)
    txt = "\n".join(x for x in logs if x)
    link = re.search(r"https://login\.tailscale\.com/\S+", txt)
    return {"ok": rc == 0 and not link, "rc": rc, "log": txt[-1200:], "action_link": link.group(0) if link else None}
