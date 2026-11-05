"""Paths and persistent settings for SADA."""
APP_VERSION = "2.2"
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(os.environ.get("SADA_ROOT", Path(__file__).resolve().parent.parent))
WEB = ROOT / "web"
DATA = ROOT / "data"
PERSONAS_DIR = DATA / "personas"
VOICES_DIR = DATA / "voices"
UPLOADS = DATA / "uploads"
LOGS = ROOT / "logs"
BIN = ROOT / "bin"
PACKS = ROOT / "packs"
MODELS = Path(os.environ.get("SADA_MODELS", ROOT / "models"))
IS_WIN = sys.platform.startswith("win")

for d in (DATA, PERSONAS_DIR, VOICES_DIR, UPLOADS, LOGS, MODELS, PACKS):
    d.mkdir(parents=True, exist_ok=True)

SETTINGS_FILE = DATA / "settings.json"

DEFAULT_SETTINGS = {
    "ui_lang": "ar",
    "app_port": 7860,
    "llama": {
        "backend": "vulkan",          # vulkan | cpu (folder under bin/)
        "port": 9931,
        "ngl": 99,
        "ctx": 32768,
        "parallel": 4,
        "model": "LFM3-Omni-2B-Q8_0.gguf",
        "mmproj": "mmproj-LFM3-Omni-2B-Q8_0.gguf",
        "extra_args": [],
    },
    "clone_llama": {                 # Qwen3-TTS (voice cloning on GPU, started on demand)
        "port": 9932,
        "ngl": 99,
        "model": "Qwen3-TTS-12Hz-1.7B-Base-Q8_0.gguf",
        "mmproj": "mmproj-Qwen3-TTS-12Hz-1.7B-Base-Q8_0.gguf",
    },
    "stt": {"engine": "lfm3", "whisper_model": "large-v3-turbo", "whisper_device": "cpu"},
    "providers": [
        {"id": "lfm3-local", "name": "LFM3-Omni 2B (local)", "type": "lfm3",
         "base_url": "http://127.0.0.1:9931/v1", "model": "", "api_key": "", "vision": True},
        {"id": "ollama", "name": "Ollama", "type": "openai",
         "base_url": "http://127.0.0.1:11434/v1", "model": "", "api_key": "", "vision": False},
        {"id": "lmstudio", "name": "LM Studio", "type": "openai",
         "base_url": "http://127.0.0.1:1234/v1", "model": "", "api_key": "", "vision": False},
        {"id": "custom", "name": "Custom OpenAI-compatible", "type": "openai",
         "base_url": "http://127.0.0.1:8080/v1", "model": "", "api_key": "", "vision": False},
    ],
    "keys": {"elevenlabs": "", "openai_tts_base": "", "openai_tts_key": "", "openai_tts_model": "tts-1"},
    "audio": {"interrupt": True, "vad_threshold": 0.5, "silence_ms": 450, "subtitles": True,
              "sfx": True, "hands_free": True,
              "smart_turn": True,        # Pipecat Smart Turn v3: semantic end-of-turn (waits if you paused mid-sentence)
              "turn_wait_ms": 1800,      # max extra wait when the sentence sounds unfinished
              "barge_ms": 450},          # how long you must talk over the character to interrupt it
    "ui": {"dev": False, "choices": True, "quality": "high", "hologram_all": False},
    "last_persona": "sara",
    "_v": 2,
}

_lock = threading.Lock()


def _merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            out[k] = _merge(base[k], v)
        else:
            out[k] = v
    return out


def load_settings():
    with _lock:
        if SETTINGS_FILE.exists():
            try:
                user = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            except Exception:
                user = {}
        else:
            user = {}
        s = _merge(DEFAULT_SETTINGS, user)
        # migrations from older settings files
        if int(s["llama"].get("ctx", 0)) < 32768:
            s["llama"]["ctx"] = 32768
        if user.get("_v", 0) < 2:
            s["audio"]["silence_ms"] = min(int(s["audio"].get("silence_ms", 450)), 450)
            s["_v"] = 2
        # make sure built-in providers always exist
        ids = {p["id"] for p in s["providers"]}
        for p in DEFAULT_SETTINGS["providers"]:
            if p["id"] not in ids:
                s["providers"].append(p)
        return s


def save_settings(s):
    with _lock:
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(SETTINGS_FILE)


def provider(s, pid):
    for p in s["providers"]:
        if p["id"] == pid:
            return p
    return s["providers"][0]
