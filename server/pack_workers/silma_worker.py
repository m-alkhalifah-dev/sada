"""SILMA TTS worker (runs inside packs/silma/.venv). Experimental."""
import io
import json
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9942

from silma_tts.api import SilmaTTS  # noqa: E402
import silma_tts  # noqa: E402

TTS = SilmaTTS()
LOCK = threading.Lock()
PKG = Path(silma_tts.__file__).parent
DEFAULT_REFS = {
    "ar": (PKG / "infer/ref_audio_samples/ar.ref.24k.wav",
           "ويدقق النظر في القرآن الكريم وسائر الكتب السماوية ويتبع مسالك الرسل العظام عليهم الصلاة والسلام."),
}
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
            ref, ref_text = body.get("ref"), body.get("ref_text") or None
            if not ref:
                cand = DEFAULT_REFS["ar"]
                if cand[0].exists():
                    ref, ref_text = str(cand[0]), cand[1]
            speed = 1.0 + float((body.get("opts") or {}).get("rate", 0)) / 100.0
            with LOCK:
                wav, sr, _ = TTS.infer(ref_file=ref, ref_text=ref_text, gen_text=body["text"], seed=None, speed=speed)
            data = to_wav(wav, sr)
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(str(e).encode())


ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
