// Tutorial content for the Post-processing page
// (generators/postProcessGenerator.html), built on the engine in
// assets/tutorial.js. Inlined as a classic script *before* the page's own
// module runs, so everything of the page is looked up at step time, through
// the DOM -- the module's functions aren't globals. The one hook it exports,
// window.tp3dPostProcessTutorialPrepare, swaps the page onto a small sample
// map (post_process.create_post_process_tutorial_sample) that every tool
// taught here can be applied to.
//
// A tool card's settings (.tool-body) move into the floating #toolPanel over
// the 3D view while the card is open -- so a step that has the user change
// settings or click Apply focuses #toolPanel (plus #viewport where the tool
// is used in 3D), never the card in the sidebar. Backplate opens its own
// popup (#backplateModal, assets/shape_extras.js) instead.

function tp3dPpTool(tool) {
    return document.querySelector('.tool[data-tool="' + tool + '"]');
}

function tp3dPpPanelShown() {
    var panel = document.getElementById('toolPanel');
    return !!panel && !panel.hidden;
}

// Whether *tool*'s settings are showing: its card is open (its body in
// #toolPanel), the palette editor is in #toolPanel, or -- Backplate -- its
// popup is open.
function tp3dPpToolOpen(tool) {
    if (tool === 'backplate') {
        var modal = document.getElementById('backplateModal');
        return !!modal && modal.classList.contains('open');
    }
    if (tool === 'palette') {
        var palette = document.getElementById('palettePanel');
        return tp3dPpPanelShown() && !!palette && !palette.hidden;
    }
    var card = tp3dPpTool(tool);
    return !!card && card.classList.contains('open') && tp3dPpPanelShown();
}

// Closes whatever is open (tool panel, Backplate popup) through the page's
// own close buttons, so the page's own bookkeeping runs.
function tp3dPpCloseAll() {
    if (tp3dPpPanelShown()) {
        var close = document.getElementById('toolPanelClose');
        if (close) close.click();
    }
    var modal = document.getElementById('backplateModal');
    if (modal) modal.classList.remove('open');
}

// Every tutorial starts on a fresh sample map (the previous one, if any, is
// replaced). Returns the page's promise, so the steps only start once the
// sample is loaded in the 3D view.
function tp3dPostProcessPrepareSample() {
    tp3dPpCloseAll();
    if (typeof window.tp3dPostProcessTutorialPrepare !== 'function') return Promise.resolve();
    return window.tp3dPostProcessTutorialPrepare();
}

// First step of every sample-map tutorial: what it covers in one sentence,
// plus that it works on the sample map.
function tp3dPpIntroStep(title, text) {
    return {
        target: '#viewport',
        placement: 'left',
        title: title,
        text: text + '<br><br>You\'re working on a <b>sample map</b>, so your own maps stay untouched.'
    };
}

// "Click the tool to open it" -- done once its settings are showing.
function tp3dPpOpenStep(tool, title, text) {
    return {
        target: tool === 'palette' ? '#paletteEdit' : '.tool[data-tool="' + tool + '"] .tool-head',
        placement: 'right',
        title: title,
        text: text,
        waitFor: tp3dTutorial.waitUntil(function() { return tp3dPpToolOpen(tool); }),
        waitText: tool === 'palette' ? 'Click the pencil' : 'Click ' + title.replace(/^Open /, ''),
        skipIf: function() { return tp3dPpToolOpen(tool); }
    };
}

// Done once *tool* was really applied: Apply clicked, and then the page
// folded the tool away (it does that only on success, which may still come
// with a warning). A refused or failed Apply ("Click on the map to place it
// first") keeps the tool open with a warning or error in the status line,
// so the step waits for the next click.
function tp3dPpWaitForApplied(tool) {
    return function(done) {
        var clicked = false;
        function onClick(e) {
            if (e.target.closest && e.target.closest('[data-apply="' + tool + '"]')) clicked = true;
        }
        document.addEventListener('click', onClick, true);
        var id = setInterval(function() {
            if (!clicked) return;
            if (!tp3dPpToolOpen(tool)) { done(); return; }
            var status = document.getElementById('status');
            if (status && /\b(warn|error)\b/.test(status.className)) clicked = false;
        }, 250);
        return function() {
            clearInterval(id);
            document.removeEventListener('click', onClick, true);
        };
    };
}

