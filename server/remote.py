"""Remote access: Tailscale serve (your devices) / funnel (public internet) + admin & guest keys."""
import asyncio
import hashlib
import hmac
import json
import re
import secrets
import shutil
import subprocess
from pathlib import Path

from config import IS_WIN, load_settings, save_settings

ADMIN_ONLY = [
    ("PUT", "/api/settings"), ("*", "/api/brain/"), ("*", "/api/packs/"), ("*", "/api/engines/"),
    ("POST", "/api/shutdown"), ("*", "/api/remote"), ("POST", "/api/avatars"), ("POST", "/api/voices/clone"),
    ("PATCH", "/api/voices/"), ("DELETE", "/api/voices/"), ("DELETE", "/api/personas/"), ("DELETE", "/api/scenes/"),
    ("DELETE", "/api/memory/"), ("GET", "/api/sysstats"),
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
            return "guest" if role == "guest" and not r.get("guests", True) else role
    return None


def login(pin: str):
    r = cfg()
    pin = (pin or "").strip()
    if pin and hmac.compare_digest(pin, r["admin_key"]):
        return "admin"
    if r.get("guests", True) and pin and hmac.compare_digest(pin, r["guest_pin"]):
        return "guest"
    return None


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
