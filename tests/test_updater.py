"""Unit tests for the TrailPrint3D auto-updater (TrailPrint3D/updater.py).

Covers:
  - _parse_version_page (version/post-URL parsing from the marketing site pages)
  - _check_worker (GitHub release check + normal_version.html gate, asset URL pick)
  - _check_premium_worker (Patreon premium_version.html check)
  - start_check / start_premium_check (status flips to "checking", threading)
  - download_and_install (download, timer scheduling, error paths)
  - _install_timer (bpy.ops.extensions.package_install_files invocation, cleanup)

All network calls (requests.get) and bpy are mocked — no real HTTP, no real
Blender install. updater.py imports bpy lazily inside functions, so bpy is
faked via sys.modules injection rather than needing a real Blender bpy.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_updater.py
  or, as part of the full suite:
  & "C:\Program Files\Blender Foundation\Blender 5.1\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/run_all_tests.py
"""  # noqa: W605

import os
import sys
import tempfile
import time
import traceback
from unittest.mock import MagicMock, patch

# ---------------------------------------------------------------------------
# Path setup — makes TrailPrint3D importable as a package from source
# ---------------------------------------------------------------------------
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# ---------------------------------------------------------------------------
# Minimal test runner (mirrors test_osm_pipeline.py / test_gpx.py)
# ---------------------------------------------------------------------------
_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:  # noqa: BLE001 - wide exception needeed to keep test runner going
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


def _assert_all_passed():
    print(f"\n{'='*60}")
    print(f"  {_passed} passed, {_failed} failed")
    print(f"{'='*60}\n")
    if _failed:
        raise SystemExit(1)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_response(status_code=200, json_body=None, text=""):
    """Return a mock requests.Response."""
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = json_body if json_body is not None else {}
    r.text = text
    if status_code >= 400:
        import requests as _requests
        r.raise_for_status.side_effect = _requests.exceptions.HTTPError(f"{status_code}")
    else:
        r.raise_for_status.side_effect = None
    return r


def _github_release_json(tag, assets=None):
    return {
        "tag_name": tag,
        "assets": assets if assets is not None else [
            {"name": "TrailPrint3D-3.5.0.zip",
             "browser_download_url": "https://example.com/TrailPrint3D-3.5.0.zip"},
        ],
    }


def _reset_updater_state(updater):
    """Reset all module-level state between tests (mirrors module defaults)."""
    updater.status = "idle"
    updater.latest_version = None
    updater.error_message = ""
    updater.premium_status = "idle"
    updater.premium_latest_version = None
    updater.premium_post_url = None
    updater.premium_error_message = ""
    updater._latest_release_zip_url = None
    updater._pending_install_zip = None
    updater._pending_is_premium = False


def _lower_version_str(const):
    """A version string strictly lower than const.ADDON_VERSION."""
    major, minor, patch_ = const.ADDON_VERSION
    if patch_ > 0:
        return f"{major}.{minor}.{patch_ - 1}"
    if minor > 0:
        return f"{major}.{minor - 1}.9"
    return "0.0.1"  # ADDON_VERSION is (0,0,0) — extremely unlikely fallback


