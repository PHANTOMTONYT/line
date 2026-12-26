"""Intent detection: the first layer every request passes through (typed or spoken, phone or laptop).

Tier 1  rules (<5 ms): code-mixed Telugu/Hindi/English patterns, Latin or native script.
Tier 2  fast model with a structured answer, only when tier 1 is unsure.
Plus    multi-intent splitting ("open YouTube and in the background find the weather"), slots from the Indian
        name / money / date layers, device targeting, and a route per clause:
          direct tool (instant)  |  ask the user (ambiguous)  |  multi-agent plan (complex).
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from . import devices, indic_itn, names
from .names import to_latin

Intent = Literal["open_app", "web_search", "background_web", "personal_recall", "whats_due", "remember",
                 "send_message", "reminder", "device_task", "approve", "decline", "cancel", "smalltalk", "task",
                 "run_pending", "list_pending", "recent_activity"]

APPS = {
    "youtube": "youtube", "you tube": "youtube", "yt": "youtube", "y t": "youtube",
    "whatsapp": "whatsapp", "insta": "instagram", "instagram": "instagram",
    "spotify": "spotify", "maps": "maps", "google maps": "maps", "gmail": "gmail", "chrome": "chrome",
    "phonepe": "phonepe", "gpay": "gpay", "google pay": "gpay", "paytm": "paytm", "swiggy": "swiggy",
    "zomato": "zomato", "uber": "uber", "ola": "ola", "settings": "settings", "camera": "camera", "calendar": "calendar",
    "play store": "play store", "netflix": "netflix", "hotstar": "hotstar", "jiohotstar": "hotstar", "amazon": "amazon",
    "flipkart": "flipkart", "linkedin": "linkedin", "twitter": "x", "x": "x",
    # native-script spellings after transliteration (Telugu యూట్యూబ్ -> yutyub, Hindi यूट्यूब -> yutyuba, ...)
    "yutyub": "youtube", "yutyuba": "youtube", "vatsap": "whatsapp", "vatsaap": "whatsapp", "whatsaap": "whatsapp",
    "vhatsaep": "whatsapp", "spotiphai": "spotify", "swigi": "swiggy", "jomato": "zomato",
}
ACTION_VERBS = r"\b(check|make|create|prepare|build|research|compare|find|email|mail|send|book|download|upload|summari[sz]e|draft|write|collect|update|schedule)\b"
DESKTOP_WORDS = r"(on|in) (my )?(pc|laptop|computer|desktop|mac|system)|pc lo|laptop lo|laptop me|laptop pe|pc pe|pc me|computer me|system lo"
BACKGROUND = r"\b(in the background|background lo|background me|while i|meanwhile|find out and tell me|and get back|report back|check and tell|kanukkoni cheppu|pata karke batao)\b"
SIMULTANEOUS = r"\b(?:mean\s*while|at the same time|while you(?:'re| are) at it)\b"
INBOX_SUMMARY = r"\b(?:summari[sz]e|recap|digest|read|review)\s*(?:my\s+)?(?:[\w’-]+\s+){0,4}(?:(?:e-?)?mails?|inbox)\b"
RECALL_TURN = r"\bwhat (?:did|have) (i|you) (?:just )?(?:said|say|asked|ask|tell (?:me|you))(?: just now| before)?[?!.]*$"
GREETING_PREFIX = r"^(?:(?:hi|hello|hey|namaste)[\s,.!?]+)+(?=\S)"
CONTINUE_SUFFIX = r"[.!?]\s+(?:go(?:a)? on|go ahead|carry on|that's all)[\s.!?]*$"
PLAY = r"\b(play|pettu|pet|chalao|chala do|lagao|laga do|start|vey|veyyi|open cheyyi|open chey|kholo|open)\b"
SEARCH = r"\b(search|find|look up|dhundo|vetuku|vethuku|search cheyyi|google)\b"

RUN_PENDING = (r"\b(do|run|finish|complete|start|handle|clear)\b.{0,20}\b(all|the|my)?\b.{0,10}\bpending\b|"
               r"\bpending\b.{0,25}\b(tasks?|things|work|kaam|panulu|pani)\b.{0,25}\b(do|cheyyi|chey|karo|kar do|finish|complete|start|run)\b|"
               r"\b(sab|saare|anni|motham)\b.{0,15}\b(pending|baaki|migilina)\b")
LIST_PENDING = r"\b(what('?s| is| are)|show|list|any)\b.{0,15}\bpending\b|\bpending (tasks?|things|work)\??$|\bemi pending\b|\bkya pending\b"

FILLER = r"(?:[\s,.!]+(?:please|sir|boss|it|that|now|na|ra|do it|send it|go ahead|do that|sure|don'?t|not now|send|kar do|karo|kardo|cheyyi|chey))*[\s,.!?]*$"

# Saying yes to the card on the screen, however the recogniser spells it. First in the rule order because "stop
# asking me for this" starts with "stop" (the cancel rule) and "I approved it" is a first-person statement the
# speech gate otherwise reads as room talk -- on 22 Dec both got another "I'm waiting for your approval" instead.
APPROVED = (
    r"^(?:ok(?:ay)?|alright|fine)?[\s,.!]*(?:(?:i|we)\s+)?(?:have\s+)?(?:approv(?:e|ed|es)?|allow(?:ed)?)\b"
    r"|\b(?:i|we)\s+(?:have\s+)?approv(?:e|ed)\b|\bapproved\s+(?:it|that|this)\b"
    r"|\byou\s+have\s+my\s+(?:permission|approval|consent)\b|\bpermission\s+granted\b|\bconsider\s+it\s+done\b"
    r"|^(?:ok(?:ay)?|alright|fine)?[\s,.!]*(?:go\s*ahead|proceed|do\s+it|send\s+it|allow\s+it)\b"
)
# A yes that also changes the policy: "stop asking me for this", "always approve", "keep default permissions".
ALWAYS_APPROVE = (
    r"\b(?:stop\s+asking|don'?t\s+ask\b|do\s+not\s+ask\b|no\s+need\s+to\s+ask|without\s+asking|"
    r"always\s+(?:approve|allow|accept|do\s+it)|from\s+now\s+on\s+(?:approv\w*|allow)|"
    r"keep\s+(?:the\s+)?default\s+permissions?|(?:full|complete|all|total)\s+permissions?|trust\s+mode)\b"
)

RULES: list[tuple[str, str, float]] = [
    # (intent, pattern, confidence) — first strong match wins per clause; order = priority
    ("approve", ALWAYS_APPROVE, 0.95),
    ("approve", APPROVED, 0.95),
    # "stop talking" is about its voice, not about the work: that sentence never cancels a running task (22 Dec, the
    # owner's barge-in). Anything else that starts with stop/cancel does.
    ("cancel", r"^(stop|cancel|wait|aapu|aapey|aagu|ruko|ruk jao|bas|enough|leave it|vaddule)\b"
               r"(?!\s+(?:the\s+)?(?:talking|speaking|voice|reading|talking to me))"
               r"(?:\s+(?:the |this )?(?:task|request|work|everything|all|this))?" + FILLER, 0.95),
    # a yes/no only counts when it is the WHOLE reply ("okay, news" or "okay, can you scroll" is a new request, not an approval)
    ("decline", r"^(no|nope|don'?t|do not|vaddu|vadhu|nahi|nahin|mat|cancel that|not now)\b" + FILLER, 0.9),
    ("approve", r"^(yes|yeah|yep|ok(ay)?|sure|go ahead|send it|do it|haan|haa|ha ji|avunu|sare|sari|cheyyi|kar do|approve)\b" + FILLER, 0.9),
    ("remember", r"\b(remember (that|this)|note (that|this)|gurthu pettuko|gurtupettuko|yaad rakh(na|o)?|save this)\b", 0.92),
    ("reminder", r"\b(remind me|reminder|gurthu cheyyi|gurtu cheyyi|yaad dila(na|o|ana)|alarm)\b", 0.9),
    ("personal_recall", r"\b(my|naa|na|mera|meri|mere)\b.{0,30}\b(rent|bill|emi|salary|balance|appointment|flight|pnr|"
                        r"order|delivery|number|address|birthday)\b", 0.88),
    ("whats_due", r"\b(what('?s| is) due|what do i have|my (day|schedule|agenda)|ee roju emi|aaj kya hai|today'?s plan|"
                  r"anything (due|pending)|what needs me|bills? (pending)|mera schedule|naa schedule)\b", 0.9),
    ("send_message", r"\b(send|mail|email|message|text|whatsapp|tell|inform|pampu|pampinchu|bhejo|bhej do|cheppu|batao)\b"
                     r".{0,40}\b(to|ki|ku|ko|ke)\b|\b(mail|email|message) (to|cheyyi|karo)\b|"
                     r"\b(ki|ku|ko|ke|to)\b.{0,50}\b(message|mail|email)\b.{0,15}\b(pampu|pampinchu|bhejo|bhej do|send|cheyyi|karo)\b", 0.8),
    ("personal_recall", r"\b(my|naa|na|mera|meri|mere)\b.{0,30}\b(rent|bill|emi|salary|balance|appointment|flight|pnr|"
                        r"order|delivery|number|address|birthday|password)\b|\b(entha|kitna|kab|eppudu|evaru|kaun)\b", 0.75),
]


@dataclass
class Clause:
    text: str
    intent: str
    confidence: float
    route: str                       # tool:<name> | plan | ask
    device: str = ""                 # phone | desktop | ""
    slots: dict = field(default_factory=dict)
    tier: str = "rules"


class LLMClause(BaseModel):
    text: str
    intent: Intent
    confidence: float = Field(ge=0, le=1)
    app: str | None = None
    query: str | None = None          # what to search/play, in the user's own words, without filler
    play: bool = False                # the user wants it to START (play/chalao/pettu...), not just open or search
    device: Literal["phone", "desktop", ""] = ""


class LLMIntents(BaseModel):
    clauses: list[LLMClause]


SPLIT = re.compile(r"\s*(?:,\s*)?(?:\band\s+)?"+ SIMULTANEOUS +
                   r"\s*|\s*(?:,\s*)?\b(?:and then|and also|and in the background|then|also|after that|tarvata|taruvata|"
                   r"aur phir|phir|uske baad|inka|alage)\b\s*|"
                   r"\s*(?:,\s*|\band\s+)(?=(?:please\s+)?summari[sz]e\b)|\s*;\s*", re.I)


def split_clauses(text: str) -> list[str]:
    parts = [p.strip(" ,.") for p in SPLIT.split(text) if p and p.strip(" ,.")]
    # keep "in the background" with the clause it introduces
    if re.search(r"\band in the background\b", text, re.I) and len(parts) >= 2:
        parts[-1] = "in the background " + parts[-1]
    return parts or [text.strip()]


def _device(t: str, default: str) -> str:
    if re.search(DESKTOP_WORDS, t, re.I):
        return "desktop"
    if devices.phone_requested(t):
        return "phone"
    return default


def _app_and_query(t: str) -> tuple[str | None, str | None]:
    low = t.lower()
    app = None
    for k in sorted(APPS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(k)}\b", low):
            app = APPS[k]
            break
    query = None
    if not app and re.search(r"\bplay\b.{0,100}\bvideo\b", low):
        app = "youtube"
    if app:
        rest = re.sub(rf"\b({'|'.join(map(re.escape, [k for k, v in APPS.items() if v == app]))})\b", " ", low)
        rest = re.sub(DESKTOP_WORDS + "|" + devices.PHONE_TARGET, " ", rest, flags=re.I)
        rest = re.sub(PLAY + r"|\b(lo|me|pe|on|in|my|the|a|and|songs?|video|please|can you|could you|for me|ki|ko)\b",
                      " ", rest, flags=re.I)
        rest = re.sub(r"\s+", " ", rest).strip(" ,.!?")
        if rest and rest not in {"some", "something", "anything"}:
            query = rest + (" songs" if re.search(r"\bsongs?\b", low) else "")
    return app, query


def classify_clause(text: str, active_device: str = "") -> Clause:
    t = to_latin(text).lower().strip()
    t = re.sub(CONTINUE_SUFFIX, ".", re.sub(GREETING_PREFIX, "", t))
    device = _device(t, "")
    bg = bool(re.search(BACKGROUND, t, re.I))
    app, query = _app_and_query(t)

    if re.fullmatch(r"what (?:are|r|care) you doing(?: (?:now|right now))?[?!.]*|what are you working on[?!.]*", t):
        return Clause(text, "assistant_status", 0.98, "tool:assistant_status")
    activity = re.search(r"\b(?:what (?:all )?(?:happened|did you do)|(?:show|recap|summari[sz]e) .{0,25}(?:activity|logs?))"
                         r"\b.*?\b(?:last|past)\s+(?:(\d+|an?|one)\s+)?(hours?|minutes?)\b", t)
    if activity:
        amount, unit = activity.groups()
        minutes = (int(amount) if amount and amount.isdecimal() else 1) * (60 if unit.startswith("hour") else 1)
        return Clause(text, "recent_activity", 0.98, "tool:recent_activity", slots={"minutes": minutes})
    if re.search(RUN_PENDING, t, re.I):
        return Clause(text, "run_pending", 0.92, "tool:run_pending", device or active_device, {})
    if re.search(LIST_PENDING, t, re.I):
        return Clause(text, "list_pending", 0.9, "tool:list_pending", device or active_device, {})
    recall = re.search(RECALL_TURN, t, re.I)
    if recall:
        role = "user" if recall.group(1) == "i" else "assistant"
        return Clause(text, "recall_turn", 0.98, "tool:recall_turn", device, {"role": role})
    if re.search(INBOX_SUMMARY, t, re.I) and not re.search(r"\b(?:send|forward|reply|delete)\b", t):
        return Clause(text, "email_summary", 0.95, "plan", device, {})
    if bg:
        return Clause(text, "background_web", 0.9, "tool:browse_in_background", device or "desktop",
                      {"task": re.sub(BACKGROUND, "", text, flags=re.I).strip(" ,.")})
    if len(set(re.findall(ACTION_VERBS, t))) >= 2 and not device:   # several actions -> multi-agent plan
        return Clause(text, "task", 0.85, "plan", device, {})
    on_screen = re.search(r"\b(?:app|application|window|screen|calculator|notepad|premiere|capcut|this|that|opened|already open|which is open|"
                          r"scroll|click|type|maximi[sz]e|minimi[sz]e)\b", t)
    if device == "desktop" and not app and len(t.split()) > 3 and not on_screen:      # a web job; things on the screen go to PC control
        return Clause(text, "device_task", 0.88, "tool:do_on_device", "desktop", {"instruction": text})
    # "close all the 4 Chrome tabs" names a browser but asks to CLOSE: never open_app (21 Dec: it opened Chrome)
    if re.search(r"\b(?:close|shut|quit|exit)\b", t) and re.search(r"\b(?:tabs?|windows?|browsers?|chrome|edge|brave|firefox)\b", t):
        return Clause(text, "device_task", 0.8, "plan", device, {})
    if app and (re.search(PLAY, t) or query or len(t.split()) <= 3):
        dev = device or ("phone" if active_device == "phone" else "desktop")
        tool = "tool:open_on_phone" if dev == "phone" else "tool:open_on_laptop"
        # A bare "open X" is certain. Anything with leftover words (what to play/search) is slot extraction, which
        # is language understanding, not pattern matching -> lower confidence hands the clause to the model tier.
        # Offline fallback only (no model reachable): a coarse guess at "play". The model's `play` flag overrides it.
        wants_play = bool(re.search(r"\b(play|chalao|chala do|lagao|laga do|pettu|vey|veyyi)\b", t))
        conf = 0.7 if (query or wants_play) else 0.92
        return Clause(text, "open_app", conf, tool, dev, {"app": app, "query": query, "play": wants_play})
    for intent, pat, conf in RULES:
        if re.search(pat, t, re.I):
            route = {"cancel": "tool:cancel", "decline": "tool:answer_approval", "approve": "tool:answer_approval",
                     "remember": "tool:remember", "whats_due": "tool:whats_due", "personal_recall": "tool:ask_memory",
                     "reminder": "plan", "send_message": "plan"}[intent]
            return Clause(text, intent, conf, route, device, {})
    # first-person reference (possessive, subject, object) = a question about the user's own life, never the web
    if re.search(r"\b(my|mine|myself|i|i'm|i've|about me|naa|na|naaku|nannu|nenu|mera|meri|mere|mujhe|mujhko|main)\b", t) and \
            re.search(r"^(what|who|when|where|which|how|is|did|do|have)\b|\?$|\b(eppudu|entha|evaru|ekkada|kab|kitna|kaun|kahan)\b", t):
        return Clause(text, "personal_recall", 0.85, "tool:ask_memory", device, {})   # about *me*: memory, never the web
    if re.search(r"^(?:(?:and|then)\s+)?(?:what about (?:it|that|those)|"
                 r"(?:what|when|where|who) (?:was|is|did) (?:that|it|the (?:first|second|last) one))\b", t):
        return Clause(text, "task", 0.9, "plan", device, {})
    if re.search(r"\b(?:world news|global news|(?:whats|what.s|what is) (?:happening|going on) (?:in|around|across) the world|(?:top|latest|today.s) (?:world )?headlines)\b", t):
        return Clause(text, "web_search", 0.98, "tool:world_news", device, {})
    # "search the web for X", "look up X", "google X", "find X online": a search the person asked for outright. Answered
    # from the search_web tool (sources and dates) when a search key is connected; the words that asked for the search
    # are not part of the query (21 Dec: "the web for" went into the Google URL).
    from . import chain as _chain
    from . import webintel
    asked = _chain.search_parts(t)
    if asked and asked[1] in ("", "google") and (asked[2] or re.match(r"^(?:please\s+|can\s+you\s+)?(?:search|google|look\s+up)\b", t, re.I)) \
            and webintel.configured():
        return Clause(text, "web_search", 0.92, "tool:search_web", device, {"query": asked[0]})
    if re.search(SEARCH, t) or re.search(r"^(what|who|when|where|why|how|which)\b.{6,}", t):
        return Clause(text, "web_search", 0.7, "tool:search_web", device, {"query": text})
    if re.fullmatch(r"(?:(?:thanks|thank you|thankyou|thx|dhanyavad(?:alu)?)[\s,.!?]*)+(?:so much|boss|friday)?[\s,.!?]*", t):
        return Clause(text, "smalltalk", 0.9, "reply", device, {"kind": "thanks"})
    if re.fullmatch(r"(?:good night[\s,.!?]*)+", t):
        return Clause(text, "smalltalk", 0.9, "reply", device, {"kind": "night"})
    if re.fullmatch(r"(?:(?:hi|hello|hey|namaste|namaskaram|good (?:morning|evening))[\s,.!?]*)+", t):
        return Clause(text, "smalltalk", 0.9, "reply", device, {"kind": "greeting"})
    return Clause(text, "task", 0.5, "plan", device, {})


async def understand(text: str, active_device: str = "", use_llm: bool = True) -> dict:
    t0 = time.perf_counter()
    clauses = [classify_clause(c, active_device) for c in split_clauses(text)]
    tier = "rules"
    from . import shortcuts
    for i, c in enumerate(clauses):
        if c.confidence < 0.75:
            hit = shortcuts.match(c.text)
            if hit:
                dev = c.device or ("phone" if active_device == "phone" else "desktop")
                route = "tool:open_on_phone" if dev == "phone" else "tool:open_on_laptop"
                clauses[i] = Clause(c.text, hit["intent"], 0.93, route, dev, hit["slots"], "shortcut")
                tier = "rules+shortcut"
    if use_llm and any(c.confidence < 0.75 for c in clauses):   # shortcut hits are 0.93 and don't reach here
        try:
            from .llm import llm
            res = await llm.json(
                "Split the user's request into clauses and classify each. The user is Indian and may mix Telugu, Hindi "
                "and English. Intents: open_app (open/play something in an app), web_search, background_web (a web job "
                "to do in the background and report back), personal_recall (a question about the user's own life), "
                "whats_due, remember, send_message, reminder, device_task (explicitly on the PC/laptop or phone), "
                "approve, decline, cancel, smalltalk, task (anything multi-step). For open_app give app (lowercase app name), "
                "query (only what to search/play, no filler or verbs) and play=true if they want it to start playing. "
                "Keep each clause's words as spoken. Use the current device by default and preserve explicit targets.",
                f"User is on: {active_device or 'unknown'}\nRequest: {text}", LLMIntents, tier="fast", max_tokens=700,
                reasoning="off")
            merged = []
            for lc in res.clauses:
                rule = classify_clause(lc.text, active_device)
                if active_device != "phone" and rule.device == "phone" and not devices.phone_requested(to_latin(text)):
                    rule = classify_clause(re.sub(devices.PHONE_TARGET, "", to_latin(lc.text), flags=re.I), "desktop")
                if rule.confidence >= 0.85 and rule.intent == lc.intent:
                    merged.append(rule)
                    continue
                requested_device = rule.device
                route = {"open_app": "tool:open_on_phone" if (requested_device or active_device) == "phone" else "tool:open_on_laptop",
                         "web_search": "tool:search_web", "background_web": "tool:browse_in_background",
                         "personal_recall": "tool:ask_memory", "whats_due": "tool:whats_due", "remember": "tool:remember",
                         "device_task": "tool:do_on_device", "approve": "tool:answer_approval",
                         "decline": "tool:answer_approval", "cancel": "tool:cancel"}.get(lc.intent, "plan")
                merged.append(Clause(lc.text, lc.intent, lc.confidence, route, requested_device or rule.device or active_device,
                                     {"app": lc.app or rule.slots.get("app"), "query": lc.query, "play": lc.play}
                                     if (lc.app or lc.intent == "open_app") else rule.slots, "model"))
            for mc in merged:
                if mc.intent == "open_app" and mc.slots:
                    shortcuts.learn(mc.text, mc.intent, mc.slots, mc.device, mc.confidence)
            clauses, tier = merged or clauses, "rules+model"
        except Exception:
            pass
    # slots shared by every clause: people (with ambiguity), money, dates
    corrected, hits = names.find_names(text)
    people = [{"heard": h.span, "candidates": h.names, "ambiguous": h.ambiguous} for h in hits]
    entities = indic_itn.annotate(corrected)
    needs = [p for p in people if p["ambiguous"]] + entities["needs_clarification"]
    for c in clauses:
        if c.route.startswith("tool:") and c.confidence < 0.7 and c.intent != "open_app":
            c.route = "plan"
    return {"text": text, "clauses": [asdict(c) for c in clauses], "people": people, "entities": entities["entities"],
            "phone_requested": devices.phone_requested(to_latin(text)),
            "needs_clarification": needs, "tier": tier, "ms": round((time.perf_counter() - t0) * 1000, 1)}
