"""What Line is missing, right now, in plain words. `python -m app.doctor` (from backend/) and GET /api/v1/doctor.

Line's failures have a habit of being silent. On 21 Dec every look-and-click answered "I can't see that on your
screen" for hours: the vision model was refusing the request Line sent it (HTTP 400, an OpenRouter-only `reasoning`
field), and nothing anywhere said so. A readiness report is the answer to that class of problem: ask each piece for
one small real answer, and say which piece is missing or broken and what to do about it. This follows Freefall's
`freefall doctor` / `app_status.py` in tone and in shape: a plain-word table, then the fixes in the order to do them.

What it checks, and how:

  models       each active provider is asked for one token, fast tier and smart tier separately, so a pinned model
               name the plan does not allow ("model name refused") is its own finding rather than a generic failure
  vision       one tiny synthetic picture through the same request screen_click sends, which is the exact path that
               broke: a field the endpoint rejects shows up here as "look-and-click is broken"
  voice        a 0.6 s clip through speech to text, one short sentence through speech out
  PC / browser PC control's own state, whether the user-control policy is pausing it (not a fault), browser install
  install      the port, the built web app, the desktop bar's heartbeat, and a write to the data folder

Rules it keeps: no key is ever printed or logged (every message is scrubbed of the configured keys), the only writes
are a probe file in the data folder that it deletes, every probe is timeboxed so the whole report takes a few seconds,
and the command exits non-zero when something is broken or a required piece is missing.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import socket
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .config import REPO_DIR, settings

OK, MISSING, BROKEN, PAUSED = "ok", "missing", "broken", "paused"

# Areas in the order they are printed, with the heading a person sees.
AREAS = [
    ("models", "Models"),
    ("vision", "Looking at your screen"),
    ("voice", "Voice"),
    ("pc", "Your PC and browser"),
    ("install", "The install"),
]
_TIMEBOX = {"models": 18.0, "vision": 14.0, "voice": 25.0}


@dataclass
class Check:
    area: str
    name: str
    state: str
    detail: str
    fix: str = ""
    required: bool = False

    def as_dict(self) -> dict:
        return {"area": self.area, "name": self.name, "state": self.state, "detail": self.detail,
                "fix": self.fix, "required": self.required, "ok": self.state in (OK, PAUSED)}


# ---- never let a key out ---------------------------------------------------------------------------------------
def _secrets() -> list[str]:
    return [v for v in (settings.openai_api_key, settings.compat_api_key, settings.sarvam_api_key,
                        settings.tavily_api_key, getattr(settings, "groww_api_secret", ""),
                        settings.email_password) if v and len(v) >= 8]


def _clean(text: str, limit: int = 200) -> str:
    out = str(text or "")
    for secret in _secrets():
        out = out.replace(secret, "<key>")
    out = " ".join(out.split())
    return out[:limit] + ("…" if len(out) > limit else "")


def _host(url: str) -> str:
    from urllib.parse import urlparse
    try:
        return urlparse(url).netloc or (url or "")
    except ValueError:
        return ""


def _model_of(p, tier: str) -> str:
    return (getattr(p, "_smart", "") if tier == "smart" else getattr(p, "_fast", "")) or "?"


def _provider_label(p) -> str:
    if p.name == "compat":
        return f"compatible endpoint ({_host(getattr(p, '_base_url', '') or '')})"
    return p.name


# ---- what a provider's error means, in plain words -------------------------------------------------------------
def _reason(exc: Exception) -> str:
    """The provider's own words. The SDK keeps the useful sentence in `.body`, not in str(exc) ("Error code: 400")."""
    body = getattr(exc, "body", None)
    if isinstance(body, list) and body:            # Google's compat endpoint wraps the object in a one-item list
        body = body[0]
    if isinstance(body, dict):
        err = body.get("error") if isinstance(body.get("error"), dict) else body
        for key in ("message", "detail", "error_message"):
            if isinstance(err.get(key), str) and err[key].strip():
                return err[key]
        if isinstance(err.get("error"), str):
            return err["error"]
    for attr in ("message", "detail"):
        value = getattr(exc, attr, None)
        if isinstance(value, str) and value.strip():
            return value
    return str(exc)


