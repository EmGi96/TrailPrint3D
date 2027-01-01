// Backplate -- the Shape Extras (Plate/Shell + Text Layout + medal handle)
// around a finished map, on the Post-processing page
// (generators/postProcessGenerator.html): its Backplate tool card holds a
// "Backplate settings" button (see tp3dBuildShapeExtrasSection) that opens a
// popup with the settings and a 2D top/side view of the result. Mirrors
// panels.py's own "Shape Extras" box and utils.shape_capabilities'
// PLATE_MODES_BY_SHAPE/TEXT_LAYOUTS_BY_SHAPE/valid_layouts -- which extras a
// shape offers, and which text layouts a given plate/shell mode can host,
// comes from those tables.
//
// Nothing is sent to Blender while editing: plateMode/textLayout and every
// popup field (kept in SETTINGS_STATE, under the scene property names of
// utils.ui_state._SETTINGS_ROW_FIELDS) go with the tool's Apply
// (post_process.PostProcessSession._apply_backplate), see
// tp3dBackplateParams.
//
// Expects the page to define PORT, SETTINGS_STATE and
// TP3D_SHAPE_EXTRAS_PREMIUM before this runs, plus an empty
// #shapeExtrasSection in the tool card and these hooks:
//   tp3dBackplateTarget() -> {shape: 'HEXAGON'|'OCTAGON'|'CIRCLE'|'SQUARE',
//       width, height (mm, the map's outline before its rotation), rotation
//       (deg), tiled} for the map the backplate goes around, or null for
//       none. tiled: several tiles share one tiled Solid Plate
//       (post_process._apply_tiled_backplate) -- no shell, text or handle.
//   tp3dBackplateChanged() -- after every change (the page saves its state).
// Call tp3dRefreshShapeExtras() whenever the target map changes.

// Keyed by the map's own Shape (post_process.BACKPLATE_SHAPES). An imported
// GeoJSON / SVG outline has no entry, so the tool is off for it: the
// text/plate extras are drawn for one specific regular shape, and Shell
// (utils_pe.build_map_shell) only supports convex outlines, which an
// imported one often isn't.
// Mirrors utils.shape_capabilities.PLATE_MODES_BY_SHAPE.
var PLATE_MODES_BY_SHAPE = {
    HEXAGON: ['NONE', 'SOLID_PLATE', 'SHELL'],
    OCTAGON: ['NONE', 'SOLID_PLATE', 'SHELL'],
    CIRCLE: ['NONE', 'SOLID_PLATE', 'SHELL'],
    SQUARE: ['NONE', 'SOLID_PLATE', 'SHELL']
};
// Mirrors utils.shape_capabilities.TEXT_LAYOUTS_BY_SHAPE.
var TEXT_LAYOUTS_BY_SHAPE = {
    HEXAGON: ['NONE', 'ON_MAP', 'OUTER_EDGE', 'FRONT_FACE'],
    OCTAGON: ['NONE', 'OUTER_EDGE', 'FRONT_FACE'],
    CIRCLE: ['NONE', 'CURVED'],
    SQUARE: ['NONE', 'OUTER_EDGE', 'FRONT_FACE']
};
// Mirrors utils.shape_capabilities._LAYOUTS_BY_PLATE_MODE.
var LAYOUTS_BY_PLATE_MODE = {
    NONE: { NONE: true, ON_MAP: true },
    SOLID_PLATE: { NONE: true, ON_MAP: true, OUTER_EDGE: true, FRONT_FACE: true, CURVED: true },
    SHELL: { NONE: true, ON_MAP: true, FRONT_FACE: true }
};
var LAYOUTS_REQUIRING_PLATE = { OUTER_EDGE: true, FRONT_FACE: true, CURVED: true };
var PLATE_LABELS = { NONE: 'None', SOLID_PLATE: 'Solid Plate', SHELL: 'Shell' };
var PLATE_PICTURES = { NONE: 'plate/none', SOLID_PLATE: 'plate/solid', SHELL: 'plate/shell' };
var LAYOUT_LABELS = { NONE: 'None', ON_MAP: 'On Map', OUTER_EDGE: 'Outer Edge', FRONT_FACE: 'Front Face', CURVED: 'Curved' };

// Mirrors utils.text_layouts' *_FIELDS tables + _FIELD_TO_PROP/fields_for_layout,
// in the same physical (counter-clockwise) order.
var TEXT_FIELDS_BY_LAYOUT_SHAPE = {
    OUTER_EDGE: {
        HEXAGON: ['titlefield', 'textfield1', 'textfield2', 'textfield3', 'textfield4', 'textfield5'],
        OCTAGON: ['titlefield', 'textfield5', 'textfield6', 'textfield1', 'textfield2', 'textfield3', 'textfield7', 'textfield4'],
        SQUARE: ['titlefield', 'textfield1', 'textfield2', 'textfield3']
    },
    FRONT_FACE: {
        HEXAGON: ['titlefield', 'textfield1', 'textfield2', 'textfield3', 'textfield4', 'textfield5'],
        OCTAGON: ['titlefield', 'textfield1', 'textfield2', 'textfield3'],
        SQUARE: ['titlefield', 'textfield1', 'textfield2', 'textfield3']
    },
    CURVED: {
        CIRCLE: ['titlefield', 'textfield1', 'textfield2', 'textfield3']
    },
    ON_MAP: {
        HEXAGON: ['titlefield', 'textfield1', 'textfield2', 'textfield3', 'textfield4', 'textfield5']
    }
};
var FIELD_TO_ICON = {
    titlefield: 'titleIcon', textfield1: 'iconText1', textfield2: 'iconText2',
    textfield3: 'iconText3', textfield4: 'iconText4', textfield5: 'iconText5',
    textfield6: 'iconText6', textfield7: 'iconText7'
};

// Every text field (title and text 1-7) accepts every icon -- picker_ui.js's
// TP3D_BUILTIN_TEXT_ICONS and any Material Design Icon.

// The icon id a text field uses (picker_ui.js's ids): its icon prop, or for
// 'mdi' the Material Design Icon named in its *Mdi prop (text_layouts._icon_id).
function tp3dFieldIconId(st, textProp) {
    var iconProp = FIELD_TO_ICON[textProp];
    var icon = st[iconProp] || 'no';
    if (icon !== 'mdi') return icon;
    var name = String(st[iconProp + 'Mdi'] || '').trim();
    return name ? TP3D_MDI_PREFIX + name : 'no';
}

// The field's icon for the Backplate top view (picker_ui.js
// tp3dTextIconShape), null for none. An MDI icon draws once the icon list
// has loaded.
function tp3dFieldIconShape(st, textProp) {
    var id = tp3dFieldIconId(st, textProp);
    if (tp3dIsMdiIcon(id) && !tp3dMdiIcons) {
        tp3dLoadMdiIcons().then(function(data) { if (data) tp3dDrawBackplatePreview(); });
        return null;
    }
    return tp3dTextIconShape(id);
}

var plateMode = SETTINGS_STATE.plateMode || 'NONE';
var textLayout = SETTINGS_STATE.textLayout || 'NONE';
// The Solid Plate and the Shell each remember their text layout while the
// other is chosen.
var layoutByPlate = {};
// Settings only one of the two has: a map's backplate sets those of its own kind.
var SETTING_PLATE = {
    plateThickness: 'SOLID_PLATE', plateBorder: 'SOLID_PLATE', plateInsertValue: 'SOLID_PLATE', plateBevel: 'SOLID_PLATE',
    handleStyle: 'SOLID_PLATE', shellWallThickness: 'SHELL', shellExtraHeight: 'SHELL'
};

// The target map's shape (PLATE_MODES_BY_SHAPE's keys), '' for none.
function tp3dShapeExtraBase() {
    var t = tp3dBackplateTarget();
    return t ? String(t.shape || '').toUpperCase() : '';
}

// Several tiles at once: a tiled Solid Plate only.
function tp3dBackplateTiled() {
    var t = tp3dBackplateTarget();
    return !!(t && t.tiled);
}

// Ribbon Slots (plate.cut_ribbon_slots): the Medal Holder's ribbon slot
// through a hexagon/octagon Solid Plate, above and below the map -- not on a
// tiled one; Premium, like the medal handle. Mirrors
// accessories.backplate.RIBBON_SLOT_SHAPES and
// text_layouts.RIBBON_SLOT_LAYOUTS.
var RIBBON_SLOT_SHAPES = { HEXAGON: true, OCTAGON: true };
var RIBBON_SLOT_LAYOUTS = { OUTER_EDGE: true, FRONT_FACE: true };
var RIBBON_SLOT_WALL = 1.0;  // backplate._RIBBON_SLOT_WALL
var RIBBON_SLOT_MIN = 0.4;   // backplate._RIBBON_SLOT_MIN
function tp3dRibbonSlotsOffered() {
    return plateMode === 'SOLID_PLATE' && !tp3dBackplateTiled() && !!RIBBON_SLOT_SHAPES[tp3dShapeExtraBase()];
}
function tp3dRibbonSlotsOn() {
    return TP3D_SHAPE_EXTRAS_PREMIUM && tp3dRibbonSlotsOffered() && SETTINGS_STATE.ribbonSlots === true;
}
// The text field at the top/bottom spot, which the slots take
// (text_layouts.ribbon_slot_fields).
function tp3dRibbonLockedField(prop) {
    if (!tp3dRibbonSlotsOn() || !RIBBON_SLOT_LAYOUTS[textLayout]) return false;
    var spot = ((BACKPLATE_TEXT_SPOTS[textLayout] || {})[tp3dShapeExtraBase()] || {})[prop];
    return !!spot && (Math.round(spot[0]) % 360 === 90 || Math.round(spot[0]) % 360 === 270);
}

