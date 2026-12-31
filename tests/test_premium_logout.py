#  Copyright (C) 2026  EmGi

"""Log out in the sidebar: shown for a saved Patreon or Thangs login (both
save the same token) and removes it. Run with Blender's Python:
    blender -b --python tests/test_premium_logout.py
"""

import os
import sys
import tempfile
import time
from unittest.mock import MagicMock, patch

import bpy

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import TrailPrint3D
from TrailPrint3D import panels, patreon_login, temp


def _sidebar():
    """The texts of the labels and buttons in the sidebar's header."""
    layout = MagicMock()
    for part in ("row", "column", "box"):
        getattr(layout, part).return_value = layout
    panels._draw_header_and_update_banner(layout, bpy.context.scene.tp3d)
    labels = [c.kwargs.get("text", "") for c in layout.label.call_args_list]
    return labels, [c.args[0] for c in layout.operator.call_args_list]


def test_logout_in_sidebar():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "login.txt")
        with patch.object(patreon_login, "_token_path", lambda: path):
            for premium in (False, True):
                with patch.object(temp, "PREMIUMVERSION", premium):
                    patreon_login.logout()
                    assert "tp3d.patreon_logout" not in _sidebar()[1]
                    patreon_login._save(f"a1.{int(time.time()) + 3600}.{'x' * 30}")
                    labels, buttons = _sidebar()
                    assert "tp3d.patreon_logout" in buttons
                    assert any(text.startswith("Logged in until") for text in labels)
                    assert bpy.ops.tp3d.patreon_logout() == {"FINISHED"}
                    assert not os.path.exists(path)
                    assert not patreon_login.logged_in()
                    assert "tp3d.patreon_logout" not in _sidebar()[1]
                    # Logging out doesn't take Premium away.
                    assert temp.PREMIUMVERSION is premium


if __name__ == "__main__":
    with patch.object(TrailPrint3D.addon_preferences, "get_prefs", MagicMock()):
        TrailPrint3D.register()
        test_logout_in_sidebar()
    print("PASS  log out in the sidebar")
