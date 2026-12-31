// TrailPrint3D Premium for Blender: Patreon and Thangs login, and the Premium download.
// A Worker of its own (premium.trailprint3d.com), independent of the web app.
// The addon side is TrailPrint3D/patreon_login.py and updater.py.
//
// 1. Blender opens /login?addon=<port>.<nonce>&edition=free|premium in the
//    browser. The Worker sends it to Patreon's sign-in page, asking only for
//    the identity + identity.memberships scopes (no email).
// 2. Patreon sends the browser back to /callback with a one-time code. The
//    Worker swaps it for an access token, asks Patreon whether the account is
//    an active patron on a Premium tier, then forgets the token and the answer.
// 3. The browser goes on to Blender's one-shot listener on
//    http://127.0.0.1:<port>/patreon_callback, with a token for a patron: only
//    an expiry (7 days) and a signature. Only ever 127.0.0.1, so a crafted
//    login link can send a token nowhere but the visitor's own computer.
// 4. With the token, /download hands out the newest Premium zip from the
//    private R2 bucket (premium/latest.json names it; scripts/upload.mjs).
// The Thangs login (/thangs/start, /thangs/check) is described in thangs.ts.
//
// Usage counts (D1, see migrations/): daily totals per event, nothing about
// the person: no IP address, no Patreon ID, no token. `npm run stats` reads them.
//
// Configuration (Worker secrets, or .dev.vars locally; never in the repo):
//   PATREON_CLIENT_ID, PATREON_CLIENT_SECRET  the OAuth client (patreon.com/portal)
//   PATREON_CAMPAIGN_ID                       your campaign's id
//   PATREON_TIER_IDS                          tier ids that include Premium, comma-separated
//   PATREON_OWNER_ID                          optional: your own Patreon user id
//   SESSION_SECRET                            a long random string that signs the tokens
//   THANGS_API_KEY                            the key from Thangs ("Delegated auth" and "Plans")
//   THANGS_OWNER_ID                           optional: your own Thangs user id
//
// LOCAL_DEV_UNLOCK_PREMIUM=1 is set only by `npm run dev` on the command line
// (Patreon can't redirect to this computer): the login then succeeds at once.

import { checkThangs, startThangs, type ThangsEnv } from './thangs.ts';

interface R2Object { body: ReadableStream; size: number; text(): Promise<string> }
interface D1Statement { run(): Promise<unknown> }

export interface Env extends ThangsEnv {
  PATREON_CLIENT_ID?: string;
  PATREON_CLIENT_SECRET?: string;
  PATREON_CAMPAIGN_ID?: string;
  PATREON_TIER_IDS?: string;
  PATREON_OWNER_ID?: string;
  SESSION_SECRET?: string;
  LOCAL_DEV_UNLOCK_PREMIUM?: string | number;
  FILES?: { get(key: string): Promise<R2Object | null> };
  /** Workers rate limiter for /thangs/*, where each request makes one to Thangs. */
  LOGIN_LIMITER?: { limit(options: { key: string }): Promise<{ success: boolean }> };
  STATS?: { prepare(sql: string): { bind(...values: unknown[]): D1Statement } };
}

interface Ctx { waitUntil(promise: Promise<unknown>): void }

