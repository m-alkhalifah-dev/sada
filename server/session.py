"""One live conversation (one browser tab).
Solo: native LFM3 speech-to-speech, or cascade STT -> any LLM -> any TTS (sentence streamed).
Scene: 2-4 characters on stage; a director picks who talks and characters banter.
Everything reports metrics for developer mode and persists to long-term memory."""
import asyncio
import base64
import datetime as dt
import json
import random
import re
import time

import numpy as np
import websockets

import brains
import memory
import store
import tts_engines
import turn as turn_detect
from audio_utils import SentenceChunker, clean_for_speech, detect_lang, pcm16_to_wav
from config import load_settings, provider
from llama_manager import brain

SESSIONS: set = set()
HISTORY_CHARS = 18000      # prompt budget guard (≈6-9k tokens) so a long chat never overflows the context

MOOD_RE = re.compile(r"^\s*\[(neutral|happy|angry|sad|fear|disgust|love|sleep|surprised|relaxed)\]\s*", re.I)
STRAY_TAG = re.compile(r"\[(neutral|happy|angry|sad|fear|disgust|love|sleep|surprised|relaxed|time [^\]]{0,12})\]\s*", re.I)
ACTION_RE = re.compile(r"\*([^*\n]{1,80})\*")

# action text -> avatar gesture / mood (Arabic + English keywords)
GESTURES = [
    ("wave", r"wave|waving|يلوح|تلوح|يأشر بيده|تأشر|hello"),
    ("nod", r"nod|يهز راس|تهز راس|يومئ|توافق|agree"),
    ("shake", r"shakes? (his|her|their)? ?head|يهز راسه بالنفي|ترفض|disagree"),
    ("laugh", r"laugh|giggle|chuckle|يضحك|تضحك|يقهقه|ههه"),
    ("shrug", r"shrug|يهز كتف|تهز كتف|يرفع كتف"),
    ("think", r"think|ponder|hmm|يفكر|تفكر|يتأمل|تتأمل"),
    ("bow", r"bow|ينحني|تنحني|يتقدم بانحناءة"),
    ("dance", r"danc|يرقص|ترقص|يتمايل|تتمايل"),
    ("point", r"point|يشير|تشير"),
    ("clap", r"clap|يصفق|تصفق"),
]
ACT_MOODS = [("happy", r"smil|grin|يبتسم|تبتسم|سعيد|فرح"), ("sad", r"sigh|sad|cry|حزين|يبكي|تتنهد|يتنهد"),
             ("angry", r"angry|frown|glare|يعصب|تعصب|غاضب|يعبس"), ("surprised", r"gasp|surpris|shock|يتفاجأ|تتفاجأ|ينصدم"),
             ("love", r"blush|wink|تحمر|يغمز|تغمز")]

STYLE = {
    "ar": ("أنت تتكلم بصوت مسموع: جمل قصيرة طبيعية كأنك تحكي، بدون قوائم أو ماركداون أو إيموجي. "
           "ابدأ كل رد بوسم مزاج واحد من: [neutral] [happy] [sad] [angry] [surprised] [love]. "
           "تقدر تكتب حركة جسم قصيرة بين نجمتين مثل *يبتسم* أو *يلوح بيده* (ما تنقرأ بصوت)."),
    "en": ("You are speaking out loud: short natural spoken sentences, no markdown, lists or emoji. "
           "Begin every reply with one mood tag: [neutral] [happy] [sad] [angry] [surprised] [love]. "
           "You may add a short body action between asterisks like *smiles* or *waves* (it is not read aloud)."),
}


def card_text(p):
    """Character card -> system prompt body (SillyTavern-like fields)."""
    lang = p.get("lang", "ar")
    name = p.get("name") if lang == "ar" else p.get("name_en") or p.get("name")
    parts = [f"You are {name} ({p.get('name_en') or p.get('name')})." if name else ""]
    if p.get("system_prompt"):
        parts.append(p["system_prompt"].strip())
    if p.get("personality"):
        parts.append("Personality: " + p["personality"].strip())
    if p.get("scenario"):
        parts.append("Scenario: " + p["scenario"].strip())
    if p.get("example_dialogue"):
        parts.append("Style reference only — match the tone, NEVER repeat these exact lines:\n" + p["example_dialogue"].strip())
    if p.get("roleplay", True):
        parts.append("Stay in character at all times. Never say you are an AI or a language model; never break the fourth "
                     "wall. Remember what happened earlier and continue the story naturally. Keep replies short "
                     "(1-3 sentences) so the conversation flows; end with a hook or question when it fits.")
    return "\n".join(x for x in parts if x)


def lang_rule(lang, user_lang=None):
    if user_lang == "en":
        return "The user is speaking English right now: reply in English."
    if user_lang == "ar":
        return "المستخدم يتكلم عربي الحين: رد بالعربي."
    if lang == "ar":
        return "رد بالعربي دائماً (باللهجة المناسبة للشخصية)، إلا إذا كلمك المستخدم بالإنجليزي فرد بالإنجليزي."
    return "Always reply in English unless the user speaks Arabic to you."


