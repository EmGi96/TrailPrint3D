// Renders the element enabled/disabled status strip above the map, and
// establishes the shared toggle state + repaint mechanism the Settings
// modal's Elements tab (settings_modal.js) also plugs into -- reused by
// every 2D-map picker page via __ELEMENT_STATUS_JS__ in picker_server.py.
// Requires PORT, ELEMENT_ICONS (key -> recolored SVG markup, from
// __ELEMENT_ICONS_JS__) and ELEMENT_STATES (key -> bool, from
// __ELEMENT_STATES_JS__) to already be defined -- both are per-request
// snapshots the server inlines earlier in the same <script> block.
//
// 'elevation' is deliberately left out of both of these -- it has no
// toggle of its own (the base terrain height is always fetched), so there
// was nothing meaningful to show/click; its own quick setting (Elevation
// Scale) lives in the Settings modal's Map tab instead.
var ELEMENT_STATUS_ORDER_OSM = [
    ['water', 'Water'],
    ['forest', 'Forest'],
    ['scree', 'Scree'],
    ['city', 'City Boundaries'],
    ['greenspace', 'Greenspace'],
    ['farmland', 'Farmland'],
    ['glacier', 'Glacier'],
    ['buildings', 'Buildings'],
    ['roads', 'Roads'],
    ['extras', 'Extras']
];

// ESA WorldCover's own chip set -- mirrors panels.py's _LANDCOVER_COLOR_ROWS
// (same order). Shares the 'water'/'forest'/'city'/'greenspace'/'farmland'/
// 'glacier' keys with the OSM order above on purpose (same on-screen
// concept, different data source, and this page only ever shows one order
// at a time -- see ELEMENT_SOURCE below), reusing the same ELEMENT_ICONS
// entries; 'mountain' is WorldCover-only.
var ELEMENT_STATUS_ORDER_WORLDCOVER = [
    ['water', 'Water'],
    ['forest', 'Forest'],
    ['mountain', 'Mountain'],
    ['city', 'City Boundaries'],
    ['greenspace', 'Greenspace'],
    ['farmland', 'Farmland'],
    ['glacier', 'Glacier']
];

// ELEMENT_SOURCE (from __ELEMENT_SOURCE_JS__) is inlined by every picker
// page -- tp3dIsWorldCover() still guards this (rather than assuming the
// var is always present) so this file degrades gracefully if a future page
// ever omits the token.
function tp3dIsWorldCover() {
    return typeof ELEMENT_SOURCE !== 'undefined' && ELEMENT_SOURCE === 'WORLDCOVER';
}

var ELEMENT_STATUS_ORDER = tp3dIsWorldCover() ? ELEMENT_STATUS_ORDER_WORLDCOVER : ELEMENT_STATUS_ORDER_OSM;

// Shared mutable copy of ELEMENT_STATES so a click anywhere (this strip, or
// a card in the Settings modal's Elements tab) can repaint every element
// showing that key at once, not just the control that was clicked. Fire-
// and-forget/optimistic like the rest of this page's Blender round-trips:
// the actual scene property change happens on Blender's main thread the
// next time the picker's modal timer ticks (TP3D_OT_*.modal's
// drain_pending_toggles poll / utils.apply_element_toggle), which this
// page has no way to await -- but since a toggle only ever flips the same
// bit this page already computed ELEMENT_STATES from, the optimistic
// guess always matches what Blender ends up doing.
var TP3D_ELEMENT_STATE = {};
ELEMENT_STATUS_ORDER.forEach(function(entry) { TP3D_ELEMENT_STATE[entry[0]] = !!ELEMENT_STATES[entry[0]]; });

