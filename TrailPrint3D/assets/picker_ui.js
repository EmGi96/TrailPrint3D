// Shared dialog and form accessibility for map and 3D-preview generators.
function tp3dAlert(message, title) {
    var modal = document.getElementById('tp3dNotice');
    if (!modal) {
        modal = document.createElement('div');
        modal.id = 'tp3dNotice';
        modal.className = 'tp3d-modal';
        modal.innerHTML = '<div class="tp3d-modal-box"><div class="modal-header">'
            + '<span id="tp3dNoticeTitle"></span><button type="button" class="tp3d-modal-close-btn" aria-label="Close notice">×</button>'
            + '</div><div class="notice-body"></div><button type="button" class="btn-send full-width">OK</button></div>';
        modal.querySelectorAll('button').forEach(function(button) {
            button.addEventListener('click', function() { modal.classList.remove('open'); });
        });
        modal.addEventListener('click', function(event) {
            if (event.target === modal) modal.classList.remove('open');
        });
        document.body.appendChild(modal);
    }
    modal.querySelector('#tp3dNoticeTitle').textContent = title || 'Notice';
    modal.querySelector('.notice-body').textContent = message;
    modal.classList.add('open');
}

// An example picture for a button (assets/pictures/<folder>/<name>.webp),
// 256 x 200 unless *height* says otherwise.
function tp3dPicture(name, height) {
    var img = document.createElement('img');
    img.src = tp3dPictureUrl(name);
    img.alt = '';
    img.width = 256;
    img.height = height || 200;
    return img;
}

function tp3dPictureUrl(name) { return 'http://127.0.0.1:' + PORT + '/picture/' + name; }

// Parses an imported trail file's text into a GPX DOM Document, so every
// page's GPX drawing code (trkseg / trkpt lookups) handles IGC flight logs
// too. XML text is parsed as-is; anything else is read as IGC, whose B
// records (BHHMMSS DDMMmmmN DDDMMmmmE ...) become one <trkseg>, matching
// utils/io_gpx.read_igc. Text that is neither yields a document containing
// <parsererror>, the same failure check callers already use for bad GPX.
// Routes (planned tours, <rte>) become a <trkseg> too, as in read_gpx, and a
// trail across the 180 degree meridian gets unbroken longitudes. Throws for a
// file without a track or route.
function tp3dParseTrailDoc(text) {
    text = String(text || '');
    if (text.replace(/^﻿/, '').trim().charAt(0) === '<') {
        var doc = new DOMParser().parseFromString(text, 'text/xml');
        if (doc.getElementsByTagName('parsererror').length) return doc;
        tp3dRoutesToSegments(doc);
        tp3dUnbreakTrail(doc);
        return doc;
    }
    var trkpts = [];
    text.split(/\r?\n/).forEach(function(line) {
        var m = /^B\d{6}(\d{2})(\d{5})([NS])(\d{3})(\d{5})([EW])/.exec(line);
        if (!m) return;
        var lat = parseInt(m[1], 10) + parseInt(m[2], 10) / 60000;
        var lon = parseInt(m[4], 10) + parseInt(m[5], 10) / 60000;
        if (m[3] === 'S') lat = -lat;
        if (m[6] === 'W') lon = -lon;
        trkpts.push('<trkpt lat="' + lat.toFixed(7) + '" lon="' + lon.toFixed(7) + '"/>');
    });
    var xml = trkpts.length
        ? '<gpx><trk><trkseg>' + trkpts.join('') + '</trkseg></trk></gpx>'
        : '<gpx><parsererror/></gpx>';
    var igc = new DOMParser().parseFromString(xml, 'text/xml');
    tp3dUnbreakTrail(igc);
    return igc;
}

function tp3dRoutesToSegments(doc) {
    Array.from(doc.getElementsByTagName('rte')).forEach(function(rte) {
        var seg = doc.createElementNS(rte.namespaceURI, 'trkseg');
        Array.from(rte.getElementsByTagName('rtept')).forEach(function(p) {
            var pt = doc.createElementNS(rte.namespaceURI, 'trkpt');
            pt.setAttribute('lat', p.getAttribute('lat'));
            pt.setAttribute('lon', p.getAttribute('lon'));
            seg.appendChild(pt);
        });
        doc.documentElement.appendChild(seg);
    });
    var usable = function(p) {
        return isFinite(parseFloat(p.getAttribute('lat'))) && isFinite(parseFloat(p.getAttribute('lon')));
    };
    if (!Array.from(doc.getElementsByTagName('trkseg')).some(function(seg) {
        return Array.from(seg.getElementsByTagName('trkpt')).filter(usable).length > 1;
    })) {
        // Callers show it as "Error importing GPX: ...".
        throw new Error('This file has no track or route in it. Export it again as a GPX track.');
    }
}

// Longitudes on both sides of the 180 degree meridian (Fiji, Chukotka): the
// value below which each belongs 360 degrees further east, so the shape is in
// one piece instead of around the whole world. null when they are fine as they
// are. Mirrors utils/geo.unbroken_lon_cut.
function tp3dUnbrokenLonCut(lons) {
    var sorted = lons.filter(isFinite).sort(function(a, b) { return a - b; });
    if (!sorted.length || sorted[sorted.length - 1] - sorted[0] <= 180) return null;
    var gap = 0, cut = null;
    for (var i = 1; i < sorted.length; i++) {
        if (sorted[i] - sorted[i - 1] >= gap) { gap = sorted[i] - sorted[i - 1]; cut = sorted[i]; }
    }
    return gap >= 160 ? cut : null;
}

function tp3dUnbreakTrail(doc) {
    var points = Array.from(doc.getElementsByTagName('trkpt'));
    var lonOf = function(p) { return parseFloat(p.getAttribute('lon')); };
    var cut = tp3dUnbrokenLonCut(points.map(lonOf));
    if (cut === null) return;
    points.forEach(function(p) {
        if (lonOf(p) < cut) p.setAttribute('lon', String(lonOf(p) + 360));
    });
}

// The same for a parsed GeoJSON file: *json* itself when there is nothing to
// join, else a copy with unbroken longitudes (io_geojson does its own).
function tp3dUnbrokenGeojson(json) {
    var lons = [];
    function walk(v, on) {
        if (!Array.isArray(v)) return v;
        return typeof v[0] === 'number' ? on(v) : v.map(function(x) { return walk(x, on); });
    }
    function each(v, on) {
        if (Array.isArray(v)) return v.map(function(x) { return each(x, on); });
        if (!v || typeof v !== 'object') return v;
        var out = {};
        Object.keys(v).forEach(function(k) {
            out[k] = k === 'properties' ? v[k] : k === 'coordinates' ? walk(v[k], on) : each(v[k], on);
        });
        return out;
    }
    each(json, function(p) { lons.push(p[0]); return p; });
    var cut = tp3dUnbrokenLonCut(lons);
    if (cut === null) return json;
    return each(json, function(p) { return p[0] < cut ? [p[0] + 360].concat(p.slice(1)) : p; });
}

// Files picked together are read and stored one after the other, so the list,
// the colors on the map and the model (1st, 3rd ... / 2nd, 4th ...) all keep
// their order. The page's reader.onload sets tp3dTrailStored to a promise that
// is done once the file is in the list.
var tp3dTrailStored = null, tp3dTrailQueue = Promise.resolve();
function tp3dReadTrail(reader, file) {
    tp3dTrailQueue = tp3dTrailQueue.then(function() {
        return new Promise(function(done) {
            tp3dTrailStored = null;
            reader.onloadend = function() { Promise.resolve(tp3dTrailStored).then(done, done); };
            reader.readAsText(file);
        });
    });
}

// The name in the trail list for the file just stored at *path*: another file
// of the same name makes it "name (2).gpx", the same file again keeps its name.
function tp3dTrailName(name, path, names, paths) {
    var dot = name.lastIndexOf('.');
    if (dot < 1) dot = name.length;
    for (var n = 1; ; n++) {
        var candidate = n === 1 ? name : name.slice(0, dot) + ' (' + n + ')' + name.slice(dot);
        if (!names.some(function(other, i) { return other === candidate && paths[i] !== path; })) return candidate;
    }
}

// One imported file in the sidebar: its name (a click shows it on the map) and a
// "-" to remove it. A trail also gets a button that hides its line on the map
// (trail_lines.js names it).
function tp3dFileRow(name, index, what) {
    var text = tp3dEscapeHtml(name), idx = ' data-idx="' + (index || 0) + '"';
    what = what || 'trail';
    return '<div class="gpx-item">' + (what === 'trail' ? '<button type="button" class="gpx-show-btn"' + idx + '></button>' : '')
        + '<span class="gpx-item-name"' + idx + ' title="' + text + '">' + text + '</span>'
        + '<button type="button" class="gpx-remove-btn"' + idx + ' title="Remove this ' + what + '" aria-label="Remove ' + text + '">&minus;</button></div>';
}

// Two-choice dialog. Resolves true for the yes button, false for the no
// button, and null if dismissed (×, backdrop click, Escape).
// A number field that works like Blender's: press and drag left / right to
// lower / raise it (one step per 4 px, Shift: per 16 px); a click without
// dragging puts the caret in to type, Enter or clicking away goes back to
// dragging. Uses the field's own min / max / step, and fires 'input' like
// typing does (and 'change' when a drag ends), so the field's own
// listeners run unchanged. Styled by picker_common.css's .drag-num.
function tp3dDragNumber(input) {
    if (input.dataset.drag) return;
    input.dataset.drag = '1';
    input.classList.add('drag-num');
    var drag = null;
    function value() { var v = parseFloat(input.value); return isFinite(v) ? v : 0; }
    input.addEventListener('pointerdown', function(e) {
        if (e.button !== 0 || input.disabled || document.activeElement === input) return;   // typing: leave the caret alone
        e.preventDefault();
        drag = { x: e.clientX, value: value(), moved: false, shiftX: null, shiftValue: 0 };
        input.setPointerCapture(e.pointerId);
    });
    input.addEventListener('pointermove', function(e) {
        if (!drag) return;
        if (!drag.moved && Math.abs(e.clientX - drag.x) < 3) return;
        drag.moved = true;
        var step = parseFloat(input.step) || 1;
        var min = input.min === '' ? -Infinity : parseFloat(input.min);
        var max = input.max === '' ? Infinity : parseFloat(input.max);
        // Shift slows down from where it was pressed, without a jump.
        if (e.shiftKey && drag.shiftX === null) { drag.shiftX = e.clientX; drag.shiftValue = value(); }
        if (!e.shiftKey && drag.shiftX !== null) { drag.x = e.clientX; drag.value = value(); drag.shiftX = null; }
        var v = drag.shiftX !== null
            ? drag.shiftValue + Math.round((e.clientX - drag.shiftX) / 16) * step
            : drag.value + Math.round((e.clientX - drag.x) / 4) * step;
        var text = String(+Math.min(max, Math.max(min, v)).toFixed(6));
        if (text !== input.value) {
            input.value = text;
            input.dispatchEvent(new Event('input', { bubbles: true }));
        }
    });
    function end(e) {
        if (!drag) return;
        var clicked = !drag.moved;
        drag = null;
        if (input.hasPointerCapture(e.pointerId)) input.releasePointerCapture(e.pointerId);
        if (clicked && e.type === 'pointerup') { input.focus(); input.select(); }
        else input.dispatchEvent(new Event('change', { bubbles: true }));
    }
    input.addEventListener('pointerup', end);
    input.addEventListener('pointercancel', end);
    input.addEventListener('keydown', function(e) { if (e.key === 'Enter') input.blur(); });
}