def system_prompt(p, mem=None, native=False, scene=None, user_lang=None):
    lang = p.get("lang", "ar")
    now = dt.datetime.now().strftime("%Y-%m-%d (%A), around %H:00")   # hourly: keeps the prompt cache valid
    style = STYLE["ar" if lang == "ar" else "en"]
    if native:   # the speech model would read tags / actions aloud
        style = ("Speak naturally in short sentences. Do not use tags, asterisks, lists or emoji." if lang != "ar"
                 else "تكلم بشكل طبيعي وجمل قصيرة. لا تستخدم وسوم أو نجوم أو قوائم أو إيموجي.")
    out = [card_text(p)]
    if scene:
        others = ", ".join(scene["names"][x] for x in scene["ids"] if x != p["id"])
        out.append(f"Group scene with {others} and the USER. {scene.get('scenario', '')}\n"
                   f"Reply ONLY as {scene['names'][p['id']]} — one or two short lines. Do not write other characters' "
                   f"lines, do not prefix your name. React to what the last speaker said.")
    if mem:
        cb = memory.context_block(mem, lang)
        if cb:
            out.append(cb)
    out.append(style + " " + lang_rule(lang, user_lang))
    out.append(f"Today: {now}.")
    return "\n\n".join(x for x in out if x)


def parse_actions(text):
    """Return (gestures, moods) found in *action* segments."""
    g, m = [], []
    for a in ACTION_RE.findall(text):
        al = a.lower()
        for name, rx in GESTURES:
            if re.search(rx, al):
                g.append(name)
                break
        for name, rx in ACT_MOODS:
            if re.search(rx, al):
                m.append(name)
                break
    return g, m