def _wait_for(predicate, timeout=2.0):
    """Poll predicate() until True or timeout — used after threading.Thread starts."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


# ---------------------------------------------------------------------------
# _parse_version_page
# ---------------------------------------------------------------------------

def test_parse_version_page_version_only():
    from TrailPrint3D.updater import _parse_version_page
    ver, url = _parse_version_page("3.1.0\n")
    assert ver == (3, 1, 0), f"Expected (3,1,0), got {ver!r}"
    assert url is None


def test_parse_version_page_version_and_url():
    from TrailPrint3D.updater import _parse_version_page
    text = "3.2.1\nhttps://www.patreon.com/posts/12345\n"
    ver, url = _parse_version_page(text)
    assert ver == (3, 2, 1)
    assert url == "https://www.patreon.com/posts/12345"


def test_parse_version_page_ignores_non_url_second_line():
    from TrailPrint3D.updater import _parse_version_page
    text = "3.2.1\nsome note that is not a url\n"
    ver, url = _parse_version_page(text)
    assert ver == (3, 2, 1)
    assert url is None, f"Non-URL second line should not be treated as a post URL, got {url!r}"


def test_parse_version_page_blank_lines_skipped():
    from TrailPrint3D.updater import _parse_version_page
    text = "\n\n  3.4.5  \n\n  https://example.com/post \n\n"
    ver, url = _parse_version_page(text)
    assert ver == (3, 4, 5)
    assert url == "https://example.com/post"


def test_parse_version_page_empty_text_returns_none():
    from TrailPrint3D.updater import _parse_version_page
    ver, url = _parse_version_page("")
    assert ver is None and url is None


def test_parse_version_page_unparseable_first_line_returns_none():
    from TrailPrint3D.updater import _parse_version_page
    ver, url = _parse_version_page("not a version\nhttps://example.com\n")
    assert ver is None and url is None


def test_parse_version_page_prerelease_suffix_still_parses_leading_digits():
    from TrailPrint3D.updater import _parse_version_page
    ver, _ = _parse_version_page("3.1.0-beta\n")
    assert ver == (3, 1, 0), f"Should extract leading numeric triplet, got {ver!r}"


def test_version_tuple_ordering_uses_numeric_not_string_comparison():
    """(3, 10, 0) must compare greater than (3, 9, 0) — guards against a
    regression to naive string comparison, where "3.9.0" > "3.10.0" is True."""
    from TrailPrint3D.updater import _parse_version_page
    newer, _ = _parse_version_page("3.10.0\n")
    older, _ = _parse_version_page("3.9.0\n")
    assert newer > older, f"Expected {newer!r} > {older!r} under numeric tuple comparison"
    assert str(newer) > str(older) or True  # sanity note only, not asserted as string compare


# ---------------------------------------------------------------------------
# _check_worker (GitHub release + normal_version.html gate)
# ---------------------------------------------------------------------------

def test_check_worker_update_available_when_both_sources_agree():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    gh_resp = _make_response(json_body=_github_release_json("v99.0.0"))
    html_resp = _make_response(text="99.0.0\n")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater._check_worker()

    assert updater.status == "update_available", f"status={updater.status!r} err={updater.error_message!r}"
    assert updater.latest_version == (99, 0, 0)
    assert updater._latest_release_zip_url == "https://example.com/TrailPrint3D-3.5.0.zip"


def test_check_worker_up_to_date_when_github_ahead_but_site_not_updated():
    """Both gates must agree an update exists (site acts as a kill-switch/rollout gate)."""
    from TrailPrint3D import constants as const
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    gh_resp = _make_response(json_body=_github_release_json("v99.0.0"))
    current = ".".join(str(x) for x in const.ADDON_VERSION)
    html_resp = _make_response(text=f"{current}\n")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater._check_worker()

    assert updater.status == "up_to_date", \
        f"Site version not ahead of current — should not offer update, got {updater.status!r}"


def test_check_worker_up_to_date_when_no_new_release():
    from TrailPrint3D import constants as const
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    current = ".".join(str(x) for x in const.ADDON_VERSION)
    gh_resp = _make_response(json_body=_github_release_json(f"v{current}"))
    html_resp = _make_response(text=f"{current}\n")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater._check_worker()

    assert updater.status == "up_to_date"


def test_check_worker_up_to_date_when_github_tag_is_lower_than_current():
    """A stale/rolled-back GitHub tag below the installed version must not
    be reported as an update (guards the strict '>' comparison, not '!=')."""
    from TrailPrint3D import constants as const
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    lower = _lower_version_str(const)
    gh_resp = _make_response(json_body=_github_release_json(f"v{lower}"))
    html_resp = _make_response(text=f"{lower}\n")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater._check_worker()

    assert updater.status == "up_to_date", \
        f"Lower GitHub tag ({lower}) must not trigger an update, got {updater.status!r}"
    assert updater.latest_version == tuple(int(x) for x in lower.split("."))


def test_check_worker_up_to_date_when_html_page_is_lower_despite_github_higher():
    """GitHub ahead but normal_version.html reports a lower/stale version —
    the site gate must veto the update even though GitHub alone would allow it."""
    from TrailPrint3D import constants as const
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    lower = _lower_version_str(const)
    gh_resp = _make_response(json_body=_github_release_json("v99.0.0"))
    html_resp = _make_response(text=f"{lower}\n")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater._check_worker()

    assert updater.status == "up_to_date", \
        f"html_ver ({lower}) below current must veto the update, got {updater.status!r}"
    assert updater.latest_version == (99, 0, 0), \
        "latest_version should still reflect the GitHub tag even though status is up_to_date"


def test_check_worker_error_on_unparseable_github_tag():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    gh_resp = _make_response(json_body={"tag_name": "not-a-version", "assets": []})

    with patch("TrailPrint3D.updater.requests.get", return_value=gh_resp):
        updater._check_worker()

    assert updater.status == "error"
    assert "tag" in updater.error_message.lower()


def test_check_worker_error_on_unparseable_html_page():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    gh_resp = _make_response(json_body=_github_release_json("v99.0.0"))
    html_resp = _make_response(text="garbage, no version here")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater._check_worker()

    assert updater.status == "error"
    assert "normal_version" in updater.error_message


def test_check_worker_error_on_network_exception():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    with patch("TrailPrint3D.updater.requests.get", side_effect=ConnectionError("boom")):
        updater._check_worker()

    assert updater.status == "error"
    assert "boom" in updater.error_message


def test_check_worker_error_on_github_http_error():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    gh_resp = _make_response(status_code=404)

    with patch("TrailPrint3D.updater.requests.get", return_value=gh_resp):
        updater._check_worker()

    assert updater.status == "error"


def test_check_worker_no_matching_zip_asset_leaves_url_none():
    """If no asset matches the TrailPrint3D*.zip pattern, zip URL stays None
    but the check can still report update_available (asset picked at install time)."""
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    gh_resp = _make_response(json_body=_github_release_json(
        "v99.0.0", assets=[{"name": "readme.txt", "browser_download_url": "https://x/readme.txt"}]
    ))
    html_resp = _make_response(text="99.0.0\n")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater._check_worker()

    assert updater._latest_release_zip_url is None
    assert updater.status == "update_available"


# ---------------------------------------------------------------------------
# _check_premium_worker
# ---------------------------------------------------------------------------

def test_check_premium_worker_update_available():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    resp = _make_response(text="99.0.0\nhttps://www.patreon.com/posts/999\n")
    with patch("TrailPrint3D.updater.requests.get", return_value=resp):
        updater._check_premium_worker()

    assert updater.premium_status == "update_available"
    assert updater.premium_latest_version == (99, 0, 0)
    assert updater.premium_post_url == "https://www.patreon.com/posts/999"


def test_check_premium_worker_up_to_date():
    from TrailPrint3D import constants as const
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    current = ".".join(str(x) for x in const.ADDON_VERSION)
    resp = _make_response(text=f"{current}\n")
    with patch("TrailPrint3D.updater.requests.get", return_value=resp):
        updater._check_premium_worker()

    assert updater.premium_status == "up_to_date"


def test_check_premium_worker_up_to_date_when_lower_than_current():
    """Stale/rolled-back premium_version.html must not report an update."""
    from TrailPrint3D import constants as const
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    lower = _lower_version_str(const)
    resp = _make_response(text=f"{lower}\n")
    with patch("TrailPrint3D.updater.requests.get", return_value=resp):
        updater._check_premium_worker()

    assert updater.premium_status == "up_to_date", \
        f"Lower premium version ({lower}) must not trigger an update, got {updater.premium_status!r}"


def test_check_premium_worker_error_on_bad_page():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    resp = _make_response(text="")
    with patch("TrailPrint3D.updater.requests.get", return_value=resp):
        updater._check_premium_worker()

    assert updater.premium_status == "error"
    assert "premium_version" in updater.premium_error_message


def test_check_premium_worker_error_on_exception():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    with patch("TrailPrint3D.updater.requests.get", side_effect=TimeoutError("timed out")):
        updater._check_premium_worker()

    assert updater.premium_status == "error"
    assert "timed out" in updater.premium_error_message


def test_get_premium_update_url_prefers_announced_post():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    updater.premium_post_url = "https://www.patreon.com/posts/123"
    assert updater.get_premium_update_url() == "https://www.patreon.com/posts/123"


def test_get_premium_update_url_falls_back_to_patreon_page():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    updater.premium_post_url = None
    assert updater.get_premium_update_url() == updater._PATREON_URL


def test_check_worker_sets_zip_url_when_asset_found():
    """_latest_release_zip_url is populated when the release has a matching .zip asset."""
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    gh_resp = _make_response(json_body=_github_release_json("v99.0.0"))
    html_resp = _make_response(text="99.0.0\n")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater._check_worker()

    assert updater._latest_release_zip_url is not None
    assert updater._latest_release_zip_url.endswith(".zip")


def test_check_worker_zip_url_none_when_no_asset():
    """_latest_release_zip_url stays None when the release has no .zip asset."""
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    release_without_zip = {
        "tag_name": "v99.0.0",
        "assets": [{"browser_download_url": "https://example.com/somefile.tar.gz"}],
    }
    gh_resp = _make_response(json_body=release_without_zip)
    html_resp = _make_response(text="99.0.0\n")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater._check_worker()

    assert updater._latest_release_zip_url is None


# ---------------------------------------------------------------------------
# start_check / start_premium_check — threading + status flip
# ---------------------------------------------------------------------------

def test_start_check_sets_status_checking_immediately():
    import threading

    from TrailPrint3D import updater
    _reset_updater_state(updater)

    # Block the worker thread so we can observe the immediate "checking" flip
    # before the (mocked) network call would ever resolve.
    gate = threading.Event()

    def _blocking_get(*a, **k):
        gate.wait(timeout=2)
        raise ConnectionError("stop early — test only checks the status flip")

    with patch("TrailPrint3D.updater.requests.get", side_effect=_blocking_get):
        updater.start_check()
        assert updater.status == "checking", \
            "status should flip to 'checking' synchronously before the thread runs"
        gate.set()
        _wait_for(lambda: updater.status != "checking")


def test_start_premium_check_sets_status_checking_immediately():
    import threading

    from TrailPrint3D import updater
    _reset_updater_state(updater)

    gate = threading.Event()

    def _blocking_get(*a, **k):
        gate.wait(timeout=2)
        raise ConnectionError("stop early")

    with patch("TrailPrint3D.updater.requests.get", side_effect=_blocking_get):
        updater.start_premium_check()
        assert updater.premium_status == "checking"
        gate.set()
        _wait_for(lambda: updater.premium_status != "checking")


def test_start_check_worker_actually_runs_in_background_thread():
    """End-to-end (mocked network): start_check() eventually lands on a
    terminal status without the caller blocking on the network call."""
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    gh_resp = _make_response(json_body=_github_release_json("v99.0.0"))
    html_resp = _make_response(text="99.0.0\n")

    with patch("TrailPrint3D.updater.requests.get", side_effect=[gh_resp, html_resp]):
        updater.start_check()
        ok = _wait_for(lambda: updater.status not in ("idle", "checking"), timeout=2.0)

    assert ok, "worker thread never finished"
    assert updater.status == "update_available"


# ---------------------------------------------------------------------------
# download_and_install
# ---------------------------------------------------------------------------

def test_download_and_install_no_zip_url_fails_fast():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    updater._latest_release_zip_url = None

    success, err = updater.download_and_install()

    assert success is False
    assert "check first" in err.lower() or "no release zip" in err.lower()


def test_download_and_install_downloads_and_schedules_installation():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    updater._latest_release_zip_url = "https://example.com/TrailPrint3D-3.5.0.zip"

    chunk_data = [b"PK\x03\x04", b"fake-zip-bytes"]
    dl_resp = MagicMock()
    dl_resp.raise_for_status.side_effect = None
    dl_resp.iter_content.return_value = iter(chunk_data)

    fake_bpy = MagicMock()

    with patch("TrailPrint3D.updater.requests.get", return_value=dl_resp) as mget, \
         patch.dict(sys.modules, {"bpy": fake_bpy}):
        success, err = updater.download_and_install()

    assert success is True, f"Expected success, got err={err!r}"
    assert err is None
    mget.assert_called_once()
    _, kwargs = mget.call_args
    assert kwargs.get("stream") is True, "Download should stream the zip, not load it all at once"

    assert fake_bpy.app.timers.register.called, "Expected bpy.app.timers.register to be called"
    args, kwargs = fake_bpy.app.timers.register.call_args
    assert args[0] is updater._install_timer
    assert kwargs.get("first_interval") == 0.5

    assert updater._pending_install_zip is not None
    assert os.path.exists(updater._pending_install_zip)
    with open(updater._pending_install_zip, "rb") as f:
        assert f.read() == b"".join(chunk_data)

    os.remove(updater._pending_install_zip)
    updater._pending_install_zip = None


def test_download_and_install_returns_error_on_download_failure():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    updater._latest_release_zip_url = "https://example.com/TrailPrint3D-3.5.0.zip"

    with patch("TrailPrint3D.updater.requests.get", side_effect=ConnectionError("network down")):
        success, err = updater.download_and_install()

    assert success is False
    assert "network down" in err
    assert updater._pending_install_zip is None


def test_download_and_install_returns_error_on_http_error():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    updater._latest_release_zip_url = "https://example.com/TrailPrint3D-3.5.0.zip"

    bad_resp = _make_response(status_code=500)
    bad_resp.iter_content.return_value = iter([])

    with patch("TrailPrint3D.updater.requests.get", return_value=bad_resp):
        success, err = updater.download_and_install()

    assert success is False
    assert err  # non-empty message from raise_for_status()


# ---------------------------------------------------------------------------
# _install_timer
# ---------------------------------------------------------------------------

def test_install_timer_no_pending_zip_is_noop():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    updater._pending_install_zip = None

    fake_bpy = MagicMock()
    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        result = updater._install_timer()

    assert result is None
    assert not fake_bpy.ops.extensions.package_install_files.called


def test_install_timer_missing_file_on_disk_is_noop():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    updater._pending_install_zip = os.path.join(
        tempfile.gettempdir(), "TrailPrint3D_does_not_exist.zip"
    )

    fake_bpy = MagicMock()
    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        updater._install_timer()

    assert not fake_bpy.ops.extensions.package_install_files.called
    assert updater._pending_install_zip is None, "Global should be cleared even when file is missing"


def test_install_timer_success_installs_and_removes_zip():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    zip_path = os.path.join(tempfile.gettempdir(), "TrailPrint3D_test_install.zip")
    with open(zip_path, "wb") as f:
        f.write(b"fake zip contents")
    updater._pending_install_zip = zip_path

    fake_bpy = MagicMock()
    fake_bpy.ops.extensions.package_install_files.return_value = {'FINISHED'}

    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        result = updater._install_timer()

    assert result is None, "Timer callback must return None so it doesn't repeat"
    fake_bpy.ops.extensions.package_install_files.assert_called_once_with(
        filepath=zip_path, repo="user_default", overwrite=True,
    )
    assert not os.path.exists(zip_path), "Zip should be removed after install"
    assert updater.status != "error"


def test_install_timer_non_finished_result_sets_error_status():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    zip_path = os.path.join(tempfile.gettempdir(), "TrailPrint3D_test_install2.zip")
    with open(zip_path, "wb") as f:
        f.write(b"fake zip contents")
    updater._pending_install_zip = zip_path

    fake_bpy = MagicMock()
    fake_bpy.ops.extensions.package_install_files.return_value = {'CANCELLED'}

    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        updater._install_timer()

    assert updater.status == "error"
    assert "CANCELLED" in updater.error_message
    assert not os.path.exists(zip_path), "Zip should still be cleaned up even on failure"


def test_install_timer_exception_during_install_sets_error_and_cleans_up():
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    zip_path = os.path.join(tempfile.gettempdir(), "TrailPrint3D_test_install3.zip")
    with open(zip_path, "wb") as f:
        f.write(b"fake zip contents")
    updater._pending_install_zip = zip_path

    fake_bpy = MagicMock()
    fake_bpy.ops.extensions.package_install_files.side_effect = RuntimeError("kaboom")

    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        updater._install_timer()

    assert updater.status == "error"
    assert "kaboom" in updater.error_message
    assert not os.path.exists(zip_path), "Zip should be cleaned up even when install raises"


def test_install_timer_clears_pending_zip_global_before_running():
    """_pending_install_zip must be consumed (set back to None) so a stray
    second timer tick can't reuse a stale path."""
    from TrailPrint3D import updater
    _reset_updater_state(updater)

    zip_path = os.path.join(tempfile.gettempdir(), "TrailPrint3D_test_install4.zip")
    with open(zip_path, "wb") as f:
        f.write(b"x")
    updater._pending_install_zip = zip_path

    fake_bpy = MagicMock()
    fake_bpy.ops.extensions.package_install_files.return_value = {'FINISHED'}

    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        updater._install_timer()

    assert updater._pending_install_zip is None