// Change the settings in the open panel, then Apply. withViewport: the tool
// is also used in the 3D view (clicking trees, dovetail balls, placing,
// turning the view), so that is usable too.
// withViewport can also list more targets (e.g. '#viewTools' for Bottom).
function tp3dPpApplyStep(tool, title, text, withViewport) {
    return {
        target: !withViewport ? '#toolPanel'
            : ['#toolPanel', '#viewport'].concat(Array.isArray(withViewport) ? withViewport : []),
        placement: withViewport ? 'left' : 'right',
        width: 340,
        title: title,
        text: text,
        waitFor: tp3dPpWaitForApplied(tool),
        waitText: 'Click Apply',
        skippable: true
    };
}

// Settings in the open panel, explained -- the user moves on with Next.
function tp3dPpSettingsStep(title, text) {
    return {
        target: '#toolPanel',
        interactive: true,
        placement: 'right',
        width: 340,
        title: title,
        text: text
    };
}

// Hands a bundled sample file (sample_files/, picker_server.py's
// /get_sample_file) to one of the page's file inputs and fires 'change', so
// it goes through the same upload as a file picked by hand.
function tp3dPpSampleFileLoader(fileName, inputId, mimeType, what) {
    return function(button) {
        var label = button.textContent;
        button.disabled = true;
        button.textContent = 'Loading…';
        fetch('http://127.0.0.1:' + PORT + '/get_sample_file?name=' + encodeURIComponent(fileName))
            .then(function(r) {
                if (!r.ok) throw new Error('HTTP ' + r.status);
                return r.text();
            })
            .then(function(text) {
                var transfer = new DataTransfer();
                transfer.items.add(new File([text], fileName, { type: mimeType }));
                var input = document.getElementById(inputId);
                input.files = transfer.files;
                input.dispatchEvent(new Event('change', { bubbles: true }));
                button.textContent = label;
                button.disabled = false;
            })
            .catch(function() {
                button.disabled = false;
                button.textContent = label;
                if (typeof tp3dAlert === 'function') tp3dAlert('Could not load the sample ' + what + '.');
            });
    };
}

// What every placed tool (Text, SVG, Pin, 2D Heightmap) shares: click on
// the map to place, drag to move, X/Y for exact numbers.
var TP3D_PP_PLACE_HELP =
    '<b>Click on the map</b> in the 3D view to place it; a preview shows where it goes. Drag the preview to ' +
    'move it. For an exact spot, type <b>X</b> and <b>Y</b> (mm from the map center, the blue cross).';

// Look at the result in 3D (rotate / zoom), with Undo pointed out.
function tp3dPpResultStep(title, text) {
    return {
        target: ['#viewport', '#undoBtn'],
        interactive: true,
        placement: 'left',
        title: title,
        text: text + '<br><br>Not happy? <b>Undo</b> (bottom of the sidebar) takes the last step back.'
    };
}

// ---- "Post-processing basics" ----