// Mirrors utils.generation._ELEMENT_COMPOSITE_FLAGS -- 'water' and 'roads'
// are each an OR of several independent sub-checkboxes with no single
// master flag on the scene PropertyGroup, so a chip/card-icon click needs
// to pick a sub-flag to actually turn on/off. Kept in sync with that Python
// dict by hand (it's small and rarely changes); ADVANCED_SETTINGS_STATE
// keys here are the camelCase versions of its snake_case attr names, same
// convention as COMPOSITE_ELEMENTS in settings_modal.js.
var TP3D_COMPOSITE_FLAGS = {
    water: { subflags: ['colWPondsActive', 'colWSmallRiversActive', 'colWBigRiversActive', 'elOActive'], bootstrap: ['colWPondsActive'] },
    roads: { subflags: ['elSHighwaysActive', 'elSMajorActive', 'elSMinorActive', 'elSResidentialActive', 'elSServiceActive', 'elSFootwayActive', 'elSPedestrianActive', 'elSCycleBridleActive', 'elSTrackActive', 'elSPathActive', 'elSRacewayActive', 'elSRailwayActive'], bootstrap: ['elSMajorActive', 'elSMinorActive'] },
    // utils/osm/extras.py's SUB_FLAGS / BOOTSTRAP_FLAGS.
    extras: { subflags: ['elXSkiActive', 'elXSkiAreaActive', 'elXPlazaActive', 'elXBeachActive', 'elXGolfActive', 'elXRunwayActive', 'elXSportsActive', 'elXCityWallActive', 'elXCustomActive'], bootstrap: [] }
};

// TP3D_COMPOSITE_FLAGS is an OSM-only concept -- under WorldCover, 'water'
// is just another single-flag category (see _LANDCOVER_SINGLE_FLAGS in
// utils/ui_state.py), so the lookup must never apply here even though the
// key string is shared between the two orders above.
// A composite is on exactly when the N-panel's own master checkbox is
// (show_water/show_roads, sent as ADVANCED_SETTINGS_STATE._compositeMaster,
// see utils.build_element_toggle_states) -- its sub-flags only pick what's
// included, so unticking all of them leaves the category on.
function tp3dCompositeAnySubflag(key) {
    return TP3D_COMPOSITE_FLAGS[key].subflags.some(function(f) { return !!ADVANCED_SETTINGS_STATE[f]; });
}
function tp3dCompositeIsActive(key) {
    if (tp3dIsWorldCover()) return false;
    if (!TP3D_COMPOSITE_FLAGS[key] || typeof ADVANCED_SETTINGS_STATE === 'undefined') return false;
    return !!(ADVANCED_SETTINGS_STATE._compositeMaster || {})[key];
}

// Farmland is an element of its own, but has no chip above the map: it is
// ticked in the Extras flyout and lights the Extras chip. WorldCover has no
// Extras, so its Farmland chip stays.
function tp3dFarmlandInExtras() {
    return !tp3dIsWorldCover() && !!TP3D_ELEMENT_STATE.farmland;
}

// Repaints every element with data-element-toggle="key" (this strip's chip
// and/or the modal's card icon, whichever are currently in the DOM).
function tp3dRepaintElementToggle(key) {
    if (key === 'farmland') {
        tp3dRepaintElementToggle('extras');
        document.querySelectorAll('[data-element-checkbox="farmland"]').forEach(function(el) {
            el.checked = !!TP3D_ELEMENT_STATE.farmland;
        });
    }
    document.querySelectorAll('[data-element-toggle="' + key + '"]').forEach(function(el) {
        var enabled = !!TP3D_ELEMENT_STATE[key] ||
            (key === 'extras' && el.classList.contains('element-chip') && tp3dFarmlandInExtras());
        el.classList.toggle('enabled', enabled);
        el.classList.toggle('disabled', !enabled);
        el.setAttribute('aria-pressed', String(enabled));
    });
}

// Repaints every known element key -- for after a batch of freshly-built
// (not yet in the DOM at build time) icons gets attached, e.g. the Settings
// modal's Elements tab cards, whose own per-card repaint call runs before
// they're appended anywhere and so finds nothing to paint.
function tp3dRepaintAllElementToggles() {
    Object.keys(TP3D_ELEMENT_STATE).forEach(tp3dRepaintElementToggle);
}

