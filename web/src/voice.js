// Push-to-talk + spoken replies, with an audio level for the Thread. Uses the backend's /voice/* (OpenAI or Sarvam).
import { BASE, NATIVE, headers } from "./api.js";
import { trace } from "./trace.js";

let ac;
const ctx = () => (ac ||= new (window.AudioContext || window.webkitAudioContext)());

// Inside the Android app the microphone, transcription and levels come from the native bridge.
function nativeRecording(onLevel) {
  let finish;
  window.__native = {
    ...(window.__native || {}),
    level: (l) => onLevel(Math.min(1, Number(l) || 0)),
    transcribing: () => {},
    transcript: (p) => finish?.(typeof p === "string" ? JSON.parse(p) : p),
    callState: () => {},
    refresh: () => {},
  };
  NATIVE.startListening();
  return Promise.resolve(() => new Promise((resolve) => { finish = resolve; NATIVE.stopListening(); }));
}

export async function startRecording(onLevel) {
  await ctx().resume();
  if (NATIVE) return nativeRecording(onLevel);
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  const rec = new MediaRecorder(stream);
  const chunks = [];
  rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  const an = ctx().createAnalyser();
  an.fftSize = 1024;
  ctx().createMediaStreamSource(stream).connect(an);
  const buf = new Uint8Array(an.fftSize);
  let alive = true;
  (function loop() {
    if (!alive) return onLevel(0);
    an.getByteTimeDomainData(buf);
    let s = 0;
    for (const v of buf) s += (v - 128) ** 2;
    onLevel(Math.min(1, Math.sqrt(s / buf.length) / 40));
    requestAnimationFrame(loop);
  })();
  rec.start();
  return () =>
    new Promise((resolve) => {
      rec.onstop = () => {
        alive = false;
        stream.getTracks().forEach((t) => t.stop());
        resolve(new Blob(chunks, { type: rec.mimeType || "audio/webm" }));
      };
      rec.stop();
    });
}

// ---- Hands-free conversation (browsers): the mic stays open, a sentence is sent when you stop talking, and
// talking over the answer stops it. Same tuning as the notification bar: in the middle, not too sensitive, not deaf.
const MIN_LEVEL = 0.012, NOISE_MULT = 3.5, ONSET_MS = 120, MIN_SPEECH_MS = 260, END_SILENCE_MS = 600;
// Barge-in, the same design as the bar (overlay.html): level alone cannot tell its own voice from yours, so it knows
// exactly what it is playing, 30 ms by 30 ms, and how much of that comes back. Clearly above that, held 150 ms, is you.
const BARGE_VOICE = 0.02, BARGE_RATIO = 1.8, BARGE_OVER = 1.5;
const BARGE_MS = 150, BARGE_HEAD_MS = 150, BARGE_LEAK_MAX = 0.35;

let chaining = false;                         // true for the whole answer, also in the gap between its sentences
export const isSpeaking = () => !!playing || chaining;
let saidNow = "";                             // the sentence playing now: a transcript of it is its own voice
let playEnv = null, playAt = 0;               // the loudness of the sentence playing now, and when it started
let leakGain = 0.2, leakLevel = 0.01;         // how much of its own voice comes back, and how loud that is right now
function envelope(buffer) {                   // 30 ms loudness of a clip, to compare the microphone against
  const data = buffer.getChannelData(0), step = Math.max(1, Math.round(buffer.sampleRate * 0.03)), out = [];
  for (let i = 0; i < data.length; i += step) {
    let sum = 0;
    for (let k = i, end = Math.min(data.length, i + step); k < end; k++) sum += data[k] * data[k];
    out.push(Math.sqrt(sum / (Math.min(data.length, i + step) - i)));
  }
  return out;
}
function playedNow() {
  if (!playEnv) return 0;
  const at = Math.floor((ctx().currentTime - playAt) / 0.03);
  return at >= 0 && at < playEnv.length ? playEnv[at] : 0;
}
let bargeOf = null;                           // what it was saying when you talked over it, until the clip is sent
export const bargeEcho = () => { const was = bargeOf; bargeOf = null; return was || ""; };
export const speakGeneration = () => generation;

function wav(frames, rate) {
  const n = frames.reduce((a, f) => a + f.length, 0);
  const view = new DataView(new ArrayBuffer(44 + n * 2));
  const tag = (o, s) => [...s].forEach((ch, i) => view.setUint8(o + i, ch.charCodeAt(0)));
  tag(0, "RIFF"); view.setUint32(4, 36 + n * 2, true); tag(8, "WAVE"); tag(12, "fmt ");
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  tag(36, "data"); view.setUint32(40, n * 2, true);
  let o = 44;
  for (const f of frames) for (const v of f) { view.setInt16(o, Math.round(Math.max(-1, Math.min(1, v)) * 32767), true); o += 2; }
  return new Blob([view], { type: "audio/wav" });
}

const IDLE_OFF_MS = 90 * 1000;       // no speech for this long: the mic switches itself off

