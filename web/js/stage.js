// SADA 3D stage: several characters (VRM 0/1 or Ready-Player-Me style GLB) in one three.js scene.
// Procedural idle + gestures (rig-agnostic "aim" posing), audio-driven lip-sync (HeadAudio), blink, look-at,
// emotions, and an optional hologram material that reacts to the voice.
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { DRACOLoader } from "three/addons/loaders/DRACOLoader.js";
import { MeshoptDecoder } from "three/addons/libs/meshopt_decoder.module.js";
import { VRMLoaderPlugin, VRMUtils } from "/vendor/vrm/three-vrm.module.min.js";
import { VRMAnimationLoaderPlugin, createVRMAnimationClip } from "/vendor/vrm/three-vrm-animation.module.min.js";
import { outBus, outInfo } from "./audio.js";
import { HeadAudio } from "/vendor/headaudio/headaudio.min.mjs";
import { ctx } from "./audio.js";

const V3 = THREE.Vector3, Q = THREE.Quaternion;
const _v1 = new V3(), _v2 = new V3(), _q1 = new Q(), _q2 = new Q(), _q3 = new Q();
const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
const ease = (x) => x < 0.5 ? 2 * x * x : 1 - Math.pow(-2 * x + 2, 2) / 2;

// Oculus viseme -> VRM [aa, ih, ou, ee, oh]
const VIS = {
  viseme_aa: [1, 0, 0, 0, 0], viseme_E: [0.2, 0, 0, 1, 0], viseme_I: [0, 1, 0, 0.2, 0], viseme_O: [0.2, 0, 0, 0, 1],
  viseme_U: [0, 0, 1, 0, 0.2], viseme_PP: [0, 0, 0, 0, 0], viseme_FF: [0, 0.4, 0, 0, 0], viseme_TH: [0.1, 0, 0, 0.5, 0],
  viseme_DD: [0.3, 0.4, 0, 0, 0], viseme_kk: [0.5, 0.2, 0, 0, 0], viseme_CH: [0, 0.6, 0.2, 0, 0],
  viseme_SS: [0, 0.6, 0, 0.2, 0], viseme_nn: [0.3, 0.2, 0, 0, 0], viseme_RR: [0, 0, 0.5, 0, 0.2], viseme_sil: [0, 0, 0, 0, 0],
};
const VRM_VIS = ["aa", "ih", "ou", "ee", "oh"];
const MOOD_VRM = { happy: { happy: 0.7 }, love: { happy: 0.6, relaxed: 0.3 }, sad: { sad: 0.7 }, angry: { angry: 0.7 },
  surprised: { surprised: 0.7 }, fear: { surprised: 0.4, sad: 0.3 }, relaxed: { relaxed: 0.6 }, neutral: {}, sleep: { relaxed: 0.8 } };
const MOOD_ARKIT = {
  happy: { mouthSmileLeft: 0.6, mouthSmileRight: 0.6, cheekSquintLeft: 0.3, cheekSquintRight: 0.3 },
  love: { mouthSmileLeft: 0.5, mouthSmileRight: 0.5, eyeSquintLeft: 0.3, eyeSquintRight: 0.3 },
  sad: { mouthFrownLeft: 0.6, mouthFrownRight: 0.6, browInnerUp: 0.6 },
  angry: { browDownLeft: 0.7, browDownRight: 0.7, mouthPressLeft: 0.4, mouthPressRight: 0.4, noseSneerLeft: 0.3 },
  surprised: { browInnerUp: 0.7, browOuterUpLeft: 0.6, browOuterUpRight: 0.6, eyeWideLeft: 0.5, eyeWideRight: 0.5, jawOpen: 0.15 },
  fear: { browInnerUp: 0.8, eyeWideLeft: 0.4, eyeWideRight: 0.4, mouthStretchLeft: 0.3, mouthStretchRight: 0.3 },
  neutral: {}, relaxed: {}, sleep: { eyeBlinkLeft: 0.8, eyeBlinkRight: 0.8 },
};
// humanoid bone names: VRM -> Mixamo/RPM
const BONES = {
  hips: "Hips", spine: "Spine", chest: "Spine1", upperChest: "Spine2", neck: "Neck", head: "Head",
  leftShoulder: "LeftShoulder", rightShoulder: "RightShoulder", leftUpperArm: "LeftArm", rightUpperArm: "RightArm",
  leftLowerArm: "LeftForeArm", rightLowerArm: "RightForeArm", leftHand: "LeftHand", rightHand: "RightHand",
};

let headWorkletReady = null;
async function ensureWorklet() {
  if (!headWorkletReady) headWorkletReady = ctx.audioWorklet.addModule("/vendor/headaudio/headworklet.min.mjs").then(() => true).catch((e) => { console.warn(e); return false; });
  return headWorkletReady;
}

