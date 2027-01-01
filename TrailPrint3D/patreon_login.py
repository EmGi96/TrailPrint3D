#  Copyright (C) 2026  EmGi

"""Patreon and Thangs login for installing and updating Premium from Blender.

The Worker in this repo's server/ folder (premium.trailprint3d.com) does
the login: Blender opens /login?addon=<port>.<nonce>&edition=free|premium in
the browser, the visitor logs in on Patreon's own page, the Worker checks
the membership and sends the browser back to a one-shot listener here on
http://127.0.0.1:<port>/patreon_callback with a token. The token holds only
an expiry and a signature (7 days, like the web app's cookie). It is kept in
a file in Blender's config folder, so it survives addon updates, and sent as
"Authorization: Bearer" to /download (updater.py).

Thangs doesn't send the browser back, so its login works without the
listener: Blender gets the sign-in address and a one-time code from
/thangs/start, opens the address, and asks /thangs/check with the code every
few seconds. The token is the same.
"""

import os
import re
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import requests

SITE = "https://premium.trailprint3d.com"
DOWNLOAD_URL = SITE + "/download"
PRIVACY_URL = SITE + "/privacy"
RENEW_URLS = {
    "patreon": "https://www.patreon.com/c/EmGi3D?utm_source=Blender",
    "thangs": "https://thangs.com/designer/EmGi/memberships",
}
# The addon sold once on Thangs, without a membership: Thangs doesn't tell us
# about those buyers, so they get updates from this page instead of a login.
THANGS_MODEL_URL = (
    "https://thangs.com/designer/EmGi/3d-model/"
    "TrailPrint3D%20Premium%20Version%20%7C%20Blender%20Addon-1587024"
)
SERVICE_NAMES = {"patreon": "Patreon", "thangs": "Thangs"}
LOGIN_TIMEOUT = 10 * 60  # seconds a login waits for the browser
THANGS_POLL = 3  # seconds between two questions to /thangs/check

_TOKEN = re.compile(r"^a1\.(\d{1,12})\.[A-Za-z0-9_-]{20,}$")

# --- Login state (read from the UI draw calls) ---
status = "idle"   # idle | waiting | ok | not_patron | error | timeout
service = "patreon"   # the latest login's service: patreon | thangs
_server = None
_done = None   # the waiting login's stop event
_cached = None  # the token file's content, read once (only this module writes it)
_lock = threading.Lock()


def _token_path():
    import bpy
    return os.path.join(bpy.utils.user_resource("CONFIG"), "trailprint3d_patreon_login.txt")


def _parse(token):
    """Expiry (seconds) of a well-formed token, else None."""
    m = _TOKEN.match(token or "")
    return int(m.group(1)) if m else None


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


def expires_at():
    """Expiry of the saved, valid token as a Unix time, or None."""
    return _parse(token())


def logged_in():
    return token() is not None


def membership_inactive():
    """The latest login found no active Premium membership. Only until
    Blender restarts or another login starts."""
    return status == "not_patron" and not logged_in()


def _save(value):
    global _cached
    path = _token_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(value)
    _cached = value


def _accept(value):
    """A login that succeeded: keep it, and turn Premium back on if it was
    logged out. Raises OSError."""
    from . import premium_switch

    _save(value)
    premium_switch.turn_on()


def renew_url():
    """Where to renew the membership the latest login asked about."""
    return RENEW_URLS[service]


def logout():
    """Forget the login (the token file), also one that is still under way."""
    global status, _server, _done, _cached
    with _lock:
        if _done is not None:
            _done.set()
        _server, _done = None, None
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
                    _accept(value)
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


def _edition():
    from . import temp
    return "premium" if temp.PREMIUMVERSION else "free"  # counted, see server/


def _thangs_post(path, edition, **body):
    """The server's answer as a dict; None when it is busy or can't be
    reached right now."""
    try:
        resp = requests.post(f"{SITE}{path}", params={"edition": edition}, json=body, timeout=40)
        if resp.status_code == 429:
            return None
        answer = resp.json()
    except (requests.RequestException, ValueError):
        return None
    return answer if isinstance(answer, dict) else None


def _thangs_worker(done, edition, open_browser):
    global status, _done
    deadline = time.time() + LOGIN_TIMEOUT
    result, value = "error", ""
    start = _thangs_post("/thangs/start", edition) or {}
    url, code = start.get("url"), start.get("code")
    if isinstance(url, str) and url.startswith("https://") and code and not done.is_set():
        if open_browser:
            webbrowser.open(url)
        result = "timeout"
        while time.time() < deadline and not done.wait(THANGS_POLL):
            answer = _thangs_post("/thangs/check", edition, code=code)
            if answer is None or answer.get("result") == "waiting":
                continue
            result, value = answer.get("result"), answer.get("token", "")
            break
    with _lock:
        if _done is not done:
            return  # a newer login replaced this one
        _done = None
        if result == "ok" and _parse(value):
            try:
                _accept(value)
            except OSError as e:
                print(f"TrailPrint3D: could not save the Thangs login: {e}")
                result = "error"
        elif result == "not_member":
            result = "not_patron"
        elif result != "timeout":
            result = "error"
        status = result


def start_thangs_login(open_browser=True):
    """The same for Thangs. Everything that waits for the network runs in the
    thread, so problems show up in `status`."""
    global status, service, _server, _done
    with _lock:
        if _done is not None:
            _done.set()
        done = threading.Event()
        _server, _done = None, done
        status, service = "waiting", "thangs"
    threading.Thread(target=_thangs_worker, args=(done, _edition(), open_browser), daemon=True).start()


def start_login(open_browser=True):
    """Open the Patreon login in the browser and wait (in a thread) for it to
    come back. Returns the login URL. Non-blocking; read `status`."""
    global status, service, _server, _done
    with _lock:
        if _done is not None:
            # A login is already waiting: stop it, the new one replaces it.
            _done.set()
        nonce = secrets.token_urlsafe(24)
        done = threading.Event()
        server = HTTPServer(("127.0.0.1", 0), _make_handler(nonce, done))
        _server, _done = server, done
        status, service = "waiting", "patreon"
    url = f"{SITE}/login?addon={server.server_address[1]}.{nonce}&edition={_edition()}"
    threading.Thread(target=_serve, args=(server, done), daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    return url
