// The login passes and the Overture route (src/index.ts), with Patreon and the
// web app's Worker played by this file.   npm test
import { test } from 'node:test';
import assert from 'node:assert/strict';
import worker from '../src/index.ts';

const site = 'https://premium.trailprint3d.com';
const nonce = 'n'.repeat(32);
const query = 'bbox=13.735,51.049,13.745,51.055&kind=buildings';
const patron = (id, tier = 't1', status = 'active_patron') => ({ data: { id }, included: [{ type: 'member',
  attributes: { patron_status: status },
  relationships: { campaign: { data: { id: 'c1' } }, currently_entitled_tiers: { data: [{ id: tier }] } } }] });

function setup(extra = {}) {
  const asked = [], counted = [];
  const env = {
    PATREON_CLIENT_ID: 'id', PATREON_CLIENT_SECRET: 'cs', PATREON_CAMPAIGN_ID: 'c1', PATREON_TIER_IDS: 't1,t2',
    SESSION_SECRET: 's'.repeat(40), OVERTURE_ENABLED: '1',
    OVERTURE: { fetch: async (request) => {
      asked.push({ url: request.url, headers: Object.fromEntries(request.headers), body: await request.text() });
      return new Response('data', { status: env.answer ?? 200 });
    } },
    STATS: { prepare: () => ({ bind: (_day, event) => ({ run: async () => counted.push(event) }) }) },
    FILES: { get: async (key) => (key === 'premium/latest.json'
      ? { text: async () => '{"key":"premium/a.zip","version":"4.1.0"}' } : { body: 'zip', size: 3 }) },
    ...extra,
  };
  const go = (path, init) => worker.fetch(new Request(site + path, init), env, { waitUntil() {} });
  return { env, asked, counted, go };
}

/** Logs in like Blender and the browser do; the token Blender would get. */
async function login(t, { go }, identity, overture = true) {
  t.mock.method(globalThis, 'fetch', async (url) => Response.json(String(url).includes('/token') ? { access_token: 'x' } : identity));
  const start = await go(`/login?addon=50000.${nonce}&edition=premium${overture ? '&overture=1' : ''}`);
  const state = new URL(start.headers.get('Location')).searchParams.get('state');
  const back = await go(`/callback?code=1&state=${state}`, { headers: { Cookie: start.headers.get('Set-Cookie').split(';')[0] } });
  const url = new URL(back.headers.get('Location'));
  assert.equal(url.host, '127.0.0.1:50000');
  assert.equal(url.searchParams.get('nonce'), nonce);
  return { result: url.searchParams.get('result'), token: url.searchParams.get('token') };
}
const ask = (s, token, path = 'ticket', body = query, headers = {}) => s.go('/overture/' + path, { method: 'POST', body,
  headers: { 'Content-Length': String(body.length), ...(token && { Authorization: `Bearer ${token}` }), ...headers } });

test('a member gets map data, counted by a scrambled ID', async (t) => {
  const s = setup();
  const { result, token } = await login(t, s, patron('12345678'));
  assert.equal(result, 'ok');
  assert.match(token, /^a2\.\d+\.[\w-]{22}\.[\w-]{43}$/);
  assert.doesNotMatch(token, /12345678/);
  assert.equal((await ask(s, token, 'map', query, { 'X-Map-Ticket': 'tick', 'X-Member': 'someone-else-entirely', Cookie: 'a=b' })).status, 200);
  const [{ url, headers, body }] = s.asked;
  assert.equal(new URL(url).pathname, '/api/overture/map');
  assert.equal(body, query);
  assert.equal(headers['x-member'], token.split('.')[2]);
  assert.equal(headers['x-map-ticket'], 'tick');
  assert.equal(headers.authorization, undefined);
  assert.equal(headers.cookie, undefined);
  // The same member keeps the ID, another gets another; it depends on the secret.
  const id = async (setup_, who) => (await login(t, setup_, patron(who))).token.split('.')[2];
  assert.equal(await id(s, '12345678'), headers['x-member']);
  assert.notEqual(await id(s, '12345679'), headers['x-member']);
  assert.notEqual(await id(setup({ SESSION_SECRET: 'z'.repeat(40) }), '12345678'), headers['x-member']);
  // It also downloads the addon.
  assert.equal((await s.go('/download', { headers: { Authorization: `Bearer ${token}` } })).status, 200);
});

test('nobody else gets any', async (t) => {
  const s = setup();
  for (const other of [patron('1', 't9'), patron('1', 't1', 'former_patron'), { data: { id: '1' } }]) {
    assert.deepEqual(await login(t, s, other), { result: 'not_patron', token: null });
  }
  const { token } = await login(t, s, patron('1'));
  const [v, expiry, member, sig] = token.split('.');
  const elsewhere = (await login(t, setup({ SESSION_SECRET: 'z'.repeat(40) }), patron('1'))).token;
  for (const bad of [undefined, '', 'x', elsewhere, `${v}.${Number(expiry) + 1}.${member}.${sig}`, `${v}.${expiry}.${'A'.repeat(22)}.${sig}`,
    `a1.${expiry}.${sig}`, `${v}.${expiry}.${member}.${'A'.repeat(43)}`]) {
    assert.equal((await ask(s, bad)).status, 401, String(bad));
  }
  t.mock.timers.enable({ apis: ['Date'], now: (Number(expiry) + 1) * 1000 });
  assert.equal((await ask(s, token)).status, 401, 'expired');
  assert.equal(s.asked.length, 0);
});

test('addons from before Overture log in and update as before', async (t) => {
  const s = setup();
  const { token } = await login(t, s, patron('1'), false);
  assert.match(token, /^a1\.\d{1,12}\.[A-Za-z0-9_-]{20,}$/);
  assert.equal((await s.go('/download', { headers: { Authorization: `Bearer ${token}` } })).status, 200);
  assert.equal((await ask(s, token)).status, 401, 'its pass names nobody to count');
  assert.equal(s.asked.length, 0);
});

test('off switch, blocked members, other requests and the counts', async (t) => {
  const s = setup();
  const { token } = await login(t, s, patron('1'));
  s.env.OVERTURE_BLOCKED = ` other , ${token.split('.')[2]} `;
  assert.equal((await ask(s, token)).status, 403);
  assert.equal((await s.go('/download', { headers: { Authorization: `Bearer ${token}` } })).status, 200);
  s.env.OVERTURE_BLOCKED = '';
  for (const off of [{ OVERTURE_ENABLED: '0' }, { OVERTURE_ENABLED: undefined }, { OVERTURE: undefined }]) {
    assert.equal((await ask({ ...s, go: setup(off).go }, token)).status, 503);
  }
  assert.equal((await s.go('/overture/ticket')).status, 405);
  assert.equal((await ask(s, token, 'other')).status, 404);
  assert.equal((await ask(s, token, 'ticket', 'x'.repeat(5000))).status, 400);
  assert.equal(s.asked.length, 0);
  const warn = t.mock.method(console, 'warn', () => {});
  s.counted.length = 0;
  assert.equal((await ask(s, token)).status, 200);
  assert.equal((await ask(s, token, 'map')).status, 200);
  s.env.answer = 429;
  assert.equal((await ask(s, token)).status, 429);
  assert.deepEqual(s.counted, ['overture_map', 'overture_limit']);
  assert.deepEqual(warn.mock.calls[0].arguments, ['overture limit', token.split('.')[2]]);
});