// ------------------------------------------------------------------------------------------- hologram material
function makeHolo(orig, U) {
  const m = new THREE.MeshStandardMaterial({ map: orig.map || null, transparent: true, depthWrite: false,
    blending: THREE.AdditiveBlending, side: THREE.FrontSide, metalness: 0, roughness: 1 });
  m.onBeforeCompile = (sh) => {
    Object.assign(sh.uniforms, U);
    sh.vertexShader = "uniform float uTime; uniform float uGlitch;\nvarying vec3 vHoloW;\n" + sh.vertexShader
      .replace("#include <skinning_vertex>", `#include <skinning_vertex>
        float holoG = step(0.985, fract(sin(floor(uTime*18.0)+transformed.y*3.0)*43758.5));
        transformed.x += (sin(transformed.y*60.0 + uTime*40.0)*0.006 + holoG*0.02) * uGlitch;`)
      .replace("#include <project_vertex>", `#include <project_vertex>
        vHoloW = (modelMatrix * vec4(transformed, 1.0)).xyz;`);
    sh.fragmentShader = "uniform float uTime; uniform float uLevel; uniform vec3 uColor;\nvarying vec3 vHoloW;\n" + sh.fragmentShader
      .replace("#include <dithering_fragment>", `#include <dithering_fragment>
        vec3 Vd = normalize(vViewPosition); vec3 Nn = normalize(normal);
        float fres = pow(1.0 - abs(dot(Nn, Vd)), 2.0);
        float scan = 0.62 + 0.38 * sin(vHoloW.y * 220.0 - uTime * 8.0);
        float bandP = fract(vHoloW.y * 0.9 - uTime * 0.45);
        float band = smoothstep(0.0, 0.015, bandP) * (1.0 - smoothstep(0.015, 0.06, bandP));
        float lum = 0.4;
        #ifdef USE_MAP
          lum = dot(texture2D(map, vMapUv).rgb, vec3(0.3, 0.59, 0.11));
        #endif
        float flick = 0.9 + 0.1 * sin(uTime * 53.0) * sin(uTime * 7.0);
        float a = (0.10 + lum * 0.45 + fres * 1.15 + band * 0.9) * scan * flick * (0.8 + uLevel * 0.9);
        gl_FragColor = vec4(uColor * a, clamp(a, 0.0, 1.0));`);
  };
  return m;
}

// ------------------------------------------------------------------------------------------- VRMA clips
const vrmaCache = new Map();
async function loadVRMA(url) {
  if (!vrmaCache.has(url)) {
    const l = new GLTFLoader(); l.register((p) => new VRMAnimationLoaderPlugin(p));
    vrmaCache.set(url, l.loadAsync(url).then((g) => (g.userData.vrmAnimations || [])[0]).catch(() => null));
  }
  return vrmaCache.get(url);
}
export const ANIMS = { list: [] };   // [{name, url}] filled by the app from /api/animations

// ------------------------------------------------------------------------------------------- Character
class Character {
  constructor(stage, cfg) {
    this.stage = stage; this.cfg = cfg; this.id = cfg.id;
    this.root = new THREE.Group(); this.root.name = "char-" + cfg.id;
    this.input = ctx.createGain(); this.analyser = ctx.createAnalyser(); this.analyser.fftSize = 512;
    // the loopback output (echo cancellation) already adds latency, so the lip-sync delay can shrink
    this.delay = new DelayNode(ctx, { delayTime: Math.max(0, 0.05 - outInfo.extraDelay) });
    this.input.connect(this.analyser); this.input.connect(this.delay); this.delay.connect(outBus);
    this.buf = new Float32Array(this.analyser.fftSize);
    this.level = 0; this.vis = {}; this.visOut = [0, 0, 0, 0, 0];
    this.moodTarget = {}; this.moodCur = {}; this.blinkT = 0; this.nextBlink = 1 + Math.random() * 3;
    this.gestures = []; this.lookTarget = new THREE.Object3D(); this.lookPos = new V3(0, 1.5, 3);
    this.t = Math.random() * 10; this.color = new THREE.Color(cfg.color || "#00e5ff");
    this.U = { uTime: { value: 0 }, uLevel: { value: 0 }, uGlitch: { value: 0 }, uColor: { value: this.color.clone() } };
    this.mixer = null; this.speaking = false; this.active = false;
  }

