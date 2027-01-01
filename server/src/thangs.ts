// Thangs login, next to the Patreon login (index.ts). It gives the same token.
// The same rules as the web app's worker/thangs.ts:
//
// 1. Blender asks /thangs/start, which gets a one-time sign-in address and code
//    from Thangs. Blender opens the address in the browser and keeps the code.
// 2. The visitor logs in at Thangs and clicks Allow. Thangs doesn't send the
//    browser back, so Blender asks /thangs/check with the code every few seconds.
// 3. Once allowed, the Worker gets a user token, asks Thangs which of EmGi's
//    plans this account is on, then forgets the token and the answer. Every
//    plan that costs money includes Premium, a free one doesn't (EmGi).
//    Thangs only names memberships: whoever bought the addon once isn't found.
//
// Thangs' documentation: https://thangs3d.github.io/thangs-api-examples/

export interface ThangsEnv {
  THANGS_API_KEY?: string;
  THANGS_OWNER_ID?: string;
}

const API = 'https://production-api.thangs.com/public';
/** Thangs keeps a membership active for "a short grace period" after periodEnd without naming its length. */
const GRACE_MS = 7 * 24 * 3600 * 1000;

function ask(env: ThangsEnv, path: string, init: { method?: string; userToken?: string } = {}): Promise<Response> {
  return fetch(API + path, {
    method: init.method ?? 'GET',
    headers: {
      Authorization: `Bearer ${env.THANGS_API_KEY!.trim()}`,
      Accept: 'application/json',
      'User-Agent': 'TrailPrint3D-Blender-Premium',
      ...(init.userToken && { 'x-thangs-user-token': init.userToken }),
    },
    signal: AbortSignal.timeout(10_000),
  });
}

interface Membership { id?: number | string; status?: string; periodEnd?: string }

interface Plan { id?: number | string; monthlyPrice?: number | null; annualPrice?: number | null }

/** Memberships that still run. Not decided by endDate: a cancelled one has it but runs on until periodEnd. */
function running(memberships: Membership[]): Membership[] {
  return memberships.filter((m) => m.status === 'active' && Date.parse(m.periodEnd ?? '') + GRACE_MS > Date.now());
}

const costsMoney = (plan: Plan) => Number(plan.monthlyPrice) > 0 || Number(plan.annualPrice) > 0;

/** A new login: the address to open and the code to ask with. Throws when Thangs refuses. */
export async function startThangs(env: ThangsEnv): Promise<{ url: string; code: string }> {
  const res = await ask(env, '/auth/initiate', { method: 'POST' });
  if (!res.ok) throw new Error(`initiate ${res.status}`);
  const { authenticateUrl, verifierCode } = await res.json() as { authenticateUrl?: string; verifierCode?: string };
  if (!verifierCode || !authenticateUrl || new URL(authenticateUrl).protocol !== 'https:') throw new Error('unexpected initiate answer');
  return { url: authenticateUrl, code: verifierCode };
}

export type ThangsResult = 'waiting' | 'ok' | 'not_member';

async function result(code: string, env: ThangsEnv): Promise<ThangsResult> {
  // Busy or briefly down: Blender asks again.
  const later = (res: Response) => res.status === 429 || res.status >= 500;

  const grant = await ask(env, `/auth/access-grant/${encodeURIComponent(code)}/check`);
  if (grant.status === 404 || later(grant)) return 'waiting'; // 404: not allowed yet
  if (!grant.ok) throw new Error(`access grant ${grant.status}`);
  const { userId, userToken } = await grant.json() as { userId?: string; userToken?: string };
  if (!userToken) throw new Error('no user token');
  if (env.THANGS_OWNER_ID && String(userId) === env.THANGS_OWNER_ID.trim()) return 'ok';

  const res = await ask(env, '/user/memberships', { userToken });
  if (later(res)) return 'waiting';
  if (!res.ok) throw new Error(`memberships ${res.status}`);
  const { userPlans } = await res.json() as { userPlans?: Membership[] };
  if (!Array.isArray(userPlans)) throw new Error('no membership list');
  const memberships = running(userPlans);
  if (!memberships.length) return 'not_member';

  // Asked at each login, so a new plan or price counts at once.
  const planRes = await ask(env, '/plans');
  if (later(planRes)) return 'waiting';
  if (!planRes.ok) throw new Error(`plans ${planRes.status}`);
  const { plans } = await planRes.json() as { plans?: Plan[] };
  if (!Array.isArray(plans)) throw new Error('no plan list');
  const paid = new Set(plans.filter(costsMoney).map((p) => String(p.id)));
  return memberships.some((m) => paid.has(String(m.id))) ? 'ok' : 'not_member';
}

/** How the login with *code* stands. Throws when Thangs refuses. */
export async function checkThangs(code: string, env: ThangsEnv): Promise<ThangsResult> {
  try {
    return await result(code, env);
  } catch (err) {
    // No connection or no answer in time: Blender asks again.
    if (err instanceof TypeError || (err instanceof Error && err.name === 'TimeoutError')) return 'waiting';
    throw err;
  }
}
