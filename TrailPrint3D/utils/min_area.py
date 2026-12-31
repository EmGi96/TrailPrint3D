"""The one Smallest area all elements share (tp3d.el_minArea). A scene, preset
or page settings from before it keeps each element's own old threshold
(tp3d.el_minAreaOwn) until the shared value is edited."""

# The old thresholds and what they were by default.
OLD_AREAS = {
    "col_wArea": 1.0,
    "col_fArea": 10.0,
    "col_scrArea": 1.0,
    "col_cArea": 1.0,
    "col_grArea": 1.0,
    "col_faArea": 1.0,
    "col_glArea": 1.0,
    "el_xArea": 1.0,
    "el_wcMinFeatureArea": 2.0,
}
_LAND_COVER_AREA = "el_wcMinFeatureArea"
_CUSTOM_AREA = 1.0

# A river is long and thin, not small: its bits only go below this.
RIVER_AREA = 1.0


def min_area(tp3d, old_attr):
    """Smallest area (mm2) of the element whose old threshold is *old_attr*."""
    return float(getattr(tp3d, old_attr) if tp3d.el_minAreaOwn else tp3d.el_minArea)


def shared_or(tp3d, own):
    """The same for a threshold that isn't a scene property (custom slots)."""
    return float(own if tp3d.el_minAreaOwn else tp3d.el_minArea)


def keep_old_areas(tp3d, always=False):
    """Settings from before el_minArea were just applied: if a threshold was
    changed (or *always*), every element keeps its own. The shared field then
    shows the largest one."""
    old = {attr: float(getattr(tp3d, attr)) for attr in OLD_AREAS}
    changed = any(abs(old[attr] - default) > 1e-4 for attr, default in OLD_AREAS.items())
    slots = tp3d.custom_osm[: tp3d.custom_osm_count]
    changed = changed or any(abs(slot.area - _CUSTOM_AREA) > 1e-4 for slot in slots)
    if not (changed or always):
        tp3d.property_unset("el_minArea")
        tp3d.property_unset("el_minAreaOwn")
        return
    if tp3d.elementSource == "OSM":
        shown = max(value for attr, value in old.items() if attr != _LAND_COVER_AREA)
    else:
        shown = old[_LAND_COVER_AREA]
    tp3d.el_minArea = shown  # first: editing it clears el_minAreaOwn
    tp3d.el_minAreaOwn = True


def upgrade_scene(tp3d):
    """A scene saved before el_minArea."""
    if not (tp3d.is_property_set("el_minArea") or tp3d.is_property_set("el_minAreaOwn")):
        keep_old_areas(tp3d)