// Mirrors utils.shape_capabilities.valid_layouts.
function tp3dValidLayouts(shape, mode) {
    var shapeLayouts = TEXT_LAYOUTS_BY_SHAPE[shape] || ['NONE'];
    var allowed = LAYOUTS_BY_PLATE_MODE[mode] || LAYOUTS_BY_PLATE_MODE.NONE;
    return shapeLayouts.filter(function(layout) { return allowed[layout]; });
}

function tp3dBackplateNotify() {
    tp3dUpdateBackplateSummary();
    if (typeof tp3dBackplateChanged === 'function') tp3dBackplateChanged();
}

function tp3dPushShapeSetting(key, value) {
    SETTINGS_STATE[key] = value;
    tp3dDrawBackplatePreview();
    tp3dBackplateNotify();
}

// What the tool's Apply sends (post_process._apply_backplate): the two
// selections plus every popup field (post_process.BACKPLATE_SETTING_KEYS).
var BACKPLATE_SETTING_KEYS = [
    'plateThickness', 'plateBorder', 'plateInsertValue', 'plateBevel', 'shellWallThickness', 'shellExtraHeight',
    'handleStyle', 'ribbonSlots', 'ribbonCutoutWidth', 'ribbonSlotHeight',
    'textFont', 'textSize', 'textSizeTitle', 'textPlacement',
    'titlefield', 'textfield1', 'textfield2', 'textfield3', 'textfield4', 'textfield5', 'textfield6', 'textfield7',
    'titleIcon', 'iconText1', 'iconText2', 'iconText3', 'iconText4', 'iconText5', 'iconText6', 'iconText7',
    'titleIconMdi', 'iconText1Mdi', 'iconText2Mdi', 'iconText3Mdi', 'iconText4Mdi', 'iconText5Mdi',
    'iconText6Mdi', 'iconText7Mdi'
];
function tp3dBackplateParams() {
    var settings = {};
    BACKPLATE_SETTING_KEYS.forEach(function(key) {
        if (SETTINGS_STATE[key] != null) settings[key] = SETTINGS_STATE[key];
    });
    return { plateMode: plateMode, textLayout: textLayout, settings: settings };
}

// For the Backplate tutorial (post_process_tutorials.js): every text field
// and its icon emptied, so the user starts from blank inputs. *layout*: also
// set the text layout ('NONE' -- the user then picks one).
var BACKPLATE_TEXT_FIELDS = ['titlefield', 'textfield1', 'textfield2', 'textfield3', 'textfield4',
    'textfield5', 'textfield6', 'textfield7'];
function tp3dResetBackplateText(layout) {
    if (typeof layout === 'string') textLayout = layout;
    BACKPLATE_TEXT_FIELDS.forEach(function(field) {
        var icon = FIELD_TO_ICON[field];
        SETTINGS_STATE[field] = '';
        SETTINGS_STATE[icon] = 'no';
        SETTINGS_STATE[icon + 'Mdi'] = '';
    });
    tp3dRefreshShapeExtras();
    tp3dBackplateNotify();
}
// What the user has chosen in the popup so far: plate, text layout, and
// whether any text / icon of that layout is filled in.
function tp3dBackplateTextState() {
    var fields = ((TEXT_FIELDS_BY_LAYOUT_SHAPE[textLayout] || {})[tp3dShapeExtraBase()]) || [];
    return {
        plate: plateMode,
        layout: textLayout,
        text: fields.some(function(f) { return String(SETTINGS_STATE[f] || '').trim() !== ''; }),
        icon: fields.some(function(f) { return tp3dFieldIconId(SETTINGS_STATE, f) !== 'no'; })
    };
}

// Puts the popup back to what a map's backplate was built with
// (post_process.backplate_settings: {plateMode, textLayout, settings}).
// Call tp3dRefreshShapeExtras() afterwards.
function tp3dLoadBackplateSettings(data) {
    if (!data || typeof data !== 'object') return;
    if (typeof data.plateMode === 'string') plateMode = data.plateMode;
    if (typeof data.textLayout === 'string') textLayout = data.textLayout;
    var settings = data.settings && typeof data.settings === 'object' ? data.settings : {};
    BACKPLATE_SETTING_KEYS.forEach(function(key) {
        if (settings[key] == null || (SETTING_PLATE[key] && SETTING_PLATE[key] !== plateMode)) return;
        SETTINGS_STATE[key] = settings[key];
    });
}

// A summary for the tool card, '' when nothing is chosen.
function tp3dBackplateSummaryText() {
    var parts = [];
    if (plateMode !== 'NONE') parts.push(PLATE_LABELS[plateMode]);
    if (textLayout !== 'NONE') parts.push(LAYOUT_LABELS[textLayout] + ' text');
    return parts.join(' \u00b7 ');
}

// Installed fonts ([{name, path}]) from /list_fonts, fetched once per page
// (the first scan of the system font folders takes a moment).
var _tp3dFontList = null;
function tp3dLoadFontList() {
    if (!_tp3dFontList) {
        _tp3dFontList = fetch('http://127.0.0.1:' + PORT + '/list_fonts', { cache: 'no-store' })
            .then(function(r) { if (!r.ok) throw new Error(r.status); return r.json(); })
            .catch(function(err) { _tp3dFontList = null; throw err; });
    }
    return _tp3dFontList;
}

// The tool card only holds a "Backplate settings" button (with a one-line
// summary); the settings themselves live in a popup: plate/shell + handle on
// the left, a 2D top view of the result in the middle
// (tp3dDrawBackplatePreview), text layout + texts on the right. Its Apply
// button is the tool card's.
function tp3dBuildShapeExtrasSection() {
    var section = document.getElementById('shapeExtrasSection');
    section.innerHTML = '';

    var openBtn = document.createElement('button');
    openBtn.type = 'button';
    openBtn.id = 'backplateBtn';
    openBtn.className = 'btn-plate-settings backplate-open-btn';
    openBtn.innerHTML = '<span class="backplate-btn-title">Backplate settings\u2026</span><span class="backplate-btn-summary" id="backplateSummary"></span>';
    openBtn.title = 'Choose the plate, shell, text and medal handle around the map';
    openBtn.addEventListener('click', tp3dOpenBackplateModal);
    section.appendChild(openBtn);

    var old = document.getElementById('backplateModal');
    if (old) old.remove();
    var modal = document.createElement('div');
    modal.id = 'backplateModal';
    modal.className = 'tp3d-modal backplate-modal';
    modal.innerHTML =
        '<div class="tp3d-modal-box backplate-box">' +
            '<div class="modal-header"><span>Backplate</span>' +
                '<button type="button" class="tp3d-modal-close-btn" title="Close">✕</button></div>' +
            '<div class="backplate-body shape-extras-ui">' +
                '<div class="backplate-col" id="backplateLeft"></div>' +
                '<div class="backplate-preview">' +
                    '<div class="bp-view-label">Top view</div>' +
                    '<svg id="backplateSvg" role="img" aria-label="Top view of the backplate"></svg>' +
                    '<div class="bp-view-label">Side view, from the front <span id="backplateSideNote"></span></div>' +
                    '<svg id="backplateSideSvg" role="img" aria-label="Side view of the backplate"></svg>' +
                    '<div class="backplate-caption" id="backplateCaption"></div></div>' +
                '<div class="backplate-col" id="backplateRight"></div>' +
            '</div>' +
            '<div class="backplate-footer"><span class="se-hint"><span class="backplate-note" id="backplateNote"></span>' +
                'Codes show this map’s own values. The map only changes once you apply.</span>' +
                '<span class="backplate-footer-btns"><button type="button" class="small-btn backplate-done">Close</button>' +
                '<button type="button" class="btn-send backplate-apply">Apply Backplate</button></span></div>' +
        '</div>';
    modal.addEventListener('click', function(ev) {
        if (ev.target === modal) modal.classList.remove('open');  // dimmed backdrop
    });
    modal.querySelector('.tp3d-modal-close-btn').addEventListener('click', function() { modal.classList.remove('open'); });
    modal.querySelector('.backplate-done').addEventListener('click', function() { modal.classList.remove('open'); });
    // Same as the tool card's own Apply button.
    modal.querySelector('.backplate-apply').addEventListener('click', function() {
        modal.classList.remove('open');
        var apply = document.querySelector('[data-apply="backplate"]');
        if (apply && !apply.disabled) apply.click();
    });
    document.body.appendChild(modal);

    var left = modal.querySelector('#backplateLeft');
    var right = modal.querySelector('#backplateRight');

    function label(parent, text) {
        var el = document.createElement('div');
        el.className = 'section-label';
        el.textContent = text;
        parent.appendChild(el);
    }
    function box(parent, id, className, aria) {
        var el = document.createElement('div');
        el.id = id;
        el.className = className;
        if (aria) {
            el.setAttribute('role', 'group');
            el.setAttribute('aria-label', aria);
        }
        parent.appendChild(el);
        return el;
    }

    label(left, 'Plate / Shell');
    box(left, 'plateModeOptions', 'shape-extra-switch seg-pics', 'Plate or shell');
    box(left, 'plateModeSettings', 'shape-extra-settings');
    box(left, 'handleSettings', 'shape-extra-settings');

    label(right, 'Text Layout');
    box(right, 'textLayoutOptions', 'shape-extra-switch', 'Text layout');
    box(right, 'textLayoutSettings', 'shape-extra-settings');
}