function tp3dConfirm(message, title, yesLabel, noLabel) {
    var modal = document.getElementById('tp3dConfirm');
    if (!modal) {
        modal = document.createElement('div');
        modal.id = 'tp3dConfirm';
        modal.className = 'tp3d-modal';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-labelledby', 'tp3dConfirmTitle');
        modal.innerHTML = '<div class="tp3d-modal-box"><div class="modal-header">'
            + '<span id="tp3dConfirmTitle"></span><button type="button" class="tp3d-modal-close-btn" data-answer="dismiss" aria-label="Close">×</button>'
            + '</div><div class="notice-body"></div><div class="confirm-actions">'
            + '<button type="button" class="btn-plate-settings" data-answer="no"></button>'
            + '<button type="button" class="btn-send" data-answer="yes"></button></div></div>';
        document.body.appendChild(modal);
    }
    modal.querySelector('#tp3dConfirmTitle').textContent = title || 'Confirm';
    modal.querySelector('.notice-body').textContent = message;
    modal.querySelector('[data-answer="yes"]').textContent = yesLabel || 'Yes';
    modal.querySelector('[data-answer="no"]').textContent = noLabel || 'No';
    return new Promise(function(resolve) {
        function finish(answer) {
            modal.classList.remove('open');
            modal.onclick = null;
            modal.onkeydown = null;
            resolve(answer);
        }
        modal.onclick = function(event) {
            if (event.target === modal) return finish(null);
            var button = event.target.closest('[data-answer]');
            if (!button) return;
            var answer = button.getAttribute('data-answer');
            finish(answer === 'yes' ? true : answer === 'no' ? false : null);
        };
        modal.onkeydown = function(event) {
            if (event.key === 'Escape') finish(null);
        };
        modal.classList.add('open');
        modal.querySelector('[data-answer="yes"]').focus();
    });
}

// Generate without closing the page: /confirm with stay_open answers with
// progressPort, where the progress window process serves Blender's progress
// card for this page instead of opening its own window (progress_win.py
// --embed). Shows that card, then follows Blender's hand-off
// (progress.SubprocessProgress.hand_off): switch this window to next_url --
// the Post-processing page for the new map -- or offer to close it.
// opts.wide: room for the card's progress column (360 px) next to its square
// tile preview, which progress_win.py sizes to the column's height -- in the
// default width the column gets squeezed (the Multi Tile Generator's grid).
function tp3dShowGenerationProgress(progressPort, opts) {
    opts = opts || {};
    var base = 'http://127.0.0.1:' + progressPort;
    var modal = document.createElement('div');
    modal.className = 'tp3d-modal tp3d-gen-progress open' + (opts.wide ? ' wide' : '');
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-label', 'Generation progress');
    modal.innerHTML = '<div class="tp3d-modal-box"><div class="modal-header"><span>Generating in Blender…</span></div>'
        + '<iframe title="Generation progress"></iframe><div class="tp3d-gen-note" role="status"></div>'
        + '<button type="button" class="btn-send full-width">Close window</button></div>';
    document.body.appendChild(modal);
    var title = modal.querySelector('.modal-header span');
    var frame = modal.querySelector('iframe');
    var note = modal.querySelector('.tp3d-gen-note');
    var closeBtn = modal.querySelector('button');
    closeBtn.style.display = 'none';
    // Chromium only lets a script close a window it didn't open while that
    // window has one history entry -- hence location.replace() for every
    // page switch in this file. If the browser still refuses (silently),
    // say so instead of leaving a button that does nothing.
    closeBtn.addEventListener('click', function() {
        window.close();
        setTimeout(function() {
            if (!window.closed) note.textContent = 'The browser did not allow this page to close itself — close the window directly (Alt+F4 or its × button).';
        }, 300);
    });
    // The card reports its height (progress_win.py tellEmbedder) -- taller
    // with a multi-tile preview -- so the frame shows all of it.
    window.addEventListener('message', function(event) {
        if (event.source !== frame.contentWindow || !event.data) return;
        var h = Number(event.data.tp3dProgressHeight);
        if (h > 0) frame.style.height = Math.ceil(h) + 'px';
    });

    var started = Date.now();
    var frameShown = false;
    function finished(text) {
        title.textContent = 'Done';
        note.textContent = text;
        closeBtn.style.display = '';
        closeBtn.focus();
    }
    function poll() {
        fetch(base + '/state', { cache: 'no-store' })
            .then(function(r) { return r.json(); })
            .then(function(state) {
                if (!frameShown) { frameShown = true; frame.src = base + '/'; }
                if (state.handoff) {
                    if (state.next_url) {
                        note.textContent = 'Opening Post-processing…';
                        window.location.replace(state.next_url);
                    } else {
                        finished('Generation finished. You can close this window.');
                    }
                    return;
                }
                setTimeout(poll, 500);
            })
            .catch(function() {
                // The progress process starts with the generation itself.
                if (!frameShown && Date.now() - started > 60000) {
                    note.textContent = 'No progress from Blender yet — it may still be busy.';
                    closeBtn.style.display = '';
                }
                setTimeout(poll, 700);
            });
    }
    poll();
}

// Free-vs-Premium comparison, opened by the "Upgrade" button next to the
// generator name on the free pages (any button with data-upgrade-panel), and
// on the premium pages by their "✓ Premium" badge (data-premium-panel: the
// same table, worded for someone who has it, without the links -- and not a
// data-upgrade-panel, so the support prompt below stays free-only). Links are the same Patreon /
// Thangs pair as the Blender sidebar's "Upgrade to Premium" box
// (operators.TP3D_OT_open_website / TP3D_OT_open_thangs).
var TP3D_UPGRADE_LINKS = [
    { label: 'Get it on Patreon', url: 'https://patreon.com/EmGi3D?utm_source=Generator' },
    { label: 'Get it on Thangs', url: 'https://thangs.com/designer/EmGi/3d-model/TrailPrint3D%20Premium%20Version%20%7C%20Blender%20Addon-1587024' }
];
// The Jigsaw Puzzle Generator's piece-shape icons (same SVGs as its
// shapeSquareBtn / shapeHexBtn / shapeRadialBtn).
var TP3D_PIECE_ICONS = {
    square: ['Square pieces', '<rect x="3" y="3" width="14" height="14"/>', 2],
    hex: ['Hexagonal pieces', '<polygon points="10,2.5 16.5,6.25 16.5,13.75 10,17.5 3.5,13.75 3.5,6.25"/>', 2],
    radial: ['Concentric-ring pieces', '<circle cx="10" cy="10" r="7.5"/><circle cx="10" cy="10" r="4"/>'
        + '<line x1="10" y1="2.5" x2="10" y2="17.5"/><line x1="2.5" y1="10" x2="17.5" y2="10"/>', 1.5]
};
function tp3dPieceIcons(names) {
    return '<span class="upgrade-icons">' + names.map(function(name) {
        var icon = TP3D_PIECE_ICONS[name];
        return '<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="' + icon[2]
            + '" role="img" aria-label="' + icon[0] + '"><title>' + icon[0] + '</title>' + icon[1] + '</svg>';
    }).join('') + '</span>';
}
// [feature, free, premium, example image] -- true/false render as a
// check/dash; strings are HTML. The image (in trailprint3d.com's
// images/howto/, or one of the addon's own as 'folder/name': picker_server's
// /picture/) shows on hovering the "?" after the feature name.
var TP3D_UPGRADE_IMAGE_BASE = 'https://trailprint3d.com/images/howto/';
var TP3D_UPGRADE_ROWS = [
    ['GPX trails per map', '1', 'Multiple', 'PR_MultipleGPX.webp'],
    ['Shell & medal handles', false, true, 'PR_Plate.webp'],
    ['Jigsaw Puzzle Generator', tp3dPieceIcons(['square']), tp3dPieceIcons(['square', 'hex', 'radial']), 'PR_Jigzaw.webp'],
    ['Multi Tile Generator', false, true, 'PR_Multitile.webp'],
    ['Sliding Puzzle Generator', false, true, 'PR_Sliding.webp'],
    ['Draw your own GPX', false, true, 'draw/gpx'],
    ['Draw your own elements', false, true, 'draw/element'],
    ['Support Development', false, true]
];
// *mapsGenerated*: set when opened for the every-100-generations support
// prompt (see below) -- adds a thank-you note above the comparison.
// *owned*: opened from a premium page's badge.
// *about*: 'gpx' | 'element' when opened with the Map Generator's Draw GPX or
// Draw Element button -- shows above the comparison what it does.
var TP3D_UPGRADE_ABOUT = {
    gpx: { picture: 'draw/gpx', alt: 'A trail drawn along the paths on the map',
        text: '<b>Draw your own trails.</b> Click along the way and the line follows the paths, or draw it freely. Then print it like any GPX trail.' },
    element: { picture: 'draw/element', alt: 'A lake, forests and buildings drawn on the map',
        text: '<b>Draw your own map elements.</b> Forests, lakes, rivers, roads, buildings and more, with straight lines, curves or freehand. They are printed like those of the map.' }
};
function tp3dShowUpgradePanel(mapsGenerated, owned, about) {
    var modal = document.getElementById('tp3dUpgrade');
    if (!modal) {
        function cell(value) {
            if (value === true) return '<td class="upgrade-yes" aria-label="Included">✓</td>';
            if (value === false) return '<td class="upgrade-no" aria-label="Not included">–</td>';
            return '<td>' + value + '</td>';
        }
        modal = document.createElement('div');
        modal.id = 'tp3dUpgrade';
        modal.className = 'tp3d-modal';
        modal.innerHTML = '<div class="tp3d-modal-box upgrade-box"><div class="modal-header">'
            + '<span class="upgrade-title">Upgrade to Premium</span><button type="button" class="tp3d-modal-close-btn" title="Close">×</button></div>'
            + '<div class="upgrade-draw" hidden><img width="720" height="405" alt=""><p></p></div>'
            + '<p class="upgrade-thanks" hidden></p>'
            + '<p class="upgrade-intro upgrade-lead">Premium unlocks every generator and tool in TrailPrint3D, and supports its development.</p>'
            + '<table class="upgrade-table"><thead><tr><th scope="col">Feature</th><th scope="col">Free</th>'
            + '<th scope="col" class="upgrade-premium-col">Premium</th></tr></thead><tbody>'
            + TP3D_UPGRADE_ROWS.map(function(row) {
                var hint = row[3]
                    ? '<button type="button" class="preview-btn upgrade-preview-btn" data-preview-hover data-preview-img="'
                        + (row[3].indexOf('/') > 0 ? tp3dPictureUrl(row[3]) + '" data-preview-caption="Map: © OpenStreetMap contributors' : TP3D_UPGRADE_IMAGE_BASE + row[3]) + '" aria-label="Show an example: ' + row[0].replace(/&/g, '&amp;') + '">?</button>'
                    : '';
                return '<tr><th scope="row"><span class="upgrade-feature">' + row[0] + hint + '</span></th>'
                    + cell(row[1]) + cell(row[2]) + '</tr>';
            }).join('')
            + '</tbody></table>'
            + '<div class="upgrade-get"><p class="upgrade-intro">Download the Premium version from either link below and install it in Blender '
            + 'the same way as the free version.</p>'
            + '<div class="upgrade-links">'
            + TP3D_UPGRADE_LINKS.map(function(link) {
                return '<a class="btn-send upgrade-link" href="' + link.url + '" target="_blank" rel="noopener">' + link.label + '</a>';
            }).join('')
            + '</div></div>'
            + '<div class="upgrade-login" hidden><div class="upgrade-login-row upgrade-login-active"><span class="upgrade-login-msg ok">★ Premium active</span>'
            + '<button type="button" class="btn-import" data-action="logout">Log out</button></div>'
            + '<p class="upgrade-login-msg upgrade-login-note" role="status" hidden></p>'
            + '<div class="upgrade-login-again" hidden><div class="upgrade-login-row">'
            + '<button type="button" class="btn-import" data-action="login">Log in with Patreon</button>'
            + '<button type="button" class="btn-import" data-action="login_thangs">Log in with Thangs</button></div>'
            + '<a class="upgrade-login-msg" href="' + TP3D_UPGRADE_LINKS[1].url + '" target="_blank" rel="noopener">Bought once on Thangs? Download it there</a>'
            + '</div></div></div>';
        modal.querySelectorAll('.upgrade-login [data-action]').forEach(function(button) {
            button.addEventListener('click', function() { tp3dPremiumLogin(modal, button.dataset.action); });
        });
        modal.querySelector('.tp3d-modal-close-btn').addEventListener('click', function() { modal.classList.remove('open'); });
        modal.addEventListener('click', function(event) {
            if (event.target === modal) modal.classList.remove('open');
        });
        document.body.appendChild(modal);
    }
    modal.querySelector('.upgrade-title').textContent = owned ? 'TrailPrint3D Premium' : 'Upgrade to Premium';
    modal.querySelector('.upgrade-lead').textContent = owned
        ? 'Premium is active: every generator and tool in TrailPrint3D is unlocked. Thank you for supporting its development!'
        : 'Premium unlocks every generator and tool in TrailPrint3D, and supports its development.';
    modal.querySelector('.upgrade-get').hidden = !!owned;
    var draw = modal.querySelector('.upgrade-draw'), shown = TP3D_UPGRADE_ABOUT[about];
    draw.hidden = !shown;
    if (shown) {
        draw.querySelector('img').src = tp3dPictureUrl(shown.picture);
        draw.querySelector('img').alt = shown.alt;
        draw.querySelector('p').innerHTML = shown.text + ' <small>Map: © OpenStreetMap contributors</small>';
    }
    var thanks = modal.querySelector('.upgrade-thanks');
    thanks.hidden = !mapsGenerated;
    if (mapsGenerated) {
        thanks.innerHTML = 'You\'ve generated <strong>' + Number(mapsGenerated).toLocaleString('en-US')
            + ' maps</strong> with TrailPrint3D, so it looks like you\'re enjoying it! 🎉 '
            + 'If you\'d like to support its development, getting Premium is the best way to do it.';
    }
    modal.classList.add('open');
    tp3dPremiumLogin(modal);
}
// Log out in the window behind "✓ Premium", as in the web app -- and, once
// logged out, log in again with Patreon or Thangs (premium_switch.py). Blender
// picks the version when it starts, so both count from its next start on.
// *action*: 'logout' | 'login' | 'login_thangs', or nothing to only show the
// current state. While a login waits for the browser, the state is asked again
// every 2 seconds; the buttons stay usable, a new login replaces the waiting one.
var tp3dPremiumPoll = null;
function tp3dPremiumLogin(modal, action) {
    if (typeof PORT === 'undefined') return;
    clearTimeout(tp3dPremiumPoll);
    var box = modal.querySelector('.upgrade-login');
    var note = box.querySelector('.upgrade-login-note');
    var buttons = box.querySelectorAll('[data-action]');
    function show(text, isError) {
        note.textContent = text;
        note.hidden = !text;
        note.classList.toggle('error', !!isError);
    }
    function enable(on) { buttons.forEach(function(button) { button.disabled = !on; }); }
    // An answer that a newer click has overtaken is dropped.
    var turn = box.tp3dTurn = (box.tp3dTurn || 0) + 1;
    if (action) enable(false);
    fetch('http://127.0.0.1:' + PORT + '/premium_state', action
        ? { method: 'POST', body: JSON.stringify({ action: action }) }
        : { cache: 'no-store' })
        .then(function(r) { return r.json(); })
        .then(function(state) {
            if (turn !== box.tp3dTurn) return;
            enable(true);
            box.hidden = !state.installed;
            // "Premium is active" or "Upgrade": neither fits while logged out.
            modal.querySelector('.upgrade-lead').hidden = state.installed && state.loggedOut;
            box.querySelector('.upgrade-login-active').hidden = !state.running || state.loggedOut;
            box.querySelector('.upgrade-login-again').hidden = !state.loggedOut;
            if (state.error) show('That did not work. Please try again.', true);
            else if (!state.loggedOut) show(state.running ? '' : 'Premium is switched on when Blender is restarted.');
            else if (state.login === 'waiting') show('Waiting for the login in your browser...');
            else if (state.login === 'not_patron') show(state.service === 'Thangs'
                ? 'This Thangs account has no active Premium membership.'
                : 'This Patreon account has no active Premium membership.', true);
            else if (state.login === 'error' || state.login === 'timeout') show('The login did not work. Please try again.', true);
            else if (state.running) show('Logged out. Premium features stay available until Blender is restarted.');
            else show('Premium is installed, but you are logged out.');
            if (state.loggedOut && state.login === 'waiting' && modal.classList.contains('open')) {
                tp3dPremiumPoll = setTimeout(function() { tp3dPremiumLogin(modal); }, 2000);
            }
        })
        .catch(function() {
            if (turn !== box.tp3dTurn) return;
            enable(true);
            if (action) show('That did not work. Please try again.', true);
        });
}
document.addEventListener('click', function(event) {
    if (!event.target.closest) return;
    var upgrade = event.target.closest('[data-upgrade-panel]');
    if (upgrade) tp3dShowUpgradePanel(0, false, upgrade.dataset.upgradePanel);
    else if (event.target.closest('[data-premium-panel]')) tp3dShowUpgradePanel(0, true);
});

