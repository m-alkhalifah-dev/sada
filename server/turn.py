"""Semantic end-of-turn detection with Pipecat Smart Turn v3.2 (ONNX, ~11 MB, CPU ~20-60 ms).
Silence alone cuts people off when they pause mid-sentence ("اممم... ابي اقول"), so after the
browser VAD reports a pause we ask Smart Turn whether the sentence sounds finished.
Model: soniqo/Smart-Turn-v3.2-ONNX (re-export of pipecat-ai/smart-turn-v3 with the
Whisper front-end inside the graph, BSD-2-Clause)."""
import asyncio
import threading

import numpy as np

from config import MODELS

FILE = "smart-turn-v3.2-int8.onnx"
URL = "https://huggingface.co/soniqo/Smart-Turn-v3.2-ONNX/resolve/main/" + FILE
WINDOW = 16000 * 8

_sess = None
_state = "idle"      # idle | loading | ready | missing
_lock = threading.Lock()


def _load():
    global _sess, _state
    with _lock:
        if _sess is not None or _state == "missing":
            return _sess
        path = MODELS / FILE
        if not path.exists():
            return None
        try:
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.intra_op_num_threads = 2
            so.inter_op_num_threads = 1
            so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            _sess = ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])
            _sess.run(["probability"], {"audio": np.zeros((1, WINDOW), np.float32)})   # warm up
            _state = "ready"
        except Exception as e:
            print("smart-turn unavailable:", e)
            _state = "missing"
        return _sess


async def ensure():
    """Download the model once (background) and load it."""
    global _state
    path = MODELS / FILE
    if not path.exists():
        _state = "loading"
        try:
            from tts_engines import download_file
            await download_file(URL, path)
        except Exception as e:
            print("smart-turn download failed:", e)
            _state = "missing"
            return False
    _state = "idle"
    return await asyncio.to_thread(_load) is not None


def available():
    return _sess is not None


def _prob(pcm16: bytes) -> float:
    x = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
    w = np.zeros(WINDOW, dtype=np.float32)
    tail = x[-WINDOW:]
    w[WINDOW - len(tail):] = tail          # left padding: the latest audio sits at the end
    return float(_sess.run(["probability"], {"audio": w[None, :]})[0][0, 0])


async def complete_probability(pcm16: bytes):
    """Probability (0-1) that the speaker finished their turn, or None when the model isn't available."""
    if _sess is None:
        return None
    try:
        return await asyncio.to_thread(_prob, pcm16)
    except Exception as e:
        print("smart-turn failed:", e)
        return None
