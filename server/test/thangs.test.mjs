// npm test
// The Thangs login (src/thangs.ts) and the token it gives, against a simulated Thangs.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import worker from '../src/index.ts';

const KEY = 'secret-api-key';
const ENV = { THANGS_API_KEY: KEY, SESSION_SECRET: 'x'.repeat(32) };
const soon = new Date(Date.now() + 864e5).toISOString();
const longAgo = new Date(Date.now() - 30 * 864e5).toISOString();
const PLANS = [{ id: 1, monthlyPrice: 0, annualPrice: 0 }, { id: 2, monthlyPrice: 5, annualPrice: 50 }, { id: 3, monthlyPrice: null, annualPrice: 20 }];
const CODE = 'ver/if;ier.1';
const active = (id, more) => ({ id, status: 'active', periodEnd: soon, ...more });

/** Blender in front of the Worker, Thangs behind it. */
function setup({ env = ENV, thangs = {} } = {}) {
  const calls = [], counts = [];
  const state = { allowed: true, userPlans: [], plans: PLANS, status: {}, ...thangs };
  globalThis.fetch = async (address, init) => {
    const path = String(address).replace('https://production-api.thangs.com/public', '');
    calls.push(path);
    assert.equal(init.headers.Authorization, `Bearer ${KEY}`);
    if (state.offline) throw new TypeError('fetch failed');
    if (state.status[path]) return Response.json({}, { status: state.status[path] });
    if (path === '/auth/initiate') { assert.equal(init.method, 'POST'); return Response.json({ authenticateUrl: state.url ?? 'https://thangs.com/allow?x=1', verifierCode: CODE }); }
    if (path === '/auth/access-grant/ver%2Fif%3Bier.1/check') return state.allowed ? Response.json({ userId: 'u1', userToken: 'tok' }) : Response.json({}, { status: 404 });
    if (path === '/plans') return Response.json({ plans: state.plans });
    if (path === '/user/memberships') { assert.equal(init.headers['x-thangs-user-token'], 'tok'); return Response.json({ userPlans: state.userPlans }); }
    throw Error('unexpected ' + path);
  };
  const all = {
    STATS: { prepare: () => ({ bind: (day, event, detail) => ({ run: async () => { counts.push(`${event} ${detail}`); } }) }) },
    FILES: { get: async (key) => key.endsWith('.json')
      ? { text: async () => JSON.stringify({ key: 'premium/a.zip', version: '4.2.0' }) } : { body: 'ZIP', size: 3 } },
    ...env,
  };
  const go = (path, init) => worker.fetch(new Request('https://premium.trailprint3d.com' + path, init), all, { waitUntil() {} });
  const start = () => go('/thangs/start?edition=premium', { method: 'POST' });
  const check = async (code = CODE) => (await go('/thangs/check?edition=premium', { method: 'POST', body: JSON.stringify({ code }) })).json();
  const download = async (token) => (await go('/download', { headers: { Authorization: `Bearer ${token}` } })).status;
  return { go, start, check, download, calls, counts, state };
}

test('a paying member gets a token that downloads Premium', async () => {
  const b = setup({ thangs: { allowed: false, userPlans: [active(2)] } });
  assert.deepEqual(await (await b.start()).json(), { url: 'https://thangs.com/allow?x=1', code: CODE });
  assert.deepEqual(await b.check(), { result: 'waiting' });
  b.state.allowed = true;
  const { result, token } = await b.check();
  assert.equal(result, 'ok');
  assert.match(token, /^a1\.\d{1,12}\.[A-Za-z0-9_-]{20,}$/); // patreon_login._TOKEN
  assert.equal(await b.download(token), 200);
  assert.equal(await b.download(token.slice(0, -4) + 'AAAA'), 403);
  assert.deepEqual(b.counts, ['thangs_start premium', 'thangs_ok premium', 'download 4.2.0']);
});

for (const [name, userPlans, result] of [
  ['no membership', [], 'not_member'],
  ['a free plan', [active(1)], 'not_member'],
  ['a plan paid by the year only', [active(3)], 'ok'],
  ['a free and a paid plan', [active(1), active(2)], 'ok'],
  ['cancelled, but paid until later', [active(2, { endDate: longAgo })], 'ok'],
  ['inactive', [active(2, { status: 'inactive' })], 'not_member'],
  ['paid period long over', [active(2, { periodEnd: longAgo })], 'not_member'],
  ['a plan that is not in the list', [active(99)], 'not_member'],
]) {
  test(`membership: ${name} → ${result}`, async () => {
    const got = await setup({ thangs: { userPlans } }).check();
    assert.equal(got.result, result);
    assert.equal('token' in got, result === 'ok');
  });
}

test('the owner gets Premium without a membership', async () => {
  assert.equal((await setup({ env: { ...ENV, THANGS_OWNER_ID: ' u1\n' } }).check()).result, 'ok');
});

test('Thangs briefly down: keeps waiting', async () => {
  const b = setup({ thangs: { userPlans: [active(2)] } });
  for (const path of ['/user/memberships', '/plans']) {
    b.state.status = { [path]: 503 };
    assert.deepEqual(await b.check(), { result: 'waiting' });
  }
  b.state.status = {}; b.state.offline = true;
  assert.deepEqual(await b.check(), { result: 'waiting' });
});

test('a refused key or an unexpected answer is an error, never a token', async () => {
  for (const path of ['/user/memberships', '/plans', '/auth/access-grant/ver%2Fif%3Bier.1/check']) {
    assert.deepEqual(await setup({ thangs: { userPlans: [active(2)], status: { [path]: 401 } } }).check(), { result: 'error' });
  }
  for (const thangs of [{ status: { '/auth/initiate': 401 } }, { url: 'javascript:alert(1)' }]) {
    const res = await setup({ thangs }).start();
    assert.equal(res.status, 502);
    assert.ok(!(await res.text()).includes(KEY));
  }
});

test('websites, wrong requests, too many requests and a missing key are refused before Thangs is asked', async () => {
  const b = setup();
  assert.equal((await b.go('/thangs/start', { method: 'POST', headers: { Origin: 'https://evil.example' } })).status, 403);
  assert.equal((await b.go('/thangs/start')).status, 405);
  assert.equal((await b.go('/thangs/check', { method: 'POST', body: 'x' })).status, 400);
  assert.equal((await setup({ env: { SESSION_SECRET: ENV.SESSION_SECRET } }).start()).status, 503);
  const busy = setup({ env: { ...ENV, LOGIN_LIMITER: { limit: async () => ({ success: false }) } } });
  assert.equal((await busy.start()).status, 429);
  assert.deepEqual([...b.calls, ...busy.calls], []);
});