// Every 100 generations (free version only) the pages with an Upgrade button
// open the panel once with the thank-you note. Blender decides and records
// it (picker_server.claim_support_prompt), so each milestone shows once.
// Waits until no tutorial or other dialog is on screen.
(function() {
    function start() {
        if (typeof PORT === 'undefined' || !document.querySelector('[data-upgrade-panel]')) return;
        fetch('http://127.0.0.1:' + PORT + '/support_prompt', { cache: 'no-store' })
            .then(function(r) { return r.json(); })
            .then(function(data) {
                if (!data || !(data.count > 0)) return;
                var waited = 0;
                (function show() {
                    var busy = document.querySelector('#tp3dTutorial.active, .tp3d-modal.open');
                    // Re-check 4x a second; give up after 3 minutes rather
                    // than pop up mid-task.
                    if (busy && waited < 720) { waited++; setTimeout(show, 250); return; }
                    if (!busy) tp3dShowUpgradePanel(data.count);
                }());
            })
            .catch(function() {});
    }
    // A short delay so the page's own first dialogs (tutorial offer,
    // export-folder guide) get to open first and the prompt waits for them.
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function() { setTimeout(start, 300); });
    else setTimeout(start, 300);
}());

// Small self-dismissing note -- for hints that shouldn't block the page the
// way tp3dAlert does (e.g. clicking a Premium-only option in the free
// version). Shown just below *anchor* when given (kept inside the window),
// else at the bottom centre; never takes clicks.
var tp3dToastTimer = null;
function tp3dToast(message, anchor) {
    var toast = document.getElementById('tp3dToast');
    if (!toast) {
        toast = document.createElement('div');
        toast.id = 'tp3dToast';
        toast.className = 'tp3d-toast';
        toast.setAttribute('role', 'status');
        document.body.appendChild(toast);
    }
    toast.textContent = message;
    toast.style.left = '';
    toast.style.top = '';
    toast.classList.toggle('anchored', !!anchor);
    toast.classList.add('show');
    if (anchor) {
        var rect = anchor.getBoundingClientRect();
        var width = toast.offsetWidth;
        var left = rect.left + rect.width / 2 - width / 2;
        left = Math.max(8, Math.min(left, window.innerWidth - width - 8));
        toast.style.left = left + 'px';
        toast.style.top = (rect.bottom + 6) + 'px';
    }
    clearTimeout(tp3dToastTimer);
    tp3dToastTimer = setTimeout(function() { toast.classList.remove('show'); }, 3000);
}

// Image hint for controls outside the Settings popup (which has its own
// preview panel) -- e.g. the sidebar's Resolution/Size. Any button with
// data-preview-img="url" (and optionally data-preview-caption) opens a small
// floating card next to it; a click anywhere else, Escape, or the same button
// again closes it.
function tp3dToggleImagePopover(anchor) {
    var pop = document.getElementById('tp3dImagePopover');
    if (pop && pop.classList.contains('open') && pop.tp3dAnchor === anchor) {
        tp3dCloseImagePopover();
        return;
    }
    tp3dOpenImagePopover(anchor);
}
// *hover*: opened by pointing at / focusing a data-preview-hover button --
// the card then ignores the mouse, so it can't cover its own "?" and make
// the pointer "leave" it (which would close and reopen it in a loop).
function tp3dOpenImagePopover(anchor, hover) {
    var pop = document.getElementById('tp3dImagePopover');
    if (!pop) {
        pop = document.createElement('div');
        pop.id = 'tp3dImagePopover';
        pop.className = 'tp3d-img-popover';
        pop.setAttribute('role', 'dialog');
        document.body.appendChild(pop);
    }
    pop.innerHTML = '';
    var img = document.createElement('img');
    img.src = anchor.dataset.previewImg;
    img.alt = 'Preview';
    pop.appendChild(img);
    if (anchor.dataset.previewCaption) {
        var caption = document.createElement('div');
        caption.className = 'tp3d-img-popover-caption';
        caption.textContent = anchor.dataset.previewCaption;
        pop.appendChild(caption);
    }
    pop.tp3dAnchor = anchor;
    pop.classList.toggle('hover', !!hover);
    pop.classList.add('open');
    // Right of the "?" (the sidebar sits on the left), kept inside the window;
    // re-placed once the image knows its height.
    function place() {
        var rect = anchor.getBoundingClientRect();
        var left = Math.min(rect.right + 12, window.innerWidth - pop.offsetWidth - 8);
        var top = Math.min(Math.max(8, rect.top - 12), window.innerHeight - pop.offsetHeight - 8);
        pop.style.left = Math.max(8, left) + 'px';
        pop.style.top = Math.max(8, top) + 'px';
    }
    place();
    img.addEventListener('load', place);
}
function tp3dCloseImagePopover() {
    var pop = document.getElementById('tp3dImagePopover');
    if (pop) pop.classList.remove('open');
}
document.addEventListener('click', function(event) {
    var btn = event.target.closest && event.target.closest('[data-preview-img]');
    if (btn) {
        event.preventDefault();
        event.stopPropagation();
        // A hover "?" is already open by the time it's clicked (and a tap
        // fires mouseover first) -- a click keeps it open instead of
        // toggling it shut; tapping elsewhere closes it.
        if (btn.hasAttribute('data-preview-hover')) tp3dOpenImagePopover(btn, true);
        else tp3dToggleImagePopover(btn);
    } else if (!(event.target.closest && event.target.closest('#tp3dImagePopover'))) {
        tp3dCloseImagePopover();
    }
});
document.addEventListener('keydown', function(event) {
    if (event.key === 'Escape') tp3dCloseImagePopover();
});
// data-preview-hover buttons (e.g. the Upgrade panel's feature rows) open on
// hover / keyboard focus too, and close again when left.
(function() {
    function hoverAnchor(node) {
        return node && node.closest ? node.closest('[data-preview-img][data-preview-hover]') : null;
    }
    function openFor(event) {
        var anchor = hoverAnchor(event.target);
        if (!anchor) return;
        var pop = document.getElementById('tp3dImagePopover');
        if (!(pop && pop.classList.contains('open') && pop.tp3dAnchor === anchor)) tp3dOpenImagePopover(anchor, true);
    }
    function closeFor(event) {
        var anchor = hoverAnchor(event.target);
        if (!anchor || anchor.contains(event.relatedTarget)) return;
        var pop = document.getElementById('tp3dImagePopover');
        if (pop && pop.tp3dAnchor === anchor) tp3dCloseImagePopover();
    }
    document.addEventListener('mouseover', openFor);
    document.addEventListener('focusin', openFor);
    document.addEventListener('mouseout', closeFor);
    document.addEventListener('focusout', closeFor);
}());

