// The Settings popup's Elements tab: a list of all elements, and beside it the
// settings of the one selected. In a narrow window the list comes first and the
// settings open over it. Served together with settings_modal.js (picker_server.py),
// so it uses that file's globals.
var TP3D_EL_SEM = 'SINGLECOLORMODE_REMESH', TP3D_EL_MEM = 'MULTI_EXTRUDER';
var TP3D_EL_BADGES = { PAINT: 'Paint', RAISED: 'Raised', SINGLECOLORMODE_REMESH: 'Single', MULTI_EXTRUDER: 'Multi' };
var TP3D_EL_MODE_NAMES = { PAINT: 'Paint', RAISED: 'Raised', SINGLECOLORMODE_REMESH: 'Single Extruder', MULTI_EXTRUDER: 'Multi Extruder' };
var TP3D_EL_HOWTO = 'https://trailprint3d.com/images/howto/';

function tp3dElNum(key, label, unit, step, min, help, image, when) {
    return { type: 'number', key: key, label: label, unit: unit, step: step, min: min, help: help, image: image, when: when };
}
function tp3dElSwitch(key, label, help, image, when) {
    return { type: 'switch', key: key, label: label, help: help, image: image, when: when };
}
// One for all elements, water and ESA WorldCover included (utils/min_area.py).
function tp3dElMinAreaRow() {
    return Object.assign(tp3dElNum('elMinArea', 'Smallest area', 'mm²', 0.5, 0,
        'Patches of an element smaller than this on the print are left out. With Minimum part width, it counts for the finished pieces, and holes smaller than this are closed. Shared by all elements.',
        'ElementTreshold.webp'), { shared: 'for all elements' });
}
function tp3dElState(key) { return ADVANCED_SETTINGS_STATE[key]; }
function tp3dElNotEsa() { return !tp3dIsWorldCover(); }

// kind: which print modes it can have. own: the name in its own settings (utils/own_modes.py).
// flags: its boxes in the Extras group (element_status.js).
var TP3D_ELEMENTS = {
    water: { name: 'Water', desc: 'Lakes, rivers and the sea', color: '#6aaede', kind: 'area', own: 'Water',
        groups: [['Include', [['colWPondsActive', 'Ponds & lakes'], ['colWSmallRiversActive', 'Small rivers'], ['colWBigRiversActive', 'Big rivers'], ['elOActive', 'Ocean']]]],
        rows: [
            tp3dElNum('colWStreamWidth', 'River width', '×', 0.1, 0.1, 'Makes rivers wider or narrower than normal.', null,
                function() { return tp3dElNotEsa() && (tp3dElFlag('water', 'colWSmallRiversActive') || tp3dElFlag('water', 'colWBigRiversActive')); }),
            tp3dElNum('elOMinIslandArea', 'Smallest island', 'mm²', 0.5, 0, 'Islands smaller than this on the print get the color of the sea.', null,
                // ESA WorldCover has no Ocean switch: its sea is part of the water.
                function() { return !tp3dElNotEsa() || tp3dElFlag('water', 'elOActive'); }),
            Object.assign(tp3dElNum('elORdpEpsilon', 'Simplify coastline', '', 0.01, 0, 'Higher values give a smoother coast with less detail. 0 is automatic.', 'CoastlineSimplify.webp',
                function() { return tp3dElNotEsa() && tp3dElFlag('water', 'elOActive'); }), { max: 2, decimals: 3 }),
            tp3dElSwitch('colWFlattenTop', 'Flat surface', 'Levels each lake, because the height data is often uneven there.', 'FlatttenWater.webp'),
            tp3dElNum('colWInsert', 'Sink into the map', 'mm', 0.1, 0, 'Sets the water lower than the land around it.', 'WaterInsert.webp')
        ] },
    forest: { name: 'Forest', desc: 'Woods and tree-covered areas', color: '#7fb579', kind: 'area', own: 'Forest', rows: [
        tp3dElSwitch('elTActive', 'Real trees', 'Also downloads single trees, so the Trees tool in Post-processing plants them where they stand. Maps up to 6 km across.', null, tp3dElNotEsa)
    ] },
    scree: { name: 'Scree', desc: 'Bare rock and loose stone', color: '#c4b8a8', kind: 'area', own: 'Scree', rows: [] },
    mountain: { name: 'Mountain', desc: 'Bare rock and sparse ground', color: '#c4b8a8', kind: 'area', own: 'Scree', rows: [] },
    city: { name: 'City Boundaries', desc: 'Built-up areas as one surface', color: '#c3a0c3', kind: 'area', own: 'City', rows: [] },
    greenspace: { name: 'Greenspace', desc: 'Parks and meadows', color: '#a5cc7b', kind: 'area', own: 'Greenspace', rows: [] },
    farmland: { name: 'Farmland', desc: 'Fields and farmed land', color: '#dcc977', kind: 'area', own: 'Farmland', rows: [] },
    glacier: { name: 'Glacier', desc: 'Permanent ice and snow', color: '#dfeaf0', kind: 'area', own: 'Glacier', rows: [] },
    buildings: { name: 'Buildings', desc: 'Houses and towers', color: '#e6caaa', kind: 'none', rows: [
        tp3dElNum('elBHeightMultiplier', 'Height', '×', 0.1, 0.01, '1 is the real height, 2 is twice as tall.', 'BuildingsHeight.webp'),
        tp3dElNum('elBMinPrintMM', 'Smallest footprint', 'mm', 0.01, 0, 'Buildings smaller than this on the print are left out.', 'BuildingSizeFootprint.webp')
    ], foot: 'Buildings are printed together with the map, so they have no print mode.' },
    roads: { name: 'Roads', desc: 'Roads, paths and railways', color: '#a9aeb3', kind: 'line', own: 'Roads',
        groups: [
            ['Main roads', [['elSHighwaysActive', 'Highways'], ['elSMajorActive', 'Major roads'], ['elSMinorActive', 'Minor roads']]],
            ['Streets', [['elSResidentialActive', 'Residential'], ['elSServiceActive', 'Service roads'], ['elSPedestrianActive', 'Pedestrian streets'], ['elSFootwayActive', 'Footways']]],
            ['Paths, rail', [['elSCycleBridleActive', 'Cycle & bridle paths'], ['elSTrackActive', 'Tracks'], ['elSPathActive', 'Trails'], ['elSRacewayActive', 'Raceways'], ['elSRailwayActive', 'Railways']]]
        ],
        rows: [
            tp3dElNum('elSMultiplier', 'Width', '×', 0.1, 0.2, 'Makes all roads wider or narrower than normal.'),
            tp3dElSwitch('elSEnforceMinWidth', 'Widen thin roads', 'Brings roads that are too thin to print up to a printable width.', 'RoadWidening.webp'),
            tp3dElSwitch('elSFlush', 'Level with the ground',
                'Roads sit in the map instead of standing on it. Contour Lines, Snow and Color by Height are not available on such maps.', null,
                function(mode) { return mode !== 'PAINT'; }),
            tp3dElNum('elSHeight', function() { return tp3dElState('elSFlush') ? 'Depth' : 'Height'; }, 'mm', 0.05, 0.2,
                'How far roads stand out of the map, or how deep they sit when level with the ground.', 'RoadHeight.webp', function(mode) { return mode !== 'PAINT'; })
        ] },
    ski: { name: 'Ski', desc: 'Slopes, lifts and ski areas', color: '#7ea6ee', kind: 'line', own: 'Ski', flags: ['elXSkiActive', 'elXSkiAreaActive'],
        groups: [['Include', [['elXSkiActive', 'Slopes & lifts'], ['elXSkiAreaActive', 'Ski areas']]]],
        rows: [
            tp3dElSwitch('elXSkiDifficulty', 'Color by difficulty', 'Green, blue, red, black and orange slope lines. Off prints them all blue. Slopes mapped as areas come with Ski areas and are always gray.', 'SkiSlopeColorByDifficulty.webp', tp3dElSlopes),
            tp3dElSwitch('elXSkiUnion', 'Combine ski parts into one object', 'Slopes, lifts and ski areas are one piece that keeps their colors, with a gap only to the map. Needs a multi-color printer.', tp3dPictureUrl('howto/CombineSkiParts'),
                function(mode) { return mode === TP3D_EL_SEM && (tp3dElSlopes() || tp3dElFlag('extras', 'elXSkiAreaActive')); }),
            tp3dElSwitch('elXSkiGaps', 'Fill tiny gaps between slopes', 'Gaps between slopes and lifts too small to print take the color of the slope beside them. Off keeps every gap. Minimum part width sets how small.', null,
                function(mode) { return mode === TP3D_EL_SEM && tp3dElSlopes() && ADVANCED_SETTINGS_STATE.elMinPartWidth > 0 && tp3dElOnMapGenerator(); }),
            tp3dElNum('ownSkiWidth', 'Line width', 'mm', 0.1, 0.1, 'Printed width of slopes and lifts.', null, tp3dElSlopes),
            tp3dElNum('ownSkiHeight', 'Height', 'mm', 0.05, 0, 'How far slopes and lifts stand above the ground.', null, tp3dElSlopes)
        ] },
    plaza: { name: 'Squares', desc: 'Paved squares, on maps up to 25 km', color: '#cdbfa6', kind: 'area', own: 'Plaza', flags: ['elXPlazaActive'], rows: [] },
    beach: { name: 'Beaches', desc: 'Beach and sand', color: '#f2d98a', kind: 'area', own: 'Beach', flags: ['elXBeachActive'], rows: [] },
    golf: { name: 'Golf courses', desc: 'Whole golf courses', color: '#9fdc78', kind: 'area', own: 'Golf', flags: ['elXGolfActive'], rows: [] },
    sports: { name: 'Sports fields', desc: 'Pitches and running tracks', color: '#e08e79', kind: 'area', own: 'Sports', flags: ['elXSportsActive'], rows: [] },
    runway: { name: 'Runways', desc: 'Airport runways at their real width', color: '#b4b4b4', kind: 'line', own: 'Runway', flags: ['elXRunwayActive'], rows: [
        tp3dElNum('ownRunwayWidth', 'Smallest width', 'mm', 0.1, 0.1, 'Runways are never printed thinner than this.'),
        tp3dElNum('ownRunwayHeight', 'Height', 'mm', 0.05, 0, 'How far runways stand above the ground.')
    ] },
    wall: { name: 'City walls', desc: 'Historic town walls', color: '#b8a68e', kind: 'line', own: 'Wall', flags: ['elXCityWallActive'], rows: [
        tp3dElNum('elXWallMultiplier', 'Width', '×', 0.5, 0.1, '1 is the real width. Maps of large areas need more, because real walls are thin.'),
        tp3dElNum('ownWallHeight', 'Height', 'mm', 0.05, 0, 'How far the walls stand above the ground.')
    ] }
};
var TP3D_EL_MORE = ['farmland', 'ski', 'plaza', 'beach', 'golf', 'sports', 'runway', 'wall'];
// Icons the element strip has none of (24 x 24, drawn as lines).
var TP3D_EL_LINE_ICONS = {
    all: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4',
    ski: 'M3 9l17 8.5c1 .5 1.5 0 1.5-1M9 12l3-4-3.5-2.5M12 8l3 3M15.500 4.500h.01',
    plaza: 'M4 4h16v16H4zM4 12h16M12 4v16',
    beach: 'M4 20h16M12 20L10 9M3 11c1-5 6-8 13-5-4 1-9 3-13 5z',
    golf: 'M9 20V4l8 3.5-8 3.5M5 20h11',
    sports: 'M3 6h18v12H3zM12 6v12M12 9.500a2.500 2.500 0 1 0 .01 0',
    runway: 'M8 3L5 21M16 3l3 18M12 4v3M12 11v3M12 18v3',
    wall: 'M4 20V7h3v3h3V7h4v3h3V7h3v13zM10 20v-4h4v4',
    custom: 'M12 5v14M5 12h14'
};