export async function startConversation({ onLevel = () => {}, onHeard = () => {}, onUtterance, onIdle = () => {} }) {
  const c = ctx();
  trace("mic.on", { state: c.state });
  await c.resume();
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
  const src = c.createMediaStreamSource(stream);
  const proc = c.createScriptProcessor(1024, 1, 1);
  const quiet = c.createGain();
  quiet.gain.value = 0;                                       // keeps the graph running without playing the mic back
  src.connect(proc); proc.connect(quiet); quiet.connect(c.destination);
  trace("mic.ready", { sampleRate: c.sampleRate });
  const frameMs = (1024 / c.sampleRate) * 1000;
  let preroll = [], capture = null, onset = 0, noise = 0.003, talkOver = 0, speakStart = 0, alive = true;
  let lastActivity = Date.now();
  const idleTimer = setInterval(() => {                     // the mic never stays open on its own
    if (alive && !capture && !isSpeaking() && Date.now() - lastActivity > IDLE_OFF_MS) onIdle("quiet");
  }, 5000);
  const hide = () => { if (document.hidden && alive) onIdle("hidden"); };    // the app or tab went to the background
  document.addEventListener("visibilitychange", hide);
  proc.onaudioprocess = (e) => {
    if (!alive) return;
    const x = new Float32Array(e.inputBuffer.getChannelData(0));
    let sum = 0;
    for (const v of x) sum += v * v;
    const level = Math.sqrt(sum / x.length);
    onLevel(Math.min(1, level * 3.2));
    if (isSpeaking() && !capture) {                           // barge-in: what stops the answer is you, never its own voice
      preroll.push(x); if (preroll.length > 14) preroll.shift();
      const played = playedNow();                              // what its own sentence is doing at this instant
      const expected = Math.min(leakGain, BARGE_LEAK_MAX) * played;
      const warm = performance.now() - speakStart < BARGE_HEAD_MS;   // the first moments only teach it its own leak
      const bar = Math.max(BARGE_VOICE, leakLevel * BARGE_OVER, expected * BARGE_RATIO, noise * 3);
      const loud = !warm && level >= bar;
      if (!loud) {                                             // learn its own leak, never from a frame that is you
        leakLevel = leakLevel * 0.85 + level * 0.15;
        if (played > 0.05) leakGain = leakGain * 0.9 + Math.min(0.6, level / played) * 0.1;
      }
      talkOver = loud ? talkOver + frameMs : 0;                // a gap in its own voice starts over: only your speech runs on
      if (talkOver >= BARGE_MS) {
        talkOver = 0;
        bargeOf = saidNow;
        trace("barge-in", { level: +level.toFixed(4), played: +played.toFixed(4), gain: +leakGain.toFixed(2),
                            bar: +bar.toFixed(4), at_ms: Math.round(performance.now() - speakStart) });
        stopSpeaking();                                        // silent at once, and no queued sentence follows it
        capture = { frames: preroll.slice(-5), speech: Math.round(BARGE_MS * 0.8), silence: 0 };   // sent only if you go on
        preroll = [];
        onHeard();
      }
      return;
    }
    const voiced = level >= Math.max(MIN_LEVEL, noise * NOISE_MULT);
    if (voiced) lastActivity = Date.now();
    if (!capture) {
      preroll.push(x); if (preroll.length > 10) preroll.shift();
      onset = voiced ? onset + frameMs : 0;
      if (onset >= ONSET_MS) { capture = { frames: [...preroll], speech: onset, silence: 0 }; trace("speech.start", { level: +level.toFixed(4), noise: +noise.toFixed(4) }); onHeard(); }
      else if (!voiced) noise = noise * 0.95 + level * 0.05;
      return;
    }
    capture.frames.push(x);
    capture.speech += voiced ? frameMs : 0;
    capture.silence = voiced ? 0 : capture.silence + frameMs;
    if (capture.silence < END_SILENCE_MS && capture.frames.length * frameMs < 20000) return;
    const { frames, speech, silence } = capture;
    capture = null; preroll = []; onset = 0;
    trace(speech >= MIN_SPEECH_MS ? "speech.end" : "speech.dropped", { speech_ms: Math.round(speech), total_ms: Math.round(frames.length * frameMs), min_ms: MIN_SPEECH_MS });
    if (speech >= MIN_SPEECH_MS) {
      const trim = Math.max(0, Math.floor((silence - 150) / frameMs));
      onUtterance(wav(trim ? frames.slice(0, -trim) : frames, c.sampleRate));
    }
  };
  const stop = async (flush = true) => {
    trace("mic.off", { flush, capturing: !!capture });
    clearInterval(idleTimer);
    document.removeEventListener("visibilitychange", hide);
    if (flush && capture && capture.speech >= MIN_SPEECH_MS) onUtterance(wav(capture.frames, c.sampleRate));   // spoke then muted: still send it
    capture = null;
    alive = false;
    proc.onaudioprocess = null;
    try { proc.disconnect(); src.disconnect(); } catch { /* already disconnected */ }
    stream.getTracks().forEach((t) => t.stop());
    onLevel(0);
  };
  stop.conversation = true;
  return stop;
}

