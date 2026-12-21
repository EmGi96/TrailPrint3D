// Uploads a Premium addon zip (the addon repo's build.py makes it:
// Downloads/TrailPrint3D_Patreon_<version>.zip) to the private R2 bucket the
// Worker serves it from (/download, logged-in patrons only).
//
//   npm run upload -- C:\Users\you\Downloads\TrailPrint3D_Patreon_4-10.zip
//   npm run upload -- <zip> --local     (`npm run dev`'s local bucket)
//
// The version comes from the zip's own blender_manifest.toml. The zip goes up
// first, then premium/latest.json, which points the Worker at it, so a
// download never sees a half-uploaded file. Older zips stay in the bucket.

import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { strFromU8, unzipSync } from 'fflate';

const BUCKET = 'tp3d-blender-premium';
const args = process.argv.slice(2);
const local = args.includes('--local');
const zipPath = args.find((a) => !a.startsWith('--'));
if (!zipPath) {
  console.error('Usage: npm run upload -- <TrailPrint3D_Patreon_x-yz.zip> [--local]');
  process.exit(1);
}

const zip = readFileSync(resolve(zipPath));
const files = unzipSync(new Uint8Array(zip), {
  filter: (f) => f.name === 'TrailPrint3D/blender_manifest.toml' || f.name === 'TrailPrint3D/premium/operators_pe.py'
    || f.name === 'TrailPrint3D/constants.py',
});
const manifest = files['TrailPrint3D/blender_manifest.toml'];
if (!manifest) {
  console.error('Not an addon zip: TrailPrint3D/blender_manifest.toml is missing.');
  process.exit(1);
}
if (!files['TrailPrint3D/premium/operators_pe.py']) {
  console.error('This is the free build (no premium/ folder). Upload the Patreon zip.');
  process.exit(1);
}
// build.py's "Premium" zip has the update checker off, which also hides the
// Patreon login: patrons who installed it would never hear of an update again.
const constants = files['TrailPrint3D/constants.py'];
const checker = constants && strFromU8(constants).match(/^ENABLE_UPDATE_CHECKER\s*=\s*(\w+)/m)?.[1];
if (checker !== 'True') {
  console.error('This zip has the update checker turned off (the Premium build). Upload the Patreon zip.');
  process.exit(1);
}
const version = strFromU8(manifest).match(/^version\s*=\s*"(\d+\.\d+\.\d+)"/m)?.[1];
if (!version) {
  console.error('No version found in blender_manifest.toml.');
  process.exit(1);
}

const key = `premium/TrailPrint3D_Premium_${version}.zip`;
const tmp = mkdtempSync(join(tmpdir(), 'tp3d-premium-'));
const latestFile = join(tmp, 'latest.json');
writeFileSync(latestFile, JSON.stringify({ version, key }));

const wrangler = fileURLToPath(new URL('../node_modules/wrangler/bin/wrangler.js', import.meta.url));

function put(objectKey, file, contentType) {
  // Node runs wrangler directly (no shell), so paths with spaces stay intact.
  execFileSync(process.execPath, [wrangler, 'r2', 'object', 'put', `${BUCKET}/${objectKey}`, '--file', file,
    '--content-type', contentType, local ? '--local' : '--remote'], { stdio: 'inherit' });
}

try {
  console.log(`Uploading Premium addon v${version} (${(zip.length / 1e6).toFixed(1)} MB) to the ${local ? 'local' : 'remote'} bucket…`);
  put(key, resolve(zipPath), 'application/zip');
  put('premium/latest.json', latestFile, 'application/json');
  console.log(`Done. Patrons can now install v${version} from Blender.`);
} finally {
  rmSync(tmp, { recursive: true, force: true });
}
