import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import Thread from "../Thread.jsx";
import { ApprovalCards, Progress, usePendingApprovals, useSuggestions } from "../Cards.jsx";
import { activityBegin, activityEnd, useActivity } from "../activity.js";
import { api, NATIVE } from "../api.js";
import Chats from "../Chats.jsx";
import Target from "../Target.jsx";
import { addressed, wakeReason } from "../wake.js";
import { trace } from "../trace.js";
import { bargeEcho, isSpeaking, speak, speakGeneration, speakSoon, startConversation, startRecording, stopSpeaking, transcribe, whenSaid } from "../voice.js";

const ACTIVE_TASKS = new Set(["CREATED", "PLANNING", "RUNNING", "SYNTHESIZING"]);
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const greeting = () => { const h = new Date().getHours(); return h < 5 ? "Still up?" : h < 12 ? "Good morning." : h < 17 ? "Good afternoon." : h < 21 ? "Good evening." : "Good night."; };

// Web app | Line bar: where voice and typing happen. The other surface mirrors the same session.
function ModeSwitch({ onMode }) {
  const [s, setS] = useState({ available: false, visible: false, busy: false, locked: false });
  const [error, setError] = useState("");
  const refresh = useCallback(async () => {
    try {
      const r = await api("/api/v1/line");
      setS((p) => ({ ...p, ...r }));
      onMode(r.visible);
    } catch {
      /* offline */
    }
  }, [onMode]);
  useEffect(() => {
    if (NATIVE) return;
    refresh();
    const i = setInterval(refresh, 5000);
    return () => clearInterval(i);
  }, [refresh]);
  if (!s.available || NATIVE) return null;        // Line bar lives on the laptop; the phone app has no such switch
  const locked = s.locked;
  const flip = async () => {
    if (locked) return;
    setS((p) => ({ ...p, busy: true }));
    setError("");
    try {
      const r = await api("/api/v1/line", { method: "PUT", body: JSON.stringify({ visible: !s.visible }) });
      setS({ ...r, busy: false });
      onMode(r.visible);
    } catch (err) {
      setS((p) => ({ ...p, busy: false }));
      setError(err.message);
    }
  };
  return (
    <div>
    <button className="mode" role="switch" aria-checked={s.visible} aria-pressed={s.visible} disabled={s.busy || locked} onClick={flip}
      title={locked ? "Finish the current call or recording first" : "Choose where you talk to Line"}>
      <span className="web">Web app</span>
      <span className="line">Line bar</span>
    </button>
    <div className="line-style" role="radiogroup" aria-label="How Line looks on the desktop">
      {[["bar", "Bar"], ["round", "Round"]].map(([v, label]) => (
        <button key={v} role="radio" aria-checked={(s.style || "bar") === v} className={(s.style || "bar") === v ? "on" : ""}
          title={v === "round" ? "A small circle in the corner that opens into the bar" : "The notification bar in the corner"}
          onClick={async () => {
            try {
              const r = await api("/api/v1/line", { method: "PUT", body: JSON.stringify({ style: v }) });
              setS((p) => ({ ...p, ...r }));
            } catch (err) { setError(err.message); }
          }}>{label}</button>
      ))}
    </div>
    {error && <p role="alert">{error}</p>}
    </div>
  );
}

