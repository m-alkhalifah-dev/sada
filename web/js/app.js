import { t, setLang, L } from "./i18n.js";
import { ctx, unlockAudio, duck, outInfo, Player, Mic, Recorder, b64ToBytes, bytesToB64, floatToPCM16, encodeWav, blobToMono } from "./audio.js";
import { Stage, thumbFor, ANIMS } from "./stage.js";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const h = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v; else if (k === "html") e.innerHTML = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) e.append(c.nodeType ? c : document.createTextNode(c));
  return e;
};
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// ------------------------------------------------------------------ state
const S = { settings: null, personas: [], engines: [], persona: null, editing: null, ws: null, wsReady: false,
  state: "idle", atts: [], micMode: "handsfree", screen: "menu", turnText: "", userSpeaking: false, avatars: [] };

// ------------------------------------------------------------------ api
async function api(path, opts = {}) {
  const o = { ...opts };
  if (o.json !== undefined) { o.method = o.method || "POST"; o.headers = { "Content-Type": "application/json" }; o.body = JSON.stringify(o.json); delete o.json; }
  const r = await fetch(path, o);
  if (!r.ok) { let m = r.statusText; try { const j = await r.json(); m = j.detail || j.error || m; } catch {} throw new Error(m); }
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r.blob();
}
let toastT;
function toast(msg, err = false) {
  const el = $("#toast"); el.textContent = msg; el.classList.toggle("err", err); el.classList.add("show");
  clearTimeout(toastT); toastT = setTimeout(() => el.classList.remove("show"), err ? 6000 : 2600);
}
function modal(text) { $("#modalBody").textContent = text; $("#modal").classList.remove("hidden"); }
$("#modalClose").onclick = () => $("#modal").classList.add("hidden");

// ------------------------------------------------------------------ sfx
const sfx = {
  tone(f1, f2, dur = 0.07, type = "triangle", vol = 0.05) {
    if (!S.settings || !S.settings.audio.sfx || ctx.state !== "running") return;
    const o = ctx.createOscillator(), g = ctx.createGain(); o.type = type;
    o.frequency.setValueAtTime(f1, ctx.currentTime); o.frequency.exponentialRampToValueAtTime(f2, ctx.currentTime + dur);
    g.gain.setValueAtTime(vol, ctx.currentTime); g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + dur + 0.05);
    o.connect(g).connect(ctx.destination); o.start(); o.stop(ctx.currentTime + dur + 0.06);
  },
  hover() { this.tone(900, 1300, 0.04, "sine", 0.025); },
  select() { this.tone(520, 1040, 0.09, "triangle", 0.06); },
  back() { this.tone(700, 330, 0.09, "triangle", 0.05); },
  start() { this.tone(300, 900, 0.25, "sawtooth", 0.035); setTimeout(() => this.tone(600, 1600, 0.2, "sine", 0.04), 120); },
};

// ------------------------------------------------------------------ background
(function bg() {
  const cv = $("#bg"), g = cv.getContext("2d"); let W, H, P = [];
  const rs = () => { W = cv.width = innerWidth; H = cv.height = innerHeight; P = Array.from({ length: Math.min(130, (W * H) / 11000) }, () => ({ x: Math.random() * W, y: Math.random() * H, vx: (Math.random() - .5) * .3, vy: (Math.random() - .5) * .3, r: Math.random() * 1.6 + .3 })); };
  addEventListener("resize", rs); rs();
  (function loop(tm) {
    if (S.screen !== "play") {
      g.fillStyle = "#05060f"; g.fillRect(0, 0, W, H);
      const gr = g.createRadialGradient(W * .3, H * .4, 0, W * .3, H * .4, W * .7);
      gr.addColorStop(0, `rgba(0,229,255,${.07 + Math.sin(tm / 3000) * .02})`); gr.addColorStop(.5, "rgba(177,92,255,.04)"); gr.addColorStop(1, "transparent");
      g.fillStyle = gr; g.fillRect(0, 0, W, H);
      g.strokeStyle = "rgba(0,229,255,.05)"; g.lineWidth = 1; const gs = 60, off = (tm / 60) % gs;
      for (let x = -gs + off; x < W; x += gs) { g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke(); }
      for (const p of P) {
        p.x = (p.x + p.vx + W) % W; p.y = (p.y + p.vy + H) % H;
        g.fillStyle = "rgba(160,240,255,.7)"; g.beginPath(); g.arc(p.x, p.y, p.r, 0, 7); g.fill();
      }
      for (let i = 0; i < P.length; i++) for (let j = i + 1; j < P.length; j++) {
        const a = P[i], b = P[j], d = (a.x - b.x) ** 2 + (a.y - b.y) ** 2;
        if (d < 9000) { g.strokeStyle = `rgba(0,229,255,${.12 * (1 - d / 9000)})`; g.beginPath(); g.moveTo(a.x, a.y); g.lineTo(b.x, b.y); g.stroke(); }
      }
    }
    requestAnimationFrame(loop);
  })(0);
})();

// ------------------------------------------------------------------ i18n
function applyI18n() {
  $$("[data-t]").forEach((e) => (e.textContent = t(e.dataset.t)));
  $$("[data-tt]").forEach((e) => (e.title = t(e.dataset.tt)));
  $("#textIn").placeholder = t("typehere");
  const mm = $("#micMode"); mm.innerHTML = "";
  for (const [v, k] of [["handsfree", "handsfree"], ["ptt", "ptt"], ["off", "muted"]]) mm.append(h("option", { value: v }, t(k)));
  mm.value = S.micMode;
}

// ------------------------------------------------------------------ navigation
const SCREENS = ["menu", "characters", "editor", "voices", "models", "settings", "remote", "play"];
async function go(name) {
  if (name === "exit") { if (confirm(t("exit") + "?")) { try { await api("/api/shutdown", { method: "POST" }); } catch {} document.body.innerHTML = "<h1 style='text-align:center;margin-top:40vh;font-family:Orbitron;color:#00e5ff'>SADA · صدى — bye</h1>"; } return; }
  if (name === "play") return startPlay(S.persona?.id || S.settings.last_persona);
  if (S.screen === "play" && name !== "play") leavePlay();
  S.screen = name;
  SCREENS.forEach((s) => $("#" + s).classList.toggle("active", s === name));
  if (name === "characters") renderCards();
  if (name === "voices") renderVoices();
  if (name === "models") renderModels();
  if (name === "settings") renderSettings();
  if (name === "remote") renderRemote();
  if (name === "menu") { refreshMenu(); }
  setTimeout(() => { const f = $(`#${name} .mi, #${name} .card`); if (f && name === "menu") selectMi(f); }, 30);
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-go]");
  if (b) { unlockAudio(); b.dataset.go === "menu" || b.classList.contains("back") ? sfx.back() : sfx.select(); go(b.dataset.go); }
});
document.addEventListener("mouseover", (e) => { const b = e.target.closest(".mi,.card,.vtab"); if (b && !b.classList.contains("sel")) { if (b.classList.contains("mi")) selectMi(b); sfx.hover(); } });
function selectMi(el) { $$(".mi.sel").forEach((x) => x.classList.remove("sel")); el.classList.add("sel"); }
document.addEventListener("keydown", (e) => {
  const tag = (e.target.tagName || "").toLowerCase();
  const typing = ["input", "textarea", "select"].includes(tag);
  if (S.screen === "play") {
    if (e.key === "Escape") { togglePause(); e.preventDefault(); return; }
    if (e.code === "Space" && !typing && S.micMode === "ptt" && !e.repeat) { e.preventDefault(); pttDown(); }
    return;
  }
  if (typing) { if (e.key === "Escape") e.target.blur(); return; }
  const list = $$(`#${S.screen}.active .mi`);
  if (list.length && ["ArrowDown", "ArrowUp"].includes(e.key)) {
    e.preventDefault(); unlockAudio();
    let i = list.findIndex((x) => x.classList.contains("sel")); i = (i + (e.key === "ArrowDown" ? 1 : -1) + list.length) % list.length;
    selectMi(list[i]); sfx.hover(); return;
  }
  if (e.key === "Enter") { const s = $(`#${S.screen}.active .mi.sel`); if (s) { unlockAudio(); s.click(); } }
  if (e.key === "Escape" && S.screen !== "menu") { sfx.back(); go(S.screen === "editor" ? "characters" : "menu"); }
});
document.addEventListener("keyup", (e) => { if (S.screen === "play" && e.code === "Space" && S.micMode === "ptt") pttUp(); });

// ------------------------------------------------------------------ status
async function pollStatus() {
  try {
    const st = await api("/api/status");
    const b = st.brain; const dot = $("#brainDot");
    dot.className = "dot " + (b.status === "ready" ? "ok" : b.status === "error" ? "bad" : "");
    $("#brainText").textContent = `LFM3-Omni · ${t("st_" + b.status) || b.status}` + (b.error ? ` — ${b.error}` : "");
    $("#gpuText").textContent = b.backend ? b.backend.toUpperCase() : "";
    S.status = st;
  } catch { $("#brainText").textContent = "server offline"; }
}
setInterval(pollStatus, 4000);

function refreshMenu() {
  const p = S.personas.find((x) => x.id === (S.persona?.id || S.settings.last_persona)) || S.personas[0];
  $("#lastChar").textContent = p ? pname(p) : "";
}
const pname = (p) => (L() === "ar" ? p.name : p.name_en || p.name);
const ptag = (p) => (L() === "ar" ? p.tagline : p.tagline_en || p.tagline);

