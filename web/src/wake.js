// Hands-free listening only ACTS on speech meant for Line. Everything else (a video script you are recording, a
// conversation in the room, a TV) is ignored: it is not answered and not saved to the chat.
//   addressed:  the sentence starts with the assistant's name ("Hey Friday, ...", "Line, ..."), in English, Telugu or Hindi.
//               The speech recognizer spells the name many ways ("Hey Frida", "Hey Fryday", "హే ఫ్రైడే"), so the first words
//               are compared by edit distance, not exact text.
//   follow-up:  within FOLLOW_UP_S of its last answer, you can keep talking without the name. It is generous on
//               purpose: this is one person at one PC, and a correction ("I meant the other one") arriving 40 s later
//               is still meant for Line -- the cost of being wrong here is a reply, the cost of silence is the owner
//               talking to a machine that pretends to listen.
export const FOLLOW_UP_S = 60;
const GREET = new Set(["hey", "hi", "hello", "ok", "okay", "yo", "hai", "hay", "హే", "హేయ్", "హాయ్", "ఓకే", "హలో", "हे", "हाय", "ओके"]);
const FRIDAY = ["friday", "ఫ్రైడే", "ఫ్రైడె", "ఫ్రైడా", "फ्राइडे", "फ्राईडे", "फ्रायडे"];
const LINE = ["line", "లైన్", "లయిన్", "लाइन", "लायन"];

function distance(a, b) {
  const x = [...a], y = [...b];
  let prev = Array.from({ length: y.length + 1 }, (_, i) => i);
  for (let i = 1; i <= x.length; i++) {
    const cur = [i];
    for (let j = 1; j <= y.length; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x[i - 1] === y[j - 1] ? 0 : 1));
    prev = cur;
  }
  return prev[y.length];
}
const near = (word, names) => names.some((n) => distance(word, n) <= (n.length >= 6 ? 2 : 1));

export function wakeReason(text) {
  const raw = (text || "").trim().toLowerCase();
  const words = raw.replace(/[^\p{L}\p{M}\s]/gu, " ").split(/\s+/).filter(Boolean);
  if (!words.length) return "";
  const greeted = GREET.has(words[0]);
  const at = greeted ? 1 : 0;
  const w1 = words[at] || "", w12 = (words[at] || "") + (words[at + 1] || "");
  const commaAfterName = new RegExp(`^\\s*(?:\\S+[\\s,.!-]+)?${(words[at] || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*,`, "u").test(raw);
  if (w1 === "fridays") return "";                               // "Fridays" is the day of the week, not the name
  if (near(w1, FRIDAY) || near(w12, FRIDAY)) return greeted ? "greeting + name" : "name first";
  if (near(w1, LINE) || near(w12, LINE)) return greeted || commaAfterName ? "greeting + name" : "";
  return "";
}

export function addressed(text, lastExchangeMs = 0) {
  if (!(text || "").trim()) return false;
  if (wakeReason(text)) return true;                            // the name at the very start of the sentence
  return Date.now() - lastExchangeMs < FOLLOW_UP_S * 1000;     // a follow-up to what it just said
}
