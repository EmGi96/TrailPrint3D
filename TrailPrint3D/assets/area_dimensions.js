// Served in front of rect_editor.js (picker_server.py), with area_snapping.js
// and area_rotation.js: dimension arrows around the drawn area, like
// the one behind the finished map in Post-processing. The width is above the
// area; rectangular areas also get their other side. Both follow the area's
// rotation and show the real-world length on the ground.
var dimensionLayer = L.layerGroup().addTo(map);
(function() {
    var pane = map.createPane('tp3dDimensions');
    // Above the area's outline, below its handles; never in the way of a click.
    pane.style.zIndex = 450;
    pane.style.pointerEvents = 'none';
})();

function tp3dFormatGround(meters) {
    // The same rounding as Post-processing's formatMeters.
    return meters >= 1000 ? (meters / 1000).toFixed(2) + ' km' : Math.round(meters) + ' m';
}

/** Outer edges of *points* (lat/lng), in screen pixels around *center*, seen
 *  along the axes of an area turned by *degrees*. y points up. */
function tp3dDimensionBox(points, center, degrees, zoom) {
    var angle = degrees * Math.PI / 180, cos = Math.cos(angle), sin = Math.sin(angle);
    var box = { left: Infinity, right: -Infinity, bottom: Infinity, top: -Infinity };
    points.forEach(function(point) {
        var p = map.project(point, zoom), x = p.x - center.x, y = center.y - p.y;
        var u = x * cos + y * sin, v = -x * sin + y * cos;
        box.left = Math.min(box.left, u); box.right = Math.max(box.right, u);
        box.bottom = Math.min(box.bottom, v); box.top = Math.max(box.top, v);
    });
    return box;
}

function tp3dIsRoundPuzzle() {
    return typeof isRoundShape === 'function' && typeof puzzleShape !== 'undefined' && isRoundShape(puzzleShape);
}

function tp3dHasSideDimension() {
    if (tp3dIsRoundPuzzle()) return false;
    return currentShape === 'rectangle' || currentShape === 'square';
}

// The area's width and height in meters along its own, unturned axes, as last
// drawn. For snapping (area_snapping.js).
var tp3dAreaMeters = null;

/** Draws the arrows around *points*. *handle*: the rotation handle is shown,
 *  to the right of the unturned area; the arrow there keeps clear of it.
 *  *scale*: the print scale 1:N to show next to the width, or 0. */