// Repaints a composite category's own sub-checkbox inputs (in the Settings
// modal's Elements tab, if currently built) to match ADVANCED_SETTINGS_STATE
// -- live + editable while the category is on, or showing its remembered
// combo greyed out + locked while it's off. That tab is built once and
// never re-rendered (see tp3dBuildElementsTab), so this has to reach into
// the DOM directly rather than relying on a rebuild. Extras is different: off,
// it shows nothing ticked and stays clickable (ticking one switches it on).
function tp3dRepaintCompositeCheckboxes(key) {
    var def = TP3D_COMPOSITE_FLAGS[key];
    if (!def || typeof ADVANCED_SETTINGS_STATE === 'undefined') return;
    var active = tp3dCompositeIsActive(key);
    var remembered = (ADVANCED_SETTINGS_STATE._compositeRemembered || {})[key] || {};
    def.subflags.forEach(function(f) {
        var checked = active ? !!ADVANCED_SETTINGS_STATE[f] : key !== 'extras' && !!remembered[f];
        document.querySelectorAll('[data-advanced-checkbox="' + f + '"]').forEach(function(el) {
            el.checked = checked;
            el.disabled = !active && key !== 'extras';
            if (el.closest('label')) el.closest('label').classList.toggle('locked', el.disabled);
        });
    });
}

// Switching Extras on starts with nothing ticked, also not what was ticked
// before. *except*: the box being ticked right now, which its caller sends.
function tp3dUntickExtras(except) {
    TP3D_COMPOSITE_FLAGS.extras.subflags.forEach(function(f) {
        if (f === except || !ADVANCED_SETTINGS_STATE[f]) return;
        ADVANCED_SETTINGS_STATE[f] = false;
        tp3dSendAdvancedUpdate(f, false);
    });
}

function tp3dClickElementChip(key) {
    if (key === 'extras' && !tp3dIsWorldCover()) {
        if (tp3dFarmlandInExtras()) {
            // A lit chip switches off all that lit it, Farmland included.
            if (TP3D_ELEMENT_STATE.extras) tp3dToggleElement('extras');
            tp3dToggleElement('farmland');
            return;
        }
        if (!tp3dCompositeIsActive(key)) tp3dUntickExtras();
    }
    tp3dToggleElement(key);
}

// Predicts what utils.apply_element_toggle will do server-side for a
// composite category -- flip the master, remember the sub-flags on off,
// tick the bootstrap defaults on on if none are ticked -- kept in
// ADVANCED_SETTINGS_STATE._compositeMaster/_compositeRemembered so a fresh
// page load and a same-session chip click agree, and applies it
// optimistically to ADVANCED_SETTINGS_STATE + the modal's checkboxes.
function tp3dToggleElement(key) {
    TP3D_ELEMENT_STATE[key] = !TP3D_ELEMENT_STATE[key];
    tp3dRepaintElementToggle(key);

    var def = tp3dIsWorldCover() ? null : TP3D_COMPOSITE_FLAGS[key];
    if (def && typeof ADVANCED_SETTINGS_STATE !== 'undefined') {
        ADVANCED_SETTINGS_STATE._compositeRemembered = ADVANCED_SETTINGS_STATE._compositeRemembered || {};
        ADVANCED_SETTINGS_STATE._compositeMaster = ADVANCED_SETTINGS_STATE._compositeMaster || {};
        var anySub = tp3dCompositeAnySubflag(key);
        if (tp3dCompositeIsActive(key)) {
            if (anySub) {
                var snapshot = {};
                def.subflags.forEach(function(f) { snapshot[f] = !!ADVANCED_SETTINGS_STATE[f]; });
                ADVANCED_SETTINGS_STATE._compositeRemembered[key] = snapshot;
            }
            ADVANCED_SETTINGS_STATE._compositeMaster[key] = false;
        } else {
            ADVANCED_SETTINGS_STATE._compositeMaster[key] = true;
            if (!anySub) {
                def.bootstrap.forEach(function(f) { ADVANCED_SETTINGS_STATE[f] = true; });
            }
        }
        tp3dRepaintCompositeCheckboxes(key);
    }

    fetch('http://127.0.0.1:' + PORT + '/toggle_element', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: key })
    }).catch(function() {});
}