// What is open. Kept while the tab is rebuilt (source switch, history).
// choosing: the element whose print modes were opened with "Change only …".
var TP3D_EL_VIEW = { selected: 'all', detail: false, more: false, ski: null, choosing: null };
var tp3dElRender = null;

// ── Reading and changing the settings ───────────────────────────────────
function tp3dElFlag(composite, flag) {
    var on = tp3dCompositeIsActive(composite);
    return !!(on ? ADVANCED_SETTINGS_STATE : (ADVANCED_SETTINGS_STATE._compositeRemembered || {})[composite] || {})[flag];
}
function tp3dElSlopes() { return tp3dElFlag('extras', 'elXSkiActive'); }
function tp3dElSend(key, value) {
    ADVANCED_SETTINGS_STATE[key] = value;
    tp3dSendAdvancedUpdate(key, value);
    tp3dRefreshMapTabVisibility(); // other tabs' settings can depend on it
}
function tp3dElCustomIndex(id) { return /^custom\d$/.test(id) ? +id.slice(6) - 1 : -1; }

function tp3dElDef(id) {
    var i = tp3dElCustomIndex(id);
    if (i < 0) return TP3D_ELEMENTS[id];
    var slot = tp3dCustomOsmState().slots[i];
    var line = slot.geometry === 'LINE';
    return { name: slot.name || 'Custom ' + (i + 1), desc: 'Your own OpenStreetMap tags', color: slot.color || '#c98bd0', kind: line ? 'line' : 'area', slot: slot, index: i, rows: [
        { type: 'text', key: 'name', label: 'Name', help: 'Shown in the list and in the file names.', placeholder: 'Custom ' + (i + 1) },
        { type: 'tags', key: 'tags', label: 'Tags', help: 'One rule per line; what matches any line is included. A comma means both: leisure=pitch, sport=tennis. Several values: landuse=vineyard|orchard.' },
        { type: 'color', key: 'color', label: 'Color', help: 'The color of this element.' },
        { type: 'select', key: 'geometry', label: 'Print as', options: [['AREA', 'Areas'], ['LINE', 'Lines']],
          help: 'Areas for surfaces such as vineyards. Lines for fences, power lines and the like: strips of a fixed width.' },
        // Open ways of an area element become lines, too.
        Object.assign(tp3dElNum('width', 'Line width', 'mm', 0.1, 0.1, line ? 'Printed width of the lines.' : 'Printed width of thin parts that are mapped as a line.'), { max: 10 })
    ].concat(line ? [tp3dElNum('height', 'Height', 'mm', 0.05, 0, 'How far the lines stand above the ground.')] : []) };
}
/** The elements the current source has: [main, more, custom]. */
function tp3dElIds() {
    if (tp3dIsWorldCover()) return [LANDCOVER_ELEMENT_ORDER.slice(), [], []];
    var custom = [];
    for (var i = 0; i < tp3dCustomOsmState().count; i++) custom.push('custom' + (i + 1));
    return [
        ['water', 'forest', 'scree', 'glacier', 'city', 'greenspace', 'buildings', 'roads'],
        TP3D_EL_MORE,
        custom
    ];
}
function tp3dElIsOn(id) {
    var i = tp3dElCustomIndex(id), def = i < 0 ? TP3D_ELEMENTS[id] : null;
    if (i < 0 && !def.flags) return !!TP3D_ELEMENT_STATE[id];
    if (!TP3D_ELEMENT_STATE.extras) return false;
    if (i >= 0) return !!ADVANCED_SETTINGS_STATE.elXCustomActive && !!tp3dCustomOsmState().slots[i].enabled;
    return def.flags.some(function(f) { return !!ADVANCED_SETTINGS_STATE[f]; });
}
// Ski, squares, beaches, ... are one group for Blender (Extras), on while any of them is.
function tp3dElSetExtras(flags, on) {
    var all = TP3D_COMPOSITE_FLAGS.extras.subflags;
    if (on && !TP3D_ELEMENT_STATE.extras) {
        // Only this one, not what was on when they were all switched off.
        all.forEach(function(f) { if (flags.indexOf(f) < 0 && ADVANCED_SETTINGS_STATE[f]) tp3dElSend(f, false); });
    }
    flags.forEach(function(f) { tp3dElSend(f, on); });
    var any = all.some(function(f) { return ADVANCED_SETTINGS_STATE[f]; });
    if (any !== !!TP3D_ELEMENT_STATE.extras) tp3dToggleElement('extras');
    else tp3dRepaintCompositeCheckboxes('extras');
}
function tp3dElToggle(id) {
    var on = !tp3dElIsOn(id), i = tp3dElCustomIndex(id);
    if (i >= 0) {
        var st = tp3dCustomOsmState();
        if (on && !(TP3D_ELEMENT_STATE.extras && ADVANCED_SETTINGS_STATE.elXCustomActive)) {
            for (var k = 0; k < st.count; k++) if (k !== i && st.slots[k].enabled) tp3dElSetSlot(k, 'enabled', false);
        }
        tp3dElSetSlot(i, 'enabled', on);
        var any = st.slots.slice(0, st.count).some(function(s) { return s.enabled; });
        if (on || !any) tp3dElSetExtras(['elXCustomActive'], on);
    } else if (id === 'ski') {
        // Slopes or areas or both: as it was before.
        var ticked = TP3D_ELEMENTS.ski.flags.filter(function(f) { return ADVANCED_SETTINGS_STATE[f]; });
        if (ticked.length) TP3D_EL_VIEW.ski = ticked;
        tp3dElSetExtras(on ? TP3D_EL_VIEW.ski || ['elXSkiActive'] : TP3D_ELEMENTS.ski.flags, on);
    } else if (TP3D_ELEMENTS[id].flags) {
        tp3dElSetExtras(TP3D_ELEMENTS[id].flags, on);
    } else {
        tp3dToggleElement(id);
    }
    tp3dRefreshMapTabVisibility(); // the trail's choice can be locked by what is on (tp3dElForcesTrail)
    if (typeof saveState === 'function') saveState();
}
function tp3dElSetSlot(index, field, value) {
    tp3dCustomOsmState().slots[index][field] = value;
    tp3dSendCustomOsm({ action: 'set', index: index, field: field, value: value });
}

