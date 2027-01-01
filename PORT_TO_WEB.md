# Port queue: Blender addon → web app

Changes made in this addon that the TrailPrint3D web app
(`../TP3D_Webanwendung`) still needs, so both work the same way for users.

- **Write an entry while making the change**, not later from the commit log:
  the exact values, labels and edge cases are only known then.
- **Delete an entry** once it is ported to the web app, or once it turns out
  not to apply there (then note why in the commit message).
- Changes to the shared generator pages (`generators/*.html`, `assets/*.js`,
  `assets/*.css`, `progress_win.py`'s card) reach the web app through its
  `scripts/sync-addon.mjs`. Still add an entry: the web app may patch the
  same spot (`src/pages/webPatches.ts`) or need a matching backend change.
- Premium changes go into `premium/PORT_TO_WEB.md` (private, gitignored),
  never here: this file is public.
- Skip changes that only concern Blender: operators, panels, bpy/bmesh,
  Blender export, the updater, the addon's Premium server, build and install.

Entry format (newest at the top):

```markdown
## Short title  (addon 4.1.0, 2026-12-21)
- User sees: what changed, in user terms
- Values: new defaults, limits, ranges, label and message texts (old → new)
- Edge cases: saved settings, empty input, errors, what else was fixed on the way
- Addon: files and functions changed (e.g. utils/terrain.py → build_plate)
- Web hint: where it probably goes (optional)
```

---

<!-- Entries below -->

## Buildings whose courtyard touches a wall are clean solids  (addon 4.1.0, 2027-01-01)
- User sees: no more bad (non-manifold) edge in buildings whose courtyard touches the outer wall, or another courtyard, in a single point. Seen twice on a Munich map.
- Values: each such point gets a patch of 0.1 mm radius before the building is extruded; rings count as touching below 0.0001 mm. Before that, a footprint with two corners closer than 0.00001 mm is snapped to a grid of that size, which removes doubled corners and spikes without width.
- Edge cases: the patch only fills the courtyard side, so the outer outline never grows (map edges, puzzle seams). Applies to every roof shape.
- Addon: utils/osm/buildings.py → _clean_footprint, called in _append_building
- Web hint: where a building footprint becomes a solid in src/engine; check first whether the web app has the problem at all.

## No ocean warning on inland maps  (addon 4.1.0, 2027-01-01)
- User sees: inland maps no longer get the warning "No ocean data found for this area — ocean layer skipped." on every generation (Ocean is on by default now).
- Edge cases: the warning stays when the coastline download failed, and when the map has no coastline but its highest point is at or below 0 m (entirely at sea, so the ocean really is missing).
- Addon: utils/terrain.py → createOcean, createOceanFromWaterPolygons
- Web hint: src/engine/generate.ts, where ocean.status === 'no-data' adds the warning

## Picture for the Holder tool  (addon 4.1.0, 2027-01-01)
- User sees: the Holder card in Post-processing shows a picture (a map standing in an orange stand) like the other tools, instead of the line icon.
- Values: assets/pictures/tool/holder.webp, 256 x 200 px
- Edge cases: the plain list view keeps the line icon.
- Addon: generators/postProcessGenerator.html → TOOL_TILES
- Web hint: copy the picture to src/pages/toolPictures/. Its render code is holder() in scripts/ui-images/render_tools.py, on the web app's branch claude/project-thread-r47zxr.

## "Support Development" in the Upgrade panel  (addon 4.1.0, 2027-01-01)
- User sees: a last row "Support Development" in the Free-vs-Premium table: dash for Free, check for Premium. The web app already shows it.
- Edge cases: the web app adds this row itself, so after the next sync it would be listed twice.
- Addon: assets/picker_ui.js → TP3D_UPGRADE_ROWS, assets/i18n/*.json
- Web hint: when syncing, remove the "A last row of its own" patch for picker_ui.js in src/pages/webPatches.ts
