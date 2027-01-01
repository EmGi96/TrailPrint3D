// Map elements drawn by hand, on the Map Generator pages: their list in the left
// bar, how they look on the map, and what is kept with the page and sent with
// Generate (utils/drawn.py builds them). Drawing them is Premium
// (premium/assets/draw_mode.js); a saved map or map file that has some opens for
// everyone. Served as __DRAWN_ELEMENTS_JS__ (picker_server.py); the looks are in
// look/drawn_elements.css. The web app has the same list (drawnElements.js).

// The kinds: what the list says for one and for several, the color, whether it
// is a line. Same kinds and roofs as utils/drawn.py.
var TP3D_DRAWN_KINDS = {
    forest: { label: 'Forest', many: 'Forests', color: '#266623', line: false },
    water: { label: 'Lake', many: 'Lakes', color: '#2338CC', line: false },
    city: { label: 'City', many: 'City', color: '#B2B21A', line: false },
    greenspace: { label: 'Greenspace', many: 'Greenspace', color: '#29FF29', line: false },
    farmland: { label: 'Farmland', many: 'Farmland', color: '#4D801A', line: false },
    scree: { label: 'Rock', many: 'Rock', color: '#808080', line: false },
    glacier: { label: 'Glacier', many: 'Glaciers', color: '#CCE5CC', line: false },
    river: { label: 'River', many: 'Rivers', color: '#2338CC', line: true },
    road: { label: 'Road', many: 'Roads', color: '#1c1c1c', line: true },
    building: { label: 'Building', many: 'Buildings', color: '#666666', line: false, roofs: {
        flat: 'Flat', gabled: 'Gabled', hipped: 'Hipped', 'half-hipped': 'Half-hipped', pyramidal: 'Pyramid', skillion: 'Single slope',
        mansard: 'Mansard', gambrel: 'Gambrel', round: 'Round', dome: 'Dome', onion: 'Onion dome'
    } }
};
var tp3dDrawnElements = [];
var tp3dDrawnLayer = null;

function tp3dSetDrawn(list) {
    tp3dDrawnElements = (Array.isArray(list) ? list : []).filter(function(e) {
        return e && TP3D_DRAWN_KINDS[e.kind] && Array.isArray(e.pts) && e.pts.length >= (TP3D_DRAWN_KINDS[e.kind].line ? 2 : 3)
            && e.pts.every(function(p) { return Array.isArray(p) && isFinite(p[0]) && isFinite(p[1]); });
    });
    tp3dRenderDrawn();
}

/** One element as a Leaflet layer: an area filled in its color, a line over a light edge. */
function tp3dDrawnShape(e, options) {
    var kind = TP3D_DRAWN_KINDS[e.kind], group = L.featureGroup(), base = Object.assign({ interactive: false }, options);
    if (kind.line) {
        group.addLayer(L.polyline(e.pts, Object.assign({ color: '#fff', weight: 6, opacity: 0.9 }, base)));
        group.addLayer(L.polyline(e.pts, Object.assign({ color: kind.color, weight: 3.5, opacity: 1 }, base)));
    } else {
        group.addLayer(L.polygon(e.pts, Object.assign({ color: '#fff', weight: 3.5, opacity: 0.85, fillColor: kind.color, fillOpacity: 0.55 }, base)));
        group.addLayer(L.polygon(e.pts, Object.assign({ color: kind.color, weight: 1.8, opacity: 1, fill: false }, base)));
    }
    return group;
}

/** Kinds folded up in the list. */
var tp3dDrawnFolded = {};

/** "10 m", also for 7.5 m. */
function tp3dDrawnHeight(e) {
    return Math.round(Number(e.height) * 10) / 10 + ' m';
}

// One group per kind, in the order they were first drawn. A kind with one
// element only is just that row.
function tp3dRenderDrawn() {
    if (!tp3dDrawnLayer) tp3dDrawnLayer = L.featureGroup().addTo(map);
    tp3dDrawnLayer.clearLayers();
    var list = document.getElementById('drawnList'), groups = new Map();
    list.innerHTML = '';
    list.style.display = tp3dDrawnElements.length ? '' : 'none';
    tp3dDrawnElements.forEach(function(e, i) {
        // On the map in the order drawn: a later one lies over an earlier one.
        var item = { e: e, i: i, shape: tp3dDrawnShape(e).addTo(tp3dDrawnLayer) };
        if (groups.has(e.kind)) groups.get(e.kind).push(item);
        else groups.set(e.kind, [item]);
    });
    groups.forEach(function(items, id) {
        var kind = TP3D_DRAWN_KINDS[id], box = document.createElement('div'), many = items.length > 1;
        box.className = 'drawn-group';
        list.append(box);
        function dot() {
            var d = document.createElement('i');
            d.style.background = kind.color;
            if (kind.line) d.className = 'line';
            return d;
        }
        if (many) {
            var head = document.createElement('button'), folded = !!tp3dDrawnFolded[id];
            head.type = 'button';
            head.className = 'drawn-head';
            head.setAttribute('aria-expanded', String(!folded));
            head.title = folded ? 'Show the list' : 'Fold up the list';
            var title = document.createElement('span'), number = document.createElement('small');
            title.textContent = kind.many;
            number.textContent = items.length;
            head.append(dot(), title, number);
            head.insertAdjacentHTML('beforeend', '<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 8l5 5 5-5"/></svg>');
            head.addEventListener('click', function() {
                tp3dDrawnFolded[id] = !folded;
                tp3dRenderDrawn();
                var again = document.querySelector('#drawnList .drawn-head[data-kind="' + id + '"]');
                if (again) again.focus({ preventScroll: true });
            });
            head.dataset.kind = id;
            box.append(head);
            if (folded) return;
        }
        items.forEach(function(item, k) {
            var label = kind.label + (many ? ' ' + (k + 1) : '');
            var row = document.createElement('div');
            row.className = 'gpx-item';
            var name = document.createElement('span');
            name.className = 'gpx-item-name';
            name.textContent = label;
            name.title = label + ': show on the map';
            name.addEventListener('click', function() { map.fitBounds(item.shape.getBounds(), { padding: [60, 60], maxZoom: 17 }); });
            if (!many) row.append(dot());
            row.append(name);
            if (Number(item.e.height) > 0) {
                var height = document.createElement('small');
                height.textContent = tp3dDrawnHeight(item.e);
                height.title = 'Height' + (kind.roofs ? ', ' + (kind.roofs[item.e.roof] || kind.roofs.flat).toLowerCase() + ' roof' : '');
                row.append(height);
            }
            function button(cls, title, html, run) {
                var b = document.createElement('button');
                b.type = 'button'; b.className = cls; b.title = title; b.innerHTML = html;
                b.setAttribute('aria-label', title + ': ' + label);
                b.addEventListener('click', run);
                row.append(b);
            }
            // Only there with Premium.
            if (window.tp3dEditDrawn) button('tp3d-drawn-btn', 'Edit this element', window.tp3dEditDrawn.icon, function() { window.tp3dEditDrawn(item.i); });
            button('gpx-remove-btn', 'Remove', '−', function() {
                tp3dDrawnElements.splice(item.i, 1);
                tp3dRenderDrawn();
                saveState();
            });
            box.append(row);
        });
    });
}
