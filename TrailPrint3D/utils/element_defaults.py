"""The map elements a new user starts with. They started off before, so
settings saved back then keep what they had off."""

from .part_width import has_stored_settings

# On by default since then.
ELEMENTS_ON = (
    "show_water", "col_wBodiesActive", "el_oActive", "col_fActive", "col_scrActive", "col_cActive",
    "col_grActive", "el_bActive", "show_roads", "el_sRailwayActive",
)
ROAD_TYPES_ON = frozenset({"major", "minor", "residential", "pedestrian"})


def upgrade_scene(tp3d):
    """Keep the elements of a scene from before off. Blender only stores what
    was changed: a scene with other settings but without these is from before,
    a new one has none at all. Writes them out, so it is asked only once.
    Before anything else is set in the scene, but after part_width's check."""
    missing = [attr for attr in ELEMENTS_ON if not tp3d.is_property_set(attr)]
    if not missing:
        return
    if has_stored_settings(tp3d):
        from ..props import ensure_road_types  # deferred to avoid circular import at load time

        for attr in missing:
            setattr(tp3d, attr, False)
        ensure_road_types(tp3d, defaults=())
    else:
        keep_scene_values(tp3d)


def keep_scene_values(tp3d):
    """Before a file is saved: write the values out, for upgrade_scene()."""
    for attr in ELEMENTS_ON:
        if not tp3d.is_property_set(attr):
            setattr(tp3d, attr, getattr(tp3d, attr))


def turn_off_missing(tp3d, attrs, road_types):
    """Settings from a file were just applied: off is what it doesn't have
    (only *attrs* and *road_types* were in it)."""
    from ..props import set_road_active  # deferred to avoid circular import at load time

    for attr in ELEMENTS_ON:
        if attr not in attrs:
            setattr(tp3d, attr, False)
    for road_id in ROAD_TYPES_ON - set(road_types):
        set_road_active(tp3d, road_id, False)
