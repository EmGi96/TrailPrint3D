// Imported trails on the 2D map, served after rect_editor.js (picker_server.py):
// several trails are drawn alternately red and yellow, and the icon in a trail's
// row hides or shows its line. A hidden line stays in gpxLayer, only undrawn, so
// it still counts for the area, the thumbnail and the model.
var TP3D_TRAIL_COLORS = ['red', '#ffcc00'];

// One array of lines per trail, in the order of the list. "hidden" is kept on
// that array, so it goes with the trail when others are removed. Pages that take
// one trail have no gpxFileLayers: there every line belongs to it.
var tp3dOnlyTrail = [];
function tp3dTrailSlots() {
    if (typeof gpxFileLayers !== 'undefined') return gpxFileLayers;
    tp3dOnlyTrail.length = 0;
    gpxLayer.eachLayer(function(line) { tp3dOnlyTrail.push(line); });
    return gpxNames.length ? [tp3dOnlyTrail] : [];
}

// For the saved page state: which trails are hidden, in the order of the list.
function tp3dHiddenTrails() {
    return tp3dTrailSlots().map(function(slot) { return !!slot.hidden; });
}

function tp3dRestoreHiddenTrails(hidden) {
    tp3dTrailSlots().forEach(function(slot, i) { slot.hidden = !!(hidden && hidden[i]); });
    tp3dSyncTrails();
}

// Colors, hidden lines and the list's icons, after any change of the trails.
function tp3dSyncTrails() {
    if (!gpxNames.length) {
        tp3dOnlyTrail.hidden = false;
        if (typeof gpxFileLayers !== 'undefined' && gpxFileLayers.length) gpxFileLayers = [];
    }
    var slots = tp3dTrailSlots();
    slots.forEach(function(slot, i) {
        var color = TP3D_TRAIL_COLORS[i % TP3D_TRAIL_COLORS.length], stroke = !slot.hidden;
        slot.forEach(function(line) {
            if (line.options.color !== color || line.options.stroke !== stroke) line.setStyle({ color: color, stroke: stroke });
            var outline = line.tp3dOutline;
            if (outline && outline.options.stroke !== stroke) outline.setStyle({ stroke: stroke });
        });
    });
    document.querySelectorAll('#gpxList .gpx-show-btn').forEach(function(btn) {
        var i = parseInt(btn.getAttribute('data-idx'), 10), hidden = !!(slots[i] && slots[i].hidden);
        var row = btn.closest('.gpx-item');
        row.classList.toggle('second-color', i % 2 === 1);
        row.classList.toggle('trail-hidden', hidden);
        btn.title = hidden ? 'Hidden on this map only, still part of the model. Click to show it.'
            : 'Hide this trail on this map. It stays part of the model.';
        btn.setAttribute('aria-label', (hidden ? 'Show ' : 'Hide ') + gpxNames[i] + ' on the map. '
            + (hidden ? 'It is hidden, but still part of the model.' : 'It stays part of the model.'));
    });
}

(function() {
    if (typeof gpxLayer === 'undefined' || !gpxLayer) return;
    var list = document.getElementById('gpxList');
    if (!list) return;
    list.addEventListener('click', function(e) {
        var btn = e.target.closest('.gpx-show-btn');
        var slot = btn && tp3dTrailSlots()[parseInt(btn.getAttribute('data-idx'), 10)];
        if (!slot) return;
        slot.hidden = !slot.hidden;
        tp3dSyncTrails();
        saveState();
    });
    // Every page rebuilds the list when its trails change, and only hides it when there are none left.
    new MutationObserver(tp3dSyncTrails).observe(list, { childList: true, attributes: true, attributeFilter: ['style'] });
    // Lines of restored trails arrive later than their rows.
    var pending = false;
    gpxLayer.on('layeradd', function() {
        if (pending) return;
        pending = true;
        setTimeout(function() { pending = false; tp3dSyncTrails(); }, 0);
    });
    // A single trail that is replaced: the new one is shown.
    gpxLayer.on('layerremove', function() { tp3dOnlyTrail.hidden = false; });
})();