function tp3dOpenBackplateModal() {
    var modal = document.getElementById('backplateModal');
    if (!modal) return;
    modal.classList.add('open');
    tp3dDrawBackplatePreview();  // the map's shape/size may have changed since
}

function tp3dUpdateBackplateSummary() {
    var el = document.getElementById('backplateSummary');
    if (!el) return;
    var summary = tp3dBackplateSummaryText();
    el.textContent = summary || 'Nothing chosen yet';
    document.getElementById('backplateBtn').classList.toggle('backplate-on', !!summary);
}

// Rebuilds both option groups for the target map's shape, keeping each
// selection if still valid (else None -- same rule as
// props.shape_update/plate_mode_update). Hides the button when there's no
// map a backplate can go around.
function tp3dRefreshShapeExtras() {
    var section = document.getElementById('shapeExtrasSection');
    if (!section) return;
    if (!document.getElementById('plateModeOptions')) tp3dBuildShapeExtrasSection();

    var shape = tp3dShapeExtraBase();
    var validPlates = PLATE_MODES_BY_SHAPE[shape];
    if (validPlates && tp3dBackplateTiled()) validPlates = ['NONE', 'SOLID_PLATE'];
    section.style.display = validPlates ? 'flex' : 'none';
    if (!validPlates) {
        var modal = document.getElementById('backplateModal');
        if (modal) modal.classList.remove('open');
        return;
    }

    if (validPlates.indexOf(plateMode) === -1 || (plateMode === 'SHELL' && !TP3D_SHAPE_EXTRAS_PREMIUM)) {
        plateMode = 'NONE';
    }
    var validLayouts = tp3dBackplateTiled() ? ['NONE'] : tp3dValidLayouts(shape, plateMode);
    if (validLayouts.indexOf(textLayout) === -1) textLayout = 'NONE';

    function renderOptions(container, options, selected, labels, onSelect, disabledOptions) {
        container.innerHTML = '';
        container.classList.toggle('shape-extra-grid', options.length === 4);
        options.forEach(function(ident) {
            var button = document.createElement('button');
            button.type = 'button';
            button.className = 'element-mode-btn' + (ident === selected ? ' active' : '');
            button.textContent = labels[ident];
            button.setAttribute('aria-pressed', ident === selected ? 'true' : 'false');
            button.title = ident === 'SHELL' ? 'Protective shell around the map' : labels[ident];
            if (disabledOptions && disabledOptions[ident]) {
                button.disabled = true;
                button.textContent = '🔒 ' + labels[ident];
                button.title = labels[ident] + ' is a Premium feature';
            }
            if (labels === PLATE_LABELS) button.insertBefore(tp3dPicture(PLATE_PICTURES[ident]), button.firstChild);
            button.addEventListener('click', function() { onSelect(ident); });
            container.appendChild(button);
        });
    }

    renderOptions(document.getElementById('plateModeOptions'), validPlates, plateMode, PLATE_LABELS, function(value) {
        layoutByPlate[plateMode] = textLayout;
        plateMode = value;
        textLayout = layoutByPlate[value] || textLayout;
        tp3dRefreshShapeExtras();
        tp3dBackplateNotify();
    }, TP3D_SHAPE_EXTRAS_PREMIUM ? null : { SHELL: true });

    renderOptions(document.getElementById('textLayoutOptions'), validLayouts, textLayout, LAYOUT_LABELS, function(value) {
        textLayout = value;
        // Auto-upgrade only for layouts that need a plate to sit on.
        if (LAYOUTS_REQUIRING_PLATE[textLayout] && plateMode === 'NONE') plateMode = 'SOLID_PLATE';
        tp3dRefreshShapeExtras();
        tp3dBackplateNotify();
    });

    tp3dRenderPlateSettings(document.getElementById('plateModeSettings'));
    tp3dRenderTextSettings(document.getElementById('textLayoutSettings'));
    tp3dRenderHandleSettings(document.getElementById('handleSettings'));
    tp3dUpdateBackplateSummary();
    tp3dDrawBackplatePreview();
}

function tp3dShapeExtraNumberRow(parent, key, labelText, opts) {
    var row = document.createElement('div');
    row.className = 'field-row';
    var label = document.createElement('label');
    label.textContent = labelText;
    if (opts.title) label.title = opts.title;
    var input = document.createElement('input');
    input.type = 'number';
    input.step = opts.step;
    // The arrows step from min: one off the step's grid (Slot Height's 0.4
    // with 0.5 steps) would give 3.4, 3.9... -- then it's only clamped below,
    // and the arrows step from 0 (3.5, 4).
    if (opts.min != null && Math.abs(opts.min / opts.step - Math.round(opts.min / opts.step)) < 1e-9) {
        input.min = opts.min;
    }
    if (opts.max != null) input.max = opts.max;
    if (SETTINGS_STATE[key] != null) input.value = SETTINGS_STATE[key];
    input.addEventListener('change', function() {
        var v = opts.integer ? parseInt(this.value, 10) : parseFloat(this.value);
        if (isNaN(v)) { this.value = SETTINGS_STATE[key]; return; }
        if (opts.min != null) v = Math.max(opts.min, v);
        if (opts.max != null) v = Math.min(opts.max, v);
        this.value = v;
        tp3dPushShapeSetting(key, v);
    });
    // Redraw the top view while typing; Blender still gets it on 'change'.
    input.addEventListener('input', function() {
        var v = parseFloat(this.value);
        if (isNaN(v)) return;
        if (opts.min != null && v < opts.min) return;
        if (opts.max != null && v > opts.max) return;
        SETTINGS_STATE[key] = v;
        tp3dDrawBackplatePreview();
    });
    row.appendChild(label);
    row.appendChild(input);
    parent.appendChild(row);
}