// ------------------------------------------------------------------ characters & scenes
let charTab = "chars";
function portrait(p) {
  const a = p.avatar || {};
  const box = h("div", { class: "portrait", style: `--pc:${a.color || "#00e5ff"}66` }, h("span", { class: "ph" }, "◌"));
  if (a.url) thumbFor(a.url, a.color, !!a.hologram).then((src) => { if (src) { box.innerHTML = ""; box.append(h("img", { src, alt: "" })); } }).catch(() => {});
  if (a.hologram) box.classList.add("holo");
  return box;
}
async function loadPersonas() { S.personas = await api("/api/personas"); }
async function renderCards() {
  await loadPersonas();
  $$("#charTabs .tab").forEach((b) => b.classList.toggle("sel", b.dataset.tab === charTab));
  const box = $("#charCards"); box.innerHTML = "";
  if (charTab === "scenes") return renderScenes(box);
  for (const p of S.personas) {
    const eng = S.engines.find((e) => e.id === p.voice?.engine);
    box.append(h("div", { class: "card", onclick: () => { sfx.select(); startPlay(p.id); } },
      portrait(p), h("h3", {}, pname(p)), h("p", {}, ptag(p) || ""),
      h("div", { class: "meta" }, h("span", { class: "tag" }, p.lang === "ar" ? "عربي" : "EN"),
        h("span", { class: "tag" }, eng ? (L() === "ar" ? eng.label_ar : eng.label).split("(")[0] : p.voice?.engine || ""),
        p.avatar?.hologram ? h("span", { class: "tag" }, "HOLO") : null),
      h("div", { class: "acts" },
        h("button", { class: "btn sm accent2", onclick: (e) => { e.stopPropagation(); startPlay(p.id); } }, "▶ " + t("talk")),
        h("button", { class: "btn sm", onclick: (e) => { e.stopPropagation(); openEditor(p); } }, "✎ " + t("edit")))));
  }
  box.append(h("div", { class: "card new", onclick: () => openEditor(null) }, "＋"));
}
$$("#charTabs .tab").forEach((b) => (b.onclick = () => { charTab = b.dataset.tab; sfx.select(); renderCards(); }));
$("#newChar").onclick = () => (charTab === "scenes" ? editScene(null) : openEditor(null));

async function renderScenes(box) {
  const scenes = await api("/api/scenes");
  for (const sc of scenes) {
    const ps = sc.members.map((id) => S.personas.find((p) => p.id === id)).filter(Boolean);
    const strip = h("div", { class: "scstrip" }, ...ps.map((p) => portrait(p)));
    box.append(h("div", { class: "card scene", onclick: () => { sfx.select(); startScene(sc.id); } }, strip,
      h("h3", {}, L() === "ar" ? sc.name : sc.name_en || sc.name), h("p", {}, (sc.scenario || "").slice(0, 140)),
      h("div", { class: "meta" }, ...ps.map((p) => h("span", { class: "tag" }, pname(p)))),
      h("div", { class: "acts" }, h("button", { class: "btn sm accent2", onclick: (e) => { e.stopPropagation(); startScene(sc.id); } }, "▶ " + t("talk")),
        h("button", { class: "btn sm", onclick: (e) => { e.stopPropagation(); editScene(sc); } }, "✎ " + t("edit")))));
  }
  box.append(h("div", { class: "card new", onclick: () => editScene(null) }, "＋"));
}
function editScene(sc) {
  const S2 = JSON.parse(JSON.stringify(sc || { name: "مشهد جديد", name_en: "New scene", members: S.personas.slice(0, 2).map((p) => p.id), scenario: "", banter: 1 }));
  const box = $("#charCards"); box.innerHTML = "";
  const picks = h("div", { class: "pickgrid" });
  const draw = () => {
    picks.innerHTML = "";
    for (const p of S.personas) {
      const on = S2.members.includes(p.id);
      picks.append(h("button", { class: "pick" + (on ? " sel" : ""), onclick: () => {
        if (on) S2.members = S2.members.filter((x) => x !== p.id); else if (S2.members.length < 4) S2.members.push(p.id); else toast("max 4");
        draw(); } }, portrait(p), h("span", {}, pname(p))));
    }
  };
  draw();
  box.append(h("div", { class: "box wide" }, h("h3", {}, "🎬 " + t("scenes")),
    h("div", { class: "two" }, field(t("name"), inp(S2.name, (v) => (S2.name = v))), field(t("name_en"), inp(S2.name_en, (v) => (S2.name_en = v)))),
    field(t("members") + " (2–4)", picks),
    field(t("scenario"), h("textarea", { oninput: (e) => (S2.scenario = e.target.value) }, S2.scenario || "")),
    field(`${t("banter")}`, sel([[0, "0"], [1, "1"], [2, "2"], [3, "3"]].map(([a, b]) => [String(a), b]), String(S2.banter ?? 1), (v) => (S2.banter = +v))),
    h("div", { style: "display:flex;gap:8px;flex-wrap:wrap" },
      h("button", { class: "btn accent admin", onclick: async () => {
        if (S2.members.length < 2) return toast("2+", true);
        const r = S2.id ? await api(`/api/scenes/${S2.id}`, { method: "PUT", json: S2 }) : await api("/api/scenes", { json: S2 });
        S2.id = r.id; toast(t("saved") + " ✓"); } }, t("save")),
      h("button", { class: "btn accent2", onclick: async () => { if (S.role !== "admin" && S2.id) return startScene(S2.id); const r = S2.id ? await api(`/api/scenes/${S2.id}`, { method: "PUT", json: S2 }) : await api("/api/scenes", { json: S2 }); startScene(r.id); } }, "▶ " + t("talk")),
      S2.id ? h("button", { class: "btn", onclick: async () => { await api(`/api/memory/scene-${S2.id}`, { method: "DELETE" }); toast("🧠 ✓"); } }, t("clearmem")) : null,
      S2.id ? h("button", { class: "btn danger", onclick: async () => { if (confirm(t("confirm_del"))) { await api(`/api/scenes/${S2.id}`, { method: "DELETE" }); renderCards(); } } }, t("delete")) : null,
      h("button", { class: "btn", onclick: () => renderCards() }, t("back")))));
}

// ------------------------------------------------------------------ editor
const LANGS = [["ar", "العربية"], ["en", "English"]];
const VLANGS = [["auto", "Auto / تلقائي"], ["ar", "Arabic"], ["en", "English"], ["en-gb", "British English"], ["fr", "French"], ["de", "German"], ["es", "Spanish"], ["tr", "Turkish"], ["zh", "Chinese"], ["ja", "Japanese"]];
const MOODS = ["neutral", "happy", "sad", "angry", "love", "fear"];
function blankPersona() {
  return { name: "شخصية جديدة", name_en: "New character", lang: "ar", tagline: "", tagline_en: "",
    avatar: { type: "3d", url: (S.avatars[0] || {}).url, color: "#00e5ff", hologram: false },
    brain: { provider: "lfm3-local", model: "", temperature: 0.7, max_tokens: 400, listen_direct: true },
    voice: { engine: "lfm3", voice: "female", lang: "auto", gender: "female", rate: 0, pitch: 0 },
    system_prompt: "", greeting: "" };
}
function field(label, input, cls = "f") { return h("label", { class: cls }, h("span", {}, label), input); }
function sel(options, value, onchange) {
  const s = h("select", { onchange: (e) => onchange(e.target.value) });
  for (const o of options) { const [v, l] = Array.isArray(o) ? o : [o, o]; s.append(h("option", { value: v, selected: v === value }, l)); }
  return s;
}
function inp(value, onchange, type = "text", extra = {}) { return h("input", { type, value: value ?? "", oninput: (e) => onchange(type === "number" || type === "range" ? +e.target.value : e.target.value), ...extra }); }
function chk(value, onchange) { return h("input", { type: "checkbox", checked: !!value, onchange: (e) => onchange(e.target.checked) }); }

async function voiceOptions(engine) {
  try { return await api(`/api/voices?engine=${encodeURIComponent(engine)}`); } catch { return []; }
}
function engineOptions() { return S.engines.map((e) => [e.id, (L() === "ar" ? e.label_ar : e.label) + (e.available ? "" : " ⚠")]); }

async function voicePicker(v, key, onchange) {
  // v = voice object (or alt), renders engine + voice selects
  const wrap = h("div", { class: "two" });
  const vsel = h("select");
  const fill = async () => {
    vsel.innerHTML = ""; vsel.append(h("option", {}, t("loading")));
    const list = await voiceOptions(v.engine);
    vsel.innerHTML = "";
    const groups = {};
    for (const x of list) { const g = x.cloned ? "★ cloned" : (x.lang || "*"); (groups[g] = groups[g] || []).push(x); }
    for (const [g, xs] of Object.entries(groups)) {
      const og = h("optgroup", { label: g });
      for (const x of xs) og.append(h("option", { value: x.id, selected: x.id === v.voice }, `${x.name}${x.gender ? " · " + x.gender : ""}`));
      vsel.append(og);
    }
    if (!list.find((x) => x.id === v.voice) && list.length) { v.voice = list[0].id; vsel.value = v.voice; }
    onchange && onchange();
  };
  vsel.onchange = () => { v.voice = vsel.value; const x = vsel.selectedOptions[0]; onchange && onchange(); };
  wrap.append(field(t("engine"), sel(engineOptions(), v.engine, (val) => { v.engine = val; v.voice = ""; fill(); })), field(t("voice"), vsel));
  fill();
  return wrap;
}

