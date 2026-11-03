"""Text-to-speech engines. Every engine: status(), voices(), synth(text, voice, lang, opts) -> (bytes, mime)."""
import asyncio
import base64
import io
import json
import time
import wave
from pathlib import Path

import httpx

import packs
import store
from audio_utils import float_to_wav
from config import DATA, MODELS
from llama_manager import brain, cloner

HTTP = httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5))


async def download_file(url, dst: Path, tries=6):
    """Resumable download (Range) with retries."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    last = None
    for _ in range(tries):
        have = tmp.stat().st_size if tmp.exists() else 0
        hdr = {"Range": f"bytes={have}-"} if have else {}
        try:
            async with HTTP.stream("GET", url, headers=hdr, follow_redirects=True,
                                   timeout=httpx.Timeout(60, connect=15)) as r:
                if r.status_code == 416:
                    break
                r.raise_for_status()
                mode = "ab" if have and r.status_code == 206 else "wb"
                with open(tmp, mode) as fh:
                    async for chunk in r.aiter_bytes(1 << 20):
                        fh.write(chunk)
            break
        except Exception as e:
            last = e
            await asyncio.sleep(2)
    else:
        raise RuntimeError(f"download failed: {url}: {last!r}")
    tmp.replace(dst)

LFM3_LANGS = {"ar": "Arabic", "en": "American English", "en-gb": "British English", "da": "Danish", "de": "German",
              "el": "Greek", "es": "Spanish", "fi": "Finnish", "fr": "French", "he": "Hebrew", "it": "Italian",
              "ja": "Japanese", "ko": "Korean", "nl": "Dutch", "pl": "Polish", "pt": "Portuguese", "sv": "Swedish",
              "tr": "Turkish", "zh": "Chinese"}


class Engine:
    id = ""
    label = ""
    label_ar = ""
    kind = "local"          # local | cloud | pack | clone
    clone = False
    langs = ["ar", "en"]
    note = ""

    async def status(self, s):
        return {"available": True, "note": ""}

    async def voices(self, s):
        return []

    async def synth(self, text, voice, lang, opts, s):
        raise NotImplementedError

    def info(self):
        return {"id": self.id, "label": self.label, "label_ar": self.label_ar, "kind": self.kind,
                "clone": self.clone, "langs": self.langs, "note": self.note}


# --------------------------------------------------------------------------- LFM3 (native model voice)
class LFM3(Engine):
    id, label, label_ar = "lfm3", "LFM3-Omni voice", "صوت LFM3 الأصلي"
    langs = list(LFM3_LANGS)
    note = "Built into the model. Male / female, 19 languages incl. Arabic. GPU."

    async def status(self, s):
        ok = await brain.healthy()
        return {"available": ok, "note": "" if ok else "model server not running"}

    async def voices(self, s):
        out = []
        for g, n in (("female", "Female / أنثى"), ("male", "Male / ذكر")):
            out.append({"id": g, "name": n, "lang": "*", "gender": g})
        return out

    async def synth(self, text, voice, lang, opts, s):
        body = {"input": text, "lang": lang or "en", "voice": voice if voice in ("male", "female") else "female"}
        if opts.get("seed") is not None:
            body["seed"] = opts["seed"]
        r = await HTTP.post(brain.base + "/tts", json=body)
        r.raise_for_status()
        return r.content, "audio/wav"


class LFM3Native(LFM3):
    """Speech-to-speech: the model answers directly with its own voice (lowest latency)."""
    id, label, label_ar = "lfm3-native", "LFM3 speech-to-speech (fastest)", "LFM3 كلام-لكلام (الأسرع)"
    note = "Model listens and talks back directly. Voice is the model's default voice."

    async def voices(self, s):
        return [{"id": "default", "name": "Model voice / صوت الموديل", "lang": "*", "gender": "female"}]

    async def synth(self, text, voice, lang, opts, s):
        return await LFM3.synth(self, text, "female", lang, opts, s)


# --------------------------------------------------------------------------- Microsoft Edge neural voices
class Edge(Engine):
    id, label, label_ar = "edge", "Microsoft Edge Neural (online, free)", "أصوات مايكروسوفت (أونلاين مجاني)"
    kind = "cloud"
    langs = ["*"]
    note = "400+ natural voices, every Arabic dialect (Saudi, Kuwaiti, Emirati, Egyptian…). Needs internet."
    _cache = None
    CACHE = DATA / "edge_voices.json"
    FALLBACK = [
        ("ar-SA-HamedNeural", "Male"), ("ar-SA-ZariyahNeural", "Female"), ("ar-KW-FahedNeural", "Male"),
        ("ar-KW-NouraNeural", "Female"), ("ar-AE-HamdanNeural", "Male"), ("ar-AE-FatimaNeural", "Female"),
        ("ar-QA-MoazNeural", "Male"), ("ar-QA-AmalNeural", "Female"), ("ar-BH-AliNeural", "Male"),
        ("ar-OM-AbdullahNeural", "Male"), ("ar-EG-ShakirNeural", "Male"), ("ar-EG-SalmaNeural", "Female"),
        ("ar-JO-TaimNeural", "Male"), ("ar-LB-RamiNeural", "Male"), ("ar-SY-LaithNeural", "Male"),
        ("en-US-AndrewMultilingualNeural", "Male"), ("en-US-AvaMultilingualNeural", "Female"),
        ("en-US-BrianMultilingualNeural", "Male"), ("en-US-EmmaMultilingualNeural", "Female"),
        ("en-US-GuyNeural", "Male"), ("en-US-AriaNeural", "Female"), ("en-US-JennyNeural", "Female"),
        ("en-US-ChristopherNeural", "Male"), ("en-US-EricNeural", "Male"), ("en-US-MichelleNeural", "Female"),
        ("en-GB-RyanNeural", "Male"), ("en-GB-SoniaNeural", "Female"), ("en-GB-ThomasNeural", "Male"),
        ("en-AU-WilliamNeural", "Male"), ("en-AU-NatashaNeural", "Female"), ("en-IN-PrabhatNeural", "Male"),
        ("fr-FR-RemyMultilingualNeural", "Male"), ("de-DE-FlorianMultilingualNeural", "Male"),
    ]

    async def voices(self, s):
        if self._cache:
            return self._cache
        raw = None
        try:
            import edge_tts
            raw = await asyncio.wait_for(edge_tts.list_voices(), 8)
            self.CACHE.write_text(json.dumps(raw), encoding="utf-8")
        except Exception:
            if self.CACHE.exists():
                raw = json.loads(self.CACHE.read_text(encoding="utf-8"))
        if raw:
            out = [{"id": v["ShortName"], "name": v["ShortName"].split("-", 2)[-1].replace("Neural", ""),
                    "lang": v["Locale"], "gender": v["Gender"].lower(),
                    "tags": ", ".join(v.get("VoiceTag", {}).get("VoicePersonalities", []))} for v in raw]
        else:
            out = [{"id": n, "name": n.split("-", 2)[-1].replace("Neural", ""), "lang": "-".join(n.split("-")[:2]),
                    "gender": g.lower()} for n, g in self.FALLBACK]
        # Arabic & English first
        out.sort(key=lambda v: (0 if v["lang"].startswith("ar-SA") else 1 if v["lang"].startswith("ar") else
                                2 if v["lang"].startswith("en") else 3, v["lang"], v["name"]))
        self._cache = out
        return out

    async def synth(self, text, voice, lang, opts, s):
        import edge_tts
        voice = voice or ("ar-SA-HamedNeural" if lang == "ar" else "en-US-AndrewMultilingualNeural")
        rate = int(opts.get("rate", 0))
        pitch = int(opts.get("pitch", 0))
        c = edge_tts.Communicate(text, voice, rate=f"{rate:+d}%", pitch=f"{pitch:+d}Hz")
        buf = bytearray()
        async for ch in c.stream():
            if ch["type"] == "audio":
                buf += ch["data"]
        if not buf:
            raise RuntimeError("edge-tts returned no audio")
        return bytes(buf), "audio/mpeg"


# --------------------------------------------------------------------------- Piper (offline CPU)
class Piper(Engine):
    id, label, label_ar = "piper", "Piper (offline, CPU)", "بايبر (بدون نت)"
    langs = ["*"]
    note = "Small offline voices. Arabic (Kareem, auto-tashkeel) + 40 English voices. Downloads per voice (~60MB)."
    CATALOG = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"
    DIR = MODELS / "piper"
    _loaded = {}
    _cat = None

    async def _catalog(self):
        if self._cat:
            return self._cat
        f = self.DIR / "voices.json"
        self.DIR.mkdir(parents=True, exist_ok=True)
        if not f.exists():
            r = await HTTP.get(self.CATALOG + "voices.json", follow_redirects=True)
            r.raise_for_status()
            f.write_bytes(r.content)
        self._cat = json.loads(f.read_text(encoding="utf-8"))
        return self._cat

    async def status(self, s):
        try:
            import piper  # noqa
            return {"available": True, "note": ""}
        except Exception as e:
            return {"available": False, "note": f"piper-tts not installed: {e}"}

    async def voices(self, s):
        try:
            cat = await self._catalog()
        except Exception:
            return [{"id": "ar_JO-kareem-medium", "name": "Kareem", "lang": "ar_JO", "gender": "male"},
                    {"id": "en_US-ryan-high", "name": "Ryan", "lang": "en_US", "gender": "male"}]
        out = []
        for k, v in cat.items():
            fam = v["language"]["family"]
            if fam not in ("ar", "en", "fr", "de", "es", "tr", "fa", "ur", "hi", "it"):
                continue
            out.append({"id": k, "name": f'{v["name"]} ({v["quality"]})', "lang": v["language"]["code"],
                        "gender": "", "downloaded": (self.DIR / f"{k}.onnx").exists()})
        out.sort(key=lambda v: (0 if v["lang"].startswith("ar") else 1 if v["lang"].startswith("en") else 2, v["id"]))
        return out

    async def _ensure(self, vid):
        onnx = self.DIR / f"{vid}.onnx"
        if onnx.exists():
            return onnx
        cat = await self._catalog()
        files = [f for f in cat[vid]["files"] if f.endswith((".onnx", ".onnx.json"))]
        for rel in files:
            await download_file(self.CATALOG + rel, self.DIR / Path(rel).name)
        return onnx

    async def synth(self, text, voice, lang, opts, s):
        from piper import PiperVoice, SynthesisConfig
        voice = voice or ("ar_JO-kareem-medium" if lang == "ar" else "en_US-ryan-high")
        onnx = await self._ensure(voice)
        if voice not in self._loaded:
            self._loaded[voice] = await asyncio.to_thread(PiperVoice.load, str(onnx))
        pv = self._loaded[voice]
        speed = 1.0 + float(opts.get("rate", 0)) / 100.0
        cfg = SynthesisConfig(length_scale=1.0 / max(0.5, speed))

        def run():
            b = io.BytesIO()
            with wave.open(b, "wb") as w:
                pv.synthesize_wav(text, w, syn_config=cfg)
            return b.getvalue()
        return await asyncio.to_thread(run), "audio/wav"


# --------------------------------------------------------------------------- Kokoro (offline, English+)
class Kokoro(Engine):
    id, label, label_ar = "kokoro", "Kokoro 82M (offline)", "كوكورو (بدون نت)"
    langs = ["en", "en-gb", "fr", "it", "ja", "zh", "es", "hi", "pt"]
    note = "Very natural English, 50+ voices, fast on CPU. No Arabic. One-time download ~340MB."
    DIR = MODELS / "kokoro"
    URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
    FILES = ["kokoro-v1.0.onnx", "voices-v1.0.bin"]
    _k = None
    NAMES = {"a": ("en-us", "American"), "b": ("en-gb", "British"), "f": ("fr-fr", "French"),
             "i": ("it", "Italian"), "j": ("ja", "Japanese"), "z": ("cmn", "Chinese"), "e": ("es", "Spanish"),
             "h": ("hi", "Hindi"), "p": ("pt-br", "Portuguese")}

    def _ready(self):
        return all((self.DIR / f).exists() for f in self.FILES)

    async def status(self, s):
        try:
            import kokoro_onnx  # noqa
        except Exception as e:
            return {"available": False, "note": f"kokoro-onnx not installed: {e}"}
        return {"available": True, "note": "" if self._ready() else "downloads on first use (~340MB)"}

    async def download(self):
        self.DIR.mkdir(parents=True, exist_ok=True)
        for f in self.FILES:
            if not (self.DIR / f).exists():
                await download_file(self.URL + f, self.DIR / f)

    async def _load(self):
        if self._k is None:
            await self.download()
            from kokoro_onnx import Kokoro as K
            self._k = await asyncio.to_thread(K, str(self.DIR / self.FILES[0]), str(self.DIR / self.FILES[1]))
        return self._k

    async def voices(self, s):
        names = ["af_heart", "af_bella", "af_nicole", "af_sarah", "af_sky", "af_nova", "af_aoede", "af_kore",
                 "am_michael", "am_fenrir", "am_puck", "am_adam", "am_echo", "am_eric", "am_liam", "am_onyx",
                 "bf_emma", "bf_isabella", "bf_alice", "bf_lily", "bm_george", "bm_fable", "bm_lewis", "bm_daniel",
                 "ff_siwis", "if_sara", "im_nicola", "jf_alpha", "zf_xiaobei", "ef_dora", "em_alex", "hf_alpha",
                 "pf_dora", "pm_alex"]
        if self._k is not None:
            try:
                names = sorted(self._k.get_voices())
            except Exception:
                pass
        out = []
        for n in names:
            lang, ln = self.NAMES.get(n[0], ("en-us", "?"))
            out.append({"id": n, "name": f"{n.split('_', 1)[-1].title()} ({ln})", "lang": lang,
                        "gender": "female" if n[1] == "f" else "male"})
        return out

    async def synth(self, text, voice, lang, opts, s):
        k = await self._load()
        voice = voice or "af_heart"
        klang = self.NAMES.get(voice[0], ("en-us",))[0]
        speed = 1.0 + float(opts.get("rate", 0)) / 100.0
        samples, sr = await asyncio.to_thread(k.create, text, voice=voice, speed=speed, lang=klang)
        return float_to_wav(samples, sr), "audio/wav"


# --------------------------------------------------------------------------- Qwen3-TTS via llama.cpp (cloning, GPU)
class Qwen3Clone(Engine):
    id, label, label_ar = "qwen3", "Qwen3-TTS clone (GPU, llama.cpp)", "استنساخ Qwen3 (كرت الشاشة)"
    kind, clone = "clone", True
    langs = ["en", "zh", "de", "it", "pt", "es", "ja", "ko", "fr", "ru"]
    note = "Zero-shot cloning from ~10 s of audio. 10 languages (no Arabic — use Chatterbox for Arabic clones)."
    REPO = "https://huggingface.co/ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF/resolve/main/"

    def _files(self, s):
        c = s["clone_llama"]
        return [c["model"], c["mmproj"]]

    async def status(self, s):
        missing = [f for f in self._files(s) if not (MODELS / f).exists()]
        if missing:
            return {"available": True, "note": "model downloads on first use (~2.5GB)", "download": True}
        return {"available": True, "note": "ready" if await cloner.healthy() else "starts on first use"}

    async def download(self, s):
        for f in self._files(s):
            dst = MODELS / f
            if dst.exists():
                continue
            await download_file(self.REPO + f, dst)

    async def voices(self, s):
        return [{"id": v["id"], "name": v["name"], "lang": v.get("lang", ""), "gender": v.get("gender", ""),
                 "cloned": True} for v in store.list_cloned()]

    async def synth(self, text, voice, lang, opts, s):
        v = store.get_cloned(voice) if voice else None
        if not v:
            raise RuntimeError("pick a cloned voice from the library first")
        await self.download(s)
        if not await cloner.healthy():
            ok = await cloner.start(s["clone_llama"], s["llama"]["backend"], extra=["-c", "4096"])
            if not ok:
                raise RuntimeError(cloner.error)
        body = {"input": text, "lang": lang if lang in self.langs else "en",
                "speaker_ref_b64": base64.b64encode(Path(v["ref_path"]).read_bytes()).decode()}
        r = await HTTP.post(cloner.base + "/tts", json=body, timeout=300)
        r.raise_for_status()
        return r.content, "audio/wav"


# --------------------------------------------------------------------------- Pack engines (own venv + worker)
class PackEngine(Engine):
    kind, clone = "pack", True
    pack = ""

    async def status(self, s):
        st = packs.status(self.pack)
        return {"available": st["installed"], "note": st["note"], "pack": self.pack, "installing": st["installing"]}

    async def voices(self, s):
        base = [{"id": "", "name": "Default voice / الصوت الافتراضي", "lang": "*", "gender": ""}]
        return base + [{"id": v["id"], "name": v["name"], "lang": v.get("lang", ""), "gender": v.get("gender", ""),
                        "cloned": True} for v in store.list_cloned()]

    async def synth(self, text, voice, lang, opts, s):
        v = store.get_cloned(voice) if voice else None
        body = {"text": text, "lang": lang, "ref": v["ref_path"] if v else None,
                "ref_text": (v or {}).get("transcript", ""), "opts": opts}
        data = await packs.call(self.pack, "/synth", body)
        return data, "audio/wav"


class Chatterbox(PackEngine):
    id, label, label_ar = "chatterbox", "Chatterbox Multilingual (clone, AR+EN)", "شاتربوكس (استنساخ عربي/انجليزي)"
    pack = "chatterbox"
    langs = ["ar", "en", "da", "de", "el", "es", "fi", "fr", "he", "hi", "it", "ja", "ko", "ms", "nl", "no", "pl",
             "pt", "ru", "sv", "sw", "tr", "zh"]
    note = "Best open cloning with Arabic (MIT). 23 languages, emotion control. Optional pack (~4GB)."


class Silma(PackEngine):
    id, label, label_ar = "silma", "SILMA TTS (Arabic clone, experimental)", "سلمى (استنساخ عربي - تجريبي)"
    pack = "silma"
    langs = ["ar", "en"]
    note = "Saudi-made bilingual Arabic/English F5 model with auto-tashkeel. Experimental on Windows."


# --------------------------------------------------------------------------- Cloud APIs
class ElevenLabs(Engine):
    id, label, label_ar = "elevenlabs", "ElevenLabs (cloud, API key)", "إليفن لابز (سحابي)"
    kind, clone = "cloud", True
    langs = ["*"]
    note = "Top quality, Arabic + English, instant cloning. Needs an API key (Settings)."
    _vcache = (0, [])

    def _key(self, s):
        return (s.get("keys") or {}).get("elevenlabs", "")

    async def status(self, s):
        return {"available": bool(self._key(s)), "note": "" if self._key(s) else "add API key in Settings"}

    async def voices(self, s):
        if not self._key(s):
            return []
        if time.time() - self._vcache[0] < 300:
            return self._vcache[1]
        try:
            r = await HTTP.get("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": self._key(s)})
            r.raise_for_status()
            out = [{"id": v["voice_id"], "name": v["name"], "lang": (v.get("labels") or {}).get("language", "*"),
                    "gender": (v.get("labels") or {}).get("gender", "")} for v in r.json().get("voices", [])]
            self._vcache = (time.time(), out)
            return out
        except Exception:
            return []

    async def clone_upload(self, s, name, wav: bytes):
        r = await HTTP.post("https://api.elevenlabs.io/v1/voices/add", headers={"xi-api-key": self._key(s)},
                            data={"name": name}, files={"files": ("ref.wav", wav, "audio/wav")})
        r.raise_for_status()
        self._vcache = (0, [])
        return r.json()["voice_id"]

    async def synth(self, text, voice, lang, opts, s):
        vid = voice
        cv = store.get_cloned(voice) if voice else None
        if cv:
            vid = cv.get("elevenlabs_id")
            if not vid:
                vid = await self.clone_upload(s, cv["name"], Path(cv["ref_path"]).read_bytes())
                store.update_cloned(cv["id"], elevenlabs_id=vid)
        vid = vid or "JBFqnCBsd6RMkjVDRZzb"
        model = opts.get("model") or "eleven_multilingual_v2"
        r = await HTTP.post(f"https://api.elevenlabs.io/v1/text-to-speech/{vid}?output_format=mp3_44100_128",
                            headers={"xi-api-key": self._key(s)}, json={"text": text, "model_id": model})
        r.raise_for_status()
        return r.content, "audio/mpeg"


class OpenAITTS(Engine):
    id, label, label_ar = "openai", "OpenAI-compatible TTS server", "سيرفر TTS متوافق مع OpenAI"
    kind = "cloud"
    langs = ["*"]
    note = "Any /v1/audio/speech server: OpenAI, Voxtral (vLLM-Omni), Kokoro-FastAPI, LocalAI… set URL in Settings."

    async def status(self, s):
        b = s["keys"].get("openai_tts_base")
        return {"available": bool(b), "note": "" if b else "set server URL in Settings"}

    async def voices(self, s):
        return [{"id": n, "name": n, "lang": "*", "gender": ""} for n in
                ("alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer")]

    async def synth(self, text, voice, lang, opts, s):
        k = s["keys"]
        r = await HTTP.post(k["openai_tts_base"].rstrip("/") + "/audio/speech",
                            headers={"Authorization": f"Bearer {k.get('openai_tts_key') or 'none'}"},
                            json={"model": k.get("openai_tts_model") or "tts-1", "voice": voice or "alloy",
                                  "input": text, "response_format": "mp3"})
        r.raise_for_status()
        return r.content, r.headers.get("content-type", "audio/mpeg")


ENGINES = {e.id: e for e in (LFM3Native(), LFM3(), Edge(), Piper(), Kokoro(), Qwen3Clone(), Chatterbox(), Silma(),
                             ElevenLabs(), OpenAITTS())}


def get(eid):
    return ENGINES.get(eid) or ENGINES["lfm3"]
