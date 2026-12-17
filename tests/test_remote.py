import pytest

import remote
from remote import LoginGuard

LOOP = "127.0.0.1"


def test_is_local():
    assert remote.is_local({"host": "localhost:7860"}, "127.0.0.1")
    assert remote.is_local({"host": "127.0.0.1:7860"}, "::1")
    for extra in ({"x-forwarded-for": "1.2.3.4"}, {"x-forwarded-host": "a"}, {"x-forwarded-proto": "https"},
                  {"forwarded": "for=1.2.3.4"}, {"tailscale-user-login": "a@b"}):
        assert not remote.is_local({"host": "localhost", **extra}, LOOP)
    assert not remote.is_local({"host": "localhost"}, "100.64.0.9")
    assert not remote.is_local({"host": "sada.ts.net"}, LOOP)


def role(cookie=None, key=None, host="100.64.0.9"):
    return remote.role_of({"host": "x.ts.net"}, {remote.COOKIE: cookie} if cookie else {}, host, key)


def test_role_of_cookies():
    assert role() is None
    assert role("admin.deadbeef") is None
    assert role("guest." + "0" * 32) is None
    admin = remote.cookie_for("admin")
    guest = remote.cookie_for("guest")
    assert role(admin) == "admin"
    assert role(guest) == "guest"
    # signature of one role must not work for the other
    assert role("admin." + guest.split(".")[1]) is None
    assert role("guest." + admin.split(".")[1]) is None


def test_guest_cookie_revoked_when_guests_disabled():
    guest = remote.cookie_for("guest")
    admin = remote.cookie_for("admin")
    s = remote.load_settings()
    s["remote"]["guests"] = False
    remote.save_settings(s)
    assert role(guest) is None
    assert role(admin) == "admin"


def test_query_key():
    r = remote.cfg()
    assert role(key=r["admin_key"]) == "admin"
    assert role(key="nope") is None
    assert role(key=r["guest_pin"]) is None


def test_login():
    r = remote.cfg()
    assert remote.login(r["admin_key"]) == "admin"
    assert remote.login(r["guest_pin"]) == "guest"
    assert remote.login("000000x") is None
    assert remote.login("") is None
    assert remote.login(r["guest_pin"], allow_guest=False) is None
    assert remote.login(r["admin_key"], allow_guest=False) == "admin"
    s = remote.load_settings()
    s["remote"]["guests"] = False
    remote.save_settings(s)
    assert remote.login(r["guest_pin"]) is None
    assert remote.login(r["admin_key"]) == "admin"


@pytest.mark.parametrize("method,path", [(m, p if p.endswith("/") is False else p + "x") for m, p in remote.ADMIN_ONLY])
def test_guest_blocked_on_admin_only(method, path):
    method = "GET" if method == "*" else method
    assert not remote.allowed("guest", method, path)
    assert remote.allowed("admin", method, path)


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/voices"), ("GET", "/api/personas"), ("POST", "/api/personas"), ("GET", "/api/settings"),
    ("GET", "/api/whoami"), ("PUT", "/api/personas/x"),
])
def test_guest_allowed_on_open_routes(method, path):
    assert remote.allowed("guest", method, path)


def test_voice_ref_and_library_are_admin_only():
    assert not remote.allowed("guest", "GET", "/api/voices/abc/ref")
    assert not remote.allowed("guest", "GET", "/api/library")


def test_regenerate_invalidates_cookies():
    old = remote.cookie_for("admin")
    old_guest = remote.cookie_for("guest")
    remote.regenerate()
    assert role(old) is None
    assert role(old_guest) is None
    assert role(remote.cookie_for("admin")) == "admin"


# ---------------------------------------------------------------- LoginGuard
class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def test_client_ip_rightmost_from_loopback():
    h = {"x-forwarded-for": "6.6.6.6, 7.7.7.7 , 100.64.0.5"}
    assert LoginGuard.client_ip(h, "127.0.0.1") == "100.64.0.5"
    assert LoginGuard.client_ip(h, "::1") == "100.64.0.5"
    assert LoginGuard.client_ip({}, "127.0.0.1") == "127.0.0.1"


def test_client_ip_ignores_xff_from_other_peers():
    assert LoginGuard.client_ip({"x-forwarded-for": "1.2.3.4"}, "203.0.113.7") == "203.0.113.7"


def test_per_ip_limit_and_expiry():
    clk = Clock()
    g = LoginGuard(now=clk)
    for _ in range(g.PER_IP_MAX):
        assert not g.blocked("a")
        g.fail("a")
    assert g.blocked("a")
    assert not g.blocked("b")
    clk.t += g.WINDOW - 1
    assert g.blocked("a")
    clk.t += 2
    assert not g.blocked("a")
    g.fail("a")
    assert not g.blocked("a")


def test_ok_clears_ip():
    g = LoginGuard(now=Clock())
    for _ in range(g.PER_IP_MAX):
        g.fail("a")
    g.ok("a")
    assert not g.blocked("a")


def test_global_lock_blocks_guest_not_admin():
    clk = Clock()
    g = LoginGuard(now=clk)
    for i in range(g.GLOBAL_MAX):
        assert not g.guest_locked()
        g.fail(f"ip{i}")
    assert g.guest_locked()
    r = remote.cfg()
    assert remote.login(r["guest_pin"], allow_guest=not g.guest_locked()) is None
    assert remote.login(r["admin_key"], allow_guest=not g.guest_locked()) == "admin"
    clk.t += g.WINDOW + 1
    assert not g.guest_locked()


def test_memory_bound():
    clk = Clock()
    g = LoginGuard(now=clk)
    g.MAX_TRACKED = 50
    for i in range(200):
        clk.t += 0.001
        g.fail(f"ip{i}")
    assert len(g.ips) <= 50
    assert "ip199" in g.ips and "ip0" not in g.ips
    clk.t += g.WINDOW + 1
    for i in range(60):
        g.fail(f"new{i}")
    assert len(g.ips) <= 50
    assert not any(k.startswith("ip") for k in g.ips)
