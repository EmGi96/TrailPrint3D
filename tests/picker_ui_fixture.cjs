// Browser-only fixture: no Blender state, generation, or user files are changed.
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const root = path.resolve(__dirname, '..');
const addon = path.join(root, 'TrailPrint3D');
const pages = [
    'generators/map_generator.html',
    'generators/puzzleGenerator.html',
    'generators/medalHolderGenerator.html',
    'generators/backplateGenerator.html',
    'premium/generators/map_generator_pe.html',
    'premium/generators/puzzleGenerator_pe.html',
    'premium/generators/multitile_generator.html',
    'premium/generators/slidingPuzzleGenerator.html'
];
const assets = {
    COMMON_CSS: 'picker_common.css', PICKER_UI_JS: 'picker_ui.js',
    MAP_INIT_JS: 'map_init.js', LOCATION_PANEL_JS: 'location_panel.js',
    ELEMENT_STATUS_JS: 'element_status.js', SETTINGS_MODAL_JS: 'settings_modal.js',
    HISTORY_PANEL_JS: 'history_panel.js', RECT_EDITOR_JS: 'rect_editor.js',
    PREFETCH_JS: 'prefetch_layer.js', DRAWN_ELEMENTS_JS: 'drawn_elements.js', SHAPE_EXTRAS_JS: 'shape_extras.js',
    TUTORIAL_JS: 'tutorial.js', MAP_TUTORIALS_JS: 'map_tutorials.js',
    EXPORT_FOLDER_JS: 'export_folder.js', MULTITILE_TUTORIALS_JS: 'multitile_tutorials.js',
    THREEMF_PROMO_JS: 'threemf_promo.js', TRANSLATE_JS: 'translate.js', PREVIEW_LIGHTING_JS: 'preview_lighting.js'
};
const elementStates = Object.fromEntries([
    'water', 'forest', 'roads', 'city', 'greenspace', 'farmland',
    'scree', 'glacier', 'buildings', 'ocean'
].map(key => [key, true]));
const icon = '<svg viewBox="0 0 20 20" aria-hidden="true"><path fill="currentColor" d="M2 2h16v16H2z"/></svg>';
const settingsState = {elementMode: 'PAINT', scaleElevation: 1, minThickness: 2, elementSource: 'OSM', api: 'MAPTERHORN', disableCache: false, texIncludeTrail: false, texResolution: 2048};
const advancedSettings = {_compositeMaster: {water: true, roads: true}, colWPondsActive: true, elSResidentialActive: true, toleranceElements: 0.12, elORdpEpsilon: 0};
function renderPage(index, port) {
    const tokens = {
        PORT: port, OBJSIZE: 100, DEM_BOUNDS_JS: 'var DEM_BOUNDS = null;',
        ELEMENT_ICONS_JS: 'var ELEMENT_ICONS = ' + JSON.stringify(Object.fromEntries(Object.keys(elementStates).map(key => [key, icon]))) + ';',
        ELEMENT_STATES_JS: 'var ELEMENT_STATES = ' + JSON.stringify(elementStates) + ';',
        ELEMENT_SOURCE_JS: 'var ELEMENT_SOURCE = "OSM"; var BUILDINGS_LIMIT_KM = 30;',
        SETTINGS_STATE_JS: 'var SETTINGS_STATE = ' + JSON.stringify(settingsState) + ';',
        ADVANCED_SETTINGS_STATE_JS: 'var ADVANCED_SETTINGS_STATE = ' + JSON.stringify(advancedSettings) + ';',
        COLOR_STYLES_JS: 'var TP3D_COLOR_STYLES = ' + JSON.stringify({builtIn: [], user: [], currentStyle: '', currentColors: {}, isModified: false}) + ';'
    };
    for (const [token, file] of Object.entries(assets)) {
        tokens[token] = fs.readFileSync(path.join(addon, 'assets', file), 'utf8');
    }
    // Draw mode comes with Premium.
    const draw = names => names.map(name => path.join(addon, 'premium', 'assets', name)).filter(file => fs.existsSync(file))
        .map(file => fs.readFileSync(file, 'utf8')).join('\n');
    tokens.DRAW_MODE_CSS = draw(['draw_mode.css']);
    tokens.DRAW_MODE_JS = draw(['draw_geometry.js', 'draw_mode.js']);
    // Same as picker_server.py: the sidebar's top row before picker_ui.js.
    // map_file.js comes first, like in picker_server's _PICKER_UI_JS_PATHS.
    tokens.PICKER_UI_JS = fs.readFileSync(path.join(addon, 'assets', 'map_file.js'), 'utf8') + '\n' + tokens.PICKER_UI_JS;
    tokens.PICKER_UI_JS = fs.readFileSync(path.join(addon, 'assets', 'site_menu.js'), 'utf8') + '\n' + tokens.PICKER_UI_JS;
    // Same as picker_server.py: the Elements tab before settings_modal.js.
    tokens.SETTINGS_MODAL_JS = fs.readFileSync(path.join(addon, 'assets', 'elements_tab.js'), 'utf8') + '\n' + tokens.SETTINGS_MODAL_JS;
    // Same as picker_server.py: the satellite background before map_init.js.
    tokens.MAP_INIT_JS = fs.readFileSync(path.join(addon, 'assets', 'mapterhorn_layer.js'), 'utf8') + '\n' + tokens.MAP_INIT_JS;
    // Same as picker_server.py: the drawn area's helpers around rect_editor.js.
    tokens.RECT_EDITOR_JS = ['area_dimensions.js', 'area_snapping.js', 'area_rotation.js', 'rect_editor.js', 'trail_lines.js']
        .map(file => fs.readFileSync(path.join(addon, 'assets', file), 'utf8')).join('\n');
    // Same as picker_server.py: the generated icon outlines ride along.
    tokens.SHAPE_EXTRAS_JS = fs.readFileSync(path.join(addon, 'assets', 'text_icons.js'), 'utf8') + '\n' + tokens.SHAPE_EXTRAS_JS;
    const look = ['fonts.css', 'look.css', 'elements_tab.css', 'drawn_elements.css'].map(name => fs.readFileSync(path.join(addon, 'assets', 'look', name), 'utf8')).join('');
    return fs.readFileSync(path.join(addon, pages[index]), 'utf8')
        .replace('</head>', () => '<style id="tp3d-look">' + look + '</style></head>')
        .replace(/__([A-Z_]+)__/g, (match, token) => {
            if (!(token in tokens)) throw new Error('Unknown template token: ' + token);
            return tokens[token];
        });
}
function startFixture(port = 0) {
    const server = http.createServer((request, response) => {
        const url = new URL(request.url, 'http://localhost');
        if (url.pathname === '/page') {
            const index = Number(url.searchParams.get('index'));
            if (!Number.isInteger(index) || index < 0 || index >= pages.length) {
                response.writeHead(400).end('Invalid page index');
                return;
            }
            response.writeHead(200, {'Content-Type': 'text/html; charset=utf-8'});
            response.end(renderPage(index, server.address().port).replace('</body>', '<script src="/checks.js"></script></body>'));
            return;
        }
        const asset = url.pathname.match(/^\/(picture|look)\/([\w/.-]+)$/);
        if (asset && !asset[2].includes('..')) {
            const file = path.join(addon, 'assets', asset[1] === 'look' ? 'look/' + asset[2] : 'pictures/' + asset[2] + '.webp');
            response.writeHead(200, {'Content-Type': asset[2].endsWith('.svg') ? 'image/svg+xml' : asset[1] === 'look' ? 'font/woff2' : 'image/webp'});
            response.end(fs.readFileSync(file));
            return;
        }
        if (url.pathname === '/checks.js') {
            response.writeHead(200, {'Content-Type': 'text/javascript'});
            response.end(fs.readFileSync(path.join(__dirname, 'picker_ui_browser_checks.js')));
            return;
        }
        if (url.pathname === '/get_history') {
            if (url.searchParams.has('fail')) {
                response.writeHead(503).end('Fixture failure');
                return;
            }
            response.writeHead(200, {'Content-Type': 'application/json'});
            response.end(JSON.stringify([
                {id: 'fixture-1', timestamp: 1750000000, summary: 'Lake district, 100 mm', settings: {coords: {north: 47, south: 46, east: 8, west: 7}}},
                {id: 'fixture-2', timestamp: 1749999999, summary: 'Lake district, 120 mm', settings: {coords: {north: 47, south: 46, east: 8, west: 7}}}
            ]));
            return;
        }
        let data = {};
        if (url.pathname === '/get_existing_maps' || url.pathname === '/get_existing_trails' || url.pathname === '/delete_history_entry') data = [];
        else if (url.pathname === '/get_source_state') data = {elementSource: 'OSM', elementStates, settingsState, advancedSettings};
        else if (url.pathname === '/prefetch_status' || url.pathname === '/model_preview_status') data = {status: 'idle', version: 0};
        response.writeHead(200, {'Content-Type': 'application/json'});
        response.end(JSON.stringify(data));
    });
    server.listen(port, '127.0.0.1', () => console.log('Picker UI fixture: http://127.0.0.1:' + server.address().port + '/page?index=0'));
    return server;
}
module.exports = {pages, renderPage, startFixture};
if (require.main === module) startFixture(Number(process.argv[2]) || 0);
