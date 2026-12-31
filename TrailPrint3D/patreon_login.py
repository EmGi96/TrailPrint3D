#  Copyright (C) 2026  EmGi

"""Patreon login for installing and updating Premium from Blender.

The Worker in this repo's server/ folder (premium.trailprint3d.com) does
the login: Blender opens /login?addon=<port>.<nonce>&edition=free|premium in
the browser, the visitor logs in on Patreon's own page, the Worker checks
the membership and sends the browser back to a one-shot listener here on
http://127.0.0.1:<port>/patreon_callback with a token. The token holds an
expiry (7 days, like the web app's cookie), a scrambled member number and a
signature. It is kept in a file in Blender's config folder, so it survives
addon updates, and sent as "Authorization: Bearer" to /download (updater.py)
and /overture (utils/osm/overture.py). Tokens from before Overture (a1) have
no member number: they still download, but Overture needs a new login.
"""

import os
import re
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

SITE = "https://premium.trailprint3d.com"
DOWNLOAD_URL = SITE + "/download"
PRIVACY_URL = SITE + "/privacy"
LOGIN_TIMEOUT = 10 * 60  # seconds the listener waits for the browser

_TOKEN = re.compile(r"^(?:a1\.(\d{1,12})|a2\.(\d{1,12})\.[A-Za-z0-9_-]{22})\.[A-Za-z0-9_-]{20,}$")

# --- Login state (read from the UI draw calls) ---
status = "idle"   # idle | waiting | ok | not_patron | error | timeout
_server = None
_done = None   # the waiting listener's stop event
_cached = None  # the token file's content, read once (only this module writes it)
_lock = threading.Lock()


def _token_path():
    import bpy
    return os.path.join(bpy.utils.user_resource("CONFIG"), "trailprint3d_patreon_login.txt")


def _parse(token):
    """Expiry (seconds) of a well-formed token, else None."""
    m = _TOKEN.match(token or "")
    return int(m.group(1) or m.group(2)) if m else None


def token():
    """The saved token while it is still valid, else None. Read from the file
    once, then from memory: the sidebar asks on every redraw."""
    global _cached
    if _cached is None:
        try:
            with open(_token_path(), encoding="utf-8") as f:
                _cached = f.read().strip()
        except OSError:
            _cached = ""
    value = _cached
    expiry = _parse(value)
    return value if expiry and expiry > time.time() else None


def overture_token():
    """The saved, valid token if it is one for Overture data too, else None."""
    value = token()
    return value if value and value.startswith("a2.") else None


def expires_at():
    """Expiry of the saved, valid token as a Unix time, or None."""
    return _parse(token())


def logged_in():
    return token() is not None


def _save(value):
    global _cached
    path = _token_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(value)
    _cached = value


def logout():
    """Forget the login (the token file)."""
    global status, _cached
    try:
        os.remove(_token_path())
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"TrailPrint3D: could not delete the Patreon login file: {e}")
    _cached = ""
    status = "idle"


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>TrailPrint3D</title>
<style>body{{margin:0;background:#1b1d21;color:#e6e9ee;font:15px/1.6 'Segoe UI',system-ui,sans-serif;
display:grid;place-items:center;min-height:100vh;text-align:center}}</style></head>
<body><p>{text}</p></body></html>"""

_MESSAGES = {
    "ok": "Logged in. You can close this window and go back to Blender.",
    "not_patron": "This Patreon account has no active Premium membership. You can close this window.",
    "error": "The Patreon login did not work. Close this window and try again in Blender.",
}


def _make_handler(nonce, done):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server API
            global status
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if url.path != "/patreon_callback" or query.get("nonce", [""])[0] != nonce:
                self.send_error(404)
                return
            result = query.get("result", ["error"])[0]
            value = query.get("token", [""])[0]
            if result == "ok" and _parse(value):
                try:
                    _save(value)
                except OSError as e:
                    print(f"TrailPrint3D: could not save the Patreon login: {e}")
                    result = "error"
            elif result not in ("not_patron", "error"):
                result = "error"
            status = result
            body = _PAGE.format(text=_MESSAGES[result]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            done.set()

        def log_message(self, format, *args):  # noqa: A002 - http.server API
            pass

    return Handler


def _serve(server, done):
    global status, _server, _done
    deadline = time.time() + LOGIN_TIMEOUT
    server.timeout = 1.0
    try:
        while not done.is_set() and time.time() < deadline:
            server.handle_request()
        if not done.is_set():
            status = "timeout"
    finally:
        server.server_close()
        with _lock:
            if _server is server:
                _server, _done = None, None


def start_login(open_browser=True):
    """Open the Patreon login in the browser and wait (in a thread) for it to
    come back. Returns the login URL. Non-blocking; read `status`."""
    global status, _server, _done
    with _lock:
        if _done is not None:
            # A login is already waiting: stop it, the new one replaces it.
            _done.set()
        nonce = secrets.token_urlsafe(24)
        done = threading.Event()
        server = HTTPServer(("127.0.0.1", 0), _make_handler(nonce, done))
        _server, _done = server, done
    status = "waiting"
    from . import temp
    edition = "premium" if temp.PREMIUMVERSION else "free"  # counted, see server/
    url = f"{SITE}/login?addon={server.server_address[1]}.{nonce}&edition={edition}&overture=1"
    threading.Thread(target=_serve, args=(server, done), daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    return url
