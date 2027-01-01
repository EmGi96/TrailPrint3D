const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {spawnSync} = require('node:child_process');
const {test} = require('node:test');
const {pages, renderPage} = require('./picker_ui_fixture.cjs');
const root = path.resolve(__dirname, '..');

test('every shared JavaScript asset parses', () => {
    const dir = path.join(root, 'TrailPrint3D', 'assets');
    for (const file of fs.readdirSync(dir).filter(file => file.endsWith('.js'))) {
        assert.doesNotThrow(() => new vm.Script(fs.readFileSync(path.join(dir, file), 'utf8'), {filename: file}));
    }
});

for (let index = 0; index < pages.length; index++) {
    test(pages[index] + ' has valid scripts and shared UI contracts', {skip: !fs.existsSync(path.join(root, 'TrailPrint3D', pages[index]))}, () => {
        const html = renderPage(index, 12345);
        const executable = html.replace(/\/\*[\s\S]*?\*\/|^\s*\/\/.*$/gm, '');
        assert.equal(/__[A-Z_]+__/.test(executable), false, 'All executable template tokens must be replaced');
        assert.match(html, /<html lang="en">/);
        assert.match(html, /name="viewport"/);
        assert.match(html, /class="skip-link"/);
        assert.match(html, /id="status" role="status"/);
        assert.match(html, /function tp3dAlert/);
        const markup = html.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '');
        assert.equal(/<[a-z]+>\s*class=/.test(markup), false, 'Attributes must stay inside tags');
        for (const match of markup.matchAll(/\bstyle="([^"]*)"/g)) {
            assert.match(match[1], /^display\s*:\s*none\s*;?$/, 'Only runtime visibility should remain inline');
        }
        const ids = [...markup.matchAll(/\bid="([^"]*)"/g)].map(match => match[1]);
        assert.equal(new Set(ids).size, ids.length, 'DOM IDs must stay unique');
        for (const match of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
            if (/type="importmap"/.test(match[1])) { assert.doesNotThrow(() => JSON.parse(match[2])); continue; }
            if (/type="module"/.test(match[1])) {
                const result = spawnSync(process.execPath, ['--check', '--input-type=module'], {input: match[2], encoding: 'utf8'});
                assert.equal(result.status, 0, result.stderr);
            } else assert.doesNotThrow(() => new vm.Script(match[2], {filename: pages[index]}));
        }
    });
}

for (const file of ['medalHolderGenerator', 'backplateGenerator', 'postProcessGenerator']) {
    test(file + ' shares its settings with the 3MF addon button', () => {
        // A variable of a module script is invisible to threemf_promo.js.
        const html = fs.readFileSync(path.join(root, 'TrailPrint3D', 'generators', file + '.html'), 'utf8');
        const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
        for (const token of ['__SETTINGS_STATE_JS__', '__PORT__']) {
            const script = scripts.find(match => match[2].includes(token));
            assert.ok(script, token);
            assert.doesNotMatch(script[1], /type="module"/, token);
        }
    });
}

test('theme has readable text and action contrast', () => {
    const css = fs.readFileSync(path.join(root, 'TrailPrint3D', 'assets', 'picker_common.css'), 'utf8');
    const tokens = Object.fromEntries([...css.matchAll(/--([\w-]+):\s*(#[\da-f]{6});/gi)].map(match => [match[1], match[2]]));
    function luminance(hex) {
        const rgb = hex.slice(1).match(/../g).map(value => parseInt(value, 16) / 255)
            .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
        return rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722;
    }
    function contrast(a, b) {
        const values = [luminance(tokens[a]), luminance(tokens[b])].sort((x, y) => y - x);
        return (values[0] + 0.05) / (values[1] + 0.05);
    }
    for (const text of ['text-primary', 'text-secondary', 'text-muted']) {
        for (const surface of ['surface-base', 'surface-panel', 'surface-field']) {
            assert.ok(contrast(text, surface) >= 4.5, text + ' on ' + surface);
        }
    }
    assert.ok(contrast('text-primary', 'accent') >= 4.5, 'Primary action text');
    assert.ok(contrast('text-primary', 'send-action') >= 4.5, 'Send to Blender text');
    assert.ok(contrast('text-primary', 'send-action-hover') >= 4.5, 'Send to Blender hover text');
});

function pickerUi() {
    const context = vm.createContext({document: {addEventListener() {}, querySelectorAll: () => []}, window: {}, console});
    const source = fs.readFileSync(path.join(root, 'TrailPrint3D', 'assets', 'picker_ui.js'), 'utf8');
    // Only the trail helpers: the rest needs a real page.
    const start = source.indexOf('function tp3dUnbrokenLonCut'), end = source.indexOf('// Two-choice dialog.');
    vm.runInContext(source.slice(start, end), context);
    return context;
}

test('boundaries on both sides of the 180 degree meridian are joined', () => {
    const ui = pickerUi();
    const box = (west, east) => [[[west, -17], [east, -17], [east, -16], [west, -17]]];
    const fiji = {type: 'Feature', properties: {coordinates: [[-179, 0]]},
        geometry: {type: 'MultiPolygon', coordinates: [box(177, 180), box(-180, -179)]}};
    const joined = JSON.parse(JSON.stringify(ui.tp3dUnbrokenGeojson(fiji)));
    assert.deepEqual(joined.geometry.coordinates, [box(177, 180), box(180, 181)]);
    assert.deepEqual(joined.properties, fiji.properties);
    const austria = {type: 'Polygon', coordinates: box(10, 11)};
    assert.equal(ui.tp3dUnbrokenGeojson(austria), austria);
    assert.equal(ui.tp3dUnbrokenLonCut([-180, -60, 60, 180]), null);
});

test('two different trails with one name are told apart', () => {
    const ui = pickerUi();
    assert.equal(ui.tp3dTrailName('activity.gpx', '/a', [], ['/a']), 'activity.gpx');
    assert.equal(ui.tp3dTrailName('activity.gpx', '/b', ['activity.gpx'], ['/a', '/b']), 'activity (2).gpx');
    assert.equal(ui.tp3dTrailName('activity.gpx', '/c', ['activity.gpx', 'activity (2).gpx'], ['/a', '/b', '/c']), 'activity (3).gpx');
    // The same file again.
    assert.equal(ui.tp3dTrailName('activity.gpx', '/a', ['activity.gpx'], ['/a', '/a']), 'activity.gpx');
});