export default function Talk({ visible }) {
  const [state, setState] = useState({});
  const [shown, setShown] = useState([]);
  const suggestions = useSuggestions();
  const [mood, setMood] = useState("idle");
  const [status, setStatus] = useState("Tap the line to talk");
  const [text, setText] = useState("");
  const [rec, setRec] = useState(null);
  const level = useRef(0);
  const endRef = useRef(null);
  const convoRef = useRef(null);
  const innerRef = useRef(null);
  const stick = useRef(true);                    // stay on the newest message unless the reader scrolled up on purpose
  const busy = useRef(false);
  const reqId = useRef(0);
  const convoOn = useRef(false);
  const lastExchange = useRef(0);                 // when Line last answered: follow-ups need no name for a while
  const micStart = useRef(0);
  const micOpening = useRef(false);
  const [lineMode, setLineMode] = useState(false);
  const lineOwnsMic = useRef(false);
  const onMode = useCallback((visible) => {
    lineOwnsMic.current = Boolean(visible) && !NATIVE;
    setLineMode(lineOwnsMic.current);
  }, []);

  const [working, setWorking] = useState(false);
  const pending = usePendingApprovals(state?.approvals || []).length > 0;
  const lastUser = shown.map((m) => m.role).lastIndexOf("user");

  const syncTurns = useCallback(async () => {
    const { turns } = await api("/api/v1/session/turns");
    setShown(turns.map((turn) => ({ id: turn.seq, role: turn.role, content: turn.text })));
  }, []);
  useEffect(() => {
    const refresh = () => { if (!busy.current) syncTurns().catch(() => {}); };
    refresh();
    const timer = setInterval(refresh, 2500);
    return () => clearInterval(timer);
  }, [syncTurns]);

  const feed = useActivity();
  useEffect(() => {
    if (!lineMode) return;
    convoOn.current = false;
    stopSpeaking();
    if (rec?.conversation) { void rec(false); setRec(null); }
  }, [lineMode, rec]);

  const feedSize = feed.steps.length + feed.agents.length + feed.approvals.length;
  const pin = useCallback((smooth) => {
    const el = convoRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  }, []);
  useEffect(() => { if (stick.current) pin(true); }, [shown.length, pin]);        // a new message: glide down to it
  useEffect(() => {
    // Steps appearing, finishing and folding away change the height. Re-pin to the bottom at once (no animation, so no
    // up-and-down), but only while the reader is at the bottom; scrolling up to read stays put.
    const inner = innerRef.current;
    if (!inner || typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(() => { if (stick.current) pin(false); });
    ro.observe(inner);
    return () => ro.disconnect();
  }, [pin]);
  const onConvoScroll = (e) => {
    const el = e.currentTarget;
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 160;
  };

  const send = async (t, byVoice = false, language) => {
    const v = (t ?? text).trim();
    if (!v) return;
    stopSpeaking();                              // a new request cuts off the old answer
    const speakAt = speakGeneration();
    const id = ++reqId.current;                  // a new request is always accepted; the screen follows the newest one
    stick.current = true;                        // sending always jumps to the bottom
    setShown((list) => [...list, { id: "pending-" + id, role: "user", content: v }]);   // show what you sent at once; the real turn replaces it on the next sync
    busy.current = true;
    setWorking(true);
    activityBegin();                  // live steps + approvals for this request, polled while the request runs
    setText("");
    setMood("thinking");
    setStatus("Working…");
    setState({});
    const saidEarly = [];                        // sentences already spoken while this request was still running
    let watching = byVoice && !lineOwnsMic.current;
    const watchEarly = (async () => {
      while (watching) {
        try {
          const live = await api("/api/v1/voice/live");
          if (live.done) { await delay(120); continue; }   // not started yet, or over: the reply covers it
          for (const line of live.sentences || []) {
            if (saidEarly.includes(line)) continue;
            saidEarly.push(line);
            if (id === reqId.current) { setMood("speaking"); setStatus("Speaking…"); }
            speakSoon(line, (l) => (level.current = l), language);
          }
        } catch { /* older backend, or the turn is over */ break; }
        await delay(120);
      }
    })();
    try {
      let task = await api("/api/v1/tasks", { method: "POST",
        body: JSON.stringify({ instruction: v, source: byVoice ? "voice" : "text", language }) });
      await syncTurns();
      const deadline = Date.now() + 12 * 60 * 1000;
      while (ACTIVE_TASKS.has(task.status) && Date.now() < deadline) {
        if (id !== reqId.current) return;        // superseded: it keeps running in the backend
        task = await api("/api/v1/tasks/" + encodeURIComponent(task.id));
        const approvals = (task.approvals || []).filter((item) => item.status === "pending");
        setState({
          task, approvals, artifacts: task.artifacts,
          agents: (task.agents || []).map((item) => ({
            ...item, operation: item.current_operation, summary: item.output?.summary,
          })),
        });
        setMood(approvals.length ? "needs" : "thinking");
        setStatus(approvals.length ? "Waiting for your OK" : "Working…");
        if (ACTIVE_TASKS.has(task.status)) await delay(800);
      }
      await syncTurns();
      if (id !== reqId.current) return;
      watching = false;
      let reply = task.result?.spoken || task.error;
      const said = saidEarly.join(" ");
      if (said && reply && reply.startsWith(said)) reply = reply.slice(said.length).trim();   // only the part not said yet
      await whenSaid();                                                    // the sentences already queued finish first
      // You talked over it: the answer stops where you cut in, and the rest is not read out afterwards.
      if (byVoice && !lineOwnsMic.current && speakAt !== speakGeneration()) {
        setMood(convoOn.current ? "listening" : "done");
        setStatus("Listening…");
        return;
      }
      if (byVoice && !lineOwnsMic.current && reply && task.source !== "background") {
        setMood("speaking");
        setStatus("Speaking…");
        const audio = await new Promise((resolve) => speak(reply, (l) => (level.current = l), resolve, task.language || language));
        if (audio === false && id === reqId.current) { setMood("done"); setStatus("Audio unavailable"); return; }
      }
      if (id !== reqId.current) return;
      lastExchange.current = Date.now();
      setMood(convoOn.current ? "listening" : "done");
      setStatus(task.error || (task.status === "WAITING_DEVICE" ? "Queued for the device" :
        ACTIVE_TASKS.has(task.status) ? "See progress in Activity" : "Done"));
    } catch (e) {
      setMood("idle");
      setStatus("Line couldn’t finish the request — " + e.message);
    } finally {
      watching = false;
      if (id === reqId.current) {
        busy.current = false;
        setWorking(false);
        activityEnd();
      }
    }
  };

  // Hands-free: one sentence heard -> transcribe -> send, then straight back to listening.
  const heard = async (blob) => {
    setMood("thinking");
    setStatus("Understanding…");
    try {
      trace("stt.request", { bytes: blob.size });
      const t0 = performance.now();
      const followup = Date.now() - (lastExchange.current || 0) < 60000;
      const echoOf = bargeEcho();                          // you talked over it: what it was saying, if anything
      const j = await transcribe(blob, followup ? { "X-Equal-Followup": "1" } : {}, echoOf);
      trace("stt.result", { ms: Math.round(performance.now() - t0), chars: (j.text || "").length, lang: j.language_code, text: (j.text || "").slice(0, 40), barge: !!echoOf });
      if (j.error) throw new Error(j.error);
      if (j.echo) {                                        // its own voice coming back: nothing was said to it
        trace("echo.guard", { said: String(echoOf).slice(0, 40) });
        setStatus("Listening…");
        setMood("listening");
        return;
      }
      if (j.heard) {                                     // the backend heard it but did not act on it: say why
        trace("wake.ignored", { text: j.heard.slice(0, 40), reason: j.addressed_by || "not meant for Line", offer: !!j.offer });
        if (j.offer) {                                   // Line could not tell: put the words in the box, one send away
          setText(j.heard);
          setStatus("Heard “" + j.heard.slice(0, 30) + "” · was that for me? Press send, or keep talking");
        } else {
          setStatus("Heard “" + j.heard.slice(0, 30) + "” · " + (j.addressed_by || "not meant for Line"));
        }
        setTimeout(() => { if (convoOn.current && !busy.current) setStatus("Listening for “Hey Friday”…"); }, j.offer ? 12000 : 4000);
        setMood("listening");
        return;
      }
      if (j.text && j.addressed === undefined && !addressed(j.text, lastExchange.current)) {
        /* not meant for Line (a script you are recording, a room conversation): ignored, nothing is saved, and you are told why */
        trace("wake.ignored", { text: j.text.slice(0, 40), reason: "no wake phrase and no recent answer to follow up on" });
        setStatus("Heard “" + j.text.slice(0, 30) + "” · say “Hey Friday” first");
        setTimeout(() => { if (convoOn.current && !busy.current) setStatus("Listening for “Hey Friday”…"); }, 4000);
        setMood("listening");
        return;
      } else if (j.text && convoOn.current && !lineOwnsMic.current) await send(j.text, true, j.language_code);
    } catch (e) {
      trace("stt.error", { message: e.message });
      setStatus("Couldn't hear that — " + e.message);
    }
    if (convoOn.current && !busy.current) { setMood("listening"); setStatus("Listening for “Hey Friday”…"); }
  };

  const toggleRef = useRef(null);
  const toggleMic = async () => {
    if (lineOwnsMic.current) { setStatus("Switch to Web app to use this microphone"); return; }
    if (micOpening.current) return;              // the mic works while a request runs; speaking replaces it
    if (rec?.conversation && isSpeaking()) { stopSpeaking(); return; }     // tap while it talks: just stop talking, keep listening
    stopSpeaking();                              // pressing the mic while it talks interrupts it
    micOpening.current = true;
    try {
      if (rec?.conversation) {                     // tap again: turn the mic off
        const stop = rec;
        setRec(null);
        convoOn.current = false;
        await stop();
        level.current = 0;
        setMood("idle");
        setStatus("Mic off");
        return;
      }
      if (!rec) {                                  // browsers AND the phone app: hands-free conversation
        try {
          const stop = await startConversation({
            onLevel: (l) => (level.current = l),
            onHeard: () => { if (!busy.current) setStatus("Hearing you…"); },
            onUtterance: heard,
            onIdle: (why) => { if (convoOn.current) { setStatus(why === "hidden" ? "Mic off while the app is in the background" : "Mic off after a quiet minute"); toggleRef.current?.(); } },
          });
          if (lineOwnsMic.current) { await stop(false); return; }
          convoOn.current = true;
          micStart.current = Date.now();
          setRec(() => stop);
          setMood("listening");
          setStatus("Listening for “Hey Friday”…");
          return;
        } catch {
          if (!NATIVE) { setStatus("Microphone blocked"); return; }
          // the phone app: if the web mic is unavailable, fall back to the app's own tap-to-talk microphone below
        }
      }
      if (rec) {
        const stop = rec;
        setRec(null);
        level.current = 0;
        setMood("thinking");
        setStatus("Understanding…");
        try {
          const got = await stop();
          // Pressing the mic is the talk key: what you say next is addressed to Line, whatever it looks like.
          const j = got instanceof Blob ? await transcribe(got, { "X-Equal-Talk-Key": "1" }) : got;
          if (j.error) throw new Error(j.error);
          if (j.text) await send(j.text, true, j.language_code);
          else {
            setMood("idle");
            setStatus(j.heard ? "Heard “" + j.heard.slice(0, 30) + "” · not meant for Line" : "Didn't catch that");
          }
        } catch (e) {
          setMood("idle");
          setStatus("Couldn't hear that — " + e.message);
        }
        return;
      }
      try {
        const stop = await startRecording((l) => (level.current = l));
        setRec(() => stop);
        setMood("listening");
        setStatus("Listening…");
      } catch {
        setStatus("Microphone blocked");
      }
    } finally {
      micOpening.current = false;
    }
  };

  toggleRef.current = toggleMic;
  useEffect(() => {                                // the mic never stays open for talk that is not meant for Line
    const t = setInterval(() => {
      if (convoOn.current && !busy.current && Date.now() - Math.max(lastExchange.current, micStart.current) > 120000) {
        setStatus("Mic off: nobody spoke to Line for 2 minutes");
        toggleRef.current?.();
      }
    }, 10000);
    return () => clearInterval(t);
  }, []);

  return (
    <main style={{ display: visible ? "flex" : "none" }}>
      <div className="talkbar">
        <Chats onChange={() => syncTurns().catch(() => {})} />
        <div className="talkctl">
          <Target />
          <ModeSwitch onMode={onMode} />
        </div>
      </div>
      <div className={`convo ${pending ? "blocked" : ""}`} ref={convoRef} onScroll={onConvoScroll}>
       <div className="convo-in" ref={innerRef}>
        {!shown.length && (
          <div className="welcome">
            <h2>{greeting()}</h2>
            <p>Type below, tap the mic to talk, or try:</p>
            <div className="chips">
              {suggestions.map((q) => <button key={q} className="chip" onClick={() => send(q)}>{q}</button>)}
            </div>
          </div>
        )}
        {shown.map((m, i) => (
          <Fragment key={m.id}>
            <div className={`msg ${m.role}`}>
              <b>{m.role === "user" ? "You" : "Line"}</b>
              <span>{m.content}</span>
            </div>
            {i === lastUser && !working && <Progress thinking={false} />}
          </Fragment>
        ))}
        {(lastUser < 0 || working) && <Progress thinking={working} />}
        <ApprovalCards state={state} />
        <div ref={endRef} />
       </div>
      </div>
      {rec ? (
        <section className="voicesheet" aria-label="Voice mode" aria-live="polite">
          <Thread mood={mood} levelRef={level} />
          <div className="state">{status}</div>
          <button type="button" className="voiceclose" onClick={toggleMic} aria-label="Stop listening">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" /></svg>
          </button>
        </section>
      ) : null}
      <form className={`composer ${rec ? "hidden" : ""}`} onSubmit={(e) => { e.preventDefault(); send(); }}>
        <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Ask Line anything…" aria-label="Message" />
        <button type="submit" className="go" aria-label="Send">→</button>
        <button type="button" className="mic" onClick={toggleMic} aria-label="Microphone"
          aria-pressed={Boolean(rec)} disabled={lineMode}>
          <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <rect x="9" y="3" width="6" height="12" rx="3" />
            <path d="M5 11a7 7 0 0 0 14 0M12 18v3m-3 0h6" />
          </svg>
        </button>
      </form>
    </main>
  );
}