// ── Print modes ─────────────────────────────────────────────────────────
/** What an element of this kind gets from the shared print mode. */
function tp3dElShared(kind) {
    var mode = SETTINGS_STATE.elementMode || 'PAINT';
    return kind === 'line' ? (mode === TP3D_EL_SEM ? TP3D_EL_SEM : 'RAISED') : mode;
}
/** Roads can only be painted while the map has a texture (utils/own_modes.py roads_painted). */
function tp3dElCanPaintRoads() { return tp3dTextureExportable() && tp3dTextureChecked(); }
function tp3dElModes(id, kind) {
    if (kind === 'none') return [];
    if (kind === 'area') return ['PAINT', TP3D_EL_SEM, TP3D_EL_MEM];
    return id === 'roads' && tp3dElCanPaintRoads() ? ['RAISED', 'PAINT', TP3D_EL_SEM] : ['RAISED', TP3D_EL_SEM];
}
/** The element's own print mode, or null when it follows the shared one. */
function tp3dElOwnMode(id) {
    var def = tp3dElDef(id);
    if (def.kind === 'none') return null;
    var mode = def.slot ? def.slot.mode : ADVANCED_SETTINGS_STATE['own' + def.own + 'Mode'];
    return tp3dElModes(id, def.kind).indexOf(mode) >= 0 && mode !== tp3dElShared(def.kind) ? mode : null;
}
function tp3dElSetOwnMode(id, mode) {
    var def = tp3dElDef(id);
    if (mode === tp3dElShared(def.kind)) mode = 'SHARED';
    if (def.slot) tp3dElSetSlot(def.index, 'mode', mode);
    else tp3dElSend('own' + def.own + 'Mode', mode);
    tp3dRefreshMapTabVisibility(); // whether the trail has to be a separate piece depends on it (tp3dElForcesTrail)
}
/**
 * With all elements in Single Extruder Mode the trail is a separate piece, too, as long as anything that is on is
 * one: not when every element, road and line that is on has a print mode of its own. With none of them on it is,
 * as before. The same rule as utils/own_modes.py any_separate_element.
 */