  async load(onProgress) {
    const loader = new GLTFLoader();
    loader.setMeshoptDecoder(MeshoptDecoder);
    if (!Character.draco) { Character.draco = new DRACOLoader(); Character.draco.setDecoderPath("/vendor/three/addons/libs/draco/gltf/"); }
    loader.setDRACOLoader(Character.draco);
    loader.register((p) => new VRMLoaderPlugin(p, { autoUpdateHumanBones: true }));
    const gltf = await loader.loadAsync(this.cfg.url, (e) => e.total && onProgress && onProgress(e.loaded / e.total));
    this.gltf = gltf;
    const vrm = gltf.userData.vrm;
    if (vrm) {
      this.vrm = vrm;
      VRMUtils.removeUnnecessaryVertices(gltf.scene);
      if (VRMUtils.combineSkeletons) VRMUtils.combineSkeletons(gltf.scene);
      VRMUtils.rotateVRM0(vrm);
      vrm.scene.traverse((o) => { o.frustumCulled = false; });
      this.model = vrm.scene;
      if (vrm.lookAt) { vrm.lookAt.target = this.lookTarget; }
      this.expr = new Set(Object.keys(vrm.expressionManager?.expressionMap || {}));
      this.bone = (n) => vrm.humanoid.getNormalizedBoneNode(n);
    } else {
      this.model = gltf.scene;
      const byName = {};
      this.morphMeshes = [];
      this.model.traverse((o) => {
        if (o.isBone) byName[o.name.replace(/^mixamorig:?/, "")] = o;
        if (o.isMesh) { o.frustumCulled = false; if (o.morphTargetDictionary) this.morphMeshes.push(o); }
      });
      this.bone = (n) => byName[BONES[n]] || byName[n] || null;
      this.hasOculus = this.morphMeshes.some((m) => "viseme_aa" in m.morphTargetDictionary);
      this.hasJaw = this.morphMeshes.some((m) => "jawOpen" in m.morphTargetDictionary);
      if (gltf.animations?.length) {
        this.mixer = new THREE.AnimationMixer(this.model);
        const idle = gltf.animations.find((a) => /idle/i.test(a.name)) || gltf.animations[0];
        this.idleAction = this.mixer.clipAction(idle); this.idleAction.play();
        // built-in clips double as gestures (e.g. RobotExpressive: Wave, Yes, No, Dance, ThumbsUp)
        const alias = { wave: /wave/i, nod: /^yes$/i, shake: /^no$/i, dance: /dance/i, clap: /thumbs/i, laugh: /jump/i, point: /punch/i, bow: /sitting|death/i };
        this.clips = {};
        for (const [g, rx] of Object.entries(alias)) { const c = gltf.animations.find((a) => rx.test(a.name)); if (c) this.clips[g] = c; }
      }
    }
    this.root.add(this.model);
    // normalise size: ~1.65 m tall, feet on the floor
    this.model.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(this.model);
    const h = box.max.y - box.min.y;
    if (h > 0.2 && (h < 1.0 || h > 2.6)) this.model.scale.multiplyScalar(1.65 / h);
    this.model.updateMatrixWorld(true);
    const box2 = new THREE.Box3().setFromObject(this.model);
    this.model.position.y -= box2.min.y;
    if (this.cfg.scale) this.model.scale.multiplyScalar(this.cfg.scale);
    this.model.updateMatrixWorld(true);
    const hb = this.bone("head");
    const bb = new THREE.Box3().setFromObject(this.model);
    this.topY = bb.max.y;
    this.headY = hb ? hb.getWorldPosition(new V3()).y : bb.max.y * 0.9;
    // face centre ~ between head bone and top of the model (big-headed mascots too)
    this.faceY = Math.min(this.topY - 0.05, this.headY + Math.max(0.06, (this.topY - this.headY) * 0.35));
    this._restPose();
    this._makeBase();
    if (this.vrm && ANIMS.list.length) await this._setupVRMA();
    if (this.cfg.hologram) this.setHologram(true);
    // audio-driven lip-sync
    if (await ensureWorklet()) {
      try {
        this.ha = new HeadAudio(ctx, { processorOptions: {}, parameterData: { vadGateActiveDb: -48, vadGateInactiveDb: -64 } });
        await this.ha.loadModel("/vendor/headaudio/model-en-mixed.bin");
        this.ha.onvalue = (k, v) => { this.vis[k] = v; };
        this.ha.onstarted = () => { this.speaking = true; };
        this.ha.onended = () => { this.speaking = false; };
        this.input.connect(this.ha);
      } catch (e) { console.warn("HeadAudio failed", e); this.ha = null; }
    }
    return this;
  }

