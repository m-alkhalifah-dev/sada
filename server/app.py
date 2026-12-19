"""SADA — local voice-first omni assistant. FastAPI backend."""
import asyncio
import base64
import json
import os
import re
import signal
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi import Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

import brains  # noqa: E402
import memory  # noqa: E402
import remote  # noqa: E402
import sysstats  # noqa: E402
import packs  # noqa: E402
import store  # noqa: E402
import tts_engines  # noqa: E402
from audio_utils import wav_to_pcm16  # noqa: E402
from config import APP_VERSION, DATA, MODELS, UPLOADS, WEB, load_settings, provider, save_settings  # noqa: E402
from llama_manager import brain, brain_extra_args, cloner, find_server, ffmpeg_dir  # noqa: E402
from session import SESSIONS, Session  # noqa: E402
import turn as turn_detect  # noqa: E402

USER_AVATARS = DATA / "avatars"
USER_AVATARS.mkdir(exist_ok=True)
_bg = set()


def bg(coro):
    t = asyncio.create_task(coro)
    _bg.add(t)
    t.add_done_callback(_bg.discard)
    return t


async def start_brain():
    s = load_settings()
    await brain.start(s["llama"], s["llama"]["backend"], extra=brain_extra_args(s["llama"]))


@asynccontextmanager
async def lifespan(app):
    store.seed_personas()
    store.seed_scenes()
    sysstats.start()
    bg(start_brain())
    bg(brain.watchdog())
    bg(turn_detect.ensure())

    def brain_event(ev):
        for se in list(SESSIONS):
            se.spawn(se.send(t="brain", s=ev))
    brain.on_event = brain_event
    r = remote.cfg()
    if r.get("mode") in ("tailnet", "public"):
        bg(remote.apply(r["mode"], load_settings().get("app_port", 7860)))
    yield
    packs.stop_all()
    brain.stop()
    cloner.stop()


app = FastAPI(title="SADA", lifespan=lifespan)

OPEN_PATHS = ("/login", "/api/login", "/api/version", "/vendor/fonts/", "/css/", "/favicon")


@app.middleware("http")
async def auth(request: Request, call_next):
    path = request.url.path
    key = request.query_params.get("key")
    role = remote.role_of({k.lower(): v for k, v in request.headers.items()}, request.cookies,
                          request.client.host if request.client else "", key)
    request.state.role = role
    if role is None:
        if path.startswith(OPEN_PATHS):
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"error": "login required"}, 401)
        return RedirectResponse("/login")
    if not remote.allowed(role, request.method, path):
        return JSONResponse({"error": "admin only"}, 403)
    resp = await call_next(request)
    if key and role:   # one-tap login links (QR): remember the device
        resp.set_cookie(remote.COOKIE, remote.cookie_for(role), max_age=90 * 86400, httponly=True, samesite="lax", secure=True)
    return resp


@app.get("/login")
async def login_page():
    return FileResponse(WEB / "login.html")


LOGIN_FAIL_DELAY = 1.5
TOO_MANY = {"error": "too many attempts, try again in 15 minutes"}


@app.exception_handler(store.BadId)
async def bad_id(request: Request, exc: store.BadId):
    return JSONResponse({"error": "bad id"}, 400)


@app.post("/api/login")
async def do_login(body: dict, request: Request):
    # no await between the checks and guard.fail(): concurrent requests cannot slip past the limit
    ip = remote.guard.client_ip({k.lower(): v for k, v in request.headers.items()},
                                request.client.host if request.client else "?")
    if remote.guard.blocked(ip):
        return JSONResponse(TOO_MANY, 429)
    role = remote.login(str(body.get("pin", "")), allow_guest=not remote.guard.guest_locked())
    if not role:
        remote.guard.fail(ip)
        locked = remote.guard.guest_locked()
        await asyncio.sleep(LOGIN_FAIL_DELAY)   # slow down guessing
        return JSONResponse(TOO_MANY, 429) if locked else JSONResponse({"error": "wrong code"}, 401)
    remote.guard.ok(ip)
    r = JSONResponse({"role": role})
    r.set_cookie(remote.COOKIE, remote.cookie_for(role), max_age=90 * 86400, httponly=True, samesite="lax", secure=True)
    return r


