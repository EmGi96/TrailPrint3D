// Served after area_dimensions.js, in front of rect_editor.js. While the area is drawn
// or resized: Shift snaps its real size to round steps, Ctrl (or Cmd) snaps the
// print scale to round values. The steps follow the zoom: closer in, finer.
var tp3dCtrlHeld = false;
// The mouse button or finger is down since then: the area as it was, and
// whether it has changed. The scale is only shown while it has.
var tp3dAreaDrag = null;

function tp3dAreaDragging(drawing) {
    if (!tp3dAreaDrag) return false;
    if (drawing) tp3dAreaDrag.changed = tp3dAreaDrag.drawn = true;
    var from = tp3dAreaDrag.coords;
    if (from && coords && ['north', 'south', 'east', 'west'].some(function(k) { return from[k] !== coords[k]; })) tp3dAreaDrag.changed = true;
    return tp3dAreaDrag.changed;
}

/** 'scale' (Ctrl), 'size' (Shift) or null. */
function tp3dSnapMode() {
    return tp3dCtrlHeld ? 'scale' : tp3dShiftHeld ? 'size' : null;
}

/** *value*, which spans *pixels* on the screen, on the nearest round step
 *  (1, 2 or 5 times a power of ten) that is at least 20 pixels long. */
function tp3dSnapValue(value, pixels) {
    var least = 20 * value / pixels, power = Math.pow(10, Math.floor(Math.log10(least)));
    var step = [1, 2, 5, 10].map(function(n) { return n * power; }).find(function(n) { return n >= least * 0.999999; });
    return Math.max(1, Math.round(value / step)) * step;
}

/** Meters on the ground per zoom-0 pixel at *y* (zoom-0 pixels from the north). */
function tp3dGroundPerPixel(y) {
    return 2 * Math.PI * 6371000 * Math.cos(map.unproject([0, y], 0).lat * Math.PI / 180) / 256;
}

/** Width and height can be set one by one: not for round shapes, puzzles (their
 *  Length : Width is fixed), Multi Tile's square tiles (as many as fit on the
 *  shorter side) and while the area is kept square. */
function tp3dFreeSides() {
    return tp3dHasSideDimension() && !(typeof tp3dXYGrid === 'function' && !tp3dXYGrid()) && !tp3dSquareLocked()
        && !(typeof tp3dEditAspectRatio === 'function' && tp3dEditAspectRatio() > 0);
}

/** The print scale 1:N an area with these *bounds* will get, before the page
 *  has laid anything out in it. 0 in Multi Tile, where it depends on the tiles. */
function tp3dDrawnScale(bounds) {
    var a = map.project(bounds.getNorthWest(), 0), b = map.project(bounds.getSouthEast(), 0);
    var width = Math.abs(b.x - a.x), height = Math.abs(b.y - a.y), perMm = 0;
    var number = function(id) { var el = document.getElementById(id); return el ? parseFloat(el.value) || 0 : 0; };
    if (document.getElementById('lengthInput')) {
        // A puzzle covers the drawn area with its own Length : Width.
        var puzzleLength = number('lengthInput'), puzzleWidth = number('widthInput');
        if (puzzleLength > 0 && puzzleWidth > 0) perMm = Math.max(width / puzzleLength, height / puzzleWidth);
    } else if (typeof updateTotalSize !== 'function' && number('objSizeInput') > 0) {
        perMm = Math.max(width, height) / number('objSizeInput');
    }
    return perMm * tp3dGroundPerPixel((a.y + b.y) / 2) * 1000;
}

/** While drawing: *latlng* moved so that the area from *anchor* (its corner, or
 *  its center if *centered*) snaps. */