async function openEditor(p) {
  S.editing = JSON.parse(JSON.stringify(p || blankPersona()));
  const P = S.editing; P.avatar = P.avatar || {}; P.brain = P.brain || {}; P.voice = P.voice || {};
  $("#edTitle").textContent = p ? pname(p) : t("newchar");
  $("#edReset").style.display = p && p.builtin ? "" : "none";
  $("#edDel").style.display = p ? "" : "none";
  $("#edDup").style.display = p ? "" : "none";
  const F = $("#edForm"); F.innerHTML = "";
  // identity
  F.append(h("div", { class: "box" }, h("h3", {}, "🎭 " + t("name")),
    h("div", { class: "two" }, field(t("name"), inp(P.name, (v) => (P.name = v))), field(t("name_en"), inp(P.name_en, (v) => (P.name_en = v)))),
    field(t("tagline") + " (ع)", inp(P.tagline, (v) => (P.tagline = v))), field(t("tagline") + " (EN)", inp(P.tagline_en, (v) => (P.tagline_en = v))),
    field(t("lang"), sel(LANGS, P.lang, (v) => (P.lang = v)))));
  // avatar (3D only: VRM / GLB)
  const avBox = h("div", { class: "box" }, h("h3", {}, "🧍 " + t("avatar")));
  const avInner = h("div", { class: "f" });
  const prev = h("div", { class: "avprev" });
  const drawAv = () => {
    avInner.innerHTML = "";
    const A = P.avatar; A.type = "3d";
    if (!A.url && S.avatars[0]) A.url = S.avatars[0].url;
    const meta = S.avatars.find((x) => x.url === A.url) || {};
    avInner.append(
      field(t("model3d"), sel(S.avatars.map((a) => [a.url, (a.title || a.name) + (a.user ? " ★" : "") + (a.kind ? ` · ${a.kind}` : "")]), A.url, (v) => { A.url = v; drawAv(); })),
      h("div", { class: "hint" }, [meta.desc, meta.license && "License: " + meta.license, meta.author && "by " + meta.author].filter(Boolean).join(" · ")),
      h("div", { class: "two" }, field(t("color"), inp(A.color || "#00e5ff", (v) => { A.color = v; }, "color")),
        field(t("mood"), sel(MOODS, A.mood || "neutral", (v) => (A.mood = v)))),
      h("div", { class: "two" }, field(t("hologram"), chk(!!A.hologram, (v) => { A.hologram = v; drawAv(); }), "f row"),
        field(t("scale"), inp(A.scale || 1, (v) => (A.scale = v), "number", { min: 0.5, max: 1.6, step: 0.05 }))),
      h("label", { class: "btn sm" }, "⬆ VRM / GLB", h("input", { type: "file", accept: ".glb,.vrm", hidden: true, onchange: async (e) => {
        const fd = new FormData(); fd.append("file", e.target.files[0]);
        try { const r = await api("/api/avatars", { method: "POST", body: fd }); S.avatars = await api("/api/avatars"); A.url = r.url; drawAv(); toast("✓"); } catch (er) { toast(er.message, true); }
      } })));
    prev.innerHTML = ""; prev.append(portrait(P));
  };
  drawAv(); avBox.append(prev, avInner); F.append(avBox);
  // brain
  const brainBox = h("div", { class: "box" }, h("h3", {}, "🧠 " + t("brain")));
  const modelSel = h("select", { onchange: (e) => (P.brain.model = e.target.value) });
  const fillModels = async () => {
    modelSel.innerHTML = ""; modelSel.append(h("option", { value: "" }, "(default)"));
    try { const r = await api(`/api/providers/${P.brain.provider}/models`); for (const m of r.models) modelSel.append(h("option", { value: m, selected: m === P.brain.model }, m)); } catch {}
  };
  brainBox.append(
    h("div", { class: "two" }, field(t("provider"), sel(S.settings.providers.map((x) => [x.id, x.name]), P.brain.provider || "lfm3-local", (v) => { P.brain.provider = v; P.brain.model = ""; fillModels(); })), field(t("model"), modelSel)),
    h("div", { class: "two" }, field(`${t("temperature")} (${P.brain.temperature ?? 0.7})`, inp(P.brain.temperature ?? 0.7, (v) => (P.brain.temperature = v), "range", { min: 0, max: 1.5, step: 0.05 })),
      field(t("maxtokens"), inp(P.brain.max_tokens ?? 400, (v) => (P.brain.max_tokens = v), "number", { min: 50, max: 4000, step: 50 }))),
    field(t("listen"), chk(P.brain.listen_direct !== false, (v) => (P.brain.listen_direct = v)), "f row"),
    field(t("sttlock"), chk(!!P.stt_lang_lock, (v) => (P.stt_lang_lock = v)), "f row"));
  fillModels(); F.append(brainBox);
  // voice
  const vBox = h("div", { class: "box" }, h("h3", {}, "🔊 " + t("voice")), h("div", { class: "hint" }, t("native_note")));
  vBox.append(await voicePicker(P.voice, "voice"));
  vBox.append(h("div", { class: "two" }, field(t("lang"), sel(VLANGS, P.voice.lang || "auto", (v) => (P.voice.lang = v))),
    field("♀/♂", sel([["female", "female"], ["male", "male"]], P.voice.gender || "female", (v) => (P.voice.gender = v)))),
    h("div", { class: "two" }, field(`${t("rate")} %`, inp(P.voice.rate || 0, (v) => (P.voice.rate = v), "number", { min: -50, max: 80, step: 5 })),
      field(`${t("pitch")} Hz`, inp(P.voice.pitch || 0, (v) => (P.voice.pitch = v), "number", { min: -40, max: 40, step: 2 }))));
  // alt voice
  P.voice.alt = P.voice.alt || { engine: "", voice: "", lang: P.lang === "ar" ? "en" : "ar" };
  const altWrap = h("div", { class: "f" });
  const drawAlt = async () => {
    altWrap.innerHTML = "";
    altWrap.append(field(t("alt"), sel([["", t("none")], ...engineOptions()], P.voice.alt.engine || "", (v) => { P.voice.alt.engine = v; P.voice.alt.voice = ""; drawAlt(); })));
    if (P.voice.alt.engine) {
      altWrap.append(await voicePicker(P.voice.alt, "alt"), field(t("lang"), sel([["ar", "Arabic"], ["en", "English"]], P.voice.alt.lang || "en", (v) => (P.voice.alt.lang = v))));
    }
  };
  drawAlt(); vBox.append(altWrap); F.append(vBox);
  // character card (role-play)
  F.append(h("div", { class: "box" }, h("h3", {}, "🃏 " + t("card")),
    field(t("personality"), h("textarea", { class: "sm", oninput: (e) => (P.personality = e.target.value) }, P.personality || "")),
    field(t("scenario"), h("textarea", { class: "sm", oninput: (e) => (P.scenario = e.target.value) }, P.scenario || "")),
    field(t("examples"), h("textarea", { class: "sm", placeholder: "USER: …\nCHAR: …", oninput: (e) => (P.example_dialogue = e.target.value) }, P.example_dialogue || "")),
    field(t("roleplay"), chk(P.roleplay !== false, (v) => (P.roleplay = v)), "f row")));
  // memory
  const memBox = h("div", { class: "box" }, h("h3", {}, "🧠 " + t("memory")), field(t("memoryon"), chk(P.memory !== false, (v) => (P.memory = v)), "f row"));
  if (P.id) {
    const mm = await api(`/api/memory/${P.id}`).catch(() => ({ summary: "", facts: [], turns: [] }));
    const sumT = h("textarea", { class: "sm" }, mm.summary || ""); const facT = h("textarea", { class: "sm" }, (mm.facts || []).join("\n"));
    memBox.append(h("div", { class: "hint" }, `${(mm.turns || []).length} ${t("turnsaved")}`), field(t("summary"), sumT), field(t("facts"), facT),
      h("div", { style: "display:flex;gap:6px;flex-wrap:wrap" },
        h("button", { class: "btn sm accent", onclick: async () => { await api(`/api/memory/${P.id}`, { method: "PUT", json: { summary: sumT.value, facts: facT.value.split("\n").map((x) => x.trim()).filter(Boolean) } }); toast(t("saved")); } }, t("save")),
        h("button", { class: "btn sm", onclick: async () => { toast("…"); const r = await api(`/api/memory/${P.id}/summarize`, { method: "POST" }); sumT.value = r.summary || ""; facT.value = (r.facts || []).join("\n"); toast("✓"); } }, t("summarize")),
        h("button", { class: "btn sm danger", onclick: async () => { if (confirm(t("confirm_del"))) { await api(`/api/memory/${P.id}`, { method: "DELETE" }); sumT.value = ""; facT.value = ""; toast("✓"); } } }, t("clearmem"))));
  }
  F.append(memBox);
  // prompt
  F.append(h("div", { class: "box wide" }, h("h3", {}, "📜 " + t("prompt")),
    field("", h("textarea", { oninput: (e) => (P.system_prompt = e.target.value) }, P.system_prompt || "")),
    field(t("greeting"), inp(P.greeting, (v) => (P.greeting = v)))));
  S.screen = "editor"; SCREENS.forEach((s) => $("#" + s).classList.toggle("active", s === "editor"));
}
function cleanEditing() { const P = S.editing; if (P.voice.alt && !P.voice.alt.engine) delete P.voice.alt; return P; }
$("#edSave").onclick = async () => {
  try {
    const P = cleanEditing();
    const r = P.id ? await api(`/api/personas/${P.id}`, { method: "PUT", json: P }) : await api("/api/personas", { json: P });
    S.editing.id = r.id; await loadPersonas(); toast(t("saved") + " ✓"); sfx.select();
  } catch (e) { toast(e.message, true); }
};
$("#edDup").onclick = async () => { const P = { ...cleanEditing(), id: null, builtin: false, name: S.editing.name + " 2", name_en: (S.editing.name_en || "") + " 2" }; const r = await api("/api/personas", { json: P }); await loadPersonas(); openEditor(r); toast("✓"); };
$("#edDel").onclick = async () => { if (!confirm(t("confirm_del"))) return; await api(`/api/personas/${S.editing.id}`, { method: "DELETE" }); go("characters"); };
$("#edReset").onclick = async () => { await api(`/api/personas/${S.editing.id}/reset`, { method: "POST" }); await loadPersonas(); openEditor(S.personas.find((x) => x.id === S.editing.id)); toast("✓"); };
$("#edPlay").onclick = async () => { await $("#edSave").onclick(); if (S.editing.id) startPlay(S.editing.id); };
$("#edTest").onclick = () => { const v = S.editing.voice; previewVoice(v.engine === "lfm3-native" ? "lfm3" : v.engine, v.voice, v.lang === "auto" ? S.editing.lang : v.lang, S.editing.greeting, v); };