@app.get("/api/version")
async def version():
    return {"version": APP_VERSION}


@app.get("/api/whoami")
async def whoami(request: Request):
    return {"role": request.state.role}


@app.get("/api/remote")
async def remote_status(request: Request):
    st = await remote.status()
    r = remote.cfg()
    st.update(admin_key=r["admin_key"], guest_pin=r["guest_pin"], local=request.state.role == "admin")
    return st


@app.post("/api/remote")
async def remote_set(body: dict):
    if body.get("regenerate"):
        remote.regenerate()
    if "guests" in body:
        s = load_settings()
        s.setdefault("remote", {})["guests"] = bool(body["guests"])
        save_settings(s)
    res = {}
    if body.get("mode"):
        res = await remote.apply(body["mode"], load_settings().get("app_port", 7860))
    return res | {"status": await remote_status_inner()}


async def remote_status_inner():
    st = await remote.status()
    r = remote.cfg()
    return st | {"admin_key": r["admin_key"], "guest_pin": r["guest_pin"]}


# ------------------------------------------------------------------ status / settings
@app.get("/api/status")
async def status():
    s = load_settings()
    return {
        "brain": {"status": brain.status, "error": brain.error, "backend": brain.backend_used,
                  "model": s["llama"]["model"], "model_present": (MODELS / s["llama"]["model"]).exists()},
        "cloner": {"status": cloner.status, "error": cloner.error},
        "llama_bin": str(find_server(s["llama"]["backend"]) or ""),
        "ffmpeg": str(ffmpeg_dir() or ""),
        "packs": {k: packs.status(k) for k in packs.PACKS_DEF},
    }


@app.post("/api/brain/restart")
async def brain_restart():
    brain.stop()
    bg(start_brain())
    return {"ok": True}


@app.get("/api/settings")
async def get_settings(request: Request):
    s = load_settings()
    s.pop("remote", None)
    if request.state.role != "admin":
        s["keys"] = {}
        s["providers"] = [{k: v for k, v in p.items() if k != "api_key"} for p in s["providers"]]
    return s


@app.put("/api/settings")
async def put_settings(body: dict):
    s = load_settings()
    restart = body.get("llama") and body["llama"] != s["llama"]
    body.pop("remote", None)
    s.update(body)
    save_settings(s)
    if restart:
        await brain_restart()
    return {k: v for k, v in s.items() if k != "remote"}


@app.get("/api/providers/{pid}/models")
async def provider_models(pid: str):
    p = provider(load_settings(), pid)
    return {"models": await brains.list_models(p)}


# ------------------------------------------------------------------ personas
@app.get("/api/personas")
async def personas():
    return store.list_personas()


@app.post("/api/personas")
async def persona_new(body: dict):
    body.pop("builtin", None)
    body["id"] = None
    return store.save_persona(body)


@app.put("/api/personas/{pid}")
async def persona_put(pid: str, body: dict):
    body["id"] = pid
    return store.save_persona(body)


@app.delete("/api/personas/{pid}")
async def persona_del(pid: str):
    store.delete_persona(pid)
    return {"ok": True}


@app.post("/api/personas/{pid}/reset")
async def persona_reset(pid: str):
    return {"ok": store.reset_persona(pid)}


# ------------------------------------------------------------------ engines & voices
@app.get("/api/engines")
async def engines():
    s = load_settings()
    out = []
    for e in tts_engines.ENGINES.values():
        i = e.info()
        try:
            i.update(await e.status(s))
        except Exception as ex:
            i.update({"available": False, "note": str(ex)})
        out.append(i)
    return out