function tp3dPostProcessTutorialWelcome() {
    return [
        tp3dPpIntroStep('Post-processing basics',
            'Add finishing touches to a generated map: colors, trees, snow, a backplate and more.'),
        {
            target: '#viewport',
            placement: 'left',
            title: 'The 3D view',
            text: 'This is your map in 3D. Every change the tools make shows up here.'
        },
        {
            target: '#targetSummary',
            placement: 'right',
            title: 'Which map',
            skipIf: function() { var el = document.getElementById('targetSummary'); return !el || el.style.display === 'none'; },
            text: 'This shows which map the tools change. For a map made of several tiles, all tiles are changed ' +
                  'together.'
        },
        {
            target: '#tools',
            placement: 'right',
            title: 'The tools',
            text: 'Click a tool to open its settings next to the 3D view. Most tools show a <b>preview</b> while ' +
                  'you change the settings.<br><br>' +
                  'Nothing changes on your map until you click <b>Apply</b>. A tool that is already used on the ' +
                  'map gets a green badge.'
        },
        {
            target: '#undoBtn',
            placement: 'right',
            title: 'Undo',
            text: '<b>Undo</b> takes the last applied step back, one at a time.'
        },
        {
            // The buttons, not #mapsBox: that box is always as wide as the
            // open browser. The browser itself counts only while it's open.
            target: ['#mapsBox .maps-bar', '#mapsPanel'],
            placement: 'left',
            title: 'My Maps',
            text: '<b>My Maps</b> lists the maps you saved. Click one to open it here.<br><br>' +
                  '<b>Save</b> adds the map shown to My Maps, or stores the changes you made to it since you last ' +
                  'saved it. A map you don\'t save isn\'t kept there.'
        },
        {
            target: '#exportDock',
            placement: 'left',
            title: 'Export',
            text: 'When you\'re done, <b>Export</b> writes the map and all its parts into your export folder, ' +
                  'ready for the slicer.<br><br>' +
                  'If you changed the map in this window, <b>export it again</b>: files exported earlier ' +
                  'don\'t include those changes.'
        },
        {
            target: '#doneBtn',
            placement: 'right',
            title: 'Done',
            text: 'Everything you apply is already in Blender. <b>Done</b> just closes this page.'
        }
    ];
}

// ---- "Color by Height" ----

function tp3dPostProcessTutorialColor() {
    return [
        tp3dPpIntroStep('Color by Height',
            'Color the terrain by its height, like green valleys and snowy peaks.'),
        tp3dPpOpenStep('color_height', 'Open Color by Height',
            'Click <b>Color by Height</b>.'),
        {
            // Starts from an empty panel: no colors, natural edge off.
            target: ['#ch_addBand', '#ch_ramp'],
            placement: 'right',
            width: 340,
            title: 'Add two colors',
            text: 'The bar is the terrain, from the lowest point (bottom) to the highest (top). Each pin is where ' +
                  'a color starts.<br><br>Click <b>+ Add color</b> twice, or double-click the bar.',
            onEnter: function() { if (window.tp3dPpColorHeight) window.tp3dPpColorHeight.reset(); },
            waitFor: tp3dTutorial.waitUntil(function() {
                return window.tp3dPpColorHeight && window.tp3dPpColorHeight.state().pins >= 2;
            }),
            waitText: 'Add two colors'
        },
        {
            target: ['#ch_ramp', '#ch_rampLabels'],
            placement: 'right',
            width: 340,
            title: 'Pick the colors',
            text: 'Click the <b>color square</b> next to each pin and pick a color, like grey for rock and white ' +
                  'for snow.<br><br><b>Drag a pin</b> to move where its color starts.',
            waitFor: tp3dTutorial.waitUntil(function() {
                var s = window.tp3dPpColorHeight && window.tp3dPpColorHeight.state();
                return s && s.pins >= 2 && s.picked >= 2;
            }),
            waitText: 'Pick both colors'
        },
        {
            target: function() { var n = document.getElementById('ch_noise'); return n ? n.closest('.ch-heading') : null; },
            placement: 'right',
            width: 340,
            title: 'Natural edge',
            text: 'Turn on <b>Natural edge</b> for a wavy border between the colors instead of a straight cut.',
            waitFor: tp3dTutorial.waitUntil(function() {
                return window.tp3dPpColorHeight && window.tp3dPpColorHeight.state().edge;
            }),
            waitText: 'Turn on Natural edge'
        },
        tp3dPpApplyStep('color_height', 'Apply',
            '<b>Amplitude</b> sets how far the edge waves, <b>Scale</b> how wide its waves are. The 3D view ' +
            'shows a preview.<br><br>Click <b>Apply</b> when you like it.'),
        tp3dPpResultStep('Your colored map', 'The colors are now on the map. Rotate the view to see them from all sides.')
    ];
}