export async function transcribe(blob, extra = {}, echoOf = "") {
  const fd = new FormData();
  fd.append("audio", blob, blob.type.includes("wav") ? "speech.wav" : blob.type.includes("mp4") ? "speech.mp4" : "speech.webm");
  if (echoOf) fd.append("echo_of", echoOf.slice(0, 600));   // what it was saying: its own voice can never become a turn
  const r = await fetch(BASE + "/api/v1/voice/transcribe", {
    method: "POST", body: fd, headers: { ...headers(), ...extra }, signal: AbortSignal.timeout(20000),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
  return r.json();
}

// ---- speaking before the turn is over --------------------------------------------------------------
// A spoken request can produce its first sentence long before the whole turn finishes (the backend publishes them on
// /api/v1/voice/live while the model and tools are still working). Each one is spoken as it arrives, in order, and the
// final reply then only speaks what has not been said yet -- so the first sound comes after the first sentence, not
// after the last tool call.
let earlyChain = Promise.resolve();
export function whenSaid() {
  return earlyChain;
}

export function speakSoon(text, onLevel, lang = "en-IN") {
  const said = (text || "").trim();
  if (!said) return earlyChain;
  const mine = generation;
  earlyChain = earlyChain.then(async () => {
    if (mine !== generation) return;                 // stopped (new request / the user talked over it)
    chaining = true;                                 // nothing else starts listening while an answer is playing
    saidNow = said;
    try {
      await ctx().resume().catch(() => {});
      await play(await clip(said, lang), onLevel);
    } catch { /* the final reply still says it */ }
  }).catch(() => {});
  return earlyChain;
}

let playing = null, generation = 0;
export function stopSpeaking() {                 // a new request or the mic cuts the answer off
  generation++;
  try { playing?.stop(); } catch { /* already finished */ }
  playing = null;
  if ("speechSynthesis" in window) speechSynthesis.cancel();
}

// The first sentence is voiced and played while the rest is still being made, so the answer starts after ~1 s, not after
// the whole text has been synthesized (long answers used to wait 2-4 s in silence).
function chunks(text) {
  const t = (text || "").trim();
  if (t.length <= 130) return [t];
  const m = t.match(/^[\s\S]{40,200}?[.!?।](?=\s|$)/);          // the first sentence (at least 40 chars so "Hi." isn't alone)
  if (!m) return [t];
  const rest = t.slice(m[0].length).trim();
  return rest ? [m[0].trim(), rest] : [t];
}

async function clip(text, lang) {
  const r = await fetch(BASE + "/api/v1/voice/speak", {
    method: "POST",
    headers: headers({ "content-type": "application/json" }),
    body: JSON.stringify({ text, language: lang }),
    signal: AbortSignal.timeout(20000),
  });
  if (!r.ok) throw new Error("no tts");
  return ctx().decodeAudioData(await r.arrayBuffer());
}

function play(audio, onLevel) {
  return new Promise((resolve) => {
    const src = ctx().createBufferSource();
    if (!playing) { leakLevel = 0.01; speakStart = performance.now(); }   // sound starts here: learn its own leak from now
    playEnv = envelope(audio); playAt = ctx().currentTime;               // what it is saying, to compare the mic against
    playing = src;
    const an = ctx().createAnalyser();
    an.fftSize = 1024;
    src.buffer = audio;
    src.connect(an);
    an.connect(ctx().destination);
    const buf = new Uint8Array(an.fftSize);
    let on = true;
    src.onended = () => { on = false; if (playing === src) { playing = null; playEnv = null; } onLevel(0); resolve(); };
    (function loop() {
      if (!on) return;
      an.getByteTimeDomainData(buf);
      let sum = 0;
      for (const v of buf) sum += (v - 128) ** 2;
      onLevel(Math.min(1, Math.sqrt(sum / buf.length) / 40));
      requestAnimationFrame(loop);
    })();
    src.start();
  });
}

export async function speak(text, onLevel, onEnd, lang = "en-IN") {
  const mine = ++generation;
  chaining = true;
  saidNow = text || saidNow;
  try {
    const parts = chunks(text);
    const pending = parts.map((t) => ({ t, clip: clip(t, lang) }));   // all sentences are requested at once
    pending.slice(1).forEach((q) => q.clip.catch(() => {}));     // a late failure is handled when its turn comes
    await ctx().resume().catch(() => {});                       // a WebView starts the audio context suspended: wake it
    if (ctx().state !== "running") throw new Error("audio blocked");   // -> falls back to the device voice
    for (const q of pending) {
      const audio = await q.clip;
      if (mine !== generation) break;                           // stopped (new request / the user talked over it)
      saidNow = q.t;
      await play(audio, onLevel);
      if (mine !== generation) break;
    }
    chaining = false;
    onEnd();
  } catch {
    chaining = false;
    onEnd(false);
  }
}
