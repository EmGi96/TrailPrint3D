// Hybrid i18n & page translation for TrailPrint3D picker pages.
// Inlined at serve time into each page (__TRANSLATE_JS__ in picker_server.py).
//
// Translation strategy:
//  1. Bundled JSON i18n catalogs in assets/i18n/<lang>.json (discovered via
//     GET /i18n/manifest.json). Works in every browser with zero external
//     dependencies, instant switching, and consistent domain terminology.
//  2. Fallback to Chromium's built-in on-device Translator API (Chrome / Edge
//     138+) for languages that do not have a JSON catalog yet. Those entries
//     are tagged with "(Browser translation)" / "（浏览器翻译）" in the menu.
(function () {
    'use strict';

    var SOURCE_LANG = 'en';
    var STORAGE_KEY = 'tp3dTranslateLang';
    // Candidate languages for Chromium's on-device Translator API fallback.
    // Any language already provided by assets/i18n/<lang>.json is automatically
    // excluded from this fallback list so there are never duplicate entries.
    var CANDIDATES = ['de', 'es', 'fr', 'it', 'pt', 'nl', 'pl', 'ru', 'tr', 'ja', 'ko', 'zh', 'zh-Hant', 'ar', 'hi', 'vi', 'th', 'cs', 'sv', 'da', 'fi', 'no', 'uk'];
    var ATTRS = ['title', 'placeholder', 'aria-label'];
    var SKIP_SELECTOR = 'script, style, textarea, code, pre, svg, canvas, [translate="no"], [contenteditable=""], [contenteditable="true"], .leaflet-container, .tp3d-translate';
    var INLINE_TAGS = { B: 1, STRONG: 1, EM: 1, I: 1, CODE: 1, KBD: 1, BR: 1, SMALL: 1, U: 1, SPAN: 1, A: 1, SUB: 1, SUP: 1, UL: 1, OL: 1, LI: 1 };
    var HAS_LETTER = /\p{L}/u;

    var hasBrowserTranslator = ('Translator' in self);
    var sourceMeta = {
        code: 'en',
        label: 'English',
        short: 'EN',
        browserTranslationTag: ' (Browser translation)',
        originalLabel: '\u21A9 English (original)',
        selectTitle: 'Switch language',
        selectAriaLabel: 'Switch language',
    };
    var jsonLangs = [];            // [{code, label, short, browserTranslationTag, ...}]
    var jsonLangMap = {};          // code -> meta
    var browserLangs = [];         // [{code, avail}] (excluding codes in jsonLangMap)
    var catalogCache = {};         // code -> compiled catalog object

    var currentLang = '';          // '' = original English
    var currentMode = '';          // '' | 'json' | 'browser'
    var activeCatalog = null;      // compiled JSON catalog when currentMode === 'json'
    var translator = null;         // Browser Translator instance when currentMode === 'browser'
    var generation = 0;            // bumped on every apply/revert to drop stale async work

    var textState = new Map();     // Text node -> {orig, written}
    var attrState = new Map();     // Element -> {attr: {orig, written}}
    var htmlState = new Map();     // Element -> {orig, written}
    var origDocTitle = null;
    var browserCache = {};         // lang -> Map(original string -> translation)
    var missingStrings = new Set();// unmatched strings seen in JSON mode (for debugging/extraction)
    var observer = null;
    var pending = new Set();       // nodes/elements queued by the MutationObserver
    var flushTimer = null;
    var refreshControl = null;

    function storageGet() { try { return localStorage.getItem(STORAGE_KEY) || ''; } catch (e) { return ''; } }
    function storageSet(v) { try { if (v) localStorage.setItem(STORAGE_KEY, v); else localStorage.removeItem(STORAGE_KEY); } catch (e) { /* storage can be unavailable */ } }
    function persistLang(lang) {
        storageSet(lang);
        try {
            fetch('/set_i18n_lang', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ lang: lang || '' }),
            }).catch(function () { /* ignore */ });
        } catch (e) { /* ignore */ }
    }

    function skipped(el) {
        return !el || !!(el.closest && el.closest(SKIP_SELECTOR));
    }

    function normalizeWs(s) {
        return s.replace(/\s+/g, ' ').trim();
    }

    function normalizeHtml(s) {
        return s.replace(/<br\s*\/?>/gi, '<br>').replace(/\s+/g, ' ').trim();
    }

    // ── Terms that must stay as written (browser Translator fallback) ────
    var NO_TRANSLATE = ['TrailPrint3D', 'trailprint3d.com', 'Blender', 'OpenStreetMap', 'OSM', 'ESA WorldCover',
        'WorldCover', 'ESA', 'Overture', 'Overture Maps', 'Overpass', 'GPX', 'GeoJSON', 'STL', 'OBJ', '3MF', 'SVG'];
    var termRe = null;
    function buildTermRe() {
        var parts = NO_TRANSLATE.slice().sort(function (a, b) { return b.length - a.length; })
            .map(function (t) { return t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); });
        termRe = parts.length
            ? new RegExp('(?<![\\p{L}\\p{N}])(?:' + parts.join('|') + ')(?![\\p{L}\\p{N}])', 'gu')
            : null;
    }
    buildTermRe();

    function rawTranslate(str) { return translator.translate(str); }

    function protectedTranslate(str) {
        if (!termRe) return rawTranslate(str);
        var found = [];
        var masked = str.replace(termRe, function (m) { found.push(m); return '[' + found.length + ']'; });
        if (!found.length) return rawTranslate(str);
        if (!HAS_LETTER.test(masked.replace(/\[\d+\]/g, ''))) return Promise.resolve(str);
        return rawTranslate(masked).then(function (out) {
            var ok = found.every(function (_, i) { return out.split('[' + (i + 1) + ']').length === 2; });
            if (ok) return out.replace(/\[(\d+)\]/g, function (m, n) { return found[+n - 1] !== undefined ? found[+n - 1] : m; });
            var pieces = str.split(termRe), terms = str.match(termRe) || [];
            return Promise.all(pieces.map(function (piece) {
                return HAS_LETTER.test(piece) ? rawTranslate(piece) : piece;
            })).then(function (done) {
                return done.map(function (d, i) { return d + (terms[i] || ''); }).join('');
            });
        });
    }

    function browserTranslateString(str) {
        var map = browserCache[currentLang] || (browserCache[currentLang] = new Map());
        if (map.has(str)) return Promise.resolve(map.get(str));
        return protectedTranslate(str).then(function (out) { map.set(str, out); return out; });
    }

    // ── JSON Catalog Loading & Lookup ────────────────────────────────────
    function compilePatterns(list) {
        var out = [];
        if (!Array.isArray(list)) return out;
        list.forEach(function (item) {
            if (!item || typeof item.match !== 'string' || typeof item.replace !== 'string') return;
            try {
                out.push({
                    re: new RegExp(item.match, item.flags || ''),
                    replace: item.replace,
                    translateGroups: Array.isArray(item.translateGroups) ? item.translateGroups : null,
                    html: !!item.html,
                });
            } catch (e) {
                console.warn('[TP3D i18n] invalid pattern:', item.match, e);
            }
        });
        return out;
    }

    function compileCatalog(raw) {
        var strings = Object.create(null);
        var rawStrings = raw.strings || {};
        Object.keys(rawStrings).forEach(function (k) {
            var v = rawStrings[k];
            if (typeof v === 'string' && v.length) {
                strings[k] = v;
                var nk = normalizeWs(k);
                if (nk && !strings[nk]) strings[nk] = v;
            }
        });
        var htmlStrings = Object.create(null);
        var rawHtml = raw.htmlStrings || {};
        Object.keys(rawHtml).forEach(function (k) {
            var v = rawHtml[k];
            if (typeof v === 'string' && v.length) {
                htmlStrings[normalizeHtml(k)] = v;
            }
        });
        var allPatterns = compilePatterns(raw.patterns);
        return {
            meta: raw._meta || {},
            strings: strings,
            htmlStrings: htmlStrings,
            patterns: allPatterns.filter(function (p) { return !p.html; }),
            htmlPatterns: allPatterns.filter(function (p) { return p.html; }),
        };
    }

    function loadCatalog(code) {
        if (catalogCache[code]) return Promise.resolve(catalogCache[code]);
        return fetch('/i18n/' + encodeURIComponent(code) + '.json', { cache: 'no-store' })
            .then(function (r) {
                if (!r.ok) throw new Error('HTTP ' + r.status);
                return r.json();
            })
            .then(function (raw) {
                var compiled = compileCatalog(raw);
                catalogCache[code] = compiled;
                return compiled;
            });
    }

    function applyPatternList(str, patterns, catalog, depth) {
        for (var i = 0; i < patterns.length; i++) {
            var p = patterns[i];
            var m = p.re.exec(str);
            if (!m) continue;
            var groups = m.slice();
            if (p.translateGroups && depth < 3) {
                p.translateGroups.forEach(function (idx) {
                    if (groups[idx]) {
                        var sub = lookupPlainCore(groups[idx], catalog, depth + 1);
                        if (sub !== null) groups[idx] = sub;
                    }
                });
            }
            return p.replace.replace(/\$(\d+)/g, function (full, n) {
                var idx = parseInt(n, 10);
                return groups[idx] !== undefined ? groups[idx] : full;
            });
        }
        return null;
    }

    function lookupPlainCore(core, catalog, depth) {
        if (!core || !HAS_LETTER.test(core)) return null;
        if (catalog.strings[core] !== undefined) return catalog.strings[core];
        var norm = normalizeWs(core);
        if (catalog.strings[norm] !== undefined) return catalog.strings[norm];

        var patHit = applyPatternList(core, catalog.patterns, catalog, depth || 0);
        if (patHit !== null) return patHit;
        if (norm !== core) {
            patHit = applyPatternList(norm, catalog.patterns, catalog, depth || 0);
            if (patHit !== null) return patHit;
        }

        // Trailing colon fallback (e.g. "Elevation:" -> "高程：")
        if (norm.length > 2 && norm.charAt(norm.length - 1) === ':') {
            var stem = norm.slice(0, -1).trim();
            var stemTr = catalog.strings[stem];
            if (stemTr !== undefined) {
                var colon = (catalog.meta && catalog.meta.colon) || ':';
                return stemTr + colon;
            }
        }

        // Multi-line fallback: translate each non-empty line independently
        if (core.indexOf('\n') >= 0 && (depth || 0) < 2) {
            var lines = core.split('\n');
            var changed = false;
            var outLines = lines.map(function (line) {
                var lm = /^(\s*)([\s\S]*?)(\s*)$/.exec(line);
                if (!lm || !lm[2]) return line;
                var tr = lookupPlainCore(lm[2], catalog, (depth || 0) + 1);
                if (tr !== null) { changed = true; return lm[1] + tr + lm[3]; }
                return line;
            });
            if (changed) return outLines.join('\n');
        }

        return null;
    }

    function lookupPlain(orig, catalog) {
        var m = /^(\s*)([\s\S]*?)(\s*)$/.exec(orig);
        if (!m || !m[2]) return null;
        var tr = lookupPlainCore(m[2], catalog, 0);
        if (tr === null) {
            if (HAS_LETTER.test(m[2])) missingStrings.add(normalizeWs(m[2]));
            return null;
        }
        return m[1] + tr + m[3];
    }

    function lookupHtml(origHtml, catalog) {
        var norm = normalizeHtml(origHtml);
        if (catalog.htmlStrings[norm] !== undefined) return catalog.htmlStrings[norm];
        var patHit = applyPatternList(norm, catalog.htmlPatterns, catalog, 0);
        if (patHit !== null) return patHit;
        return null;
    }

    // ── Inline-HTML Host Detection ───────────────────────────────────────
    function hasOnlyInlineDescendants(el) {
        var children = el.children;
        for (var i = 0; i < children.length; i++) {
            var c = children[i];
            if (!INLINE_TAGS[c.tagName]) return false;
            if (!hasOnlyInlineDescendants(c)) return false;
        }
        return true;
    }

    function isInlineHtmlHost(el) {
        if (!el || el.nodeType !== Node.ELEMENT_NODE || skipped(el)) return false;
        var tag = el.tagName;
        if (tag === 'BODY' || tag === 'HTML' || tag === 'HEAD' || tag === 'SELECT' || tag === 'OPTGROUP') return false;
        if (!el.children.length) return false;
        if (!hasOnlyInlineDescendants(el)) return false;
        for (var i = 0; i < el.childNodes.length; i++) {
            var n = el.childNodes[i];
            if (n.nodeType === Node.TEXT_NODE && HAS_LETTER.test(n.nodeValue)) return true;
            if (n.nodeType === Node.ELEMENT_NODE && HAS_LETTER.test(n.textContent)) return true;
        }
        return false;
    }

    function insideTranslatedHtml(node) {
        var p = node.parentElement;
        while (p) {
            var st = htmlState.get(p);
            if (st) {
                if (p.innerHTML === st.written) return true;
                htmlState.delete(p);
            }
            p = p.parentElement;
        }
        return false;
    }

    // ── JSON DOM Translation (synchronous, zero flicker) ─────────────────
    function applyJsonHtmlElement(el) {
        var st = htmlState.get(el);
        var cur = el.innerHTML;
        if (st && cur === st.written) return true;
        var out = lookupHtml(cur, activeCatalog);
        if (out === null) {
            if (st) htmlState.delete(el);
            return false;
        }
        htmlState.set(el, { orig: cur, written: out });
        el.innerHTML = out;
        return true;
    }

    function applyJsonText(node) {
        var st = textState.get(node);
        if (st && node.nodeValue === st.written) return;
        var orig = node.nodeValue;
        var out = lookupPlain(orig, activeCatalog);
        if (out === null || out === orig) return;
        textState.set(node, { orig: orig, written: out });
        node.nodeValue = out;
    }

    function applyJsonAttrs(el) {
        var states = attrState.get(el) || {};
        var changed = false;
        ATTRS.forEach(function (attr) {
            if (!el.hasAttribute(attr)) return;
            var cur = el.getAttribute(attr);
            var st = states[attr];
            if (st && cur === st.written) return;
            if (!HAS_LETTER.test(cur)) return;
            var out = lookupPlain(cur, activeCatalog);
            if (out === null || out === cur) return;
            states[attr] = { orig: cur, written: out };
            el.setAttribute(attr, out);
            changed = true;
        });
        if (changed) attrState.set(el, states);
    }

    function translateSubtreeJson(root) {
        if (!activeCatalog || !root) return;
        if (root.nodeType === Node.TEXT_NODE) {
            if (HAS_LETTER.test(root.nodeValue) && !skipped(root.parentElement) && !insideTranslatedHtml(root)) {
                // If parent is an inline-HTML host whose content just changed, try translating the host first.
                if (root.parentElement && isInlineHtmlHost(root.parentElement) && applyJsonHtmlElement(root.parentElement)) {
                    return;
                }
                applyJsonText(root);
            }
            return;
        }
        if (root.nodeType !== Node.ELEMENT_NODE || skipped(root)) return;
        if (insideTranslatedHtml(root)) return;

        applyJsonAttrs(root);
        if (isInlineHtmlHost(root) && applyJsonHtmlElement(root)) {
            return;
        }

        var children = Array.from(root.childNodes);
        for (var i = 0; i < children.length; i++) {
            translateSubtreeJson(children[i]);
        }
    }

    function translateDocTitleJson() {
        if (!activeCatalog || !document.title) return;
        if (origDocTitle === null) origDocTitle = document.title;
        var m = /^(.*?)(\s+v\d+(?:\.\d+)*)$/.exec(origDocTitle);
        var base = m ? m[1] : origDocTitle;
        var ver = m ? m[2] : '';
        var tr = lookupPlainCore(base, activeCatalog, 0);
        if (tr !== null) document.title = tr + ver;
    }

    // ── Browser Translator DOM Pass (fallback) ───────────────────────────
    function collectTextNodes(root, out) {
        if (root.nodeType === Node.TEXT_NODE) {
            if (HAS_LETTER.test(root.nodeValue) && !skipped(root.parentElement)) out.push(root);
            return;
        }
        if (root.nodeType !== Node.ELEMENT_NODE || skipped(root)) return;
        var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
            var n = walker.currentNode;
            if (HAS_LETTER.test(n.nodeValue) && !skipped(n.parentElement)) out.push(n);
        }
    }

    function applyBrowserText(node, gen) {
        var st = textState.get(node);
        if (st && node.nodeValue === st.written) return Promise.resolve();
        var orig = node.nodeValue;
        return browserTranslateString(orig).then(function (out) {
            if (gen !== generation || !node.isConnected || node.nodeValue !== orig) return;
            textState.set(node, { orig: orig, written: out });
            node.nodeValue = out;
        });
    }

    function collectAttrElements(root, out) {
        if (root.nodeType !== Node.ELEMENT_NODE || skipped(root)) return;
        var sel = ATTRS.map(function (a) { return '[' + a + ']'; }).join(',');
        if (root.matches(sel)) out.push(root);
        root.querySelectorAll(sel).forEach(function (el) { if (!skipped(el)) out.push(el); });
    }

    function applyBrowserAttrs(el, gen) {
        var states = attrState.get(el) || {};
        var jobs = ATTRS.map(function (attr) {
            if (!el.hasAttribute(attr)) return Promise.resolve();
            var cur = el.getAttribute(attr);
            var st = states[attr];
            if (st && cur === st.written) return Promise.resolve();
            if (!HAS_LETTER.test(cur)) return Promise.resolve();
            return browserTranslateString(cur).then(function (out) {
                if (gen !== generation || !el.isConnected || el.getAttribute(attr) !== cur) return;
                states[attr] = { orig: cur, written: out };
                attrState.set(el, states);
                el.setAttribute(attr, out);
            });
        });
        return Promise.all(jobs);
    }

    function translateSubtreeBrowser(root, gen) {
        var texts = [], els = [];
        collectTextNodes(root, texts);
        collectAttrElements(root, els);
        var jobs = texts.map(function (n) { return function () { return applyBrowserText(n, gen); }; })
            .concat(els.map(function (e) { return function () { return applyBrowserAttrs(e, gen); }; }));
        var i = 0, BATCH = 8;
        function next() {
            if (gen !== generation || i >= jobs.length) return Promise.resolve();
            var slice = jobs.slice(i, i + BATCH);
            i += BATCH;
            return Promise.all(slice.map(function (j) { return j(); })).then(next);
        }
        return next();
    }

    // ── Dynamic content (modals, history panel, tutorials, status) ───────
    function onMutations(records) {
        if (!currentLang) return;
        records.forEach(function (r) {
            if (r.type === 'childList') {
                if (currentMode === 'json' && r.target && r.target.nodeType === Node.ELEMENT_NODE && isInlineHtmlHost(r.target)) {
                    pending.add(r.target);
                } else {
                    r.addedNodes.forEach(function (n) { pending.add(n); });
                }
            } else if (r.type === 'characterData') {
                pending.add(r.target);
            } else if (r.type === 'attributes') {
                pending.add(r.target);
            }
        });
        if (pending.size && !flushTimer) {
            flushTimer = setTimeout(flush, currentMode === 'json' ? 16 : 50);
        }
    }

    function flush() {
        flushTimer = null;
        var gen = generation;
        var batch = Array.from(pending);
        pending.clear();
        if (currentMode === 'json') {
            batch.forEach(function (n) {
                if (!n.isConnected) return;
                translateSubtreeJson(n);
            });
            return;
        }
        batch.forEach(function (n) {
            if (!n.isConnected) return;
            if (n.nodeType === Node.TEXT_NODE) {
                var arr = [];
                collectTextNodes(n, arr);
                arr.forEach(function (t) { applyBrowserText(t, gen); });
            } else if (n.nodeType === Node.ELEMENT_NODE) {
                translateSubtreeBrowser(n, gen);
            }
        });
    }

    function startObserving() {
        if (!observer) observer = new MutationObserver(onMutations);
        observer.observe(document.body, {
            childList: true, subtree: true, characterData: true,
            attributes: true, attributeFilter: ATTRS,
        });
    }

    function stopObserving() {
        if (observer) { observer.disconnect(); observer.takeRecords(); }
        pending.clear();
        if (flushTimer) { clearTimeout(flushTimer); flushTimer = null; }
    }

    // ── Public operations ────────────────────────────────────────────────
    function revert(skipPersist) {
        generation++;
        stopObserving();
        htmlState.forEach(function (st, el) {
            if (el.isConnected && el.innerHTML === st.written) el.innerHTML = st.orig;
        });
        textState.forEach(function (st, node) {
            if (node.isConnected && node.nodeValue === st.written) node.nodeValue = st.orig;
        });
        attrState.forEach(function (states, el) {
            Object.keys(states).forEach(function (attr) {
                if (el.isConnected && el.getAttribute(attr) === states[attr].written) el.setAttribute(attr, states[attr].orig);
            });
        });
        htmlState.clear();
        textState.clear();
        attrState.clear();
        if (origDocTitle !== null) {
            document.title = origDocTitle;
            origDocTitle = null;
        }
        currentLang = '';
        currentMode = '';
        activeCatalog = null;
        translator = null;
        missingStrings.clear();
        document.documentElement.lang = SOURCE_LANG;
        if (!skipPersist) persistLang('');
        if (refreshControl) refreshControl();
    }

    function apply(lang, onProgress) {
        if (!lang) { revert(false); return Promise.resolve(true); }
        if (lang === currentLang) return Promise.resolve(true);
        if (currentLang) revert(true);

        // 1. Prefer bundled JSON i18n catalog if available for this language.
        if (jsonLangMap[lang]) {
            var gen = ++generation;
            return loadCatalog(lang).then(function (catalog) {
                if (gen !== generation) return true;
                activeCatalog = catalog;
                currentLang = lang;
                currentMode = 'json';
                document.documentElement.lang = lang;
                translateDocTitleJson();
                translateSubtreeJson(document.body);
                startObserving();
                persistLang(lang);
                if (refreshControl) refreshControl();
                return true;
            });
        }

        // 2. Fallback to Chromium's built-in on-device Translator API.
        if (!hasBrowserTranslator) return Promise.resolve(false);
        var opts = { sourceLanguage: SOURCE_LANG, targetLanguage: lang };
        return Translator.availability(opts).then(function (avail) {
            if (avail === 'unavailable') return false;
            return Translator.create({
                sourceLanguage: SOURCE_LANG,
                targetLanguage: lang,
                monitor: function (m) {
                    m.addEventListener('downloadprogress', function (e) { if (onProgress) onProgress(e.loaded); });
                },
            }).then(function (t) {
                var gen = ++generation;
                translator = t;
                activeCatalog = null;
                currentLang = lang;
                currentMode = 'browser';
                document.documentElement.lang = lang;
                return translateSubtreeBrowser(document.body, gen).then(function () {
                    if (gen !== generation) return true;
                    startObserving();
                    persistLang(lang);
                    if (refreshControl) refreshControl();
                    return true;
                });
            });
        });
    }

    // ── UI ───────────────────────────────────────────────────────────────
    function langLabel(code) {
        if (jsonLangMap[code] && jsonLangMap[code].label) return jsonLangMap[code].label;
        try { return new Intl.DisplayNames([code], { type: 'language' }).of(code); } catch (e) { return code; }
    }

    function activeMeta() {
        if (currentLang && jsonLangMap[currentLang]) return jsonLangMap[currentLang];
        return sourceMeta;
    }

    function buildControl() {
        var wrap = document.createElement('div');
        wrap.className = 'tp3d-translate';
        wrap.setAttribute('translate', 'no');
        var sel = document.createElement('select');
        sel.className = 'tp3d-translate-select';

        function fill() {
            var meta = activeMeta();
            sel.title = meta.selectTitle || sourceMeta.selectTitle;
            sel.setAttribute('aria-label', meta.selectAriaLabel || sourceMeta.selectAriaLabel);
            var browserTag = meta.browserTranslationTag || sourceMeta.browserTranslationTag;

            sel.innerHTML = '';
            var head = document.createElement('option');
            head.value = '__head';
            var headShort = !currentLang
                ? (sourceMeta.short || 'EN')
                : (jsonLangMap[currentLang] ? (jsonLangMap[currentLang].short || currentLang.toUpperCase()) : currentLang.toUpperCase());
            head.textContent = '\uD83C\uDF10 ' + headShort;
            head.disabled = true;
            sel.appendChild(head);

            if (currentLang) {
                var orig = document.createElement('option');
                orig.value = '';
                orig.textContent = meta.originalLabel || sourceMeta.originalLabel;
                sel.appendChild(orig);
            }

            // Bundled JSON i18n languages first (clean label, no browser-translation tag).
            jsonLangs.forEach(function (info) {
                if (info.code === currentLang) return;
                var o = document.createElement('option');
                o.value = info.code;
                o.textContent = info.label || langLabel(info.code);
                sel.appendChild(o);
            });

            // Browser-translated fallback languages, tagged clearly.
            browserLangs.forEach(function (entry) {
                if (entry.code === currentLang) return;
                var o = document.createElement('option');
                o.value = entry.code;
                o.textContent = langLabel(entry.code) + browserTag;
                sel.appendChild(o);
            });

            sel.value = '__head';
        }

        refreshControl = fill;

        sel.addEventListener('change', function () {
            var lang = sel.value;
            if (lang === '__head') return;
            sel.disabled = true;
            var head = sel.options[0];
            head.textContent = '\uD83C\uDF10 \u2026';
            sel.value = '__head';
            apply(lang, function (p) { head.textContent = '\uD83C\uDF10 ' + Math.round(p * 100) + '%'; })
                .catch(function (e) { console.warn('[TP3D translate] failed:', e); })
                .then(function () { sel.disabled = false; fill(); });
        });

        fill();
        wrap.appendChild(sel);
        return wrap;
    }

    function mount(control) {
        var host = document.querySelector('#sidebar .sidebar-title-row, #sidebar .sidebar-heading');
        if (host) {
            host.classList.add('tp3d-translate-host');
            host.appendChild(control);
        } else {
            control.classList.add('tp3d-translate-floating');
            document.body.appendChild(control);
        }
    }

    function probeBrowserLangs() {
        if (!hasBrowserTranslator) return Promise.resolve([]);
        var candidates = CANDIDATES.filter(function (c) { return !jsonLangMap[c]; });
        return Promise.all(candidates.map(function (c) {
            return Translator.availability({ sourceLanguage: SOURCE_LANG, targetLanguage: c })
                .then(function (a) { return a === 'unavailable' ? null : { code: c, avail: a }; })
                .catch(function () { return null; });
        })).then(function (res) { return res.filter(Boolean); });
    }

    function init() {
        var manifestPromise = fetch('/i18n/manifest.json', { cache: 'no-store' })
            .then(function (r) { return r.ok ? r.json() : null; })
            .catch(function () { return null; });

        manifestPromise.then(function (manifest) {
            if (manifest) {
                if (manifest.sourceMeta) {
                    Object.keys(manifest.sourceMeta).forEach(function (k) { sourceMeta[k] = manifest.sourceMeta[k]; });
                }
                if (Array.isArray(manifest.languages)) {
                    jsonLangs = manifest.languages;
                    jsonLangs.forEach(function (info) { jsonLangMap[info.code] = info; });
                }
            }
            var saved = (manifest && typeof manifest.savedLang === 'string' && manifest.savedLang)
                ? manifest.savedLang
                : storageGet();

            // The bundled languages don't wait for the browser's translator: its
            // availability() can stay unanswered, which would leave the page
            // without the menu.
            if (jsonLangs.length) {
                mount(buildControl());
                if (saved && jsonLangMap[saved]) {
                    apply(saved).catch(function (e) { console.warn('[TP3D i18n] restore failed:', e); });
                }
            }
            return probeBrowserLangs().then(function (okBrowser) {
                browserLangs = okBrowser;
                if (!browserLangs.length) return;
                if (jsonLangs.length) refreshControl();
                else mount(buildControl());

                // Unless a language was picked meanwhile.
                if (!saved || jsonLangMap[saved] || currentLang) return;
                var hit = browserLangs.filter(function (r) { return r.code === saved && r.avail === 'available'; })[0];
                if (hit) apply(hit.code).catch(function (e) { console.warn('[TP3D translate] restore failed:', e); });
            });
        });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();

    function translateValue(str) {
        if (!str || currentMode !== 'json' || !activeCatalog) return str;
        var out = lookupPlain(String(str), activeCatalog);
        return out !== null ? out : str;
    }

    function originalText(el) {
        if (!el) return '';
        if (el.nodeType === Node.TEXT_NODE) {
            var tst = textState.get(el);
            return (tst && el.nodeValue === tst.written) ? tst.orig : (el.nodeValue || '');
        }
        if (el.nodeType !== Node.ELEMENT_NODE) return '';
        var hst = htmlState.get(el);
        if (hst && el.innerHTML === hst.written) {
            var tmp = document.createElement('div');
            tmp.innerHTML = hst.orig;
            return tmp.textContent || '';
        }
        var parts = [];
        for (var i = 0; i < el.childNodes.length; i++) {
            parts.push(originalText(el.childNodes[i]));
        }
        return parts.join('');
    }

    window.tp3dT = translateValue;
    window.tp3dOriginalText = originalText;
    window.tp3dTranslate = {
        apply: apply,
        revert: function () { revert(false); },
        t: translateValue,
        originalText: originalText,
        getLang: function () { return currentLang || SOURCE_LANG; },
        getMode: function () { return currentMode || 'source'; },
        getMissing: function () { return Array.from(missingStrings).sort(); },
        reload: function () {
            if (currentMode !== 'json' || !currentLang) return Promise.resolve(false);
            var lang = currentLang;
            delete catalogCache[lang];
            revert(true);
            return apply(lang);
        },
        addTerms: function (terms) {
            terms.forEach(function (t) { if (t && NO_TRANSLATE.indexOf(t) < 0) NO_TRANSLATE.push(t); });
            buildTermRe();
            browserCache = {};
        },
    };
})();
