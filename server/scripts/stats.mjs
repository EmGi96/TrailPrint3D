// Prints the login and download totals (src/index.ts count()).
//
//   npm run stats                 last 30 days, remote database
//   npm run stats -- --days 90
//   npm run stats -- --local      `npm run dev`'s local database

import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const args = process.argv.slice(2);
const local = args.includes('--local');
const daysArg = args.indexOf('--days');
const days = Math.max(1, Math.min(3650, Number(daysArg >= 0 ? args[daysArg + 1] : 30) || 30));
const wrangler = fileURLToPath(new URL('../node_modules/wrangler/bin/wrangler.js', import.meta.url));

function query(sql) {
  const out = execFileSync(process.execPath, [wrangler, 'd1', 'execute', 'tp3d-blender-premium-stats',
    local ? '--local' : '--remote', '--json', '--command', sql], { encoding: 'utf8' });
  return JSON.parse(out)[0]?.results ?? [];
}

const since = `date('now', '-${days - 1} days')`;
console.log(`\nTotals, last ${days} days:`);
console.table(query(`SELECT event, detail, SUM(n) AS total FROM counts WHERE day >= ${since}
  GROUP BY event, detail ORDER BY event, total DESC`));
console.log('Per day:');
console.table(query(`SELECT day,
  SUM(CASE WHEN event = 'login_start' THEN n ELSE 0 END) AS login_started,
  SUM(CASE WHEN event = 'login_ok' THEN n ELSE 0 END) AS logged_in,
  SUM(CASE WHEN event = 'login_ok' AND detail = 'free' THEN n ELSE 0 END) AS logged_in_from_free,
  SUM(CASE WHEN event = 'login_not_patron' THEN n ELSE 0 END) AS not_patron,
  SUM(CASE WHEN event = 'login_error' THEN n ELSE 0 END) AS errors,
  SUM(CASE WHEN event = 'download' THEN n ELSE 0 END) AS downloads,
  SUM(CASE WHEN event = 'overture_map' THEN n ELSE 0 END) AS overture_maps,
  SUM(CASE WHEN event = 'overture_limit' THEN n ELSE 0 END) AS overture_limited
  FROM counts WHERE day >= ${since} GROUP BY day ORDER BY day DESC`));