function tp3dRenderTextSettings(body) {
    body.innerHTML = '';
    var shape = tp3dShapeExtraBase();
    var fields = ((TEXT_FIELDS_BY_LAYOUT_SHAPE[textLayout] || {})[shape]) || [];
    body.style.display = fields.length ? 'flex' : 'none';

    if (fields.length) {
        // Font -- a dropdown of the installed fonts (picker_server.py's
        // /list_fonts; a browser file dialog can't browse the Windows Fonts
        // folder -- it's a shell virtual folder that shows up empty there).
        var fontRow = document.createElement('div');
        fontRow.className = 'field-row';
        var fontLabel = document.createElement('label');
        fontLabel.textContent = 'Font';
        var fontSelect = document.createElement('select');
        fontSelect.className = 'se-font-select';
        function fontOption(name, path) {
            var opt = document.createElement('option');
            opt.value = path;
            opt.textContent = name;
            opt.title = path || 'Default font';
            return opt;
        }
        // Keeps the current font selectable even before/without the list (or
        // when it isn't an installed one), under its file name.
        function ensureFontOption(path) {
            if (!path) return;
            for (var i = 0; i < fontSelect.options.length; i++) {
                if (fontSelect.options[i].value === path) return;
            }
            var label = path.split(/[\\/]/).pop().replace(/\.[^.]+$/, '');
            fontSelect.insertBefore(fontOption(label, path), fontSelect.options[1] || null);
        }
        function syncFontSelect() {
            var current = SETTINGS_STATE.textFont || '';
            ensureFontOption(current);
            fontSelect.value = current;
            fontSelect.title = current || 'Default font';
        }
        fontSelect.appendChild(fontOption('Default font', ''));
        syncFontSelect();
        tp3dLoadFontList().then(function(fonts) {
            var current = SETTINGS_STATE.textFont || '';
            fonts.forEach(function(f) {
                if (f.path !== current) fontSelect.appendChild(fontOption(f.name, f.path));
                else fontSelect.options[1].textContent = f.name;  // real name for the current one
            });
            syncFontSelect();
        }).catch(function() {});
        fontSelect.addEventListener('change', function() {
            tp3dPushShapeSetting('textFont', this.value);
            this.title = this.value || 'Default font';
        });
        fontRow.appendChild(fontLabel);
        fontRow.appendChild(fontSelect);
        body.appendChild(fontRow);

        tp3dShapeExtraNumberRow(body, 'textSizeTitle', 'Title Text Size',
            { step: 1, min: 0, max: 1000, integer: true, title: "Keep 0 to use value from 'Text Size'" });
        tp3dShapeExtraNumberRow(body, 'textSize', 'Text Size', { step: 1, min: 0, max: 1000, integer: true });

        if (textLayout === 'OUTER_EDGE' || textLayout === 'CURVED' || textLayout === 'FRONT_FACE') {
            var insetRow = document.createElement('div');
            insetRow.className = 'field-row';
            var insetLabel = document.createElement('label');
            insetLabel.textContent = 'Inset Text';
            insetLabel.title = 'Carve text into the plate surface instead of raising it';
            var insetInput = document.createElement('input');
            insetInput.type = 'checkbox';
            insetInput.checked = !!SETTINGS_STATE.textPlacement;
            insetInput.addEventListener('change', function() { tp3dPushShapeSetting('textPlacement', this.checked); });
            insetRow.appendChild(insetLabel);
            insetRow.appendChild(insetInput);
            body.appendChild(insetRow);
        }

        var textLabel = document.createElement('div');
        textLabel.className = 'se-section-label';
        textLabel.textContent = 'Text (Goes Counter-Clockwise) ↺';
        body.appendChild(textLabel);

        fields.forEach(function(textProp) {
            var iconProp = FIELD_TO_ICON[textProp];
            var row = document.createElement('div');
            row.className = 'se-text-row';
            var iconBtn = document.createElement('button');
            iconBtn.type = 'button';
            iconBtn.className = 'se-icon-btn tp3d-icon-btn';
            iconBtn.setAttribute('aria-haspopup', 'dialog');
            var renderIconBtn = function() {
                var id = tp3dFieldIconId(SETTINGS_STATE, textProp);
                iconBtn.innerHTML = tp3dTextIconSvg(id) + '<span class="tp3d-icon-name"></span>';
                iconBtn.querySelector('.tp3d-icon-name').textContent = tp3dTextIconLabel(id);
                iconBtn.title = 'Icon in front of the text: ' + tp3dTextIconLabel(id);
                if (tp3dIsMdiIcon(id) && !tp3dMdiIcons) {
                    tp3dLoadMdiIcons().then(function(data) { if (data) renderIconBtn(); });
                }
            };
            renderIconBtn();
            iconBtn.addEventListener('click', function() {
                tp3dOpenTextIconPicker(tp3dFieldIconId(SETTINGS_STATE, textProp), function(id) {
                    if (tp3dIsMdiIcon(id)) {
                        tp3dPushShapeSetting(iconProp + 'Mdi', id.slice(TP3D_MDI_PREFIX.length));
                        tp3dPushShapeSetting(iconProp, 'mdi');
                    } else {
                        tp3dPushShapeSetting(iconProp, id);
                    }
                    renderIconBtn();
                });
            });
            row.appendChild(iconBtn);
            var textInput = document.createElement('input');
            textInput.type = 'text';
            textInput.value = SETTINGS_STATE[textProp] != null ? SETTINGS_STATE[textProp] : '';
            if (tp3dRibbonLockedField(textProp)) {
                // Kept as it is, just not built while the slot takes its spot.
                row.classList.add('se-text-locked');
                iconBtn.disabled = true;
                textInput.disabled = true;
                textInput.value = '';
                textInput.placeholder = '\uD83D\uDD12 ' + BACKPLATE_FIELD_LABELS[textProp] + ' \u2013 ribbon slot';
                textInput.title = 'Ribbon Slots take this spot. Turn them off to use it.';
                textInput.setAttribute('aria-label', BACKPLATE_FIELD_LABELS[textProp] + ' (locked: ribbon slot)');
                row.appendChild(textInput);
                body.appendChild(row);
                return;
            }
            // Same name the top view writes at the field's spot while empty.
            textInput.placeholder = BACKPLATE_FIELD_LABELS[textProp];
            textInput.setAttribute('aria-label', BACKPLATE_FIELD_LABELS[textProp]);
            textInput.title = 'Codes = {name} | {length} | {elevation} | {duration} | {date} | {speed} | {scale}';
            textInput.addEventListener('change', function() { tp3dPushShapeSetting(textProp, this.value); });
            textInput.addEventListener('input', function() {
                SETTINGS_STATE[textProp] = this.value;  // pushed on 'change'
                tp3dDrawBackplatePreview();
            });
            row.appendChild(textInput);
            body.appendChild(row);
        });

        var hint = document.createElement('div');
        hint.className = 'se-hint';
        hint.textContent = 'Codes: {name} {length} {elevation} {duration} {date} {speed} {scale}';
        body.appendChild(hint);
    }

}

function tp3dRenderPlateSettings(body) {
    body.innerHTML = '';
    body.style.display = plateMode === 'NONE' ? 'none' : 'flex';
    if (plateMode === 'NONE') return;

    if (plateMode === 'SOLID_PLATE') {
        tp3dShapeExtraNumberRow(body, 'plateThickness', 'Plate Height (mm)', { step: 0.5 });
        tp3dShapeExtraNumberRow(body, 'plateBorder', 'Border Thickness (mm)',
            { step: 1, min: 0, max: 500, title: 'How far the plate reaches past the map on each side' });
        tp3dShapeExtraNumberRow(body, 'plateInsertValue', 'Map Inset Depth (mm)',
            { step: 0.5, title: 'How far down the map object should be in the plate' });
        tp3dShapeExtraNumberRow(body, 'plateBevel', 'Plate Bevel',
            { step: 0.1, min: 0, max: 50, title: 'Bevel the top and bottom edges of the plate (0 to disable)' });
    } else {
        tp3dShapeExtraNumberRow(body, 'shellExtraHeight', 'Shell Extra Height (mm)', { step: 0.5, min: 0 });
        tp3dShapeExtraNumberRow(body, 'shellWallThickness', 'Shell Width (mm)', { step: 0.1, min: 0.1 });
    }

}

function tp3dRenderHandleSettings(body) {
    body.innerHTML = '';
    body.style.display = plateMode === 'NONE' ? 'none' : 'flex';
    if (plateMode === 'NONE' || plateMode === 'SHELL' || tp3dBackplateTiled()) {
        body.style.display = 'none';
        return;
    }

    var handleLabel = document.createElement('div');
    handleLabel.className = 'se-section-label';
    handleLabel.textContent = 'Medal Handle';
    body.appendChild(handleLabel);

    var handleRow = document.createElement('div');
    handleRow.className = 'field-row';
    var handleSwitch = document.createElement('div');
    handleSwitch.className = 'se-handle-switch';
    var current = TP3D_SHAPE_EXTRAS_PREMIUM ? (SETTINGS_STATE.handleStyle || 'NONE') : 'NONE';
    [['NONE', 'None'], ['ROUND', 'Round'], ['FLAT', 'Flat']].forEach(function(h) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'element-mode-btn' + (current === h[0] ? ' active' : '');
        b.textContent = h[1];
        if (h[0] !== 'NONE' && !TP3D_SHAPE_EXTRAS_PREMIUM) {
            b.disabled = true;
            b.textContent = '🔒 ' + h[1];
            b.title = 'Medal handles are a Premium feature';
        }
        b.addEventListener('click', function() {
            tp3dPushShapeSetting('handleStyle', h[0]);
            handleSwitch.querySelectorAll('button').forEach(function(x) { x.classList.toggle('active', x === b); });
        });
        handleSwitch.appendChild(b);
    });
    handleRow.appendChild(handleSwitch);
    body.appendChild(handleRow);
    tp3dRenderRibbonSettings(body);
}

// The Ribbon Slots toggle with its sizes (backplate generator's #ribbonSection).
function tp3dRenderRibbonSettings(body) {
    if (!tp3dRibbonSlotsOffered()) return;
    var label = document.createElement('div');
    label.className = 'se-section-label';
    label.textContent = 'Ribbon Slots';
    body.appendChild(label);

    var row = document.createElement('div');
    row.className = 'field-row';
    var rowLabel = document.createElement('label');
    rowLabel.textContent = 'Cut ribbon slots';
    rowLabel.title = "The medal holder's ribbon slot, cut through the border above and below the map";
    var box = document.createElement('input');
    box.type = 'checkbox';
    box.id = 'ribbonSlotsToggle';
    box.checked = tp3dRibbonSlotsOn();
    rowLabel.htmlFor = box.id;
    if (!TP3D_SHAPE_EXTRAS_PREMIUM) {
        box.disabled = true;
        rowLabel.textContent = '\uD83D\uDD12 ' + rowLabel.textContent;
        rowLabel.title = box.title = 'Ribbon slots are a Premium feature';
        row.classList.add('se-premium-locked');
    }
    box.addEventListener('change', function() {
        SETTINGS_STATE.ribbonSlots = this.checked;
        tp3dRenderTextSettings(document.getElementById('textLayoutSettings'));
        tp3dRenderHandleSettings(document.getElementById('handleSettings'));
        tp3dPushShapeSetting('ribbonSlots', this.checked);
    });
    row.appendChild(rowLabel);
    row.appendChild(box);
    body.appendChild(row);
    if (!box.checked) return;

    tp3dShapeExtraNumberRow(body, 'ribbonCutoutWidth', 'Cutout Size (mm)',
        { step: 1, min: 1, max: 1000, title: 'Length of each ribbon slot, shortened if the border is too narrow' });
    tp3dShapeExtraNumberRow(body, 'ribbonSlotHeight', 'Slot Height (mm)',
        { step: 0.5, min: RIBBON_SLOT_MIN, max: 20, title: 'Height of each ribbon slot, lowered if the border is too narrow' });
    var hint = document.createElement('div');
    hint.className = 'se-hint';
    hint.id = 'ribbonSlotsHint';
    body.appendChild(hint);
    tp3dUpdateRibbonHint();
}