  // rig-agnostic: aim a bone so that (child - bone) points along dir (character space)
  _aim(boneName, childName, dirCS, w = 1) {
    const b = this.bone(boneName), c = this.bone(childName);
    if (!b || !c || w <= 0.001) return;
    b.updateWorldMatrix(true, false); c.updateWorldMatrix(false, false);
    const pb = b.getWorldPosition(_v1), pc = c.getWorldPosition(_v2);
    const cur = pc.sub(pb).normalize();
    const want = dirCS.clone().normalize().applyQuaternion(this.root.getWorldQuaternion(_q3));
    _q1.setFromUnitVectors(cur, want);
    if (w < 1) _q1.slerp(_q2.identity(), 1 - w);
    const bw = b.getWorldQuaternion(new Q());
    const nw = _q1.multiply(bw);
    const pw = b.parent.getWorldQuaternion(new Q()).invert();
    b.quaternion.copy(pw.multiply(nw));
  }
  // rotate a bone around a character-space axis
  _rot(boneName, axisCS, ang) {
    const b = this.bone(boneName);
    if (!b || Math.abs(ang) < 1e-5) return;
    b.updateWorldMatrix(true, false);
    const ax = axisCS.clone().applyQuaternion(this.root.getWorldQuaternion(_q3)).normalize();
    _q1.setFromAxisAngle(ax, ang);
    const nw = _q1.multiply(b.getWorldQuaternion(new Q()));
    b.quaternion.copy(b.parent.getWorldQuaternion(new Q()).invert().multiply(nw));
  }
  _restPose() {
    this.root.updateMatrixWorld(true);
    // relaxed arms (characters face +Z; their left side is +X)
    this._aim("leftUpperArm", "leftLowerArm", new V3(0.22, -1, 0.02));
    this._aim("rightUpperArm", "rightLowerArm", new V3(-0.22, -1, 0.02));
    this._aim("leftLowerArm", "leftHand", new V3(0.08, -1, 0.3));
    this._aim("rightLowerArm", "rightHand", new V3(-0.08, -1, 0.3));
    this.rest = {};
    for (const n of Object.keys(BONES)) { const b = this.bone(n); if (b) this.rest[n] = b.quaternion.clone(); }
  }
  async _setupVRMA() {
    this.mixer = new THREE.AnimationMixer(this.vrm.scene);
    this.clips = {};
    for (const a of ANIMS.list) {
      const va = await loadVRMA(a.url);
      if (va) { try { this.clips[a.name] = createVRMAnimationClip(va, this.vrm); } catch (e) { console.warn("vrma", a.name, e); } }
    }
    const idleName = Object.keys(this.clips).find((n) => /^idle/.test(n));
    if (idleName) { this.idleAction = this.mixer.clipAction(this.clips[idleName]); this.idleAction.play(); }
    else { this.mixer = null; }
  }
  _playClip(name) {
    if (!this.mixer || !this.clips?.[name]) return false;
    const act = this.mixer.clipAction(this.clips[name]);
    act.reset(); act.setLoop(THREE.LoopOnce, 1); act.clampWhenFinished = false; act.fadeIn(0.3).play();
    if (this.idleAction) this.idleAction.fadeOut(0.3);
    const back = () => { act.fadeOut(0.4); this.idleAction && this.idleAction.reset().fadeIn(0.4).play(); this.mixer.removeEventListener("finished", back); };
    this.mixer.addEventListener("finished", back);
    return true;
  }
  _makeBase() {
    const g = new THREE.Group();
    const ringM = new THREE.MeshBasicMaterial({ color: this.color, transparent: true, opacity: 0.55, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide });
    const ring = new THREE.Mesh(new THREE.RingGeometry(0.42, 0.5, 64), ringM); ring.rotation.x = -Math.PI / 2; ring.position.y = 0.005;
    const disc = new THREE.Mesh(new THREE.CircleGeometry(0.42, 48), new THREE.MeshBasicMaterial({ color: this.color, transparent: true, opacity: 0.08, blending: THREE.AdditiveBlending, depthWrite: false }));
    disc.rotation.x = -Math.PI / 2; disc.position.y = 0.004;
    g.add(ring, disc);
    // light beam (hologram projector)
    const beamM = new THREE.ShaderMaterial({ transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide,
      uniforms: { uColor: { value: this.color }, uLevel: this.U.uLevel, uTime: this.U.uTime, uOn: { value: 0 } },
      vertexShader: "varying vec2 vUv; void main(){ vUv=uv; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.0); }",
      fragmentShader: "uniform vec3 uColor; uniform float uLevel; uniform float uTime; uniform float uOn; varying vec2 vUv;" +
        "void main(){ float a=(1.0-vUv.y)*0.22*uOn*(0.7+uLevel*0.8)*(0.85+0.15*sin(uTime*3.0+vUv.x*30.0)); gl_FragColor=vec4(uColor*a,a); }" });
    const beam = new THREE.Mesh(new THREE.CylinderGeometry(0.34, 0.5, 2.2, 40, 1, true), beamM); beam.position.y = 1.1;
    g.add(beam);
    // particles
    const N = 70, pos = new Float32Array(N * 3);
    for (let i = 0; i < N; i++) { const a = Math.random() * 6.28, r = 0.15 + Math.random() * 0.35; pos.set([Math.cos(a) * r, Math.random() * 2, Math.sin(a) * r], i * 3); }
    const pg = new THREE.BufferGeometry(); pg.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    const pts = new THREE.Points(pg, new THREE.PointsMaterial({ color: this.color, size: 0.018, transparent: true, opacity: 0.0, blending: THREE.AdditiveBlending, depthWrite: false }));
    g.add(pts);
    this.base = { g, ring, ringM, beam, beamM, pts, disc };
    this.root.add(g);
  }
  setHologram(on) {
    this.holo = on;
    this.model.traverse((o) => {
      if (!o.isMesh) return;
      if (on) {
        if (!o.userData.origMat) o.userData.origMat = o.material;
        const mats = Array.isArray(o.material) ? o.material : [o.material];
        const hm = mats.map((m) => makeHolo(m, this.U));
        o.material = Array.isArray(o.material) ? hm : hm[0];
        o.renderOrder = 2;
      } else if (o.userData.origMat) { o.material = o.userData.origMat; o.renderOrder = 0; }
    });
    this.base.beamM.uniforms.uOn.value = on ? 1 : 0;
    this.base.pts.material.opacity = on ? 0.8 : 0;
  }
  setColor(c) { this.color.set(c); this.U.uColor.value.set(c); }
  setMood(m) {
    const tbl = this.vrm ? MOOD_VRM : MOOD_ARKIT;
    this.moodTarget = { ...(tbl[m] || {}) };
    this.moodName = m;
    clearTimeout(this._moodT);
    if (m !== "neutral" && m !== (this.cfg.mood || "neutral")) this._moodT = setTimeout(() => this.setMood(this.cfg.mood || "neutral"), 9000);
  }
  gesture(name) {
    const dur = { wave: 2.2, nod: 1.0, shake: 1.1, laugh: 1.6, shrug: 1.5, think: 2.6, bow: 1.8, dance: 4.0, point: 1.6, clap: 1.8 }[name];
    if (this._playClip(name)) return;
    if (!dur) return;
    this.gestures = this.gestures.filter((g) => g.name !== name);
    this.gestures.push({ name, t0: this.t, dur });
    if (name === "laugh") this.setMood("happy");
  }
  lookAt(pos) { this.lookPos.copy(pos); }

