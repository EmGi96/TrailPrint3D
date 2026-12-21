// Shared "go to location" panel -- reused by every 2D-map picker page via
// __LOCATION_PANEL_JS__ in picker_server.py. Collapsed to a single
// pin-icon button by default; expands to a small panel offering either a
// city-name lookup (via Nominatim) or direct lat/lon entry. Requires `map`
// to already be defined by the including page (see map_init.js).

document.getElementById('coordSearchToggle').addEventListener('click', function() {
    var body = document.getElementById('coordSearchBody');
    var open = body.classList.toggle('open');
    this.classList.toggle('active', open);
    this.setAttribute('aria-expanded', String(open));
    this.setAttribute('aria-controls', 'coordSearchBody');
    if (open) {
        document.getElementById('citySearchInput').focus();
        tp3dLoadRecentLocations();
    }
});
document.getElementById('coordSearchToggle').setAttribute('aria-expanded', 'false');
function tp3dCloseLocationPanel() {
    document.getElementById('coordSearchBody').classList.remove('open');
    var toggle = document.getElementById('coordSearchToggle');
    toggle.classList.remove('active');
    toggle.setAttribute('aria-expanded', 'false');
    return toggle;
}
document.getElementById('coordSearchBody').addEventListener('keydown', function(event) {
    if (event.key !== 'Escape') return;
    tp3dCloseLocationPanel().focus();
});

function tp3dLocationError(message, inputs) {
    var error = document.getElementById('coordSearchError');
    if (!error) {
        error = document.createElement('p');
        error.id = 'coordSearchError';
        error.className = 'field-error';
        error.setAttribute('role', 'status');
        document.getElementById('coordSearchBody').appendChild(error);
    }
    error.textContent = message;
    error.hidden = !message;
    inputs.forEach(function(input) {
        input.setAttribute('aria-invalid', String(!!message));
        var ids = (input.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
        if (ids.indexOf(error.id) === -1) ids.push(error.id);
        input.setAttribute('aria-describedby', ids.join(' '));
    });
}

// Pin marking the searched spot; clicking it fades it out over
// SEARCH_MARKER_FADE_MS and then removes it. A new search replaces it.
var SEARCH_MARKER_FADE_MS = 400;
var searchMarker = null;

function fadeOutMarker(marker) {
    var els = [marker.getElement(), marker._shadow].filter(Boolean);
    els.forEach(function(el) {
        el.style.transition = 'opacity ' + SEARCH_MARKER_FADE_MS + 'ms ease';
        el.style.opacity = '0';
        el.style.pointerEvents = 'none';
    });
    setTimeout(function() {
        map.removeLayer(marker);
        if (searchMarker === marker) searchMarker = null;
    }, SEARCH_MARKER_FADE_MS);
}

function flyToLocation(lat, lon, zoom) {
    if (searchMarker) map.removeLayer(searchMarker);
    var marker = L.marker([lat, lon], { title: 'Click to hide' }).addTo(map);
    marker.on('click', function() { fadeOutMarker(marker); });
    searchMarker = marker;
    map.flyTo([lat, lon], zoom);
    // A place found, coordinates entered or a recent location picked closes
    // the panel, like Escape. Only reached on success: errors keep it open
    // with their message.
    tp3dCloseLocationPanel();
}

function goToCoords() {
    var latInput = document.getElementById('latInput');
    var lonInput = document.getElementById('lonInput');
    var lat = Number(latInput.value);
    var lon = Number(lonInput.value);
    var latOk = latInput.value.trim() !== '' && Number.isFinite(lat) && lat >= -90 && lat <= 90;
    var lonOk = lonInput.value.trim() !== '' && Number.isFinite(lon) && lon >= -180 && lon <= 180;
    tp3dLocationError('', [latInput, lonInput]);
    if (!latOk || !lonOk) {
        tp3dLocationError('Enter a latitude from -90 to 90 and a longitude from -180 to 180.',
            [latOk ? null : latInput, lonOk ? null : lonInput].filter(Boolean));
        return;
    }
    flyToLocation(lat, lon, 15);
    tp3dRememberLocation(lat.toFixed(5) + ', ' + lon.toFixed(5), lat, lon, 15);
}

document.getElementById('coordSearchBtn').addEventListener('click', goToCoords);
['latInput', 'lonInput'].forEach(function(id) {
    var el = document.getElementById(id);
    el.addEventListener('keydown', function(e) {
        if (e.key === 'Enter') { e.preventDefault(); goToCoords(); }
    });
    el.addEventListener('input', function() {
        tp3dLocationError('', [document.getElementById('latInput'), document.getElementById('lonInput')]);
    });
});

// City lookup uses OpenStreetMap's Nominatim geocoder -- free, no
// API key, CORS-enabled for browser fetches. Only fires on explicit
// user action (button/Enter), never as-you-type, and never while a
// previous lookup is still in flight (the button stays disabled), to stay
// within its 1-request-per-second usage policy. Nominatim identifies
// browser apps by their Referer (a page can't set its own User-Agent), so
// the referrer policy is pinned here the same way map_init.js pins it for
// tiles. A non-OK response (e.g. 403/429 if we ever get blocked or rate-
// limited) is treated as a failed lookup rather than parsed as results.
function searchCity() {
    var input = document.getElementById('citySearchInput');
    var btn = document.getElementById('citySearchBtn');
    var q = input.value.trim();
    if (btn.disabled) return;
    if (!q) {
        tp3dLocationError('Enter a city or place name.', [input]);
        return;
    }
    tp3dLocationError('Searching for a location...', []);
    btn.disabled = true;
    btn.setAttribute('aria-busy', 'true');
    fetch('https://nominatim.openstreetmap.org/search?format=json&limit=1&q=' + encodeURIComponent(q), {
        referrerPolicy: 'strict-origin-when-cross-origin'
    })
        .then(function(r) {
            if (!r.ok) throw new Error('Nominatim HTTP ' + r.status);
            return r.json();
        })
        .then(function(results) {
            if (!results || !results.length) {
                tp3dLocationError('No matching location found. Try a more specific name.', [input]);
                return;
            }
            tp3dLocationError('', [input]);
            var found = results[0];
            flyToLocation(parseFloat(found.lat), parseFloat(found.lon), 12);
            // "Zürich, Bezirk Zürich, Zürich, Schweiz" -> "Zürich, Bezirk Zürich".
            var label = String(found.display_name || q).split(',').slice(0, 2).join(',').trim();
            tp3dRememberLocation(label, parseFloat(found.lat), parseFloat(found.lon), 12);
        })
        .catch(function(error) {
            console.error('[TP3D location] Search failed:', error);
            tp3dLocationError('Location search failed. Check your connection and try again.', [input]);
        })
        .finally(function() {
            btn.disabled = false;
            btn.removeAttribute('aria-busy');
        });
}

document.getElementById('citySearchBtn').addEventListener('click', searchCity);
document.getElementById('citySearchInput').addEventListener('keydown', function(e) {
    if (e.key === 'Enter') { e.preventDefault(); searchCity(); }
});
document.getElementById('citySearchInput').addEventListener('input', function() {
    tp3dLocationError('', [this]);
});

// Recent places: the last few searches / coordinate jumps, newest first,
// shared by every map page and kept across sessions by the server
// (picker_server.py /recent_locations -- each picker window gets a fresh
// port, so the browser's own storage wouldn't survive). Clicking one flies
// there again.
var tp3dRecentLocations = null;

function tp3dRenderRecentLocations() {
    var box = document.getElementById('coordRecent');
    if (!box) {
        box = document.createElement('div');
        box.id = 'coordRecent';
        box.className = 'coord-recent';
        box.innerHTML = '<div class="coord-sep">recent</div>';
        document.getElementById('coordSearchBody').appendChild(box);
        box.addEventListener('click', function(e) {
            var item = e.target.closest('.coord-recent-item');
            if (!item || !tp3dRecentLocations) return;
            var loc = tp3dRecentLocations[Number(item.dataset.index)];
            if (!loc) return;
            flyToLocation(loc.lat, loc.lng, loc.zoom);
            tp3dRememberLocation(loc.name, loc.lat, loc.lng, loc.zoom);
        });
    }
    box.querySelectorAll('.coord-recent-item').forEach(function(el) { el.remove(); });
    var list = tp3dRecentLocations || [];
    list.forEach(function(loc, i) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'coord-recent-item';
        btn.dataset.index = String(i);
        btn.textContent = loc.name;
        btn.title = loc.name + ' (' + loc.lat.toFixed(4) + ', ' + loc.lng.toFixed(4) + ')';
        box.appendChild(btn);
    });
    box.hidden = !list.length;
}

