import { useCallback, useEffect, useState } from "react";
import { api } from "./api.js";
import { Card } from "./ui.jsx";

const NEW = "__new__";
const post = (path, body, method = "PUT") => api(path, { method, body: body ? JSON.stringify(body) : undefined });

// You > API keys. Pick a type from the list (or add your own), paste the key, Save & test. Each key is checked with its provider,
// kept on this computer only, and used straight away: no restart, no file to edit.
export default function ApiKeys() {
  const [data, setData] = useState(null);
  const [pick, setPick] = useState("openai");
  const [vals, setVals] = useState({});
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const [health, setHealth] = useState({});
  const [custom, setCustom] = useState({ label: "", kind: "llm", key: "", base_url: "", smart_model: "", fast_model: "" });

  const verify = useCallback(async (d) => {
    for (const k of d.keys.filter((x) => x.set && x.checkable)) {
      setHealth((h) => ({ ...h, [k.name]: "…" }));
      try { const r = await post("/api/v1/keys/test", { name: k.name }, "POST"); setHealth((h) => ({ ...h, [k.name]: r.ok ? "ok" : "bad:" + r.message })); }
      catch { setHealth((h) => ({ ...h, [k.name]: "?" })); }
    }
    for (const c of d.custom.filter((x) => x.kind === "llm")) {
      try { const r = await post("/api/v1/keys/test", { name: "custom:" + c.id }, "POST"); setHealth((h) => ({ ...h, ["custom:" + c.id]: r.ok ? "ok" : "bad:" + r.message })); }
      catch { setHealth((h) => ({ ...h, ["custom:" + c.id]: "?" })); }
    }
  }, []);
  const load = useCallback(async () => {
    try { const d = await api("/api/v1/keys"); setData(d); verify(d); } catch (e) { setMsg({ bad: true, text: String(e.message || e) }); }
  }, [verify]);
  useEffect(() => { load(); }, [load]);

  if (!data) return <Card title="API keys">{msg ? <p className={msg.bad ? "keymsg bad" : "keymsg"}>{msg.text}</p> : <p className="muted">Loading…</p>}</Card>;
  const byName = Object.fromEntries(data.keys.map((k) => [k.name, k]));
  const provider = data.providers.find((p) => p.id === pick);
  const preset = provider && provider.preset;
  const customPick = data.custom.find((c) => "custom:" + c.id === pick) || (preset && data.custom.find((c) => c.base_url === preset.base_url));
  const status = (k) => {
    const h = health[k.name];
    if (!k.set) return <span className="keypill">not set</span>;
    if (h === "…") return <span className="keypill">checking…</span>;
    if (h && h.startsWith("bad:")) return <span className="keypill bad" title={h.slice(4)}>✗ rejected {k.shown}</span>;
    return <span className="keypill on">{h === "ok" ? "✓ works" : "● set"} {k.secret || k.private ? k.shown : ""}</span>;
  };
  const apply = (r) => { setData((d) => ({ ...d, keys: r.keys, custom: r.custom, llm: r.llm })); };

  async function saveBuiltin() {
    const names = provider.fields.filter((n) => (vals[n] || "").trim());
    if (!names.length) { setMsg({ bad: true, text: "Paste something first." }); return; }
    setBusy(true); setMsg({ text: "Checking with the provider…" });
    let last = null;
    for (const name of names) {
      try {
        const r = await post("/api/v1/keys", { name, value: vals[name] });
        apply(r); last = r;
        if (!r.ok) { setMsg({ bad: true, text: `${byName[name].label}: ${r.message}` }); setBusy(false); return; }
      } catch (e) { setMsg({ bad: true, text: String(e.message || e) }); setBusy(false); return; }
    }
    setVals({}); setMsg({ text: "✓ " + (last?.message || "Saved") + " It is in use now." }); setBusy(false);
    verify({ keys: last.keys, custom: last.custom });
  }
  async function saveCustom(body = custom) {
    setBusy(true); setMsg({ text: "Checking…" });
    try {
      const r = await post("/api/v1/keys/custom", body);
      if (r.ok && preset) { apply(r); setVals({}); setMsg({ text: "✓ " + r.message + " Line now uses " + body.smart_model + " (quick: " + body.fast_model + ")." }); }
      else if (r.ok) { apply(r); setPick("custom:" + custom.label.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 24)); setCustom({ label: "", kind: "llm", key: "", base_url: "", smart_model: "", fast_model: "" }); setMsg({ text: "✓ " + r.message + " Added to your list." }); }
      else setMsg({ bad: true, text: r.message });
    } catch (e) { setMsg({ bad: true, text: String(e.message || e) }); }
    setBusy(false);
  }
  async function remove(path) {
    try { apply(await post(path, null, "DELETE")); setMsg({ text: "Removed." }); } catch (e) { setMsg({ bad: true, text: String(e.message || e) }); }
  }
  const connected = data.keys.filter((k) => k.set && (k.secret || k.private));

  return (
    <Card title="API keys" aside={<small className="muted">Saved on this computer only</small>}>
      <p className="muted keynote">Choose what you want to connect, paste the key and press Save &amp; test. Line checks it, then uses it straight away. Everything is optional: app and window commands work with no keys.</p>
      <div className="keyform">
        <label className="keylabel">Type
          <select value={pick} onChange={(e) => { setPick(e.target.value); setMsg(null); setVals({}); }}>
            {data.providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
            {data.custom.filter((c) => !data.providers.some((p) => p.preset && p.preset.base_url === c.base_url)).map((c) => <option key={c.id} value={"custom:" + c.id}>{c.label} (yours)</option>)}
            <option value={NEW}>＋ Add your own type…</option>
          </select>
        </label>

        {provider && provider.fields.map((n) => { const k = byName[n]; return (
          <label className="keylabel" key={n}>
            <span>{k.label} {status(k)}</span>
            <input type={k.secret ? "password" : "text"} autoComplete="off" spellCheck="false" value={vals[n] ?? ""}
              placeholder={k.set ? (k.secret || k.private ? "Paste a new one to replace it" : k.shown) : "Paste here"}
              onChange={(e) => setVals({ ...vals, [n]: e.target.value })} />
            <small className="muted">{k.enables} {k.get && <a href={k.get} target="_blank" rel="noreferrer">Get one</a>}</small>
          </label>); })}
        {provider && !preset && <div className="actions"><button className="chip primary" disabled={busy} onClick={saveBuiltin}>Save &amp; test</button></div>}

        {preset && (() => {
          const smart = vals.smart || customPick?.smart_model || preset.smart[0], fast = vals.fast || customPick?.fast_model || preset.fast[0];
          const opts = (list, cur) => [...new Set([cur, ...list])].map((m) => <option key={m} value={m}>{m}</option>);
          return <>
            <label className="keylabel"><span>{preset.label} key {customPick && <span className={"keypill" + ((health["custom:" + customPick.id] || "").startsWith("bad") ? " bad" : " on")}>
              {health["custom:" + customPick.id] === "ok" ? "✓ works" : (health["custom:" + customPick.id] || "").startsWith("bad") ? "✗ rejected" : "● set"} {customPick.shown}</span>}</span>
              <input type="password" autoComplete="off" spellCheck="false" value={vals.key ?? ""} placeholder={customPick ? "Paste a new one to replace it" : "sk-or-…  paste here"}
                onChange={(e) => setVals({ ...vals, key: e.target.value })} />
              <small className="muted">One key, every model. <a href={preset.get} target="_blank" rel="noreferrer">Get one</a></small>
            </label>
            <label className="keylabel">Main model (thinking, tools)<select value={smart} onChange={(e) => setVals({ ...vals, smart: e.target.value })}>{opts(preset.smart, smart)}</select></label>
            <label className="keylabel">Quick model (voice replies)<select value={fast} onChange={(e) => setVals({ ...vals, fast: e.target.value })}>{opts(preset.fast, fast)}</select></label>
            <div className="actions">
              <button className="chip primary" disabled={busy} onClick={() => {
                const key = (vals.key || "").trim();
                if (!key && !customPick) { setMsg({ bad: true, text: "Paste your key first." }); return; }
                if (!key) { setMsg({ bad: true, text: "Paste the key again to change the models." }); return; }
                saveCustom({ label: preset.label, kind: "llm", key, base_url: preset.base_url, smart_model: smart, fast_model: fast });
              }}>Save &amp; test</button>
              {customPick && <button className="chip" onClick={() => remove("/api/v1/keys/custom/" + customPick.id)}>Remove</button>}
            </div>
          </>;
        })()}

        {customPick && !preset && (
          <div className="keycustom">
            <div><strong>{customPick.label}</strong> <span className={"keypill" + ((health["custom:" + customPick.id] || "").startsWith("bad") ? " bad" : health["custom:" + customPick.id] === "ok" ? " on" : "")}>
              {customPick.kind === "llm" ? (health["custom:" + customPick.id] === "ok" ? "✓ works" : (health["custom:" + customPick.id] || "").startsWith("bad") ? "✗ rejected" : "● set") : "● saved"} {customPick.shown}</span></div>
            {customPick.kind === "llm" && <small className="muted">Model server {customPick.base_url} · model {customPick.smart_model}. Line uses it as its language model.</small>}
            {customPick.kind !== "llm" && <small className="muted">Stored under this name; a tool uses it when it asks for it.</small>}
            <div className="actions"><button className="chip" onClick={() => remove("/api/v1/keys/custom/" + customPick.id)}>Remove</button></div>
          </div>)}

        {pick === NEW && (
          <div className="keycustom">
            <label className="keylabel">Name<input value={custom.label} placeholder="Groq, my Qwen server, Weather API…" onChange={(e) => setCustom({ ...custom, label: e.target.value })} /></label>
            <label className="keylabel">What is it
              <select value={custom.kind} onChange={(e) => setCustom({ ...custom, kind: e.target.value })}>
                <option value="llm">A language model server (OpenAI-compatible: OpenRouter, Groq, vLLM, LM Studio…)</option>
                <option value="other">Any other API key (saved under this name)</option>
              </select>
            </label>
            {custom.kind === "llm" && <>
              <label className="keylabel">Base URL<input value={custom.base_url} placeholder="https://api.groq.com/openai/v1" onChange={(e) => setCustom({ ...custom, base_url: e.target.value })} /></label>
              <label className="keylabel">Model name<input value={custom.smart_model} placeholder="llama-3.3-70b-versatile" onChange={(e) => setCustom({ ...custom, smart_model: e.target.value })} /></label>
              <label className="keylabel">Quick model (optional)<input value={custom.fast_model} placeholder="same as above" onChange={(e) => setCustom({ ...custom, fast_model: e.target.value })} /></label>
            </>}
            <label className="keylabel">Key<input type="password" autoComplete="off" value={custom.key} placeholder="Paste here" onChange={(e) => setCustom({ ...custom, key: e.target.value })} /></label>
            <div className="actions"><button className="chip primary" disabled={busy} onClick={() => saveCustom()}>Save &amp; test</button></div>
          </div>)}

        {msg && <p className={msg.bad ? "keymsg bad" : "keymsg"}>{msg.text}</p>}
      </div>

      {connected.length > 0 && (
        <div className="keylist">
          <strong>Connected</strong>
          {connected.map((k) => (
            <div className="row" key={k.name}>
              <span>{k.label}</span>{status(k)}
              <small className="muted">{k.source === "env" ? "from .env" : "saved in the app"}</small>
              {k.source === "app" && <button className="link" onClick={() => remove("/api/v1/keys/" + k.name)}>Remove</button>}
            </div>))}
        </div>)}
    </Card>
  );
}
