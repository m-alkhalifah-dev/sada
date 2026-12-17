import pytest

import config
import remote
import store

BAD = "..%5C..%5Csettings"


def test_anonymous(anon):
    assert anon.get("/api/settings").status_code == 401
    r = anon.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"].endswith("/login")
    assert anon.get("/api/version").status_code == 200


def test_guest_forbidden(guest):
    assert guest.put("/api/settings", json={}).status_code == 403
    assert guest.get("/api/remote").status_code == 403
    assert guest.get("/api/library").status_code == 403
    assert guest.get("/api/voices/x/ref").status_code == 403
    assert guest.delete("/api/memory/x").status_code == 403
    assert guest.get("/api/personas").status_code == 200


def test_owner_remote(owner):
    r = owner.get("/api/remote")
    assert r.status_code == 200 and r.json()["admin_key"]


def test_key_sets_cookie(anon):
    key = remote.cfg()["admin_key"]
    r = anon.get("/login", params={"key": key})
    assert r.status_code == 200
    assert remote.COOKIE in r.headers.get("set-cookie", "")


def test_local_is_admin(local):
    assert local.get("/api/remote").status_code == 200


def test_guest_cookie_revoked(guest, owner):
    assert guest.get("/api/personas").status_code == 200
    assert owner.post("/api/remote", json={"guests": False}).status_code == 200
    assert guest.get("/api/personas").status_code == 401
    assert owner.get("/api/personas").status_code == 200


def test_traversal_personas_scenes(guest, owner):
    before = config.SETTINGS_FILE.read_text(encoding="utf-8")
    r = guest.put(f"/api/personas/{BAD}", json={"name": "x"})
    assert r.status_code == 400 and r.json() == {"error": "bad id"}
    r = guest.put("/api/scenes/..%5Csettings", json={"name": "x"})
    assert r.status_code == 400 and r.json() == {"error": "bad id"}
    r = owner.delete("/api/personas/..%5Cx")
    assert r.status_code == 400 and r.json() == {"error": "bad id"}
    assert config.SETTINGS_FILE.read_text(encoding="utf-8") == before
    assert list(config.PERSONAS_DIR.iterdir()) == []
    assert list(store.SCENES_DIR.iterdir()) == []


def test_store_rejects_bad_ids():
    with pytest.raises(store.BadId):
        store.save_persona({"id": "..\\..\\settings"})
    for bad in ("", "a/b", "a.b", "a\\b", "x" * 97, None, 5):
        with pytest.raises(store.BadId):
            store.safe_id(bad)
    assert store.get_cloned("..\\x") is None
    assert store.get_scene("..\\x") is None
    assert len(store._slug("a" * 200)) <= 64


def test_persona_create(guest):
    r = guest.post("/api/personas", json={"name_en": "Test Bot", "name": "x"})
    assert r.status_code == 200 and r.json()["id"] == "test-bot"
    assert (config.PERSONAS_DIR / "test-bot.json").exists()


def _login(client, pin, xff=None):
    return client.post("/api/login", json={"pin": pin}, headers={"x-forwarded-for": xff} if xff else {})


def test_login_per_ip_limit(anon):
    for _ in range(8):
        assert _login(anon, "nope").status_code == 401
    assert _login(anon, "nope").status_code == 429
    assert _login(anon, remote.cfg()["admin_key"]).status_code == 429


def test_login_xff_rotation_does_not_reset(local):
    for i in range(8):
        assert _login(local, "nope", f"{i}.{i}.{i}.{i}, 100.64.0.5").status_code == 401
    assert _login(local, "nope", "9.9.9.9, 100.64.0.5").status_code == 429


def test_login_xff_ignored_from_remote_peer(anon):
    for i in range(8):
        assert _login(anon, "nope", f"{i}.{i}.{i}.{i}").status_code == 401
    assert _login(anon, "nope", "9.9.9.9").status_code == 429


def test_login_success(anon):
    r = _login(anon, remote.cfg()["guest_pin"])
    assert r.status_code == 200 and r.json() == {"role": "guest"}
    r = _login(anon, remote.cfg()["admin_key"])
    assert r.json() == {"role": "admin"}


def test_global_lock(local):
    for i in range(50):
        assert _login(local, "nope", f"10.0.{i // 250}.{i % 250}").status_code in (401, 429)
    r = _login(local, remote.cfg()["guest_pin"], "10.9.9.9")
    assert r.status_code == 429
    r = _login(local, remote.cfg()["admin_key"], "10.9.9.8")
    assert r.status_code == 200 and r.json() == {"role": "admin"}
