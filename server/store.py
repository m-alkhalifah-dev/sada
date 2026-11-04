"""Personas and the cloned-voice library (JSON files on disk)."""
import json
import re
import shutil
import time
import uuid
from pathlib import Path

from config import PERSONAS_DIR, VOICES_DIR, ROOT

PRESETS = ROOT / "server" / "presets"


def _slug(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", s or "").strip("-").lower()
    return s or uuid.uuid4().hex[:8]


def seed_personas():
    """Copy built-in personas the first time (never overwrite user edits)."""
    for f in sorted((PRESETS / "personas").glob("*.json")):
        dst = PERSONAS_DIR / f.name
        old = None
        if dst.exists():
            try:
                old = json.loads(dst.read_text(encoding="utf-8"))
            except Exception:
                old = {}
        # v1 personas (no character card, 2D avatars) are upgraded to the new presets
        if old is None or "personality" not in old:
            shutil.copy(f, dst)


def list_personas():
    out = []
    for f in sorted(PERSONAS_DIR.glob("*.json")):
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
            p["id"] = f.stem
            out.append(p)
        except Exception:
            pass
    out.sort(key=lambda p: (p.get("order", 99), p.get("name", "")))
    return out


def get_persona(pid):
    f = PERSONAS_DIR / f"{pid}.json"
    if not f.exists():
        ps = list_personas()
        return ps[0] if ps else None
    p = json.loads(f.read_text(encoding="utf-8"))
    p["id"] = pid
    return p


def save_persona(p: dict):
    pid = p.get("id") or _slug(p.get("name_en") or p.get("name"))
    p["id"] = pid
    (PERSONAS_DIR / f"{pid}.json").write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def delete_persona(pid):
    f = PERSONAS_DIR / f"{pid}.json"
    if f.exists():
        f.unlink()


def reset_persona(pid):
    src = PRESETS / "personas" / f"{pid}.json"
    if src.exists():
        shutil.copy(src, PERSONAS_DIR / f"{pid}.json")
        return True
    return False


# ---------------- cloned voices ----------------

def list_cloned():
    out = []
    for d in sorted(VOICES_DIR.iterdir()):
        m = d / "meta.json"
        if m.exists():
            try:
                v = json.loads(m.read_text(encoding="utf-8"))
                v["id"] = d.name
                out.append(v)
            except Exception:
                pass
    return out


def get_cloned(vid):
    d = VOICES_DIR / vid
    m = d / "meta.json"
    if not m.exists():
        return None
    v = json.loads(m.read_text(encoding="utf-8"))
    v["id"] = vid
    v["ref_path"] = str(d / "ref.wav")
    return v


def add_cloned(name, lang, gender, wav_bytes, transcript=""):
    vid = _slug(name) + "-" + uuid.uuid4().hex[:4]
    d = VOICES_DIR / vid
    d.mkdir(parents=True)
    (d / "ref.wav").write_bytes(wav_bytes)
    meta = {"name": name, "lang": lang, "gender": gender, "transcript": transcript, "created": int(time.time())}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    meta["id"] = vid
    return meta


def update_cloned(vid, **kw):
    d = VOICES_DIR / vid
    m = d / "meta.json"
    v = json.loads(m.read_text(encoding="utf-8"))
    v.update({k: val for k, val in kw.items() if val is not None})
    m.write_text(json.dumps(v, ensure_ascii=False, indent=2), encoding="utf-8")
    return v


def delete_cloned(vid):
    d = VOICES_DIR / vid
    if d.exists() and d.parent == VOICES_DIR:
        shutil.rmtree(d)


# ---------------- scenes (multi-character)
from config import DATA  # noqa: E402

SCENES_DIR = DATA / "scenes"
SCENES_DIR.mkdir(parents=True, exist_ok=True)


def seed_scenes():
    for f in sorted((PRESETS / "scenes").glob("*.json")):
        dst = SCENES_DIR / f.name
        if not dst.exists():
            shutil.copy(f, dst)


def list_scenes():
    out = []
    for f in sorted(SCENES_DIR.glob("*.json")):
        try:
            s = json.loads(f.read_text(encoding="utf-8"))
            s["id"] = f.stem
            out.append(s)
        except Exception:
            pass
    return out


def get_scene(sid):
    f = SCENES_DIR / f"{sid}.json"
    if not f.exists():
        return None
    s = json.loads(f.read_text(encoding="utf-8"))
    s["id"] = sid
    return s


def save_scene(s: dict):
    sid = s.get("id") or _slug(s.get("name_en") or s.get("name"))
    s["id"] = sid
    (SCENES_DIR / f"{sid}.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    return s


def delete_scene(sid):
    f = SCENES_DIR / f"{sid}.json"
    if f.exists():
        f.unlink()