// ------------------------------------------------------------------ voice preview
const previewPlayer = new Player();
async function previewVoice(engine, voice, lang, text, v = {}) {
  await unlockAudio();
  toast("🔊 " + t("loading"));
  try {
    const blob = await api("/api/tts/preview", { json: { engine, voice, lang, text: text || "", rate: v.rate || 0, pitch: v.pitch || 0 } });
    await previewPlayer.playBlob(blob);
  } catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------------ voices screen
let vTab = "clone";
async function renderVoices() {
  S.engines = await api("/api/engines");
  const tabs = $("#vTabs"); tabs.innerHTML = "";
  const tab = (id, label, sub) => h("button", { class: "vtab" + (vTab === id ? " sel" : ""), onclick: () => { vTab = id; sfx.select(); renderVoices(); } }, label, h("small", {}, sub || ""));
  tabs.append(tab("clone", "🧬 " + t("clone"), "Qwen3 · Chatterbox · SILMA · ElevenLabs"), tab("library", "★ " + t("library"), ""));
  for (const e of S.engines) if (e.id !== "lfm3-native") tabs.append(tab(e.id, (L() === "ar" ? e.label_ar : e.label), (e.available ? "● " : "○ ") + (e.note || "")));
  const M = $("#vMain"); M.innerHTML = "";
  if (vTab === "clone") return renderClone(M);
  if (vTab === "library") return renderLibrary(M);
  const e = S.engines.find((x) => x.id === vTab);
  M.append(h("div", { class: "box" }, h("h3", {}, L() === "ar" ? e.label_ar : e.label), h("div", { class: "hint" }, e.note), e.available ? "" : h("div", { class: "hint", style: "color:var(--warn)" }, "⚠ " + (e.note || ""))));
  const tools = h("div", { class: "two" }); const q = h("input", { type: "text", placeholder: t("search") });
  const lf = h("select"); [["", t("all")], ["ar", "Arabic"], ["en", "English"]].forEach(([v, l]) => lf.append(h("option", { value: v }, l)));
  tools.append(q, lf); M.append(tools);
  const list = h("div", { class: "vlist" }, t("loading")); M.append(list);
  const voices = await voiceOptions(e.id);
  const draw = () => {
    list.innerHTML = "";
    const qq = q.value.toLowerCase(), ll = lf.value;
    for (const v of voices) {
      if (qq && !(`${v.id} ${v.name} ${v.lang}`.toLowerCase().includes(qq))) continue;
      if (ll && !(v.lang || "").toLowerCase().startsWith(ll) && v.lang !== "*") continue;
      const lang = (v.lang && v.lang !== "*") ? v.lang : (ll || "ar");
      list.append(h("div", { class: "vitem" }, h("button", { class: "play", onclick: () => previewVoice(e.id, v.id, lang) }, "▶"),
        h("div", { class: "vn" }, h("b", {}, v.name), h("small", {}, `${v.lang || ""} ${v.gender || ""} ${v.tags || ""}`))));
    }
  };
  q.oninput = draw; lf.onchange = draw; draw();
}

const READ_AR = "السلام عليكم، هذا تسجيل لصوتي عشان أسوي نسخة منه. أحب القهوة الصباحية والجلسات الهادية، وأتكلم بشكل طبيعي وواضح بدون استعجال.";
const READ_EN = "Hello, this is a recording of my voice for cloning. I enjoy quiet mornings, a good coffee, and speaking clearly at a natural pace.";
function renderClone(M) {
  const st = { name: "", lang: "ar", gender: "male", transcript: "", consent: false, blob: null };
  const recBtn = h("button", { class: "recbtn" }, "● " + t("record")); const secs = h("div", { class: "hint" }, "");
  const preview = h("div"); const read = h("div", { class: "readtext" }, READ_AR);
  let rec = null, timer = null;
  recBtn.onclick = async () => {
    await unlockAudio();
    if (!rec) {
      rec = new Recorder(); try { await rec.start(); } catch (e) { toast(e.message, true); rec = null; return; }
      recBtn.classList.add("on"); recBtn.textContent = "■ " + t("stop");
      timer = setInterval(() => (secs.textContent = rec.seconds.toFixed(1) + " s  (8–20 s)"), 200);
    } else {
      clearInterval(timer); const b = await rec.stop(); rec = null; recBtn.classList.remove("on"); recBtn.textContent = "● " + t("record");
      setRef(b);
    }
  };
  const setRef = async (blob) => {
    try {
      const mono = await blobToMono(blob, 24000); st.blob = encodeWav(mono, 24000);
      secs.textContent = (mono.length / 24000).toFixed(1) + " s ✓";
      preview.innerHTML = ""; preview.append(h("audio", { controls: true, src: URL.createObjectURL(st.blob) }));
    } catch (e) { toast("audio decode: " + e.message, true); }
  };
  const tr = h("textarea", { oninput: (e) => (st.transcript = e.target.value), placeholder: "auto" });
  const box = h("div", { class: "box" }, h("h3", {}, "🧬 " + t("clone")),
    h("div", { class: "two" }, field(t("name"), inp("", (v) => (st.name = v))),
      field(t("lang"), sel([["ar", "العربية"], ["en", "English"], ["fr", "French"], ["de", "German"], ["es", "Spanish"]], "ar", (v) => { st.lang = v; read.textContent = v === "ar" ? READ_AR : READ_EN; }))),
    field("♀/♂", sel([["male", "male"], ["female", "female"]], "male", (v) => (st.gender = v))),
    h("div", { class: "hint" }, t("readthis")), read,
    h("div", { style: "display:flex;gap:16px;align-items:center;flex-wrap:wrap" }, recBtn,
      h("label", { class: "btn" }, "⬆ " + t("upload"), h("input", { type: "file", accept: "audio/*,video/*", hidden: true, onchange: (e) => e.target.files[0] && setRef(e.target.files[0]) })), secs),
    preview,
    field(t("transcript"), tr),
    h("label", { class: "f row" }, chk(false, (v) => (st.consent = v)), h("span", {}, t("consent"))),
    h("button", { class: "btn accent", onclick: async () => {
      if (!st.blob) return toast("🎙 " + t("record"), true);
      if (!st.consent) return toast(t("consent"), true);
      const fd = new FormData(); fd.append("name", st.name || "My voice"); fd.append("lang", st.lang); fd.append("gender", st.gender);
      fd.append("transcript", tr.value.trim()); fd.append("consent", "1"); fd.append("file", st.blob, "ref.wav");
      try { await api("/api/voices/clone", { method: "POST", body: fd }); toast(t("saved") + " ✓"); vTab = "library"; renderVoices(); } catch (e) { toast(e.message, true); }
    } }, t("save")));
  M.append(box, h("div", { class: "box" }, h("h3", {}, "ℹ"), h("div", { class: "hint", html:
    "• <b>Qwen3-TTS</b> (GPU, llama.cpp): EN/ZH/JA/KO/DE/FR/ES/IT/PT/RU — fast.<br>• <b>Chatterbox Multilingual</b>: Arabic + 22 languages (install pack in Models &amp; engines).<br>• <b>SILMA</b>: Arabic Fusha + English (experimental pack).<br>• <b>ElevenLabs</b>: uploads the sample to your ElevenLabs account (API key)." })));
}
async function renderLibrary(M) {
  const lib = await api("/api/library");
  const list = h("div", { class: "vlist" });
  if (!lib.length) list.append(h("div", { class: "hint" }, t("noclone")));
  const cloneEngines = S.engines.filter((e) => e.clone);
  for (const v of lib) {
    const engSel = sel(cloneEngines.map((e) => [e.id, (e.available ? "" : "⚠ ") + (L() === "ar" ? e.label_ar : e.label)]), v.lang === "ar" ? "chatterbox" : "qwen3", () => {});
    list.append(h("div", { class: "vitem", style: "flex-wrap:wrap" },
      h("button", { class: "play", title: "ref", onclick: async () => previewPlayer.playBlob(await api(`/api/voices/${v.id}/ref`)) }, "◎"),
      h("div", { class: "vn" }, h("b", {}, v.name), h("small", {}, `${v.lang} · ${v.gender || ""} · ${(v.transcript || "").slice(0, 50)}`)),
      h("div", { style: "display:flex;gap:6px;width:100%" }, engSel,
        h("button", { class: "btn sm", onclick: () => previewVoice(engSel.value, v.id, v.lang) }, "▶ " + t("test")),
        h("button", { class: "btn sm danger", onclick: async () => { if (confirm(t("confirm_del"))) { await api(`/api/voices/${v.id}`, { method: "DELETE" }); renderVoices(); } } }, "🗑"))));
  }
  M.append(h("div", { class: "box" }, h("h3", {}, "★ " + t("library")), h("div", { class: "hint" }, t("clone_engines") + " " + cloneEngines.map((e) => e.label.split("(")[0]).join(" · "))), list);
}

// ------------------------------------------------------------------ models & engines
async function renderModels() {
  const B = $("#modelsBody"); B.innerHTML = t("loading");
  await pollStatus(); S.engines = await api("/api/engines"); S.settings = await api("/api/settings");
  const s = S.settings, st = S.status || {};
  B.innerHTML = "";
  const L3 = s.llama;
  B.append(h("div", { class: "box" }, h("h3", {}, "🧠 LFM3-Omni-2B"),
    h("div", { class: "hint" }, `${t("modelstatus")}: ${st.brain?.status} ${st.brain?.backend || ""} ${st.brain?.error || ""}`),
    h("div", { class: "hint" }, `llama-server: ${st.llama_bin || "—"}`), h("div", { class: "hint" }, `ffmpeg: ${st.ffmpeg || "—"}`),
    h("div", { class: "two" }, field(t("backend"), sel([["vulkan", "GPU · Vulkan (AMD)"], ["cpu", "CPU"]], L3.backend, (v) => (L3.backend = v))),
      field("GPU layers", inp(L3.ngl, (v) => (L3.ngl = v), "number"))),
    h("div", { class: "two" }, field("context", inp(L3.ctx, (v) => (L3.ctx = v), "number", { step: 1024 })), field("GGUF", inp(L3.model, (v) => (L3.model = v)))),
    field("mmproj", inp(L3.mmproj, (v) => (L3.mmproj = v))),
    h("div", { style: "display:flex;gap:8px" },
      h("button", { class: "btn accent", onclick: async () => { await api("/api/settings", { method: "PUT", json: { llama: L3 } }); toast(t("restart") + "…"); } }, t("save") + " + " + t("restart")),
      h("button", { class: "btn", onclick: async () => { await api("/api/brain/restart", { method: "POST" }); toast(t("restart") + "…"); } }, "⟲ " + t("restart")))));
  // providers
  const pb = h("div", { class: "box" }, h("h3", {}, "🔌 " + t("providers")), h("div", { class: "hint" }, "Any OpenAI-compatible server: Ollama, LM Studio, your llama-server stack, OpenRouter, OpenAI…"));
  for (const p of s.providers) {
    const res = h("small", { class: "hint" });
    pb.append(h("div", { class: "eng" }, h("div", { class: "en" }, h("b", {}, p.name),
      h("div", { class: "two" }, inp(p.base_url, (v) => (p.base_url = v)), inp(p.model, (v) => (p.model = v), "text", { placeholder: "model (optional)" })),
      p.type === "lfm3" ? "" : h("div", { class: "two" }, inp(p.api_key, (v) => (p.api_key = v), "password", { placeholder: "API key (optional)" }),
        h("label", { class: "f row" }, chk(p.vision, (v) => (p.vision = v)), h("span", {}, t("vision")))), res),
      h("button", { class: "btn sm", onclick: async () => { res.textContent = "…"; await api("/api/settings", { method: "PUT", json: { providers: s.providers } }); const r = await api(`/api/providers/${p.id}/models`); res.textContent = r.models.length ? "✓ " + r.models.slice(0, 6).join(", ") : "✗ not reachable"; } }, t("testmodels"))));
  }
  pb.append(h("button", { class: "btn", onclick: () => { s.providers.push({ id: "p" + Date.now().toString(36), name: "New provider", type: "openai", base_url: "http://127.0.0.1:8000/v1", model: "", api_key: "", vision: false }); S.settings = s; api("/api/settings", { method: "PUT", json: { providers: s.providers } }).then(renderModels); } }, "＋"),
    h("button", { class: "btn accent", onclick: async () => { await api("/api/settings", { method: "PUT", json: { providers: s.providers } }); toast(t("saved")); } }, t("save")));
  B.append(pb);
  // stt
  B.append(h("div", { class: "box" }, h("h3", {}, "👂 " + t("stt")),
    field(t("engine"), sel([["lfm3", "LFM3-Omni ASR (GPU, AR/EN)"], ["whisper", "faster-whisper (CPU)"]], s.stt.engine, (v) => (s.stt.engine = v))),
    field("Whisper model", sel(["large-v3-turbo", "large-v3", "medium", "small", "base"], s.stt.whisper_model, (v) => (s.stt.whisper_model = v))),
    h("div", { class: "hint" }, "LFM3 ASR runs on the GPU inside the same model. Whisper large-v3-turbo is a strong alternative for noisy Arabic (first use downloads ~1.6GB)."),
    h("button", { class: "btn accent", onclick: async () => { await api("/api/settings", { method: "PUT", json: { stt: s.stt } }); toast(t("saved")); } }, t("save"))));
  // tts engines
  const eb = h("div", { class: "box wide" }, h("h3", {}, "🔊 " + t("engines")));
  for (const e of S.engines) {
    const acts = h("div", { style: "display:flex;gap:6px;flex-wrap:wrap" });
    if (e.pack) {
      const gpu = h("input", { type: "checkbox", checked: true });
      acts.append(h("label", { class: "f row" }, gpu, h("span", {}, t("installgpu"))),
        h("button", { class: "btn sm accent", disabled: e.installing, onclick: async () => { await api(`/api/packs/${e.pack}/install`, { json: { gpu: gpu.checked } }); toast(t("install") + "…"); setTimeout(renderModels, 800); } }, t("install")),
        h("button", { class: "btn sm", onclick: async () => { const r = await api(`/api/packs/${e.pack}/log`); modal(r.log || "(empty)"); } }, t("viewlog")));
    }
    if (e.id === "kokoro" || e.id === "qwen3") acts.append(h("button", { class: "btn sm", onclick: async () => { await api(`/api/engines/${e.id}/download`, { method: "POST" }); toast(t("download") + "…"); } }, "⬇ " + t("download")));
    eb.append(h("div", { class: "eng" }, h("span", { class: "pill " + (e.available ? "ok" : "no") }, e.available ? "ON" : "OFF"),
      h("div", { class: "en" }, h("b", {}, (L() === "ar" ? e.label_ar : e.label) + (e.clone ? "  🧬" : "")), h("small", {}, e.note)), acts));
  }
  B.append(eb);
}

// ------------------------------------------------------------------ settings
function renderSettings() {
  const s = S.settings, A = s.audio, K = s.keys; const B = $("#settingsBody"); B.innerHTML = "";
  const U = (s.ui = s.ui || {});
  B.append(h("div", { class: "box" }, h("h3", {}, "🖥 " + t("ui")),
    field(t("uilang"), sel([["ar", "العربية"], ["en", "English"]], s.ui_lang, (v) => { s.ui_lang = v; })),
    field(t("devmode"), chk(U.dev, (v) => (U.dev = v)), "f row"),
    field(t("choices"), chk(U.choices !== false, (v) => (U.choices = v)), "f row"),
    field(t("holoall"), chk(U.hologram_all, (v) => (U.hologram_all = v)), "f row"),
    field(t("quality"), sel([["high", "High"], ["medium", "Medium"], ["low", "Low (laptop / phone)"]], U.quality || "high", (v) => (U.quality = v))),
    field(t("subtitles"), chk(A.subtitles, (v) => (A.subtitles = v)), "f row"),
    field(t("sfx"), chk(A.sfx, (v) => (A.sfx = v)), "f row")));
  B.append(h("div", { class: "box" }, h("h3", {}, "🎤"),
    field(t("interrupt"), chk(A.interrupt, (v) => (A.interrupt = v)), "f row"),
    field(`${t("vad")} (${A.vad_threshold})`, inp(A.vad_threshold, (v) => (A.vad_threshold = v), "range", { min: 0.2, max: 0.95, step: 0.05 })),
    field(t("silence"), inp(A.silence_ms, (v) => (A.silence_ms = v), "number", { min: 250, max: 3000, step: 50 })),
    field(t("smartturn"), chk(A.smart_turn !== false, (v) => (A.smart_turn = v)), "f row"),
    field(t("turnwait"), inp(A.turn_wait_ms ?? 1800, (v) => (A.turn_wait_ms = v), "number", { min: 0, max: 5000, step: 100 })),
    field(t("bargems"), inp(A.barge_ms ?? 450, (v) => (A.barge_ms = v), "number", { min: 150, max: 2000, step: 50 })),
    h("div", { class: "hint" }, "Headphones avoid echo. With speakers, keep echo-cancellation on (default) or raise sensitivity.")));
  B.append(h("div", { class: "box" }, h("h3", {}, "🔑 " + t("keys")),
    field("ElevenLabs API key", inp(K.elevenlabs, (v) => (K.elevenlabs = v), "password")),
    field("OpenAI-compatible TTS URL (…/v1)", inp(K.openai_tts_base, (v) => (K.openai_tts_base = v))),
    h("div", { class: "two" }, field("TTS key", inp(K.openai_tts_key, (v) => (K.openai_tts_key = v), "password")), field("TTS model", inp(K.openai_tts_model, (v) => (K.openai_tts_model = v))))));
}
$("#setSave").onclick = async () => {
  S.settings = await api("/api/settings", { method: "PUT", json: S.settings });
  setLang(S.settings.ui_lang); applyI18n(); renderSettings(); mic.setSensitivity(S.settings.audio.vad_threshold, S.settings.audio.silence_ms, S.settings.audio.barge_ms);
  if (stage) stage.quality(S.settings.ui.quality || "high"); toast(t("saved") + " ✓");
};
$("#langBtn").onclick = async () => { S.settings.ui_lang = L() === "ar" ? "en" : "ar"; await api("/api/settings", { method: "PUT", json: { ui_lang: S.settings.ui_lang } }); setLang(S.settings.ui_lang); applyI18n(); refreshMenu(); };

// ------------------------------------------------------------------ phone & friends (Tailscale serve / funnel)
import("/vendor/qr/qrcode.mjs").then((m) => (window.__qr = m.qrcode)).catch(() => {});
function qrSvg(text) {
  if (!window.__qr) return h("div", { class: "hint" }, text);
  const q = window.__qr(0, "M"); q.addData(text); q.make();
  const d = h("div", { class: "qr", html: q.createSvgTag({ cellSize: 5, margin: 2, scalable: true }) });
  return d;
}
async function renderRemote(extra) {
  const B = $("#remoteBody"); B.innerHTML = t("loading");
  let st;
  try { st = await api("/api/remote"); } catch (e) { B.textContent = e.message; return; }
  B.innerHTML = "";
  const modeBox = h("div", { class: "box" }, h("h3", {}, "🌐 " + t("remote")));
  if (!st.installed) modeBox.append(h("div", { class: "hint", style: "color:var(--warn)" }, t("rm_notinstalled")));
  for (const m of ["off", "tailnet", "public"]) {
    modeBox.append(h("button", { class: "mi" + (st.mode === m ? " sel" : ""), disabled: !st.installed && m !== "off", onclick: async () => {
      toast("…"); const r = await api("/api/remote", { json: { mode: m } }).catch((e) => ({ log: e.message }));
      renderRemote(r);
    } }, h("span", { class: "ico" }, m === "off" ? "⛔" : m === "tailnet" ? "🔒" : "🌍"), h("span", {}, t("rm_" + m))));
  }
  modeBox.append(h("label", { class: "f row" }, chk(st.guests, async (v) => { await api("/api/remote", { json: { guests: v } }); }), h("span", {}, t("rm_guests"))),
    h("div", { class: "hint" }, t("rm_note_public")));
  if (extra?.action_link) modeBox.append(h("div", { class: "hint", style: "color:var(--warn)" }, t("rm_action")), h("a", { class: "phone", href: extra.action_link, target: "_blank" }, extra.action_link));
  if (extra?.log && !extra.ok) modeBox.append(h("pre", { class: "hint", style: "white-space:pre-wrap;direction:ltr;text-align:left" }, extra.log));
  B.append(modeBox);
  if (st.url && st.mode !== "off") {
    const mine = st.url + "/?key=" + encodeURIComponent(st.admin_key);
    B.append(h("div", { class: "box" }, h("h3", {}, "📱 " + t("rm_mine")), h("div", { class: "hint" }, t("rm_scan")), qrSvg(mine),
      h("a", { class: "phone", href: st.url, target: "_blank" }, st.url)));
    if (st.guests) B.append(h("div", { class: "box" }, h("h3", {}, "👥 " + t("rm_friends")), qrSvg(st.url),
      h("div", { class: "pinbig" }, st.guest_pin), h("div", { class: "hint" }, t("rm_pin") + " · " + (st.mode === "public" ? t("rm_public") : t("rm_tailnet"))),
      h("button", { class: "btn", onclick: async () => { await api("/api/remote", { json: { regenerate: true } }); renderRemote(); } }, "♻ " + t("rm_regen"))));
  }
}

// ================================================================== PLAY
const player = new Player();
let stage = null;
function getStage() {
  if (!stage) { stage = new Stage($("#stage3d")); stage.quality(S.settings.ui?.quality || "high"); }
  return stage;
}
player.resolveOut = (who) => (stage && (stage.get(who) || stage.get(S.cast?.[0]))?.input) || null;
player.onclip = (who) => { if (stage) stage.setActive(who); const n = castName(who); if (S.scene && n) $("#whoSpeaking").textContent = n; };
player.onstart = () => { S.playStart = performance.now(); mic.setAgentTalking(true); if (S.state !== "listening") setState("speaking"); };
player.onend = () => { mic.setAgentTalking(false); S.barge = false; duck(false); if (S.state === "speaking") setState("idle"); };
// Barge-in (LiveKit-style): while the character talks, speech first only ducks its volume; it is a real
// interruption only after barge_ms of confirmed speech. Noise / a cough / echo -> volume comes back.
const mic = new Mic({
  onStart: () => {
    S.userSpeaking = true;
    if (player.playing) {
      if (S.settings.audio.interrupt) { S.barge = true; duck(true); }
      return;
    }
    wsSend({ t: "speech_start" });
    setState("listening");
  },
  onRealStart: () => {
    if (!S.barge) return;
    S.barge = false;
    if (player.playing) { player.stop(); wsSend({ t: "cancel" }); }
    duck(false); wsSend({ t: "speech_start" }); setState("listening");
  },
  onEnd: (f32, ptt) => {
    S.userSpeaking = false;
    if (ptt) return sendAudio(f32, true);
    if (S.barge || (player.playing && !S.settings.audio.interrupt)) { S.barge = false; duck(false); return; }
    sendAudio(f32);
  },
  onMisfire: () => {
    S.userSpeaking = false;
    if (S.barge) { S.barge = false; duck(false); return; }
    wsSend({ t: "speech_misfire" });
    if (S.state === "listening") setState("idle");
  },
  onLevel: (lv, speech) => { $("#micBtn").style.setProperty("--lv", 1 + Math.min(0.4, lv * 4)); $("#micBtn").classList.toggle("hot", !!speech); dev.vad = speech ? 1 : 0; },
});

function setState(s) {
  S.state = s;
  const c = $("#stateChip"); c.className = "state " + s; c.textContent = t(s);
  if (stage && (s === "listening" || s === "idle")) stage.setActive(null);
}
function wsSend(m) { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(m)); }
function connectWS() {
  return new Promise((res) => {
    if (S.ws && S.ws.readyState === 1) return res();
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`); S.ws = ws;
    ws.onopen = () => { player.turn = -1; wsSend({ t: "dev", on: !!S.settings.ui?.dev }); res(); };
    clearInterval(S.pingT); S.pingT = setInterval(() => wsSend({ t: "ping" }), 20000);   // keep proxies / Funnel from idling the socket
    ws.onmessage = (ev) => onServer(JSON.parse(ev.data));
    ws.onclose = () => { S.ws = null; if (S.screen === "play") setTimeout(async () => { await connectWS(); wsSend({ t: "start", persona: S.scene ? null : S.persona.id, scene: S.scene?.id, greet: false }); }, 1500); };
  });
}
const castName = (who) => { const p = S.castPersonas?.find((x) => x.id === who); return p ? pname(p) : ""; };

let subTimer;
function showSub(text, append = false) {
  if (!S.settings.audio.subtitles) return;
  const el = $("#subs"); S.turnText = append ? S.turnText + text : text;
  let shown = S.turnText.length > 260 ? "…" + S.turnText.slice(-260) : S.turnText;
  shown = esc(shown).replace(/\*([^*]{1,80})\*/g, '<i class="act">$1</i>');
  const who = S.scene && S.subWho ? `<b class="sname">${esc(castName(S.subWho))}:</b> ` : "";
  el.innerHTML = shown ? `<span>${who}${shown}</span>` : "";
  clearTimeout(subTimer);
}
function logMsg(role, text, atts = [], who = null) {
  const m = h("div", { class: "msg " + role }, who ? h("b", { class: "sname" }, castName(who) + ": ") : null, h("span", { class: "mt" }, text));
  for (const a of atts) m.append(a.kind === "image" ? h("img", { src: a.url }) : a.kind === "video" ? h("video", { src: a.url, controls: true }) : h("audio", { src: a.url, controls: true }));
  $("#log").append(m); $("#log").scrollTop = 1e9; return m;
}
let curMsg = null;
function onServer(m) {
  devLog(m);
  switch (m.t) {
    case "ready":
      if (m.history?.length) for (const x of m.history) logMsg(x.role === "user" ? "u" : "a", x.content, [], S.scene && x.role !== "user" ? whoByName(x.name) : null);
      $("#memChip").textContent = m.memory?.summary || m.memory?.turns ? "🧠 " + (m.memory.turns || 0) : "";
      break;
    case "status": if (m.s === "thinking") setState("thinking"); else if (m.s === "idle" && !player.playing && S.state !== "listening") setState("idle"); break;
    case "user": $("#userSubs").textContent = m.text ? "🗣 " + m.text : ""; if (curMsg && curMsg.dataset.pending) { curMsg.querySelector(".mt").textContent = m.text; delete curMsg.dataset.pending; } else logMsg("u", m.text); break;
    case "speaker": S.subWho = m.who; S.aMsg = logMsg("a", "", [], S.scene ? m.who : null); showSub(""); clearChoices(); if (!S.scene && stage) stage.setActive(m.who); break;
    case "delta":
      if (!S.aMsg) S.aMsg = logMsg("a", "");
      showSub(m.text, true); S.aMsg.querySelector(".mt").textContent += m.text; break;
    case "mood": stage?.get(m.who || S.cast?.[0])?.setMood(m.mood); break;
    case "gesture": stage?.get(m.who || S.cast?.[0])?.gesture(m.g); break;
    case "hold": if (S.state !== "speaking") setState("listening"); break;
    case "nohear": if (curMsg && curMsg.dataset.pending) { curMsg.remove(); curMsg = null; } $("#userSubs").textContent = ""; toast(t("nohear")); break;
    case "brain": toast(m.s === "restarting" ? t("brain_restart") : m.s === "ready" ? "🧠 ✓" : "🧠 ✗", m.s !== "ready"); break;
    case "audio": player.enqueueClip(m.turn, b64ToBytes(m.b64), m.who); break;
    case "pcm": player.enqueuePCM(m.turn, b64ToBytes(m.b64), m.rate || 24000, m.who); break;
    case "done": S.aMsg = null; subTimer = setTimeout(() => { if (!player.playing) $("#subs").innerHTML = ""; }, 7000); break;
    case "choices": showChoices(m.items); break;
    case "metrics": dev.turns.push(m); if (dev.turns.length > 60) dev.turns.shift(); renderDev(); break;
    case "prompt": dev.prompt = m.messages; break;
    case "warn": console.warn(m.msg); toast(m.msg, true); break;
    case "error": toast("⚠ " + (m.msg === "brain-restarting" ? t("brain_restart") : m.msg), true); setState("idle"); break;
  }
}
const whoByName = (n) => S.castPersonas?.find((p) => pname(p) === n || p.name === n || p.name_en === n)?.id || null;

// ---------------- dialogue choices (RPG style)
function clearChoices() { $("#choices").innerHTML = ""; }
function showChoices(items) {
  if (!S.settings.ui?.choices) return;
  const box = $("#choices"); box.innerHTML = "";
  items.forEach((c, i) => box.append(h("button", { class: "choice", onclick: () => { sfx.select(); clearChoices(); $("#textIn").value = c; sendText(); } }, h("kbd", {}, i + 1), c)));
  if (S.scene) box.append(h("button", { class: "choice cont", onclick: () => { clearChoices(); wsSend({ t: "continue" }); setState("thinking"); } }, h("kbd", {}, "C"), t("continue")));
}
document.addEventListener("keydown", (e) => {
  if (S.screen !== "play" || ["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName) || !$("#pause").classList.contains("hidden")) return;
  const bs = $$("#choices .choice");
  if (/^[1-3]$/.test(e.key) && bs[+e.key - 1] && !bs[+e.key - 1].classList.contains("cont")) bs[+e.key - 1].click();
  if (e.key.toLowerCase() === "c" && S.scene) { const c = $("#choices .cont"); if (c) c.click(); else wsSend({ t: "continue" }); }
  if (e.key === "F2" || e.key === "`") { e.preventDefault(); toggleDev(); }
  if (e.key.toLowerCase() === "h" && stage) { for (const ch of stage.chars.values()) ch.setHologram(!ch.holo); }
});

// ---------------- developer mode
const dev = { turns: [], prompt: null, events: [], sys: null, vad: 0, timer: null };
function toggleDev(force) {
  if (S.role !== "admin") return;
  S.settings.ui.dev = force ?? !S.settings.ui.dev;
  api("/api/settings", { method: "PUT", json: { ui: S.settings.ui } }).catch(() => {});
  wsSend({ t: "dev", on: S.settings.ui.dev });
  $("#dev").classList.toggle("hidden", !S.settings.ui.dev);
  clearInterval(dev.timer);
  if (S.settings.ui.dev) { dev.timer = setInterval(pollSys, 2000); pollSys(); renderDev(); }
}
async function pollSys() { try { dev.sys = await api("/api/sysstats"); renderDev(); } catch {} }
function devLog(m) {
  if (!S.settings?.ui?.dev || m.t === "pcm" || m.t === "delta") return;
  const s = m.t === "audio" ? `audio #${m.seq} ${m.who || ""} ${Math.round(m.b64.length * 0.75 / 1024)}KB` : JSON.stringify(m).slice(0, 160);
  dev.events.push(new Date().toLocaleTimeString() + " " + s); if (dev.events.length > 80) dev.events.shift();
}
function spark(vals, w = 220, hgt = 36) {
  const v = vals.filter((x) => x != null); if (v.length < 2) return "";
  const mx = Math.max(...v, 1); const pts = v.map((x, i) => `${(i / (v.length - 1)) * w},${hgt - (x / mx) * (hgt - 4) - 2}`).join(" ");
  return `<svg width="${w}" height="${hgt}"><polyline fill="none" stroke="#00e5ff" stroke-width="2" points="${pts}"/></svg>`;
}
function renderDev() {
  if (!S.settings?.ui?.dev) return;
  const L1 = dev.turns[dev.turns.length - 1] || {}, sys = dev.sys || {}, ll = sys.llama || {}, g = sys.gpu || {}, st = stage ? stage.stats() : {};
  const row = (k, v, u = "") => `<tr><td>${k}</td><td>${v ?? "—"}${v != null && u ? " " + u : ""}</td></tr>`;
  const slots = (sys.slots || []).map((s) => `<span class="slot ${s.busy ? "busy" : ""}" title="ctx ${s.tokens}/${s.n_ctx}">${s.id}</span>`).join("");
  $("#devBody").innerHTML = `
    <div class="devgrid">
     <table><tr><th colspan=2>LAST TURN · ${L1.mode || ""}</th></tr>
      ${row("STT", L1.stt_ms, "ms")}${row("first token", L1.ttft_ms, "ms")}${row("first audio", L1.first_audio_ms, "ms")}
      ${row("LLM total", L1.llm_ms, "ms")}${row("turn total", L1.total_ms, "ms")}
      ${row("tokens in / out", L1.prompt_tokens != null ? `${L1.prompt_tokens} / ${L1.completion_tokens}` : null)}${row("cached", L1.cached_tokens)}
      ${row("gen speed", L1.gen_tps, "tok/s")}${row("prompt speed", L1.prompt_tps, "tok/s")}
      ${row("TTS", (L1.tts_ms || []).join(", "), "ms")}${row("voice engine", L1.tts_engine)}${row("brain", L1.model || L1.provider)}</table>
     <table><tr><th colspan=2>SYSTEM</th></tr>
      ${row("GPU 3D / compute", g.ts ? `${g.gpu_3d_pct}% / ${g.gpu_compute_pct}%` : "n/a")}${row("VRAM used", g.vram_used_gb, "GB")}
      ${row("RAM", sys.ram ? `${sys.ram.used_gb}/${sys.ram.total_gb} GB` : null)}${row("CPU", sys.cpu_pct, "%")}
      ${row("llama gen avg", ll.predicted_tokens_seconds ? ll.predicted_tokens_seconds.toFixed(1) : null, "tok/s")}
      ${row("tokens total in/out", ll.prompt_tokens_total != null ? `${ll.prompt_tokens_total} / ${ll.tokens_predicted_total}` : null)}
      ${row("requests busy", ll.requests_processing)}${row("slots", slots || null)}
      ${row("render", st.fps != null ? `${st.fps} fps · ${st.calls} calls · ${(st.tris / 1000 || 0).toFixed(0)}k tris` : null)}
      ${row("mic VAD", dev.vad ? "speech" : "silence")}</table>
    </div>
    <div class="devsp"><span>gen tok/s</span>${spark(dev.turns.map((x) => x.gen_tps))}<span>first audio ms</span>${spark(dev.turns.map((x) => x.first_audio_ms))}</div>
    <div class="devbtns"><button class="btn sm" id="devPrompt">📜 prompt</button><button class="btn sm" id="devEvents">📡 events</button><button class="btn sm" id="devCopy">⧉ json</button></div>`;
  $("#devPrompt").onclick = () => modal(dev.prompt ? JSON.stringify(dev.prompt, null, 2) : "(send a message with dev mode on)");
  $("#devEvents").onclick = () => modal(dev.events.join("\n"));
  $("#devCopy").onclick = () => navigator.clipboard?.writeText(JSON.stringify({ turns: dev.turns, sys: dev.sys }, null, 2)).then(() => toast("✓"));
}
$("#devBtn").onclick = () => toggleDev();

// ---------------- starting characters & scenes
function castCfg(p) {
  const a = p.avatar || {};
  const url = a.url || (S.avatars[0] && S.avatars[0].url);
  return { id: p.id, url, hologram: !!(a.hologram || S.settings.ui?.hologram_all), color: a.color || "#00e5ff", mood: a.mood || "neutral", scale: a.scale || 1 };
}
async function enterStage(personas, title, tag) {
  await unlockAudio(); sfx.start();
  S.screen = "play"; SCREENS.forEach((s) => $("#" + s).classList.toggle("active", s === "play"));
  $("#whoName").textContent = title; $("#whoTag").textContent = tag || ""; $("#pauseName").textContent = title; $("#whoSpeaking").textContent = "";
  $("#log").innerHTML = ""; $("#subs").innerHTML = ""; $("#userSubs").textContent = ""; clearChoices(); S.atts = []; drawAtts();
  $("#contBtn").classList.toggle("hidden", !S.scene);
  player.stop(); setState("idle");
  const st = getStage();
  S.castPersonas = personas; S.cast = personas.map((p) => p.id);
  $("#avLoading").textContent = "LOADING…";
  const n = await st.setCast(personas.map(castCfg), (f) => ($("#avLoading").textContent = `LOADING ${Math.round(f * 100)}%`));
  $("#avLoading").textContent = n ? "" : "⚠ 3D model failed to load — check the avatar in the editor";
  st.start();
  await connectWS();
}
async function startPlay(pid) {
  if (!S.personas.length) await loadPersonas();
  const p = S.personas.find((x) => x.id === pid) || S.personas[0];
  S.persona = p; S.scene = null;
  await enterStage([p], pname(p), ptag(p));
  wsSend({ t: "start", persona: p.id, greet: true });
  await applyMicMode();
}
async function startScene(sid) {
  if (!S.personas.length) await loadPersonas();
  const sc = (await api("/api/scenes")).find((x) => x.id === sid);
  if (!sc) return toast("scene?", true);
  const ps = sc.members.map((id) => S.personas.find((p) => p.id === id)).filter(Boolean);
  S.scene = sc; S.persona = ps[0];
  await enterStage(ps, L() === "ar" ? sc.name : sc.name_en || sc.name, ps.map(pname).join(" · "));
  wsSend({ t: "start", scene: sc.id, greet: true });
  await applyMicMode();
}
function leavePlay() {
  player.stop(); wsSend({ t: "cancel" }); mic.pause(); $("#pause").classList.add("hidden"); closeCam(); stage?.stop();
}
async function applyMicMode() {
  const b = $("#micBtn");
  try {
    if (S.micMode === "handsfree") { await mic.start(); b.className = "mic on"; }
    else if (S.micMode === "ptt") { await mic.start(); mic.enabled = false; b.className = "mic"; }
    else { await mic.pause(); b.className = "mic off"; }
  } catch (e) { toast("🎤 " + e.message + (location.protocol !== "https:" && location.hostname !== "127.0.0.1" && location.hostname !== "localhost" ? " — mic needs HTTPS (use the Tailscale link)" : ""), true); b.className = "mic off"; }
}
$("#micMode").onchange = (e) => { S.micMode = e.target.value; applyMicMode(); };
$("#micBtn").onclick = async () => {
  await unlockAudio();
  if (S.micMode === "ptt") return;
  S.micMode = S.micMode === "off" ? "handsfree" : "off"; $("#micMode").value = S.micMode; applyMicMode();
};
$("#micBtn").onpointerdown = () => { if (S.micMode === "ptt") pttDown(); };
$("#micBtn").onpointerup = () => { if (S.micMode === "ptt") pttUp(); };
function pttDown() { if (player.playing && S.settings.audio.interrupt) { player.stop(); wsSend({ t: "cancel" }); } mic.pttDown(); $("#micBtn").classList.add("on"); }
function pttUp() { if (!mic.ptt) return; mic.pttUp(); $("#micBtn").classList.remove("on"); }
$("#contBtn").onclick = () => { clearChoices(); wsSend({ t: "continue" }); setState("thinking"); };

function sendAudio(f32, ptt = false) {
  const pcm = floatToPCM16(f32);
  const atts = S.atts.splice(0); drawAtts(); clearChoices();
  // the server merges segments of one sentence (Smart Turn), so keep a single pending bubble
  if (!(curMsg && curMsg.dataset.pending)) { curMsg = logMsg("u", "🎤 …", atts); curMsg.dataset.pending = "1"; }
  $("#userSubs").textContent = "🎤 …";
  wsSend({ t: "user_audio", pcm: bytesToB64(new Uint8Array(pcm.buffer)), attachments: atts, ptt });
  setState("thinking");
}
function sendText() {
  const v = $("#textIn").value.trim(); if (!v && !S.atts.length) return;
  player.stop();
  const atts = S.atts.splice(0); drawAtts(); $("#textIn").value = ""; clearChoices();
  curMsg = null; logMsg("u", v || "📎", atts); $("#userSubs").textContent = v ? "⌨ " + v : "";
  wsSend({ t: "user_text", text: v, attachments: atts }); setState("thinking");
}
$("#sendBtn").onclick = sendText;
$("#textIn").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendText(); } });
$("#logBtn").onclick = () => $("#log").classList.toggle("open");
$("#newChatBtn").onclick = () => { if (!confirm(t("newchat") + "?")) return; player.stop(); $("#log").innerHTML = ""; $("#subs").innerHTML = ""; clearChoices(); wsSend({ t: "reset" }); toast(t("newchat")); };

