# TrailPrint3D Premium for Blender (server)

A small Cloudflare Worker at `https://premium.trailprint3d.com`, independent of the web app.
Patrons log in with Patreon from Blender (`TrailPrint3D/patreon_login.py`), and the addon
downloads and installs the latest Premium version from here (`TrailPrint3D/updater.py`)
and gets Overture map data (`TrailPrint3D/utils/osm/overture.py`).
How it works is described at the top of [src/index.ts](src/index.ts).

This folder is not part of the addon zip (`build.py` only packs `TrailPrint3D/`).

## Routes

| Path | What it does |
| --- | --- |
| `/login?addon=<port>.<nonce>&edition=free\|premium` | Starts the Patreon login (opened by Blender). |
| `/callback` | Patreon returns here; the browser then goes back to Blender on `127.0.0.1`. |
| `/download` | The newest Premium zip, with `Authorization: Bearer <token>`. |
| `/overture/<ticket\|map\|trees\|ocean\|ski>` | Overture map data, `POST` with `Authorization: Bearer <token>`. |
| `/privacy` | The privacy notice for this service. |

## One-time setup

1. `npm install`
2. Create the stats database and put its id into `wrangler.jsonc` (`database_id`):
   `npx wrangler d1 create tp3d-blender-premium-stats`
   (The R2 bucket `tp3d-blender-premium` already exists.)
3. In the [Patreon portal](https://www.patreon.com/portal/registration/register-clients), add the
   redirect URI `https://premium.trailprint3d.com/callback` to your client (or create a new client).
4. Set the secrets (the same Patreon values as the web app, but a new `SESSION_SECRET`):
   ```
   npx wrangler secret put PATREON_CLIENT_ID
   npx wrangler secret put PATREON_CLIENT_SECRET
   npx wrangler secret put PATREON_CAMPAIGN_ID
   npx wrangler secret put PATREON_TIER_IDS
   npx wrangler secret put PATREON_OWNER_ID      (optional)
   npx wrangler secret put SESSION_SECRET        (at least 32 random characters)
   ```
5. `npm run deploy`

## Overture

The data comes from the web app's Worker (`trailprint3d-app`) through the service binding
`OVERTURE`. That door (`AddonOverture`) has no address on the internet: only this Worker can use
it, and it asks for a valid Premium login first.

- **Deploy order:** first the web app (`npm run deploy` in TrailPrint3D_WebApp), then this Worker.
- **Limits:** `ADDON_DAILY_*` in the web app's `wrangler.jsonc`: 200 maps per member and 10,000 for
  all members a day, apart from the web app's own. Past them the addon uses OpenStreetMap.
- **Off switch:** `OVERTURE_ENABLED` `"0"` in `wrangler.jsonc` here, then `npm run deploy`. The web
  app is not affected.
- **Blocking a shared login:** `npx wrangler tail` shows `overture limit <scrambled ID>` whenever a
  member reaches a limit. `npx wrangler secret put OVERTURE_BLOCKED` takes those IDs, separated by
  commas. They keep the Premium download, but get no Overture data.
- A new `SESSION_SECRET` ends every login at once and gives every member a new scrambled ID.

## Each Premium release

1. Build the zips with `build.py`.
2. `npm run upload -- C:\Users\marti\Downloads\TrailPrint3D_Patreon_4-10.zip`
3. Raise the version in `premium_version.html` on trailprint3d.com (Blender's "update available" check).

## Usage counts

`npm run stats` (or `npm run stats -- --days 90`) shows daily totals: logins started, logged in
(and how many of those came from the free addon), not a patron, errors, downloads per version, Overture
maps, and requests refused by an Overture limit.
Only totals are stored: no IP address, no Patreon ID, no token.

## Local testing

`npm test` checks the login passes and the Overture route (Node 22.18 or newer).

`npm run dev` runs the Worker on this computer with the login unlocked (Patreon can't redirect
here). `npm run upload -- <zip> --local` and `npm run stats -- --local` use its local bucket and
database. To point Blender at it, set `patreon_login.SITE` to `http://127.0.0.1:8787` in a test
script.