// ---- "Add contour lines" ----

function tp3dPostProcessTutorialContour() {
    return [
        tp3dPpIntroStep('Add contour lines',
            'Cut contour lines into the Terrain'),
        tp3dPpOpenStep('contour_lines', 'Open Contour Lines', 'Click <b>Contour Lines</b>.'),
        tp3dPpApplyStep('contour_lines', 'Set the lines',
            '<ul class="tp3d-tut-list">' +
            '<li><b>Distance:</b> the height between two lines, in real meters</li>' +
            '<li><b>Offset:</b> shifts every line up or down</li>' +
            '<li><b>Line thickness:</b> how wide each line is printed, in mm</li></ul>' +
            'The defaults work well for this sample. Click <b>Apply Contour Lines</b>.'),
        tp3dPpResultStep('Inspect the result',
            'Rotate and zoom in to see the lines. They are a separate part (white), so you can print them in ' +
            'another color.')
    ];
}

// ---- "Trees and Procedural Snow" ----

function tp3dPostProcessTutorialNature() {
    return [
        tp3dPpIntroStep('Trees and snow',
            'Plant trees on the forest and let snow settle on the peaks.'),
        tp3dPpOpenStep('trees', 'Open Trees',
            '<b>Trees</b> spreads small 3D trees over the forest (the dark green area), at their real size for ' +
            'the map\'s scale. Click it.'),
        tp3dPpSettingsStep('Plant the trees',
            'Forest Texture gets populated with Trees, but you can manually Add trees by clicking on the Map.' +
            '<ul class="tp3d-tut-list">' +
            '<li><b>Shape:</b> pine, round or mixed trees</li>' +
            '<li><b>Crown width</b> and <b>Spacing:</b> in real meters</li>' +
            '<li><b>Seed:</b> shuffles where each tree stands</li></ul>'),
        (function() {
            var before = 0;
            function added() {
                return typeof window.tp3dPpTreesAddedCount === 'function' ? window.tp3dPpTreesAddedCount() : 0;
            }
            return {
                target: ['#viewport', '#toolPanel'],
                placement: 'left',
                title: 'Add a tree by hand',
                text: 'Click on <b>open ground</b> in the 3D view, outside the forest, to place a tree there.' +
                      '<br><br>Clicking a tree switches it off.',
                onEnter: function() { before = added(); },
                waitFor: tp3dTutorial.waitUntil(function() { return added() > before; }),
                waitText: 'Click on the map',
                skippable: true
            };
        })(),
        tp3dPpApplyStep('trees', 'Apply the trees',
            'Click <b>Apply Trees</b> to plant them.', true),
        tp3dPpOpenStep('snow', 'Open Procedural Snow',
            '<b>Procedural Snow</b> paints snow where it would settle in nature: higher up, on gentler ground ' +
            'and in hollows. Click it.'),
        tp3dPpApplyStep('snow', 'Let it snow',
            '<ul class="tp3d-tut-list">' +
            '<li><b>Coverage:</b> how much of the possible ground gets snow</li>' +
            '<li><b>Snow threshold:</b> where snow starts. A blue plane in the 3D view shows the height while you ' +
            'change it</li>' +
            '<li><b>Threshold softness:</b> a hard snow line, or snow that fades in gradually</li>' +
            '<li><b>Max slope:</b> snow never lies on ground steeper than this</li>' +
            '<li><b>Patchiness</b> and <b>Patch size:</b> one even blanket or broken patches</li>' +
            '<li><b>Seed:</b> shuffles the patches, keeping the same settings</li></ul>' +
            'Click <b>Apply Snow</b>.', true),
        tp3dPpResultStep('Your nature map', 'Rotate and zoom in to see the trees and the snow.')
    ];
}