@app.get("/api/voices")
async def voices(engine: str):
    e = tts_engines.ENGINES.get(engine)
    if not e:
        raise HTTPException(404)
    try:
        return await e.voices(load_settings())
    except Exception as ex:
        return JSONResponse({"error": str(ex)}, 500)


@app.post("/api/tts/preview")
async def tts_preview(body: dict):
    e = tts_engines.ENGINES.get(body.get("engine", "lfm3"))
    if not e:
        raise HTTPException(404)
    text = body.get("text") or ("هلا والله! هذا صوتي، وش رايك فيه؟" if body.get("lang", "ar").startswith("ar")
                                else "Hey there! This is how I sound. What do you think?")
    lang = body.get("lang") or "ar"
    lang = "ar" if lang.startswith("ar") else lang.lower() if lang.lower() in ("en-gb",) else lang.split("-")[0].split("_")[0]
    try:
        data, mime = await e.synth(text, body.get("voice", ""), lang,
                                   {"rate": body.get("rate", 0), "pitch": body.get("pitch", 0),
                                    **(body.get("opts") or {})}, load_settings())
    except Exception as ex:
        return JSONResponse({"error": (str(ex) or repr(ex))[:500]}, 500)
    return Response(data, media_type=mime)


@app.post("/api/engines/{eid}/download")
async def engine_download(eid: str):
    e = tts_engines.ENGINES.get(eid)
    if not e or not hasattr(e, "download"):
        raise HTTPException(404)
    s = load_settings()
    bg(e.download(s) if eid == "qwen3" else e.download())
    return {"ok": True}


@app.get("/api/library")
async def library():
    return store.list_cloned()


@app.post("/api/voices/clone")
async def voice_clone(name: str = Form(...), lang: str = Form("ar"), gender: str = Form(""),
                      transcript: str = Form(""), consent: str = Form(""), file: UploadFile = File(...)):
    if consent not in ("1", "true", "yes", "on"):
        raise HTTPException(400, "consent required")
    data = await file.read()
    if len(data) > 30 * 1024 * 1024:
        raise HTTPException(400, "file too large")
    # normalise to 24 kHz mono 16-bit wav (browser already sends wav)
    try:
        from audio_utils import pcm16_to_wav
        pcm24 = wav_to_pcm16(data, 24000)
        dur = len(pcm24) / 24000
        if dur < 3:
            raise HTTPException(400, "sample too short — record at least 5 seconds")
        if dur > 30:
            pcm24 = pcm24[: 30 * 24000]
        wav = pcm16_to_wav(pcm24.tobytes(), 24000)
    except HTTPException:
        raise
    except Exception as ex:
        raise HTTPException(400, f"could not read audio (send WAV): {ex}")
    if not transcript.strip():
        try:
            pcm16 = wav_to_pcm16(wav, 16000)
            transcript = await brains.transcribe(load_settings(), pcm16.tobytes(), lang if lang in ("ar", "en") else "auto")
        except Exception:
            transcript = ""
    return store.add_cloned(name.strip() or "My voice", lang, gender, wav, transcript)


@app.patch("/api/voices/{vid}")
async def voice_patch(vid: str, body: dict):
    return store.update_cloned(vid, **{k: body.get(k) for k in ("name", "lang", "gender", "transcript")})


@app.delete("/api/voices/{vid}")
async def voice_del(vid: str):
    store.delete_cloned(vid)
    return {"ok": True}


@app.get("/api/voices/{vid}/ref")
async def voice_ref(vid: str):
    v = store.get_cloned(vid)
    if not v:
        raise HTTPException(404)
    return FileResponse(v["ref_path"], media_type="audio/wav")


# ------------------------------------------------------------------ packs
@app.post("/api/packs/{pid}/install")
async def pack_install(pid: str, body: dict | None = None):
    try:
        started = packs.install(pid, gpu=bool((body or {}).get("gpu", True)))
    except KeyError:
        raise HTTPException(404)
    return {"started": started}


