"""Sharing the app with other computers on the network (HOST=0.0.0.0): a password page in front of everything.

The computer running the app never needs the password. Everyone else signs in once per browser; the cookie stays
valid until SHARE_PASSWORD changes."""

import asyncio
import hashlib
import hmac
import html
import socket
from urllib.parse import parse_qs

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import config

COOKIE = "ps_share"
LOCAL = {"127.0.0.1", "::1", "localhost"}


def _token() -> str:
    return hmac.new(config.SHARE_PASSWORD.encode(), b"paperscriptor-share", hashlib.sha256).hexdigest()


def signed_in(request: Request) -> bool:
    if not config.sharing() or (request.client and request.client.host in LOCAL):
        return True
    return bool(config.SHARE_PASSWORD) and hmac.compare_digest(request.cookies.get(COOKIE, ""), _token())


def lan_addresses() -> list[str]:
    """This computer's addresses on the network, to give to others."""
    found = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))     # no packet is sent; it only picks the outgoing interface
        found.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    return sorted(a for a in found if not a.startswith("127."))


PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in · PaperScriptor</title><style>
body{font-family:system-ui,sans-serif;background:#111;color:#eee;display:grid;place-items:center;min-height:100vh;margin:0}
form{background:#1c1c1c;padding:28px;border-radius:12px;width:min(340px,90vw);display:grid;gap:12px}
h1{font-size:1.2rem;margin:0}p{margin:0;color:#aaa;font-size:.9rem}
input,button{font:inherit;padding:10px;border-radius:8px;border:1px solid #444;background:#111;color:#eee}
button{background:#eee;color:#111;cursor:pointer}.err{color:#f88}.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
</style></head><body><form method="post" action="/login">
<h1>PaperScriptor</h1><p>This app is shared from another computer. Enter the password you were given.</p>
{error}<label for="pw" class="sr">Password</label><input id="pw" name="password" type="password" autofocus required>
<button type="submit">Sign in</button></form></body></html>"""


def install(app):
    @app.middleware("http")
    async def require_password(request: Request, call_next):
        if request.url.path == "/login" or signed_in(request):
            return await call_next(request)
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Sign in first: reload the page."}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    @app.get("/login")
    def login_page():
        return HTMLResponse(PAGE.replace("{error}", ""))

    @app.post("/login")
    async def login(request: Request):
        form = (await request.body()).decode("utf-8", "replace")
        password = (parse_qs(form).get("password") or [""])[0]
        if config.SHARE_PASSWORD and hmac.compare_digest(password.encode(), config.SHARE_PASSWORD.encode()):
            r = RedirectResponse("/", status_code=303)
            r.set_cookie(COOKIE, _token(), max_age=30 * 86400, httponly=True, samesite="lax")
            return r
        await asyncio.sleep(1)    # slows down guessing
        return HTMLResponse(PAGE.replace("{error}", '<p class="err">' + html.escape("Wrong password.") + "</p>"),
                            status_code=401)