function tp3dSnapDrawn(anchor, latlng, centered) {
    var mode = tp3dSnapMode();
    if (!mode) return latlng;
    var a = map.project(L.latLng(anchor), 0), p = map.project(L.latLng(latlng), 0), k = centered ? 2 : 1;
    var dx = p.x - a.x, dy = p.y - a.y;
    if (tp3dSquareLocked()) {
        var side = Math.max(Math.abs(dx), Math.abs(dy));
        dx = dx < 0 ? -side : side; dy = dy < 0 ? -side : side;
    }
    if (!dx || !dy) return latlng;
    var zoom = Math.pow(2, map.getZoom()), width = Math.abs(dx) * k, height = Math.abs(dy) * k, fx = 1, fy = 1, goal = null;
    // The scale of the map changes with the area's own center: a few rounds.
    for (var i = 0; i < 4; i++) {
        var ground = tp3dGroundPerPixel(centered ? a.y : a.y + dy * fy / 2);
        if (mode === 'scale') {
            var x = dx * fx, y = dy * fy;
            var scale = tp3dDrawnScale(L.latLngBounds(
                map.unproject(centered ? [a.x - x, a.y - y] : a, 0), map.unproject([a.x + x, a.y + y], 0)));
            if (!(scale > 0)) return latlng; // snaps once it is drawn
            goal = goal || tp3dSnapValue(scale, Math.max(width, height) * zoom);
            fx *= goal / scale; fy *= goal / scale;
        } else {
            goal = goal || [tp3dSnapValue(width * ground, width * zoom), tp3dSnapValue(height * ground, height * zoom)];
            fx = goal[0] / (width * ground); fy = goal[1] / (height * ground);
        }
    }
    return map.unproject([a.x + dx * fx, a.y + dy * fy], 0);
}

function tp3dAreaFrame(bounds) {
    var canRotate = typeof tp3dCanRotateShape !== 'function' || tp3dCanRotateShape();
    return tp3dProjectedShapePoints(bounds, 'rectangle', canRotate ? TP3D_SHAPE_ROTATION_DEG : 0)
        .map(function(point) { return map.project(point, 0); });
}

/** After a change of the area: snaps it by what the page now shows for it, so
 *  it holds for every shape, puzzle and tile grid. The corner that the drag
 *  left in place stays there; otherwise the center does. */
var tp3dSnapping = false;
function tp3dSnapArea() {
    var mode = tp3dSnapMode();
    if (tp3dSnapping || !mode || !coords || !tp3dAreaDrag || !tp3dAreaMeters) return;
    var frame = tp3dAreaFrame(coords), middle = frame[0].add(frame[2]).divideBy(2), fixed = middle;
    if (drawMode === 'corner' && tp3dAreaDrag.coords && !tp3dAreaDrag.drawn) {
        var before = tp3dAreaFrame(tp3dAreaDrag.coords), least = Infinity;
        frame.forEach(function(corner, i) {
            var moved = corner.distanceTo(before[i]);
            if (moved < least) { least = moved; fixed = before[i]; }
        });
    }
    var free = tp3dFreeSides(), goal = null;
    var pixelsPerMeter = Math.pow(2, map.getZoom()) / tp3dGroundPerPixel(middle.y);
    tp3dSnapping = true;
    try {
        for (var i = 0; i < 5; i++) {
            var now = tp3dAreaMeters, fx, fy;
            if (!now || !(now.width > 0) || !(now.height > 0)) break;
            if (mode === 'scale') {
                var scale = TP3D_LAST_SCALE_DENOMINATOR;
                if (!(scale > 0)) break;
                goal = goal || tp3dSnapValue(scale, Math.max(now.width, now.height) * pixelsPerMeter);
                fx = fy = goal / scale;
            } else {
                goal = goal || [tp3dSnapValue(now.width, now.width * pixelsPerMeter), tp3dSnapValue(now.height, now.height * pixelsPerMeter)];
                fx = goal[0] / now.width;
                fy = goal[1] / now.height;
                // Only the longer side can be round then.
                if (!free && tp3dHasSideDimension() && now.height > now.width) fx = fy;
                else if (!free) fy = fx;
            }
            if (Math.abs(fx - 1) < 1e-7 && Math.abs(fy - 1) < 1e-7) break;
            tp3dScaleArea(fixed, fx, fy);
            syncShapeAfterEdgeChange();
            tp3dRefreshSizeReadout();
        }
    } finally {
        tp3dSnapping = false;
    }
}

