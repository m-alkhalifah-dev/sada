"""System / model usage for developer mode: llama.cpp /metrics + /slots, RAM, GPU (Windows perf counters)."""
import asyncio
import re
import subprocess
import threading
import time

import httpx

from config import IS_WIN

_gpu = {"ts": 0}
_started = False


def _gpu_loop():
    """Windows exposes GPU usage through perf counters (works for AMD/Intel/NVIDIA, no vendor SDK)."""
    q = ['\\GPU Adapter Memory(*)\\Dedicated Usage', '\\GPU Adapter Memory(*)\\Shared Usage',
         '\\GPU Engine(*engtype_3D)\\Utilization Percentage', '\\GPU Engine(*engtype_Compute)\\Utilization Percentage']
    ps = ("$c = Get-Counter -Counter @('" + "','".join(q) + "') -ErrorAction SilentlyContinue; "
          "$c.CounterSamples | ForEach-Object { $_.Path + '|' + $_.CookedValue }")
    flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
    while True:
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                                 timeout=20, creationflags=flags).stdout
            ded = sha = g3d = comp = 0.0
            for line in out.splitlines():
                if "|" not in line:
                    continue
                path, v = line.rsplit("|", 1)
                try:
                    v = float(v.replace(",", "."))
                except ValueError:
                    continue
                pl = path.lower()
                if "dedicated usage" in pl:
                    ded = max(ded, v)
                elif "shared usage" in pl:
                    sha = max(sha, v)
                elif "engtype_3d" in pl:
                    g3d += v
                elif "engtype_compute" in pl:
                    comp += v
            _gpu.update({"vram_used_gb": round(ded / 2**30, 2), "shared_gb": round(sha / 2**30, 2),
                         "gpu_3d_pct": round(min(100, g3d), 1), "gpu_compute_pct": round(min(100, comp), 1),
                         "ts": time.time()})
        except Exception as e:
            _gpu["error"] = str(e)[:120]
        time.sleep(3)


def start():
    global _started
    if IS_WIN and not _started:
        _started = True
        threading.Thread(target=_gpu_loop, daemon=True).start()


def _parse_metrics(txt):
    out = {}
    for line in txt.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        m = re.match(r"llamacpp:([a-z_]+)\s+([0-9.eE+-]+)", line)
        if m:
            out[m.group(1)] = float(m.group(2))
    return out


async def collect(brain_base):
    res = {"gpu": dict(_gpu), "time": time.time()}
    try:
        import psutil
        vm = psutil.virtual_memory()
        res["ram"] = {"used_gb": round((vm.total - vm.available) / 2**30, 1), "total_gb": round(vm.total / 2**30, 1),
                      "pct": vm.percent}
        res["cpu_pct"] = psutil.cpu_percent(interval=None)
    except Exception:
        pass
    try:
        async with httpx.AsyncClient(timeout=2) as c:
            r1, r2 = await asyncio.gather(c.get(brain_base + "/metrics"), c.get(brain_base + "/slots"),
                                          return_exceptions=True)
            if not isinstance(r1, Exception) and r1.status_code == 200:
                res["llama"] = _parse_metrics(r1.text)
            if not isinstance(r2, Exception) and r2.status_code == 200:
                sl = r2.json()
                res["slots"] = [{"id": x.get("id"), "busy": x.get("is_processing"), "n_ctx": x.get("n_ctx"),
                                 "tokens": x.get("n_prompt_tokens") or 0} for x in sl]
    except Exception:
        pass
    return res
