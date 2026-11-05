"""LLM providers (OpenAI-compatible streaming) + speech-to-text engines."""
import asyncio
import base64
import json
import mimetypes
from pathlib import Path

import httpx

from audio_utils import pcm16_to_wav
from config import UPLOADS, provider

HTTP = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5))
LANG_NAMES = {"ar": "Arabic", "en": "English", "fr": "French", "de": "German", "es": "Spanish", "tr": "Turkish",
              "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "it": "Italian", "pt": "Portuguese", "ru": "Russian",
              "hi": "Hindi"}


def _hdr(p):
    h = {"Content-Type": "application/json"}
    if p.get("api_key"):
        h["Authorization"] = f"Bearer {p['api_key']}"
    return h


async def list_models(p):
    try:
        r = await HTTP.get(p["base_url"].rstrip("/") + "/models", headers=_hdr(p), timeout=4)
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", [])]
    except Exception:
        return []


def attachment_parts(atts, p):
    """Turn uploaded files into OpenAI content parts for the given provider."""
    parts, notes = [], []
    is_lfm3 = p["type"] == "lfm3"
    for a in atts or []:
        f = UPLOADS / a["file"]
        if not f.exists():
            continue
        kind = a.get("kind")
        mime = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if kind == "image":
            if is_lfm3:
                parts.append({"type": "image_url", "image_url": {"url": f"file://{f.name}"}})
            elif p.get("vision"):
                b = base64.b64encode(f.read_bytes()).decode()
                parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b}"}})
            else:
                notes.append(f"[user attached image {a.get('name')}, but this model cannot see images]")
        elif kind == "video":
            if is_lfm3:
                parts.append({"type": "input_video", "input_video": {"url": f"file://{f.name}"}})
            else:
                notes.append(f"[user attached video {a.get('name')}, but this model cannot watch video]")
        elif kind == "audio":
            if is_lfm3:
                fmt = f.suffix.lstrip(".").lower()
                b = base64.b64encode(f.read_bytes()).decode()
                parts.append({"type": "input_audio", "input_audio": {"data": b, "format": fmt}})
            else:
                notes.append(f"[user attached audio file {a.get('name')}]")
    return parts, notes


async def stream_chat(p, messages, temperature=0.7, max_tokens=600, model=None, stats=None, stop=None, slot=None):
    """Yield text deltas. Fills `stats` with llama.cpp timings / usage when the server reports them."""
    body = {"messages": messages, "stream": True, "temperature": temperature, "max_tokens": max_tokens,
            "stream_options": {"include_usage": True}}
    if stop:
        body["stop"] = stop
    if p["type"] == "lfm3":
        body["chat_template_kwargs"] = {"enable_thinking": False}
        body["cache_prompt"] = True
        body["repeat_penalty"] = 1.08
        if slot is not None:
            body["id_slot"] = int(slot)   # one KV slot per character keeps each persona's prefix cached
    m = model or p.get("model")
    if m:
        body["model"] = m
    elif p["type"] != "lfm3":
        ms = await list_models(p)
        if ms:
            body["model"] = ms[0]
    if stats is not None:
        stats["model"] = body.get("model") or p.get("name")
    url = p["base_url"].rstrip("/") + "/chat/completions"
    async with HTTP.stream("POST", url, json=body, headers=_hdr(p)) as r:
        if r.status_code != 200:
            txt = (await r.aread()).decode(errors="ignore")[:400]
            raise RuntimeError(f"{p['name']}: HTTP {r.status_code} {txt}")
        in_think = False
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                j = json.loads(data)
            except Exception:
                continue
            if stats is not None:
                if j.get("timings"):
                    stats["timings"] = j["timings"]
                if j.get("usage"):
                    stats["usage"] = j["usage"]
            ch = (j.get("choices") or [{}])[0].get("delta") or {}
            t = ch.get("content") or ""
            if not t:
                continue
            if "<think>" in t:
                in_think = True
                t = t.split("<think>")[0]
            if in_think:
                if "</think>" in t:
                    in_think = False
                    t = t.split("</think>", 1)[1]
                else:
                    continue
            if t:
                yield t


def aux_slot(s):
    """Side jobs (STT, choices, memory) share the last llama slot so they never evict a conversation's
    cached prompt (llama.cpp picks slots by LRU when prompts contain audio)."""
    return max(int(s.get("llama", {}).get("parallel", 4)) - 1, 0)


def chat_slot(s, key):
    n = max(int(s.get("llama", {}).get("parallel", 4)) - 1, 1)
    return sum(map(ord, key or "")) % n


async def chat_json(p, messages, schema, max_tokens=500, temperature=0.4, slot=None):
    """One-shot structured call (llama.cpp json_schema grammar; plain JSON prompt for other servers)."""
    body = {"messages": messages, "temperature": temperature, "max_tokens": max_tokens,
            "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}}
    if p["type"] == "lfm3":
        body["chat_template_kwargs"] = {"enable_thinking": False}
        if slot is not None:
            body["id_slot"] = int(slot)
    elif p.get("model"):
        body["model"] = p["model"]
    r = await HTTP.post(p["base_url"].rstrip("/") + "/chat/completions", json=body, headers=_hdr(p), timeout=120)
    r.raise_for_status()
    txt = r.json()["choices"][0]["message"].get("content") or "{}"
    txt = txt[txt.find("{"): txt.rfind("}") + 1] or "{}"
    return json.loads(txt)


# ------------------------------------------------------------------ speech to text
_whisper = None
_whisper_lock = asyncio.Lock()


async def transcribe(s, pcm16_16k: bytes, lang_hint="auto"):
    eng = s["stt"]["engine"]
    if eng == "whisper":
        try:
            return await _whisper_stt(s, pcm16_16k, lang_hint)
        except Exception as e:
            print("whisper failed, falling back to lfm3:", e)
    return await _lfm3_stt(s, pcm16_16k, lang_hint)


async def _lfm3_stt(s, pcm, lang_hint):
    p = provider(s, "lfm3-local")
    wav = base64.b64encode(pcm16_to_wav(pcm, 16000)).decode()
    sysmsg = f"Perform ASR in {LANG_NAMES[lang_hint]}." if lang_hint in LANG_NAMES else "Perform ASR."
    body = {"messages": [{"role": "system", "content": sysmsg},
                         {"role": "user", "content": [{"type": "input_audio",
                                                       "input_audio": {"data": wav, "format": "wav"}}]}],
            "temperature": 0, "max_tokens": 300, "chat_template_kwargs": {"enable_thinking": False},
            "id_slot": aux_slot(s)}
    r = await HTTP.post(p["base_url"].rstrip("/") + "/chat/completions", json=body)
    r.raise_for_status()
    return (r.json()["choices"][0]["message"].get("content") or "").strip()


async def _whisper_stt(s, pcm, lang_hint):
    global _whisper
    import numpy as np
    async with _whisper_lock:
        if _whisper is None:
            from faster_whisper import WhisperModel
            from config import MODELS
            _whisper = await asyncio.to_thread(WhisperModel, s["stt"].get("whisper_model", "large-v3-turbo"),
                                               device=s["stt"].get("whisper_device", "cpu"), compute_type="int8",
                                               download_root=str(MODELS / "whisper"))
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768

    def run():
        segs, _ = _whisper.transcribe(x, language=None if lang_hint in ("auto", "", None) else lang_hint,
                                      beam_size=1, vad_filter=False)
        return " ".join(sg.text.strip() for sg in segs).strip()
    return await asyncio.to_thread(run)