  _mouthLevel() {
    this.analyser.getFloatTimeDomainData(this.buf);
    let s = 0; for (let i = 0; i < this.buf.length; i += 2) s += this.buf[i] * this.buf[i];
    return clamp(Math.sqrt(s / (this.buf.length / 2)) * 5, 0, 1);
  }
  _setMorph(name, v) {
    for (const m of this.morphMeshes) { const i = m.morphTargetDictionary[name]; if (i !== undefined) m.morphTargetInfluences[i] = v; }
  }

  update(dt) {
    if (this._dl !== outInfo.extraDelay) { this._dl = outInfo.extraDelay; this.delay.delayTime.value = Math.max(0, 0.05 - this._dl); }
    this.t += dt;
    const t = this.t;
    if (this.ha) { try { this.ha.update(dt * 1000); } catch {} }
    const L = this._mouthLevel();
    this.level += (L - this.level) * (L > this.level ? 0.5 : 0.18);
    const talking = this.level > 0.04;
    // ---- visemes
    const target = [0, 0, 0, 0, 0];
    let any = false;
    for (const [k, v] of Object.entries(this.vis)) { const w = VIS[k]; if (!w || v < 0.01) continue; any = true; for (let i = 0; i < 5; i++) target[i] += w[i] * v; }
    for (let i = 0; i < 5; i++) target[i] *= 1.6;
    if (talking) target[0] = Math.max(target[0], this.level * (any ? 0.5 : 0.9));   // loudness keeps the jaw honest
    for (let i = 0; i < 5; i++) this.visOut[i] += (clamp(target[i], 0, 1) * (talking ? 1 : 0.4) - this.visOut[i]) * 0.5;
    // ---- blink
    this.nextBlink -= dt;
    if (this.nextBlink <= 0) { this.blinkT = 0.16; this.nextBlink = 1.5 + Math.random() * 4; }
    this.blinkT = Math.max(0, this.blinkT - dt);
    const blink = this.blinkT > 0 ? Math.sin((1 - this.blinkT / 0.16) * Math.PI) : 0;
    // ---- emotions (smooth)
    const keys = new Set([...Object.keys(this.moodTarget), ...Object.keys(this.moodCur)]);
    for (const k of keys) { const a = this.moodCur[k] || 0, b = this.moodTarget[k] || 0; this.moodCur[k] = a + (b - a) * Math.min(1, dt * 4); }
    if (this.vrm) {
      const em = this.vrm.expressionManager;
      if (em) {
        VRM_VIS.forEach((n, i) => this.expr.has(n) && em.setValue(n, this.visOut[i]));
        for (const [k, v] of Object.entries(this.moodCur)) if (this.expr.has(k)) em.setValue(k, v * (talking ? 0.7 : 1));
        if (this.expr.has("blink")) em.setValue("blink", Math.max(blink, (this.moodCur.relaxed || 0) * 0.3));
      }
    } else if (this.morphMeshes) {
      if (this.hasOculus) {
        for (const k of Object.keys(VIS)) this._setMorph(k, 0);
        for (const [k, v] of Object.entries(this.vis)) this._setMorph(k, talking ? clamp(v, 0, 1) : 0);
        if (!any && talking) this._setMorph("viseme_aa", this.level);
      }
      if (this.hasJaw) this._setMorph("jawOpen", clamp(this.visOut[0] * 0.5 + this.visOut[4] * 0.4 + (this.moodCur.jawOpen || 0), 0, 1));
      for (const [k, v] of Object.entries(this.moodCur)) if (k !== "jawOpen") this._setMorph(k, v);
      this._setMorph("eyeBlinkLeft", Math.max(blink, this.moodCur.eyeBlinkLeft || 0));
      this._setMorph("eyeBlinkRight", Math.max(blink, this.moodCur.eyeBlinkRight || 0));
    }
    // ---- body: reset to rest then layer procedural motion
    // reset to rest every frame (bones without animation tracks would otherwise accumulate procedural offsets)
    for (const [n, q] of Object.entries(this.rest)) this.bone(n)?.quaternion.copy(q);
    if (this.mixer) this.mixer.update(dt);
    const X = new V3(1, 0, 0), Y = new V3(0, 1, 0), Z = new V3(0, 0, 1);
    const br = Math.sin(t * 1.6);
    this._rot("spine", X, br * 0.012);
    this._rot("chest", X, br * 0.015);
    this._rot("hips", Z, Math.sin(t * 0.37) * 0.015);
    this._rot("spine", Z, Math.sin(t * 0.31 + 1) * 0.02);
    // head: look at target + micro motion + talking nods
    const hb = this.bone("head");
    if (hb) {
      const hp = hb.getWorldPosition(new V3());
      const d = this.lookPos.clone().sub(hp).applyQuaternion(this.root.getWorldQuaternion(new Q()).invert());
      const yaw = clamp(Math.atan2(d.x, d.z), -0.7, 0.7), pitch = clamp(-Math.atan2(d.y, Math.hypot(d.x, d.z)), -0.35, 0.35);
      this.yaw = (this.yaw || 0) + (yaw - (this.yaw || 0)) * Math.min(1, dt * 3);
      this.pitch = (this.pitch || 0) + (pitch - (this.pitch || 0)) * Math.min(1, dt * 3);
      this._rot("neck", Y, this.yaw * 0.4); this._rot("head", Y, this.yaw * 0.5);
      this._rot("neck", X, this.pitch * 0.35); this._rot("head", X, this.pitch * 0.4);
      this._rot("head", Z, Math.sin(t * 0.7) * 0.03 + Math.sin(t * 1.9) * 0.01);
      if (talking) { this._rot("head", X, Math.sin(t * 7.5) * 0.035 * this.level + this.level * 0.03); this._rot("head", Y, Math.sin(t * 3.1) * 0.03 * this.level); }
    }
    if (this.vrm && this.vrm.lookAt) { this.lookTarget.position.copy(this.lookPos); this.lookTarget.updateMatrixWorld(); }
    // talking hands: subtle beat gestures
    if (talking) {
      const k = this.level * 0.5;
      this._aim("rightLowerArm", "rightHand", new V3(-0.1 + Math.sin(t * 2.3) * 0.15, -0.7, 0.75), k);
      this._aim("leftLowerArm", "leftHand", new V3(0.1 + Math.sin(t * 2.0 + 1) * 0.15, -0.75, 0.7), k * 0.6);
    }
    // ---- gestures
    this.gestures = this.gestures.filter((g) => t - g.t0 < g.dur);
    for (const g of this.gestures) {
      const p = (t - g.t0) / g.dur, env = ease(clamp(Math.min(p / 0.2, (1 - p) / 0.2), 0, 1)), s = t - g.t0;
      switch (g.name) {
        case "wave":
          this._aim("rightUpperArm", "rightLowerArm", new V3(-0.55, 0.6, 0.25), env);
          this._aim("rightLowerArm", "rightHand", new V3(-0.15 + Math.sin(s * 11) * 0.35, 1, 0.15), env); break;
        case "nod": this._rot("head", X, Math.sin(s * 9) * 0.16 * env); break;
        case "shake": this._rot("head", Y, Math.sin(s * 9) * 0.2 * env); break;
        case "laugh":
          this._rot("head", X, (-0.12 + Math.sin(s * 14) * 0.05) * env); this._rot("chest", X, Math.sin(s * 14) * 0.03 * env); break;
        case "shrug":
          this._aim("leftLowerArm", "leftHand", new V3(0.55, -0.1, 0.8), env); this._aim("rightLowerArm", "rightHand", new V3(-0.55, -0.1, 0.8), env);
          this._rot("head", Z, 0.12 * env); this._rot("leftShoulder", Z, 0.12 * env); this._rot("rightShoulder", Z, -0.12 * env); break;
        case "think":
          this._aim("rightUpperArm", "rightLowerArm", new V3(-0.15, -0.55, 0.6), env);
          this._aim("rightLowerArm", "rightHand", new V3(0.35, 0.85, 0.3), env); this._rot("head", Z, -0.1 * env); this._rot("head", X, 0.08 * env); break;
        case "bow": this._rot("spine", X, 0.35 * env); this._rot("chest", X, 0.15 * env); this._rot("head", X, 0.2 * env); break;
        case "point":
          this._aim("rightUpperArm", "rightLowerArm", new V3(-0.25, 0.05, 1), env); this._aim("rightLowerArm", "rightHand", new V3(-0.2, 0.1, 1), env); break;
        case "clap": {
          const c = Math.abs(Math.sin(s * 8));
          this._aim("leftUpperArm", "leftLowerArm", new V3(0.2, -0.55, 0.8), env); this._aim("rightUpperArm", "rightLowerArm", new V3(-0.2, -0.55, 0.8), env);
          this._aim("leftLowerArm", "leftHand", new V3(-0.4 + c * 0.6, 0.2, 0.9), env); this._aim("rightLowerArm", "rightHand", new V3(0.4 - c * 0.6, 0.2, 0.9), env); break; }
        case "dance": {
          const b = Math.sin(s * 6.5);
          this._rot("hips", Z, b * 0.12 * env); this._rot("spine", Z, -b * 0.1 * env); this._rot("head", Z, b * 0.1 * env);
          this._aim("leftUpperArm", "leftLowerArm", new V3(0.7, 0.4 + b * 0.4, 0.2), env); this._aim("rightUpperArm", "rightLowerArm", new V3(-0.7, 0.4 - b * 0.4, 0.2), env);
          this.model.position.y = Math.abs(Math.sin(s * 6.5)) * 0.03 * env; break; }
      }
    }
    if (!this.gestures.some((g) => g.name === "dance")) this.model.position.y += (0 - this.model.position.y) * 0.2;
    if (this.vrm) this.vrm.update(dt);
    // ---- base + hologram reactivity
    this.U.uTime.value = t; this.U.uLevel.value = this.level;
    this.U.uGlitch.value = this.holo ? clamp((this.level - 0.35) * 2.5, 0, 1) + (Math.random() < 0.004 ? 1 : 0) : 0;
    const act = this.active ? 1 : 0.35;
    this.base.ringM.opacity = 0.25 + act * 0.3 + this.level * 0.6;
    this.base.ring.scale.setScalar(1 + this.level * 0.25 + Math.sin(t * 2) * 0.01);
    this.base.disc.material.opacity = 0.05 + this.level * 0.25;
    if (this.holo) {
      const arr = this.base.pts.geometry.attributes.position.array;
      for (let i = 1; i < arr.length; i += 3) { arr[i] += dt * (0.25 + this.level * 1.2); if (arr[i] > 2.1) arr[i] = 0; }
      this.base.pts.geometry.attributes.position.needsUpdate = true;
    }
  }