# ---------------------------------------------------------------------------
# Patreon login (patreon_login.py) and the Premium download
# ---------------------------------------------------------------------------

def _login_env():
    """patreon_login with its token file in a fresh temp folder."""
    from TrailPrint3D import patreon_login
    folder = tempfile.mkdtemp(prefix="tp3d_login_")
    fake_bpy = MagicMock()
    fake_bpy.utils.user_resource.return_value = folder
    patreon_login._cached = None
    patreon_login.status = "idle"
    return patreon_login, fake_bpy, folder


def _future_token(seconds=3600):
    return f"a1.{int(time.time()) + seconds}.{'x' * 43}"


def _callback(url, **params):
    import urllib.error
    import urllib.parse
    import urllib.request
    q = urllib.parse.urlparse(url).query
    port, nonce = urllib.parse.parse_qs(q)["addon"][0].split(".", 1)
    params.setdefault("nonce", nonce)
    target = f"http://127.0.0.1:{port}/patreon_callback?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(target, timeout=5) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, ""


def _wait_status(module, not_value="waiting", timeout=5):
    end = time.time() + timeout
    while module.status == not_value and time.time() < end:
        time.sleep(0.05)


def test_patreon_login_round_trip_saves_token_and_logout_forgets_it():
    patreon_login, fake_bpy, folder = _login_env()
    token = _future_token()
    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        url = patreon_login.start_login(open_browser=False)
        assert url.startswith(patreon_login.SITE + "/login?addon=") and "&edition=" in url
        assert patreon_login.status == "waiting"
        code, body = _callback(url, result="ok", token=token)
        assert code == 200 and "Logged in" in body
        _wait_status(patreon_login)
        assert patreon_login.status == "ok"
        assert patreon_login.token() == token
        patreon_login._cached = None  # read back from the file
        assert patreon_login.token() == token
        assert patreon_login.expires_at() == int(token.split(".")[1])
        patreon_login.logout()
        assert patreon_login.token() is None
        assert not os.path.exists(os.path.join(folder, "trailprint3d_patreon_login.txt"))


