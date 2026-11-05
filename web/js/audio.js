// Audio: shared context, gapless player (clips + PCM stream), mic with Silero VAD, WAV helpers.

export const ctx = new (window.AudioContext || window.webkitAudioContext)({ latencyHint: "interactive" });

// Everything the user hears goes through outBus (ducking + echo cancellation).
// Chromium (Chrome/Edge) does NOT echo-cancel Web Audio output, so the mic hears the character and it
// "interrupts itself". Audio that comes out of an RTCPeerConnection IS cancelled, so on Chromium we loop
// the bus through a local peer connection into an <audio> element (crbug 687574 workaround).
export const outBus = ctx.createGain();
export const outInfo = { mode: "direct", extraDelay: 0 };
outBus.connect(ctx.destination);
const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
// iOS browsers are all WebKit: they already echo-cancel Web Audio, so no loopback there
const isChromium = !isIOS && (!!window.chrome || /Chrome\/|Edg\//.test(navigator.userAgent));
// iOS mutes Web Audio when the side silent switch is on; "play-and-record" (mic + speaker) is not muted
export function setAudioSession(type) { try { if (navigator.audioSession) navigator.audioSession.type = type; } catch {} }
setAudioSession("play-and-record");
let outReady = null;

function tuneOpus(sdp) {
  const m = sdp.match(/a=rtpmap:(\d+) opus\/48000/i);
  if (!m) return sdp;
  return sdp.replace(new RegExp(`a=fmtp:${m[1]} ([^\r\n]*)`), (all, p) =>
    `a=fmtp:${m[1]} ${p};maxaveragebitrate=128000;stereo=0;usedtx=0`);
}
async function aecLoopback() {
  const dest = ctx.createMediaStreamDestination();
  const a = new RTCPeerConnection(), b = new RTCPeerConnection();
  a.onicecandidate = (e) => e.candidate && b.addIceCandidate(e.candidate).catch(() => {});
  b.onicecandidate = (e) => e.candidate && a.addIceCandidate(e.candidate).catch(() => {});
  const got = new Promise((res) => { b.ontrack = (e) => res(e.streams[0] || new MediaStream([e.track])); });
  for (const t of dest.stream.getAudioTracks()) a.addTrack(t, dest.stream);
  const offer = await a.createOffer(); offer.sdp = tuneOpus(offer.sdp);
  await a.setLocalDescription(offer); await b.setRemoteDescription(offer);
  const ans = await b.createAnswer(); ans.sdp = tuneOpus(ans.sdp);
  await b.setLocalDescription(ans); await a.setRemoteDescription(ans);
  const stream = await Promise.race([got, new Promise((_, rej) => setTimeout(() => rej(new Error("loopback timeout")), 4000))]);
  const el = document.createElement("audio"); el.autoplay = true; el.srcObject = stream; el.style.display = "none";
  document.body.append(el); await el.play();
  outBus.disconnect(); outBus.connect(dest);
  // watchdog: if the connection drops, go back to direct output
  a.onconnectionstatechange = () => {
    if (["failed", "closed", "disconnected"].includes(a.connectionState)) {
      try { outBus.disconnect(); } catch {} outBus.connect(ctx.destination); outInfo.mode = "direct"; outInfo.extraDelay = 0;
    }
  };
  window.__sadaAec = { a, b, el };
  outInfo.mode = "aec-loopback"; outInfo.extraDelay = 0.06;
}
function initOutput() {
  if (outReady) return outReady;
  outReady = (async () => {
    if (!isChromium || !window.RTCPeerConnection) return;
    try { await aecLoopback(); } catch (e) { console.warn("AEC loopback unavailable, direct output", e);
      try { outBus.disconnect(); } catch {} outBus.connect(ctx.destination); outInfo.mode = "direct"; }
  })();
  return outReady;
}
export async function unlockAudio() {
  if (ctx.state !== "running") { try { await ctx.resume(); } catch {} }
  if (isIOS && !unlockAudio.kicked) {      // a short silent <audio> play inside the tap moves Web Audio to the media channel
    unlockAudio.kicked = true;
    try { const a = new Audio("data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA="); a.playsInline = true; a.play().catch(() => {}); } catch {}
  }
  initOutput();
}
// lower the character while the user may be interrupting; restore if it was only noise
export function duck(on) {
  const g = outBus.gain; g.cancelScheduledValues(ctx.currentTime);
  g.setTargetAtTime(on ? 0.3 : 1, ctx.currentTime, on ? 0.03 : 0.12);
}

export function b64ToBytes(b64) {
  const s = atob(b64); const u = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i);
  return u;
}
export function bytesToB64(u8) {
  let s = ""; const CH = 0x8000;
  for (let i = 0; i < u8.length; i += CH) s += String.fromCharCode.apply(null, u8.subarray(i, i + CH));
  return btoa(s);
}
export function floatToPCM16(f32) {
  const o = new Int16Array(f32.length);
  for (let i = 0; i < f32.length; i++) { const v = Math.max(-1, Math.min(1, f32[i])); o[i] = v < 0 ? v * 32768 : v * 32767; }
  return o;
}
export function encodeWav(f32, rate) {
  const pcm = floatToPCM16(f32); const buf = new ArrayBuffer(44 + pcm.length * 2); const v = new DataView(buf);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, "RIFF"); v.setUint32(4, 36 + pcm.length * 2, true); w(8, "WAVE"); w(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, "data");
  v.setUint32(40, pcm.length * 2, true); new Int16Array(buf, 44).set(pcm);
  return new Blob([buf], { type: "audio/wav" });
}
// any browser-decodable audio blob -> mono Float32 at `rate`
export async function blobToMono(blob, rate = 24000) {
  const ab = await blob.arrayBuffer();
  const dec = await ctx.decodeAudioData(ab.slice(0));
  const len = Math.ceil(dec.duration * rate);
  const off = new OfflineAudioContext(1, len, rate);
  const src = off.createBufferSource(); src.buffer = dec; src.connect(off.destination); src.start();
  const r = await off.startRendering();
  return r.getChannelData(0);
}