// Actually performs the OSM <-> ESA WorldCover switch: posts to the
// existing /update_setting route's 'elementSource' field
// (utils.ui_state._SETTINGS_ROW_FIELDS), waits for Blender's modal timer to
// drain and apply it, then re-fetches /get_source_state and patches every
// page-global this file (and settings_modal.js/history_panel.js) read off
// of, plus a full repaint -- instead of reloading the whole page, which
// used to close the Settings modal the switch was clicked from. Shared by
// both switch UIs that can trigger this: the compact pill in the
// element-status row (tp3dBuildCompactSourceSwitch below) and the
// full-width two-button switch in the Settings modal's Elements tab
// (settings_modal.js's tp3dBuildElementSourceSwitch) -- '[data-tp3d-source-btn]'
// marks every button from either one, so whichever is currently on screen
// gets disabled for the round-trip and neither can double-fire the other.
// Returns a promise that settles once the new source's state is applied
// (undefined when there's nothing to switch), e.g. so a tutorial reset can
// act on the new source's elements afterwards.
function tp3dSwitchElementSource(newSource) {
    if (typeof ELEMENT_SOURCE === 'undefined' || ELEMENT_SOURCE === newSource) return;
    document.querySelectorAll('[data-tp3d-source-btn]').forEach(function(b) { b.disabled = true; });
    return fetch('http://127.0.0.1:' + PORT + '/update_setting', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: 'elementSource', value: newSource })
    }).then(function() {
        return new Promise(function(resolve) { setTimeout(resolve, 700); });
    }).then(function() {
        return fetch('http://127.0.0.1:' + PORT + '/get_source_state', { cache: 'no-store' });
    }).then(function(r) { return r.json(); })
    .then(function(s) {
        ELEMENT_SOURCE = s.elementSource;
        SETTINGS_STATE = s.settingsState;
        ADVANCED_SETTINGS_STATE = s.advancedSettings;
        ELEMENT_STATUS_ORDER = tp3dIsWorldCover() ? ELEMENT_STATUS_ORDER_WORLDCOVER : ELEMENT_STATUS_ORDER_OSM;
        TP3D_ELEMENT_STATE = {};
        ELEMENT_STATUS_ORDER.forEach(function(entry) { TP3D_ELEMENT_STATE[entry[0]] = !!s.elementStates[entry[0]]; });
        tp3dRenderElementStatus();
        if (window.tp3dRebuildElementsTab) window.tp3dRebuildElementsTab();
        if (typeof saveState === 'function') saveState();
    })
    .catch(function() {
        document.querySelectorAll('[data-tp3d-source-btn]').forEach(function(b) { b.disabled = false; });
    });
}