const STATE_COOKIE = '__Host-tp3d_blender_oauth';
/** How long a login lasts. Ending membership takes effect at the latest then. */
const TOKEN_SECONDS = 7 * 24 * 3600;
const STATE_SECONDS = 10 * 60;
const USER_AGENT = 'TrailPrint3D-Blender-Premium';
const NO_STORE = { 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' };

const enc = new TextEncoder();

function devUnlock(env: Env): boolean {
  return String(env.LOCAL_DEV_UNLOCK_PREMIUM) === '1';
}

function configured(env: Env): boolean {
  return !!(env.PATREON_CLIENT_ID && env.PATREON_CLIENT_SECRET && env.PATREON_CAMPAIGN_ID
    && env.PATREON_TIER_IDS && env.SESSION_SECRET && env.SESSION_SECRET.length >= 32);
}

function b64url(bytes: ArrayBuffer | Uint8Array): string {
  let s = '';
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function fromB64url(text: string): Uint8Array<ArrayBuffer> | null {
  try {
    const s = atob(text.replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(s, (c) => c.charCodeAt(0));
  } catch {
    return null;
  }
}

async function hmacKey(secret: string) {
  return crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign', 'verify']);
}

/** "a1.<expiry seconds>.<signature>" */
async function makeToken(env: Env): Promise<string> {
  const body = `a1.${Math.floor(Date.now() / 1000) + TOKEN_SECONDS}`;
  const sig = await crypto.subtle.sign('HMAC', await hmacKey(env.SESSION_SECRET!), enc.encode(body));
  return `${body}.${b64url(sig)}`;
}

async function tokenValid(request: Request, env: Env): Promise<boolean> {
  if (devUnlock(env)) return true;
  if (!env.SESSION_SECRET) return false;
  const value = (request.headers.get('Authorization') || '').match(/^Bearer (\S+)$/)?.[1];
  const m = value?.match(/^(a1\.(\d{1,12}))\.([A-Za-z0-9_-]{20,})$/);
  if (!m || Number(m[2]) <= Date.now() / 1000) return false;
  const sig = fromB64url(m[3]!);
  if (!sig) return false;
  return crypto.subtle.verify('HMAC', await hmacKey(env.SESSION_SECRET), sig, enc.encode(m[1]!));
}

function readCookie(request: Request, name: string): string | null {
  for (const part of (request.headers.get('Cookie') || '').split(';')) {
    const i = part.indexOf('=');
    if (i > 0 && part.slice(0, i).trim() === name) return part.slice(i + 1).trim();
  }
  return null;
}

function cookie(name: string, value: string, maxAge: number): string {
  return `${name}=${value}; Max-Age=${maxAge}; Path=/; Secure; HttpOnly; SameSite=Lax`;
}

type Edition = 'free' | 'premium' | 'unknown';

/** Where Blender's listener waits, the nonce it checks, and which addon asked. */
interface Target { port: number; nonce: string; edition: Edition }

const EDITION_CODES: Record<string, Edition> = { f: 'free', p: 'premium', u: 'unknown' };

function parseTarget(addon: string | null | undefined, editionCode: string | null | undefined): Target | null {
  const m = addon?.match(/^(\d{4,5})\.([A-Za-z0-9_-]{16,64})$/);
  if (!m) return null;
  const port = Number(m[1]);
  if (port < 1024 || port > 65535) return null;
  return { port, nonce: m[2]!, edition: EDITION_CODES[editionCode ?? ''] ?? 'unknown' };
}

function backToBlender(target: Target, params: Record<string, string>, headers: Headers = new Headers()): Response {
  const back = new URL(`http://127.0.0.1:${target.port}/patreon_callback`);
  back.searchParams.set('nonce', target.nonce);
  for (const [k, v] of Object.entries(params)) back.searchParams.set(k, v);
  headers.set('Location', back.toString());
  for (const [k, v] of Object.entries(NO_STORE)) headers.set(k, v);
  return new Response(null, { status: 302, headers });
}

function page(text: string, status = 200): Response {
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>TrailPrint3D</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{margin:0;background:#1b1d21;color:#e6e9ee;font:15px/1.6 'Segoe UI',system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;text-align:center;padding:0 1rem}</style>
</head><body><p>${text}</p></body></html>`;
  return new Response(html, { status, headers: { 'Content-Type': 'text/html; charset=utf-8', ...NO_STORE } });
}

/** +1 on today's total for *event* (and *detail*). Never blocks or fails a request. */
function count(env: Env, ctx: Ctx, event: string, detail = ''): void {
  if (!env.STATS) return;
  const day = new Date().toISOString().slice(0, 10);
  const run = env.STATS.prepare(
    'INSERT INTO counts (day, event, detail, n) VALUES (?, ?, ?, 1) '
    + 'ON CONFLICT (day, event, detail) DO UPDATE SET n = n + 1',
  ).bind(day, event, detail).run();
  ctx.waitUntil(run.catch((err) => console.error('count failed', err instanceof Error ? err.message : 'unknown')));
}

interface PatreonIdentity {
  data?: { id?: string };
  included?: {
    type?: string;
    attributes?: { patron_status?: string | null };
    relationships?: {
      campaign?: { data?: { id?: string } | null };
      currently_entitled_tiers?: { data?: { id?: string }[] };
    };
  }[];
}

/** Whether the Patreon account behind *accessToken* gets Premium. */
async function hasPremium(accessToken: string, env: Env): Promise<boolean> {
  // No user fields are requested, so Patreon sends no name or email either.
  const url = 'https://www.patreon.com/api/oauth2/v2/identity'
    + '?include=memberships,memberships.campaign,memberships.currently_entitled_tiers'
    + '&fields%5Bmember%5D=patron_status';
  const res = await fetch(url, { headers: { Authorization: `Bearer ${accessToken}`, 'User-Agent': USER_AGENT } });
  if (!res.ok) throw new Error(`identity ${res.status}`);
  const identity = await res.json() as PatreonIdentity;
  // Secrets pasted with a stray space or line break still match.
  const owner = (env.PATREON_OWNER_ID ?? '').trim();
  const campaign = (env.PATREON_CAMPAIGN_ID ?? '').trim();
  if (owner && identity.data?.id === owner) return true;
  const tiers = new Set(env.PATREON_TIER_IDS!.split(',').map((s) => s.trim()).filter(Boolean));
  return (identity.included ?? []).some((m) => m.type === 'member'
    && m.relationships?.campaign?.data?.id === campaign
    && m.attributes?.patron_status === 'active_patron'
    && (m.relationships?.currently_entitled_tiers?.data ?? []).some((t) => !!t.id && tiers.has(t.id)));
}

async function login(url: URL, env: Env, ctx: Ctx): Promise<Response> {
  const editionParam = url.searchParams.get('edition');
  const target = parseTarget(url.searchParams.get('addon'), editionParam?.[0]);
  if (!target) return page('Start the login from TrailPrint3D in Blender.', 400);
  count(env, ctx, 'login_start', target.edition);
  if (devUnlock(env)) {
    count(env, ctx, 'login_ok', target.edition);
    return backToBlender(target, { result: 'ok', token: 'a1.9999999999.local-dev-unlock-premium' });
  }
  if (!configured(env)) return page('The Patreon login is not set up yet.', 503);
  // The port, nonce and edition travel through Patreon in the state, which
  // must come back equal to this browser's cookie (CSRF).
  const state = [b64url(crypto.getRandomValues(new Uint8Array(24))), target.port, target.nonce, target.edition[0]].join('.');
  const go = new URL('https://www.patreon.com/oauth2/authorize');
  go.searchParams.set('response_type', 'code');
  go.searchParams.set('client_id', env.PATREON_CLIENT_ID!);
  go.searchParams.set('redirect_uri', `https://${url.host}/callback`);
  go.searchParams.set('scope', 'identity identity.memberships');
  go.searchParams.set('state', state);
  return new Response(null, {
    status: 302,
    headers: { Location: go.toString(), 'Set-Cookie': cookie(STATE_COOKIE, state, STATE_SECONDS), ...NO_STORE },
  });
}

async function callback(request: Request, url: URL, env: Env, ctx: Ctx): Promise<Response> {
  const clear = new Headers({ 'Set-Cookie': cookie(STATE_COOKIE, '', 0) });
  const state = url.searchParams.get('state');
  const code = url.searchParams.get('code');
  const parts = state && state === readCookie(request, STATE_COOKIE) ? state.split('.') : [];
  const target = parts.length === 4 ? parseTarget(`${parts[1]}.${parts[2]}`, parts[3]) : null;
  if (!target) {
    count(env, ctx, 'login_error', 'state');
    return page('The Patreon login did not work. Close this window and try again in Blender.', 400);
  }
  if (!configured(env) || !code) {
    // No code: the visitor declined on Patreon's page (or it failed there).
    count(env, ctx, 'login_error', code ? 'config' : 'declined');
    return backToBlender(target, { result: 'error' }, clear);
  }
  let premium: boolean;
  try {
    const tokenRes = await fetch('https://www.patreon.com/api/oauth2/token', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'User-Agent': USER_AGENT },
      body: new URLSearchParams({
        code,
        grant_type: 'authorization_code',
        client_id: env.PATREON_CLIENT_ID!,
        client_secret: env.PATREON_CLIENT_SECRET!,
        redirect_uri: `https://${url.host}/callback`,
      }),
    });
    if (!tokenRes.ok) throw new Error(`token ${tokenRes.status}`);
    const { access_token: accessToken } = await tokenRes.json() as { access_token?: string };
    if (!accessToken) throw new Error('no access token');
    premium = await hasPremium(accessToken, env);
  } catch (err) {
    console.error('patreon login failed', err instanceof Error ? err.message : 'unknown');
    count(env, ctx, 'login_error', 'patreon');
    return backToBlender(target, { result: 'error' }, clear);
  }
  if (!premium) {
    count(env, ctx, 'login_not_patron', target.edition);
    return backToBlender(target, { result: 'not_patron' }, clear);
  }
  count(env, ctx, 'login_ok', target.edition);
  return backToBlender(target, { result: 'ok', token: await makeToken(env) }, clear);
}

/** /thangs/start and /thangs/check, asked by Blender itself (patreon_login.py), not by a browser. */
async function thangs(request: Request, url: URL, env: Env, ctx: Ctx): Promise<Response> {
  const answer = (body: unknown, status = 200) => Response.json(body, { status, headers: NO_STORE });
  if (request.method !== 'POST') return answer({ result: 'error' }, 405);
  if (request.headers.get('Origin')) return answer({ result: 'error' }, 403); // a website
  if (!devUnlock(env) && !(env.THANGS_API_KEY && env.SESSION_SECRET && env.SESSION_SECRET.length >= 32)) {
    return answer({ result: 'error' }, 503);
  }
  const ip = request.headers.get('CF-Connecting-IP') || 'unknown';
  const key = b64url(await crypto.subtle.digest('SHA-256', enc.encode(ip)));
  if (env.LOGIN_LIMITER && !(await env.LOGIN_LIMITER.limit({ key })).success) return answer({ result: 'waiting' }, 429);
  const edition = EDITION_CODES[url.searchParams.get('edition')?.[0] ?? ''] ?? 'unknown';
  try {
    if (url.pathname === '/thangs/start') {
      count(env, ctx, 'thangs_start', edition);
      return answer(devUnlock(env) ? { url: `${url.origin}/privacy`, code: 'local-dev' } : await startThangs(env));
    }
    let code: unknown;
    try {
      code = (await request.json() as { code?: unknown }).code;
    } catch { /* no JSON */ }
    if (typeof code !== 'string' || !code || code.length > 1000) return answer({ result: 'error' }, 400);
    const result = devUnlock(env) ? 'ok' : await checkThangs(code, env);
    if (result === 'waiting') return answer({ result });
    count(env, ctx, result === 'ok' ? 'thangs_ok' : 'thangs_not_member', edition);
    if (result !== 'ok') return answer({ result });
    return answer({ result, token: devUnlock(env) ? 'a1.9999999999.local-dev-unlock-premium' : await makeToken(env) });
  } catch (err) {
    console.error('thangs login failed', err instanceof Error ? err.message : 'unknown');
    count(env, ctx, 'thangs_error', edition);
    return answer({ result: 'error' }, 502);
  }
}

async function download(request: Request, env: Env, ctx: Ctx): Promise<Response> {
  if (request.method !== 'GET') return new Response('Method not allowed', { status: 405 });
  if (!(await tokenValid(request, env))) return new Response('Forbidden', { status: 403, headers: NO_STORE });
  const latest = await env.FILES?.get('premium/latest.json');
  let info: { key?: unknown; version?: unknown } = {};
  try {
    info = latest ? JSON.parse(await latest.text()) : {};
  } catch {
    info = {};
  }
  const key = typeof info.key === 'string' && /^premium\/[\w.-]+\.zip$/.test(info.key) ? info.key : null;
  const zip = key ? await env.FILES!.get(key) : null;
  if (!zip) return new Response('No Premium addon is available for download.', { status: 503, headers: NO_STORE });
  const version = typeof info.version === 'string' ? info.version : '';
  count(env, ctx, 'download', version);
  return new Response(zip.body, {
    headers: {
      'Content-Type': 'application/zip',
      'Content-Length': String(zip.size),
      'Content-Disposition': 'attachment; filename="TrailPrint3D_Premium.zip"',
      'X-TP3D-Version': version,
      ...NO_STORE,
      'Cache-Control': 'private, no-store',
    },
  });
}

const PRIVACY = `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>TrailPrint3D Premium for Blender: Privacy</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{margin:0 auto;max-width:44rem;padding:2rem 1rem;background:#1b1d21;color:#e6e9ee;font:15px/1.6 'Segoe UI',system-ui,sans-serif}a{color:#6cb6ff}</style>
</head><body>
<h1>TrailPrint3D Premium for Blender: Privacy</h1>
<p>This service lets Premium members on Patreon and paying members on Thangs install and update the TrailPrint3D Blender addon from within Blender.
Logging in is optional; the free addon works without it.</p>
<ul>
<li><em>Log in with Patreon</em> in Blender opens Patreon's own login page in your browser. You log in there, not with us;
we never see your Patreon password. Patreon asks you to allow us to read your identity and memberships.</li>
<li>Patreon then sends our server a one-time code. Our server exchanges it for a short-lived access token and asks Patreon
for your Patreon user ID and the status and tier of your memberships. We do not request your name or email address.
From this we only determine whether you have an active Premium membership. Right afterwards, the access token, your
user ID and the membership details are discarded. Nothing of it is stored in a database or log.</li>
<li><em>Log in with Thangs</em>: our server asks Thangs for a one-time login address and code, and your browser opens Thangs'
own page. You log in there, not with us; we never see your Thangs password. Once you have clicked <em>Allow</em>, our server
gets your Thangs user ID and an access token from Thangs and asks for your memberships with us: the plan, its status and its
dates. We do not request your name or email address. From this we only determine whether you have an active paid membership.
Right afterwards, the access token, your user ID and the membership details are discarded. Nothing of it is stored in a
database or log. To withdraw the permission, use your Thangs account or contact Thangs.</li>
<li>To protect the Thangs login against abuse, Cloudflare counts requests for a minute under a hash of your IP address.</li>
<li>If you are a Premium member, our server sends a login token back to Blender on your own computer (127.0.0.1). It
contains only its expiry date (7 days) and a cryptographic signature, no identifier. The addon keeps it in a file in
Blender's settings folder and uses it to download the latest Premium version from our server. <em>Log out</em> in the
addon deletes the file.</li>
<li>During the Patreon login, a cookie (<code>__Host-tp3d_blender_oauth</code>) holds a random value for up to 10 minutes to
protect the login against forgery.</li>
<li>We count logins and downloads as daily totals (for example "12 logins on 21 December, 9 of them from the free addon",
or "30 downloads of version 4.1.0"). The counts contain no IP address, no Patreon or Thangs ID, no token and nothing else that
relates to you.</li>
<li>The service runs on Cloudflare (Cloudflare, Inc., 101 Townsend St, San Francisco, CA 94107, USA), which processes
technical connection data such as your IP address to deliver it and protect it against attacks. We do not store this
data ourselves. See <a href="https://www.cloudflare.com/privacypolicy/">Cloudflare's privacy policy</a>. Patreon processes
your login under its own responsibility; see <a href="https://www.patreon.com/policy/privacy">Patreon's privacy policy</a>.
The same goes for Thangs (Thangs 3D, Inc., 228 East 45th Street, 9E, New York, NY 10017, USA); see
<a href="https://thangs.com/resources/legal/privacy-policy">Thangs' privacy policy</a>.</li>
</ul>
<p>Legal basis is Art. 6(1)(b) GDPR (providing the Premium download you request as a member); the daily totals are based on
our legitimate interest in knowing how the service is used (Art. 6(1)(f) GDPR). You can remove the access in your
Patreon account settings at any time. Controller and contact: see the
<a href="https://trailprint3d.com/impressum.html">Impressum</a>.</p>
</body></html>`;

export default {
  async fetch(request: Request, env: Env, ctx: Ctx): Promise<Response> {
    const url = new URL(request.url);
    switch (url.pathname) {
      case '/login': return login(url, env, ctx);
      case '/callback': return callback(request, url, env, ctx);
      case '/thangs/start':
      case '/thangs/check': return thangs(request, url, env, ctx);
      case '/download': return download(request, env, ctx);
      case '/privacy':
        return new Response(PRIVACY, { headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'public, max-age=3600' } });
      default: return new Response('Not found', { status: 404 });
    }
  },
};
