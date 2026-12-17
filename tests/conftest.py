import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
TMP_ROOT = Path(tempfile.mkdtemp(prefix="sada-test-"))
os.environ["SADA_ROOT"] = str(TMP_ROOT)
(TMP_ROOT / "web").mkdir()
for name in ("index.html", "login.html"):
    (TMP_ROOT / "web" / name).write_text("<!doctype html><title>t</title>", encoding="utf-8")
(TMP_ROOT / "server").mkdir()
shutil.copytree(REPO / "server" / "presets", TMP_ROOT / "server" / "presets")
sys.path.insert(0, str(REPO / "server"))

from fastapi.testclient import TestClient  # noqa: E402

import app as sada_app  # noqa: E402
import config  # noqa: E402
import remote  # noqa: E402

REMOTE_URL = "https://sada.example.ts.net"


def _clear(d: Path):
    if d.exists():
        for p in d.iterdir():
            shutil.rmtree(p) if p.is_dir() else p.unlink()


@pytest.fixture(autouse=True)
def clean_state():
    if config.SETTINGS_FILE.exists():
        config.SETTINGS_FILE.unlink()
    for sub in ("personas", "scenes", "voices", "memory"):
        _clear(config.DATA / sub)
    remote.guard.reset()
    sada_app.LOGIN_FAIL_DELAY = 0
    yield


def _remote(cookie=None):
    # peer is not loopback, so remote.is_local is false; https so Secure cookies are sent
    c = TestClient(sada_app.app, base_url=REMOTE_URL, client=("100.64.0.9", 50000))
    if cookie:
        c.cookies.set(remote.COOKIE, cookie)
    return c


@pytest.fixture
def anon():
    return _remote()


@pytest.fixture
def guest():
    return _remote(remote.cookie_for("guest"))


@pytest.fixture
def owner():
    return _remote(remote.cookie_for("admin"))


@pytest.fixture
def local():
    return TestClient(sada_app.app, base_url="http://localhost", client=("127.0.0.1", 50000))
