"""What the separate elements of a map cover, planned together before any of
them is built:

- Minimum part width (el_minPartWidth): dense patches merge, scattered ones
  become part of the map (weighted_areas.py), then nothing is thin any more
  (part_width.py).
- The gaps between ski slopes that are too small to print (ski_shapes.py).
- "Combine ski parts into one object" (el_xSkiUnion): slope areas and ski areas
  are one element, in one piece with the slope lines.

Minimum part width is the Map Generator's: on neighboring tiles, what one
decides at a seam would not fit the other."""

from dataclasses import dataclass

import bpy  # type: ignore
from bpy.app.translations import pgettext_rpt as _rpt

from ... import progress as _progress
from .. import geometry2d as _g2d
from .. import own_modes
from ..flat_shapes import EMPTY, areas_only, common, grown, meshable, minus, parts, union
from ..keep_edge import KEPT_EDGE, outer_edge
from ..min_area import OLD_AREAS, min_area
from ..osm import extras as _extras
from ..part_width import (
    SMALLEST_PATCH,
    SMALLEST_WATER,
    PartElement,
    part_regions,
    river_width,
)
from ..ski_shapes import RESORTS, SKI_RUNS, SLOPE_AREAS, fill_ski_gaps, without_corners
from ..weighted_areas import weighted_areas

WATERS = ("water", "ocean")
_SLOPES, _RESORTS = SLOPE_AREAS.lower(), RESORTS.lower()
_OWN_AREAS = {
    "forest": "col_fArea", "scree": "col_scrArea", "city": "col_cArea", "greenspace": "col_grArea",
    "farmland": "col_faArea", "glacier": "col_glArea", "water": "col_wArea",
}


@dataclass
class PlannedArea:
    """One element that is a separate piece."""

    region: object
    whole: object = None  # with what stays in its look in the kept edge (water is level there, too)
    final: bool = False  # it keeps its gaps already


@dataclass
class SkiPiece:
    """Everything ski in one piece."""

    runs: tuple  # the kinds of the lines in it
    areas: str | None = None  # the element that is one with them
    slopes: object = None  # where that is slope areas; the rest is ski areas
    line: object = None  # its lines as one strip
    floor: float | None = None


def element_label(key):
    kind = key.upper()
    return _extras.EXTRAS_BY_KIND[kind].label if kind in _extras.EXTRAS_BY_KIND else key.capitalize()


def part_width(gen):
    """Minimum part width (mm) on this map, 0 for off."""
    return float(bpy.context.scene.tp3d.el_minPartWidth) if gen.runtime.keepEdge else 0.0


def ski_piece(tp3d):
    """A new SkiPiece, or None when slopes and lifts aren't to be one."""
    if not tp3d.el_xSkiUnion or tp3d.elementSource != "OSM" or not own_modes.strip_apart(tp3d, "SKISLOPE"):
        return None
    runs = tuple(k for k in SKI_RUNS if _extras.kind_active(tp3d, k))
    return SkiPiece(runs) if runs else None


def is_planned(gen, key):
    """Whether *key* is planned here before it is built."""
    if own_modes.element_mode(bpy.context.scene.tp3d, key) != own_modes.SINGLE:
        return False
    return part_width(gen) > 0 or (gen.runtime.ski is not None and key in (_SLOPES, _RESORTS))


def fetch_threshold(gen, key):
    """The Smallest area coloring_main() applies to it: None for its own. With
    Minimum part width it counts for the finished pieces instead."""
    if part_width(gen) <= 0:
        return None
    if key in WATERS and bpy.context.scene.tp3d.el_minAreaOwn:
        return None
    return 0.0


def _own_area(tp3d, key):
    """An element's own Smallest area (mm2)."""
    if tp3d.elementSource == "WORLDCOVER":
        return min_area(tp3d, "el_wcMinFeatureArea")
    attr = _OWN_AREAS.get(key)
    if attr in OLD_AREAS:
        return min_area(tp3d, attr)
    return _extras.area_threshold(tp3d, key.upper()) if key.upper() in _extras.EXTRAS_BY_KIND else 0.0