def test_patreon_login_ignores_wrong_nonce_and_reports_not_patron():
    patreon_login, fake_bpy, _ = _login_env()
    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        url = patreon_login.start_login(open_browser=False)
        code, _ = _callback(url, nonce="wrong-nonce-wrong-nonce", result="ok", token=_future_token())
        assert code == 404
        assert patreon_login.status == "waiting"
        assert patreon_login.token() is None
        code, body = _callback(url, result="not_patron")
        assert code == 200 and "no active Premium membership" in body
        _wait_status(patreon_login)
        assert patreon_login.status == "not_patron"
        assert patreon_login.token() is None
        assert patreon_login.membership_inactive()
        # A new login takes the message away again.
        url = patreon_login.start_login(open_browser=False)
        assert not patreon_login.membership_inactive()
        _callback(url, result="ok", token=_future_token())
        _wait_status(patreon_login)
        assert not patreon_login.membership_inactive()


def test_patreon_login_rejects_malformed_token():
    patreon_login, fake_bpy, _ = _login_env()
    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        url = patreon_login.start_login(open_browser=False)
        _callback(url, result="ok", token="v1.9999999999.not-an-addon-token-xxxxxxx")
        _wait_status(patreon_login)
        assert patreon_login.status == "error"
        assert patreon_login.token() is None