// Under the toggle: which text spots the slots take, and whether they had
// to shrink to fit the border (from the top view's fit).
var _tp3dRibbonFit = null;
function tp3dUpdateRibbonHint() {
    var hint = document.getElementById('ribbonSlotsHint');
    if (!hint) return;
    var parts = [];
    if (RIBBON_SLOT_LAYOUTS[textLayout]) {
        var spots = (BACKPLATE_TEXT_SPOTS[textLayout] || {})[tp3dShapeExtraBase()] || {};
        var locked = Object.keys(spots).filter(tp3dRibbonLockedField).map(function(f) { return BACKPLATE_FIELD_LABELS[f]; });
        if (locked.length) parts.push(locked.join(' and ') + (locked.length > 1 ? ' are' : ' is') + ' locked: the slots take the top and bottom of the border.');
    }
    var fit = _tp3dRibbonFit;
    if (fit && fit.count < 2) {
        parts.push('\u26A0 The border is too narrow for ' + (fit.count ? 'one of the slots' : 'the slots') + '. Make it thicker.');
    } else if (fit && fit.shrunk) {
        parts.push('\u26A0 The slots were made smaller to fit the border (' + fit.width.toFixed(1) + ' \u00d7 ' + fit.height.toFixed(1) + ' mm).');
    }
    hint.textContent = parts.join(' ');
    hint.style.display = parts.length ? '' : 'none';
}

// accessories.backplate.fit_ribbon_slots in 2D: the top and bottom slot
// (stadiums centred on x = 0) in the border, kept RIBBON_SLOT_WALL from the
// plate's edge and from the map. [{y, width, height, shrunk}].
function tp3dFitRibbonSlots(outerPts, mapPts) {
    var wall = RIBBON_SLOT_WALL;
    var want = Math.max(1, parseFloat(SETTINGS_STATE.ribbonCutoutWidth) || 35);
    var wantH = Math.max(RIBBON_SLOT_MIN, parseFloat(SETTINGS_STATE.ribbonSlotHeight) || 3);
    function inside(pts, x, y) {
        var c = false;
        for (var i = 0, j = pts.length - 1; i < pts.length; j = i++) {
            var xi = pts[i][0], yi = pts[i][1], xj = pts[j][0], yj = pts[j][1];
            if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) c = !c;
        }
        return c;
    }
    function edgeDist(pts, x, y) {
        var d = Infinity;
        for (var i = 0, j = pts.length - 1; i < pts.length; j = i++) {
            var ax = pts[j][0], ay = pts[j][1], dx = pts[i][0] - ax, dy = pts[i][1] - ay;
            var len = dx * dx + dy * dy;
            var t = len ? Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / len)) : 0;
            d = Math.min(d, Math.hypot(x - ax - t * dx, y - ay - t * dy));
        }
        return d;
    }
    function ok(x, y) {
        var tol = 1e-4;
        return inside(outerPts, x, y) && edgeDist(outerPts, x, y) >= wall - tol &&
            !inside(mapPts, x, y) && edgeDist(mapPts, x, y) >= wall - tol;
    }
    function fits(half, h, y) {
        var r = h / 2;
        for (var k = 0; k <= 24; k++) {
            var a = Math.PI * k / 24;  // each round end, then the straight sides
            if (!ok(half + r * Math.sin(a), y + r * Math.cos(a)) || !ok(-half - r * Math.sin(a), y - r * Math.cos(a))) return false;
        }
        for (var m = 0; m <= 8; m++) {
            var x = -half + 2 * half * m / 8;
            if (!ok(x, y + r) || !ok(x, y - r)) return false;
        }
        return true;
    }
    var ob = tp3dBounds(outerPts);
    var slots = [];
    [1, -1].forEach(function(sign) {
        // The free band straight up (down) from the centre, nearest the map.
        var reach = 2 * Math.max(ob.maxy, -ob.miny, 1);
        var lo = null, hi = null, step = reach / 2000;
        for (var t = 0; t <= reach; t += step) {
            var free = ok(0, sign * t);
            if (free && lo === null) lo = t;
            if (lo !== null) { if (free) hi = t; else break; }
        }
        if (lo === null || hi === null) return;
        var h = Math.min(wantH, hi - lo);
        if (h < RIBBON_SLOT_MIN) return;
        var y = sign * (lo + hi) / 2;
        if (!fits(0, h, y)) return;
        var seg = Math.max(0, (want - h) / 2);
        if (!fits(seg, h, y)) {
            var a = 0, b = seg;
            for (var n = 0; n < 30; n++) { var mid = (a + b) / 2; if (fits(mid, h, y)) a = mid; else b = mid; }
            seg = a;
        }
        var width = 2 * seg + h;
        slots.push({ y: y, width: width, height: h, shrunk: width < want - 0.05 || h < wantH - 0.05 });
    });
    return slots;
}

// ── Backplate top view ───────────────────────────────────────────────────
// A 2D sketch of what Shape Extras will build, in mm, seen from above:
// the map outline, the plate/shell around it, the texts at their spots and
// the medal handle. Mirrors the Blender side's own geometry -- the outlines
// of utils.primitives, plate.create_generic_plate's _expand_outline, and
// utils.text_layouts' field angles/radii (incl. its _polygon_radius_at_angle).

// prop -> [angle (deg, CCW from +X), flip] per layout and shape, from
// text_layouts' OUTER_EDGE_FIELDS / FRONT_FACE_FIELDS / CURVED_RING_FIELDS /
// ON_MAP_FIELDS.
var BACKPLATE_TEXT_SPOTS = {
    OUTER_EDGE: {
        HEXAGON: { titlefield: [90, 1], textfield1: [150, 1], textfield2: [210, 0], textfield3: [270, 0], textfield4: [330, 0], textfield5: [30, 1] },
        OCTAGON: { titlefield: [90, 1], textfield5: [135, 1], textfield6: [180, 0], textfield1: [225, 0], textfield2: [270, 0],
                   textfield3: [315, 0], textfield7: [0, 0], textfield4: [45, 1] },
        SQUARE: { titlefield: [90, 1], textfield1: [180, 0], textfield2: [270, 0], textfield3: [0, 0] }
    },
    FRONT_FACE: {
        HEXAGON: { titlefield: [90], textfield1: [150], textfield2: [210], textfield3: [270], textfield4: [330], textfield5: [30] },
        OCTAGON: { titlefield: [90], textfield1: [225], textfield2: [270], textfield3: [315] },
        SQUARE: { titlefield: [90], textfield1: [180], textfield2: [270], textfield3: [0] }
    },
    CURVED: { CIRCLE: { titlefield: [90], textfield1: [180], textfield2: [270], textfield3: [0] } },
    ON_MAP: { HEXAGON: { titlefield: [90, 0], textfield1: [150, 1], textfield2: [210, 0], textfield3: [270, 0],
                         textfield4: [330, 0], textfield5: [30, 1] } }
};
var BACKPLATE_FIELD_LABELS = {
    titlefield: 'Title', textfield1: 'Text 1', textfield2: 'Text 2', textfield3: 'Text 3',
    textfield4: 'Text 4', textfield5: 'Text 5', textfield6: 'Text 6', textfield7: 'Text 7'
};
// Example values for the codes, used where the target map has none of its
// own (tp3dBackplateTarget().codes: post_process.map_text_codes -- exactly
// what Blender writes). Like text_objects.replaceShapeText, only the first
// code found (in this order, its SHAPE_TEXT_CODES) is filled in.
var BACKPLATE_CODE_SAMPLES = [
    ['{length}', '42.20km'], ['{elevation}', '1250.00m'], ['{duration}', '3:45:12'], ['{date}', '2026-05-17'],
    ['{speed}', '11.25 km/h'], ['{scale}', '1:50000'], ['{name}', 'My Trail']
];

function tp3dSampleText(text) {
    var target = tp3dBackplateTarget();
    var codes = (target && target.codes) || {};
    for (var i = 0; i < BACKPLATE_CODE_SAMPLES.length; i++) {
        var code = BACKPLATE_CODE_SAMPLES[i][0];
        if (text.indexOf(code) !== -1) {
            var value = typeof codes[code] === 'string' ? codes[code] : BACKPLATE_CODE_SAMPLES[i][1];
            // Python's str.replace: every occurrence of that one code.
            return text.split(code).join(value);
        }
    }
    return text;
}

// The map's outline in mm, centered, y up -- same construction per shape as
// utils.primitives. A rectangle (SQUARE) has the target map's own width/height.
function tp3dBackplateMapOutline(base, size) {
    var pts = [], i, a, h = size / 2;
    if (base === 'HEXAGON') {
        for (i = 0; i < 6; i++) { a = Math.PI / 3 * i; pts.push([h * Math.cos(a), h * Math.sin(a)]); }
    } else if (base === 'OCTAGON') {
        var t = h * (Math.SQRT2 - 1);
        pts = [[h, t], [t, h], [-t, h], [-h, t], [-h, -t], [-t, -h], [t, -h], [h, -t]];
    } else if (base === 'CIRCLE') {
        for (i = 0; i < 96; i++) { a = 2 * Math.PI * i / 96; pts.push([h * Math.cos(a), h * Math.sin(a)]); }
    } else {
        var target = tp3dBackplateTarget();
        var w = (target && target.width) || size, ht = (target && target.height) || size;
        pts = [[-w / 2, -ht / 2], [w / 2, -ht / 2], [w / 2, ht / 2], [-w / 2, ht / 2]];
    }
    return pts;
}