/** Resizes the area along its own axes; *fixed* (zoom-0 pixels) stays in place. */
function tp3dScaleArea(fixed, fx, fy) {
    var nw = map.project([coords.north, coords.west], 0), se = map.project([coords.south, coords.east], 0);
    var canRotate = typeof tp3dCanRotateShape !== 'function' || tp3dCanRotateShape();
    var angle = (canRotate ? Number(TP3D_SHAPE_ROTATION_DEG) || 0 : 0) * Math.PI / 180, cos = Math.cos(angle), sin = Math.sin(angle);
    // From the fixed point to the center, along the area's axes (y up).
    var x = (nw.x + se.x) / 2 - fixed.x, y = fixed.y - (nw.y + se.y) / 2;
    var u = (x * cos + y * sin) * fx, v = (-x * sin + y * cos) * fy;
    var cx = fixed.x + u * cos - v * sin, cy = fixed.y - u * sin - v * cos;
    var halfWidth = (se.x - nw.x) / 2 * fx, halfHeight = (se.y - nw.y) / 2 * fy;
    var a = map.unproject([cx - halfWidth, cy - halfHeight], 0), b = map.unproject([cx + halfWidth, cy + halfHeight], 0);
    coords.north = a.lat; coords.west = a.lng; coords.south = b.lat; coords.east = b.lng;
}

(function() {
    var lastMove = null;
    function start(e) {
        if (!map.getContainer().contains(e.target)) return;
        tp3dAreaDrag = { coords: coords ? L.extend({}, coords) : null, changed: false, drawn: false };
    }
    function end() {
        if (!tp3dAreaDrag) return;
        // After every other handler: a new area only exists then.
        setTimeout(function() {
            if (!tp3dAreaDrag) return;
            if (tp3dAreaDrag.drawn && coords && tp3dSnapMode()) {
                tp3dSnapArea();
                if (drawMode === 'corner' && rectLayer && rectLayer.editing && rectLayer.editing.enabled()) bindLiveEdit(rectLayer);
                saveState();
            }
            var changed = tp3dAreaDrag.changed;
            tp3dAreaDrag = null;
            lastMove = null;
            if (changed) tp3dSyncDimensions();
        }, 0);
    }
    function track(e) {
        tp3dCtrlHeld = !!(e.ctrlKey || e.metaKey);
        if (e.type === 'mousemove' && tp3dAreaDrag) lastMove = e;
        // Pressing or releasing a key in the middle of a drag shows at once.
        if ((e.type === 'keydown' || e.type === 'keyup') && !e.repeat && tp3dAreaDrag && tp3dAreaDrag.changed && lastMove
                && ['Shift', 'Control', 'Meta', 'Alt'].indexOf(e.key) >= 0) {
            lastMove.target.dispatchEvent(new MouseEvent('mousemove', {
                bubbles: true, cancelable: true, view: window, buttons: 1,
                clientX: lastMove.clientX, clientY: lastMove.clientY, screenX: lastMove.screenX, screenY: lastMove.screenY,
                shiftKey: e.shiftKey, ctrlKey: e.ctrlKey, metaKey: e.metaKey, altKey: e.altKey
            }));
        }
    }
    ['keydown', 'keyup', 'mousedown', 'mousemove', 'mouseup'].forEach(function(type) { document.addEventListener(type, track, true); });
    ['mousedown', 'touchstart'].forEach(function(type) { document.addEventListener(type, start, true); });
    ['mouseup', 'touchend', 'touchcancel'].forEach(function(type) { document.addEventListener(type, end, true); });
    window.addEventListener('blur', function() { tp3dCtrlHeld = false; end(); });
})();