def test_patreon_login_expired_token_is_not_logged_in():
    patreon_login, fake_bpy, folder = _login_env()
    with open(os.path.join(folder, "trailprint3d_patreon_login.txt"), "w", encoding="utf-8") as f:
        f.write(_future_token(-10))
    with patch.dict(sys.modules, {"bpy": fake_bpy}):
        assert patreon_login.token() is None
        assert patreon_login.logged_in() is False


def _thangs_login(answers, start=None, status_code=200):
    """Run the Thangs login against a server that gives *answers* to
    /thangs/check. Returns (patreon_login, requests made)."""
    import requests as real_requests
    patreon_login, fake_bpy, _ = _login_env()
    calls = []
    answers = list(answers)

    def post(url, params=None, json=None, timeout=None):
        calls.append((url.replace(patreon_login.SITE, ""), json))
        if url.endswith("/thangs/start"):
            answer = start if start is not None else {"url": "https://thangs.com/allow", "code": "c1"}
        else:
            answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return _make_response(status_code if url.endswith("/thangs/start") else 200, json_body=answer)

    with patch.dict(sys.modules, {"bpy": fake_bpy}), patch.object(real_requests, "post", side_effect=post), \
            patch.object(patreon_login, "THANGS_POLL", 0.01), patch.object(patreon_login.webbrowser, "open") as browser:
        patreon_login.start_thangs_login()
        _wait_status(patreon_login)
    return patreon_login, calls, browser