def _refusal(p, tier: str, exc: Exception) -> tuple[str, str]:
    """(state, one plain sentence) for a failed probe. Never includes the key."""
    model = _model_of(p, tier)
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    raw = _clean(_reason(exc), 220)
    low = raw.lower()
    kind = type(exc).__name__
    if status in (401, 403):
        return BROKEN, f"the key was refused (HTTP {status}). Paste a working key in Line's You page, API keys."
    if status == 429:
        return BROKEN, (f"the plan is out of quota for {model} (HTTP 429). This key only allows some models: pin a "
                        f"smaller fast model name, or wait for the quota to reset.")
    if status == 404 or (status == 400 and ("model" in low or "not found" in low)):
        return BROKEN, (f"the model name {model} was refused (HTTP {status}). Your plan may not include it: type a "
                        f"model name the plan allows in You, API keys.")
    if status == 400:
        return BROKEN, f"the endpoint rejected the request (HTTP 400: {raw}). A field this provider does not accept."
    if status == 503:
        return BROKEN, f"{model} is overloaded right now (HTTP 503, high demand). Try again; Line falls back if it can."
    if status in (408, 504) or "timeout" in kind.lower() or "timeout" in low:
        return BROKEN, f"{model} did not answer in time ({kind})."
    if "connect" in kind.lower() or "connection" in low or isinstance(exc, (ConnectionError, OSError)):
        return BROKEN, f"could not reach {_provider_label(p)} ({kind}). Check the internet connection or the endpoint."
    return BROKEN, f"{model} failed ({kind}: {raw})"


async def _ping(p, tier: str, budget: float = 8.0) -> Check:
    """One tiny real request: is this provider up, and is this model name accepted?"""
    from .llm.base import Prompt
    model = _model_of(p, tier)
    name = f"{tier} model"
    t0 = time.perf_counter()
    try:
        out = await asyncio.wait_for(
            p.text(Prompt("Answer with one word.", "Say ok.", [], 16), tier), timeout=budget)
    except asyncio.TimeoutError:
        return Check("models", name, PAUSED,
                     f"{model} is slow today: no answer within {budget:.0f} s (it was not refused; a wrong model "
                     f"name comes back in under a second).",
                     f"Nothing to fix if the rest works. A smaller fast model name in You, API keys makes Line "
                     f"feel quicker.")
    except Exception as exc:  # noqa: BLE001 -- every failure becomes a line of plain words
        state, why = _refusal(p, tier, exc)
        return Check("models", name, state, f"{model} via {_provider_label(p)}: {why}",
                     "Fix the key or the model name in Line's You page, API keys, or in .env.")
    ms = (time.perf_counter() - t0) * 1000
    said = _clean(out, 40)
    detail = f"{model} via {_provider_label(p)} answered in {ms / 1000:.2f} s"
    if said:
        detail += f" ({said!r})"
    return Check("models", name, OK, detail)


async def _models(probe: bool = True) -> list[Check]:
    from .llm import llm
    active = [p for p in llm.providers if p.configured()]
    off = [p.name for p in llm.providers if not p.configured()]
    if not active:
        return [Check("models", "any model", MISSING,
                      "no language model is connected" + (f" ({', '.join(off)} are not configured)" if off else ""),
                      "Open Line's You page > API keys and paste a key (OpenAI, or any OpenAI-compatible endpoint). "
                      "Without one Line can still run its fixed commands, but it cannot plan or look at your screen.",
                      required=True)]
    if not probe:
        return [Check("models", "chain", OK, f"active: {', '.join(_provider_label(p) for p in active)}")]
    checks: list[Check] = []
    jobs = [(_ping(p, tier), p.name + tier) for p in active for tier in ("fast", "smart")]
    done = await asyncio.gather(*(job for job, _ in jobs))
    checks.extend(done)
    ok_models = [c for c in checks if c.state == OK]
    if not ok_models:
        for c in checks:
            c.required = True
    return checks