def trail_on_map(gen):
    """The footprint of a trail that stands on the map or is painted on it."""
    if gen.settings.singleColorMode:
        return EMPTY
    by = gen.settings.pathThickness / 2 + gen.settings.tolerance
    ribbons = []
    for curve in gen.runtime.curveObjs or []:
        if curve is None or curve.type != "CURVE":
            continue
        lines = []
        for spline in curve.data.splines:
            points = spline.points if len(spline.points) > 0 else spline.bezier_points
            if len(points) > 1:
                lines.append([(curve.matrix_world @ p.co.xyz)[:2] for p in points])
        if lines:
            ribbons.append(_g2d.polylines_to_ribbon(lines, by, quad_segs=4))
    return union(ribbons)


class _Plan:
    def __init__(self, gen, terrain, order, sources, roads):
        self.gen, self.terrain, self.sources = gen, terrain, sources
        self.tp3d = bpy.context.scene.tp3d
        self.width = part_width(gen)
        self.edge = outer_edge(gen)
        self.outline = self._outline()
        self.lines = terrain.get("_line_polys") or {}
        self.ski = gen.runtime.ski
        self.regions = {k: areas_only(sources[k]["region"]) for k in order if k in sources}
        # The painted elements and thin layers, which are built already.
        self.order = [k for k in order if k in sources or self._built(k) is not None]
        self.roads = roads
        self.warnings = []

    def _outline(self):
        if self.edge is not None:
            return self.edge.outline
        from shapely.affinity import translate

        runtime = self.gen.runtime
        if runtime.keepEdge and runtime.keepEdge is not True:
            return runtime.keepEdge  # a rotated shape, cut out of the finished map later on
        location = runtime.mapObject.location
        return translate(runtime.mapOutline, xoff=location.x, yoff=location.y)

    def _built(self, key):
        region = self.gen.runtime.paintedRegions.get(key.upper())
        piece = self.terrain.get(key)
        if region is None and piece is not None and piece.data.vertices:
            region = _g2d.footprint_with_holes(piece, down_only=True)
        return None if region is None or region.is_empty else region

    def gap(self, key):
        return own_modes.gap(self.tp3d, key)

    def smallest(self, key):
        """The smallest piece of an element, and hole in it (mm2)."""
        if not self.tp3d.el_minAreaOwn:
            return float(self.tp3d.el_minArea)
        return SMALLEST_WATER if key in WATERS else max(SMALLEST_PATCH, _own_area(self.tp3d, key))

    def join_ski_areas(self):
        """Ski areas join the slope areas, below them: both are one element."""
        if self.ski is None:
            return
        if _RESORTS not in self.regions or _SLOPES not in self.regions:
            self.ski.areas = next((k for k in (_SLOPES, _RESORTS) if k in self.regions), None)
            return
        own = self.regions.pop(_RESORTS)
        # What wins over ski areas but not over slope areas still isn't covered by them.
        for key in self.order[self.order.index(_SLOPES) + 1 : self.order.index(_RESORTS)]:
            if key in self.regions:
                own = minus(own, grown(self.regions[key], self.gap(key)))
            else:
                own = minus(own, self._built(key))
        self.order.remove(_RESORTS)
        self.ski.areas = _SLOPES
        self.ski.slopes = self.regions[_SLOPES]
        self.regions[_SLOPES] = union([self.regions[_SLOPES], own])

    def _taken(self):
        """{key: the map each separate element can't have}: it leaves room for
        the painted elements and layers above it, and for what stands on the
        map or is painted on it."""
        lines = [
            region for kind, region in self.lines.items() if not own_modes.strip_apart(self.tp3d, kind)
        ]
        on_map = union([self.roads, *lines, trail_on_map(self.gen)])
        above, layers, out = EMPTY, EMPTY, {}
        for key in self.order:
            if key in self.regions:
                gap = self.gap(key) + 0.003
                taken = union([above, grown(on_map, gap), grown(layers, gap)])
                out[key] = None if taken.is_empty else taken
                continue
            region = self._built(key)
            above = union([above, region])
            if own_modes.element_mode(self.tp3d, key) == own_modes.MULTI:
                layers = union([layers, region])
        return out

    def _runs(self):
        return union([self.lines[k] for k in self.ski.runs if k in self.lines])

    def make_printable(self):
        """Minimum part width."""
        width, keys = self.width, [k for k in self.order if k in self.regions]
        taken = self._taken()
        land = [k for k in keys if k not in WATERS]
        # Water takes no part in the vote (but under an element above it), nor
        # does ground that is taken; an element never counts where it can't be.
        over, still = EMPTY, []
        for key in keys:
            if key in WATERS:
                still.append(minus(self.regions[key], over))
            else:
                over = union([over, self.regions[key]])
        still.append(next((taken[k] for k in land if taken[k] is not None), None))
        # Slope areas in one piece with the slope lines are judged together
        # with the lines at them.
        joined = self.ski.areas if self.ski is not None and self.ski.areas in land else None
        runs = self._runs() if joined else EMPTY

        def lines_at(region):
            return minus(common(runs, grown(region, width)), region)

        beside = lines_at(self.regions[joined]) if joined else EMPTY
        voters = []
        for key in land:
            whole = union([self.regions[key], beside]) if key == joined else self.regions[key]
            voters.append((minus(whole, taken[key]), self.smallest(key)))
        # Ski areas in that piece are a color of their own: they and the slope
        # areas each count for themselves.
        both = land.index(joined) if joined and self.ski.slopes is not None else None
        if both is not None:
            slopes = union([self.ski.slopes, lines_at(self.ski.slopes)])
            region = voters[both][0]
            voters[both : both + 1] = [
                (common(region, slopes), self.smallest(_SLOPES)),
                (minus(region, slopes), self.smallest(_RESORTS)),
            ]
        voted = weighted_areas(
            [v[0] for v in voters], self.outline, width, [v[1] for v in voters], union(still)
        )
        if both is not None:
            slopes = union([voted[both], common(runs, grown(voted[both], width))])
            # Printable by itself; what of it isn't is ski areas.
            self.ski.slopes = grown(grown(slopes, -width / 2), width / 2)
            voted[both : both + 2] = [union(voted[both : both + 2])]
        voted = dict(zip(land, voted))
        shown = {k: self.regions[k] if k in WATERS else self._shown(k) for k in keys}
        rivers = None
        if "water" in keys and self.sources["water"].get("rivers"):
            half = river_width(width) / 2
            rivers = union([_g2d.line_to_ribbon(line, half) for line in self.sources["water"]["rivers"]])
        made = part_regions(
            [
                PartElement(
                    voted.get(k, self.regions[k]), self.gap(k), keep_out=taken[k], water=k in WATERS,
                    rivers=rivers if k == "water" else None, smallest=self.smallest(k), raw=shown[k],
                )
                for k in keys
            ],
            width, self.outline, KEPT_EDGE if self.edge is not None else 0.0,
            SMALLEST_PATCH if self.tp3d.el_minAreaOwn else float(self.tp3d.el_minArea),
        )
        result = dict(zip(keys, made))
        if joined:
            own = result[joined]
            own.region = without_corners(minus(own.region, beside), self.regions[joined], runs)
        self._warn(result, shown)
        for key in keys:
            self.regions[key] = result[key].region
        return shown

    def _shown(self, key):
        """What the map would show of it without this setting: patches under
        its Smallest area were never there."""
        least = 0.0 if key == _SLOPES and self.tp3d.el_minAreaOwn else _own_area(self.tp3d, key)
        return union([p for p in parts(self.regions[key]) if p.area >= least])

    def _warn(self, made, shown):
        gone, most, lost_river = [], [], False
        for key, part in made.items():
            label, water, empty = element_label(key), key in WATERS, part.region.is_empty
            if shown[key].is_empty and empty:
                continue  # only small patches: not there either way
            if part.no_room:
                if self.edge is not None:
                    self.edge.lost.add(label)
            elif water and (empty or part.lost > 0.5):
                # Only too small, or for want of room: water is never too thin.
                if part.lost:
                    text = (
                        _rpt("{name}: all of it was too small for pieces of its own or had no room beside other parts, so it is part of the map.")
                        if empty else
                        _rpt("{name}: most of it was too small for pieces of its own or had no room beside other parts, so it is part of the map.")
                    )
                    self.warnings.append(text.format(name=_rpt(label)))
            elif empty:
                if part.lost:  # else others cover it
                    gone.append(_rpt(label))
            elif part.lost > 0.5:
                most.append(_rpt(label))
            elif water and part.lost_patch > max(SMALLEST_WATER, self.smallest(key)):
                lost_river = True
        advice = _rpt("Only thin or scattered bits were there. Lower Minimum part width to keep more.")
        if gone:
            self.warnings.append(
                _rpt("Minimum part width left out: {names}.").format(names=", ".join(gone)) + " " + advice
            )
        if most:
            self.warnings.append(
                _rpt("Minimum part width left out most of: {names}.").format(names=", ".join(most)) + " " + advice
            )
        if lost_river:
            self.warnings.append(
                _rpt("Some narrow water had no room for a piece of its own beside other parts, so it is part of the map there.")
            )

    def fill_ski_gaps(self):
        """What slopes and lifts get of the map between them. After the areas
        are planned, so the slope areas are as they stay."""
        tp3d = self.tp3d
        if not tp3d.el_xSkiGaps or not own_modes.strip_apart(tp3d, "SKISLOPE"):
            return
        lines = [(k, areas_only(self.lines[k])) for k in SKI_RUNS if k in self.lines]
        if not lines:
            return
        key = self.ski.areas if self.ski is not None and self.ski.areas else _SLOPES
        areas = self.regions.get(key)
        got, more = fill_ski_gaps(
            lines, areas, self.outline, self.width,
            SMALLEST_PATCH if tp3d.el_minAreaOwn else float(tp3d.el_minArea),
            max(0.025, float(self.gen.elevation.el_sCutTolerance)), self.gap(key), self.ski is not None,
        )
        for kind, region in got.items():
            self.lines[kind] = union([self.lines[kind], region])
        if areas is not None:
            self.regions[key] = union([areas, more])

    def whole(self, key, shown):
        """The region with the water in the kept edge: that is level as well."""
        region = self.regions[key]
        if self.edge is None or key not in WATERS or region.is_empty or key not in shown:
            return region
        inner = self.edge.inset(KEPT_EDGE + self.gap(key) + self.width / 2)
        return union([region, minus(shown[key], inner)])


def plan_areas(gen, terrain, order, sources, roads):
    """Plan the *sources* ({key: what coloring_main() handed out}) of a map.
    *order*: element keys, highest priority first; *roads*: the footprint of
    roads that stand on the map or are painted on it. Sets
    gen.runtime.plannedAreas, and what is in terrain["_line_polys"] of the ski
    slopes gets the gaps between them."""
    plan = _Plan(gen, terrain, order, sources, roads)
    plan.join_ski_areas()
    shown = {}
    if plan.width > 0:
        if plan.regions:
            overlay = _progress.ProgressOverlay.get()
            if overlay.active:
                overlay.update(message="Making the pieces easy to print…")
            shown = plan.make_printable()
        plan.fill_ski_gaps()
    for text in plan.warnings:
        _progress.WarningsOverlay.add_warning(text, "warn")
    planned = gen.runtime.plannedAreas = {}
    for key, region in plan.regions.items():
        region, whole = meshable(region), meshable(plan.whole(key, shown))
        if not region.is_empty:
            planned[key] = PlannedArea(region, whole, final=plan.width > 0)
