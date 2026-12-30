// Served in front of rect_editor.js: the readout's Rotation is a value to click and
// type in, like its Scale (tp3dEditPrintScale). It turns the area just as
// dragging the rotation handle does.

/** The area can be turned now: exactly when its rotation handle is shown. */
function tp3dRotationEditable() {
    if (!coords || typeof tp3dSetShapeRotation !== 'function') return false;
    return typeof tp3dCanRotateShape !== 'function' || tp3dCanRotateShape();
}

/** "45", "45°", "-30 deg", "12,5" -> whole degrees from -180 to 180, the same
 *  direction as on the handle (330 is -30); NaN otherwise. */
function tp3dParseRotation(value) {
    var s = String(value || '').trim().toLowerCase().replace(/\s*(°|deg|degrees?)$/, '')
        .replace(/^[\u2212\u2013]/, '-').replace(',', '.');
    if (!/^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(s)) return NaN;
    var typed = Math.round(Number(s));
    var degrees = ((typed + 180) % 360 + 360) % 360 - 180;
    // Half a turn is the same both ways: keep the sign that was typed.
    return degrees === -180 && typed > 0 ? 180 : degrees;
}

/** Turns the Rotation in the readout *el*, so far plain text, into a button. */
function tp3dAddRotationButton(el, rotationDeg) {
    if (rotationDeg == null || !tp3dRotationEditable()) return;
    var text = el.firstChild, label = '\nRotation: ', value = rotationDeg + '°';
    var at = text ? text.data.indexOf(label + value) : -1;
    if (at < 0) return;
    var rest = text.splitText(at + label.length);
    rest.deleteData(0, value.length);
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'tp3d-scale-edit tp3d-rotation-edit';
    btn.title = 'Click to enter a rotation in degrees: the drawn area is turned to it';
    btn.textContent = value;
    btn.addEventListener('click', function() { tp3dEditRotation(btn); });
    el.insertBefore(btn, rest);
}

// Enter (or leaving the field) applies the typed angle, Escape keeps the area
// as it is.
function tp3dEditRotation(btn) {
    var input = document.createElement('input');
    input.type = 'text';
    // The number pad on phones. Some have no minus: 330 is the same as -30.
    input.inputMode = 'numeric';
    input.className = 'tp3d-scale-input tp3d-rotation-input';
    input.value = btn.textContent;
    input.setAttribute('aria-label', 'Rotation in degrees');
    btn.replaceWith(input);
    TP3D_SCALE_EDITING = true; // readout updates wait, as for the Scale
    input.focus();
    input.select();
    var done = false;
    function finish(apply) {
        if (done) return;
        done = true;
        TP3D_SCALE_EDITING = false;
        var target = apply ? tp3dParseRotation(input.value) : NaN;
        var pending = TP3D_PENDING_SIZE_READOUT;
        TP3D_PENDING_SIZE_READOUT = null;
        if (pending) tp3dSetSizeReadout.apply(null, pending);
        else tp3dRefreshSizeReadout();
        if (!apply) return;
        if (isNaN(target)) {
            tp3dAlert('Enter an angle in degrees, like 45 or -30.', 'Rotation');
            return;
        }
        tp3dApplyRotation(target);
    }
    input.addEventListener('keydown', function(e) {
        if (e.key === 'Enter') { e.preventDefault(); finish(true); }
        else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
    });
    input.addEventListener('blur', function() { finish(true); });
}

/** What the rotation handle does, from the drag to letting go. */
function tp3dApplyRotation(degrees) {
    if (!tp3dRotationEditable() || degrees === Number(TP3D_SHAPE_ROTATION_DEG || 0)) return;
    tp3dSetShapeRotation(degrees);
    syncRotationHandlePosition();
    saveState();
    if (typeof updateStatus === 'function') updateStatus();
    tp3dRefreshSizeReadout();
}

// Leaving one field for the other value: applying the first rebuilds the
// readout, and the click would be lost with the old button.
document.addEventListener('mousedown', function(e) {
    var btn = e.target.closest && e.target.closest('#totalSizeInfo .tp3d-scale-edit');
    var input = document.querySelector('#totalSizeInfo .tp3d-scale-input');
    if (!btn || !input) return;
    e.preventDefault();
    var next = btn.classList.contains('tp3d-rotation-edit') ? '.tp3d-rotation-edit' : '.tp3d-scale-edit:not(.tp3d-rotation-edit)';
    input.blur();
    var notice = document.getElementById('tp3dNotice');
    if (notice && notice.classList.contains('open')) return;
    var fresh = document.querySelector('#totalSizeInfo ' + next);
    if (fresh) fresh.click();
});
