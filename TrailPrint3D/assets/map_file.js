// Map files (.tp3d, map_file.py) and links to a map (map_link.py) on the
// pages, the same as in the web app:
//  - "Open map file" in the page menu (site_menu.js), on every page.
//  - Map Generator: after a file was opened, a note at the top of the sidebar
//    saying which post-processing steps follow the next Generate (with a way
//    to skip them), and the copy button beside Generate.
// Post-processing's "Save map file" is in its own page.
(function() {
    function post(path, body) {
        return fetch(path, { method: 'POST', body: body || '' }).then(function(r) { return r.json(); });
    }

    function add(parent, tag, text, className) {
        var el = document.createElement(tag);
        if (className) el.className = className;
        if (text) el.textContent = text;
        parent.appendChild(el);
        return el;
    }

    // ── Opening ──────────────────────────────────────────────────────────
    window.tp3dOpenMapFile = function(file) {
        // Post-processing offers to save the shown map first: the new one
        // will replace it.
        var before = typeof window.tp3dBeforeOpenMap === 'function' ? window.tp3dBeforeOpenMap(null) : true;
        return Promise.resolve(before).then(function(go) {
            if (!go) return;
            return file.text().then(function(text) { return post('/map_file_open', text); }).then(function(reply) {
                if (reply && reply.ok && reply.next_url) { window.location.replace(reply.next_url); return; }
                tp3dAlert((reply && reply.message) || 'Could not open that map file.', 'Map file');
            }).catch(function() {
                tp3dAlert('Could not reach Blender — is it still running?', 'Map file');
            });
        });
    };

    // *apply*: the Map Generator's tp3dApplyStateSnapshot. A map file's GeoJSON
    // boundary or SVG shape (mapFileShape) comes back as if just imported, but
    // the area stays where the file put it.
    window.tp3dWithMapFileShape = function(apply) {
        return function(state) {
            apply(state);
            if (state && state.mapFileShape) restoreShape(state.mapFileShape);
        };
    };

    function restoreShape(shape) {
        if (shape.kind === 'geojson') {
            var parsed;
            try { parsed = JSON.parse(shape.text); } catch (e) { return; }
            if (coords) clearDrawnArea();
            geojsonLayer.clearLayers();
            var layer = L.geoJSON(parsed, {
                style: { color: '#2a8adf', weight: 2.5, opacity: 0.9, fill: true, fillOpacity: 0.12, fillColor: '#2a8adf' }
            });
            layer.bindTooltip(tp3dEscapeHtml(shape.name), { sticky: true });
            geojsonLayer.addLayer(layer);
            geojsonPaths = [shape.path];
            geojsonNames = [shape.name];
            updateGeojsonList();
        } else {
            svgShapePath = shape.path;
            svgShapeName = shape.name;
            svgAspect = computeSvgAspectFromMarkup(shape.text);
            svgDataUrl = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svgPreviewMarkup(shape.text));
            currentShape = 'svg';
            document.querySelectorAll('.shape-btn[data-shape]').forEach(function(b) {
                b.classList.toggle('active', b.getAttribute('data-shape') === 'svg');
            });
            if (coords) coords.type = 'svg';
            updateSvgShapeList();
            renderShapePreview();
        }
        updateSendState();
        updateStatus();
    }

    // ── The note on the Map Generator ────────────────────────────────────
    function showNote(pending) {
        var sidebar = document.getElementById('sidebar');
        if (!sidebar) return;
        var note = document.createElement('div');
        note.className = 'tp3d-mapfile-note';
        note.setAttribute('role', 'status');
        add(note, 'strong', 'Map file loaded');
        if (pending.name) add(note, 'div', pending.name, 'tp3d-mapfile-name').setAttribute('translate', 'no');
        add(note, 'p', 'Check the settings, then click Generate.');
        if (pending.steps.length) {
            add(note, 'p', 'These post-processing steps are applied again afterwards:');
            var list = add(note, 'ul');
            pending.steps.forEach(function(step) { add(list, 'li', step); });
        }
        pending.notes.forEach(function(text) { add(note, 'p', text, 'tp3d-mapfile-warn'); });
        if (pending.steps.length) {
            var skip = add(note, 'button', 'Don\'t apply them');
            skip.type = 'button';
            skip.title = 'Generate without the map file\'s post-processing steps';
            skip.addEventListener('click', function() {
                post('/map_file_dismiss').then(function() { note.remove(); }).catch(function() {});
            });
        }
        var heading = sidebar.querySelector('.sidebar-heading');
        if (heading) heading.after(note); else sidebar.prepend(note);
    }

    // ── The copy button ──────────────────────────────────────────────────
    function icon(paths) {
        return '<svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + paths + '</svg>';
    }
    var COPY_ICON = icon('<rect x="9" y="9" width="12" height="12" rx="2.5"/><path d="M5 15H4.5A1.5 1.5 0 0 1 3 13.5v-9A1.5 1.5 0 0 1 4.5 3h9A1.5 1.5 0 0 1 15 4.5V5"/>');
    var COPIED_ICON = icon('<path d="M5 12.5l4.5 4.5L19 7.5"/>');
    var LINK_TITLE = 'Link to this map';
    // What a link can't hold (map_link.build's "missing").
    var MISSING = {
        trail: 'the imported trail',
        drawn: 'your drawn elements',
        boundary: 'the GeoJSON boundary (the link has the rectangle around it)',
        svg: 'the SVG shape (the link has the rectangle around it)',
        hidden: 'which elements you hid in the preview',
        dem: 'your own elevation file',
        elevation: 'the elevation source, which the web app does not have',
        custom: 'your custom elements'
    };

    function showCopyIcon(button) {
        button.innerHTML = COPY_ICON;
        button.classList.remove('copied');
        button.setAttribute('aria-label', 'Copy link to this map');
    }

    function linkRequest() {
        var state = tp3dBuildStateSnapshot();
        var boundary = typeof geojsonPaths !== 'undefined' && geojsonPaths.length > 0;
        var box = state.coords;
        if (boundary && geojsonLayer.getBounds().isValid()) {
            var b = geojsonLayer.getBounds();
            box = { north: b.getNorth(), south: b.getSouth(), east: b.getEast(), west: b.getWest() };
        }
        if (!box) return null;
        return {
            page: state, box: box, boundary: boundary,
            svg: typeof svgShapePath !== 'undefined' && !!svgShapePath,
            hidden: tp3dPrefetchExcludedIds().length > 0
        };
    }

    function copyLink(button) {
        var request = linkRequest();
        if (!request) { tp3dAlert('Draw an area on the map first.', LINK_TITLE); return; }
        post('/map_link', JSON.stringify(request)).then(function(reply) {
            if (!reply.ok) { tp3dAlert('Could not make a link to this map.', LINK_TITLE); return; }
            var copied = navigator.clipboard ? navigator.clipboard.writeText(reply.url) : Promise.reject();
            return copied.then(function() {
                button.innerHTML = COPIED_ICON;
                button.classList.add('copied');
                button.setAttribute('aria-label', 'Link copied');
                setTimeout(function() { showCopyIcon(button); }, 1500);
                if (!reply.missing.length) return;
                tp3dAlert('Link copied. Not in the link:', LINK_TITLE);
                var list = add(document.querySelector('#tp3dNotice .notice-body'), 'ul');
                reply.missing.forEach(function(id) { add(list, 'li', MISSING[id]); });
            }, function() { window.prompt('Copy this link:', reply.url); });
        }).catch(function() {
            tp3dAlert('Could not reach Blender — is it still running?', LINK_TITLE);
        });
    }

    function addCopyButton() {
        var generate = document.getElementById('send');
        if (!generate || typeof tp3dBuildStateSnapshot !== 'function') return;
        var button = document.createElement('button');
        button.type = 'button';
        button.id = 'tp3dCopyLink';
        showCopyIcon(button);
        button.title = 'Copy link to this map: opens the TrailPrint3D web app with this area, shape and settings. Anyone who has the link can see the area.';
        button.addEventListener('click', function() { copyLink(button); });
        generate.after(button);
    }

    document.addEventListener('DOMContentLoaded', function() {
        fetch('/map_file_pending', { cache: 'no-store' })
            .then(function(r) { return r.json(); })
            .then(function(reply) {
                if (!reply.mapGenerator) return;
                addCopyButton();
                if (reply.pending) showNote(reply.pending);
            })
            .catch(function() {});
    });
})();