class Session:
    def __init__(self, ws):
        self.ws = ws
        self.s = load_settings()
        self.persona = None
        self.scene = None
        self.mem_key = None
        self.history = []
        self.task: asyncio.Task | None = None
        self.bg: set = set()
        self.turn = 0
        self.rt = None
        self.rt_rate = 16000
        self.rt_cancel_task = None
        self.send_lock = asyncio.Lock()
        self.dev = False
        self.last_speaker = None
        self.role = "guest"      # fail closed: the websocket handler sets the real role before start()
        # turn-taking
        self.pending = None          # user audio waiting for end-of-turn decision
        self.hold_task = None
        self.last_commit = None      # last committed user audio (merged if the user keeps talking)
        self.audible = False         # has the current reply produced audio yet?
        self.idle_jobs: set = set()  # choices / memory / prefill: cancelled as soon as the user talks
        self.need_summary = False
        SESSIONS.add(self)

    # ------------------------------------------------------------ io
    async def send(self, **m):
        async with self.send_lock:
            try:
                await self.ws.send_text(json.dumps(m, ensure_ascii=False))
            except Exception:
                pass

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.bg.add(t)
        t.add_done_callback(self.bg.discard)
        return t

    @property
    def native(self):
        return not self.scene and (self.persona or {}).get("voice", {}).get("engine") == "lfm3-native"

    def members(self):
        return self.scene["personas"] if self.scene else [self.persona]

    # ------------------------------------------------------------ lifecycle
    async def start(self, pid=None, scene_id=None, greet=True, fresh=False):
        await self.cancel()
        await self.close_rt()
        self.s = load_settings()
        self.scene = None
        if scene_id:
            sc = store.get_scene(scene_id)
            if not sc:
                return await self.send(t="error", msg="scene not found")
            ps = [store.get_persona(x) for x in sc["members"]]
            ps = [p for p in ps if p]
            if len(ps) < 2:
                return await self.send(t="error", msg="a scene needs at least 2 characters")
            self.scene = {**sc, "personas": ps, "ids": [p["id"] for p in ps],
                          "names": {p["id"]: (p.get("name") if p.get("lang") == "ar" else p.get("name_en") or p.get("name"))
                                    for p in ps}}
            self.persona = ps[0]
            self.mem_key = memory.scoped("scene-" + sc["id"], self.role)
        else:
            self.persona = store.get_persona(pid)
            if not self.persona:
                return await self.send(t="error", msg="no personas found")
            self.mem_key = memory.scoped(self.persona["id"], self.role)
        use_mem = self.persona.get("memory", True)
        if fresh:
            memory.clear(self.mem_key, "turns")
        m = memory.load(self.mem_key) if use_mem else {"turns": []}
        self.history = [{k: v for k, v in x.items() if k in ("role", "content", "name")} for x in m["turns"][-16:]]
        await self.send(t="ready", persona=self.persona, scene=self._scene_public(),
                        history=self.history[-12:], memory={"summary": m.get("summary", ""),
                                                            "turns": len(m.get("turns", []))})
        self.pending, self.last_commit = None, None
        self._cancel_hold()
        self._cancel_idle()
        if greet and not self.history:
            self.turn += 1
            self.task = asyncio.create_task(self._greet(self.turn))
        elif not self.native and not self.scene:
            self.idle(self._prefill())

    def _window(self, n=16):
        start = max(0, len(self.history) - n)
        start -= start % 8
        return self.history[start:]

    def _history_msgs(self):
        return [{"role": h["role"], "content": h["content"]} for h in self._window()]

    async def _prefill(self):
        """Process the persona prompt + history now, so the next reply only has to read the new message."""
        p = self.persona
        prov = provider(self.s, p.get("brain", {}).get("provider", "lfm3-local"))
        if prov["type"] != "lfm3" or self.native or self.scene:
            return
        await asyncio.sleep(0.3)
        mem = memory.load(self.mem_key) if p.get("memory", True) else None
        msgs = self._fit([{"role": "system", "content": system_prompt(p, mem)}] + self._history_msgs() +
                         [{"role": "user", "content": "."}])
        try:
            async for _ in brains.stream_chat(prov, msgs, max_tokens=1, slot=brains.chat_slot(self.s, self.mem_key)):
                pass
        except Exception:
            pass

    @staticmethod
    def _fit(msgs, budget=HISTORY_CHARS):
        """Drop the oldest history messages until the prompt fits the budget (system + last message always kept)."""
        def size(m):
            c = m["content"]
            return len(c) if isinstance(c, str) else sum(len(x.get("text", "")) + 400 for x in c)
        total = sum(size(m) for m in msgs)
        out = list(msgs)
        while total > budget and len(out) > 2:
            total -= size(out.pop(1))
        if len(out) > 1 and out[1]["role"] == "assistant" and out[0]["role"] == "system":
            out.pop(1)    # history must not start with an assistant line after trimming
        return out

    def _scene_public(self):
        if not self.scene:
            return None
        return {k: v for k, v in self.scene.items() if k != "personas"} | {
            "members": [{"id": p["id"], "name": self.scene["names"][p["id"]], "avatar": p.get("avatar"),
                         "color": (p.get("avatar") or {}).get("color")} for p in self.scene["personas"]]}

    async def close(self):
        SESSIONS.discard(self)
        self._cancel_hold()
        self._cancel_idle()
        await self.cancel()
        await self.close_rt()

    def idle(self, coro):
        t = asyncio.create_task(coro)
        self.idle_jobs.add(t)
        t.add_done_callback(self.idle_jobs.discard)
        return t

    def _cancel_idle(self):
        for t in list(self.idle_jobs):
            t.cancel()
        self.idle_jobs.clear()

    def _cancel_hold(self):
        if self.hold_task and not self.hold_task.done():
            self.hold_task.cancel()
        self.hold_task = None

    async def close_rt(self):
        if self.rt:
            try:
                await self.rt.close()
            except Exception:
                pass
        self.rt = None

    async def cancel(self):
        t = self.task
        self.task = None
        if t and not t.done():
            t.cancel()
            try:
                await t
            except BaseException:
                pass

    # ------------------------------------------------------------ entry points
    # Turn-taking (ideas from Pipecat Smart Turn + LiveKit endpointing):
    #   browser VAD sends a segment after a short pause -> Smart Turn decides "finished?" ->
    #   finished: answer now | unfinished: hold up to turn_wait_ms for the rest of the sentence.
    #   If the user keeps talking right after we committed (before any reply audio), merge and redo.
    async def on_user_audio(self, pcm_b64, attachments, ptt=False):
        pcm = base64.b64decode(pcm_b64)
        if len(pcm) < 16000 * 2 * 0.25:          # < 250 ms: a click or a breath
            return
        now = time.perf_counter()
        a = self.s.get("audio", {})
        if (self.pending is None and self.last_commit and self.task and not self.task.done() and not self.audible
                and now - self.last_commit["t"] < 8):
            await self.cancel()
            self.pending = {"pcm": bytearray(self.last_commit["pcm"]), "atts": list(self.last_commit["atts"]),
                            "t0": self.last_commit["t0"], "merged": True}
        if self.pending:
            self.pending["pcm"] += pcm
            self.pending["atts"] += list(attachments or [])
        else:
            self.pending = {"pcm": bytearray(pcm), "atts": list(attachments or []), "t0": now}
        self.pending["t_end"] = now
        self._cancel_hold()
        if ptt or not a.get("smart_turn", True) or not turn_detect.available() or len(self.pending["pcm"]) > 16000 * 2 * 14:
            return await self._commit()
        p = await turn_detect.complete_probability(bytes(self.pending["pcm"]))
        if self.pending is None:
            return
        self.pending["p"] = p
        if p is None or p >= 0.5:
            return await self._commit()
        wait = max(500, int(a.get("turn_wait_ms", 1800)) * (1 - p))
        await self.send(t="hold", ms=int(wait), p=round(p, 2))
        self.hold_task = asyncio.create_task(self._hold(wait / 1000))

    async def _hold(self, sec):
        try:
            await asyncio.sleep(sec)
        except asyncio.CancelledError:
            return
        self.hold_task = None
        await self._commit()

    async def on_speech_start(self):
        """The user started talking again while we were holding: keep waiting for that segment."""
        if self.hold_task:
            self._cancel_hold()
            if self.pending:
                self.pending["resumed"] = True

    async def on_speech_misfire(self):
        if self.pending and not self.hold_task and not (self.task and not self.task.done()):
            self.hold_task = asyncio.create_task(self._hold(0.4))

    async def _commit(self):
        pd, self.pending = self.pending, None
        self._cancel_hold()
        if not pd:
            return
        await self.cancel()
        self._cancel_idle()
        now = time.perf_counter()
        self.last_commit = {"pcm": bytes(pd["pcm"]), "atts": pd["atts"], "t": now, "t0": pd["t0"]}
        self.audible = False
        self.turn += 1
        extra = {"turn_p": round(pd["p"], 2) if pd.get("p") is not None else None,
                 "turn_hold_ms": int((now - pd["t_end"]) * 1000), "merged": bool(pd.get("merged")),
                 "audio_in_s": round(len(pd["pcm"]) / 32000, 2)}
        self.task = asyncio.create_task(self._turn(self.turn, bytes(pd["pcm"]), None, pd["atts"], extra=extra))

    async def on_user_text(self, text, attachments):
        self.pending = None
        self._cancel_hold()
        await self.cancel()
        self._cancel_idle()
        self.last_commit = None
        self.audible = False
        self.turn += 1
        self.task = asyncio.create_task(self._turn(self.turn, None, text, attachments))

    async def continue_scene(self):
        """Let the characters keep talking without the user (scene 'continue' button)."""
        await self.cancel()
        self._cancel_idle()
        self.turn += 1
        self.task = asyncio.create_task(self._turn(self.turn, None, None, [], cont=True))

    # ------------------------------------------------------------ helpers
    def _remember(self, msgs):
        if not self.persona.get("memory", True):
            return
        memory.add_turns(self.mem_key, msgs)
        self.need_summary = True

    async def _after_turn(self, turn):
        """Background work after a reply - runs only while the user is quiet (cancelled when they speak)."""
        await self._prefill()
        await self._choices(turn)
        if self.need_summary and self.persona.get("memory", True):
            await asyncio.sleep(2)
            p = provider(self.s, "lfm3-local")
            await memory.maybe_summarize(self.mem_key, lambda m, sc: brains.chat_json(p, m, sc, slot=brains.aux_slot(self.s)))
            self.need_summary = False

    async def _choices(self, turn):
        if not self.s.get("ui", {}).get("choices", True):
            return
        p = provider(self.s, "lfm3-local")
        lang = self.persona.get("lang", "ar")
        if self.history and self.history[-2:]:
            last_user = next((h["content"] for h in reversed(self.history) if h["role"] == "user"), "")
            if last_user:
                lang = detect_lang(last_user, lang)
        convo = "\n".join(f"{h.get('name') or ('USER' if h['role'] == 'user' else 'CHARACTER')}: {h['content']}"
                          for h in self.history[-6:])
        schema = {"type": "object", "properties": {"choices": {"type": "array", "items": {"type": "string"},
                                                                "minItems": 3, "maxItems": 3}}, "required": ["choices"]}
        msgs = [{"role": "system", "content":
                 "Suggest exactly 3 short replies (max 9 words each) the USER could say next in this conversation, "
                 f"written in {'Arabic (Saudi dialect)' if lang == 'ar' else 'English'}, first person, as the USER. "
                 "Make them different: one warm/agreeing, one curious question, one bold or funny twist that moves "
                 "the story forward. Never copy lines from the conversation, never write a character's line, no name prefixes. Return JSON."},
                {"role": "user", "content": convo}]
        try:
            t0 = time.perf_counter()
            r = await brains.chat_json(p, msgs, schema, max_tokens=160, temperature=0.8, slot=brains.aux_slot(self.s))
            seen = {h["content"].strip()[:40] for h in self.history[-8:]}
            items = []
            for c in r.get("choices", []):
                c = re.sub(r"^\s*[\w\u0600-\u06FF .'-]{1,24}:\s*", "", c.strip().strip('"'))   # drop "Name:" prefixes
                c = ACTION_RE.sub("", c).strip()
                if c and c[:40] not in seen and c not in items:
                    items.append(c)
            items = items[:3]
            if items:
                await self.send(t="choices", turn=turn, items=items, ms=int((time.perf_counter() - t0) * 1000))
        except Exception as e:
            print("choices failed:", e)

    def _voice_for(self, p, text):
        v = p.get("voice", {})
        lang = v.get("lang", "auto")
        if lang in ("auto", "", None):
            lang = detect_lang(text, p.get("lang", "en"))
        engine, voice = v.get("engine", "lfm3"), v.get("voice", "")
        if engine == "lfm3-native":
            engine, voice = "lfm3", "male" if (v.get("gender") or "").startswith("m") else "female"
        alt = v.get("alt") or {}
        if alt.get("engine") and alt.get("lang") == lang and v.get("lang") != lang:
            engine, voice = alt["engine"], alt.get("voice", "")
        return engine, voice, lang

    async def _synth(self, p, text):
        engine, voice, lang = self._voice_for(p, text)
        v = p.get("voice", {})
        opts = {"rate": v.get("rate", 0), "pitch": v.get("pitch", 0), **(v.get("opts") or {})}
        t0 = time.perf_counter()
        try:
            data, mime = await tts_engines.get(engine).synth(text, voice, lang, opts, self.s)
        except Exception as e:
            if engine == "lfm3":
                raise
            print(f"TTS {engine} failed ({e}); fallback lfm3")
            g = "male" if (v.get("gender") or "").startswith("m") else "female"
            data, mime = await tts_engines.get("lfm3").synth(text, g, lang, {}, self.s)
            engine = "lfm3 (fallback)"
        return data, mime, engine, int((time.perf_counter() - t0) * 1000)

    async def _speak_queue(self, turn, q, p, who, met):
        """Synthesise chunks with one-ahead prefetch, deliver strictly in order."""
        made: list[asyncio.Task] = []

        async def next_job():
            c = await q.get()
            if c is None:
                return None
            t = asyncio.create_task(self._synth(p, c))
            made.append(t)
            return t

        seq, nxt = 0, None
        try:
            cur = await next_job()
            while cur:
                nxt = asyncio.create_task(next_job())
                try:
                    data, mime, eng, ms = await cur
                    if "first_audio_ms" not in met:
                        met["first_audio_ms"] = int((time.perf_counter() - met["_t0"]) * 1000)
                    self.audible = True
                    met.setdefault("tts_ms", []).append(ms)
                    met["tts_engine"] = eng
                    await self.send(t="audio", turn=turn, who=who, seq=seq, mime=mime,
                                    b64=base64.b64encode(data).decode())
                    seq += 1
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    await self.send(t="warn", turn=turn, msg=f"TTS: {(str(e) or repr(e))[:200]}")
                cur = await nxt
                nxt = None
        except asyncio.CancelledError:
            if nxt:
                nxt.cancel()
            for t in made:
                t.cancel()
            raise

    def _reminder(self, p, msgs):
        """Small models drift: a 1-line in-character reminder right before generation (post_history_instructions)."""
        if not p.get("roleplay", True) or not msgs or msgs[-1]["role"] != "user":
            return msgs
        name = self._name(p) or p.get("name_en") or p.get("name")
        note = p.get("post_history") or f"(Reply as {name}: 1-3 short spoken sentences, start with a mood tag, stay in character.)"
        if getattr(self, "_ul", None):
            note += " " + lang_rule(p.get("lang", "ar"), self._ul)
        last = dict(msgs[-1])
        if isinstance(last["content"], str):
            last["content"] = last["content"] + "\n\n" + note
        else:
            last["content"] = list(last["content"]) + [{"type": "text", "text": note}]
        return msgs[:-1] + [last]

    async def _generate(self, turn, p, msgs, met, who=None, slot=None, on_llm_done=None):
        """LLM stream -> subtitles + mood + gestures + sentence TTS. Returns the clean reply text."""
        who = who or p["id"]
        prov = provider(self.s, p.get("brain", {}).get("provider", "lfm3-local"))
        b = p.get("brain", {})
        chunker = SentenceChunker()
        full, head, head_done = "", "", False
        stats = {}
        q: asyncio.Queue = asyncio.Queue()
        speaker = asyncio.create_task(self._speak_queue(turn, q, p, who, met))
        t_llm = time.perf_counter()
        act_buf = ""
        await self.send(t="speaker", turn=turn, who=who)
        try:
            stop = None
            if self.scene:
                stop = [f"\n{n}:" for n in self.scene["names"].values()] + ["\nUSER:", "\nUser:"]
            async for d in brains.stream_chat(prov, self._reminder(p, msgs), temperature=float(b.get("temperature", 0.7)),
                                              max_tokens=int(b.get("max_tokens", 400)),
                                              model=b.get("model") or None, stats=stats, stop=stop, slot=slot):
                if "ttft_ms" not in met:
                    met["ttft_ms"] = int((time.perf_counter() - t_llm) * 1000)
                if not head_done:
                    head += d
                    st = head.lstrip()
                    if st.startswith("[") and "]" not in st and len(st) < 14:
                        continue
                    if self.scene:   # strip "Name:" prefixes the model might add
                        for n in self.scene["names"].values():
                            if st.startswith(n + ":"):
                                head = st[len(n) + 1:]
                    mm = MOOD_RE.match(head)
                    if mm:
                        await self.send(t="mood", turn=turn, who=who, mood=mm.group(1).lower())
                        head = head[mm.end():]
                    head_done, d = True, head
                d = STRAY_TAG.sub("", d)
                if not d:
                    continue
                full += d
                act_buf += d
                if "*" in act_buf and act_buf.count("*") >= 2:
                    g, moods = parse_actions(act_buf)
                    for x in g:
                        await self.send(t="gesture", turn=turn, who=who, g=x)
                    for x in moods:
                        await self.send(t="mood", turn=turn, who=who, mood=x)
                    act_buf = act_buf[act_buf.rfind("*") + 1:]
                await self.send(t="delta", turn=turn, who=who, text=d)
                for c in chunker.feed(d):
                    await q.put(c)
            if not head_done and head:
                full += head
                await self.send(t="delta", turn=turn, who=who, text=head)
                for c in chunker.feed(head):
                    await q.put(c)
            for c in chunker.flush():
                await q.put(c)
        finally:
            await q.put(None)
        met["llm_ms"] = int((time.perf_counter() - t_llm) * 1000)
        if on_llm_done:
            on_llm_done()
        tm, us = stats.get("timings") or {}, stats.get("usage") or {}
        met.update({"provider": prov["name"], "model": stats.get("model"),
                    "prompt_tokens": us.get("prompt_tokens") or tm.get("prompt_n"),
                    "completion_tokens": us.get("completion_tokens") or tm.get("predicted_n"),
                    "cached_tokens": (us.get("prompt_tokens_details") or {}).get("cached_tokens", tm.get("cache_n")),
                    "gen_tps": round(tm["predicted_per_second"], 1) if tm.get("predicted_per_second") else None,
                    "prompt_tps": round(tm["prompt_per_second"], 1) if tm.get("prompt_per_second") else None})
        await speaker
        return MOOD_RE.sub("", full).strip()

    def _dev_prompt(self, msgs):
        if not self.dev:
            return None
        out = []
        for m in msgs:
            c = m["content"]
            if isinstance(c, list):
                c = [x if x.get("type") == "text" else {"type": x["type"], "…": "media"} for x in c]
            out.append({"role": m["role"], "content": c})
        return out

    # ------------------------------------------------------------ turns
    async def _greet(self, turn):
        for p in self.members()[:1 if not self.scene else 2]:
            g = p.get("greeting")
            if not g:
                continue
            met = {"_t0": time.perf_counter()}
            await self.send(t="speaker", turn=turn, who=p["id"])
            await self.send(t="delta", turn=turn, who=p["id"], text=g)
            q = asyncio.Queue()
            ch = SentenceChunker()
            for c in ch.feed(g) + ch.flush():
                await q.put(c)
            await q.put(None)
            await self._speak_queue(turn, q, p, p["id"], met)
            self.history.append({"role": "assistant", "content": g, "name": self._name(p) if self.scene else None})
        await self.send(t="done", turn=turn, text="")

    def _name(self, p):
        return self.scene["names"][p["id"]] if self.scene else (p.get("name") or "")

    async def _turn(self, turn, pcm, text, atts, cont=False, extra=None):
        met = {"_t0": time.perf_counter(), "mode": "scene" if self.scene else ("native" if self.native else "cascade")}
        met.update({k: v for k, v in (extra or {}).items() if v is not None})
        try:
            await self.send(t="status", s="thinking", turn=turn)
            if self.scene:
                await self._scene_turn(turn, pcm, text, atts, met, cont)
            elif self.native and not atts:
                await self._native_turn(turn, pcm, text, met)
            else:
                await self._cascade_turn(turn, pcm, text, atts, met)
            met["total_ms"] = int((time.perf_counter() - met.pop("_t0")) * 1000)
            await self.send(t="metrics", turn=turn, **met)
            self.idle(self._after_turn(turn))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            msg = str(e) or repr(e)
            if "ConnectError" in repr(e) or "connection attempts failed" in msg:
                msg = "brain-restarting"
            await self.send(t="error", turn=turn, msg=msg[:400])
        finally:
            await self.send(t="status", s="idle", turn=turn)

    async def _user_parts(self, turn, p, pcm, text, atts, met, listen_direct):
        prov = provider(self.s, p.get("brain", {}).get("provider", "lfm3-local"))
        lang_hint = p.get("lang", "auto") if p.get("stt_lang_lock") else "auto"
        parts, notes = brains.attachment_parts(atts, prov)
        stt_task = None
        if pcm is not None:
            if listen_direct:
                # the LLM hears the audio itself; the transcript (for subtitles/memory) is made after the
                # reply so it doesn't compete with the answer for the GPU
                wav = base64.b64encode(pcm16_to_wav(pcm, 16000)).decode()
                parts.append({"type": "input_audio", "input_audio": {"data": wav, "format": "wav"}})
            else:
                text = await self._stt(pcm, lang_hint, met)
                if not text.strip():
                    await self.send(t="nohear", turn=turn)
                    return None, None, None
                await self.send(t="user", turn=turn, text=text)
        if text:
            parts.append({"type": "text", "text": text})
        if notes:
            parts.append({"type": "text", "text": " ".join(notes)})
        return parts, text, stt_task

    async def _stt(self, pcm, lang_hint, met):
        t0 = time.perf_counter()
        r = await brains.transcribe(self.s, pcm, lang_hint)
        met["stt_ms"] = int((time.perf_counter() - t0) * 1000)
        met["stt_engine"] = self.s["stt"]["engine"]
        return r

    async def _cascade_turn(self, turn, pcm, text, atts, met):
        p = self.persona
        prov = provider(self.s, p.get("brain", {}).get("provider", "lfm3-local"))
        listen = prov["type"] == "lfm3" and pcm is not None and p.get("brain", {}).get("listen_direct", True)
        parts, text, stt_task = await self._user_parts(turn, p, pcm, text, atts, met, listen)
        if not parts:
            return
        mem = memory.load(self.mem_key) if p.get("memory", True) else None
        self._ul = detect_lang(text, None) if text else None
        msgs = [{"role": "system", "content": system_prompt(p, mem)}] + self._history_msgs()
        msgs.append({"role": "user", "content": parts if len(parts) > 1 or parts[0]["type"] != "text" else parts[0]["text"]})
        msgs = self._fit(msgs)
        if self.dev:
            await self.send(t="prompt", turn=turn, messages=self._dev_prompt(msgs))
        lang_hint = p.get("lang", "auto") if p.get("stt_lang_lock") else "auto"

        def start_stt():
            nonlocal stt_task
            if listen and pcm is not None:
                stt_task = asyncio.create_task(self._stt(pcm, lang_hint, met))
        reply = await self._generate(turn, p, msgs, met, on_llm_done=start_stt,
                                     slot=brains.chat_slot(self.s, self.mem_key) if prov["type"] == "lfm3" else None)
        if stt_task:
            try:
                text = await asyncio.wait_for(stt_task, 25)
            except Exception:
                text = "(voice)"
            await self.send(t="user", turn=turn, text=text or "🎤")
        utext = (text or "") + (f" [attached: {', '.join(a.get('name', 'file') for a in atts)}]" if atts else "")
        new = [{"role": "user", "content": utext or "(voice)"}, {"role": "assistant", "content": reply}]
        self.history += new
        self._remember(new)
        await self.send(t="done", turn=turn, text=reply)

    # ---------------- scene (multi-character)
    def _pick_speakers(self, user_text, cont):
        ps = self.scene["personas"]
        names = self.scene["names"]
        txt = (user_text or "").lower()
        first = None
        for p in ps:   # addressed by name?
            for n in {names[p["id"]], p.get("name", ""), p.get("name_en", "")}:
                if n and n.lower() in txt:
                    first = p
                    break
            if first:
                break
        if not first:
            pool = [p for p in ps if p["id"] != self.last_speaker] or ps
            first = random.choice(pool)
        order = [first]
        banter = max(int(self.scene.get("banter", 1)), 1 if cont else 0)
        for i in range(banter):
            if i == 0 or random.random() < 0.35:
                pool = [p for p in ps if p["id"] != order[-1]["id"]]
                order.append(random.choice(pool))
        return order

    def _scene_msgs(self, p, mem):
        last_u = next((h["content"] for h in reversed(self.history) if h["role"] == "user"), "")
        self._ul = detect_lang(last_u, None) if last_u else None
        msgs = [{"role": "system", "content": system_prompt(p, mem, scene=self.scene)}]
        me = self._name(p)
        for h in self.history[-20:]:
            if h["role"] == "assistant" and h.get("name") == me:
                msgs.append({"role": "assistant", "content": h["content"]})
            else:
                who = h.get("name") or "USER"
                msgs.append({"role": "user", "content": f"{who}: {h['content']}"})
        if msgs[-1]["role"] != "user":
            msgs.append({"role": "user", "content": "(continue the scene)"})
        return self._fit(msgs)

    async def _scene_turn(self, turn, pcm, text, atts, met, cont):
        p0 = self.scene["personas"][0]
        new = []
        if not cont:
            parts, text, _ = await self._user_parts(turn, p0, pcm, text, atts, met, listen_direct=False)
            if not parts:
                return
            if atts:
                # let the scene's first character look at the media and describe it to the group
                text = (text or "") + " [attached media]"
            u = {"role": "user", "content": text or "", "name": "USER"}
            self.history.append(u)
            new.append(u)
        mem = memory.load(self.mem_key)
        for i, p in enumerate(self._pick_speakers(text, cont)):
            msgs = self._scene_msgs(p, mem)
            if atts and i == 0:
                prov = provider(self.s, p.get("brain", {}).get("provider", "lfm3-local"))
                mparts, _ = brains.attachment_parts(atts, prov)
                if mparts:
                    msgs[-1] = {"role": "user", "content": mparts + [{"type": "text", "text": msgs[-1]["content"]}]}
            if self.dev:
                await self.send(t="prompt", turn=turn, who=p["id"], messages=self._dev_prompt(msgs))
            m2 = {"_t0": met["_t0"]}
            reply = await self._generate(turn, p, msgs, m2, who=p["id"], slot=min(self.scene["ids"].index(p["id"]), max(brains.aux_slot(self.s) - 1, 0)))
            for k in ("ttft_ms", "first_audio_ms", "stt_ms"):
                if k in m2 and k not in met:
                    met[k] = m2[k]
            for k in ("prompt_tokens", "completion_tokens", "gen_tps", "prompt_tps", "provider", "model",
                      "cached_tokens", "tts_engine", "llm_ms"):
                if m2.get(k) is not None:
                    met[k] = m2[k]
            met.setdefault("tts_ms", []).extend(m2.get("tts_ms", []))
            if not reply:
                continue
            a = {"role": "assistant", "content": reply, "name": self._name(p)}
            self.history.append(a)
            new.append(a)
            self.last_speaker = p["id"]
        self._remember(new)
        await self.send(t="done", turn=turn, text="")

    # ---------------- native: LFM3 realtime speech-to-speech
    async def _ensure_rt(self):
        if self.rt is not None:
            return
        url = brain.base.replace("http", "ws", 1) + "/v1/realtime"
        self.rt = await websockets.connect(url, max_size=None, ping_interval=None)
        ev = json.loads(await self.rt.recv())
        self.rt_rate = ev["session"]["audio"]["input"]["format"]["rate"]
        mem = memory.load(self.mem_key) if self.persona.get("memory", True) else None
        instr = system_prompt(self.persona, mem, native=True)
        if self.history:
            instr += "\n\nRecent conversation:\n" + "\n".join(
                f"{'USER' if h['role'] == 'user' else 'YOU'}: {h['content']}" for h in self.history[-8:])
        instr += "\nRespond with interleaved text and audio."
        await self.rt.send(json.dumps({"type": "session.update", "session": {
            "type": "realtime", "instructions": instr, "output_modalities": ["text", "audio"],
            "max_output_tokens": int(self.persona.get("brain", {}).get("max_tokens", 400))}}))
        while True:
            ev = json.loads(await self.rt.recv())
            if ev["type"] in ("session.updated", "error"):
                break

    async def _native_turn(self, turn, pcm, text, met):
        if self.rt_cancel_task and not self.rt_cancel_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self.rt_cancel_task), 10)
            except Exception:
                await self.close_rt()
        self.rt_cancel_task = None
        try:
            await self._ensure_rt()
        except Exception as e:
            await self.close_rt()
            raise RuntimeError(f"realtime connect failed: {e}")
        stt_task = None
        t_in = time.perf_counter()
        if pcm is not None:
            x = np.frombuffer(pcm, dtype=np.int16)
            if self.rt_rate != 16000:
                n = int(len(x) * self.rt_rate / 16000)
                x = np.interp(np.arange(n) * 16000 / self.rt_rate, np.arange(len(x)), x.astype(np.float32)).astype(np.int16)
            step = self.rt_rate // 5
            for j in range(0, len(x), step):
                await self.rt.send(json.dumps({"type": "input_audio_buffer.append",
                                               "audio": base64.b64encode(x[j:j + step].tobytes()).decode()}))
            met["audio_in_s"] = round(len(x) / self.rt_rate, 2)
        else:
            await self.rt.send(json.dumps({"type": "conversation.item.create", "item": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}))
        await self.rt.send(json.dumps({"type": "response.create"}))
        await self.send(t="speaker", turn=turn, who=self.persona["id"])
        full, rate, audio_bytes, n_text = "", 24000, 0, 0
        try:
            async for raw in self.rt:
                ev = json.loads(raw)
                ty = ev["type"]
                if ty == "response.output_text.delta":
                    met.setdefault("ttft_ms", int((time.perf_counter() - t_in) * 1000))
                    full += ev["delta"]
                    n_text += 1
                    await self.send(t="delta", turn=turn, who=self.persona["id"], text=ev["delta"])
                elif ty == "response.output_audio.delta":
                    met.setdefault("first_audio_ms", int((time.perf_counter() - met["_t0"]) * 1000))
                    self.audible = True
                    audio_bytes += len(ev["delta"]) * 3 // 4
                    await self.send(t="pcm", turn=turn, who=self.persona["id"], rate=rate, b64=ev["delta"])
                elif ty == "response.done":
                    us = (ev.get("response") or {}).get("usage") or {}
                    if us:
                        met["prompt_tokens"] = us.get("input_tokens")
                        met["completion_tokens"] = us.get("output_tokens")
                    break
                elif ty == "error":
                    raise RuntimeError(ev.get("error", {}).get("message", "realtime error"))
        except asyncio.CancelledError:
            self.rt_cancel_task = asyncio.create_task(self._rt_cancel())
            raise
        met["llm_ms"] = int((time.perf_counter() - t_in) * 1000)
        met["audio_out_s"] = round(audio_bytes / 2 / rate, 2)
        met.update({"provider": "LFM3 realtime", "tts_engine": "lfm3-native", "text_deltas": n_text})
        if pcm is not None:
            lang_hint = self.persona.get("lang", "auto") if self.persona.get("stt_lang_lock") else "auto"
            stt_task = asyncio.create_task(self._stt(pcm, lang_hint, met))
        if stt_task:
            try:
                text = await asyncio.wait_for(stt_task, 25)
            except Exception:
                text = "(voice)"
            await self.send(t="user", turn=turn, text=text)
        new = [{"role": "user", "content": text or "(voice)"}, {"role": "assistant", "content": full}]
        self.history += new
        self._remember(new)
        await self.send(t="done", turn=turn, text=full)

    async def _rt_cancel(self):
        rt = self.rt
        if not rt:
            return
        try:
            await rt.send(json.dumps({"type": "response.cancel"}))
            t0 = time.time()
            while time.time() - t0 < 10:
                ev = json.loads(await asyncio.wait_for(rt.recv(), 10))
                if ev["type"] == "response.done":
                    return
        except Exception:
            if self.rt is rt:
                self.rt = None
            try:
                await rt.close()
            except Exception:
                pass