// attachments
async function uploadFile(file, nameOverride) {
  const fd = new FormData(); fd.append("file", file, nameOverride || file.name);
  try { const r = await api("/api/upload", { method: "POST", body: fd }); S.atts.push(r); drawAtts(); toast("📎 " + (r.name || r.file)); } catch (e) { toast(e.message, true); }
}
function drawAtts() {
  const box = $("#atts"); box.innerHTML = "";
  S.atts.forEach((a, i) => box.append(h("div", { class: "att" }, a.kind === "image" ? h("img", { src: a.url }) : a.kind === "video" ? "🎞" : "🎵",
    h("span", {}, (a.name || "").slice(0, 18)), h("button", { onclick: () => { S.atts.splice(i, 1); drawAtts(); } }, "✕"))));
}
$("#attachBtn").onclick = () => $("#fileIn").click();
$("#fileIn").onchange = (e) => { [...e.target.files].forEach((f) => uploadFile(f)); e.target.value = ""; };
let dragN = 0;
addEventListener("dragenter", (e) => { if (S.screen === "play") { dragN++; $("#dropZone").classList.remove("hidden"); } e.preventDefault(); });
addEventListener("dragover", (e) => e.preventDefault());
addEventListener("dragleave", () => { if (--dragN <= 0) { dragN = 0; $("#dropZone").classList.add("hidden"); } });
addEventListener("drop", (e) => { e.preventDefault(); dragN = 0; $("#dropZone").classList.add("hidden"); if (S.screen === "play") [...e.dataTransfer.files].forEach((f) => uploadFile(f)); });
addEventListener("paste", (e) => { if (S.screen !== "play") return; for (const it of e.clipboardData.items) if (it.kind === "file") uploadFile(it.getAsFile(), "pasted.png"); });