(function() {
    var dialogSelector = '.tp3d-modal';
    var toggleSelector = 'button.shape-btn, button.shape-toggle-btn, button.element-mode-btn, button.source-switch-btn, button[data-element-toggle]';
    var stack = [];
    var inertElements = new Map();
    var nextId = 0;
    var scheduled = false;

    function visible(element) {
        return !element.disabled && !element.closest('[inert]') && element.getClientRects().length > 0;
    }

    function focusable(dialog) {
        return Array.from(dialog.querySelectorAll('button, input, select, textarea, a[href], summary, [tabindex]'))
            .filter(function(element) { return element.tabIndex >= 0 && visible(element); });
    }

    function prepare(root) {
        if (!(root instanceof Element)) return;
        var elements = [root].concat(Array.from(root.querySelectorAll('button, input, select, ' + dialogSelector)));
        elements.forEach(function(element) {
            if (element.matches(dialogSelector)) {
                element.setAttribute('role', 'dialog');
                element.setAttribute('aria-modal', 'true');
                element.tabIndex = -1;
                var title = element.querySelector('.modal-header span');
                if (title && !element.hasAttribute('aria-labelledby')) {
                    if (!title.id) title.id = 'tp3dDialogTitle' + (++nextId);
                    element.setAttribute('aria-labelledby', title.id);
                }
            }
            if (element.matches('button') && !element.hasAttribute('aria-label')
                && (!element.textContent.trim() || element.matches('.shape-toggle-btn')) && element.title) {
                element.setAttribute('aria-label', element.title);
            }
            if (element.matches('button.tp3d-modal-close-btn')) {
                element.setAttribute('aria-label', element.title || 'Close');
            }
            if (element.matches('input:not([type=hidden]):not([type=file]), select') && !element.hasAttribute('aria-label')) {
                var row = element.closest('.field-row, .adv-field-row, .card-field');
                var label = row && row.querySelector('label');
                if (element.id && label && !label.htmlFor && row.querySelectorAll('input, select').length === 1) {
                    label.htmlFor = element.id;
                } else if (!element.labels || !element.labels.length) {
                    var name = element.id === 'resolutionSlider' ? 'Terrain mesh resolution'
                        : element.id === 'subdivisionSlider' ? 'Segments'
                        : element.id === 'tileSpacing' ? 'Tile spacing'
                        : element.id === 'latInput' ? 'Latitude'
                        : element.id === 'lonInput' ? 'Longitude'
                        : element.id === 'citySearchInput' ? 'Location'
                        : element.id === 'textValue' ? 'Text'
                        : null;
                    element.setAttribute('aria-label', name || element.title || (label && label.textContent.trim()) || element.placeholder || 'Value');
                }
            }
            if (element.matches(toggleSelector)) {
                element.setAttribute('aria-pressed', String(element.classList.contains('active') || element.classList.contains('enabled')));
            }
        });
    }

    function restoreBackground() {
        inertElements.forEach(function(value, element) { element.inert = value; });
        inertElements.clear();
    }

    function syncDialogs() {
        scheduled = false;
        restoreBackground();
        var closed = stack.filter(function(entry) { return !entry.modal.isConnected || !entry.modal.classList.contains('open'); });
        stack = stack.filter(function(entry) { return entry.modal.isConnected && entry.modal.classList.contains('open'); });
        if (closed.length) {
            var returnTo = closed[closed.length - 1].returnTo;
            if (returnTo && returnTo.isConnected && visible(returnTo)) returnTo.focus();
        }
        document.querySelectorAll(dialogSelector).forEach(function(modal) {
            if (modal.classList.contains('open') && !stack.some(function(entry) { return entry.modal === modal; })) {
                prepare(modal);
                stack.push({ modal: modal, returnTo: document.activeElement });
                if (!modal.contains(document.activeElement)) (focusable(modal)[0] || modal).focus();
            }
        });
        if (!stack.length || document.querySelector('#tp3dTutorial.active')) return;
        var top = stack[stack.length - 1].modal;
        // A text dialog lives inside the 3D workspace; inert only siblings
        // along its ancestor chain, never an ancestor of the dialog itself.
        var branch = top;
        while (branch.parentElement) {
            Array.from(branch.parentElement.children).forEach(function(sibling) {
                if (sibling === branch || sibling.matches('script, style, #tp3dTutorial')) return;
                inertElements.set(sibling, sibling.inert);
                sibling.inert = true;
            });
            if (branch.parentElement === document.body) break;
            branch = branch.parentElement;
        }
    }

    function scheduleDialogs() {
        if (scheduled) return;
        scheduled = true;
        queueMicrotask(syncDialogs);
    }

    document.addEventListener('keydown', function(event) {
        if (!stack.length || document.querySelector('#tp3dTutorial.active')) return;
        var top = stack[stack.length - 1].modal;
        if (event.key === 'Escape') {
            event.preventDefault();
            event.stopImmediatePropagation();
            top.classList.remove('open');
        } else if (event.key === 'Tab') {
            var items = focusable(top);
            var first = items[0] || top;
            var last = items[items.length - 1] || top;
            if (!items.length || !top.contains(document.activeElement) || (event.shiftKey && document.activeElement === first)) {
                event.preventDefault();
                (event.shiftKey ? last : first).focus();
            } else if (!event.shiftKey && document.activeElement === last) {
                event.preventDefault();
                first.focus();
            }
        }
    }, true);

    function init() {
        prepare(document.body);
        var observer = new MutationObserver(function(records) {
            records.forEach(function(record) {
                if (record.type === 'childList') {
                    record.addedNodes.forEach(prepare);
                    if (Array.from(record.addedNodes).concat(Array.from(record.removedNodes)).some(function(node) {
                        return node instanceof Element && (node.matches(dialogSelector) || node.querySelector(dialogSelector));
                    })) scheduleDialogs();
                } else if (record.target.matches(dialogSelector + ', #tp3dTutorial')) {
                    scheduleDialogs();
                } else if (record.target.matches(toggleSelector)) {
                    record.target.setAttribute('aria-pressed', String(record.target.classList.contains('active') || record.target.classList.contains('enabled')));
                }
            });
        });
        observer.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['class'] });
        syncDialogs();
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();

    // macOS keeps the browser running in the Dock after its last window closes.
    var pickerPage = document.querySelector('meta[name="tp3d-picker-page"]');
    if (pickerPage && navigator.sendBeacon) {
        window.addEventListener('pagehide', function(event) {
            if (!event.persisted) navigator.sendBeacon('http://127.0.0.1:' + pickerPage.dataset.port + '/', pickerPage.content);
        });
    }
})();

// Generator switcher: the header's generator name ("Map Generator", ...)
// becomes a button that opens a panel of every generator, as a grid of
// square tiles with an icon each. Picking one asks Blender to open it in
// this same window (POST /switch_generator, picker_server.
// process_generator_switch) and then goes to its page.
var TP3D_GENERATOR_ICONS = (function() {
    function svg(body) {
        return '<svg viewBox="0 0 48 48" width="44" height="44" fill="none" stroke="currentColor" stroke-width="2.2" '
            + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + '</svg>';
    }
    return {
        // A framed mountain with a trail.
        map_generator: svg('<rect x="5" y="7" width="38" height="34" rx="3"/>'
            + '<path d="M8 36 L19 19 L26 28 L31 22 L40 36"/>'
            + '<path d="M14 36 C18 33 20 34 23 31 S29 29 33 27" stroke-dasharray="2.5 2.5"/>'),
        // A 2 x 2 block of tiles with the mountain running across.
        map_picker: svg('<rect x="5" y="5" width="18" height="18" rx="2"/><rect x="25" y="5" width="18" height="18" rx="2"/>'
            + '<rect x="5" y="25" width="18" height="18" rx="2"/><rect x="25" y="25" width="18" height="18" rx="2"/>'
            + '<path d="M8 39 L15 30 L19 35"/><path d="M28 39 L34 30 L40 39"/>'),
        // A jigsaw piece.
        puzzle_configurator: svg('<path d="M9 13 H18 C18 9 20 7 23 7 S28 9 28 13 H37 V22 C41 22 43 24 43 27 S41 32 37 32 V41 H28 '
            + 'C28 37 26 35 23 35 S18 37 18 41 H9 V32 C13 32 15 30 15 27 S13 22 9 22 Z"/>'),
        // A 3 x 3 sliding puzzle with one empty slot.
        sliding_puzzle_configurator: svg('<rect x="5" y="5" width="11" height="11" rx="1.5"/><rect x="18.5" y="5" width="11" height="11" rx="1.5"/>'
            + '<rect x="32" y="5" width="11" height="11" rx="1.5"/><rect x="5" y="18.5" width="11" height="11" rx="1.5"/>'
            + '<rect x="18.5" y="18.5" width="11" height="11" rx="1.5"/><rect x="5" y="32" width="11" height="11" rx="1.5"/>'
            + '<rect x="18.5" y="32" width="11" height="11" rx="1.5"/><rect x="32" y="32" width="11" height="11" rx="1.5"/>'
            + '<path d="M34 24 H41 M38 21 L41 24 L38 27" stroke-width="1.8"/>'),
        // A medal on its ribbon.
        medal_holder_generator: svg('<path d="M16 5 L22 20 M32 5 L26 20"/><path d="M13 5 H20 M28 5 H35"/>'
            + '<circle cx="24" cy="31" r="11"/><path d="M24 25 L25.8 28.6 L29.7 29.1 L26.9 31.8 L27.5 35.7 L24 33.9 L20.5 35.7 '
            + 'L21.1 31.8 L18.3 29.1 L22.2 28.6 Z" stroke-width="1.6"/>'),
        // A plate with the map's recess and a text line.
        backplate_generator: svg('<rect x="5" y="7" width="38" height="34" rx="4"/><rect x="11" y="12" width="26" height="18" rx="2"/>'
            + '<path d="M13 27 L20 19 L25 24 L29 20 L35 27"/><path d="M16 36 H32"/>'),
        // A wand with sparkles.
        post_process_generator: svg('<path d="M8 40 L30 18"/><path d="M27 15 L33 21"/>'
            + '<path d="M36 6 V12 M33 9 H39"/><path d="M41 21 V25 M39 23 H43"/><path d="M20 7 V11 M18 9 H22"/>'),
    };
})();