// Small "OSM | Overture | ESA" pill toggle for the element-status row itself -- the
// quick way to switch source without opening the Settings modal. Rebuilt
// fresh on every tp3dRenderElementStatus() call (same as the chips) so its
// active side always matches the live ELEMENT_SOURCE, including right after
// a switch triggered from the *other* switch UI (the modal's own).
// What each source is, on hover or keyboard focus: the texts of the Settings
// popup, in place of the browser's own tooltip.
function tp3dAttachSourceTip(btn, source) {
    var tip = null, timer = null;
    btn.setAttribute('aria-label', btn.title);
    function close() {
        clearTimeout(timer);
        if (tip) tip.remove();
        tip = null;
        btn.removeAttribute('aria-describedby');
        document.removeEventListener('keydown', onKey);
        document.removeEventListener('pointermove', onMove, true);
    }
    function onKey(event) { if (event.key === 'Escape') close(); }
    // A button that is redrawn or disabled under the mouse gets no
    // pointerleave: close as soon as the mouse is somewhere else.
    function onMove(event) { if (!btn.isConnected || !btn.contains(event.target)) close(); }
    function open() {
        // Switching redraws the buttons: no description for one that is gone.
        if (tip || !btn.isConnected || btn.disabled || typeof ELEMENT_SOURCE_OPTIONS === 'undefined') return;
        var option = ELEMENT_SOURCE_OPTIONS.filter(function(o) { return o.source === source; })[0];
        if (!option) return;
        document.querySelectorAll('.source-tip').forEach(function(el) { el.remove(); });
        btn.removeAttribute('title');
        tip = document.createElement('div');
        tip.className = 'source-tip';
        tip.id = 'source-tip';
        tip.setAttribute('role', 'tooltip');
        var name = document.createElement('strong');
        name.textContent = option.label;
        tip.appendChild(name);
        var list = document.createElement('ul');
        option.caption.forEach(function(line) {
            var row = document.createElement('li');
            row.textContent = line.replace(/^• /, '');
            list.appendChild(row);
        });
        tip.appendChild(list);
        document.body.appendChild(tip);
        btn.setAttribute('aria-describedby', tip.id);
        var r = btn.getBoundingClientRect(), b = tip.getBoundingClientRect();
        tip.style.left = Math.max(8, Math.min(r.left, innerWidth - b.width - 8)) + 'px';
        tip.style.top = Math.max(8, Math.min(r.bottom + 8, innerHeight - b.height - 8)) + 'px';
        document.addEventListener('keydown', onKey);
        document.addEventListener('pointermove', onMove, true);
    }
    btn.addEventListener('pointerenter', function(event) {
        if (event.pointerType === 'touch') return;
        clearTimeout(timer);
        timer = setTimeout(open, 250);
    });
    btn.addEventListener('pointerleave', close);
    btn.addEventListener('focus', function() { if (btn.matches(':focus-visible')) open(); });
    btn.addEventListener('blur', close);
    btn.addEventListener('click', close);
}

// Overture is for Premium only: TP3D_OVERTURE comes with ELEMENT_SOURCE.
function tp3dOffersSource(source) {
    return source !== 'OVERTURE' || (typeof TP3D_OVERTURE !== 'undefined' && TP3D_OVERTURE);
}

function tp3dBuildCompactSourceSwitch() {
    var wrap = document.createElement('div');
    wrap.className = 'element-source-switch-compact';
    if (typeof ELEMENT_SOURCE === 'undefined') return wrap;
    [['OSM', 'OSM', 'Switch element source to OpenStreetMap'],
        ['OVERTURE', 'Overture', 'Switch element source to Overture Maps'],
        ['WORLDCOVER', 'ESA', 'Switch element source to ESA WorldCover']].forEach(function(opt) {
        if (!tp3dOffersSource(opt[0])) return;
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'source-switch-btn' + (ELEMENT_SOURCE === opt[0] ? ' active' : '');
        btn.setAttribute('data-tp3d-source-btn', '');
        btn.textContent = opt[1];
        btn.title = opt[2];
        btn.addEventListener('click', function() { tp3dSwitchElementSource(opt[0]); });
        tp3dAttachSourceTip(btn, opt[0]);
        wrap.appendChild(btn);
    });
    return wrap;
}

