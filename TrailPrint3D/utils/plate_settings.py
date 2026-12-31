"""Backplate settings from before Solid Plate and Shell had their own: they
shared one height (plateThickness), and the border was a percentage of the
map's size (outerBorderSize) instead of mm per side (plateBorder)."""

# What the percentage was by default: a value nobody chose starts at today's
# default instead.
_OLD_DEFAULT_BORDER = 20


def border_mm(percent, obj_size):
    """The old border in mm per side, on a map of *obj_size* mm."""
    return round(float(percent) * float(obj_size) / 20.0) / 10.0


def upgrade_built_plate(plate_mode, settings, obj_size):
    """Settings a map's backplate was built with (BackplateSettings): the
    exact values under today's names. Changed in place."""
    if "outerBorderSize" not in settings or "plateBorder" in settings:
        return
    settings["plateBorder"] = border_mm(settings.pop("outerBorderSize"), obj_size)
    if plate_mode == "SHELL" and "plateThickness" in settings:
        settings["shellExtraHeight"] = settings.pop("plateThickness")


def keep_old_border(tp3d):
    """Settings from before plateBorder were just applied to the scene."""
    percent = tp3d.outerBorderSize
    if percent != _OLD_DEFAULT_BORDER:
        tp3d.plateBorder = border_mm(percent, tp3d.objSize)
    else:
        tp3d.property_unset("plateBorder")
    tp3d.property_unset("outerBorderSize")


def upgrade_scene(tp3d):
    """A scene saved before plateBorder."""
    if tp3d.is_property_set("outerBorderSize") and not tp3d.is_property_set("plateBorder"):
        keep_old_border(tp3d)