// ---- "Backplate" ----

function tp3dPpBackplateOpen() { return tp3dPpToolOpen('backplate'); }

function tp3dPpBackplateBox() {
    var modal = document.getElementById('backplateModal');
    return modal ? modal.querySelector('.tp3d-modal-box') : null;
}

// One step inside the Backplate popup, done once *done(state)* is true for
// shape_extras.js's tp3dBackplateTextState(). *onEnter* runs as it starts;
// *extraTarget*: another element to keep usable (the icon picker).
function tp3dPpBackplateStep(title, text, done, waitText, onEnter, extraTarget) {
    return {
        // A list may hold elements and selectors, not functions: resolve here.
        target: function() { return extraTarget ? [tp3dPpBackplateBox(), extraTarget] : tp3dPpBackplateBox(); },
        placement: 'right',
        title: title,
        text: text,
        onEnter: onEnter || undefined,
        waitFor: tp3dTutorial.waitUntil(function() {
            return typeof tp3dBackplateTextState === 'function' && done(tp3dBackplateTextState());
        }),
        waitText: waitText,
        skippable: true
    };
}

function tp3dPostProcessTutorialBackplate() {
    return [
        tp3dPpIntroStep('Backplate',
            'Add a plate or shell under your map, with text around it if you like.'),
        tp3dPpOpenStep('backplate', 'Open Backplate', 'Click <b>Backplate</b>.'),
        tp3dPpBackplateStep('Choose a plate',
            'Under <b>Plate / Shell</b>, pick <b>Solid Plate</b>. The top and side views show what you get.',
            function(s) { return s.plate === 'SOLID_PLATE'; }, 'Pick Solid Plate'),
        tp3dPpBackplateStep('Choose a text layout',
            'Under <b>Text Layout</b>, pick <b>Outer Edge</b> (text on the plate around the map) or ' +
            '<b>Front Face</b> (text on the plate\'s front side).',
            function(s) { return s.layout !== 'NONE'; }, 'Pick a text layout',
            // Starts with no layout and empty text fields, so the user picks
            // one and fills in blank inputs.
            function() { if (typeof tp3dResetBackplateText === 'function') tp3dResetBackplateText('NONE'); }),
        tp3dPpBackplateStep('Write your text',
            'Type into the <b>Title</b> field. The other fields follow counter-clockwise around the map.' +
            '<br><br>Codes like <b>{name}</b>, <b>{length}</b> or <b>{elevation}</b> are filled in with your ' +
            'track\'s data. The top view shows where each text goes.',
            function(s) { return s.text; }, 'Type some text'),
        tp3dPpBackplateStep('Add an icon',
            'Click the <b>icon button</b> in front of a text field. Pick one of the icons at the top, or search ' +
            'more than 7000 icons by name (bike, mountain, flag…).',
            function(s) { return s.icon; }, 'Pick an icon', null, '#tp3dIconPicker .tp3d-modal-box'),
        {
            target: tp3dPpBackplateBox,
            placement: 'right',
            title: 'Apply the backplate',
            text: 'Change the <b>Font</b> and <b>Text Size</b> if you like, then click <b>Apply Backplate</b>.',
            // Apply closes the popup, and so does Close / ✕.
            waitFor: tp3dTutorial.waitUntil(function() { return !tp3dPpBackplateOpen(); }),
            waitText: 'Click Apply Backplate',
            skippable: true,
            skipIf: function() { return !tp3dPpBackplateOpen(); }
        },
        tp3dPpResultStep('Your backplate', 'Rotate the view to see the plate from all sides.<br><br>' +
            'On a map made of several tiles with a Solid Plate, a <b>Backplate Text</b> tool shows up below ' +
            'Backplate, for text on the plate\'s outer border.')
    ];
}

// ---- "Magnet holes" ----