var tp3dRecentLocationsLoading = null;

// Resolves once the saved list is known ([] if the server can't be reached).
function tp3dLoadRecentLocations() {
    if (tp3dRecentLocations) { tp3dRenderRecentLocations(); return Promise.resolve(); }
    if (!tp3dRecentLocationsLoading) {
        tp3dRecentLocationsLoading = fetch('http://127.0.0.1:' + PORT + '/recent_locations', { cache: 'no-store' })
            .then(function(r) { return r.ok ? r.json() : []; })
            .catch(function() { return []; })
            .then(function(list) {
                if (!tp3dRecentLocations) tp3dRecentLocations = Array.isArray(list) ? list : [];
                tp3dRecentLocationsLoading = null;
                tp3dRenderRecentLocations();
            });
    }
    return tp3dRecentLocationsLoading;
}

function tp3dRememberLocation(name, lat, lng, zoom) {
    if (!Number.isFinite(lat) || !Number.isFinite(lng)) return;
    // Added to the saved list, never in place of it.
    if (!tp3dRecentLocations) {
        tp3dLoadRecentLocations().then(function() { tp3dRememberLocation(name, lat, lng, zoom); });
        return;
    }
    var list = (tp3dRecentLocations || []).filter(function(loc) {
        return Math.abs(loc.lat - lat) > 1e-4 || Math.abs(loc.lng - lng) > 1e-4;
    });
    list.unshift({ name: name, lat: lat, lng: lng, zoom: zoom });
    tp3dRecentLocations = list.slice(0, 8);
    tp3dRenderRecentLocations();
    fetch('http://127.0.0.1:' + PORT + '/save_recent_locations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ locations: tp3dRecentLocations })
    })
        .then(function(r) { return r.ok ? r.json() : null; })
        .then(function(saved) {
            if (Array.isArray(saved)) { tp3dRecentLocations = saved; tp3dRenderRecentLocations(); }
        })
        .catch(function() {});
}
