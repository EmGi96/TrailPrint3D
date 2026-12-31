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