function tp3dBounds(pts) {
    var b = { minx: Infinity, miny: Infinity, maxx: -Infinity, maxy: -Infinity };
    pts.forEach(function(p) {
        b.minx = Math.min(b.minx, p[0]); b.maxx = Math.max(b.maxx, p[0]);
        b.miny = Math.min(b.miny, p[1]); b.maxy = Math.max(b.maxy, p[1]);
    });
    return b;
}

var BACKPLATE_INRADIUS_COS = { HEXAGON: Math.cos(Math.PI / 6), OCTAGON: Math.cos(Math.PI / 8), CIRCLE: 1 };

// plate.measured_inradius
function tp3dMeasuredInradius(pts, base) {
    var b = tp3dBounds(pts);
    var r = Math.max((b.maxx - b.minx) / 2, (b.maxy - b.miny) / 2);
    return base in BACKPLATE_INRADIUS_COS ? r * BACKPLATE_INRADIUS_COS[base] : r;
}

// plate._expand_outline: radial shapes scale uniformly so every edge moves
// out by `grow`; squares/rectangles scale per axis.
function tp3dExpandOutline(pts, grow, base) {
    if (grow <= 0) return pts;
    var b = tp3dBounds(pts);
    var cx = (b.minx + b.maxx) / 2, cy = (b.miny + b.maxy) / 2;
    var kx, ky;
    if (base in BACKPLATE_INRADIUS_COS) {
        var inr = tp3dMeasuredInradius(pts, base);
        kx = ky = (inr + grow) / inr;
    } else {
        kx = (b.maxx - b.minx + 2 * grow) / (b.maxx - b.minx);
        ky = (b.maxy - b.miny + 2 * grow) / (b.maxy - b.miny);
    }
    return pts.map(function(p) { return [cx + (p[0] - cx) * kx, cy + (p[1] - cy) * ky]; });
}

// text_layouts._polygon_radius_at_angle (same corner assumption included).
// *rect* ([halfW, halfH] of a SQUARE map, text_layouts._rect_half_extents)
// makes it a box: inradius is the long side's distance, and the same offset
// past the map's edge applies to both sides.
function tp3dRadiusAtAngle(inradius, base, a, rect) {
    if (rect) {
        var grow = inradius - Math.max(rect[0], rect[1]);
        var c = Math.abs(Math.cos(a)), s = Math.abs(Math.sin(a));
        return Math.min(c > 1e-9 ? (rect[0] + grow) / c : Infinity, s > 1e-9 ? (rect[1] + grow) / s : Infinity);
    }
    var n = { HEXAGON: 6, OCTAGON: 8 }[base];
    if (!n) return inradius;
    var half = Math.PI / n;
    var dev = (a % (2 * half)) - half;
    return inradius / Math.cos(dev);
}

// The chosen font file, loaded so the top view draws text in the font Blender
// will use (picker_server's /font_file; '' = Blender's default text font).
// {path: {family, loading}}, family null until loaded -- or for good, if the
// browser can't read that file (e.g. a .pfb); the page font is used then.
var _tp3dPreviewFonts = {};
function tp3dPreviewFontFamily(path) {
    var key = path || '';
    if (!_tp3dPreviewFonts[key]) {
        var entry = { family: null, loading: true };
        _tp3dPreviewFonts[key] = entry;
        if (typeof FontFace === 'undefined') return null;
        var family = 'tp3dPreviewFont' + Object.keys(_tp3dPreviewFonts).length;
        new FontFace(family, 'url("/font_file?path=' + encodeURIComponent(key) + '")').load()
            .then(function(face) {
                document.fonts.add(face);
                entry.family = family;
            })
            .catch(function() {})
            .then(function() {
                entry.loading = false;
                tp3dDrawBackplatePreview();
            });
    }
    return _tp3dPreviewFonts[key].family;
}

function tp3dSvgPoints(pts) {
    return pts.map(function(p) { return p[0].toFixed(2) + ',' + (-p[1]).toFixed(2); }).join(' ');
}

// The target map's shape rotation (deg, CCW), as Blender applied it -- 0 for
// a circle.
function tp3dPreviewRotation() {
    var target = tp3dBackplateTarget();
    if (!target || target.shape === 'CIRCLE') return 0;
    return Number(target.rotation) || 0;
}

function tp3dRotatePts(pts, deg) {
    if (!pts || !deg) return pts;
    var a = deg * Math.PI / 180, c = Math.cos(a), s = Math.sin(a);
    return pts.map(function(p) { return [p[0] * c - p[1] * s, p[0] * s + p[1] * c]; });
}

