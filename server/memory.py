"""Long-term memory per character (or per scene): rolling transcript + summarised 'story so far' + facts."""
import asyncio
import json
import re
import time

from config import DATA

MEM_DIR = DATA / "memory"
MEM_DIR.mkdir(parents=True, exist_ok=True)

KEEP_TURNS = 12        # verbatim messages kept after a summary pass
SUMMARIZE_AT = 28      # summarise when the transcript grows past this
_locks: dict[str, asyncio.Lock] = {}


def _path(key):
    return MEM_DIR / (re.sub(r"[^a-zA-Z0-9_-]", "_", key) + ".json")


def load(key):
    f = _path(key)
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"summary": "", "facts": [], "turns": [], "updated": 0, "sessions": 0}


def save(key, m):
    m["updated"] = int(time.time())
    f = _path(key)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def clear(key, what="all"):
    m = load(key)
    if what in ("all", "turns"):
        m["turns"] = []
    if what == "all":
        m["summary"], m["facts"] = "", []
    save(key, m)
    return m


def add_turns(key, msgs):
    m = load(key)
    for x in msgs:
        if x.get("content"):
            m["turns"].append({**x, "ts": int(time.time())})
    save(key, m)
    return m


def context_block(m, lang="en"):
    parts = []
    if m.get("summary"):
        parts.append(("ما تتذكره من قبل (ملخص القصة والمحادثات السابقة):\n" if lang == "ar"
                      else "What you remember from earlier (story so far):\n") + m["summary"])
    if m.get("facts"):
        parts.append(("معلومات تعرفها عن المستخدم:\n" if lang == "ar" else "Facts you know about the user:\n")
                     + "\n".join("- " + f for f in m["facts"][-25:]))
    return "\n\n".join(parts)


def _render(turns):
    out = []
    for t in turns:
        who = t.get("name") or ("USER" if t["role"] == "user" else "CHARACTER")
        out.append(f"{who}: {t['content']}")
    return "\n".join(out)


async def maybe_summarize(key, chat_json, force=False):
    """chat_json(messages, schema) -> dict. Runs in the background after a turn."""
    lock = _locks.setdefault(key, asyncio.Lock())
    if lock.locked():
        return
    async with lock:
        m = load(key)
        if not force and len(m["turns"]) < SUMMARIZE_AT:
            return
        old, keep = m["turns"][:-KEEP_TURNS], m["turns"][-KEEP_TURNS:]
        if not old:
            return
        schema = {"type": "object", "properties": {
            "summary": {"type": "string"},
            "facts": {"type": "array", "items": {"type": "string"}}},
            "required": ["summary", "facts"]}
        msgs = [
            {"role": "system", "content":
             "You keep the long-term memory of a chat / role-play between a USER and one or more characters. "
             "Merge the previous summary with the new conversation into ONE updated summary (max 170 words): "
             "names, relationships, the ongoing plot, places, promises, open questions, the mood. "
             "Also return short stable facts about the USER (name, likes, goals) that were stated. "
             "Write in the same language the conversation uses. Return JSON."},
            {"role": "user", "content": f"Previous summary:\n{m.get('summary') or '(none)'}\n\n"
                                        f"Known facts:\n{json.dumps(m.get('facts', []), ensure_ascii=False)}\n\n"
                                        f"New conversation:\n{_render(old)}"}]
        try:
            r = await chat_json(msgs, schema)
        except Exception as e:
            print("memory summarize failed:", e)
            return
        m = load(key)
        m["summary"] = (r.get("summary") or m.get("summary", "")).strip()
        facts = list(dict.fromkeys((m.get("facts") or []) + [f.strip() for f in r.get("facts", []) if f.strip()]))
        m["facts"] = facts[-40:]
        # drop exactly the turns that were summarised (new turns may have arrived meanwhile)
        m["turns"] = m["turns"][len(old):]
        save(key, m)
