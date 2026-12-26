"""The home page (`/`) and phone pairing (`/pair`): scan the QR, the phone connects to this server.

The QR holds the address of THIS server (the PC's address on the hotspot, or the cloud address) and, when the server has an
access token, the token. Any number of phones and laptops can scan the same QR: they all talk to the same Line and share
its memory. Nothing here stores a secret; the token is only read from the server's own settings."""

from __future__ import annotations

import io
import socket
from html import escape
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import HTMLResponse, Response

from . import guard
from .config import settings


def _lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))               # no packet is sent: this only picks the network card in use
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def base_url(request: Request) -> str:
    """The address another device should use to reach this server.

    Only claim the Wi-Fi address when Line is actually reachable there (HOST=0.0.0.0). On the default loopback bind
    the old code still printed and encoded the LAN address, so the QR led a phone to a port nothing answers on and
    the page hid the fact that pairing was never going to work."""
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or f"localhost:{settings.port}"
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    name, _, port = host.partition(":")
    if guard.is_loopback(name) and guard.on_network():
        host = f"{_lan_ip()}:{port or settings.port}"
    return f"{proto}://{host}"


def authed(request: Request) -> bool:
    """True when this request itself carries the right token (or the server has none). Only then may a page hand the token on."""
    if not settings.app_token:
        return True
    given = request.headers.get("x-equal-token") or request.query_params.get("token") or ""
    return guard.same_token(given)


def pair_url(request: Request) -> str:
    """What the QR holds. The token is included ONLY for a viewer who already has it: the home page is public on a hosted server,
    so a QR with the token in it would hand the key to anyone who opens the page."""
    url = base_url(request) + "/pair"
    return url + "?t=" + quote(settings.app_token) if settings.app_token and authed(request) else url


def qr_svg(text: str) -> str:
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=1,
                      error_correction=qrcode.constants.ERROR_CORRECT_M)
    buf = io.BytesIO()
    img.save(buf)
    svg = buf.getvalue().decode("utf-8")
    return svg[svg.index("<svg"):]


def qr_response(request: Request) -> Response:
    return Response(qr_svg(pair_url(request)), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com"><link href="https://fonts.googleapis.com/css2?'
         'family=Hanken+Grotesk:wght@400;500;600&family=Newsreader:opsz,wght@6..72,400;6..72,500&display=swap" rel="stylesheet">')

STYLE = """
:root{--bg:#fff;--ink:#0a0a0a;--muted:#6b6b6f;--line:#ececee;--soft:#f4f4f5;--serif:"Newsreader",Georgia,serif;--sans:"Hanken Grotesk",system-ui,sans-serif}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans)}
a{color:inherit}.btn{display:inline-block;padding:13px 20px;border-radius:12px;background:var(--ink);color:#fff;text-decoration:none;font-weight:500;border:1px solid var(--ink)}
.btn.ghost{background:#fff;color:var(--ink);border-color:var(--line)}
"""


LAN_NOTE = """
<p class="lead" style="margin:0 0 10px"><b>This Line answers on this computer only.</b></p>
<p>That is the safe default: nothing else on your Wi-Fi can reach it. To add your phone, put these two lines in
<code>.env</code> and restart Line, then reload this page for the code to scan:</p>
<p><span class="addr">HOST=0.0.0.0</span><br><span class="addr">APP_TOKEN=&lt;32+ random characters&gt;</span></p>
<p style="font-size:13px">Make one with <code>python -c "import secrets;print(secrets.token_hex(32))"</code>. Line will
not open itself to the network without it.</p>
"""