@app.get("/api/packs/{pid}/log")
async def pack_log(pid: str):
    return {"log": packs.log_tail(pid), **packs.status(pid)}


# ------------------------------------------------------------------ memory / scenes / dev stats / phone
MEM_SUMMARY_MAX = 4000
MEM_FACTS_MAX = 60


@app.get("/api/memory/{key}")
async def mem_get(key: str, request: Request):
    return memory.load(memory.scoped(key, request.state.role))


@app.put("/api/memory/{key}")
async def mem_put(key: str, body: dict, request: Request):
    k = memory.scoped(key, request.state.role)
    bad = JSONResponse({"error": "bad memory"}, 400)
    if "summary" in body and not (isinstance(body["summary"], str) and len(body["summary"]) <= MEM_SUMMARY_MAX):
        return bad
    if "facts" in body:
        fs = body["facts"]
        if not isinstance(fs, list) or len(fs) > MEM_FACTS_MAX or not all(
                isinstance(f, str) and len(f.strip()) <= memory.FACT_MAX for f in fs):
            return bad
    m = memory.load(k)
    if "summary" in body:
        m["summary"] = body["summary"]
    if "facts" in body:
        m["facts"] = [f.strip() for f in body["facts"] if f.strip()]
    memory.save(k, m)
    return m


@app.delete("/api/memory/{key}")
async def mem_del(key: str, request: Request, what: str = "all"):
    return memory.clear(memory.scoped(key, request.state.role), what)


@app.post("/api/memory/{key}/summarize")
async def mem_sum(key: str, request: Request):
    k = memory.scoped(key, request.state.role)
    p = provider(load_settings(), "lfm3-local")
    await memory.maybe_summarize(k, lambda m, sc: brains.chat_json(p, m, sc), force=True)
    return memory.load(k)


@app.get("/api/scenes")
async def scenes():
    return store.list_scenes()


@app.post("/api/scenes")
async def scene_new(body: dict):
    body["id"] = None
    return store.save_scene(body)


@app.put("/api/scenes/{sid}")
async def scene_put(sid: str, body: dict):
    body["id"] = sid
    return store.save_scene(body)


@app.delete("/api/scenes/{sid}")
async def scene_del(sid: str):
    store.delete_scene(sid)
    return {"ok": True}


@app.get("/api/sysstats")
async def sys_stats():
    return await sysstats.collect(brain.base if brain.port else "http://127.0.0.1:9931")


_phone = {"url": None, "ts": 0}