// ---------------------------------------------------------------- Player
export class Player {
  constructor() {
    this.out = null;               // AudioNode to feed (avatar input)
    this.sources = new Set();
    this.nextTime = 0;
    this.turn = -1;
    this.chain = Promise.resolve();
    this.onstart = null; this.onend = null;
    this._playing = false; this._endTimer = null; this.timers = []; this.onclip = null; this.resolveOut = null;
  }
  setOutput(node) { this.out = node; }
  get playing() { return this._playing; }
  _dest() { return this.out || outBus; }
  _schedule(buf, out, who) {
    const src = ctx.createBufferSource(); src.buffer = buf; src.connect(out || this._dest());
    const t = Math.max(ctx.currentTime + 0.04, this.nextTime);
    src.start(t); this.nextTime = t + buf.duration;
    this.sources.add(src);
    src.onended = () => { this.sources.delete(src); this._checkEnd(); };
    if (who !== undefined && this.onclip) {
      const ms = Math.max(0, (t - ctx.currentTime) * 1000);
      const tm = setTimeout(() => this.onclip(who), ms); this.timers.push(tm);
    }
    if (!this._playing) { this._playing = true; this.onstart && this.onstart(); }
  }
  _checkEnd() {
    clearTimeout(this._endTimer);
    this._endTimer = setTimeout(() => {
      if (this.sources.size === 0 && this._playing) { this._playing = false; this.onend && this.onend(); }
    }, 180);
  }
  accept(turn) { if (turn > this.turn) { this.stop(); this.turn = turn; } return turn === this.turn; }
  enqueueClip(turn, bytes, who) {
    if (!this.accept(turn)) return;
    const out = this.resolveOut ? this.resolveOut(who) : null;
    const ab = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
    this.chain = this.chain.then(async () => {
      if (turn !== this.turn) return;
      try { const buf = await ctx.decodeAudioData(ab); if (turn === this.turn) this._schedule(buf, out, who); }
      catch (e) { console.warn("decode failed", e); }
    });
  }
  enqueuePCM(turn, bytes, rate, who) {
    if (!this.accept(turn)) return;
    const out = this.resolveOut ? this.resolveOut(who) : null;
    const i16 = new Int16Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 2));
    if (!i16.length) return;
    const buf = ctx.createBuffer(1, i16.length, rate); const ch = buf.getChannelData(0);
    for (let i = 0; i < i16.length; i++) ch[i] = i16[i] / 32768;
    const first = !this._pcmWho || this._pcmWho !== who + ":" + turn; this._pcmWho = who + ":" + turn;
    this.chain = this.chain.then(() => { if (turn === this.turn) this._schedule(buf, out, first ? who : undefined); });
  }
  stop() {
    for (const s of this.sources) { try { s.onended = null; s.stop(); } catch {} }
    this.sources.clear(); this.nextTime = 0; this.chain = Promise.resolve();
    this.timers.forEach(clearTimeout); this.timers = []; this._pcmWho = null;
    if (this._playing) { this._playing = false; this.onend && this.onend(); }
  }
  async playBlob(blob) {      // previews (voice library)
    await unlockAudio();
    const buf = await ctx.decodeAudioData(await blob.arrayBuffer());
    this.stop(); this.turn += 1; this._schedule(buf, this.previewOut || null);
  }
}