  info() {
    const ex = this.vrm ? [...(this.expr || [])] : (this.morphMeshes || []).flatMap((m) => Object.keys(m.morphTargetDictionary));
    const bones = Object.keys(BONES).filter((n) => this.bone(n));
    return { vrm: this.vrm ? (this.vrm.meta?.metaVersion || "0") : "glb", mouth: ["aa", "viseme_aa", "jawOpen"].some((x) => ex.includes(x)),
      blink: ["blink", "blinkLeft", "eyeBlinkLeft"].some((x) => ex.includes(x)), emo: ["happy", "mouthSmileLeft"].some((x) => ex.includes(x)),
      bones: bones.length, headY: +(this.headY || 0).toFixed(2), clips: Object.keys(this.clips || {}), idle: !!this.idleAction };
  }
  dispose() {
    try { this.input.disconnect(); this.delay.disconnect(); this.ha && this.ha.disconnect(); } catch {}
    this.root.removeFromParent();
    this.root.traverse((o) => { if (o.geometry) o.geometry.dispose(); const ms = o.material ? (Array.isArray(o.material) ? o.material : [o.material]) : []; ms.forEach((m) => { m.map && m.map.dispose(); m.dispose(); }); });
    if (this.vrm) VRMUtils.deepDispose(this.vrm.scene);
  }
}