# ---- looking at the screen (the exact request screen_click sends) -----------------------------------------------
def _picture() -> str:
    """A 320x220 picture with one black square on the right: enough for a vision model, tiny to send."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (320, 220), "white")
    d = ImageDraw.Draw(img)
    d.rectangle([220, 80, 280, 140], fill="black")
    d.text((20, 100), "LINE", fill="black")
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=80)
    import base64
    return base64.b64encode(buf.getvalue()).decode()


_VISION_PROMPT = ('This picture is 320x220 pixels. Where is the black square? Reply with JSON only, on one line: '
                  '{"x": <int>, "y": <int>} giving its centre as a position on a 0-1000 grid, where 0 is the left or '
                  'top edge and 1000 is the right or bottom edge. If there is no black square, reply {"x": null}.')


async def _vision(probe: bool = True) -> list[Check]:
    from . import screen_click
    from .agent import _provider
    p = _provider()
    if p is None:
        return [Check("vision", "look and click", MISSING,
                      "no model that can look at your screen (needs OpenAI or a compatible endpoint)",
                      "Paste an OpenAI or OpenRouter key in Line's You page, API keys.", required=True)]
    if not probe:
        return [Check("vision", "look and click", OK, f"would ask {_model_of(p, 'fast')}")]
    ask = getattr(screen_click, "_ask", None)          # screen_click's own request: the path that broke on 21 Dec
    t0 = time.perf_counter()
    try:
        if ask is not None:
            resp = await asyncio.wait_for(ask(p, _VISION_PROMPT, _picture()), timeout=8)
            raw = ((resp.choices[0].message.content if getattr(resp, "choices", None) else "") or "").strip()
        else:                                          # a screen_click without _ask: the same picture through the chain
            from .llm.base import Image, Prompt
            raw = await asyncio.wait_for(
                p.text(Prompt("", _VISION_PROMPT, [Image(_picture(), "image/jpeg")], 120), "fast"), timeout=8)
    except asyncio.TimeoutError:
        return [Check("vision", "look and click", PAUSED,
                      "the picture took more than 8 s to come back (slow and overloaded today, not refused); "
                      "a wrong request or a text-only model is refused in under a second",
                      "A smaller fast model in You, API keys makes look-and-click quick again.")]
    except Exception as exc:  # noqa: BLE001
        state, why = _refusal(p, "fast", exc)
        return [Check("vision", "look and click", state, f"the picture was refused: {why}",
                      "This is the failure that turns every look-and-click into \"I can't see that on your screen\". "
                      "It is usually a field the endpoint does not accept, or a model without image support.")]
    ms = (time.perf_counter() - t0) * 1000
    import re
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    spot = screen_click._pixels(d, 320, 220) if hasattr(screen_click, "_pixels") else None
    if spot:
        return [Check("vision", "look and click", OK,
                      f"saw the black square at {spot[0]}, {spot[1]} px in {ms / 1000:.2f} s "
                      f"({_model_of(p, 'fast')}, {len(_picture()) // 1024} kB picture)")]
    if isinstance(d.get("x"), type(None)) and "x" in d:
        return [Check("vision", "look and click", BROKEN,
                      f"the model answered but could not see the square in the picture ({ms / 1000:.2f} s).",
                      "Point Line at a vision-capable model: a text-only model accepts the picture and sees nothing.")]
    return [Check("vision", "look and click", BROKEN,
                  f"the answer could not be read as a position: {_clean(raw, 120)!r}",
                  "Usually a text-only model or a thinking model with too little room to answer.")]


# ---- voice ---------------------------------------------------------------------------------------------------
def _probe_wav(seconds: float = 0.6, rate: int = 16000) -> bytes:
    """A quiet hum: enough for the recognizer to accept the clip, not a real word, so nothing is invented from it."""
    import math
    import struct
    frames = int(rate * seconds)
    data = bytearray()
    for i in range(frames):
        fade = min(1.0, i / 400, (frames - i) / 400)
        data += struct.pack("<h", int(2800 * fade * math.sin(2 * math.pi * 220 * i / rate)))
    buf = io.BytesIO()
    import wave
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(data))
    return buf.getvalue()


async def _voice(probe: bool = True) -> list[Check]:
    from . import voice
    provider = f"{settings.voice_provider}"
    if not voice.configured():
        return [
            Check("voice", "speech to text", MISSING, f"voice provider {provider} has no key, so the mic answers nothing",
                  "Paste a Sarvam key in Line's You page (> Voice), or set VOICE_PROVIDER=openai with an OpenAI key."),
            Check("voice", "speech out", MISSING, "nothing can be spoken back yet",
                  "Same key: speech in and speech out both come from the voice provider."),
        ]
    if not probe:
        return [Check("voice", "voice", OK, f"{provider} is configured")]
    stt = await _stt_probe()
    tts = await _tts_probe()
    return [stt, tts]


async def _stt_probe() -> Check:
    from . import voice
    model = settings.sarvam_stt_model if settings.voice_provider == "sarvam" else settings.openai_stt_model
    t0 = time.perf_counter()
    try:
        out = await asyncio.wait_for(
            voice.transcribe(_probe_wav(), "probe.wav", "audio/wav", use_keyterms=False, talk_key=True, timeout=12),
            timeout=15)
    except asyncio.TimeoutError:
        return Check("voice", "speech to text", BROKEN, f"no answer within 15 s from {settings.voice_provider}.",
                     "Check the voice provider's status page and the internet connection.")
    except Exception as exc:  # noqa: BLE001
        return Check("voice", "speech to text", BROKEN, f"{_clean(exc, 160)}",
                     "The key was refused or the service is down. Check the voice key in You, API keys.")
    ms = (time.perf_counter() - t0) * 1000
    return Check("voice", "speech to text", OK,
                 f"{model} answered for a 0.6 s clip in {ms / 1000:.2f} s (heard {_clean(out.get('raw_text') or '(nothing)', 40)!r})")


async def _tts_probe() -> Check:
    from . import voice
    model = settings.sarvam_tts_model if settings.voice_provider == "sarvam" else settings.openai_tts_model
    t0 = time.perf_counter()
    try:
        wav = await asyncio.wait_for(voice.speak("Ready.", "en-IN", timeout=15), timeout=20)
    except asyncio.TimeoutError:
        return Check("voice", "speech out", BROKEN, "no audio within 20 s.",
                     "Check the voice provider's status page; without it Line can listen but answers only on screen.")
    except Exception as exc:  # noqa: BLE001
        return Check("voice", "speech out", BROKEN, f"{_clean(exc, 160)}",
                     "The voice provider refused speech out. Check the voice key in You, API keys.")
    ms = (time.perf_counter() - t0) * 1000
    return Check("voice", "speech out", OK, f"{model} returned {max(1, len(wav) // 1024)} kB of audio in {ms / 1000:.2f} s")


# ---- the PC, the browser, and the person at the keyboard --------------------------------------------------------
def _recent_user_control(minutes: float = 10.0) -> str:
    """The last time PC control stepped aside because the person was using the mouse or keyboard, or ""."""
    path = settings.data_dir / "line.log"
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 200_000))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    stamp, line = "", ""
    for row in tail.splitlines():
        if "USER_CONTROL" in row:
            stamp, line = row[:19], row
    if not stamp:
        return ""
    try:
        when = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return ""
    age = (datetime.now(timezone.utc).replace(tzinfo=None) - when.replace(tzinfo=None)).total_seconds() / 60
    if 0 <= age <= minutes:
        return f"{max(1, round(age))} min ago"
    return ""


def _browser_installed() -> bool:
    places = [Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright",
              Path.home() / ".cache" / "ms-playwright",
              Path.home() / "Library" / "Caches" / "ms-playwright"]
    return any(p.is_dir() and any(p.iterdir()) for p in places if str(p))


def _pc() -> list[Check]:
    from . import mcp_hub
    checks: list[Check] = []
    if mcp_hub._loop is None:      # a separate process: PC control belongs to the backend, which is not running here
        checks.append(Check("pc", "PC control", PAUSED,
                            "not checked from here: PC control runs inside the backend, which is not running"))
        return checks + _browser_checks()
    status = mcp_hub.status()
    pc = status.get(mcp_hub.PC_SERVER)
    if not mcp_hub.servers().get(mcp_hub.PC_SERVER):
        checks.append(Check("pc", "PC control", MISSING, "turned off (PC_CONTROL=0, or not Windows)",
                            "Set PC_CONTROL=1 in .env to let Line open apps and click on this PC.", ))
    elif pc is None or pc["status"] == "off":
        checks.append(Check("pc", "PC control", MISSING, "not connected",
                            "Set PC_CONTROL=1 in .env, then restart Line."))
    elif pc["status"] == "starting":
        checks.append(Check("pc", "PC control", PAUSED, "still starting (the first start downloads Windows-MCP)",
                            "Give it a minute and run this again."))
    elif pc["status"] == "ready":
        checks.append(Check("pc", "PC control", OK, f"Windows-MCP ready with {pc['tools']} tools"))
    else:
        checks.append(Check("pc", "PC control", BROKEN, _clean(pc["status"], 160),
                            "Windows-MCP did not start. Check the log for its error, or set PC_CONTROL=0 to use the "
                            "browser only."))
    return checks + _browser_checks()


def _user_control() -> Check:
    """Is PC control stepping aside because the person is at the keyboard? That is not a fault, and it used to reach the
    owner as "I hit a system restriction"."""
    busy = _recent_user_control()
    if busy:
        return Check("pc", "using the PC", PAUSED,
                     f"paused while you are using the keyboard (last stepped aside {busy}; nothing is broken)", "")
    return Check("pc", "using the PC", OK, "PC control may act right now")


def _browser_checks() -> list[Check]:
    try:
        from . import browser_runtime  # noqa: F401  (loading it is half the check: install.ps1 sets it up)
        installed = _browser_installed()
    except Exception as exc:  # noqa: BLE001
        return [Check("pc", "browser", BROKEN, f"the browser agent did not load ({type(exc).__name__})",
                      "Run install.ps1 again: it installs Chromium and the browser libraries.")]
    if installed:
        return [Check("pc", "browser", OK, f"Chromium is installed (mode {settings.browser_mode})")]
    return [Check("pc", "browser", MISSING, "Chromium is not installed, so pages cannot be driven",
                  "Run install.ps1 (or `python -m playwright install chromium` in backend/.venv).")]


# ---- the install ------------------------------------------------------------------------------------------------
def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _writable(directory: Path) -> str:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="doctor-", dir=directory)
        os.close(fd)
        os.unlink(name)
        return ""
    except OSError as exc:
        return f"{type(exc).__name__}: {exc.strerror or exc}"


def _reachable() -> Check:
    """Who can reach this server. The dangerous pair (a network bind with no token) is one plain sentence, not a log line."""
    from . import guard
    problem = guard.bind_problem()
    if problem:
        return Check("install", "reachable from", BROKEN, f"open to the network without a token ({settings.host})",
                     problem, required=True)
    if guard.on_network():
        return Check("install", "reachable from", OK,
                     f"your Wi-Fi, behind an access token ({settings.host})")
    return Check("install", "reachable from", OK, f"this computer only ({settings.host}); nothing else on your Wi-Fi")


def _livekit_keys() -> Check:
    """The live-voice server ships with its published dev key pair. Harmless while it listens on this computer only;
    with a phone on the Wi-Fi it means anyone who can reach port 7880 can mint a token and join the call."""
    if not settings.voice_live_enabled:
        return Check("voice", "live voice keys", PAUSED, "live voice is switched off (push-to-talk only)")
    if settings.livekit_api_key == "devkey" and settings.livekit_api_secret == "secret":
        return Check("voice", "live voice keys", MISSING,
                     "the published dev key pair (devkey/secret): fine on this computer only" if not guard_network()
                     else "the published dev key pair while the voice server is on your Wi-Fi",
                     "Set LIVEKIT_API_KEY and LIVEKIT_API_SECRET (32+ random characters) and start LiveKit with the same "
                     "pair before using live voice from your phone.")
    return Check("voice", "live voice keys", OK, "a key pair of your own")


def guard_network() -> bool:
    from . import guard
    return guard.on_network()


async def _install(live: bool = False) -> list[Check]:
    checks: list[Check] = []
    if _port_open(settings.port):
        checks.append(Check("install", f"port {settings.port}", OK, f"answers on http://127.0.0.1:{settings.port}"))
    else:
        checks.append(Check("install", f"port {settings.port}", MISSING,
                            f"nothing is listening on {settings.port}",
                            "Start Line (desktop\\launch_line.pyw) or `python -m app.main` from backend/.",
                            required=True))
    index = REPO_DIR / "web" / "dist" / "index.html"
    if index.is_file():
        age_h = (time.time() - index.stat().st_mtime) / 3600
        checks.append(Check("install", "web app", OK, f"built ({'%.0f h ago' % age_h if age_h >= 1 else 'just now'})"))
    else:
        checks.append(Check("install", "web app", MISSING, "web/dist is not built",
                            "Run `npm install && npm run build` in web/ (install.ps1 does it).", required=True))
    if live:
        from . import line
        if not line.available():
            checks.append(Check("install", "Line bar", PAUSED, "no desktop bar on this machine (headless server)"))
        elif line.running():
            checks.append(Check("install", "Line bar", OK, "running and checking in"))
        else:
            checks.append(Check("install", "Line bar", MISSING, "the bar is not running",
                                "Open Line from the desktop shortcut (or desktop\\launch_line.pyw).", required=True))
    checks.append(_reachable())
    checks.append(_livekit_keys())
    problem = _writable(settings.data_dir)
    checks.append(Check("install", "data folder", OK, f"writable ({settings.data_dir})") if not problem
                  else Check("install", "data folder", BROKEN, f"cannot write to {settings.data_dir} ({problem})",
                             "Give Line's folder write access, or point DATA_DIR somewhere writable.", required=True))
    return checks


# ---- putting it together ---------------------------------------------------------------------------------------
async def _server_view() -> list[Check] | None:
    """The live server's own checks (bar heartbeat, PC control), so the command line tool does not guess at them."""
    try:
        import httpx
        url = f"http://127.0.0.1:{settings.port}/api/v1/doctor"
        params = {"probe": "0"}
        headers = {"x-equal-token": settings.app_token} if settings.app_token else {}
        async with httpx.AsyncClient(timeout=6) as client:
            r = await client.get(url, params=params, headers=headers)
            if r.status_code != 200:
                return None
            rows = r.json().get("checks") or []
    except Exception:  # noqa: BLE001 -- no server, or an older one: fall back to local checks
        return None
    out = []
    for row in rows:
        try:
            out.append(Check(row["area"], row["name"], row["state"], row["detail"], row.get("fix", ""),
                             bool(row.get("required"))))
        except (KeyError, TypeError):
            return None
    return out