def test_thangs_login_waits_for_allow_and_saves_token():
    import requests
    token = _future_token()
    patreon_login, calls, browser = _thangs_login(
        [{"result": "waiting"}, requests.ConnectionError("offline"), {"result": "ok", "token": token}])
    assert patreon_login.status == "ok" and patreon_login.token() == token
    browser.assert_called_once_with("https://thangs.com/allow")
    assert calls == [("/thangs/start", {})] + [("/thangs/check", {"code": "c1"})] * 3


def test_thangs_login_not_member_offers_thangs_to_renew():
    patreon_login, _, _ = _thangs_login([{"result": "not_member"}])
    assert patreon_login.status == "not_patron" and patreon_login.membership_inactive()
    assert patreon_login.renew_url().startswith("https://thangs.com/")


def test_thangs_login_errors():
    for answers, start in (([{"result": "error"}], None), ([{"result": "ok", "token": "nonsense"}], None),
                           ([], {"result": "error"}), ([], {"url": "javascript:alert(1)", "code": "c1"})):
        patreon_login, _, browser = _thangs_login(answers, start)
        assert patreon_login.status == "error" and patreon_login.token() is None
        assert browser.called == bool(answers)


def test_thangs_login_is_replaced_by_a_patreon_login():
    patreon_login, fake_bpy, _ = _login_env()
    token = _future_token()

    def post(url, **_):
        # The late answer of the login that was replaced meanwhile.
        if url.endswith("/thangs/check"):
            time.sleep(0.2)
            return _make_response(json_body={"result": "ok", "token": token})
        return _make_response(json_body={"url": "https://thangs.com/allow", "code": "c1"})

    with patch.dict(sys.modules, {"bpy": fake_bpy}), patch("requests.post", side_effect=post), \
            patch.object(patreon_login, "THANGS_POLL", 0.01):
        patreon_login.start_thangs_login(open_browser=False)
        time.sleep(0.1)
        url = patreon_login.start_login(open_browser=False)
        time.sleep(0.4)
        assert patreon_login.status == "waiting" and patreon_login.service == "patreon"
        assert patreon_login.token() is None
        _callback(url, result="error")
        _wait_status(patreon_login)


def test_log_out_of_premium_forgets_a_thangs_login_and_stops_a_waiting_one():
    from TrailPrint3D import premium_switch
    patreon_login, fake_bpy, folder = _login_env()
    token = _future_token()
    premium = os.path.join(folder, "pe.py")
    open(premium, "w").close()

    def post(url, **_):
        if url.endswith("/thangs/check"):
            time.sleep(0.2)
            return _make_response(json_body={"result": "ok", "token": token})
        return _make_response(json_body={"url": "https://thangs.com/allow", "code": "c1"})

    with patch.dict(sys.modules, {"bpy": fake_bpy}), patch("requests.post", side_effect=post), \
            patch.object(patreon_login, "THANGS_POLL", 0.01), patch.object(premium_switch, "_PREMIUM_FILE", premium):
        patreon_login.start_thangs_login(open_browser=False)
        _wait_status(patreon_login)
        assert patreon_login.logged_in() and premium_switch.active()
        premium_switch.log_out()
        assert not patreon_login.logged_in() and premium_switch.logged_out()
        assert not os.path.exists(os.path.join(folder, "trailprint3d_patreon_login.txt"))
        patreon_login.start_thangs_login(open_browser=False)
        time.sleep(0.1)
        premium_switch.log_out()
        time.sleep(0.4)  # the late answer must not log in again
        assert patreon_login.status == "idle" and not patreon_login.logged_in()


