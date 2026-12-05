// Tutorial content for the Post-processing generator page.

function tp3dPostProcessPrepareSample() {
    if (typeof window.tp3dPostProcessTutorialPrepare === 'function') {
        window.tp3dPostProcessTutorialPrepare();
    }
}

function tp3dPostProcessToolStep(tool, title, text, waitSelector) {
    return {
        target: '.tool[data-tool="' + tool + '"] .tool-head',
        placement: 'right',
        title: title,
        text: text,
        waitFor: waitSelector ? tp3dTutorial.waitForClick(waitSelector) : tp3dTutorial.waitForClick('.tool[data-tool="' + tool + '"] .tool-head'),
        waitText: 'Open ' + title,
        onEnter: function() {
            var head = document.querySelector('.tool[data-tool="' + tool + '"] .tool-head');
            if (head) head.scrollIntoView({ block: 'nearest' });
        }
    };
}

function tp3dPostProcessTutorialWelcome() {
    return [
        {
            target: '#viewport',
            placement: 'left',
            title: 'Post-process your map',
            text: 'We prepared a real sample mountain map with a forest and lake. ' +
                  'Post-processing tools change this map and its preview immediately.'
        },
        {
            target: '#targetSummary',
            placement: 'right',
            title: 'Your map',
            text: 'The target summary shows which map or maps are selected for changes.'
        }
    ];
}

function tp3dPostProcessTutorialColor() {
    return [
        {
            target: '#paletteSelect',
            placement: 'right',
            title: 'Choose a palette',
            text: 'Choose a built-in palette to recolor the entire sample map.'
        },
        {
            target: '#paletteEdit',
            placement: 'right',
            title: 'Edit colors',
            text: 'Open the color editor to change roles individually or save a custom palette.'
        },
        tp3dPostProcessToolStep(
            'color_height',
            'Color by Height',
            'Open <b>Color by Height</b>, move the height bands, then click <b>Apply Color by Height</b>.',
            '[data-apply="color_height"]'
        )
    ];
}

function tp3dPostProcessTutorialContour() {
    return [
        tp3dPostProcessToolStep(
            'contour_lines',
            'Contour Lines',
            'Open <b>Contour Lines</b>, set the distance and thickness, then apply it to cut lines into the terrain.',
            '[data-apply="contour_lines"]'
        ),
        {
            target: '#viewport',
            placement: 'left',
            title: 'Inspect the result',
            text: 'Rotate and zoom the 3D preview to inspect the contour pieces.'
        }
    ];
}

function tp3dPostProcessTutorialNature() {
    return [
        tp3dPostProcessToolStep(
            'trees',
            'Trees',
            'Open <b>Trees</b>. The sample includes a forest area and a suitable map scale, so trees can be generated here.',
            '[data-apply="trees"]'
        ),
        tp3dPostProcessToolStep(
            'snow',
            'Procedural Snow',
            'Open <b>Procedural Snow</b>, adjust the threshold or coverage, then apply snow to the mountain terrain.',
            '[data-apply="snow"]'
        )
    ];
}

function tp3dPostProcessTutorialHardware() {
    return [
        tp3dPostProcessToolStep(
            'backplate',
            'Backplate',
            'Open <b>Backplate</b> to add a plate or shell beneath the sample map.',
            '[data-apply="backplate"]'
        ),
        tp3dPostProcessToolStep(
            'magnets',
            'Magnet Holes',
            'Open <b>Magnet Holes</b> to place round pockets in the underside.',
            '[data-apply="magnets"]'
        ),
        tp3dPostProcessToolStep(
            'dovetails',
            'Dovetail Connections',
            'Open <b>Dovetail Connections</b> to add joining recesses to tiled map edges.',
            '[data-apply="dovetails"]'
        )
    ];
}

window.TP3D_POST_PROCESS_TUTORIAL_MENU = {
    button: '#tutorialBtn',
    title: 'Post-processing Tutorials',
    offerTitle: 'Post-processing tutorials',
    offerText: '<b>New to Post-processing?</b> These guides prepare a real sample map and walk through the tools.',
    tutorials: [
        {
            id: 'post-process-overview',
            title: 'Post-process overview',
            description: 'Inspect the sample map and understand targets.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialWelcome
        },
        {
            id: 'post-process-color',
            title: 'Recolor and color by height',
            description: 'Change palettes and split colors across elevations.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialColor
        },
        {
            id: 'post-process-contour',
            title: 'Add contour lines',
            description: 'Cut elevation lines into the terrain.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialContour
        },
        {
            id: 'post-process-nature',
            title: 'Trees and procedural snow',
            description: 'Add a forest and natural mountain snow.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialNature
        },
        {
            id: 'post-process-hardware',
            title: 'Backplates and underside features',
            description: 'Add plates, magnets and dovetail connections.',
            prepare: tp3dPostProcessPrepareSample,
            steps: tp3dPostProcessTutorialHardware
        }
    ]
};

if (typeof tp3dTutorialMenu === 'function') {
    tp3dTutorialMenu(window.TP3D_POST_PROCESS_TUTORIAL_MENU);
}
