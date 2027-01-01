# TrailPrint3D Premium for Blender (server)

A small Cloudflare Worker at `https://premium.trailprint3d.com`, independent of the web app.
Members log in with Patreon or Thangs from Blender (`TrailPrint3D/patreon_login.py`), and the addon
downloads and installs the latest Premium version from here (`TrailPrint3D/updater.py`).
How it works is described at the top of [src/index.ts](src/index.ts).

This folder is not part of the addon zip (`build.py` only packs `TrailPrint3D/`).

## Routes

| Path | What it does |
| --- | --- |
| `/login?addon=<port>.<nonce>&edition=free\|premium` | Starts the Patreon login (opened by Blender). |
| `/callback` | Patreon returns here; the browser then goes back to Blender on `127.0.0.1`. |
| `/thangs/start`, `/thangs/check` | The Thangs login, asked by Blender itself ([src/thangs.ts](src/thangs.ts)). |
| `/download` | The newest Premium zip, with `Authorization: Bearer <token>`. |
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
   npx wrangler secret put THANGS_API_KEY        (the same key as the web app)
   npx wrangler secret put THANGS_OWNER_ID       (optional, so you can log in yourself)
   ```
   If pasting doesn't work in the terminal, add them in the Cloudflare dashboard: Workers & Pages >
   tp3d-blender-premium > Settings > Variables and Secrets. Without `THANGS_API_KEY` the Thangs
   login in Blender only says that it did not work.
5. `npm run deploy`

Deploy this before releasing an addon version that has the Thangs login.

## Each Premium release

1. Build the zips with `build.py`.
2. `npm run upload -- C:\Users\marti\Downloads\TrailPrint3D_Patreon_4-10.zip`
3. Raise the version in `premium_version.html` on trailprint3d.com (Blender's "update available" check).

## Usage counts

`npm run stats` (or `npm run stats -- --days 90`) shows daily totals: logins started, logged in
(and how many of those came from the free addon), not a patron, errors, and downloads per version.
The Thangs logins are counted the same way as `thangs_start`, `thangs_ok`, `thangs_not_member` and
`thangs_error`. Only totals are stored: no IP address, no Patreon or Thangs ID, no token.

## Local testing

`npm run dev` runs the Worker on this computer with the login unlocked (Patreon can't redirect
here). `npm run upload -- <zip> --local` and `npm run stats -- --local` use its local bucket and
database. To point Blender at it, set `patreon_login.SITE` to `http://127.0.0.1:8787` in a test
script.