// ------------------------------------------------------------------------------------------- Stage
export class Stage {
  constructor(el) {
    this.el = el;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: "high-performance" });
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping; this.renderer.toneMappingExposure = 1.05;
    this.quality("high");
    el.appendChild(this.renderer.domElement);
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color("#060818");
    this.scene.fog = new THREE.Fog("#060818", 6, 16);
    this.camera = new THREE.PerspectiveCamera(28, 1, 0.05, 50);
    this.camera.position.set(0, 1.45, 3.2);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true; this.controls.enablePan = false; this.controls.minDistance = 0.8; this.controls.maxDistance = 8;
    this.controls.maxPolarAngle = Math.PI * 0.55;
    this.controls.target.set(0, 1.35, 0);
    const hemi = new THREE.HemisphereLight("#bfd9ff", "#1a1030", 1.6);
    const key = new THREE.DirectionalLight("#ffffff", 2.2); key.position.set(1.5, 3, 3);
    this.rimA = new THREE.DirectionalLight("#00e5ff", 2.0); this.rimA.position.set(-3, 2, -2);
    this.rimB = new THREE.DirectionalLight("#b15cff", 1.6); this.rimB.position.set(3, 2, -2);
    this.scene.add(hemi, key, this.rimA, this.rimB);
    const grid = new THREE.GridHelper(30, 60, "#0a3a55", "#0a2035"); grid.material.transparent = true; grid.material.opacity = 0.5;
    this.scene.add(grid);
    const floor = new THREE.Mesh(new THREE.CircleGeometry(12, 64), new THREE.MeshStandardMaterial({ color: "#070a1a", roughness: 0.35, metalness: 0.6 }));
    floor.rotation.x = -Math.PI / 2; floor.position.y = -0.002; this.scene.add(floor);
    this.chars = new Map(); this.running = false; this._last = performance.now();
    this.fps = 0; this._fc = 0; this._ft = 0; this.activeId = null;
    new ResizeObserver(() => this.resize()).observe(el);
    this.resize();
  }
  quality(q) {
    this.q = q;
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, q === "low" ? 0.75 : q === "medium" ? 1 : 1.5));
  }
  resize() {
    const w = this.el.clientWidth || innerWidth, h = this.el.clientHeight || innerHeight;
    this.renderer.setSize(w, h, false); this.camera.aspect = w / h; this.camera.updateProjectionMatrix();
    this.renderer.domElement.style.width = "100%"; this.renderer.domElement.style.height = "100%";
  }
  get(id) { return this.chars.get(id); }

  async setCast(list, onProgress) {
    const want = new Set(list.map((c) => c.id + "|" + c.url));
    for (const [id, ch] of this.chars) if (!want.has(id + "|" + ch.cfg.url)) { ch.dispose(); this.chars.delete(id); }
    let done = 0;
    await Promise.all(list.map(async (cfg) => {
      let ch = this.chars.get(cfg.id);
      if (!ch) {
        ch = new Character(this, cfg);
        try { await ch.load((f) => onProgress && onProgress((done + f) / list.length)); }
        catch (e) { console.error("avatar load failed", cfg.url, e); ch.failed = true; return; }
        this.chars.set(cfg.id, ch); this.scene.add(ch.root);
      } else {
        ch.cfg = cfg; ch.setColor(cfg.color || "#00e5ff"); if (!!cfg.hologram !== !!ch.holo) ch.setHologram(!!cfg.hologram);
      }
      ch.setMood(cfg.mood || "neutral"); done++;
    }));
    this.order = list.map((c) => c.id).filter((id) => this.chars.has(id));
    this.layout();
    const first = list[0];
    if (first?.color) { this.rimA.color.set(first.color); }
    return this.order.length;
  }
  layout() {
    const n = this.order.length;
    const spacing = n <= 1 ? 0 : n === 2 ? 1.25 : 1.1;
    this.order.forEach((id, i) => {
      const ch = this.chars.get(id), x = (i - (n - 1) / 2) * spacing;
      ch.root.position.set(x, 0, n > 2 && (i === 0 || i === n - 1) ? -0.25 : 0);
      ch.root.rotation.y = n <= 1 ? 0 : -x * 0.25;
      ch.root.updateMatrixWorld(true);
    });
    const cs = this.order.map((id) => this.chars.get(id));
    const face = Math.max(...cs.map((c) => c.faceY || 1.5));
    const span = Math.max(...cs.map((c) => (c.topY - c.headY) || 0.25));
    const dist = n <= 1 ? 2.2 + span * 1.5 : n === 2 ? 3.9 : 5.2;
    this.camTarget = new V3(0, n <= 1 ? face - 0.32 : face - 0.55, 0);
    this.camPos = new V3(0, face + (n <= 1 ? 0.0 : 0.1), dist);
    this.camera.position.copy(this.camPos); this.controls.target.copy(this.camTarget); this.controls.update();
  }
  setActive(id) {
    this.activeId = id;
    for (const [cid, ch] of this.chars) {
      ch.active = cid === id;
      const sp = this.chars.get(id);
      if (sp && cid !== id && sp.bone("head")) ch.lookAt(sp.bone("head").getWorldPosition(new V3()).lerp(this.camera.position, 0.45));
    }
  }
  start() {
    if (this.running) return; this.running = true; this._last = performance.now();
    const loop = () => {
      if (!this.running) return;
      const now = performance.now(); const dt = Math.min(0.1, (now - this._last) / 1000); this._last = now;
      for (const [id, ch] of this.chars) {
        if (id === this.activeId || this.chars.size === 1 || !this.activeId) ch.lookAt(this.camera.position);
        ch.update(dt);
      }
      this.controls.update();
      this.renderer.render(this.scene, this.camera);
      this._fc++; this._ft += dt; if (this._ft > 1) { this.fps = Math.round(this._fc / this._ft); this._fc = 0; this._ft = 0; }
      requestAnimationFrame(loop);
    };
    requestAnimationFrame(loop);
  }
  stop() { this.running = false; }
  stats() {
    const i = this.renderer.info;
    return { fps: this.fps, calls: i.render.calls, tris: i.render.triangles, geos: i.memory.geometries, tex: i.memory.textures };
  }
}

