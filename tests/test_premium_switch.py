#  Copyright (C) 2026  EmGi

"""Log out of Premium behind the pages' "✓ Premium" badge (premium_switch.py),
through the real page server. Run with Blender's Python:
    blender -b --python tests/test_premium_switch.py
"""

import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from TrailPrint3D import operators, patreon_login, picker_server, premium_switch, temp, updater

_passed = _failed = 0


def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        _passed += 1
        print(f"PASS  {name}")
    except Exception as e:  # noqa: BLE001 - report every kind of failure
        _failed += 1
        print(f"FAIL  {name}: {e!r}")


def _with_install(test):
    """*test*(premium file, note file) with a Premium install, a saved login
    and a page server of its own; ask() on it is the page's request."""
    def wrapped():
        with tempfile.TemporaryDirectory() as folder:
            premium, note, login = (os.path.join(folder, n) for n in ("pe.py", "off.txt", "login.txt"))
            open(premium, "w").close()
            server = ThreadingHTTPServer(("127.0.0.1", 0), picker_server._Handler)
            server.request_lock = threading.Lock()
            threading.Thread(target=server.serve_forever, daemon=True).start()

            def ask(action=None):
                request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_address[1]}/premium_state",
                    data=json.dumps({"action": action}).encode() if action else None)
                with urllib.request.urlopen(request, timeout=5) as r:
                    return json.loads(r.read())

            try:
                with patch.object(premium_switch, "_PREMIUM_FILE", premium), \
                        patch.object(premium_switch, "_note_path", lambda: note), \
                        patch.object(patreon_login, "_token_path", lambda: login), \
                        patch.object(temp, "PREMIUMVERSION", True):
                    patreon_login._save(f"a1.{int(time.time()) + 3600}.{'x' * 30}")
                    test(ask, premium, note)
            finally:
                server.shutdown()
                server.server_close()
                patreon_login._cached = None
    return wrapped


@_with_install
def test_log_out_and_back_on(ask, premium, note):
    assert ask() == {"running": True, "installed": True, "loggedOut": False}
    assert premium_switch.active()
    state = ask("logout")
    # Until the restart this session keeps Premium.
    assert state == {"running": True, "installed": True, "loggedOut": True, "error": False}
    assert not premium_switch.active()
    assert not patreon_login.logged_in()
    assert os.path.exists(premium)
    assert ask("turn_on")["loggedOut"] is False
    assert premium_switch.active()


@_with_install
def test_new_install_is_active(ask, premium, note):
    ask("logout")
    os.utime(premium, (1, 1))
    assert premium_switch.active()


@_with_install
def test_without_premium_files(ask, premium, note):
    ask("logout")
    os.remove(premium)
    assert not premium_switch.active()
    assert not premium_switch.logged_out()
    assert ask()["installed"] is False


@_with_install
def test_note_not_writable(ask, premium, note):
    os.mkdir(note)
    state = ask("logout")
    assert state["error"] is True and state["loggedOut"] is False
    assert patreon_login.logged_in()


@_with_install
def test_free_update_keeps_premium_files(ask, premium, note):
    ask("logout")
    reports = []

    class Operator:
        def report(self, kind, text):
            reports.append(text)

    with patch.object(temp, "PREMIUMVERSION", False), \
            patch.object(updater, "download_and_install", side_effect=AssertionError("downloaded")), \
            patch.object(updater, "status", "update_available"), patch.object(updater, "error_message", ""):
        assert operators.TP3D_OT_install_update.execute(Operator(), None) == {"CANCELLED"}
        assert updater.status == "error" and "Turn Premium back on" in reports[0]


if __name__ == "__main__":
    _run("log out, and turned back on", test_log_out_and_back_on)
    _run("a new install is active right away", test_new_install_is_active)
    _run("no Premium files: nothing to log out of", test_without_premium_files)
    _run("note can't be written: still logged in", test_note_not_writable)
    _run("free update doesn't delete the Premium files", test_free_update_keeps_premium_files)
    print(f"{_passed} passed, {_failed} failed")
    if _failed:
        sys.exit(1)