function tp3dPostProcessTutorialMagnets() {
    return [
        tp3dPpIntroStep('Magnet holes',
            'Cut pockets for magnets into the underside, to hang your map on a fridge or board.'),
        tp3dPpOpenStep('magnets', 'Open Magnet Holes', 'Click <b>Magnet Holes</b>.'),
        tp3dPpApplyStep('magnets', 'Place the magnet holes',
            'Set <b>Diameter</b> and <b>Depth</b> to your magnets, with a little extra room. <b>Count per map</b> ' +
            'and <b>Edge margin</b> set how many holes there are and how far from the edge.<br><br>' +
            'The red discs show where the holes go. Click <b>Bottom</b> (top left) to look at the ' +
            'underside.<br><br>Click <b>Apply Magnet Holes</b>.', ['#viewTools']),
        tp3dPpResultStep('Your magnet holes', 'Look at the underside to see the holes. Glue the magnets in ' +
            'after printing.')
    ];
}

// ---- "Dovetail connections" ----

function tp3dPostProcessTutorialDovetails() {
    return [
        tp3dPpIntroStep('Dovetail connections',
            'Cut dovetail recesses into the bottom edges, to join map tiles with a connector piece.'),
        tp3dPpOpenStep('dovetails', 'Open Dovetail Connections', 'Click <b>Dovetail Connections</b>.'),
        tp3dPpApplyStep('dovetails', 'Choose the sides',
            'Click the <b>balls</b> on the map\'s edges in the 3D view to choose which sides get a dovetail: ' +
            'orange = cut, grey = skip. Or click <b>All sides</b>.<br><br>' +
            'On a map made of tiles, <b>Between tiles</b> picks only the edges where two tiles meet.<br><br>' +
            'Click <b>Apply Dovetails</b>.', true),
        tp3dPpResultStep('Your dovetails', 'Click <b>Bottom</b> (top left) to see the recesses on the ' +
            'underside.<br><br>One <b>connector</b> per cut side now lies beside the map. Print them ' +
            'with it to join it to another map.')
    ];
}

// ---- "Text, SVG and Pins" ----

var TP3D_PP_TYPE_HELP =
    '<b>Type</b> decides how it ends up on the print:<ul class="tp3d-tut-list">' +
    '<li><b>Paint:</b> painted onto the surface in the <b>Color</b> you pick (multi-color printer)</li>' +
    '<li><b>Single Extr.:</b> its own part in a recess with a small gap. Print it separately and press it in</li>' +
    '<li><b>Multi Extr.:</b> its own part that fits exactly, printed together with the map on a multi-color ' +
    'printer</li>' +
    '<li><b>Cut in:</b> engraved into the surface</li></ul>';

function tp3dPpSvgChosen() {
    var name = document.getElementById('sv_name');
    var raw = !name ? '' : (typeof window.tp3dOriginalText === 'function' ? window.tp3dOriginalText(name) : name.textContent);
    return !!raw && raw.trim() !== 'No SVG chosen';
}

