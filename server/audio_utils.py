import io
import re
import struct
import wave

import numpy as np


def pcm16_to_wav(pcm: bytes, rate: int) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return b.getvalue()


def float_to_wav(x: np.ndarray, rate: int) -> bytes:
    x = np.clip(np.asarray(x, dtype=np.float32).reshape(-1), -1, 1)
    return pcm16_to_wav((x * 32767).astype(np.int16).tobytes(), rate)


def wav_to_pcm16(data: bytes, rate: int) -> np.ndarray:
    """Decode a PCM wav (8/16/32-bit or float) into mono int16 at `rate`."""
    try:
        import soundfile as sf
        x, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
        x = x.mean(axis=1)
    except Exception:
        with wave.open(io.BytesIO(data)) as w:
            sr = w.getframerate()
            n = w.getnchannels()
            x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
            x = x.reshape(-1, n).mean(axis=1)
    if sr != rate and len(x):
        n = int(round(len(x) * rate / sr))
        x = np.interp(np.arange(n) * sr / rate, np.arange(len(x)), x)
    return (np.clip(x, -1, 1) * 32767).astype(np.int16)


# ---------- text helpers for streaming TTS ----------

_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")
_MD = re.compile(r"(\*\*|__|`{1,3}|^#+\s*|^\s*[-*•]\s+|\[(.*?)\]\((.*?)\))", re.M)
_TAGS = re.compile(r"<[^>]{1,40}>")


_ACT = re.compile(r"\*[^*]{0,120}\*")


def clean_for_speech(t: str) -> str:
    t = _ACT.sub(" ", t).replace("*", " ")
    t = _TAGS.sub(" ", t)
    t = _MD.sub(lambda m: m.group(2) or " ", t)
    t = _EMOJI.sub("", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


_END = re.compile(r"([.!?؟。…]+[\"')\]]?\s+|\n+|[:؛;]\s+)")


class SentenceChunker:
    """Feed streamed tokens, get speakable chunks as soon as a sentence closes.
    First chunk is released early (short clause) to cut time-to-first-audio."""

    def __init__(self, first_min=18, min_len=40, max_len=220):
        self.buf = ""
        self.first = True
        self.first_min, self.min_len, self.max_len = first_min, min_len, max_len

    def feed(self, s: str):
        self.buf += s
        out = []
        while True:
            lim = self.first_min if self.first else self.min_len
            cut = None
            for m in _END.finditer(self.buf):
                if m.end() >= lim and self.buf[:m.end()].count("*") % 2 == 0:
                    cut = m.end()
                    break
            if cut is None and self.first and len(self.buf) > 60:
                i = max(self.buf.rfind("،", 0, 120), self.buf.rfind(",", 0, 120))
                if i > 15:
                    cut = i + 1
            if cut is None and len(self.buf) > self.max_len:
                i = self.buf.rfind(" ", 0, self.max_len)
                cut = i if i > 20 else self.max_len
            if cut is None:
                break
            piece, self.buf = self.buf[:cut], self.buf[cut:]
            piece = clean_for_speech(piece)
            if piece and re.search(r"\w", piece):
                out.append(piece)
                self.first = False
        return out

    def flush(self):
        piece = clean_for_speech(self.buf)
        self.buf = ""
        return [piece] if piece and re.search(r"\w", piece) else []


def detect_lang(text: str, default="en") -> str:
    ar = len(re.findall(r"[؀-ۿ]", text))
    la = len(re.findall(r"[A-Za-z]", text))
    if ar == 0 and la == 0:
        return default
    return "ar" if ar >= la * 0.5 else "en"