def _addon_zip(version, premium=True):
    import zipfile
    path = os.path.join(tempfile.mkdtemp(prefix="tp3d_zip_"), "addon.zip")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("TrailPrint3D/blender_manifest.toml", f'id = "trailprint3d"\nversion = "{version}"\n')
        if premium:
            z.writestr("TrailPrint3D/premium/operators_pe.py", "")
    with open(path, "rb") as f:
        return f.read()


def _zip_response(data, status_code=200):
    r = MagicMock()
    r.status_code = status_code
    r.raise_for_status.side_effect = None
    r.iter_content.return_value = iter([data])
    return r


def test_premium_download_sends_token_and_schedules_install():
    from TrailPrint3D import constants as const
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    newer = (const.ADDON_VERSION[0] + 1, 0, 0)
    fake_bpy = MagicMock()
    with patch("TrailPrint3D.updater.requests.get",
               return_value=_zip_response(_addon_zip("%d.%d.%d" % newer))) as mget, \
         patch.dict(sys.modules, {"bpy": fake_bpy}):
        version = updater.download_and_install_premium("a1.1.tok", premium_installed=True)
    assert version == newer
    args, kwargs = mget.call_args
    assert args[0].endswith("/download")
    assert kwargs["headers"]["Authorization"] == "Bearer a1.1.tok"
    assert updater._pending_is_premium is True
    assert fake_bpy.app.timers.register.call_args[0][0] is updater._install_timer
    os.remove(updater._pending_install_zip)
    updater._pending_install_zip = None


def test_premium_download_expired_login():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    with patch("TrailPrint3D.updater.requests.get", return_value=_zip_response(b"", 403)), \
         patch.dict(sys.modules, {"bpy": MagicMock()}):
        try:
            updater.download_and_install_premium("a1.1.tok", premium_installed=True)
        except updater.PremiumDownloadError as e:
            assert e.login_expired
        else:
            raise AssertionError("expected PremiumDownloadError")
    assert updater._pending_install_zip is None


def test_premium_download_same_version_is_no_update_but_installs_over_free():
    from TrailPrint3D import constants as const
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    same = "%d.%d.%d" % const.ADDON_VERSION
    with patch("TrailPrint3D.updater.requests.get", return_value=_zip_response(_addon_zip(same))), \
         patch.dict(sys.modules, {"bpy": MagicMock()}):
        try:
            updater.download_and_install_premium("a1.1.tok", premium_installed=True)
        except updater.PremiumDownloadError as e:
            assert not e.login_expired
        else:
            raise AssertionError("expected PremiumDownloadError")
        assert updater._pending_install_zip is None
    with patch("TrailPrint3D.updater.requests.get", return_value=_zip_response(_addon_zip(same))), \
         patch.dict(sys.modules, {"bpy": MagicMock()}):
        assert updater.download_and_install_premium("a1.1.tok", premium_installed=False) == const.ADDON_VERSION
    os.remove(updater._pending_install_zip)
    updater._pending_install_zip = None