function tp3dPostProcessTutorialPlace() {
    return [
        tp3dPpIntroStep('Text, SVG and Pins',
            'Put text, your own shapes and pins on the map.'),
        tp3dPpOpenStep('text', 'Open Text',
            '<b>Text</b> puts words on your map, like the name of a peak or the date of your tour. Click it.'),
        tp3dPpSettingsStep('Write your text',
            'Type your text into <b>Text</b>, pick a <b>Font</b> and set the <b>Size</b> (letter height in mm).' +
            '<br><br><b>Side:</b> on top of the map, or on its underside.<br><br>' + TP3D_PP_TYPE_HELP +
            'Then click <b>Next</b>.'),
        tp3dPpApplyStep('text', 'Place the text',
            TP3D_PP_PLACE_HELP + '<br><br><b>Rotation</b> turns it.<br><br>Then click <b>Apply Text</b>.', true),
        tp3dPpOpenStep('svg', 'Open SVG Import',
            '<b>SVG Import</b> puts any outline from an SVG file on the map, like a logo or a symbol. Click it.'),
        {
            target: function() {
                var pick = document.getElementById('sv_pick');
                return pick ? pick.closest('.file-pick') : null;
            },
            placement: 'right',
            title: 'Choose an SVG file',
            text: 'Click <b>Choose SVG…</b> to pick a file.<br><br>No SVG file at hand? Use our sample star.',
            buttons: [{ label: 'Use sample SVG', onClick: tp3dPpSampleFileLoader('star.svg', 'sv_file', 'image/svg+xml', 'SVG file') }],
            waitFor: tp3dTutorial.waitUntil(tp3dPpSvgChosen),
            waitText: 'Choose an SVG file',
            skipIf: tp3dPpSvgChosen
        },
        tp3dPpApplyStep('svg', 'Place the SVG',
            '<b>Scale</b> sets its size; the size in mm is shown below it. <b>Side</b> and <b>Type</b> work like ' +
            'for Text.<br><br>' + TP3D_PP_PLACE_HELP + '<br><br>Then click <b>Apply SVG</b>.', true),
        tp3dPpOpenStep('pin', 'Open Pin',
            'A <b>Pin</b> marks a spot, like a summit or a place you stayed. Click it.'),
        tp3dPpApplyStep('pin', 'Place a pin',
            '<ul class="tp3d-tut-list">' +
            '<li><b>Style:</b> a small pin, or a flag on a pole (turn the flag with <b>Rotation</b>)</li>' +
            '<li><b>Cut a socket for the pin:</b> the pin is printed separately and pushed into a hole in the ' +
            'map. <b>Clearance</b> makes the hole a bit bigger so it fits</li>' +
            '<li>The boxes at the bottom set its size in mm</li></ul>' +
            TP3D_PP_PLACE_HELP + '<br><br>Then click <b>Apply Pin</b>.', true),
        tp3dPpResultStep('Your marked map', 'Rotate and zoom in to see the text, the shape and the pin.')
    ];
}

// ---- "Bottom Mark and 2D Heightmap" ----

function tp3dPpHeightmapLocked() {
    var locked = document.getElementById('hm_locked');
    return !!locked && !locked.hidden;
}
function tp3dPpHeightmapReady() {
    var settings = document.getElementById('hm_settings');
    return !!settings && !settings.disabled;
}