function tp3dDrawBackplatePreview() {
    var svg = document.getElementById('backplateSvg');
    var modal = document.getElementById('backplateModal');
    // Only kept current while it's visible -- opening redraws anyway.
    if (!svg || !modal || !modal.classList.contains('open')) return;
    var NS = 'http://www.w3.org/2000/svg';
    var base = tp3dShapeExtraBase();
    var target = tp3dBackplateTarget();
    var size = (target && Math.max(target.width, target.height)) || 100;
    var st = SETTINGS_STATE;
    var num = function(key, dflt) { var v = parseFloat(st[key]); return isFinite(v) ? v : dflt; };

    var mapPts = tp3dBackplateMapOutline(base, size);
    var outerPts = null, cavityPts = null;
    if (plateMode === 'SOLID_PLATE') {
        outerPts = tp3dExpandOutline(mapPts, num('plateBorder', 10), base);
    } else if (plateMode === 'SHELL') {
        var tol = num('singleColorModeTolerance', 0.2);
        outerPts = tp3dExpandOutline(mapPts, tol + num('shellWallThickness', 1), base);
        cavityPts = tp3dExpandOutline(mapPts, tol, base);
    }

    while (svg.firstChild) svg.removeChild(svg.firstChild);
    var fontFamily = tp3dPreviewFontFamily(st.textFont);
    svg.classList.toggle('bp-real-font', !!fontFamily);
    svg.style.setProperty('--bp-font', fontFamily ? '"' + fontFamily + '"' : 'inherit');
    function el(tag, attrs, parent) {
        var e = document.createElementNS(NS, tag);
        Object.keys(attrs).forEach(function(k) { e.setAttribute(k, attrs[k]); });
        (parent || svg).appendChild(e);
        return e;
    }

    // Keep the top-down preview aligned to the map frame; rotation remains
    // reflected in the side-view dimensions and in the generated model.
    var rotDeg = 0;
    var sideViewRotation = tp3dPreviewRotation();
    var shownMap = tp3dRotatePts(mapPts, sideViewRotation);
    var shownOuter = tp3dRotatePts(outerPts, sideViewRotation);
    var shownCavity = tp3dRotatePts(cavityPts, sideViewRotation);
    var all = mapPts.concat(outerPts || []);
    var b = tp3dBounds(all);
    var top = b.maxy;

    // Plate / shell, then the map on top.
    if (outerPts) el('polygon', { points: tp3dSvgPoints(outerPts), class: 'bp-plate' });
    if (cavityPts) el('polygon', { points: tp3dSvgPoints(cavityPts), class: 'bp-cavity' });
    var insetMap = plateMode === 'SOLID_PLATE' && num('plateInsertValue', 0) > 0;
    el('polygon', { points: tp3dSvgPoints(mapPts), class: 'bp-map' + (insetMap ? ' bp-map-inset' : '') });
    var mapLabel = el('text', { x: 0, y: 0, class: 'bp-map-label', 'font-size': (size * 0.06).toFixed(2) });
    mapLabel.textContent = 'Map';

    // Medal handle (Premium) on the plate's top edge -- sizes from
    // utils_pe.add_medal_handle.
    var handle = TP3D_SHAPE_EXTRAS_PREMIUM ? (st.handleStyle || 'NONE') : 'NONE';
    if (outerPts && plateMode === 'SOLID_PLATE' && handle !== 'NONE') {
        var y0 = -(top - 1);  // overlaps the plate a little, like the real one
        if (handle === 'ROUND') {
            el('path', { class: 'bp-plate', d: 'M -8 ' + y0 + ' L -8 ' + (y0 - 8) + ' A 8 8 0 0 1 8 ' + (y0 - 8) + ' L 8 ' + y0 + ' Z' });
            el('circle', { cx: 0, cy: y0 - 8, r: 5, class: 'bp-hole' });
            top += 15;
        } else {
            el('rect', { x: -23, y: y0 - 9, width: 46, height: 9, class: 'bp-plate' });
            el('rect', { x: -20, y: y0 - 6, width: 40, height: 3, class: 'bp-hole' });
            top += 8;
        }
    }

    // Ribbon slots, through the plate's border.
    _tp3dRibbonFit = null;
    if (outerPts && tp3dRibbonSlotsOn()) {
        var ribbon = tp3dFitRibbonSlots(outerPts, mapPts);
        ribbon.forEach(function(r) {
            el('rect', { x: (-r.width / 2).toFixed(2), y: (-r.y - r.height / 2).toFixed(2),
                         width: r.width.toFixed(2), height: r.height.toFixed(2),
                         rx: (r.height / 2).toFixed(2), class: 'bp-hole bp-ribbon-slot' });
        });
        _tp3dRibbonFit = { count: ribbon.length, shrunk: ribbon.some(function(r) { return r.shrunk; }),
                           width: ribbon.length ? Math.min.apply(null, ribbon.map(function(r) { return r.width; })) : 0,
                           height: ribbon.length ? Math.min.apply(null, ribbon.map(function(r) { return r.height; })) : 0 };
    }
    tp3dUpdateRibbonHint();

    // Texts.
    var spots = (BACKPLATE_TEXT_SPOTS[textLayout] || {})[base] || {};
    if (tp3dRibbonSlotsOn() && RIBBON_SLOT_LAYOUTS[textLayout]) {
        // The slots take the top and bottom spots: no text there.
        var openSpots = {};
        Object.keys(spots).forEach(function(f) { if (!tp3dRibbonLockedField(f)) openSpots[f] = spots[f]; });
        spots = openSpots;
    }
    var inner = tp3dMeasuredInradius(mapPts, base);
    var outer = outerPts ? tp3dMeasuredInradius(outerPts, base) : inner;
    var mb = tp3dBounds(mapPts);
    var rect = base === 'SQUARE' ? [(mb.maxx - mb.minx) / 2, (mb.maxy - mb.miny) / 2] : null;
    var bodySize = num('textSize', 5) || 5;
    var titleSize = num('textSizeTitle', 0) || bodySize;
    var inset = !!st.textPlacement && textLayout !== 'ON_MAP';
    var extra = 0;  // room needed outside the plate (Front Face labels)
    Object.keys(spots).forEach(function(prop, i) {
        var angle = spots[prop][0], flip = spots[prop][1];
        var a = angle * Math.PI / 180;
        var raw = String(st[prop] == null ? '' : st[prop]);
        var empty = !raw.trim();
        var text = empty ? BACKPLATE_FIELD_LABELS[prop] : tp3dSampleText(raw);
        var mm = prop === 'titlefield' ? titleSize : bodySize;
        var cls = 'bp-text' + (empty ? ' bp-text-empty' : '') + (inset ? ' bp-text-inset' : '');
        var fontSize = (mm * 1.4).toFixed(2);  // letters ~0.7 em tall
        // The icon text_objects.appendTextIcon adds in front of the text:
        // scaled to size/5, and the text shifted along to make room. An empty field
        // keeps its icon in Blender, so it's drawn without the label then.
        var icon = tp3dFieldIconShape(st, prop);
        var s = mm / 5;
        var iconW = icon ? (icon.maxx - icon.minx) * s : 0;
        var iconCls = 'bp-icon' + (inset ? ' bp-text-inset' : '');
        function iconPath(transform, parent) {
            el('path', { d: icon.d, class: iconCls, transform: transform + ' ' + icon.transform(s) }, parent);
        }
        // Measured text width (mm), 0 for an empty field with an icon.
        function textWidth(textEl) {
            try { return textEl.getComputedTextLength(); } catch (e) { return 0; }
        }

        var x, y, rot;
        if (textLayout === 'CURVED') {
            var r = (inner + outer) / 2, span = Math.PI / 2.2;
            var upper = Math.sin(a) > 0;  // same test as apply_curved_ring_layout
            var a0 = upper ? a + span : a - span, a1 = upper ? a - span : a + span;
            var pathId = 'bpArc' + i;
            el('path', { id: pathId, fill: 'none', d: 'M ' + (r * Math.cos(a0)).toFixed(2) + ' ' + (-r * Math.sin(a0)).toFixed(2) +
                ' A ' + r + ' ' + r + ' 0 0 ' + (upper ? 1 : 0) + ' ' + (r * Math.cos(a1)).toFixed(2) + ' ' + (-r * Math.sin(a1)).toFixed(2) });
            var tw = 0;
            if (!(empty && icon)) {
                var tEl = el('text', { class: cls, 'font-size': fontSize });
                var tp = el('textPath', { href: '#' + pathId, startOffset: '50%' }, tEl);
                tp.textContent = text;
                tw = empty ? 0 : textWidth(tEl);
            }
            if (icon) {
                // The text stays centered on its angle (apply_curved_ring_layout
                // measures its anchor before the icon joins); the icon sits
                // that far before it along the ring, upright like the text.
                var dist = tw / 2 + 0.5 * s + iconW / 2 + 0.5;
                var ia = upper ? a + dist / r : a - dist / r;
                var deg = ia * 180 / Math.PI + (upper ? -90 : 90);
                iconPath('translate(' + (r * Math.cos(ia)).toFixed(2) + ' ' + (-r * Math.sin(ia)).toFixed(2) + ') rotate(' + (-deg).toFixed(2) + ')');
            }
            return;
        }
        var reversed = false;  // drawn turned 180 deg (readability): icon on the other side
        if (textLayout === 'ON_MAP') {
            var rm = (size / 2 * 0.9) * Math.cos(Math.PI / 6);
            x = prop === 'titlefield' ? 0 : Math.cos(a) * rm;
            y = prop === 'titlefield' ? rm : Math.sin(a) * rm;
            rot = (prop === 'titlefield' ? 0 : angle + 90 + (flip ? 180 : 0)) + rotDeg;
        } else if (textLayout === 'FRONT_FACE') {
            // On the side wall -- seen from above, just outside the edge.
            var rf = tp3dRadiusAtAngle(outer, base, a, rect) + mm * 0.9;
            x = Math.cos(a) * rf; y = Math.sin(a) * rf;
            rot = angle + 90 + rotDeg;
            if (Math.cos(rot * Math.PI / 180) < -1e-6) { rot += 180; reversed = true; }  // keep it readable
            cls += ' bp-text-side';
            extra = Math.max(extra, mm * 1.8);
        } else {
            var rr = tp3dRadiusAtAngle((inner + outer) / 2, base, a, rect);
            x = Math.cos(a) * rr; y = Math.sin(a) * rr;
            rot = angle + 90 + (flip ? 180 : 0) + rotDeg;
        }
        var turned = tp3dRotatePts([[x, y]], rotDeg)[0];
        x = turned[0]; y = turned[1];
        // Text and icon in the text's own frame (x = reading direction).
        var g = el('g', { transform: 'translate(' + x.toFixed(2) + ' ' + (-y).toFixed(2) + ') rotate(' + (-rot) + ')' });
        var dir = reversed ? -1 : 1;
        var w = 0;
        if (!(empty && icon)) {
            var t = el('text', { class: cls, 'font-size': fontSize }, g);
            t.textContent = text;
            w = empty ? 0 : textWidth(t);
            if (icon) t.setAttribute('x', (dir * (iconW / 2 + 0.5)).toFixed(2));
        }
        if (icon) {
            var ix = -dir * (w / 2 + 0.5 * s);
            iconPath('translate(' + ix.toFixed(2) + ' 0)', g);
        }
    });

    // Fit the view around everything, with a margin.
    var pad = Math.max(b.maxx - b.minx, top - b.miny) * 0.08 + extra;
    var vx = b.minx - pad, vy = -top - pad, vw = b.maxx - b.minx + 2 * pad, vh = top - b.miny + 2 * pad;
    svg.setAttribute('viewBox', [vx, vy, vw, vh].map(function(v) { return v.toFixed(2); }).join(' '));

    tp3dDrawBackplateSide({ mapPts: shownMap, outerPts: shownOuter, cavityPts: shownCavity, spots: spots,
                            bodySize: bodySize, titleSize: titleSize, inset: inset });

    var caption = document.getElementById('backplateCaption');
    if (caption) {
        var ob = tp3dBounds(shownOuter || shownMap);
        var dims = (ob.maxx - ob.minx).toFixed(0) + ' × ' + (ob.maxy - ob.miny).toFixed(0) + ' mm';
        caption.textContent = plateMode === 'NONE'
            ? 'No plate — map only (' + dims + ')'
            : PLATE_LABELS[plateMode] + ' ' + dims + (plateMode === 'SOLID_PLATE' ? ', ' + num('plateThickness', 5) + ' mm high' : '')
              + (insetMap ? ', map sits ' + num('plateInsertValue', 0) + ' mm deep' : '');
    }
}

