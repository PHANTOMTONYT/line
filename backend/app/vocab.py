"""The words Line has to hear right.

The recogniser is Sarvam saaras:v4. It accepts up to 50 `keyterms` to bias towards -- names of apps, sites,
channels and people -- and without them it writes what it *nearly* heard: the owner's log has "Go to the tube"
for YouTube, "Open the G means" for Gmail, "Summarize my meal" for "summarise my mail". Those words are not
acoustic problems to be repaired afterwards; the recogniser can be told they exist before it listens.

The list is ordered by how much it costs Line to get the word wrong: its own nouns first, then the sites it
opens, then the apps the owner launches by name, then the words in instant.py's command table, then the
owner's own names. Sarvam allows 50 terms of up to 64 characters; longer than that and the API refuses the
request (see voice._sarvam_stt, which retries without them).

Two rules keep the hints from doing harm (an earlier attempt with a list of contact names made the
recogniser invent text on silence):

  * short, distinctive words only -- no sentence fragments, nothing the recogniser could string into speech;
  * the owner's names come last, so a big contact list can never push the app names out of the 50.

Nothing here is spoken; this only tells the recogniser which words exist in this house.
"""

from __future__ import annotations

import logging
import re
import threading

log = logging.getLogger("line.vocab")

MAX_TERMS = 50                     # Sarvam's limit for saaras:v4
MAX_CHARS = 64                     # ... and per term
_CACHE_S = 300.0                   # the Start-menu list is read at startup; a slow first load must not stick

# Words Line itself uses all day. STT confuses short ones ("mails" heard as "minutes", "mail" as "meal").
ASSISTANT_TERMS = ("mails", "emails", "inbox", "Gmail", "Hey Line", "Line", "YouTube", "GitHub", "Maps", "Calculator",
                   "Groww", "Zomato", "WhatsApp", "calendar", "reminder", "latest video", "world news", "summarize")

# The sites router.DESKTOP_SITES opens, named the way they are said. Kept here rather than read from the table
# so the recogniser's hints do not change when a site is added for a different reason.
SITE_TERMS = ("Spotify", "Instagram", "Netflix", "LinkedIn", "Chrome", "Edge", "Brave", "Firefox")

# The words that carry instant.py's commands. A phrase ("scroll down") is heard correctly; the single words that
# come back mangled are these.
COMMAND_TERMS = ("tab", "tabs", "scroll", "refresh", "zoom", "full screen", "pause", "mute", "window", "volume",
                 "brightness")

# Apps the owner launches by name (app_launch.ALIASES already maps the spoken forms to Start-menu names).
APP_TERMS = ("Premiere Pro", "Photoshop", "Visual Studio Code", "Notepad", "File Explorer", "Terminal",
             "Command Prompt", "Task Manager")

# Names this house uses. "Sambhavami" is how the owner says it; the profile and SPEECH_NAMES add the rest.
OWNER_NAMES = ("Sambhavami",)

_cache: list[str] = []
_cache_at = 0.0
_lock = threading.Lock()


def _clean(term: str) -> str:
    return " ".join(str(term or "").split()).strip(" ,.;:")


def _keep(term: str) -> bool:
    """Short and word-like: the hints must not be able to become a sentence."""
    if not term or len(term) > MAX_CHARS or term.lower() in {"none", "null"}:
        return False
    return 1 <= len(term.split()) <= 4 and len(term) >= 2


def _personal() -> list[str]:
    """The owner's own names: what they are called, who they write to, and the names they said lately."""
    from .config import settings
    names: list[str] = list(OWNER_NAMES)
    try:
        from . import profile
        p = profile.get()
        names += [p.get("call_me", ""), p.get("name", "")]
    except Exception as exc:                     # a profile that cannot be read must not cost the hints
        log.debug("vocab: profile unavailable (%s)", type(exc).__name__)
    names += list(settings.speech_names)
    try:
        from . import recent_names
        names += list(recent_names.load().keys())
    except Exception as exc:
        log.debug("vocab: recent names unavailable (%s)", type(exc).__name__)
    return [_clean(n) for n in names]


def _launchable() -> list[str]:
    """Start-menu app names, ranked by how likely the owner is to say them: the alias table first, then the
    installed list (which runs to hundreds of entries and must not take the whole budget)."""
    from . import app_launch
    out: list[str] = list(APP_TERMS) + list(app_launch.ALIASES.values())
    for app in list(app_launch.cached_names())[:120]:
        out.append(app)
    return out


def terms(limit: int = MAX_TERMS) -> list[str]:
    """The hint list, in priority order, deduplicated and cut to Sarvam's limit."""
    global _cache, _cache_at
    import time
    with _lock:
        if _cache and time.monotonic() - _cache_at < _CACHE_S and len(_cache) >= min(limit, MAX_TERMS):
            out = _cache
        else:
            seen: dict[str, str] = {}
            for term in ASSISTANT_TERMS:
                t = _clean(term)
                if _keep(t):
                    seen.setdefault(t.lower(), t)
            for term in _personal():                 # the owner's own names, kept above the optional app names
                if _keep(term):
                    seen.setdefault(term.lower(), term)
            for group in (SITE_TERMS, COMMAND_TERMS, APP_TERMS):
                for term in group:
                    t = _clean(term)
                    if _keep(t):
                        seen.setdefault(t.lower(), t)
            try:
                for term in _launchable():
                    t = _clean(term)
                    if _keep(t) and not re.search(r"\d|\(|\)| - ", t):
                        seen.setdefault(t.lower(), t)
            except Exception as exc:
                log.debug("vocab: app list unavailable (%s)", type(exc).__name__)
            out = list(seen.values())[:MAX_TERMS]
            _cache, _cache_at = out, time.monotonic()
    return out[:limit]


def refresh() -> None:
    """Drop the cache (a key or a name was just added)."""
    global _cache, _cache_at
    with _lock:
        _cache, _cache_at = [], 0.0


def known(phrase: str) -> bool:
    """Is this whole phrase one of the words the hints teach?"""
    p = _clean(phrase).lower()
    return bool(p) and any(p == t.lower() for t in terms())