// ------------------------------------------------------------------------------------------- thumbnails
let thumbQueue = Promise.resolve();
let thumbStage = null;
const thumbMem = new Map();
export function thumbFor(url, color = "#00e5ff", holo = false) {
  const key = "sada-thumb2:" + url + (holo ? ":h" : "");
  if (thumbMem.has(key)) return thumbMem.get(key);
  let cached = null;
  try { cached = localStorage.getItem(key); } catch {}
  if (cached) { const p = Promise.resolve(cached); thumbMem.set(key, p); return p; }
  const p = (thumbQueue = thumbQueue.then(async () => {
    try {
      if (!thumbStage) {
        const el = document.createElement("div");
        el.style.cssText = "position:fixed;left:-9999px;top:0;width:360px;height:360px;";
        document.body.appendChild(el);
        thumbStage = new Stage(el); thumbStage.renderer.setPixelRatio(1); thumbStage.renderer.setSize(360, 360, false);
        thumbStage.camera.aspect = 1; thumbStage.camera.updateProjectionMatrix();
        thumbStage.renderer.preserveDrawingBuffer = true;
      }
      const ts = thumbStage;
      await ts.setCast([{ id: "thumb", url, color, hologram: holo, mood: "happy" }]);
      const ch = ts.get("thumb");
      if (!ch) return null;
      for (let i = 0; i < 12; i++) ch.update(1 / 30);
      const fy = ch.faceY || 1.5, span = Math.max(0.3, (ch.topY - ch.headY) * 1.4 + 0.22);
      ts.camera.position.set(0.12 * span, fy + 0.02, span * 2.3); ts.camera.lookAt(0, fy - span * 0.18, 0);
      ts.controls.target.set(0, fy - span * 0.18, 0);
      ts.renderer.render(ts.scene, ts.camera);
      const src = ts.renderer.domElement.toDataURL("image/jpeg", 0.82);
      try { localStorage.setItem(key, src); } catch {}
      ch.dispose(); ts.chars.delete("thumb");
      return src;
    } catch (e) { console.warn("thumb failed", url, e); return null; }
  }));
  thumbMem.set(key, p);
  return p;
}