def _tally(checks: list[Check]) -> tuple[int, int, int]:
    """(exit code, things that need the person, softer notes)."""
    broken = [c for c in checks if c.state == BROKEN]
    required_missing = [c for c in checks if c.state == MISSING and c.required]
    needs = len(broken) + len(required_missing)
    notes = len([c for c in checks if c.state == MISSING and not c.required])
    return (1 if needs else 0), needs, notes


async def run(*, live: bool = False, probe: bool = True) -> dict:
    """Every check, in a few seconds. `live` reads the running server's own state; `probe` makes the real calls."""
    # One area at a time: the owner's plan allows only the small models, and three probe calls at once make each of
    # them slower than it really is (measured: the same picture took 3.4 s alone and over 12 s alongside the pings).
    tasks = [("models", _models), ("vision", _vision), ("voice", _voice)]
    checks: list[Check] = []
    for area, check in tasks:
        try:
            checks.extend(await asyncio.wait_for(check(probe), _TIMEBOX[area]))
        except asyncio.TimeoutError:
            checks.append(Check(area, area, BROKEN, f"the check took longer than {_TIMEBOX[area]:.0f} s to answer",
                                "Something is hanging; run it again, and check the connection if it repeats."))
        except Exception as got:  # noqa: BLE001
            checks.append(Check(area, area, BROKEN,
                                f"the check itself failed ({type(got).__name__}: {_clean(got, 120)})",
                                "Run it again; if it repeats, report this line."))

    # PC control and the bar live inside the running server, so a command-line run asks it rather than guessing.
    server = None if live else await _server_view()
    if server is None:
        checks.extend(_pc())
    else:
        checks.extend(c for c in server if c.area == "pc")
    if probe:
        checks.append(_user_control())
    checks.extend(await _install(live=live))
    if server is not None:
        checks.extend(c for c in server if c.area == "install" and c.name == "Line bar")

    code, needs, notes = _tally(checks)
    ready = len([c for c in checks if c.state in (OK, PAUSED)])
    if code == 0 and not notes:
        summary = f"Line is ready ({ready} checks passed)."
    elif code == 0:
        summary = f"Line works ({ready} checks passed); {notes} optional piece{'s' if notes != 1 else ''} not set up."
    else:
        summary = f"{needs} thing{'s' if needs != 1 else ''} need you before Line is ready."
    return {"ok": code == 0, "exit_code": code, "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "summary": summary,
            "checks": [c.as_dict() for c in checks],
            "fixes": [c.fix for c in checks if c.fix and c.state in (BROKEN, MISSING, PAUSED)]}


