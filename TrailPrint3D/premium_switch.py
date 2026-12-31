#  Copyright (C) 2026  EmGi

"""Log out of Premium: the "Log out" button behind the pages' "✓ Premium"
badge (assets/picker_ui.js) and in the add-on preferences, and logging in
again.

Logging out forgets the Patreon or Thangs login (patreon_login.py) and leaves a note in
Blender's config folder, so the addon starts as the free version from the
next start of Blender on. The Premium files stay, so a new login with Patreon or
Thangs turns Premium on again without a download. Who bought the addon once has
nothing to log in with and installs the Premium file again: a Premium version
installed later is active right away, since the note only counts for the files
it was written for.
"""

import os

_PREMIUM_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "premium", "operators_pe.py")


def _note_path():
    import bpy
    return os.path.join(bpy.utils.user_resource("CONFIG"), "trailprint3d_premium_off.txt")


def _installed_stamp():
    """Changes with every install; "" without Premium files."""
    try:
        return str(os.stat(_PREMIUM_FILE).st_mtime_ns)
    except OSError:
        return ""


def logged_out():
    """Premium is installed, but switched off (from the next start on)."""
    stamp = _installed_stamp()
    if not stamp:
        return False
    try:
        with open(_note_path(), encoding="utf-8") as f:
            return f.read().strip() == stamp
    except OSError:
        return False


def active():
    """Whether the addon should start as the Premium version."""
    return bool(_installed_stamp()) and not logged_out()


def log_out():
    """Raises OSError when the note can't be written; the login stays then."""
    from . import patreon_login

    path = _note_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(_installed_stamp())
    patreon_login.logout()


def turn_on():
    """Undo log_out(), after a new login (patreon_login.py). Raises OSError."""
    try:
        os.remove(_note_path())
    except FileNotFoundError:
        pass


def state():
    """What the page shows: *running*, this start of Blender has Premium;
    *installed*; *loggedOut*, it is off from the next start on; *login*, how
    the latest login with *service* went (patreon_login.status)."""
    from . import patreon_login, temp

    return {
        "running": bool(temp.PREMIUMVERSION),
        "installed": bool(_installed_stamp()),
        "loggedOut": logged_out(),
        "login": patreon_login.status,
        "service": patreon_login.SERVICE_NAMES[patreon_login.service],
    }
