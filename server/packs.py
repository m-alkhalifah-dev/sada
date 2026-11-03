"""Optional heavy engines (PyTorch). Each lives in its own venv under packs/<id>/ and runs a tiny HTTP worker,
so its pinned dependencies never break the main app."""
import asyncio
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

from config import BIN, IS_WIN, LOGS, PACKS, ROOT

WORKERS = ROOT / "server" / "pack_workers"

CPU_INDEX = "https://download.pytorch.org/whl/cpu"
ROCM_WIN_INDEX = "https://rocm.nightlies.amd.com/v2/gfx120X-all/"   # AMD TheRock wheels for RX 9000 (RDNA4)

PACKS_DEF = {
    "chatterbox": {
        "port": 9941,
        "label": "Chatterbox Multilingual",
        "pip": ["chatterbox-tts"],
        "size": "~4 GB",
    },
    "silma": {
        "port": 9942,
        "label": "SILMA TTS",
        "pip": ["silma-tts"],
        "size": "~3 GB",
    },
}

_installing: dict[str, asyncio.Task] = {}
_procs: dict[str, subprocess.Popen] = {}
_locks: dict[str, asyncio.Lock] = {}


def uv_exe():
    for p in (BIN / "uv" / ("uv.exe" if IS_WIN else "uv"),):
        if p.exists():
            return str(p)
    return shutil.which("uv")


def venv_python(pid):
    d = PACKS / pid / ".venv"
    return d / ("Scripts/python.exe" if IS_WIN else "bin/python")


def status(pid):
    d = PACKS / pid
    inst = (d / ".installed").exists()
    t = _installing.get(pid)
    running = bool(t and not t.done())
    note = ""
    if running:
        note = "installing… (see log)"
    elif not inst:
        note = f"not installed ({PACKS_DEF[pid]['size']}) — install from Engines menu"
        if (d / ".failed").exists():
            note = "install failed — see log, you can retry"
    else:
        gpu = (d / ".gpu").exists()
        note = "installed (GPU)" if gpu else "installed (CPU)"
    return {"installed": inst, "installing": running, "note": note}


def log_tail(pid, n=60):
    f = LOGS / f"pack-{pid}.log"
    if not f.exists():
        return ""
    return "\n".join(f.read_text(encoding="utf-8", errors="ignore").splitlines()[-n:])


async def _run(cmd, log):
    """Run a command in a thread (works with any asyncio loop on Windows)."""
    log.write("\n$ " + " ".join(map(str, cmd)) + "\n")
    log.flush()
    flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
    def go():
        return subprocess.run(list(map(str, cmd)), stdout=log, stderr=subprocess.STDOUT, creationflags=flags).returncode
    rc = await asyncio.to_thread(go)
    log.write(f"[exit {rc}]\n")
    log.flush()
    return rc


async def _install(pid, gpu):
    d = PACKS / pid
    d.mkdir(parents=True, exist_ok=True)
    for m in (".installed", ".failed", ".gpu"):
        (d / m).unlink(missing_ok=True)
    uv = uv_exe()
    with open(LOGS / f"pack-{pid}.log", "w", encoding="utf-8", errors="ignore") as log:
        if not uv:
            log.write("uv not found — run setup again\n")
            (d / ".failed").touch()
            return
        py = venv_python(pid)
        ok = True
        if not py.exists():
            ok = await _run([uv, "venv", d / ".venv", "--python", "3.12"], log) == 0
        if ok:
            ok = await _run([uv, "pip", "install", "--python", py, *PACKS_DEF[pid]["pip"],
                             "--extra-index-url", CPU_INDEX, "--index-strategy", "unsafe-best-match"], log) == 0
        if ok and gpu and IS_WIN:
            log.write("\n== trying AMD ROCm GPU torch (TheRock nightly) ==\n")
            g = await _run([uv, "pip", "install", "--python", py, "--pre", "--reinstall-package", "torch",
                            "--reinstall-package", "torchaudio", "torch", "torchaudio",
                            "--index-url", ROCM_WIN_INDEX], log)
            if g == 0:
                chk = await _run([py, "-c", "import torch;assert torch.cuda.is_available();print(torch.cuda.get_device_name(0))"], log)
                if chk == 0:
                    (d / ".gpu").touch()
                else:
                    log.write("GPU torch not usable, reverting to CPU torch\n")
                    await _run([uv, "pip", "install", "--python", py, *PACKS_DEF[pid]["pip"], "--reinstall-package",
                                "torch", "--reinstall-package", "torchaudio", "--extra-index-url", CPU_INDEX,
                                "--index-strategy", "unsafe-best-match"], log)
        if ok:
            ok = await _run([py, "-c", "print('import check');" + _IMPORT_CHECK[pid]], log) == 0
        (d / (".installed" if ok else ".failed")).touch()
        log.write("\nDONE\n" if ok else "\nFAILED\n")


_IMPORT_CHECK = {
    "chatterbox": "from chatterbox.mtl_tts import ChatterboxMultilingualTTS",
    "silma": "from silma_tts.api import SilmaTTS",
}


def install(pid, gpu=True):
    if pid not in PACKS_DEF:
        raise KeyError(pid)
    t = _installing.get(pid)
    if t and not t.done():
        return False
    stop(pid)
    _installing[pid] = asyncio.create_task(_install(pid, gpu))
    return True


def stop(pid):
    p = _procs.pop(pid, None)
    if p and p.poll() is None:
        p.terminate()


def stop_all():
    for pid in list(_procs):
        stop(pid)


async def _ensure_worker(pid):
    lock = _locks.setdefault(pid, asyncio.Lock())
    async with lock:
        port = PACKS_DEF[pid]["port"]
        base = f"http://127.0.0.1:{port}"
        p = _procs.get(pid)
        if p and p.poll() is None:
            return base
        if not status(pid)["installed"]:
            raise RuntimeError(f"{PACKS_DEF[pid]['label']} is not installed — install it from the Engines menu")
        py = venv_python(pid)
        log = open(LOGS / f"worker-{pid}.log", "a", encoding="utf-8", errors="ignore")
        flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
        _procs[pid] = subprocess.Popen([str(py), str(WORKERS / f"{pid}_worker.py"), str(port)], stdout=log,
                                       stderr=subprocess.STDOUT, creationflags=flags, cwd=str(PACKS / pid))
        t0 = time.time()
        async with httpx.AsyncClient(timeout=2) as c:
            while time.time() - t0 < 900:     # first run downloads weights
                await asyncio.sleep(1.5)
                if _procs[pid].poll() is not None:
                    raise RuntimeError(f"{pid} worker crashed — see logs/worker-{pid}.log")
                try:
                    if (await c.get(base + "/health")).status_code == 200:
                        return base
                except Exception:
                    pass
        raise RuntimeError(f"{pid} worker did not start in time")


async def call(pid, path, body):
    base = await _ensure_worker(pid)
    async with httpx.AsyncClient(timeout=600) as c:
        r = await c.post(base + path, json=body)
        if r.status_code != 200:
            raise RuntimeError(r.text[:300])
        return r.content