def home_html(request: Request) -> str:
    link = pair_url(request)
    shown = base_url(request)
    tokq = f"?token={quote(settings.app_token)}" if settings.app_token and authed(request) else ""
    qr = qr_svg(link) if guard.on_network() else ""
    phone_card = f"""<div class="qr">{qr}</div>
<h2>Scan to connect your phone</h2>
<p>Point your camera here. It joins this Line and shares its memory.</p>
<p>A second phone or laptop? Scan the same code.</p>
<p><span class="addr">{escape(shown)}</span></p>""" if guard.on_network() else f"""<h2>Your phone can't reach this Line yet</h2>{LAN_NOTE}"""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Line</title>{FONTS}<style>{STYLE}
.wrap{{min-height:100vh;display:grid;grid-template-columns:1.15fr 1fr;gap:56px;align-items:center;max-width:1180px;margin:0 auto;padding:48px 32px}}
.mark{{display:flex;align-items:center;gap:12px;font-weight:600;letter-spacing:.02em}}
.logo{{width:34px;height:34px;border-radius:50%;border:1px solid var(--line);display:grid;place-items:center}}
.logo svg{{width:18px}}
h1{{font-family:var(--serif);font-weight:400;font-size:clamp(40px,5.2vw,68px);line-height:1.04;margin:28px 0 18px;letter-spacing:-.01em}}
.lead{{font-size:19px;line-height:1.5;color:var(--muted);max-width:30em;margin:0 0 28px}}
ul{{list-style:none;padding:0;margin:0 0 32px;display:grid;grid-template-columns:1fr 1fr;gap:10px 24px;max-width:34em}}
li{{padding:10px 0;border-top:1px solid var(--line);font-size:15px}}li b{{display:block;font-weight:600}}li span{{color:var(--muted)}}
.row{{display:flex;gap:12px;flex-wrap:wrap}}
.card{{border:1px solid var(--line);border-radius:24px;padding:32px;text-align:center}}
.card .qr{{width:min(340px,100%);margin:0 auto 18px}}.card .qr svg{{width:100%;height:auto;display:block}}
.card h2{{font-family:var(--serif);font-weight:400;font-size:28px;margin:0 0 6px}}
.card p{{margin:6px 0;color:var(--muted);font-size:15px}}.addr{{font-family:ui-monospace,Consolas,monospace;font-size:13px;background:var(--soft);padding:6px 10px;border-radius:8px;display:inline-block}}
footer{{margin-top:36px;color:var(--muted);font-size:13px}}
@media(max-width:860px){{.wrap{{grid-template-columns:1fr;gap:32px;padding:28px 20px}}ul{{grid-template-columns:1fr}}}}
</style></head><body><main class="wrap">
<section>
<div class="mark"><span class="logo"><svg viewBox="30 36 48 36"><path fill="#0a0a0a" d="M36,40h36v7H36zM36,51h36v7H36zM36,62h24v7H36z"/></svg></span>Line</div>
<h1>One private agent for your phone and your PC.</h1>
<p class="lead">Speak in Telugu, Hindi or English. It remembers you, works on both devices, reads your mail and the news, and asks before it sends anything or moves money.</p>
<ul>
<li><b>Notification bar</b><span>Talk to it from any screen, see every step.</span></li>
<li><b>Memory</b><span>It knows you across days and devices.</span></li>
<li><b>Tools over MCP</b><span>Mail, web, Groww, calendar, phone and PC.</span></li>
<li><b>Your choice</b><span>Run on APIs or on your own server.</span></li>
</ul>
<div class="row"><a class="btn" href="/app2/{tokq}">Open on this PC</a><a class="btn ghost" href="/download/line.apk">Android app</a></div>
<footer>Built by Suggala Sai Preetham &middot; Equal AI BUILDERS '26</footer>
</section>
<section class="card">
{phone_card}
</section></main></body></html>"""


def pair_html(request: Request, token: str) -> str:
    base = base_url(request)
    tq = f"?token={quote(token)}" if token else ""
    ask = ""
    if settings.app_token and not token:        # no valid code came with the link: ask for it
        ask = ('<div class="step"><b>Enter your access code</b><p>This Line is private. Type the code you were given.</p>'
               '<form onsubmit="location.href=&quot;/app2/?token=&quot;+encodeURIComponent(this.c.value);return false">'
               '<input name="c" type="password" autocomplete="off" placeholder="Access code" '
               'style="width:100%;padding:12px;border:1px solid var(--line);border-radius:12px;font:inherit">'
               '<button class="btn" style="width:100%;margin-top:10px;cursor:pointer">Continue</button></form></div>')
    deep = f"lineoss://pair?server={quote(base, safe='')}" + (f"&token={quote(token, safe='')}" if token else "")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connect to Line</title>{FONTS}<style>{STYLE}
main{{max-width:520px;margin:0 auto;padding:36px 20px}}h1{{font-family:var(--serif);font-weight:400;font-size:36px;margin:0 0 8px}}
p{{color:var(--muted);line-height:1.5}}.step{{border:1px solid var(--line);border-radius:18px;padding:18px;margin:14px 0}}
.step b{{display:block;margin-bottom:4px;font-weight:600;color:var(--ink)}}.btn{{margin-top:10px;display:block;text-align:center}}
</style></head><body><main>
<h1>You are connected.</h1><p>This phone can now use the Line at <b>{escape(base)}</b>. Pick how you want to use it.</p>
{ask}<div class="step"><b>1. Use it in the browser</b><p>No install. Talk, type, and see steps and approvals.</p><a class="btn" href="/app2/{tq}">Open Line</a></div>
<div class="step"><b>2. Install the Android app</b><p>Adds the floating head: hold it for 3 seconds to talk from any app, tap to mute.</p>
<a class="btn ghost" href="/download/line.apk{tq}">Download the app</a><a class="btn" href="{escape(deep)}">I have the app: connect it</a></div>
</main></body></html>"""


def pair_page(request: Request) -> HTMLResponse:
    t = request.query_params.get("t") or ""
    token = settings.app_token if (settings.app_token and t == settings.app_token) else ""      # only a correct code carries the token on
    return HTMLResponse(pair_html(request, token), headers={"Cache-Control": "no-store"})