# ---- printing ---------------------------------------------------------------------------------------------------
def lines(report: dict) -> list[str]:
    """The report as a person reads it: one line per check, then the fixes in the order to do them."""
    out = [f"Line doctor · {report['checked_at']}"]
    for area, title in AREAS:
        rows = [c for c in report["checks"] if c["area"] == area]
        if not rows:
            continue
        if area == "install":
            order = {"port ": 0, "reachable": 1, "web app": 2, "Line bar": 3, "data folder": 4}
            rows.sort(key=lambda r: next((v for k, v in order.items() if r["name"].startswith(k)), 9))
        out.append("")
        out.append(title)
        width = min(22, max(len(r["name"]) for r in rows))
        for r in rows:
            mark = r["state"] if r["state"] in (OK, PAUSED) else r["state"].upper()
            out.append(f"  {r['name']:<{width}}  {mark:<7}  {r['detail']}")
    needs = [c for c in report["checks"] if c["state"] in (BROKEN, MISSING) or (c["state"] == PAUSED and c["fix"])]
    out.append("")
    if needs:
        out.append(f"What to do, in this order ({len(needs)}):")
        for i, c in enumerate(needs, 1):
            out.append(f"  {i}. {c['name']}: {c['fix'] or c['detail']}")
    out.append("")
    out.append(report["summary"] + ("" if report["ok"] else "  (exit 1)"))
    return out


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    no_probe = "--no-probe" in argv or "--fast" in argv
    if not as_json:
        print("Line doctor: asking each piece of Line for one small answer…", flush=True)
    try:
        from . import keystore
        keystore.load()                       # keys pasted in the app win over .env, exactly as in the server
    except Exception as exc:  # noqa: BLE001
        print(f"(could not load the app's saved keys: {type(exc).__name__})", file=sys.stderr)
    started = time.perf_counter()
    report = asyncio.run(run(live=False, probe=not no_probe))
    took = time.perf_counter() - started
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print()                               # one blank line under the first message
        for row in lines(report):
            print(row)
        print(f"({took:.1f} s)")
    return report["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