// camera & screen
let camStream = null;
$("#camBtn").onclick = async () => {
  if (camStream) return closeCam();
  try { camStream = await navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720 }, audio: false }); $("#camVid").srcObject = camStream; $("#camBox").classList.remove("hidden"); }
  catch (e) { toast("📷 " + e.message, true); }
};
function closeCam() { if (camStream) camStream.getTracks().forEach((t) => t.stop()); camStream = null; $("#camBox").classList.add("hidden"); }
$("#camClose").onclick = closeCam;
function snapFrom(video, name) {
  const c = document.createElement("canvas"); c.width = video.videoWidth; c.height = video.videoHeight;
  c.getContext("2d").drawImage(video, 0, 0);
  return new Promise((r) => c.toBlob((b) => r(new File([b], name, { type: "image/jpeg" })), "image/jpeg", 0.9));
}
$("#camSnap").onclick = async () => { sfx.select(); uploadFile(await snapFrom($("#camVid"), "camera.jpg")); };
$("#camClip").onclick = async () => {
  if (!camStream) return;
  let stream = camStream;
  try { const a = await navigator.mediaDevices.getUserMedia({ audio: true }); stream = new MediaStream([...camStream.getVideoTracks(), ...a.getAudioTracks()]); } catch {}
  const rec = new MediaRecorder(stream, { mimeType: MediaRecorder.isTypeSupported("video/webm;codecs=vp8,opus") ? "video/webm;codecs=vp8,opus" : "video/webm" });
  const ch = []; rec.ondataavailable = (e) => ch.push(e.data); rec.start();
  $("#camClip").textContent = "● 5"; let n = 5; const iv = setInterval(() => { n--; $("#camClip").textContent = "● " + n; }, 1000);
  setTimeout(() => { clearInterval(iv); rec.stop(); }, 5000);
  rec.onstop = () => { $("#camClip").textContent = t("clip"); stream.getAudioTracks().forEach((t) => t.stop()); uploadFile(new File([new Blob(ch, { type: "video/webm" })], "clip.webm", { type: "video/webm" })); };
};
$("#screenBtn").onclick = async () => {
  try {
    const s = await navigator.mediaDevices.getDisplayMedia({ video: true });
    const v = document.createElement("video"); v.srcObject = s; v.muted = true; await v.play(); await new Promise((r) => setTimeout(r, 400));
    const f = await snapFrom(v, "screen.jpg"); s.getTracks().forEach((t) => t.stop()); uploadFile(f);
  } catch (e) { if (e.name !== "NotAllowedError") toast(e.message, true); }
};

