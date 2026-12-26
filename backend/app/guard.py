"""Who may reach this server, and from where. Two rules, both in code, neither in a prompt or a page.

1. **The bind is the boundary.** Line holds the owner's API keys, reads their mail, approves its own actions and can
   drive the PC. So it listens on 127.0.0.1 (this computer only) unless the owner deliberately asks for more with
   `HOST=0.0.0.0`. Asking for more without an `APP_TOKEN` is refused at startup instead of quietly serving an open,
   unauthenticated port to every device on the Wi-Fi. Before this existed the default was `0.0.0.0` with an empty
   token, so anything on the same network could POST /api/v1/tasks and drive this PC with no credential at all.

2. **A web page is not the owner.** Every browser request carries the address of the page that made it (`Origin`).
   Only Line's own pages may reach the API. Without this, a page on any website the owner visits can POST to
   http://127.0.0.1:8080 (the browser will send it, and CORS wildcard let it read the answer back): a localhost page
   scan would be enough to read memory, mail and approvals. Requests with no Origin at all — curl, the desktop bar,
   the Android app's native calls, the voice worker — are unaffected.

A note on the phone: pairing needs a LAN-reachable port, which is exactly the case that requires the token. Set
`HOST=0.0.0.0` and a random `APP_TOKEN` (32+ characters) in `.env` and restart; the home page then hands out a QR
that carries the token only to a viewer who already has it (see `pair.py`).
"""

from __future__ import annotations

import hmac
import logging
import re
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from .config import settings

LOOPBACK = {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1", "[::1]"}
TOKEN_MIN = 24                     # anything shorter is guessable at network speed


def is_loopback(host: str | None) -> bool:
    return (host or "").strip().strip("[]").lower() in {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}


def on_network() -> bool:
    """True when this server is deliberately reachable from other devices."""
    return not is_loopback(settings.host)


def scope() -> str:
    return "network" if on_network() else "this-pc"


def bind_problem() -> str:
    """Empty when the bind is safe; otherwise one plain sentence for the owner, naming the fix."""
    if not on_network() or settings.app_token:
        return ""
    return (f"Line is set to listen on {settings.host}, which every device on your network can reach, but APP_TOKEN is "
            f"empty, so anyone on the Wi-Fi could read your mail, change your keys and drive this PC. Add a random "
            f"APP_TOKEN to .env (32+ characters: run `python -c \"import secrets;print(secrets.token_hex(32))\"`), or "
            f"remove HOST from .env to keep Line on this computer only.")


def check_bind() -> None:
    """Called before the server starts listening: refuse rather than serve an open door."""
    problem = bind_problem()
    if problem:
        raise RuntimeError(problem)


def same_token(given: str | None) -> bool:
    """Constant-time compare, so a wrong token cannot be guessed byte by byte."""
    if not settings.app_token or not given:
        return False
    return hmac.compare_digest(given.encode("utf-8", "ignore"), settings.app_token.encode("utf-8", "ignore"))


def _netloc(value: str) -> str:
    """`https://example.com/path` -> `example.com`; a bare `host:port` is left alone."""
    value = (value or "").strip().lower().rstrip("/")
    if "//" in value:
        return urlsplit(value).netloc
    return value


def own_netlocs(request: Request) -> set[str]:
    """Where Line's own pages are served from: this request's host, the loopback names, and PUBLIC_BASE_URL."""
    out = {_netloc(request.headers.get("host") or ""), _netloc(str(request.base_url))}
    out |= {f"{name}:{settings.port}" for name in ("localhost", "127.0.0.1", "[::1]")}
    if settings.public_base_url:
        out.add(_netloc(settings.public_base_url))
    return {x for x in out if x}


def origin_allowed(request: Request) -> bool:
    """No Origin (curl, native app, server-to-server) is fine; a browser Origin must be one of ours."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    if origin.strip().lower() == "null":        # a sandboxed frame or a file:// page: never ours
        return False
    return _netloc(origin) in own_netlocs(request)


def check_origin(request: Request) -> None:
    """Refuse a request that a foreign web page made, before the token is even looked at."""
    if not origin_allowed(request):
        raise HTTPException(403, "This request came from another website. Line only answers its own pages.")


# ---- the access token must not end up in a log file --------------------------------------------------------------
_TOKEN_IN_TEXT = re.compile(r"((?:[?&]token=|X-Equal-Token:\s*))([^&\s\"'<>]+)", re.I)


class RedactTokens(logging.Filter):
    """The token travels in the query string of a phone's pairing link (`/app2/?token=…`), and Uvicorn writes the full
    request line to its access log, which the desktop launcher sends to backend/data/line_app.err.log and a container
    sends to `docker logs`. So every `token=` is rewritten on the way out instead of hoping nobody reads the file."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "token" in record.msg.lower():
            record.msg = _TOKEN_IN_TEXT.sub(lambda m: m.group(1) + "<redacted>", record.msg)
        if record.args:
            record.args = tuple(_TOKEN_IN_TEXT.sub(lambda m: m.group(1) + "<redacted>", a) if isinstance(a, str) else a
                                for a in record.args)
        return True


def redact_tokens() -> None:
    redactor = RedactTokens()
    for name in ("", "uvicorn", "uvicorn.access", "uvicorn.error", "equal"):
        logger = logging.getLogger(name)
        logger.addFilter(redactor)
        for handler in logger.handlers:
            handler.addFilter(redactor)                     # a record that arrives by propagation skips logger filters


def cors_origins() -> list[str]:
    """The origins the browser build actually runs from (the app is same-origin, so this is deliberately narrow)."""
    out = [f"http://{name}:{settings.port}" for name in ("localhost", "127.0.0.1", "[::1]")]
    if settings.public_base_url:
        out.append(settings.public_base_url.rstrip("/"))
    if on_network():
        from .pair import _lan_ip                    # the phone loads the app from this same host, so it is same-origin
        out += [f"http://{_lan_ip()}:{settings.port}"]
    return out