function tp3dDrawDimensions(points, degrees, handle, scale) {
    dimensionLayer.clearLayers();
    tp3dAreaMeters = null;
    if (!points || !points.length) return;
    var zoom = map.getZoom(), sides = tp3dHasSideDimension();
    var bounds = L.latLngBounds(points);
    var middle = tp3dProjectedBoundsCenter({
        north: bounds.getNorth(), south: bounds.getSouth(), east: bounds.getEast(), west: bounds.getWest()
    }, zoom);
    var center = map.project([middle.lat, middle.lng], zoom);
    // The axis closest to the screen's, so the width stays on top and no text
    // is upside down: a rectangle looks the same after a quarter turn.
    var step = sides ? 90 : 180, turns = Math.round(degrees / step);
    var axis = degrees - turns * step;
    if (tp3dIsRoundPuzzle()) axis = 0; // a circle stays as it is, only its pieces turn
    var handleSide = ['right', 'top', 'left', 'bottom'][(Math.round((degrees - axis) / 90) % 4 + 4) % 4];
    var box = tp3dDimensionBox(points, center, axis, zoom);
    var width = box.right - box.left, height = box.top - box.bottom;
    var angle = axis * Math.PI / 180, cos = Math.cos(angle), sin = Math.sin(angle);
    var metersPerPixel = 2 * Math.PI * 6371000 * Math.cos(middle.lat * Math.PI / 180) / (256 * Math.pow(2, zoom));
    var swapped = sides && turns % 2 !== 0;
    tp3dAreaMeters = { width: (swapped ? height : width) * metersPerPixel, height: (swapped ? width : height) * metersPerPixel };
    if (!(Math.max(width, height) >= 12)) return; // zoomed far out: a speck

    function at(u, v) {
        return map.unproject([center.x + u * cos - v * sin, center.y - u * sin - v * cos], zoom);
    }
    // From *a* to *b*, *gap* pixels away from the area in direction (nu, nv).
    function dimension(a, b, nu, nv, gap, turn, note) {
        var length = Math.hypot(b[0] - a[0], b[1] - a[1]);
        if (!(length > 0)) return;
        var du = (b[0] - a[0]) / length, dv = (b[1] - a[1]) / length;
        function off(p, along, out) { return at(p[0] + du * along + nu * out, p[1] + dv * along + nv * out); }
        var arrow = Math.min(9, length * 0.3), half = arrow * 0.35;
        var lines = [
            [off(a, 0, 5), off(a, 0, gap + 5)], [off(b, 0, 5), off(b, 0, gap + 5)],
            [off(a, 0, gap), off(b, 0, gap)]
        ];
        var heads = [
            [off(a, 0, gap), off(a, arrow, gap - half), off(a, arrow, gap + half)],
            [off(b, 0, gap), off(b, -arrow, gap - half), off(b, -arrow, gap + half)]
        ];
        // A light edge below everything keeps it readable on any map.
        [['#fff', 4.5, 0.85], ['#1f2933', 1.5, 1]].forEach(function(style) {
            var options = { pane: 'tp3dDimensions', interactive: false, color: style[0], weight: style[1], opacity: style[2], lineCap: 'butt' };
            L.polyline(lines, options).addTo(dimensionLayer);
            heads.forEach(function(head) {
                L.polygon(head, L.extend({}, options, { weight: style[1] - 0.5, fillColor: style[0], fillOpacity: style[2] })).addTo(dimensionLayer);
            });
        });
        var tilt = turn - axis;
        if (tilt < -90) tilt += 180; // never upside down
        L.marker(off(a, length / 2, gap + 12), {
            pane: 'tp3dDimensions', interactive: false, keyboard: false,
            icon: L.divIcon({
                className: 'tp3d-dimension-label', iconSize: [0, 0],
                html: '<span style="transform: translate(-50%, -50%) rotate(' + tilt + 'deg)">'
                    + tp3dFormatGround(length * metersPerPixel) + (note || '') + '</span>'
            })
        }).addTo(dimensionLayer);
    }
    var clear = function(side) { return handle && handleSide === side ? 50 : 20; };
    dimension([box.left, box.top], [box.right, box.top], 0, 1, clear('top'), 0,
        scale > 0 ? '  (1:' + tp3dRoundScale(scale).toLocaleString('en-US') + ')' : '');
    if (!sides) return;
    // Beside the area, on the side without the rotation handle.
    if (handle && handleSide === 'left') dimension([box.right, box.bottom], [box.right, box.top], 1, 0, 20, -90);
    else dimension([box.left, box.bottom], [box.left, box.top], -1, 0, 20, -90);
}

/** Three significant digits, like the scale in the sidebar (tp3dSetSizeReadout). */
function tp3dRoundScale(scale) {
    var magnitude = Math.pow(10, Math.max(0, Math.floor(Math.log10(scale)) - 2));
    return Math.round(scale / magnitude) * magnitude;
}

/** While a new area is being dragged open: *bounds* as drawn so far. */
function tp3dPreviewDimensions(bounds) {
    if (!bounds || !bounds.isValid()) return;
    tp3dDrawDimensions([bounds.getSouthWest(), bounds.getSouthEast(), bounds.getNorthEast(), bounds.getNorthWest()], 0, false,
        tp3dAreaDragging(true) ? tp3dDrawnScale(bounds) : 0);
}

function tp3dSyncDimensions() {
    // Multi Tile's Extend mode adds tiles outside the drawn area.
    if (!coords || (typeof mode !== 'undefined' && mode === 'extend')) {
        dimensionLayer.clearLayers();
        tp3dAreaMeters = null;
        return;
    }
    var canRotate = typeof tp3dCanRotateShape !== 'function' || tp3dCanRotateShape();
    tp3dDrawDimensions(tp3dRotationHandlePoints(), canRotate ? Number(TP3D_SHAPE_ROTATION_DEG) || 0 : 0, canRotate,
        tp3dAreaDragging() ? TP3D_LAST_SCALE_DENOMINATOR : 0);
}

map.on('draw:drawstop', tp3dSyncDimensions);