function tp3dElForcesTrail() {
    var on = [].concat.apply([], tp3dElIds()).filter(function(id) { return tp3dElDef(id).kind !== 'none' && tp3dElIsOn(id); });
    return !on.length || on.some(function(id) { return tp3dElOwnMode(id) === null; });
}
function tp3dElSetShared(mode) {
    if (SETTINGS_STATE.elementMode === mode) return;
    SETTINGS_STATE.elementMode = mode;
    tp3dRefreshMapTabVisibility(); // the trail and texture settings depend on it
    tp3dSendMapField({ key: 'elementMode', endpoint: 'update_setting' }, mode);
}
/** The gap or thickness of an element's own print mode. */
function tp3dElFitRow(id, def, mode, own) {
    var line = def && def.kind === 'line';
    if (mode === TP3D_EL_SEM && (own || line || id === 'all')) {
        return Object.assign(tp3dElNum(line ? 'elSCutTolerance' : id === 'all' ? 'toleranceElements' : def.slot ? 'gap' : 'own' + def.own + 'Gap', 'Gap around the pieces', 'mm', 0.01, 0,
            'Clearance between a piece and its cutout, so it fits after printing.' + (line ? ' Roads and all other lines share it.' : ''),
            line ? 'RoadCutTolerance.webp' : 'ElementTolerance.webp'), { shared: line && 'for all roads and lines' });
    }
    if (mode === TP3D_EL_MEM && (own || id === 'all')) {
        return tp3dElNum(id === 'all' ? 'elementShellThickness' : def.slot ? 'thick' : 'own' + def.own + 'Thick', 'Thickness', 'mm', 0.1, 0.2,
            'How deep the element reaches into the map. Thinner uses less of its color.', 'elementDepth.webp');
    }
    return null;
}
// Shared by everything in Single Extruder Mode, the trail included. Map
// Generator only: neighboring tiles and puzzle pieces would get an edge at
// every seam, keep_edge.py ignores it there.
function tp3dElKeepEdgeRow() {
    return Object.assign(tp3dElSwitch('elKeepEdge', 'Keep outer edge',
        'Leaves the outer 1 mm of the map whole: separate pieces and their cutouts end before it. Off: they reach the edge. Shared by everything in Single Extruder Mode, the trail included.', tp3dPictureUrl('howto/KeepOuterEdge')), { shared: 'for all elements' });
}
/** Shared by all areas in Single Extruder Mode (utils/part_width.py), and by the gaps between slopes (utils/ski_shapes.py); roads and lines have a width of their own. */
function tp3dElPartWidthRow() {
    return Object.assign(tp3dElNum('elMinPartWidth', 'Minimum part width', 'mm', 0.1, 0,
        'Dense patches merge into one smooth piece. Thin lines and islands under the Smallest area become part of the map. Narrow rivers are widened, narrow gaps filled, also tiny ones between ski slopes. 0 is off. Shared by all areas in Single Extruder Mode.',
        tp3dPictureUrl('howto/MinimumPartWidth')), { max: 10, shared: 'for all elements' });
}
function tp3dElOnMapGenerator() { return typeof TP3D_IS_MAP_GENERATOR !== 'undefined'; }
/** The rows everything in Single Extruder Mode shares, on the map generator. */
function tp3dElSharedRows(areas) {
    return tp3dElOnMapGenerator() ? (areas ? [tp3dElPartWidthRow()] : []).concat([tp3dElKeepEdgeRow()]) : [];
}
function tp3dElAnySingleExtruder() {
    return SETTINGS_STATE.elementMode === TP3D_EL_SEM || tp3dTrailIsSingleExtruder()
        || [].concat.apply([], tp3dElIds()).some(function(id) { return tp3dElIsOn(id) && tp3dElOwnMode(id) === TP3D_EL_SEM; });
}
/** Whether any area (no road or line), or anything ski, is a separate piece: what Minimum part width is for (utils/own_modes.py any_single_area). */
function tp3dElAnySingleArea() {
    return SETTINGS_STATE.elementMode === TP3D_EL_SEM
        || [].concat.apply([], tp3dElIds()).some(function(id) { return tp3dElIsOn(id) && (tp3dElDef(id).kind === 'area' || id === 'ski') && tp3dElOwnMode(id) === TP3D_EL_SEM; });
}
function tp3dElAllRows() {
    var fit = tp3dElFitRow('all', null, SETTINGS_STATE.elementMode);
    var shared = tp3dElAnySingleExtruder() ? tp3dElSharedRows(tp3dElAnySingleArea()) : [];
    // In every print mode, right after Minimum part width where that is shown.
    shared.splice(shared.length && shared[0].key === 'elMinPartWidth' ? 1 : 0, 0, tp3dElMinAreaRow());
    return (fit ? [fit] : []).concat(shared, [
        { type: 'range', key: 'colOsmSmoothing', label: 'Smooth outlines', help: 'Rounds the edges of all elements, so they are easier to print.', image: 'ElementSmoothing.webp' }]);
}
function tp3dElModeGuide(id, kind, mode) {
    var area = ELEMENT_MODE_OPTIONS.filter(function(o) { return o[0] === mode; })[0];
    if (kind === 'area') return { title: area[1], url: area[2], caption: area[3] };
    return {
        title: mode === 'PAINT' ? 'Painted' : TP3D_EL_MODE_NAMES[mode],
        url: id === 'roads' ? { RAISED: 'RoadHeight.webp', PAINT: 'PaintRoads.webp', SINGLECOLORMODE_REMESH: 'RoadCutTolerance.webp' }[mode]
            : mode === 'RAISED' ? null
            : id === 'runway' ? tp3dPictureUrl('howto/RunwaySingleExtruder') : id === 'wall' ? tp3dPictureUrl('howto/CityWallSingleExtruder')
            : 'SkiSlopeSEM.webp',
        caption: { RAISED: 'Stands on the map and is printed together with it, in its own color or in the color of the map.',
            PAINT: 'Colored onto the surface of the map, without any height. Needs a multi-color printer.',
            SINGLECOLORMODE_REMESH: 'Printed as separate pieces and pushed into a cutout in the map. No multi-color printer needed.' }[mode]
    };
}

