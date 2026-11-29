# Dev tool: regenerates TrailPrint3D/assets/mdi/mdi_icons.json -- every
# Material Design Icon the text icons can use ("mdi:<name>" icon ids):
#   - Blender (text_objects.create_mdi_icon) reads name/alias -> codepoint and
#     builds the icon from the bundled font assets/mdi/materialdesignicons-webfont.ttf.
#   - The generator pages (picker_ui.js's icon picker, shape_extras.js's
#     Backplate top view) read the search terms and the SVG path, served by
#     picker_server.py's GET /mdi_icons.
# Re-run after updating the font, with the meta.json and mdi.js of the SAME
# @mdi version (npm @mdi/svg and @mdi/js), e.g.
# https://cdn.jsdelivr.net/npm/@mdi/svg@7.4.47/meta.json and
# https://cdn.jsdelivr.net/npm/@mdi/js@7.4.47/mdi.js:
#
#   & "C:\Program Files\Blender Foundation\Blender 5.1\5.1\python\bin\python.exe" generate_mdi_icons.py meta.json mdi.js 7.4.47
#
# Deprecated icons are left out. Each icon row is
# [name, codepoint (hex), path (24x24 viewBox, y down), "alias alias", "Tag|Tag"].

import json
import os
import re
import sys

REPO = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(REPO, "TrailPrint3D", "assets", "mdi", "mdi_icons.json")

if len(sys.argv) != 4:
    raise SystemExit("usage: generate_mdi_icons.py <meta.json> <mdi.js> <version>")
meta_path, js_path, version = sys.argv[1:]

with open(meta_path, encoding="utf-8") as f:
    meta = json.load(f)
with open(js_path, encoding="utf-8") as f:
    paths = dict(re.findall(r'^export var (mdi\w+) = "([^"]*)";', f.read(), re.M))


def _js_name(name):
    # "ab-testing" -> "mdiAbTesting", as @mdi/js names them.
    return "mdi" + "".join(part[:1].upper() + part[1:] for part in name.split("-"))


rows = []
missing = []
for icon in meta:
    if icon.get("deprecated"):
        continue
    path = paths.get(_js_name(icon["name"]))
    if path is None:
        missing.append(icon["name"])
        continue
    rows.append([icon["name"], icon["codepoint"], path,
                 " ".join(icon.get("aliases", [])), "|".join(icon.get("tags", []))])
if missing:
    raise SystemExit(f"no path in mdi.js for: {missing[:20]} ({len(missing)} total)")

rows.sort(key=lambda r: r[0])
with open(OUT, "w", encoding="utf-8", newline="\n") as f:
    json.dump({"version": version, "icons": rows}, f, separators=(",", ":"))
print(f"Wrote {len(rows)} icons to {OUT} ({os.path.getsize(OUT)} bytes)")