function tp3dPostProcessTutorialUnderside() {
    return [
        tp3dPpIntroStep('Bottom Mark and 2D Heightmap',
            'Put the map\'s name and your track\'s elevation profile on its underside.'),
        tp3dPpOpenStep('bottom_mark', 'Open Bottom Mark',
            '<b>Bottom Mark</b> writes each map\'s name onto its underside. Handy for telling tiles apart. ' +
            'Click it.'),
        tp3dPpApplyStep('bottom_mark', 'Mark the underside',
            'The list shows every map that gets a name.<br><br>' +
            '<b>Engrave only:</b> on, the name is only cut in. Off, the cut is filled with the name as its ' +
            'own part, for a second color.<br><br>' +
            'Click <b>Bottom</b> below the 3D view to look at the underside. Then click ' +
            '<b>Apply Bottom Mark</b>.', ['#viewTools']),
        tp3dPpOpenStep('heightmap', 'Open 2D Heightmap',
            'The <b>2D Heightmap</b> adds the elevation profile of a track (from a GPX file) to the underside: ' +
            'every climb and descent of your tour. Click it.'),
        {
            target: '#toolPanel',
            placement: 'right',
            title: 'A Premium feature',
            text: 'The 2D Heightmap is part of <b>TrailPrint3D Premium</b>, so it can\'t be applied in this ' +
                  'version. That\'s the end of this tutorial.',
            skipIf: function() { return !tp3dPpHeightmapLocked(); }
        },
        {
            target: function() {
                var pick = document.getElementById('hm_pick');
                return pick ? pick.closest('.file-pick') : null;
            },
            placement: 'right',
            title: 'Choose a track',
            text: 'If your map was made with a track, it is used (<b>Scene track</b>). Otherwise click ' +
                  '<b>Choose GPX…</b> to pick a GPX file.<br><br>No GPX file at hand? Use our sample route.',
            buttons: [{ label: 'Use sample GPX file', onClick: tp3dPpSampleFileLoader('BetweenLakes.gpx', 'hm_file', 'application/gpx+xml', 'GPX file') }],
            waitFor: tp3dTutorial.waitUntil(tp3dPpHeightmapReady),
            waitText: 'Choose a GPX file',
            skipIf: function() { return tp3dPpHeightmapLocked() || tp3dPpHeightmapReady(); }
        },
        Object.assign(tp3dPpApplyStep('heightmap', 'Place the profile',
            '<b>Length</b> and <b>Height</b> set the size of the profile in mm.<br><br>' +
            'It always goes on the underside: click <b>Bottom</b> below the 3D view to look at it. ' +
            TP3D_PP_PLACE_HELP + '<br><br>Then click <b>Apply 2D Heightmap</b>.', ['#viewTools']),
            { skipIf: tp3dPpHeightmapLocked }),
        {
            target: ['#viewport', '#viewTools', '#undoBtn'],
            interactive: true,
            placement: 'left',
            title: 'Check the underside',
            text: 'Click <b>Bottom</b> to see the underside, and <b>Top</b> to go back.<br><br>' +
                  'Not happy? <b>Undo</b> (bottom of the sidebar) takes the last step back.',
            skipIf: tp3dPpHeightmapLocked
        }
    ];
}

window.TP3D_POST_PROCESS_TUTORIAL_MENU = {
    button: '#tutorialBtn',
    title: 'Post-processing Tutorials',
    offerId: 'offer-post-process',
    offerTitle: 'Post-processing tutorials',
    offerText: '<b>New to Post-processing?</b> There are <b>interactive tutorials</b> that walk you through ' +
               'the tools on a sample map, so your own map stays untouched.<br><br>They\'re completely ' +
               '<b>optional</b> — click <b>Tutorials</b> to pick one, or skip them and start on your own. ' +
               'The button stays here at the top of the sidebar for later.',
    tutorials: [
        {
            id: 'post-process-overview',
            title: 'Post-processing basics',
            description: 'The 3D view, the tools, Undo, My Maps and Export.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialWelcome
        },
        {
            id: 'post-process-color',
            title: 'Color by Height',
            description: 'Color the terrain by its height.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialColor
        },
        {
            id: 'post-process-contour',
            title: 'Add contour lines',
            description: 'Cut lines of equal height into the terrain.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialContour
        },
        {
            id: 'post-process-nature',
            title: 'Trees and Procedural Snow',
            description: 'Plant trees on the forest and let snow settle on the mountain.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialNature
        },
        {
            id: 'post-process-backplate',
            title: 'Backplate',
            description: 'Add a plate or shell under the map, with text around it.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialBackplate
        },
        {
            id: 'post-process-magnets',
            title: 'Magnet holes',
            description: 'Cut pockets for magnets into the underside.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialMagnets
        },
        {
            id: 'post-process-dovetails',
            title: 'Dovetail connections',
            description: 'Cut recesses into the edges to join map tiles.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialDovetails
        },
        {
            id: 'post-process-place',
            title: 'Text, SVG and Pins',
            description: 'Put text, your own shapes and pins on the map.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialPlace
        },
        {
            id: 'post-process-underside',
            title: 'Bottom Mark and 2D Heightmap',
            description: 'Write the map\'s name and your track\'s elevation profile on the underside.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialUnderside
        }
    ]
};

if (typeof tp3dTutorialMenu === 'function') {
    tp3dTutorialMenu(window.TP3D_POST_PROCESS_TUTORIAL_MENU);
}
