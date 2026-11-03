"""Chatterbox Multilingual worker (runs inside packs/chatterbox/.venv)."""
import io
import json
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import torch

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9941
DEV = "cuda" if torch.cuda.is_available() else "cpu"
print("device:", DEV, flush=True)

_orig_load = torch.load


def _load(*a, **k):  # checkpoints saved on CUDA must load on CPU/ROCm too
    k.setdefault("map_location", torch.device(DEV))
    return _orig_load(*a, **k)


torch.load = _load

from chatterbox.mtl_tts import ChatterboxMultilingualTTS  # noqa: E402

MODEL = ChatterboxMultilingualTTS.from_pretrained(device=DEV)
LOCK = threading.Lock()
print("ready", flush=True)


def to_wav(x, sr):
    x = np.clip(np.asarray(x, dtype=np.float32).reshape(-1), -1, 1)
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((x * 32767).astype(np.int16).tobytes())
    return b.getvalue()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            o = body.get("opts") or {}
            lang = (body.get("lang") or "en").split("-")[0]
            kw = dict(language_id=lang, exaggeration=float(o.get("exaggeration", 0.5)),
                      cfg_weight=float(o.get("cfg_weight", 0.5)), temperature=float(o.get("temperature", 0.8)))
            if body.get("ref"):
                kw["audio_prompt_path"] = body["ref"]
            with LOCK, torch.inference_mode():
                wav = MODEL.generate(body["text"], **kw)
            data = to_wav(wav.squeeze(0).cpu().numpy(), MODEL.sr)
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            msg = str(e).encode()
            self.send_response(500)
            self.end_headers()
            self.wfile.write(msg)


ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