// pause menu
function togglePause() {
  const p = $("#pause"); const open = p.classList.toggle("hidden") === false;
  if (open) { sfx.back(); selectMi($("#pause .mi")); } else sfx.select();
}
$("#pauseBtn").onclick = togglePause;
$("#pause").addEventListener("click", (e) => {
  const b = e.target.closest("[data-p]"); if (!b) return; sfx.select();
  const a = b.dataset.p; $("#pause").classList.add("hidden");
  if (a === "resume") return;
  if (a === "change") return go("characters");
  if (a === "edit") { leavePlay(); return openEditor(S.persona); }
  if (a === "voices") return go("voices");
  if (a === "menu") return go("menu");
});
document.addEventListener("keydown", (e) => {
  if (S.screen !== "play" || $("#pause").classList.contains("hidden")) return;
  const list = $$("#pause .mi");
  if (["ArrowDown", "ArrowUp"].includes(e.key)) { e.preventDefault(); let i = list.findIndex((x) => x.classList.contains("sel")); i = (i + (e.key === "ArrowDown" ? 1 : -1) + list.length) % list.length; selectMi(list[i]); sfx.hover(); }
  if (e.key === "Enter") { const s = $("#pause .mi.sel"); if (s) s.click(); }
});

// ------------------------------------------------------------------ boot
(async function boot() {
  try {
    S.role = (await api("/api/whoami")).role;
    document.body.classList.toggle("guest", S.role !== "admin");
    S.settings = await api("/api/settings");
    setLang(S.settings.ui_lang); applyI18n();
    [S.engines, S.avatars, ANIMS.list] = await Promise.all([api("/api/engines"), api("/api/avatars"), api("/api/animations").catch(() => [])]);
    await loadPersonas(); refreshMenu(); pollStatus();
    if (/Mobi|Android|iPhone|iPad/i.test(navigator.userAgent) && !S.settings.ui.quality_set) S.settings.ui.quality = "medium";
    if (S.role === "admin") api("/api/remote").then((r) => { if (r.url && r.mode !== "off") { const a = $("#phoneLink"); a.href = "#"; a.onclick = (e) => { e.preventDefault(); go("remote"); }; a.textContent = (r.mode === "public" ? "🌍 " : "🔒 ") + r.url.replace("https://", ""); a.classList.remove("hidden"); } }).catch(() => {});
    if (S.settings.ui.dev && S.role === "admin") { $("#dev").classList.remove("hidden"); dev.timer = setInterval(pollSys, 2000); }
    mic.setSensitivity(S.settings.audio.vad_threshold, S.settings.audio.silence_ms, S.settings.audio.barge_ms);
    S.micMode = S.settings.audio.hands_free ? "handsfree" : "ptt"; $("#micMode").value = S.micMode;
    selectMi($("#mainMenu .mi"));
  } catch (e) { toast("boot: " + e.message, true); console.error(e); }
})();
for (const ev of ["pointerdown", "touchend"]) document.addEventListener(ev, () => { if (ctx.state !== "running" || !unlockAudio.done) { unlockAudio.done = true; unlockAudio(); } }, { passive: true });   // iOS suspends audio after lock / calls
document.addEventListener("visibilitychange", () => { if (!stage) return; if (document.hidden) stage.stop(); else if (S.screen === "play") stage.start(); });