(function() {
    function switchTo(target, done, from) {
        fetch('/switch_generator', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: target, from: from || '' })
        })
            .then(function(r) { return r.json(); })
            .then(function(reply) {
                if (reply && reply.ok && reply.next_url) {
                    window.location.replace(reply.next_url);
                    return;
                }
                done();
                tp3dAlert((reply && reply.message) || 'Could not open that generator.', 'Generators');
            })
            .catch(function() {
                done();
                tp3dAlert('Could not reach Blender — is it still running?', 'Generators');
            });
    }

    function buildPanel(menu) {
        var modal = document.createElement('div');
        modal.className = 'tp3d-modal tp3d-generator-panel';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-label', 'Generators');
        modal.innerHTML = '<div class="tp3d-modal-box"><div class="modal-header"><span>Generators</span>'
            + '<button type="button" class="tp3d-modal-close-btn" aria-label="Close">×</button></div>'
            + '<div class="tp3d-generator-grid"></div>'
            + '<div class="tp3d-library"><div class="tp3d-library-head"><span>My Maps</span>'
            + '<span class="tp3d-library-folder"></span></div><div class="tp3d-library-grid"></div></div></div>';
        var grid = modal.querySelector('.tp3d-generator-grid');
        function close() { modal.classList.remove('open'); }
        modal.tp3dLoadLibrary = function() { loadLibrary(modal); };
        menu.items.forEach(function(item) {
            var tile = document.createElement('button');
            tile.type = 'button';
            tile.className = 'tp3d-generator-tile' + (item.id === menu.current ? ' current' : '');
            tile.innerHTML = (TP3D_GENERATOR_ICONS[item.id] || '') + '<span></span>';
            tile.querySelector('span').textContent = item.label;
            if (item.id === menu.current) tile.setAttribute('aria-current', 'page');
            tile.addEventListener('click', function() {
                if (item.id === menu.current) { close(); return; }
                grid.querySelectorAll('.tp3d-generator-tile').forEach(function(t) { t.disabled = true; });
                tile.classList.add('busy');
                switchTo(item.id, function() {
                    grid.querySelectorAll('.tp3d-generator-tile').forEach(function(t) { t.disabled = false; });
                    tile.classList.remove('busy');
                });
            });
            grid.appendChild(tile);
        });
        modal.querySelector('.tp3d-modal-close-btn').addEventListener('click', close);
        modal.addEventListener('click', function(e) { if (e.target === modal) close(); });
        document.addEventListener('keydown', function(e) {
            if (e.key === 'Escape' && modal.classList.contains('open')) close();
        });
        document.body.appendChild(modal);
        return modal;
    }

    // ── My Maps: every generated map, saved by Blender into the library
    // folder (library.py). Click one to open it in Post-processing.
    function formatSize(bytes) {
        return bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(bytes / 1024)) + ' KB';
    }
    function formatDate(seconds) {
        var d = new Date(seconds * 1000);
        return d.toLocaleDateString() + ' ' + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    }
    // What made each saved map (library.py's "kind", the generation
    // collection's tp3d_generation) -- its badge, label and filter chip, in
    // the filter row's order. An older map without a kind gets none of
    // them and is only listed under "All".
    var LIBRARY_KINDS = [
        { kind: 'map', label: 'Map', icon: 'map_generator', color: '#3d8fe0' },
        { kind: 'multitile', label: 'Multi-tile Map', icon: 'map_picker', color: '#22a597' },
        { kind: 'puzzle', label: 'Jigsaw Puzzle', icon: 'puzzle_configurator', color: '#e0912b' },
        { kind: 'sliding_puzzle', label: 'Sliding Puzzle', icon: 'sliding_puzzle_configurator', color: '#a463d6' },
        { kind: 'medal_holder', label: 'Medal Holder', icon: 'medal_holder_generator', color: '#d9534f' },
        { kind: 'backplate', label: 'Backplate', icon: 'backplate_generator', color: '#7d8fa6' },
    ];
    function libraryKind(kind) {
        for (var i = 0; i < LIBRARY_KINDS.length; i++) if (LIBRARY_KINDS[i].kind === kind) return LIBRARY_KINDS[i];
        return null;
    }
    // Filter chips above the grid: "All" plus one per kind the library
    // holds (with its count); hidden while there is only one kind.
    function buildLibraryFilter(modal, maps) {
        var grid = modal.querySelector('.tp3d-library-grid');
        var bar = modal.querySelector('.tp3d-library-filter');
        if (!bar) {
            bar = document.createElement('div');
            bar.className = 'tp3d-library-filter';
            bar.setAttribute('role', 'group');
            bar.setAttribute('aria-label', 'Filter My Maps by type');
            grid.before(bar);
        }
        bar.innerHTML = '';
        var counts = {};
        maps.forEach(function(m) { counts[m.kind] = (counts[m.kind] || 0) + 1; });
        var present = LIBRARY_KINDS.filter(function(k) { return counts[k.kind]; });
        // A filter whose last map was deleted falls back to All.
        if (modal.tp3dLibraryFilter && !counts[modal.tp3dLibraryFilter]) modal.tp3dLibraryFilter = '';
        var active = modal.tp3dLibraryFilter || '';
        bar.hidden = present.length < 2;
        if (bar.hidden) { modal.tp3dLibraryFilter = ''; return ''; }
        function chip(kind, label, count, color) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'tp3d-library-chip' + (kind === active ? ' active' : '');
            b.setAttribute('aria-pressed', kind === active ? 'true' : 'false');
            if (color) {
                b.style.setProperty('--kind-color', color);
                var dot = document.createElement('span');
                dot.className = 'tp3d-library-chip-dot';
                b.appendChild(dot);
            }
            b.appendChild(document.createTextNode(label + ' '));
            var n = document.createElement('span');
            n.className = 'tp3d-library-chip-count';
            n.textContent = count;
            b.appendChild(n);
            b.addEventListener('click', function(e) {
                e.stopPropagation();
                if (kind === active) return;
                modal.tp3dLibraryFilter = kind;
                modal.tp3dLibraryPage = 0;
                loadLibrary(modal);
            });
            bar.appendChild(b);
        }
        chip('', 'All', maps.length, '');
        present.forEach(function(k) { chip(k.kind, k.label, counts[k.kind], k.color); });
        return active;
    }
    function libraryRequest(path, id) {
        return fetch(path, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: id })
        }).then(function(r) { return r.json(); });
    }
    function loadLibrary(modal) {
        var grid = modal.querySelector('.tp3d-library-grid');
        var folder = modal.querySelector('.tp3d-library-folder');
        grid.innerHTML = '<div class="tp3d-library-note">Loading…</div>';
        fetch('/library', { cache: 'no-store' })
            .then(function(r) { return r.json(); })
            .then(function(data) {
                var maps = (data && data.maps) || [];
                folder.textContent = data && data.folder ? data.folder : '';
                folder.title = folder.textContent;
                grid.innerHTML = '';
                // A holder with data-page-size (Post-processing's corner
                // panel) shows that many maps a page, with a pager below.
                var pageSize = parseInt(modal.getAttribute('data-page-size'), 10) || 0;
                var pager = modal.querySelector('.tp3d-library-pager');
                if (pageSize && !pager) {
                    pager = document.createElement('div');
                    pager.className = 'tp3d-library-pager';
                    grid.after(pager);
                }
                if (pager) { pager.innerHTML = ''; pager.hidden = true; }
                var filterKind = buildLibraryFilter(modal, maps);
                if (!maps.length) {
                    grid.innerHTML = '<div class="tp3d-library-note">Nothing saved yet — every map you generate shows up here.</div>';
                    return;
                }
                var listed = filterKind ? maps.filter(function(m) { return m.kind === filterKind; }) : maps;
                var shown = listed;
                if (pageSize) {
                    var pages = Math.ceil(listed.length / pageSize);
                    var page = Math.min(Math.max(modal.tp3dLibraryPage || 0, 0), pages - 1);
                    modal.tp3dLibraryPage = page;
                    shown = listed.slice(page * pageSize, (page + 1) * pageSize);
                    if (pages > 1) {
                        pager.hidden = false;
                        var pageBtn = function(label, n, title, current) {
                            var b = document.createElement('button');
                            b.type = 'button';
                            b.textContent = label;
                            b.title = title;
                            if (current) { b.className = 'current'; b.setAttribute('aria-current', 'page'); }
                            if (n < 0 || n >= pages || current) b.disabled = true;
                            else b.addEventListener('click', function(e) {
                                e.stopPropagation();
                                modal.tp3dLibraryPage = n;
                                loadLibrary(modal);
                            });
                            return b;
                        };
                        pager.appendChild(pageBtn('‹', page - 1, 'Previous page'));
                        // Every page number when there are few, else the first,
                        // last and the ones around the current page.
                        var last = -1;
                        for (var i = 0; i < pages; i++) {
                            if (pages > 7 && i > 0 && i < pages - 1 && Math.abs(i - page) > 1) continue;
                            if (last >= 0 && i - last > 1) {
                                var gap = document.createElement('span');
                                gap.className = 'tp3d-library-pager-gap';
                                gap.textContent = '…';
                                pager.appendChild(gap);
                            }
                            pager.appendChild(pageBtn(String(i + 1), i, 'Page ' + (i + 1), i === page));
                            last = i;
                        }
                        pager.appendChild(pageBtn('›', page + 1, 'Next page'));
                    }
                }
                shown.forEach(function(m) {
                    var tile = document.createElement('div');
                    tile.className = 'tp3d-library-tile';
                    tile.tabIndex = 0;
                    tile.setAttribute('role', 'button');
                    tile.title = 'Open ' + m.name + ' in Post-processing';
                    var kind = libraryKind(m.kind);
                    var pic = document.createElement('div');
                    pic.className = 'tp3d-library-pic';
                    if (m.thumb) {
                        var img = document.createElement('img');
                        img.alt = '';
                        img.loading = 'lazy';
                        img.src = '/library_thumb?id=' + encodeURIComponent(m.id) + '&t=' + Math.round(m.modified);
                        pic.appendChild(img);
                    } else {
                        pic.innerHTML = TP3D_GENERATOR_ICONS[kind ? kind.icon : 'map_generator'];
                    }
                    if (kind) {
                        tile.classList.add('has-kind');
                        tile.style.setProperty('--kind-color', kind.color);
                    }
                    var name = document.createElement('div');
                    name.className = 'tp3d-library-name';
                    name.textContent = m.name;
                    var meta = document.createElement('div');
                    meta.className = 'tp3d-library-meta';
                    if (kind) {
                        var kindLabel = document.createElement('span');
                        kindLabel.className = 'tp3d-library-kind';
                        kindLabel.style.setProperty('--kind-color', kind.color);
                        kindLabel.textContent = kind.label;
                        meta.append(kindLabel);
                    }
                    meta.append(formatDate(m.modified) + ' · ' + formatSize(m.size));
                    var del = document.createElement('button');
                    del.type = 'button';
                    del.className = 'tp3d-library-del';
                    del.title = 'Delete from My Maps';
                    del.setAttribute('aria-label', 'Delete ' + m.name + ' from My Maps');
                    del.textContent = '×';
                    var ren = document.createElement('button');
                    ren.type = 'button';
                    ren.className = 'tp3d-library-del tp3d-library-ren';
                    ren.title = 'Rename';
                    ren.setAttribute('aria-label', 'Rename ' + m.name);
                    ren.textContent = '✎';
                    tile.append(pic, name, meta, ren, del);
                    ren.addEventListener('click', function(e) {
                        e.stopPropagation();
                        var input = document.createElement('input');
                        input.type = 'text';
                        input.className = 'tp3d-library-rename';
                        input.maxLength = 60;
                        input.value = m.name;
                        name.replaceWith(input);
                        input.focus();
                        input.select();
                        var done = false;
                        function finish(save) {
                            if (done) return;
                            done = true;
                            var wanted = input.value.trim();
                            input.replaceWith(name);
                            if (!save || !wanted || wanted === m.name) return;
                            name.textContent = wanted;
                            fetch('/library_rename', {
                                method: 'POST', headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ id: m.id, name: wanted })
                            }).then(function(r) { return r.json(); }).then(function(reply) {
                                if (reply && reply.ok) { m.name = reply.name; name.textContent = reply.name; return; }
                                name.textContent = m.name;
                                tp3dAlert((reply && reply.message) || 'Could not rename that map.', 'My Maps');
                            }).catch(function() {
                                name.textContent = m.name;
                                tp3dAlert('Could not reach Blender — is it still running?', 'My Maps');
                            });
                        }
                        input.addEventListener('click', function(ev) { ev.stopPropagation(); });
                        input.addEventListener('keydown', function(ev) {
                            ev.stopPropagation();
                            if (ev.key === 'Enter') finish(true);
                            if (ev.key === 'Escape') finish(false);
                        });
                        input.addEventListener('blur', function() { finish(true); });
                    });
                    function open() {
                        if (tile.classList.contains('busy')) return;
                        // A page with unsaved work (Post-processing) can offer
                        // to save it first, or call the switch off (false).
                        var before = typeof window.tp3dBeforeOpenMap === 'function'
                            ? Promise.resolve(window.tp3dBeforeOpenMap(m)) : Promise.resolve(true);
                        before.then(function(go) { if (go) openNow(); });
                    }
                    function openNow() {
                        tile.classList.add('busy');
                        libraryRequest('/library_open', m.id).then(function(reply) {
                            if (reply && reply.ok && reply.next_url) { window.location.replace(reply.next_url); return; }
                            tile.classList.remove('busy');
                            tp3dAlert((reply && reply.message) || 'Could not open that map.', 'My Maps');
                        }).catch(function() {
                            tile.classList.remove('busy');
                            tp3dAlert('Could not reach Blender — is it still running?', 'My Maps');
                        });
                    }
                    tile.addEventListener('click', open);
                    tile.addEventListener('keydown', function(e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
                    del.addEventListener('click', function(e) {
                        e.stopPropagation();
                        tp3dConfirm('Delete "' + m.name + '" from My Maps? Its saved file is removed for good — a copy that is open in Blender stays there.',
                                    'Delete map', 'Delete', 'Keep').then(function(yes) {
                            if (!yes) return;
                            libraryRequest('/library_delete', m.id).then(function(reply) {
                                if (reply && reply.ok) {
                                    loadLibrary(modal);
                                    // The page may show that map (Post-processing's
                                    // Save button says "Saved" until it hears).
                                    if (typeof window.tp3dAfterLibraryDelete === 'function') window.tp3dAfterLibraryDelete(m.id);
                                    return;
                                }
                                tp3dAlert((reply && reply.message) || 'Could not delete that map.', 'My Maps');
                            }).catch(function() { tp3dAlert('Could not reach Blender — is it still running?', 'My Maps'); });
                        });
                    });
                    grid.appendChild(tile);
                });
            })
            .catch(function() {
                grid.innerHTML = '<div class="tp3d-library-note">Could not load My Maps.</div>';
            });
    }

    // Pages show the browser elsewhere too (Post-processing's top-right
    // corner): fills any element holding .tp3d-library-grid / -folder.
    window.tp3dLoadLibrary = loadLibrary;

    // Configuration / Model switch under the heading: a generator page
    // whose map is in Blender goes to it in Post-processing ("Model"), and
    // Post-processing goes back to the map's generator with the settings it
    // was made with ("Configuration" -- the page's own window.tp3dModeSwitch).
    // A generator page shows it even before it made a map: "Model" then
    // opens Post-processing on what's selected, or empty (load from My Maps).
    function buildModeSwitch(heading, menu) {
        var onModel = menu.current === 'post_process_generator';
        var page = window.tp3dModeSwitch || {};
        if (onModel && !page.available) return;
        var wrap = document.createElement('div');
        wrap.className = 'tp3d-mode-switch';
        wrap.setAttribute('role', 'group');
        wrap.setAttribute('aria-label', 'Configuration or model');
        function segment(label, active, title, go) {
            var b = document.createElement('button');
            b.type = 'button';
            b.textContent = label;
            b.title = title;
            b.className = active ? 'active' : '';
            b.setAttribute('aria-pressed', active ? 'true' : 'false');
            if (!active) {
                b.addEventListener('click', function() {
                    wrap.querySelectorAll('button').forEach(function(x) { x.disabled = true; });
                    b.classList.add('busy');
                    go(function() {
                        wrap.querySelectorAll('button').forEach(function(x) { x.disabled = false; });
                        b.classList.remove('busy');
                    });
                });
            }
            return b;
        }
        wrap.append(
            segment('Configuration', !onModel, 'The generator settings this map was made with', function(done) {
                if (typeof page.toConfiguration === 'function') page.toConfiguration(done); else done();
            }),
            segment('Model', onModel, onModel || menu.hasModel ? 'This map in Post-processing'
                : 'Open Post-processing (no map from this generator yet)', function(done) {
                switchTo('post_process_generator', done, menu.current);
            })
        );
        heading.after(wrap);
    }

    // Same invite as the Blender sidebar's Join Discord (operators.TP3D_OT_join_discord).
    var TP3D_DISCORD_URL = 'https://discord.gg/C67H9EJFbz';
    var TP3D_DISCORD_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M20.317 4.37a19.79 19.79 0 0 0-4.885-1.515.074.074 0 0 0-.079.037c-.21.375-.444.865-.608 1.25a18.27 18.27 0 0 0-5.487 0 12.64 12.64 0 0 0-.617-1.25.077.077 0 0 0-.079-.037A19.74 19.74 0 0 0 3.677 4.37a.07.07 0 0 0-.032.027C.533 9.046-.32 13.58.099 18.058a.082.082 0 0 0 .031.056 19.9 19.9 0 0 0 5.993 3.03.078.078 0 0 0 .084-.028c.462-.63.873-1.295 1.226-1.994a.076.076 0 0 0-.042-.106 13.1 13.1 0 0 1-1.872-.892.077.077 0 0 1-.008-.128c.126-.094.252-.192.372-.291a.074.074 0 0 1 .078-.01c3.928 1.793 8.18 1.793 12.062 0a.074.074 0 0 1 .078.009c.12.1.246.198.373.292a.077.077 0 0 1-.007.128 12.3 12.3 0 0 1-1.873.891.077.077 0 0 0-.041.107c.36.698.772 1.363 1.225 1.993a.076.076 0 0 0 .084.029 19.84 19.84 0 0 0 6.002-3.03.077.077 0 0 0 .032-.055c.5-5.177-.838-9.674-3.549-13.66a.061.061 0 0 0-.031-.029zM8.02 15.331c-1.183 0-2.157-1.086-2.157-2.419 0-1.333.956-2.419 2.157-2.419 1.21 0 2.176 1.095 2.157 2.419 0 1.333-.956 2.419-2.157 2.419zm7.975 0c-1.183 0-2.157-1.086-2.157-2.419 0-1.333.955-2.419 2.157-2.419 1.21 0 2.176 1.095 2.157 2.419 0 1.333-.946 2.419-2.157 2.419z"/></svg>';

    function init() {
        var label = document.querySelector('.sidebar-subtitle');
        if (!label) return;
        fetch('/generator_menu', { cache: 'no-store' })
            .then(function(r) { return r.json(); })
            .then(function(menu) {
                var items = (menu && menu.items) || [];
                if (items.length < 2 || !menu.current) return;
                var current = items.filter(function(i) { return i.id === menu.current; })[0];
                var button = document.createElement('button');
                button.type = 'button';
                button.className = 'tp3d-generator-switch';
                button.title = 'Switch to another generator';
                button.setAttribute('aria-haspopup', 'dialog');
                button.innerHTML = (TP3D_GENERATOR_ICONS[menu.current] || '') + '<span></span>';
                button.querySelector('span').textContent = current ? current.label : label.textContent;
                var panel = null;
                button.addEventListener('click', function() {
                    panel = panel || buildPanel(menu);
                    panel.classList.add('open');
                    panel.tp3dLoadLibrary();
                    var here = panel.querySelector('.tp3d-generator-tile.current') || panel.querySelector('.tp3d-generator-tile');
                    if (here) here.focus();
                });
                // The row above the switch (site_menu.js) replaces the page's own
                // "TrailPrint3D" line (and its line break).
                var heading = label.parentElement;
                if (heading) {
                    heading.querySelectorAll(':scope > .brand-link, :scope > br').forEach(function(el) { el.remove(); });
                }
                var row = document.createElement('div');
                row.className = 'tp3d-generator-row';
                var discord = document.createElement('a');
                discord.className = 'tp3d-discord-link';
                discord.href = TP3D_DISCORD_URL;
                discord.target = '_blank';
                discord.rel = 'noopener';
                discord.title = 'Join the TrailPrint3D Discord';
                discord.setAttribute('aria-label', 'Join the TrailPrint3D Discord');
                discord.innerHTML = TP3D_DISCORD_ICON;
                row.append(button);
                label.replaceWith(row);
                row.before(tp3dSiteRow(discord));
                if (heading) buildModeSwitch(heading, menu);
            })
            .catch(function() {});
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();

// ── Text icons ──────────────────────────────────────────────────────────
// The icon in front of a Shape Extras text (Post-processing page's Backplate
// Settings, shape_extras.js; Backplate Generator's text editor). An icon id
// is a built-in one (props.py's _TEXT_ICON_ITEMS, meshes in other.blend),
// 'no', or 'mdi:<name>' -- any Material Design Icon. Blender side, an MDI
// icon is the scene's icon enum 'mdi' plus the name in its *Mdi string prop
// (text_layouts._icon_id), built from the bundled MDI font
// (text_objects.create_mdi_icon).
var TP3D_BUILTIN_TEXT_ICONS = [
    ['cycling', 'Cycling'], ['hiking', 'Hiking'], ['running', 'Running'], ['swimming', 'Swimming'],
    ['skiing', 'Skiing'], ['snowboarding', 'Snowboarding'], ['kajak', 'Kayak'],
    ['distance', 'Distance'], ['elevation', 'Elevation'], ['time', 'Time'],
    ['speed', 'Speed'], ['date', 'Date']
];
var TP3D_MDI_PREFIX = 'mdi:';
// mm per MDI px at icon scale 1: text_objects._MDI_FONT_SIZE puts MDI's
// 20 px live area at 4.84 mm, the height of the other.blend icons.
var TP3D_MDI_MM_PER_PX = 4.84 / 20;
// Shown, by theme, before anything is searched -- icons that suit trail maps.
var TP3D_MDI_RECOMMENDED = [
    ['Top Picks', ['account-group', 'medal', 'trophy', 'clock-outline', 'calendar', 'speedometer', 'heart-pulse',
        'elevation-decline', 'elevation-rise', 'arrow-down-bold', 'arrow-up-bold', 'timer-outline', 'pine-tree',
        'image-filter-hdr']],
    ['Activities', ['hiking', 'walk', 'run', 'run-fast', 'bike', 'bike-fast', 'bicycle', 'bicycle-electric',
        'swim', 'ski', 'ski-cross-country', 'ski-water', 'snowboard', 'snowshoeing', 'kayaking', 'rowing',
        'sail-boat', 'surfing', 'horse-human', 'horse', 'dog-side', 'paragliding', 'skateboarding', 'roller-skate']],
    ['Nature', ['image-filter-hdr-outline', 'summit', 'terrain', 'volcano', 'island', 'beach', 'pine-tree-variant', 'forest', 'tree', 'flower', 'leaf', 'sprout', 'butterfly', 'bird', 'fish',
        'water', 'waves', 'waterfall', 'weather-sunny', 'weather-sunset', 'weather-sunset-up', 'weather-night',
        'weather-partly-cloudy', 'weather-snowy', 'weather-rainy', 'snowflake', 'fire', 'campfire', 'tent']],
    ['Trail & Navigation', ['map', 'map-outline', 'map-marker', 'map-marker-outline', 'map-marker-distance',
        'map-marker-path', 'map-marker-radius', 'map-marker-star', 'map-legend', 'compass', 'compass-outline',
        'compass-rose', 'navigation', 'crosshairs-gps', 'routes', 'road-variant', 'sign-direction', 'sign-caution',
        'sign-pole', 'flag', 'flag-outline', 'flag-checkered', 'flag-triangle', 'flag-variant', 'shoe-print',
        'foot-print']],
    ['Stats', ['calendar-check', 'chart-line', 'chart-areaspline', 'ruler', 'counter', 'lightning-bolt',
        'thermometer']],
    ['Achievements', ['trophy-outline', 'crown', 'podium', 'star', 'star-outline', 'heart', 'heart-outline',
        'numeric-1-circle', 'account-heart']],
    ['Places & Travel', ['home', 'home-variant', 'church', 'castle', 'lighthouse', 'bridge', 'city',
        'silverware-fork-knife', 'coffee', 'beer', 'glass-wine', 'parking', 'bus', 'car', 'airplane', 'train', 'ferry',
        'gondola']]
];

// The icon picker's saved lists of "mdi:<name>" ids, shared by every page:
// 'favorites' (starred) and 'recent' (last picked, newest first). GET
// /icon_<list> & POST /save_icon_<list> (picker_server.py), since each
// picker window gets a throwaway browser profile. null until loaded.
var tp3dIconLists = { favorites: null, recent: null };
var tp3dIconListPromises = {};
var TP3D_ICON_RECENT_MAX = 24;  // picker_server._ICON_LISTS; one row is shown

function tp3dLoadIconList(name) {
    if (!tp3dIconListPromises[name]) {
        tp3dIconListPromises[name] = fetch('/icon_' + name)
            .then(function(r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
            .then(function(ids) { tp3dIconLists[name] = Array.isArray(ids) ? ids : []; return tp3dIconLists[name]; })
            .catch(function() { tp3dIconListPromises[name] = null; return null; });
    }
    return tp3dIconListPromises[name];
}

// Replaces list *name* and saves it. The page's copy stays the truth, so
// quick changes can't be undone by an older save's answer arriving late.
function tp3dSaveIconList(name, list) {
    tp3dIconLists[name] = list;
    var body = {};
    body[name] = list;
    fetch('/save_icon_' + name, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    }).catch(function() {});
}

function tp3dIsIconFavorite(id) {
    return !!tp3dIconLists.favorites && tp3dIconLists.favorites.indexOf(id) >= 0;
}

// Stars/unstars *id* (newest favorite first).
function tp3dToggleIconFavorite(id) {
    var list = (tp3dIconLists.favorites || []).filter(function(f) { return f !== id; });
    if (!tp3dIsIconFavorite(id)) list.unshift(id);
    tp3dSaveIconList('favorites', list);
}

// *id* was just picked: moves it to the front of the recent list.
function tp3dNoteRecentIcon(id) {
    if (!tp3dIsMdiIcon(id)) return;
    var list = (tp3dIconLists.recent || []).filter(function(f) { return f !== id; });
    list.unshift(id);
    tp3dSaveIconList('recent', list.slice(0, TP3D_ICON_RECENT_MAX));
}

var tp3dMdiIcons = null;        // {rows, byName} once loaded
var tp3dMdiIconsPromise = null;

// GET /mdi_icons (picker_server.py) once; resolves to tp3dMdiIcons, or null
// if it couldn't be loaded.
function tp3dLoadMdiIcons() {
    if (!tp3dMdiIconsPromise) {
        tp3dMdiIconsPromise = fetch('/mdi_icons')
            .then(function(r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
            .then(function(data) {
                var rows = (data.icons || []).map(function(r) {
                    // Space-led word lists, so ' ' + word finds a word start.
                    return { name: r[0], path: r[2], aliases: r[3] || '',
                             nameWords: ' ' + r[0].replace(/-/g, ' '),
                             aliasWords: ' ' + (r[3] || '').replace(/-/g, ' '),
                             tagWords: ' ' + (r[4] || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ') };
                });
                var byName = {};
                rows.forEach(function(r) {
                    r.aliases.split(' ').forEach(function(a) { if (a && !byName[a]) byName[a] = r; });
                });
                rows.forEach(function(r) { byName[r.name] = r; });  // a real name beats an alias
                tp3dMdiIcons = { rows: rows, byName: byName, version: data.version || '' };
                return tp3dMdiIcons;
            })
            .catch(function() { tp3dMdiIconsPromise = null; return null; });
    }
    return tp3dMdiIconsPromise;
}

function tp3dIsMdiIcon(id) {
    return typeof id === 'string' && id.indexOf(TP3D_MDI_PREFIX) === 0;
}

function tp3dMdiIconRow(id) {
    if (!tp3dIsMdiIcon(id) || !tp3dMdiIcons) return null;
    return tp3dMdiIcons.byName[id.slice(TP3D_MDI_PREFIX.length).trim().toLowerCase()] || null;
}

// Button text for an icon id.
function tp3dTextIconLabel(id) {
    if (!id || id === 'no') return 'No Icon';
    if (tp3dIsMdiIcon(id)) return id.slice(TP3D_MDI_PREFIX.length);
    var b = TP3D_BUILTIN_TEXT_ICONS.filter(function(i) { return i[0] === id; })[0];
    return b ? b[1] : id;
}

// A small inline <svg> of the icon (currentColor), or '' when there's
// nothing to draw (no icon, MDI data not loaded yet, a built-in icon on a
// page without text_icons.js).
function tp3dTextIconSvg(id, cls) {
    var attrs = ' class="' + (cls || 'tp3d-icon-glyph') + '" aria-hidden="true" focusable="false"';
    var row = tp3dMdiIconRow(id);
    if (row) return '<svg viewBox="0 0 24 24"' + attrs + '><path fill="currentColor" d="' + row.path + '"/></svg>';
    var shape = typeof TP3D_TEXT_ICON_SHAPES !== 'undefined' && TP3D_TEXT_ICON_SHAPES[id];
    if (!shape) return '';
    var w = shape.maxx - shape.minx, h = shape.maxy - shape.miny, m = Math.max(w, h);
    var vb = [(shape.minx + shape.maxx) / 2 - m / 2, -(shape.miny + shape.maxy) / 2 - m / 2, m, m]
        .map(function(v) { return v.toFixed(3); }).join(' ');
    return '<svg viewBox="' + vb + '"' + attrs + '><path fill="currentColor" transform="scale(1 -1)" d="' + shape.d + '"/></svg>';
}

// The icon as the Backplate top view (shape_extras.js) draws it: {d, minx,
// maxx} in mm at icon scale 1, origin where text_objects.appendTextIcon
// puts the icon's origin, plus transform(s) -- the SVG transform drawing it
// at scale s in the view's y-down frame. null for no icon / not loaded.
function tp3dTextIconShape(id) {
    var row = tp3dMdiIconRow(id);
    if (!row) {
        var shape = typeof TP3D_TEXT_ICON_SHAPES !== 'undefined' && id && TP3D_TEXT_ICON_SHAPES[id];
        if (!shape) return null;
        return { d: shape.d, minx: shape.minx, maxx: shape.maxx,
                 transform: function(s) { return 'scale(' + s.toFixed(4) + ' ' + (-s).toFixed(4) + ')'; } };
    }
    if (!row.bbox) {
        // Measured once: create_mdi_icon centers the glyph on its own width,
        // and vertically on MDI's 24 px em box (y = 12).
        var probe = document.getElementById('tp3dIconProbe');
        if (!probe) {
            probe = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
            probe.id = 'tp3dIconProbe';
            probe.setAttribute('style', 'position:absolute;width:0;height:0;visibility:hidden;pointer-events:none');
            document.body.appendChild(probe);
        }
        var p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        p.setAttribute('d', row.path);
        probe.appendChild(p);
        var bb = p.getBBox();
        probe.removeChild(p);
        row.bbox = { x: bb.x, w: bb.width };
    }
    var k = TP3D_MDI_MM_PER_PX, cx = row.bbox.x + row.bbox.w / 2;
    return { d: row.path, minx: -row.bbox.w / 2 * k, maxx: row.bbox.w / 2 * k,
             transform: function(s) { return 'scale(' + (s * k).toFixed(5) + ') translate(' + (-cx).toFixed(3) + ' -12)'; } };
}

// Icons matching *query* (every word must match the name, an alias or a
// tag), best first: exact name, name prefix, a word of the name, of an
// alias, of a tag, then inside a name / alias ("sport" in "passport").
function tp3dSearchMdiIcons(query, limit) {
    var words = String(query || '').toLowerCase().split(/[\s,\-]+/).filter(Boolean);
    if (!tp3dMdiIcons || !words.length) return [];
    var q = words.join('-');
    var hits = [];
    tp3dMdiIcons.rows.forEach(function(r) {
        var rank = 0;
        for (var i = 0; i < words.length; i++) {
            var w = words[i], ws = ' ' + w;
            var wr = r.name.indexOf(w) === 0 ? 1 : r.nameWords.indexOf(ws) >= 0 ? 2
                : r.aliasWords.indexOf(ws) >= 0 ? 3 : r.tagWords.indexOf(ws) >= 0 ? 4
                : r.name.indexOf(w) >= 0 ? 5 : r.aliases.indexOf(w) >= 0 ? 6 : 0;
            if (!wr) return;
            rank += wr;
        }
        if (r.name === q) rank = 0;
        hits.push([rank, r.name.length, r]);
    });
    hits.sort(function(a, b) { return a[0] - b[0] || a[1] - b[1] || (a[2].name < b[2].name ? -1 : 1); });
    return hits.slice(0, limit || 240).map(function(h) { return h[2]; });
}

// The icon picker dialog. onPick(id) gets 'no', a built-in id or
// 'mdi:<name>'; *current* is highlighted.
function tp3dOpenTextIconPicker(current, onPick) {
    var modal = document.getElementById('tp3dIconPicker');
    if (!modal) {
        modal = document.createElement('div');
        modal.id = 'tp3dIconPicker';
        modal.className = 'tp3d-modal tp3d-icon-picker';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-labelledby', 'tp3dIconPickerTitle');
        modal.innerHTML = '<div class="tp3d-modal-box"><div class="modal-header">'
            + '<span id="tp3dIconPickerTitle">Choose Icon</span>'
            + '<button type="button" class="tp3d-modal-close-btn" aria-label="Close">✕</button></div>'
            + '<div class="icon-picker-builtins" role="group" aria-label="Built-in icons"></div>'
            + '<input type="search" class="icon-picker-search" placeholder="Search 7000+ icons (bike, mountain, flag…)" aria-label="Search icons">'
            + '<div class="icon-picker-caption" aria-live="polite"></div>'
            + '<div class="icon-picker-grid" role="group" aria-label="Material Design Icons"></div>'
            + '<div class="icon-picker-credit">Icons: <a href="https://pictogrammers.com/library/mdi/" target="_blank" rel="noopener">Material Design Icons</a> (Apache 2.0)</div>'
            + '</div>';
        document.body.appendChild(modal);
        modal.querySelector('.tp3d-modal-close-btn').addEventListener('click', function() { modal.tp3dClose(); });
        modal.addEventListener('click', function(ev) { if (ev.target === modal) modal.tp3dClose(); });
        modal.addEventListener('keydown', function(ev) {
            // Kept from the page's own Escape handling (e.g. the Backplate
            // text editor underneath would close too).
            if (ev.key === 'Escape') { ev.stopPropagation(); modal.tp3dClose(); }
            if (ev.key === 'Enter' && ev.target.classList.contains('icon-picker-search')) {
                var first = modal.querySelector('.icon-picker-grid .icon-tile');
                if (first) { ev.preventDefault(); first.click(); }
            }
        });
        modal.querySelector('.icon-picker-search').addEventListener('input', function() { modal.tp3dRenderGrid(); });
        modal.tp3dClose = function() {
            modal.classList.remove('open');
            if (modal.tp3dReturnFocus && modal.tp3dReturnFocus.focus) modal.tp3dReturnFocus.focus();
        };
    }
    var picked = function(id) { tp3dNoteRecentIcon(id); modal.tp3dClose(); onPick(id); };

    function tile(id, title, inner, extraCls) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = (extraCls || 'icon-tile') + (id === current || (id === 'no' && !current) ? ' active' : '');
        b.title = title;
        b.setAttribute('aria-label', title);
        b.setAttribute('aria-pressed', b.classList.contains('active') ? 'true' : 'false');
        b.innerHTML = inner;
        b.addEventListener('click', function() { picked(id); });
        return b;
    }

    var builtins = modal.querySelector('.icon-picker-builtins');
    builtins.innerHTML = '';
    builtins.appendChild(tile('no', 'No Icon', '<span>No Icon</span>', 'icon-chip'));
    TP3D_BUILTIN_TEXT_ICONS.forEach(function(b) {
        var chip = tile(b[0], b[1], tp3dTextIconSvg(b[0]), 'icon-chip');
        var label = document.createElement('span');
        label.textContent = b[1];
        chip.appendChild(label);
        builtins.appendChild(chip);
    });

    var search = modal.querySelector('.icon-picker-search');
    var grid = modal.querySelector('.icon-picker-grid');
    var caption = modal.querySelector('.icon-picker-caption');
    // An MDI icon's tile plus its favorite star. *section* tells the copies
    // of one icon apart (it can be in Favorites and Recommended at once), so
    // the star keeps focus across the redraw a toggle causes.
    function mdiTile(r, section) {
        var id = TP3D_MDI_PREFIX + r.name;
        var wrap = document.createElement('div');
        wrap.className = 'icon-tile-wrap';
        wrap.appendChild(tile(id, r.name,
            '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path fill="currentColor" d="' + r.path + '"/></svg>'));
        var fav = tp3dIsIconFavorite(id);
        var star = document.createElement('button');
        star.type = 'button';
        star.className = 'icon-fav-btn' + (fav ? ' on' : '');
        star.textContent = fav ? '★' : '☆';
        star.title = (fav ? 'Remove ' : 'Add ') + r.name + (fav ? ' from favorites' : ' to favorites');
        star.setAttribute('aria-label', star.title);
        star.setAttribute('aria-pressed', fav ? 'true' : 'false');
        star.dataset.id = id;
        star.dataset.section = section;
        star.addEventListener('click', function(ev) {
            ev.stopPropagation();
            tp3dToggleIconFavorite(id);
            var scroll = grid.scrollTop;
            modal.tp3dRenderGrid();
            grid.scrollTop = scroll;
            var again = grid.querySelector('.icon-fav-btn[data-section="' + section + '"][data-id="' + id + '"]');
            if (again) again.focus();
        });
        wrap.appendChild(star);
        return wrap;
    }

    function heading(text) {
        var h = document.createElement('div');
        h.className = 'icon-picker-heading';
        h.textContent = text;
        return h;
    }

    modal.tp3dRenderGrid = function() {
        grid.innerHTML = '';
        if (!tp3dMdiIcons) { caption.textContent = 'Loading icons…'; return; }
        var q = search.value.trim();
        var frag = document.createDocumentFragment();
        var rowsOf = function(names) {
            return names.map(function(n) { return tp3dMdiIcons.byName[n]; }).filter(Boolean);
        };
        if (q) {
            var rows = tp3dSearchMdiIcons(q, 240);
            caption.textContent = rows.length ? (rows.length >= 240 ? 'First 240 matches' : rows.length + ' match' + (rows.length === 1 ? '' : 'es'))
                : 'No icon matches “' + q + '”';
            rows.forEach(function(r) { frag.appendChild(mdiTile(r, 'search')); });
        } else {
            caption.textContent = 'Search to see all ' + tp3dMdiIcons.rows.length + ' icons — ☆ adds one to your favorites';
            var shown = {};
            var namesOf = function(ids) { return rowsOf((ids || []).map(function(id) { return id.slice(TP3D_MDI_PREFIX.length); })); };
            // At most one row of recent icons: as many as the grid has columns.
            var cols = getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean).length || 10;
            var recent = namesOf(tp3dIconLists.recent).slice(0, cols);
            var favs = namesOf(tp3dIconLists.favorites);
            recent.concat(favs).forEach(function(r) { shown[r.name] = true; });
            TP3D_MDI_RECOMMENDED.forEach(function(g) { g[1].forEach(function(n) { shown[n] = true; }); });
            // The current pick, if it's in neither list.
            var cur = tp3dMdiIconRow(current);
            if (cur && !shown[cur.name]) {
                frag.appendChild(heading('Current'));
                frag.appendChild(mdiTile(cur, 'current'));
            }
            if (recent.length) {
                frag.appendChild(heading('Recently Used'));
                recent.forEach(function(r) { frag.appendChild(mdiTile(r, 'recent')); });
            }
            if (favs.length) {
                frag.appendChild(heading('★ Favorites'));
                favs.forEach(function(r) { frag.appendChild(mdiTile(r, 'fav')); });
            }
            TP3D_MDI_RECOMMENDED.forEach(function(g, i) {
                frag.appendChild(heading(i === 0 ? 'Recommended — ' + g[0] : g[0]));
                rowsOf(g[1]).forEach(function(r) { frag.appendChild(mdiTile(r, 'rec' + i)); });
            });
        }
        grid.appendChild(frag);
    };

    search.value = '';
    modal.tp3dReturnFocus = document.activeElement;
    modal.classList.add('open');  // first, so the grid's column count is known
    modal.tp3dRenderGrid();
    search.focus();
    var redraw = function() { if (modal.classList.contains('open')) modal.tp3dRenderGrid(); };
    if (!tp3dMdiIcons) {
        tp3dLoadMdiIcons().then(function(data) {
            if (!data) { caption.textContent = 'Could not load the icon list.'; return; }
            redraw();
        });
    }
    ['favorites', 'recent'].forEach(function(name) {
        if (!tp3dIconLists[name]) tp3dLoadIconList(name).then(function(ids) { if (ids && tp3dMdiIcons) redraw(); });
    });
}

// ── Drag and drop import ────────────────────────────────────────────────
// Dropping files anywhere on a map page hands them to the page's own hidden
// file inputs (#gpxInput, #geojsonInput, #svgShapeInput), by extension, and
// fires their 'change' -- so the page's import code runs exactly as if the
// files had been picked with its Import buttons (same as map_tutorials.js
// loading a sample file). A page without any of those inputs (Post-
// processing, ...) just keeps the browser from opening a dropped file.
var TP3D_DROP_TARGETS = [
    { input: 'gpxInput', exts: ['gpx', 'igc'], label: 'GPX / IGC trails' },
    { input: 'geojsonInput', exts: ['geojson', 'json'], label: 'GeoJSON boundaries' },
    { input: 'svgShapeInput', exts: ['svg'], label: 'SVG shapes' }
];

function tp3dDropTargets() {
    return TP3D_DROP_TARGETS.filter(function(t) { return document.getElementById(t.input); });
}

function tp3dFileExt(name) {
    var m = /\.([^.]+)$/.exec(name || '');
    return m ? m[1].toLowerCase() : '';
}

function tp3dImportDroppedFiles(fileList) {
    var targets = tp3dDropTargets();
    var groups = {};
    var rejected = [];
    Array.prototype.forEach.call(fileList, function(file) {
        var ext = tp3dFileExt(file.name);
        var target = targets.find(function(t) { return t.exts.indexOf(ext) !== -1; });
        if (!target) { rejected.push(file.name); return; }
        (groups[target.input] = groups[target.input] || []).push(file);
    });
    Object.keys(groups).forEach(function(id) {
        var input = document.getElementById(id);
        var files = input.multiple ? groups[id] : groups[id].slice(0, 1);
        var dt = new DataTransfer();
        files.forEach(function(f) { dt.items.add(f); });
        input.files = dt.files;
        input.dispatchEvent(new Event('change', { bubbles: true }));
    });
    if (rejected.length) {
        var accepted = targets.map(function(t) { return t.label; }).join(', ');
        tp3dAlert('Can\'t import ' + rejected.join(', ') + ' here. This page accepts: ' + accepted + '.', 'Import');
    }
}

(function() {
    var overlay = null;
    var depth = 0;
    function hasFiles(e) {
        var types = e.dataTransfer && e.dataTransfer.types;
        return !!types && Array.prototype.indexOf.call(types, 'Files') !== -1;
    }
    function showOverlay(show) {
        if (show && !overlay) {
            overlay = document.createElement('div');
            overlay.id = 'tp3dDropOverlay';
            overlay.setAttribute('aria-hidden', 'true');
            overlay.innerHTML = '<div class="tp3d-drop-box"><div class="tp3d-drop-title">Drop to import</div>'
                + '<div class="tp3d-drop-types"></div></div>';
            document.body.appendChild(overlay);
        }
        if (!overlay) return;
        if (show) {
            overlay.querySelector('.tp3d-drop-types').textContent =
                tp3dDropTargets().map(function(t) { return t.label; }).join(' · ');
        }
        overlay.classList.toggle('open', show);
    }
    document.addEventListener('dragenter', function(e) {
        if (!hasFiles(e)) return;
        e.preventDefault();
        depth++;
        if (tp3dDropTargets().length) showOverlay(true);
    });
    document.addEventListener('dragover', function(e) {
        if (!hasFiles(e)) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = tp3dDropTargets().length ? 'copy' : 'none';
    });
    document.addEventListener('dragleave', function(e) {
        if (!hasFiles(e)) return;
        depth = Math.max(0, depth - 1);
        if (!depth) showOverlay(false);
    });
    document.addEventListener('drop', function(e) {
        if (!hasFiles(e)) return;
        e.preventDefault();
        depth = 0;
        showOverlay(false);
        if (!tp3dDropTargets().length) return;
        if (document.querySelector('#tp3dTutorial.active')) return;
        tp3dImportDroppedFiles(e.dataTransfer.files);
    });
})();

// ── Why Generate is disabled ────────────────────────────────────────────
// Each map page's updateSendState() calls this instead of setting
// #send.disabled itself: *reason* is shown right under the button (and as
// its tooltip) while it's disabled, so it's clear what's still missing.
function tp3dSetSendState(ready, reason) {
    var btn = document.getElementById('send');
    if (!btn) return;
    btn.disabled = !ready;
    var hint = document.getElementById('sendHint');
    if (!hint) {
        hint = document.createElement('p');
        hint.id = 'sendHint';
        hint.className = 'send-hint';
        hint.setAttribute('aria-live', 'polite');
        // The copy button (map_file.js) shares the button's row.
        (document.getElementById('tp3dCopyLink') || btn).after(hint);
        btn.setAttribute('aria-describedby', 'sendHint');
    }
    var text = ready ? '' : (reason || '');
    hint.textContent = text;
    hint.hidden = !text;
    btn.title = text;
}

// ── Keyboard shortcuts ──────────────────────────────────────────────────
// One list for every page: a shortcut only works (and is only listed in
// the "?" sheet) when its button exists on the page, and it just clicks
// that button, so it does exactly what the button does. Ignored while
// typing in a field, while a dialog is open, or during a tutorial.
var TP3D_SHORTCUTS = [
    { keys: ['D'], label: 'Draw an area', target: '#drawBtn' },
    // Only listed: no key press has the code 'hold'.
    { keys: ['Shift'], code: 'hold', label: 'Hold while drawing or resizing: round size in km or m', target: '#drawBtn' },
    { keys: ['Ctrl'], code: 'hold', label: 'Hold while drawing or resizing: round print scale', target: '#drawBtn' },
    { keys: ['Alt'], code: 'hold', label: 'Hold while drawing or resizing: keep it square', target: '#drawBtn' },
    { keys: ['Del'], code: 'Delete', label: 'Delete the area and imported files', target: '#deleteBtn', confirm: true },
    { keys: ['I'], label: 'Import a GPX trail', target: '#importGpx' },
    { keys: ['L'], label: 'Go to a location', target: '#coordSearchToggle' },
    { keys: ['S'], label: 'Settings', target: '.settings-gear-btn' },
    { keys: ['H'], label: 'Generation history', target: '.history-toggle-btn' },
    { keys: ['Ctrl', 'Enter'], code: 'Enter', ctrl: true, label: 'Generate', target: '#send' },
    { keys: ['Ctrl', 'Z'], ctrl: true, label: 'Undo the last step', target: '#undoBtn' },
    { keys: ['F'], label: 'Fit the model in view', target: '#viewFit' },
    { keys: ['T'], label: 'Look at the top', target: '#viewTop' },
    { keys: ['B'], label: 'Look at the underside', target: '#viewBottom' },
    { keys: ['R'], label: 'Rotate the view', target: '#viewRotate' },
    { keys: ['E'], label: 'Explode the parts', target: '#viewExplode' },
    { keys: ['C'], label: 'Compare with before the last step', target: '#viewCompare' },
    { keys: ['?'], code: '?', label: 'Show these shortcuts', target: null }
];

function tp3dShortcutTarget(s) {
    if (!s.target) return null;
    var el = document.querySelector(s.target);
    if (!el || el.hidden || el.closest('[hidden]')) return null;
    return el;
}

function tp3dShortcutMatches(s, e) {
    var ctrl = e.ctrlKey || e.metaKey;
    if (!!s.ctrl !== ctrl || e.altKey) return false;
    if (s.code === '?') return e.key === '?';
    if (s.code) return e.key === s.code;
    return e.key.toUpperCase() === s.keys[s.keys.length - 1] && !e.shiftKey;
}

function tp3dShowShortcuts() {
    var modal = document.getElementById('tp3dShortcuts');
    if (!modal) {
        modal = document.createElement('div');
        modal.id = 'tp3dShortcuts';
        modal.className = 'tp3d-modal';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-labelledby', 'tp3dShortcutsTitle');
        modal.innerHTML = '<div class="tp3d-modal-box shortcuts-box"><div class="modal-header">'
            + '<span id="tp3dShortcutsTitle">Keyboard shortcuts</span>'
            + '<button type="button" class="tp3d-modal-close-btn" aria-label="Close">×</button></div>'
            + '<table class="shortcuts-table"><tbody></tbody></table></div>';
        modal.querySelector('.tp3d-modal-close-btn').addEventListener('click', function() { modal.classList.remove('open'); });
        modal.addEventListener('click', function(e) { if (e.target === modal) modal.classList.remove('open'); });
        modal.addEventListener('keydown', function(e) { if (e.key === 'Escape') { e.stopPropagation(); modal.classList.remove('open'); } });
        document.body.appendChild(modal);
    }
    var body = modal.querySelector('tbody');
    body.innerHTML = '';
    TP3D_SHORTCUTS.forEach(function(s) {
        if (s.target && !tp3dShortcutTarget(s)) return;
        var row = document.createElement('tr');
        var keyCell = document.createElement('td');
        s.keys.forEach(function(k, i) {
            if (i) keyCell.appendChild(document.createTextNode(' + '));
            var kbd = document.createElement('kbd');
            kbd.textContent = k;
            keyCell.appendChild(kbd);
        });
        var labelCell = document.createElement('td');
        labelCell.textContent = s.label;
        row.append(keyCell, labelCell);
        body.appendChild(row);
    });
    modal.classList.add('open');
    modal.querySelector('.tp3d-modal-close-btn').focus();
}

document.addEventListener('keydown', function(e) {
    if (e.defaultPrevented || e.repeat) return;
    var active = document.activeElement;
    if (active && (active.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName))) return;
    if (document.querySelector('.tp3d-modal.open, #tp3dTutorial.active')) return;
    var s = TP3D_SHORTCUTS.find(function(sc) { return tp3dShortcutMatches(sc, e); });
    if (!s) return;
    if (!s.target) { e.preventDefault(); tp3dShowShortcuts(); return; }
    var el = tp3dShortcutTarget(s);
    if (!el) return;
    e.preventDefault();
    if (el.disabled) return;
    if (s.confirm) {
        tp3dConfirm(s.label + '?', 'Delete', 'Delete', 'Cancel').then(function(yes) { if (yes) el.click(); });
        return;
    }
    el.click();
});

// A small "?" button next to Tutorials opens the same shortcut sheet.
(function() {
    function init() {
        var tutorial = document.getElementById('tutorialBtn');
        if (!tutorial || document.getElementById('shortcutsBtn')) return;
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.id = 'shortcutsBtn';
        btn.className = tutorial.className + ' shortcuts-btn';
        btn.title = 'Keyboard shortcuts (?)';
        btn.setAttribute('aria-label', 'Keyboard shortcuts');
        btn.innerHTML = '<svg viewBox="0 0 24 16" width="20" height="14" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">'
            + '<rect x="1" y="1" width="22" height="14" rx="2"/>'
            + '<path d="M5 5h1M9 5h1M13 5h1M17 5h2M5 8.5h1M9 8.5h1M13 8.5h1M17 8.5h2M7 12h10" stroke-linecap="round"/></svg>';
        btn.addEventListener('click', tp3dShowShortcuts);
        var parent = tutorial.parentNode;
        if (parent.id === 'map') {
            // Premium pages place Tutorials alone, centred on the map: give
            // it the free pages' centred .map-top-actions row to share. This
            // runs after map_init.js shielded #map's children from map
            // clicks, so the new row needs that itself.
            var row = document.createElement('div');
            row.className = 'map-top-actions';
            parent.insertBefore(row, tutorial);
            row.appendChild(tutorial);
            if (typeof L !== 'undefined') {
                L.DomEvent.disableClickPropagation(row);
                L.DomEvent.disableScrollPropagation(row);
            }
            parent = row;
        }
        parent.insertBefore(btn, tutorial.nextSibling);
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