// Named (not an IIFE) so the OSM/ESA WorldCover switch (tp3dSwitchElementSource
// above) can call this again on any picker page after patching
// ELEMENT_SOURCE/ELEMENT_STATUS_ORDER/TP3D_ELEMENT_STATE in place, instead
// of reloading the whole page (which used to close the Settings modal the
// switch was clicked from).
function tp3dRenderElementStatus() {
    var container = document.getElementById('elementStatus');
    if (!container) return;
    // Clears only the previously-rendered chips and compact switch -- not
    // the Settings gear button, which settings_modal.js prepends into this
    // same container -- so a re-render after switching source doesn't
    // disturb it.
    container.querySelectorAll('.element-chip-wrap, .element-source-switch-compact').forEach(function(el) { el.remove(); });
    // Inserted before the chips loop below so it always lands right after
    // the gear button (if present) and before every chip, regardless of
    // re-render order -- see the loop's own insertBefore comment.
    container.insertBefore(tp3dBuildCompactSourceSwitch(), container.querySelector('.prefetch-bar'));

    ELEMENT_STATUS_ORDER.forEach(function(entry) {
        var key = entry[0], label = entry[1];
        if (key === 'farmland' && !tp3dIsWorldCover()) return; // in the Extras flyout
        var svg = ELEMENT_ICONS[key];
        if (!svg) return;
        var chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'element-chip';
        chip.setAttribute('data-element-toggle', key);
        var iconWrap = document.createElement('span');
        iconWrap.className = 'element-icon';
        iconWrap.innerHTML = svg;
        chip.appendChild(iconWrap);
        var labelEl = document.createElement('span');
        labelEl.className = 'element-label';
        labelEl.textContent = label;
        chip.appendChild(labelEl);
        chip.title = label + ' (click to toggle)';

        chip.addEventListener('click', function() { tp3dClickElementChip(key); });
        var wrap = document.createElement('div');
        wrap.className = 'element-chip-wrap';
        wrap.appendChild(chip);
        tp3dAttachSubFlyout(wrap, chip, key);
        // Before the Prefetch bar (which is right-aligned via margin-left:auto)
        // so a re-render after switching source keeps the chips on the left.
        container.insertBefore(wrap, container.querySelector('.prefetch-bar'));
        tp3dRepaintElementToggle(key);
    });
    if (typeof prefetchSyncSource === 'function') prefetchSyncSource();
}