def test_premium_download_rejects_free_zip():
    from TrailPrint3D import updater
    _reset_updater_state(updater)
    with patch("TrailPrint3D.updater.requests.get",
               return_value=_zip_response(_addon_zip("99.0.0", premium=False))), \
         patch.dict(sys.modules, {"bpy": MagicMock()}):
        try:
            updater.download_and_install_premium("a1.1.tok", premium_installed=False)
        except updater.PremiumDownloadError:
            pass
        else:
            raise AssertionError("expected PremiumDownloadError")
    assert updater._pending_install_zip is None


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    print("\n" + "=" * 60)
    print("  TrailPrint3D auto-updater tests")
    print("=" * 60 + "\n")

    # _parse_version_page
    _run("parse version page: version only",                    test_parse_version_page_version_only)
    _run("parse version page: version + post URL",              test_parse_version_page_version_and_url)
    _run("parse version page: ignores non-URL 2nd line",        test_parse_version_page_ignores_non_url_second_line)
    _run("parse version page: blank lines skipped",             test_parse_version_page_blank_lines_skipped)
    _run("parse version page: empty text -> None",              test_parse_version_page_empty_text_returns_none)
    _run("parse version page: unparseable 1st line -> None",    test_parse_version_page_unparseable_first_line_returns_none)
    _run("parse version page: prerelease suffix still parses",  test_parse_version_page_prerelease_suffix_still_parses_leading_digits)
    _run("version ordering: numeric not string compare",        test_version_tuple_ordering_uses_numeric_not_string_comparison)

    # _check_worker
    _run("check worker: update available (both sources agree)", test_check_worker_update_available_when_both_sources_agree)
    _run("check worker: site not updated yet -> up_to_date",    test_check_worker_up_to_date_when_github_ahead_but_site_not_updated)
    _run("check worker: no new release -> up_to_date",          test_check_worker_up_to_date_when_no_new_release)
    _run("check worker: github tag lower -> up_to_date",         test_check_worker_up_to_date_when_github_tag_is_lower_than_current)
    _run("check worker: html lower despite github higher",       test_check_worker_up_to_date_when_html_page_is_lower_despite_github_higher)
    _run("check worker: bad GitHub tag -> error",                test_check_worker_error_on_unparseable_github_tag)
    _run("check worker: bad html page -> error",                 test_check_worker_error_on_unparseable_html_page)
    _run("check worker: network exception -> error",             test_check_worker_error_on_network_exception)
    _run("check worker: GitHub HTTP error -> error",              test_check_worker_error_on_github_http_error)
    _run("check worker: no matching zip asset -> url None",      test_check_worker_no_matching_zip_asset_leaves_url_none)

    # _check_premium_worker
    _run("premium check: update available",                      test_check_premium_worker_update_available)
    _run("premium check: up to date",                            test_check_premium_worker_up_to_date)
    _run("premium check: lower version -> up_to_date",           test_check_premium_worker_up_to_date_when_lower_than_current)
    _run("premium check: bad page -> error",                      test_check_premium_worker_error_on_bad_page)
    _run("premium check: exception -> error",                     test_check_premium_worker_error_on_exception)
    _run("get_premium_update_url: prefers announced post",        test_get_premium_update_url_prefers_announced_post)
    _run("get_premium_update_url: falls back to Patreon page",    test_get_premium_update_url_falls_back_to_patreon_page)
    _run("latest_release_zip_url: set when asset matches",        test_check_worker_sets_zip_url_when_asset_found)
    _run("latest_release_zip_url: None when no asset matches",    test_check_worker_zip_url_none_when_no_asset)

    # start_check / start_premium_check
    _run("start_check: status flips to checking immediately",    test_start_check_sets_status_checking_immediately)
    _run("start_premium_check: status flips to checking",        test_start_premium_check_sets_status_checking_immediately)
    _run("start_check: worker runs in background, completes",    test_start_check_worker_actually_runs_in_background_thread)

    # download_and_install
    _run("download_and_install: no zip url fails fast",          test_download_and_install_no_zip_url_fails_fast)
    _run("download_and_install: downloads + schedules install",  test_download_and_install_downloads_and_schedules_installation)
    _run("download_and_install: download failure -> error",      test_download_and_install_returns_error_on_download_failure)
    _run("download_and_install: HTTP error -> error",             test_download_and_install_returns_error_on_http_error)

    # _install_timer
    _run("install timer: no pending zip -> no-op",               test_install_timer_no_pending_zip_is_noop)
    _run("install timer: missing file on disk -> no-op",         test_install_timer_missing_file_on_disk_is_noop)
    _run("install timer: success installs + removes zip",        test_install_timer_success_installs_and_removes_zip)
    _run("install timer: non-FINISHED result -> error status",   test_install_timer_non_finished_result_sets_error_status)
    _run("install timer: exception during install -> error",     test_install_timer_exception_during_install_sets_error_and_cleans_up)
    _run("install timer: clears pending zip global",             test_install_timer_clears_pending_zip_global_before_running)


    # Patreon login + Premium download
    _run("patreon login: round trip saves token, logout forgets", test_patreon_login_round_trip_saves_token_and_logout_forgets_it)
    _run("patreon login: wrong nonce ignored, not_patron shown", test_patreon_login_ignores_wrong_nonce_and_reports_not_patron)
    _run("patreon login: malformed token rejected",              test_patreon_login_rejects_malformed_token)
    _run("patreon login: expired token -> logged out",            test_patreon_login_expired_token_is_not_logged_in)
    _run("thangs login: waits for Allow, saves token",            test_thangs_login_waits_for_allow_and_saves_token)
    _run("thangs login: no paid plan -> renew on Thangs",         test_thangs_login_not_member_offers_thangs_to_renew)
    _run("thangs login: errors",                                  test_thangs_login_errors)
    _run("thangs login: replaced by a Patreon login",             test_thangs_login_is_replaced_by_a_patreon_login)
    _run("premium log out: forgets a Thangs login",              test_log_out_of_premium_forgets_a_thangs_login_and_stops_a_waiting_one)
    _run("premium download: token sent, install scheduled",       test_premium_download_sends_token_and_schedules_install)
    _run("premium download: 403 -> login expired",                test_premium_download_expired_login)
    _run("premium download: same version only over free",         test_premium_download_same_version_is_no_update_but_installs_over_free)
    _run("premium download: free zip rejected",                   test_premium_download_rejects_free_zip)

    _assert_all_passed()