@app.get("/api/phone")
async def phone():
    """Tailscale HTTPS URL of this PC (start.ps1 runs `tailscale serve` for the app)."""
    import shutil
    import subprocess
    import time as _t
    if _t.time() - _phone["ts"] < 60:
        return _phone
    _phone["ts"] = _t.time()
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = await asyncio.to_thread(subprocess.run, [exe, "status", "--json"], capture_output=True, text=True,
                                      timeout=6, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        dns = json.loads(out.stdout)["Self"]["DNSName"].rstrip(".")
        _phone["url"] = f"https://{dns}"
    except Exception:
        _phone["url"] = None
    return _phone


# ------------------------------------------------------------------ uploads & avatars
KINDS = {"image": (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"),
         "video": (".mp4", ".webm", ".mov", ".mkv", ".avi"),
         "audio": (".wav", ".mp3", ".flac", ".ogg", ".m4a")}


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    ext = Path(file.filename or "x").suffix.lower()
    kind = next((k for k, exts in KINDS.items() if ext in exts), None)
    if not kind:
        raise HTTPException(400, "unsupported file type")
    name = uuid.uuid4().hex[:12] + ext
    with open(UPLOADS / name, "wb") as fh:
        while chunk := await file.read(1 << 20):
            fh.write(chunk)
    return {"file": name, "kind": kind, "name": file.filename, "url": f"/uploads/{name}"}


@app.get("/api/avatars")
async def avatars():
    meta = {}
    mf = WEB / "avatars" / "avatars.json"
    if mf.exists():
        try:
            meta = {m["file"]: m for m in json.loads(mf.read_text(encoding="utf-8"))}
        except Exception:
            pass
    out = []
    for d, base, user in ((WEB / "avatars", "/avatars", False), (USER_AVATARS, "/user-avatars", True)):
        for p in sorted(list(d.glob("*.vrm")) + list(d.glob("*.glb"))):
            m = meta.get(p.name, {})
            out.append({"url": f"{base}/{p.name}", "name": p.stem, "user": user, "title": m.get("title"),
                        "kind": m.get("kind"), "license": m.get("license"), "author": m.get("author"),
                        "desc": m.get("desc"), "mb": round(p.stat().st_size / 2**20, 1)})
    return out


@app.get("/api/animations")
async def animations():
    d = WEB / "animations"
    return [{"name": p.stem.lower(), "url": f"/animations/{p.name}"} for p in sorted(d.glob("*.vrma"))] if d.exists() else []


@app.post("/api/avatars")
async def avatar_upload(file: UploadFile = File(...)):
    n = re.sub(r"[^a-zA-Z0-9_.-]", "_", Path(file.filename or "avatar.glb").name)
    if not n.lower().endswith((".glb", ".vrm")):
        raise HTTPException(400, "VRM or GLB only")
    (USER_AVATARS / n).write_bytes(await file.read())
    return {"url": f"/user-avatars/{n}"}


@app.post("/api/shutdown")
async def shutdown():
    packs.stop_all()
    brain.stop()
    cloner.stop()
    asyncio.get_event_loop().call_later(0.5, lambda: os.kill(os.getpid(), signal.SIGTERM))
    return {"ok": True}


# ------------------------------------------------------------------ realtime conversation socket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    role = remote.role_of({k.lower(): v for k, v in ws.headers.items()}, ws.cookies, ws.client.host if ws.client else "")
    if role is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    sess = Session(ws)
    sess.role = role
    try:
        while True:
            m = json.loads(await ws.receive_text())
            t = m.get("t")
            if t == "start":
                await sess.start(m.get("persona"), scene_id=m.get("scene"), greet=m.get("greet", True),
                                 fresh=m.get("fresh", False))
                s = load_settings()
                if m.get("persona"):
                    s["last_persona"] = m.get("persona")
                s["last_scene"] = m.get("scene")
                save_settings(s)
            elif t == "dev":
                sess.dev = bool(m.get("on")) and role == "admin"
            elif t == "continue":
                await sess.continue_scene()
            elif t == "user_audio":
                await sess.on_user_audio(m["pcm"], m.get("attachments") or [], ptt=bool(m.get("ptt")))
            elif t == "speech_start":
                await sess.on_speech_start()
            elif t == "speech_misfire":
                await sess.on_speech_misfire()
            elif t == "user_text":
                await sess.on_user_text(m.get("text", ""), m.get("attachments") or [])
            elif t == "cancel":
                await sess.cancel()
                await sess.send(t="status", s="idle")
            elif t == "reset":
                await sess.start(None if sess.scene else (sess.persona or {}).get("id"),
                                 scene_id=sess.scene["id"] if sess.scene else None, greet=True, fresh=True)
            elif t == "ping":
                await sess.send(t="pong")
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print("ws error", e)
    finally:
        await sess.close()


app.mount("/uploads", StaticFiles(directory=str(UPLOADS)), name="uploads")
app.mount("/user-avatars", StaticFiles(directory=str(USER_AVATARS)), name="user-avatars")
app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")


if __name__ == "__main__":
    import uvicorn
    s = load_settings()
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("SADA_PORT", s.get("app_port", 7860))),
                log_level="warning", ws_max_size=64 * 1024 * 1024)