// Hover flyout under the Water / Roads chips with one checkbox per
// sub-category (COMPOSITE_ELEMENTS in settings_modal.js -- same fields and
// same /update_advanced_setting route as the Settings modal's Elements tab).
// position:fixed so the strip can't clip it. The
// checkboxes carry data-advanced-checkbox, so tp3dRepaintCompositeCheckboxes
// keeps them in sync with chip toggles and the modal.
function tp3dAttachSubFlyout(wrap, chip, key) {
    if (tp3dIsWorldCover() || !TP3D_COMPOSITE_FLAGS[key]) return;
    // held: kept open from outside (a tutorial step, via 'tp3d-hold-flyout'),
    // so neither the mouse leaving nor a press elsewhere -- e.g. on the
    // tutorial popup's Next button -- closes it until released.
    var flyout = null, hideTimer = null, pinned = false, held = false;
    var trigger = chip;
    trigger.classList.add('element-flyout-trigger');
    trigger.title = chip.textContent.trim() + ' (click to toggle; hover or press Arrow Down for settings)';
    trigger.setAttribute('aria-expanded', 'false');
    trigger.setAttribute('aria-controls', 'element-flyout-' + key);

    function build() {
        var def = typeof COMPOSITE_ELEMENTS !== 'undefined' ? COMPOSITE_ELEMENTS[key] : null;
        if (!def || typeof ADVANCED_SETTINGS_STATE === 'undefined') return null;
        var el = document.createElement('div');
        el.className = 'element-flyout';
        el.id = 'element-flyout-' + key;
        el.setAttribute('role', 'group');
        el.setAttribute('aria-label', chip.textContent.trim() + ' categories');
        // Focusable so a press on the padding / gaps between rows focuses the
        // flyout instead of <body> -- otherwise focusout below sees focus
        // leaving the wrap and closes it on a near-miss click.
        el.tabIndex = -1;
        var remembered = (ADVANCED_SETTINGS_STATE._compositeRemembered || {})[key] || {};
        var active = tp3dCompositeIsActive(key);
        def.checkboxes.forEach(function(field) {
            var label = document.createElement('label');
            var input = document.createElement('input');
            input.type = 'checkbox';
            input.setAttribute('data-advanced-checkbox', field.key);
            input.checked = active ? !!ADVANCED_SETTINGS_STATE[field.key] : key !== 'extras' && !!remembered[field.key];
            input.disabled = !active && key !== 'extras';
            if (input.disabled) label.classList.add('locked');
            input.addEventListener('change', function() {
                // Only picks what's included -- the element stays on even with
                // every sub-category unticked (tp3dCompositeIsActive).
                var switchOn = key === 'extras' && input.checked && !tp3dCompositeIsActive(key);
                if (switchOn) tp3dUntickExtras(field.key);
                ADVANCED_SETTINGS_STATE[field.key] = input.checked;
                // The Settings modal's Elements tab is built once at page load
                // and only shown/hidden afterwards, so its own copy of this
                // checkbox has to be updated here or it keeps the stale value.
                document.querySelectorAll('[data-advanced-checkbox="' + field.key + '"]').forEach(function(other) {
                    if (other !== input) other.checked = input.checked;
                });
                if (typeof tp3dSendAdvancedUpdate === 'function') tp3dSendAdvancedUpdate(field.key, input.checked);
                if (switchOn) tp3dToggleElement(key);
            });
            label.appendChild(input);
            label.appendChild(document.createTextNode(field.label));
            el.appendChild(label);
        });
        if (key === 'extras') {
            var farmland = document.createElement('label');
            var box = document.createElement('input');
            box.type = 'checkbox';
            box.setAttribute('data-element-checkbox', 'farmland');
            box.checked = !!TP3D_ELEMENT_STATE.farmland;
            box.addEventListener('change', function() {
                if (box.checked !== !!TP3D_ELEMENT_STATE.farmland) tp3dToggleElement('farmland');
            });
            farmland.appendChild(box);
            farmland.appendChild(document.createTextNode('Farmland'));
            el.appendChild(farmland);
        }
        wrap.appendChild(el);
        return el;
    }

    function show() {
        clearTimeout(hideTimer);
        if (flyout && flyout.isConnected) return;
        flyout = build();
        if (!flyout) return;
        var r = chip.getBoundingClientRect();
        var bounds = flyout.getBoundingClientRect();
        flyout.style.left = Math.max(8, Math.min(r.left, innerWidth - bounds.width - 8)) + 'px';
        flyout.style.top = Math.max(8, Math.min(r.bottom, innerHeight - bounds.height - 8)) + 'px';
        trigger.setAttribute('aria-expanded', 'true');
    }
    function close() {
        clearTimeout(hideTimer);
        var current = flyout;
        flyout = null;
        pinned = false;
        trigger.setAttribute('aria-expanded', 'false');
        if (current) current.remove();
    }
    function hide() {
        clearTimeout(hideTimer);
        hideTimer = setTimeout(function() {
            if (!pinned && !held && !wrap.contains(document.activeElement)) close();
        }, 150);
    }
    wrap.addEventListener('mouseenter', show);
    wrap.addEventListener('mouseleave', hide);
    trigger.addEventListener('keydown', function(event) {
        if (event.key !== 'ArrowDown') return;
        event.preventDefault();
        pinned = true;
        show();
        var input = flyout && flyout.querySelector('input:not(:disabled)');
        if (input) input.focus();
    });
    wrap.addEventListener('keydown', function(event) {
        if (event.key !== 'Escape' || !flyout) return;
        event.preventDefault();
        close();
        trigger.focus();
    });
    wrap.addEventListener('focusout', function(event) {
        if (!held && !wrap.contains(event.relatedTarget)) close();
    });
    wrap.addEventListener('tp3d-close-flyout', function() { if (!held) close(); });
    // detail true = hold open (opening it), false = release (closes like a
    // mouse leaving would).
    wrap.addEventListener('tp3d-hold-flyout', function(event) {
        held = !!event.detail;
        if (held) show();
        else hide();
    });
}
document.addEventListener('pointerdown', function(event) {
    document.querySelectorAll('.element-flyout').forEach(function(flyout) {
        if (!flyout.parentElement.contains(event.target)) {
            flyout.parentElement.dispatchEvent(new Event('tp3d-close-flyout'));
        }
    });
});
tp3dRenderElementStatus();