// ── Building the page ───────────────────────────────────────────────────
function tp3dEl(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    if (tag === 'button') el.type = 'button';
    return el;
}
function tp3dElSvg(path, size) {
    return '<svg viewBox="0 0 24 24" width="' + size + '" height="' + size + '" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + path + '"/></svg>';
}
function tp3dElIcon(id, def, on) {
    var tile = tp3dEl('span', 'el-icon');
    tile.innerHTML = ELEMENT_ICONS[id] || tp3dElSvg(TP3D_EL_LINE_ICONS[tp3dElCustomIndex(id) >= 0 ? 'custom' : id], 24);
    if (def && on) {
        tile.style.background = def.color;
        tile.classList.add('on');
    }
    return tile;
}
function tp3dElSwitchButton(on, label, focusKey, flip) {
    var btn = tp3dEl('button', 'el-switch');
    btn.setAttribute('role', 'switch');
    btn.setAttribute('aria-checked', String(!!on));
    btn.setAttribute('aria-label', label);
    btn.setAttribute('data-focus', focusKey);
    btn.appendChild(tp3dEl('span'));
    btn.addEventListener('click', function() { flip(); tp3dElRender(); });
    return btn;
}
/** A guide with a name of its own, so drawing the tab again keeps what the guide shows. *image*: a name in TP3D_EL_HOWTO, or an address. */
function tp3dElGuide(el, name, title, image, caption) {
    TP3D_GUIDE_REGISTRY['el-' + name] = { title: title, url: image ? (/^https?:|\//.test(image) ? image : TP3D_EL_HOWTO + image) : null, caption: caption };
    if (el) el.setAttribute('data-guide-id', 'el-' + name);
}

function tp3dElList() {
    var list = tp3dEl('div', 'el-list');
    var ids = tp3dElIds(), more = ids[1].concat(ids[2]);
    function row(id) {
        var all = id === 'all', def = all ? { name: 'All elements' } : tp3dElDef(id);
        var on = all || tp3dElIsOn(id), own = all ? null : tp3dElOwnMode(id);
        var wrap = tp3dEl('div', 'el-row' + (id === TP3D_EL_VIEW.selected ? ' selected' : '') + (on ? '' : ' off'));
        var pick = tp3dEl('button', 'el-pick');
        pick.setAttribute('data-focus', 'pick-' + id);
        pick.setAttribute('data-element', id);
        if (id === TP3D_EL_VIEW.selected) pick.setAttribute('aria-current', 'true');
        pick.appendChild(tp3dElIcon(id, all ? null : def, on));
        pick.appendChild(tp3dEl('span', 'el-name', def.name));
        if (own && on) pick.appendChild(tp3dEl('span', 'el-badge', TP3D_EL_BADGES[own]));
        pick.addEventListener('click', function() { tp3dSelectElement(id, true); });
        wrap.appendChild(pick);
        if (!all) wrap.appendChild(tp3dElSwitchButton(on, def.name + ' on the map', 'switch-' + id, function() { tp3dElToggle(id); }));
        return wrap;
    }
    list.appendChild(row('all'));
    ids[0].forEach(function(id) { list.appendChild(row(id)); });
    if (more.length) {
        var count = more.filter(tp3dElIsOn).length;
        var head = tp3dEl('button', 'el-more');
        head.setAttribute('aria-expanded', String(TP3D_EL_VIEW.more));
        head.setAttribute('data-focus', 'more');
        head.appendChild(tp3dEl('span', 'el-name', 'More elements'));
        head.appendChild(tp3dEl('span', 'el-count', count ? count + ' on' : 'all off'));
        head.insertAdjacentHTML('beforeend', tp3dElSvg(TP3D_EL_VIEW.more ? 'M5 15l7-7 7 7' : 'M5 9l7 7 7-7', 16));
        head.addEventListener('click', function() { TP3D_EL_VIEW.more = !TP3D_EL_VIEW.more; tp3dElRender(); });
        list.appendChild(head);
    }
    if (TP3D_EL_VIEW.more && more.length) {
        more.forEach(function(id) { list.appendChild(row(id)); });
        if (ids[2].length < TP3D_CUSTOM_OSM_MAX) {
            var add = tp3dEl('button', 'el-add', '+ Add custom element');
            add.setAttribute('data-focus', 'add');
            add.addEventListener('click', tp3dElAddCustom);
            list.appendChild(add);
        }
    }
    var missing = tp3dIsWorldCover() ? 'Roads, buildings and more elements need OpenStreetMap.' : '';
    if (missing) list.appendChild(tp3dEl('p', 'el-note', missing));
    return list;
}
function tp3dElAddCustom() {
    var st = tp3dCustomOsmState();
    if (st.count >= TP3D_CUSTOM_OSM_MAX) return;
    if (!(TP3D_ELEMENT_STATE.extras && ADVANCED_SETTINGS_STATE.elXCustomActive)) {
        st.slots.slice(0, st.count).forEach(function(s, k) { if (s.enabled) tp3dElSetSlot(k, 'enabled', false); });
    }
    st.slots[st.count] = Object.assign({}, TP3D_CUSTOM_OSM_DEFAULT, { mode: 'SHARED', gap: 0.12, thick: 1, height: 0.2, color: st.slots[st.count].color });
    st.count += 1;
    tp3dSendCustomOsm({ action: 'add' });
    tp3dElSetExtras(['elXCustomActive'], true);
    tp3dSelectElement('custom' + st.count, true);
    var name = document.querySelector('.el-detail input[type=text]');
    if (name) name.focus();
}
function tp3dElRemoveCustom(index) {
    var st = tp3dCustomOsmState();
    var removed = st.slots.splice(index, 1)[0];
    st.slots.push(Object.assign({}, TP3D_CUSTOM_OSM_DEFAULT, { mode: 'SHARED', gap: 0.12, thick: 1, height: 0.2, color: removed.color }));
    st.count -= 1;
    tp3dSendCustomOsm({ action: 'remove', index: index });
    var any = st.slots.slice(0, st.count).some(function(s) { return s.enabled; });
    if (!any && ADVANCED_SETTINGS_STATE.elXCustomActive) tp3dElSetExtras(['elXCustomActive'], false);
    tp3dSelectElement('all', false);
}

/** One element that is printed like all others: what that is, and where to change it. */
function tp3dElSharedMode(id, def, mode) {
    var box = tp3dEl('div', 'el-shared');
    var text = tp3dEl('div', 'el-shared-text');
    text.appendChild(tp3dEl('span', 'el-label', 'Print mode: ' + TP3D_EL_MODE_NAMES[mode]));
    text.appendChild(tp3dEl('span', 'el-hint', 'Same as all elements'));
    box.appendChild(text);
    var forAll = tp3dEl('button', 'el-small', 'Change for all');
    forAll.setAttribute('data-focus', 'mode-all');
    forAll.addEventListener('click', function() { tp3dSelectElement('all', true); });
    var forOne = tp3dEl('button', 'el-small', 'Change only ' + def.name);
    forOne.setAttribute('data-focus', 'mode-own');
    forOne.addEventListener('click', function() {
        TP3D_EL_VIEW.choosing = id;
        tp3dElRender();
        var now = document.querySelector('.el-detail .element-mode-btn.active');
        if (now) now.focus({ preventScroll: true });
    });
    box.appendChild(forAll);
    box.appendChild(forOne);
    return box;
}
function tp3dElModeTiles(id, def, mode, own) {
    var kind = def ? def.kind : 'area';
    var block = tp3dEl('div', 'el-modes element-mode-row');
    // The pictures are for the whole map only, so nobody takes one element's print modes for them.
    if (def && !own && TP3D_EL_VIEW.choosing !== id) {
        block.appendChild(tp3dElSharedMode(id, def, mode));
        return block;
    }
    var head = tp3dEl('div', 'el-modes-head');
    head.appendChild(tp3dEl('span', 'el-label', def ? 'Print mode only for ' + def.name : 'Print mode for all elements'));
    if (def) {
        var reset = tp3dEl('button', 'el-link', 'Same as all elements');
        reset.setAttribute('data-focus', 'mode-reset');
        reset.addEventListener('click', function() {
            TP3D_EL_VIEW.choosing = null;
            tp3dElSetOwnMode(id, 'SHARED');
            tp3dElRender();
        });
        head.appendChild(reset);
    }
    block.appendChild(head);
    var tiles = tp3dEl('div', 'element-mode-switch' + (def ? ' el-plain' : ''));
    var subs = { RAISED: 'Stands on the map', PAINT: 'Flat color on the map', SINGLECOLORMODE_REMESH: 'Separate pieces', MULTI_EXTRUDER: 'Thin layer in the map' };
    tp3dElModes(id, kind).forEach(function(m) {
        var guide = tp3dElModeGuide(id, kind, m);
        var btn = tp3dEl('button', 'element-mode-btn' + (m === mode ? ' active' : ''));
        btn.setAttribute('aria-pressed', String(m === mode));
        btn.setAttribute('data-focus', 'mode-' + m);
        if (!def) btn.appendChild(tp3dPicture(ELEMENT_MODE_PICTURES[m]));
        btn.appendChild(tp3dEl('span', 'el-mode-name', guide.title));
        if (def) btn.appendChild(tp3dEl('span', 'el-mode-sub', subs[m]));
        tp3dElGuide(btn, 'mode-' + (kind === 'area' ? '' : id === 'roads' ? 'roads-' : 'line-') + m, guide.title, guide.url, guide.caption);
        btn.addEventListener('click', function() {
            if (def) tp3dElSetOwnMode(id, m);
            else tp3dElSetShared(m);
            tp3dElRender();
        });
        tiles.appendChild(btn);
    });
    block.appendChild(tiles);
    return block;
}

function tp3dElBuildRow(id, def, r) {
    var label = typeof r.label === 'function' ? r.label() : r.label;
    var row = tp3dEl('div', 'el-setting');
    var text = tp3dEl('div', 'el-setting-text');
    var name = tp3dEl('label', 'el-label', label);
    text.appendChild(name);
    text.appendChild(tp3dEl('div', 'el-help', r.help));
    // Changed here, but not only for this element.
    if (def && r.shared) name.appendChild(tp3dEl('span', 'el-for-all', r.shared));
    row.appendChild(text);
    tp3dElGuide(row, 'row-' + (def && def.slot && !r.shared ? 'custom-' : '') + r.key, label, r.image, r.help);
    // A shared row on a custom element is no setting of its own.
    var slot = def && !r.shared && def.slot, store = slot || ADVANCED_SETTINGS_STATE;
    var value = store[r.key];
    function set(v) { if (slot) tp3dElSetSlot(def.index, r.key, v); else tp3dElSend(r.key, v); }
    var inputId = 'el-' + (slot ? 'custom-' : '') + r.key;

    if (r.type === 'switch') {
        row.appendChild(tp3dElSwitchButton(value, label, 'row-' + r.key, function() { set(!value); }));
        return row;
    }
    name.htmlFor = inputId;
    var input = tp3dEl(r.type === 'select' ? 'select' : r.type === 'tags' ? 'textarea' : 'input');
    input.id = inputId;
    input.setAttribute('data-focus', 'row-' + r.key);
    if (r.type === 'number') {
        input.type = 'number';
        input.step = r.step;
        input.min = r.min;
        if (r.max != null) input.max = r.max;
        input.value = tp3dRoundForDisplay(value, r.decimals);
        var box = tp3dEl('div', 'el-number');
        box.appendChild(input);
        box.appendChild(tp3dEl('span', 'el-unit', r.unit));
        row.appendChild(box);
        if (r.key === 'colWInsert') {
            var note = tp3dEl('div', 'el-help warning-text');
            text.appendChild(note);
            tp3dWaterInsertNoteRefresh = function() {
                var minT = parseFloat(MAP_TAB_CONTROL_VALUES.minThickness != null ? MAP_TAB_CONTROL_VALUES.minThickness : SETTINGS_STATE.minThickness);
                var cap = Math.max(0, minT - tp3dWaterInsertMargin());
                var over = !isNaN(cap) && parseFloat(input.value) > cap;
                note.textContent = over ? 'Deeper than Extra Map Height allows, so it stops at ' + tp3dRoundForDisplay(cap, 2) + ' mm.' : '';
                note.classList.toggle('shown', over);
            };
            tp3dWaterInsertNoteRefresh();
        }
        input.addEventListener('change', function() {
            var v = parseFloat(input.value);
            if (!isNaN(v)) v = Math.min(r.max != null ? r.max : Infinity, Math.max(r.min, v));
            if (isNaN(v)) v = store[r.key];
            input.value = tp3dRoundForDisplay(v, r.decimals);
            set(v);
        });
    } else if (r.type === 'range') {
        input.type = 'range';
        input.min = 0;
        input.max = 1;
        input.step = 0.05;
        input.value = value || 0;
        var shown = tp3dEl('span', 'el-range-value');
        var show = function() { shown.textContent = +input.value ? Math.round(input.value * 100) + '%' : 'Off'; };
        show();
        input.addEventListener('input', show);
        input.addEventListener('change', function() { set(+input.value); });
        var range = tp3dEl('div', 'el-range');
        range.appendChild(input);
        range.appendChild(shown);
        row.appendChild(range);
    } else if (r.type === 'select') {
        r.options.forEach(function(o) {
            var option = tp3dEl('option', '', o[1]);
            option.value = o[0];
            input.appendChild(option);
        });
        input.value = value;
        input.addEventListener('change', function() {
            set(input.value);
            TP3D_GUIDE_STATE.pinnedId = null; // lines have other print modes than areas
            tp3dElRender();
        });
        row.appendChild(input);
    } else if (r.type === 'color') {
        input.type = 'color';
        input.value = String(value || '#808080').toLowerCase();
        input.addEventListener('change', function() { set(input.value.toUpperCase()); tp3dElRender(); });
        row.appendChild(input);
    } else if (r.type === 'text') {
        input.type = 'text';
        input.maxLength = 64;
        input.placeholder = r.placeholder;
        input.value = value || '';
        // Only the names change: drawing the tab again here would swallow the click that ended the typing.
        input.addEventListener('change', function() {
            set(input.value);
            document.querySelectorAll('.el-pick[data-element="' + id + '"] .el-name, .el-title h3').forEach(function(el) { el.textContent = tp3dElDef(id).name; });
        });
        row.appendChild(input);
    } else { // tags
        row.classList.add('tall');
        input.rows = 3;
        input.spellcheck = false;
        input.placeholder = TP3D_CUSTOM_OSM_PLACEHOLDER;
        input.value = value || '';
        var message = tp3dEl('div', 'el-message');
        var tell = function() {
            message.textContent = slot.error || slot.warning || '';
            message.className = 'el-message ' + (slot.error ? 'error-text' : 'warning-text');
        };
        tell();
        var timer = null, sent = input.value;
        var send = function() {
            clearTimeout(timer);
            if (input.value === sent) return;
            sent = input.value;
            set(sent);
            tp3dCheckOsmTags(sent, slot.geometry).then(function(res) {
                slot.error = res.error;
                slot.warning = res.warning;
                tell();
            }).catch(function() {});
        };
        input.addEventListener('input', function() { clearTimeout(timer); timer = setTimeout(send, 400); });
        input.addEventListener('change', send);
        row.appendChild(input);
        row.appendChild(message);
    }
    return row;
}

function tp3dElDetail() {
    var id = TP3D_EL_VIEW.selected, def = id === 'all' ? null : tp3dElDef(id);
    var on = !def || tp3dElIsOn(id), own = def ? tp3dElOwnMode(id) : null;
    var kind = def ? def.kind : 'area', mode = own || tp3dElShared(kind);
    var detail = tp3dEl('section', 'el-detail' + (on ? '' : ' off'));
    detail.setAttribute('data-element', id);
    if (def) detail.style.setProperty('--el-color', def.color);
    detail.setAttribute('aria-label', def ? def.name : 'All elements');

    var head = tp3dEl('div', 'el-head');
    var back = tp3dEl('button', 'el-back');
    back.setAttribute('aria-label', 'Back to the list');
    back.innerHTML = tp3dElSvg('M15 5l-7 7 7 7', 20);
    back.addEventListener('click', function() {
        TP3D_EL_VIEW.detail = false;
        tp3dElRender();
        var pick = document.querySelector('.el-pick[data-element="' + id + '"]');
        if (pick) pick.focus();
    });
    head.appendChild(back);
    head.appendChild(tp3dElIcon(id, def, on));
    var title = tp3dEl('div', 'el-title');
    title.appendChild(tp3dEl('h3', '', def ? def.name : 'All elements'));
    title.appendChild(tp3dEl('div', 'el-hint', def ? def.desc : 'Changes here apply to the whole map'));
    head.appendChild(title);
    if (def) {
        var state = tp3dEl('div', 'el-onoff');
        state.appendChild(tp3dEl('span', '', on ? 'On' : 'Off'));
        state.appendChild(tp3dElSwitchButton(on, def.name + ' on the map', 'detail-switch', function() { tp3dElToggle(id); }));
        head.appendChild(state);
    }
    detail.appendChild(head);

    var body = tp3dEl('div', 'el-body');
    if (def && def.groups && !tp3dIsWorldCover()) {
        var composite = def.flags ? 'extras' : id;
        def.groups.forEach(function(g) {
            var group = tp3dEl('div', 'el-group');
            group.setAttribute('role', 'group');
            group.setAttribute('aria-label', g[0]);
            group.appendChild(tp3dEl('div', 'el-label', g[0]));
            var chips = tp3dEl('div', 'el-chips');
            g[1].forEach(function(c) {
                var chip = tp3dEl('label', 'el-chip');
                var box = tp3dEl('input');
                box.type = 'checkbox';
                box.checked = tp3dElFlag(composite, c[0]);
                box.disabled = !tp3dCompositeIsActive(composite);
                box.setAttribute('data-advanced-checkbox', c[0]);
                box.setAttribute('data-focus', 'chip-' + c[0]);
                chip.classList.toggle('locked', box.disabled);
                box.addEventListener('change', function() {
                    if (def.flags) tp3dElSetExtras([c[0]], box.checked);
                    else tp3dElSend(c[0], box.checked);
                    tp3dElRender();
                });
                chip.appendChild(box);
                chip.appendChild(tp3dEl('span', '', c[1]));
                chips.appendChild(chip);
            });
            group.appendChild(chips);
            body.appendChild(group);
        });
    }
    if (kind !== 'none') body.appendChild(tp3dElModeTiles(id, def, mode, own));
    var fit = def ? tp3dElFitRow(id, def, mode, own) : null;
    var rows = def ? (fit ? [fit] : []).concat(fit && mode === TP3D_EL_SEM ? tp3dElSharedRows(def.kind === 'area') : [], def.kind === 'area' ? [tp3dElMinAreaRow()] : [], def.rows.filter(function(r) { return !r.when || r.when(mode); })) : tp3dElAllRows();
    if (rows.length) {
        var settings = tp3dEl('div', 'el-settings');
        rows.forEach(function(r) { settings.appendChild(tp3dElBuildRow(id, def, r)); });
        body.appendChild(settings);
    }
    if (!def) {
        var differing = [].concat.apply([], tp3dElIds()).filter(function(x) { return tp3dElIsOn(x) && tp3dElOwnMode(x); });
        if (differing.length) {
            var owns = tp3dEl('div', 'el-owns');
            owns.appendChild(tp3dEl('div', 'el-label', 'Elements with their own print mode'));
            differing.forEach(function(x) {
                var line = tp3dEl('div', 'el-own');
                var open = tp3dEl('button', 'el-link', tp3dElDef(x).name);
                open.addEventListener('click', function() { tp3dSelectElement(x, true); });
                var shared = tp3dEl('button', 'el-small', 'Same as all');
                shared.setAttribute('aria-label', 'Use the print mode of all elements for ' + tp3dElDef(x).name);
                shared.addEventListener('click', function() { tp3dElSetOwnMode(x, 'SHARED'); tp3dElRender(); });
                line.appendChild(open);
                line.appendChild(tp3dEl('span', 'el-hint', x === 'roads' && tp3dElOwnMode(x) === 'PAINT' ? 'Painted' : TP3D_EL_MODE_NAMES[tp3dElOwnMode(x)]));
                line.appendChild(shared);
                owns.appendChild(line);
            });
            body.appendChild(owns);
        }
    }
    if (def && def.foot) body.appendChild(tp3dEl('p', 'el-note', def.foot));
    if (id === 'roads' && !tp3dElCanPaintRoads()) body.appendChild(tp3dEl('p', 'el-note', tp3dElNoPaintReason()));
    if (def && def.slot) {
        var remove = tp3dEl('button', 'el-remove', 'Remove this element');
        remove.addEventListener('click', function() { tp3dElRemoveCustom(def.index); });
        body.appendChild(remove);
    }
    detail.appendChild(body);
    return detail;
}

/** Shows an element's settings (a tutorial does, too). *open*: on a phone, over the list. */
function tp3dSelectElement(id, open) {
    TP3D_EL_VIEW.selected = id;
    TP3D_EL_VIEW.detail = !!open;
    TP3D_EL_VIEW.choosing = null;
    if (TP3D_EL_MORE.indexOf(id) >= 0 || tp3dElCustomIndex(id) >= 0) TP3D_EL_VIEW.more = true;
    TP3D_GUIDE_STATE.pinnedId = TP3D_GUIDE_STATE.hoveredId = null;
    if (tp3dElRender) tp3dElRender();
    var detail = document.querySelector('.el-detail');
    if (detail) detail.scrollTop = 0;
}

// Why roads can't be painted right now.
function tp3dElNoPaintReason() {
    if (!tp3dHas3mf()) return 'To paint roads onto the map, install the free 3MF addon.';
    if (TP3D_3MF_EXPORT_DISABLED) return 'To paint roads onto the map, turn 3MF export on (Export tab).';
    return 'To paint roads onto the map, turn on "Use Texture" on the Other tab.';
}

// The same place from each source, and what each one has: [text, OpenStreetMap, ESA].
var TP3D_SOURCE_PICTURES = [['source/osm', 'OpenStreetMap', 'Streets and houses'],
    ['source/esa', 'ESA WorldCover', 'Land cover only: the town is a colored area']];
function tp3dSourceTable() {
    return [['', 'OSM', 'ESA'],
        ['Speed', 'Slower, servers often busy', 'Fast'],
        ['Where', 'Worldwide', 'Worldwide, except Antarctica'],
        ['Roads', '✓', '–'],
        // The limit is set in the add-on preferences.
        ['Buildings', '✓ up to ' + BUILDINGS_LIMIT_KM + ' km', '–'],
        ['Rock and snow', '✓', '✓'],
        ['Custom elements', '✓', '–'],
        ['Map size', 'Limits per element', 'Any']];
}

function tp3dCompareSources() {
    var modal = document.getElementById('tp3dCompareSources');
    if (modal) {
        modal.classList.add('open');
        return;
    }
    // picker_ui.js handles Escape, Tab and the focus of every .tp3d-modal.
    modal = tp3dEl('div', 'tp3d-modal');
    modal.id = 'tp3dCompareSources';
    var close = tp3dEl('button', 'tp3d-modal-close-btn', '×');
    close.addEventListener('click', function() { modal.classList.remove('open'); });
    modal.addEventListener('click', function(e) { if (e.target === modal) modal.classList.remove('open'); });
    var head = tp3dEl('div', 'modal-header');
    head.append(tp3dEl('span', '', 'Compare map data'), close);

    var body = tp3dEl('div', 'el-compare-body');
    body.tabIndex = 0; // scrolls with the arrow keys
    body.appendChild(tp3dEl('p', '', 'Interlaken in Switzerland, 8 km across, with the same settings each time.'));
    var row = tp3dEl('div', 'el-compare-pictures');
    TP3D_SOURCE_PICTURES.forEach(function(p) {
        var figure = tp3dEl('figure'), img = tp3dPicture(p[0], 600), caption = tp3dEl('figcaption');
        img.width = 800;
        caption.append(tp3dEl('b', '', p[1]), tp3dEl('div', '', p[2]));
        figure.append(img, caption);
        row.appendChild(figure);
    });
    body.appendChild(row);
    var table = tp3dEl('table');
    tp3dSourceTable().forEach(function(cells, i) {
        var tr = tp3dEl('tr');
        cells.forEach(function(text, j) {
            var cell = tp3dEl(text && !(i && j) ? 'th' : 'td', '', text);
            if (cell.tagName === 'TH') cell.scope = i ? 'row' : 'col';
            if (text === '✓' || text === '–') cell.setAttribute('aria-label', text === '✓' ? 'Yes' : 'No');
            tr.appendChild(cell);
        });
        table.appendChild(tr);
    });
    body.appendChild(table);
    body.appendChild(tp3dEl('p', 'el-compare-credit', 'Map data © OpenStreetMap contributors, ESA WorldCover. Heights: Mapterhorn.'));

    var box = tp3dEl('div', 'tp3d-modal-box el-compare');
    box.append(head, body);
    modal.appendChild(box);
    document.body.appendChild(modal);
    modal.classList.add('open');
}

function tp3dElSource() {
    var bar = tp3dEl('div', 'el-source');
    bar.appendChild(tp3dEl('span', 'el-label', 'Map data from'));
    var texts = { OSM: ['OpenStreetMap', 'OSM', 'All elements, slower on large maps'],
        WORLDCOVER: ['ESA WorldCover', 'ESA', 'Any map size, no buildings or roads'] };
    var pick = tp3dEl('div', 'el-segments');
    ELEMENT_SOURCE_OPTIONS.forEach(function(opt) {
        var btn = tp3dEl('button', ELEMENT_SOURCE === opt.source ? 'active' : '');
        btn.setAttribute('aria-pressed', String(ELEMENT_SOURCE === opt.source));
        btn.setAttribute('data-tp3d-source-btn', '');
        btn.setAttribute('data-focus', 'source-' + opt.source);
        btn.setAttribute('aria-label', texts[opt.source][0]);
        btn.appendChild(tp3dEl('span', 'el-long', texts[opt.source][0]));
        btn.appendChild(tp3dEl('span', 'el-short', texts[opt.source][1]));
        btn.addEventListener('click', function() { tp3dSwitchElementSource(opt.source); });
        tp3dElGuide(btn, 'source-' + opt.source, opt.label, null, opt.caption);
        pick.appendChild(btn);
    });
    bar.appendChild(pick);
    bar.appendChild(tp3dEl('span', 'el-hint', texts[ELEMENT_SOURCE][2]));
    var compare = tp3dEl('button', 'el-link', 'Compare');
    compare.setAttribute('data-focus', 'source-compare');
    compare.setAttribute('aria-label', 'Compare the map data sources');
    compare.addEventListener('click', tp3dCompareSources);
    bar.appendChild(compare);
    return bar;
}

function tp3dBuildElementsTab() {
    var root = tp3dEl('div', 'el-tab');
    tp3dWaterInsertNoteRefresh = null;
    tp3dElRender = function() {
        var ids = ['all'].concat(tp3dElIds()[0], tp3dElIds()[1], tp3dElIds()[2]);
        if (ids.indexOf(TP3D_EL_VIEW.selected) < 0) {
            // Scree is called Mountain in ESA WorldCover.
            TP3D_EL_VIEW.selected = { scree: 'mountain', mountain: 'scree' }[TP3D_EL_VIEW.selected] || 'all';
            if (TP3D_EL_VIEW.selected === 'all') TP3D_EL_VIEW.detail = false;
        }
        var active = root.contains(document.activeElement) ? document.activeElement.getAttribute('data-focus') : null;
        var scroll = ['.el-list', '.el-detail'].map(function(s) { var el = root.querySelector(s); return el ? el.scrollTop : 0; });
        tp3dWaterInsertNoteRefresh = null;
        root.innerHTML = '';
        root.classList.toggle('show-detail', TP3D_EL_VIEW.detail);
        if (typeof ELEMENT_SOURCE !== 'undefined') root.appendChild(tp3dElSource());
        var columns = tp3dEl('div', 'el-columns');
        columns.appendChild(tp3dElList());
        columns.appendChild(tp3dElDetail());
        root.appendChild(columns);
        ['.el-list', '.el-detail'].forEach(function(s, i) { root.querySelector(s).scrollTop = scroll[i]; });
        if (active) {
            var again = root.querySelector('[data-focus="' + active + '"]');
            if (again) again.focus({ preventScroll: true });
        }
        tp3dElShowGuide();
    };
    // Settings on the other tabs change what is offered here (e.g. Use Texture).
    MAP_TAB_ROWS.push({ row: root, field: { apply: function() { tp3dElRefreshSoon(); } } });
    tp3dElRender();
    return root;
}
/** With nothing hovered, the guide explains the selected element's print mode. */
function tp3dElShowGuide() {
    if (TP3D_SETTINGS_TAB !== 'elements' || !TP3D_GUIDE_VISIBLE || !tp3dGuidePanel()) return;
    if (!TP3D_GUIDE_REGISTRY[TP3D_GUIDE_STATE.pinnedId]) {
        var def = TP3D_EL_VIEW.selected === 'all' ? null : tp3dElDef(TP3D_EL_VIEW.selected);
        var kind = def ? def.kind : 'area';
        var first = def && def.rows.filter(function(r) { return r.image; })[0];
        TP3D_GUIDE_STATE.pinnedId = kind === 'none' ? 'el-row-' + first.key
            : 'el-mode-' + (kind === 'area' ? '' : TP3D_EL_VIEW.selected === 'roads' ? 'roads-' : 'line-') + ((def && tp3dElOwnMode(TP3D_EL_VIEW.selected)) || tp3dElShared(kind));
    }
    tp3dGuideDisplay();
}
var tp3dElTimer = null;
function tp3dElRefreshSoon() {
    clearTimeout(tp3dElTimer);
    tp3dElTimer = setTimeout(function() {
        // Not under the hands of someone typing here.
        var el = document.activeElement;
        if (tp3dElRender && !(el && el.closest && el.closest('.el-detail') && /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) tp3dElRender();
    }, 0);
}
// The strip above the map switches elements and their kinds, too.
(function() {
    ['tp3dRepaintElementToggle', 'tp3dRepaintCompositeCheckboxes'].forEach(function(name) {
        var repaint = window[name];
        window[name] = function(key) { repaint(key); tp3dElRefreshSoon(); };
    });
    document.addEventListener('change', function(e) {
        if (e.target.closest && e.target.closest('.element-flyout')) tp3dElRefreshSoon();
    });
    document.addEventListener('click', function(e) {
        if (!e.target.closest || !e.target.closest('.settings-gear-btn')) return;
        // Always opens with the settings of all elements; in a narrow window, the list first.
        tp3dSelectElement('all', false);
    });
})();
