"""Starts / stops llama-server instances (LFM3-Omni brain + optional Qwen3-TTS cloner)."""
import asyncio
import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx

from config import BIN, IS_WIN, LOGS, MODELS, UPLOADS

EXE = "llama-server.exe" if IS_WIN else "llama-server"


def find_server(backend: str) -> Path | None:
    env = os.environ.get("SADA_LLAMA_BIN")
    if env and Path(env).exists():
        return Path(env)
    for b in (backend, "vulkan", "cpu"):
        p = BIN / "llama" / b / EXE
        if p.exists():
            return p
        # zip may contain a sub folder
        hits = list((BIN / "llama" / b).glob(f"**/{EXE}")) if (BIN / "llama" / b).exists() else []
        if hits:
            return hits[0]
    w = shutil.which("llama-server")
    return Path(w) if w else None


def ffmpeg_dir() -> Path | None:
    for p in [BIN / "ffmpeg" / "bin", BIN / "ffmpeg"]:
        if (p / ("ffmpeg.exe" if IS_WIN else "ffmpeg")).exists():
            return p
    hits = list((BIN / "ffmpeg").glob("**/ffmpeg.exe" if IS_WIN else "**/ffmpeg")) if (BIN / "ffmpeg").exists() else []
    if hits:
        return hits[0].parent
    w = shutil.which("ffmpeg")
    return Path(w).parent if w else None


class LlamaInstance:
    def __init__(self, name: str):
        self.name = name
        self.proc: subprocess.Popen | None = None
        self.port = None
        self.status = "stopped"  # stopped | starting | ready | error
        self.error = ""
        self.backend_used = ""
        self._lock = asyncio.Lock()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    async def healthy(self) -> bool:
        if not self.port:
            return False
        try:
            async with httpx.AsyncClient(timeout=2) as c:
                r = await c.get(self.base + "/health")
                return r.status_code == 200 and "ok" in r.text
        except Exception:
            return False

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(8)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None
        self.status = "stopped"

    async def start(self, cfg: dict, backend: str, extra=None, timeout=240):
        async with self._lock:
            if self.running() and await self.healthy():
                self.status = "ready"
                return True
            self.port = cfg["port"]
            # someone (a previous run) may already be serving on that port
            if await self.healthy():
                self.status = "ready"
                self.backend_used = "external"
                return True
            model = MODELS / cfg["model"]
            if not model.exists():
                self.status, self.error = "error", f"model missing: {model}"
                return False
            order = [backend] + (["cpu"] if backend != "cpu" else [])
            for b in order:
                exe = find_server(b)
                if not exe:
                    self.status, self.error = "error", "llama-server binary not found (run setup)"
                    return False
                args = [str(exe), "-m", str(model), "--port", str(self.port), "--host", "127.0.0.1"]
                mm = cfg.get("mmproj")
                if mm and (MODELS / mm).exists():
                    args += ["--mmproj", str(MODELS / mm)]
                if b != "cpu":
                    args += ["-ngl", str(cfg.get("ngl", 99))]
                else:
                    args += ["-ngl", "0"]
                args += list(extra or []) + list(cfg.get("extra_args", []))
                log = open(LOGS / f"llama-{self.name}.log", "w", encoding="utf-8", errors="ignore")
                log.write("CMD: " + " ".join(args) + "\n")
                log.flush()
                flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
                self.status = "starting"
                self.proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, creationflags=flags,
                                             cwd=str(exe.parent))
                t0 = time.time()
                while time.time() - t0 < timeout:
                    await asyncio.sleep(1)
                    if self.proc.poll() is not None:
                        break
                    if await self.healthy():
                        self.status, self.error, self.backend_used = "ready", "", b
                        return True
                self.stop()
                self.error = f"llama-server ({b}) failed to start, see logs/llama-{self.name}.log"
            self.status = "error"
            return False


def brain_extra_args(cfg):
    a = ["--reasoning", "off", "--metrics", "--slots", "-c", str(cfg.get("ctx", 16384)), "-np", str(cfg.get("parallel", 4)),
         "--media-path", str(UPLOADS) + os.sep]
    fd = ffmpeg_dir()
    if fd:
        a += ["--video-ffmpeg-dir", str(fd)]
    return a


brain = LlamaInstance("omni")
cloner = LlamaInstance("qwen3tts")