// Side view, looking at the plate from the front (-Y), x = left/right in mm,
// z = height. The plate is ~20x wider than it is tall, so heights are drawn
// stretched by k (shown in the label) -- every number printed is real mm.
// Shows the plate profile (bevel), the map pocket as hidden (dashed) lines
// with the map sitting in it, raised/inset top text, and a Front Face text
// on the wall facing the viewer. The map's terrain is only sketched -- its
// real height comes from the elevation data.
function tp3dDrawBackplateSide(v) {
    var svg = document.getElementById('backplateSideSvg');
    if (!svg) return;
    var NS = 'http://www.w3.org/2000/svg';
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    // Same font as the top view (tp3dPreviewFontFamily, already loading).
    var topSvg = document.getElementById('backplateSvg');
    svg.classList.toggle('bp-real-font', topSvg.classList.contains('bp-real-font'));
    svg.style.setProperty('--bp-font', topSvg.style.getPropertyValue('--bp-font') || 'inherit');
    function el(tag, attrs, parent) {
        var e = document.createElementNS(NS, tag);
        Object.keys(attrs).forEach(function(key) { e.setAttribute(key, attrs[key]); });
        (parent || svg).appendChild(e);
        return e;
    }
    var st = SETTINGS_STATE;
    var num = function(key, dflt) { var x = parseFloat(st[key]); return isFinite(x) ? x : dflt; };
    var mb = tp3dBounds(v.mapPts), ob = tp3dBounds(v.outerPts || v.mapPts);
    var W = ob.maxx - ob.minx;
    var solid = plateMode === 'SOLID_PLATE', shell = plateMode === 'SHELL';
    var t = solid || shell ? Math.max(0.1, shell ? num('shellExtraHeight', 2) : num('plateThickness', 5)) : 0;
    var d = solid ? Math.min(Math.max(0, num('plateInsertValue', 0)), t) : 0;
    var tol = num('singleColorModeTolerance', 0.2);
    var minT = Math.max(0.5, num('minThickness', 4));
    var mapBottom = solid ? t - d : t;
    var mapH = minT + 4;  // sketch only -- the terrain decides
    // Shell walls rise with the map's edge; drawn up to its lowest height.
    var wallTop = shell ? t + minT : t;

    var anyText = Object.keys(v.spots).some(function(prop) { return String(st[prop] || '').trim(); });
    var topText = (textLayout === 'OUTER_EDGE' || textLayout === 'CURVED') && solid && anyText;
    var relief = topText && !v.inset ? 0.8 : 0;  // create_text's 0.4 extrude, both ways
    var grooveDepth = num('plateInsertValue', 0) || 0.8;  // inset_depth, as elements.py passes it
    var topZ = Math.max(wallTop + relief, mapBottom + mapH);
    var k = Math.max(1, Math.min(12, Math.round(W * 0.22 / topZ)));
    var Y = function(z) { return -z * k; };
    var fs = W * 0.034;  // label size

    // Map, sketched terrain on its own base (drawn first: the plate's front
    // wall hides the part sitting in the pocket).
    var terrain = [];
    for (var i = 0; i <= 48; i++) {
        var x = mb.minx + (mb.maxx - mb.minx) * i / 48;
        var h = minT + (mapH - minT) * (0.5 + 0.28 * Math.sin(x * 0.11) + 0.18 * Math.sin(x * 0.29 + 1.3));
        terrain.push(x.toFixed(2) + ',' + Y(mapBottom + h).toFixed(2));
    }
    el('polygon', { class: 'bp-map', points: mb.minx.toFixed(2) + ',' + Y(mapBottom).toFixed(2) + ' ' + terrain.join(' ') +
        ' ' + mb.maxx.toFixed(2) + ',' + Y(mapBottom).toFixed(2) });

    if (solid || shell) {
        var L = ob.minx, R = ob.maxx;
        var bv = solid ? Math.min(num('plateBevel', 0), t / 2, W / 4) : 0;
        var prof = [[L + bv, 0], [R - bv, 0], [R, bv], [R, wallTop - bv], [R - bv, wallTop], [L + bv, wallTop], [L, wallTop - bv], [L, bv]];
        el('polygon', { class: 'bp-plate', points: prof.map(function(p) { return p[0].toFixed(2) + ',' + Y(p[1]).toFixed(2); }).join(' ') });
        if (solid && d > 0) {
            // The pocket, hidden behind the front wall.
            var px0 = mb.minx - tol, px1 = mb.maxx + tol;
            el('polyline', { class: 'bp-hidden', points: [px0, Y(t), px0, Y(t - d), px1, Y(t - d), px1, Y(t)].map(function(n) { return n.toFixed(2); }).join(' ') });
        }
        if (shell && v.cavityPts) {
            var cb = tp3dBounds(v.cavityPts);
            el('polyline', { class: 'bp-hidden', points: [cb.minx, Y(wallTop), cb.minx, Y(t), cb.maxx, Y(t), cb.maxx, Y(wallTop)].map(function(n) { return n.toFixed(2); }).join(' ') });
        }
        // Top-ring text: raised 0.8 mm, or carved in (hidden lines).
        if (topText) {
            var bw = Math.max(0.5, (mb.minx - ob.minx) * 0.6);
            [(ob.minx + mb.minx) / 2, (ob.maxx + mb.maxx) / 2].forEach(function(cx) {
                if (relief) {
                    el('rect', { class: 'bp-relief', x: (cx - bw / 2).toFixed(2), y: Y(t + relief).toFixed(2),
                                 width: bw.toFixed(2), height: (relief * k).toFixed(2) });
                } else {
                    el('rect', { class: 'bp-hidden', x: (cx - bw / 2).toFixed(2), y: Y(t).toFixed(2),
                                 width: bw.toFixed(2), height: (Math.min(grooveDepth, t) * k).toFixed(2) });
                }
            });
        }
        // Front Face: the text on the wall facing us (the 270 deg field).
        var note = '';
        if (textLayout === 'FRONT_FACE') {
            var front = Object.keys(v.spots).filter(function(p) { return v.spots[p][0] === 270; })[0];
            var raw = front ? String(st[front] || '') : '';
            if (raw.trim()) {
                var mm = front === 'titlefield' ? v.titleSize : v.bodySize;
                var g = el('g', { transform: 'translate(0 ' + Y(t / 2).toFixed(2) + ') scale(1 ' + k + ')' });
                var txt = el('text', { class: 'bp-text' + (v.inset ? ' bp-text-inset' : ''), 'font-size': (mm * 1.4).toFixed(2) }, g);
                txt.textContent = tp3dSampleText(raw);
                var icon = tp3dFieldIconShape(st, front);
                if (icon) {
                    var s = mm / 5, w = 0;
                    try { w = txt.getComputedTextLength(); } catch (e) { w = 0; }
                    txt.setAttribute('x', ((icon.maxx - icon.minx) * s / 2 + 0.5).toFixed(2));
                    el('path', { d: icon.d, class: 'bp-icon' + (v.inset ? ' bp-text-inset' : ''),
                        transform: 'translate(' + (-(w / 2 + 0.5 * s)).toFixed(2) + ' 0) ' + icon.transform(s) }, g);
                }
                if (mm > t) note = ' — text is taller than the plate';
            }
        }
    }

    // Dimensions: height (right), pocket depth (left), width (below).
    function dimLine(x0, y0, x1, y1) { el('line', { class: 'bp-dim', x1: x0, y1: y0, x2: x1, y2: y1 }); }
    function dimText(x, y, text, anchor) {
        var e = el('text', { class: 'bp-dim-text', x: x.toFixed(2), y: y.toFixed(2), 'font-size': fs.toFixed(2), 'text-anchor': anchor });
        e.textContent = text;
    }
    var gap = W * 0.03, tick = W * 0.012;
    if (t > 0) {
        var rx = ob.maxx + gap;
        dimLine(rx, Y(0), rx, Y(wallTop));
        dimLine(rx - tick, Y(0), rx + tick, Y(0));
        dimLine(rx - tick, Y(wallTop), rx + tick, Y(wallTop));
        dimText(rx + gap * 0.6, Y(wallTop / 2), (shell ? 'floor ' + t + ' mm' : t + ' mm'), 'start');
    }
    if (d > 0) {
        var lx = ob.minx - gap;
        dimLine(lx, Y(t - d), lx, Y(t));
        dimLine(lx - tick, Y(t - d), lx + tick, Y(t - d));
        dimLine(lx - tick, Y(t), lx + tick, Y(t));
        dimText(lx - gap * 0.6, Y(t - d / 2), d + ' mm', 'end');
    }
    var wy = Y(0) + fs * 1.4;
    dimLine(ob.minx, wy, ob.maxx, wy);
    dimLine(ob.minx, wy - tick, ob.minx, wy + tick);
    dimLine(ob.maxx, wy - tick, ob.maxx, wy + tick);
    var wLabel = el('text', { class: 'bp-dim-text', x: 0, y: (wy + fs * 0.9).toFixed(2), 'font-size': fs.toFixed(2), 'text-anchor': 'middle' });
    wLabel.textContent = W.toFixed(0) + ' mm';

    var padX = W * 0.2;
    var vyTop = Y(topZ) - fs * 1.5, vyBottom = wy + fs * 1.8;
    svg.setAttribute('viewBox', [ob.minx - padX, vyTop, W + 2 * padX, vyBottom - vyTop].map(function(n) { return n.toFixed(2); }).join(' '));

    var sideNote = document.getElementById('backplateSideNote');
    if (sideNote) {
        sideNote.textContent = (k > 1 ? '(heights ×' + k + ')' : '') + (note || '') +
            (shell ? ' — walls rise with the map\'s edge' : '') + (plateMode === 'NONE' ? ' — no plate' : '');
    }
}
