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
        self.cfg = None
        self.backend_req = None
        self.extra = None
        self.restarts = 0
        self.on_event = None      # callback(str) for user-visible notices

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
                lp = LOGS / f"llama-{self.name}.log"
                if lp.exists():   # keep the previous run (crash diagnostics)
                    try:
                        lp.replace(lp.with_suffix(".prev.log"))
                    except Exception:
                        pass
                log = open(lp, "w", encoding="utf-8", errors="ignore")
                log.write("CMD: " + " ".join(args) + "\n")
                log.flush()
                flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
                self.status = "starting"
                self.cfg, self.backend_req, self.extra = cfg, backend, extra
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


    async def watchdog(self):
        """Restart llama-server if it dies (e.g. a GGML_ASSERT) so voice keeps working."""
        while True:
            await asyncio.sleep(3)
            if self.status != "ready" or self.cfg is None or self.backend_used == "external":
                continue
            if self.running():
                continue
            self.restarts += 1
            print(f"llama-server ({self.name}) exited (code {self.proc.returncode if self.proc else '?'}); restarting")
            self.status = "starting"
            if self.on_event:
                self.on_event("restarting")
            self.proc = None
            ok = await self.start(self.cfg, self.backend_req, extra=self.extra)
            if self.on_event:
                self.on_event("ready" if ok else "error")


def brain_extra_args(cfg):
    # -kvu: one KV pool shared by all slots, so every slot can use the whole context
    # (without it -c 16384 -np 4 left only 4096 tokens per conversation and llama-server aborted when a chat grew)
    a = ["--reasoning", "off", "--metrics", "--slots", "-c", str(max(int(cfg.get("ctx", 32768)), 8192)),
         "-np", str(cfg.get("parallel", 4)), "-kvu",
         # LFM3 mixes short-conv layers with 256-token sliding-window attention. With the default cache the
         # prompt could never be reused, so every reply re-read the whole persona + history. --swa-full keeps
         # the full attention cache and -cms 64 lets llama.cpp checkpoint the conv state -> only new tokens
         # are processed (measured: 499 -> 4 prompt tokens for a repeated prefix).
         # --no-cache-idle-slots: with a unified KV pool llama.cpp otherwise wipes idle slots whenever another
         # request (STT, TTS, choices) starts, which threw the conversation's cache away every turn.
         "--swa-full", "-cms", "64", "--no-cache-idle-slots", "--media-path", str(UPLOADS) + os.sep]
    fd = ffmpeg_dir()
    if fd:
        a += ["--video-ffmpeg-dir", str(fd)]
    return a


brain = LlamaInstance("omni")
cloner = LlamaInstance("qwen3tts")