// ---------------------------------------------------------------- Mic + VAD
export class Mic {
  constructor(opts) {
    this.o = opts;        // {onStart, onEnd(Float32Array16k), onMisfire, onLevel}
    this.vad = null; this.enabled = false; this.ptt = false; this.pttFrames = null;
    this.threshold = 0.5; this.silenceMs = 450; this.agentTalking = false; this.minMs = 250;
  }
  async init() {
    if (this.vad) return;
    const self = this;
    this.vad = await window.vad.MicVAD.new({
      model: "v5",
      baseAssetPath: "/vendor/vad/",
      onnxWASMBasePath: "/vendor/ort/",
      audioContext: ctx,
      startOnLoad: false,
      positiveSpeechThreshold: this.threshold,
      negativeSpeechThreshold: Math.max(0.1, this.threshold - 0.15),
      redemptionMs: this.silenceMs,
      preSpeechPadMs: 320,
      minSpeechMs: this.minMs,
      getStream: () => navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } }),
      onSpeechStart: () => { if (!self.ptt) self.o.onStart && self.o.onStart(); },
      onSpeechRealStart: () => { if (!self.ptt) self.o.onRealStart && self.o.onRealStart(); },
      onVADMisfire: () => { self.o.onMisfire && self.o.onMisfire(); },
      onSpeechEnd: (audio) => { if (!self.ptt && self.enabled) self.o.onEnd && self.o.onEnd(audio); },
      onFrameProcessed: (p, frame) => {
        if (self.pttFrames) self.pttFrames.push(new Float32Array(frame));
        if (self.o.onLevel && frame) {
          let s = 0; for (let i = 0; i < frame.length; i += 4) s += frame[i] * frame[i];
          self.o.onLevel(Math.sqrt(s / (frame.length / 4)), p.isSpeech);
        }
      },
    });
  }
  async start() { await this.init(); await this.vad.start(); this.enabled = true; }
  async pause() { if (this.vad) await this.vad.pause(); this.enabled = false; }
  _apply() {
    if (!this.vad) return;
    // while the character talks: stricter detector + longer minimum speech, so echo / a cough doesn't count
    const th = this.agentTalking ? Math.max(this.threshold, 0.8) : this.threshold;
    this.vad.setOptions({ positiveSpeechThreshold: th, negativeSpeechThreshold: Math.max(0.1, th - 0.15),
      redemptionMs: this.silenceMs, minSpeechMs: this.agentTalking ? this.bargeMs || 450 : this.minMs });
  }
  setSensitivity(th, silenceMs, bargeMs) {
    this.threshold = th; this.silenceMs = silenceMs; if (bargeMs) this.bargeMs = bargeMs; this._apply();
  }
  setAgentTalking(on) { if (this.agentTalking === on) return; this.agentTalking = on; this._apply(); }
  // push-to-talk
  pttDown() { this.ptt = true; this.pttFrames = []; this.o.onStart && this.o.onStart(); }
  pttUp() {
    const fr = this.pttFrames || []; this.pttFrames = null; this.ptt = false;
    const n = fr.reduce((a, f) => a + f.length, 0); const out = new Float32Array(n); let o = 0;
    for (const f of fr) { out.set(f, o); o += f.length; }
    if (n > 16000 * 0.3) this.o.onEnd && this.o.onEnd(out, true); else this.o.onMisfire && this.o.onMisfire();
  }
}

// ---------------------------------------------------------------- simple recorder (voice cloning)
export class Recorder {
  async start() {
    this.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: false, noiseSuppression: true, autoGainControl: true } });
    this.chunks = []; this.rec = new MediaRecorder(this.stream);
    this.rec.ondataavailable = (e) => e.data.size && this.chunks.push(e.data);
    this.rec.start(250); this.t0 = performance.now();
  }
  async stop() {
    await new Promise((r) => { this.rec.onstop = r; this.rec.stop(); });
    this.stream.getTracks().forEach((t) => t.stop());
    return new Blob(this.chunks, { type: this.rec.mimeType || "audio/webm" });
  }
  get seconds() { return (performance.now() - (this.t0 || performance.now())) / 1000; }
}
