import time

import bpy
from bpy.app.translations import pgettext_rpt as _rpt

from ... import progress as _progress
from ..dataclasses import GenerationContext, GenerationError, ValidationError
from ..ui_state import build_fetch_items
from .elements import (
    _rg_apply_single_color_mode,
    _rg_build_terrain_elements,
    _rg_create_text_and_overlays,
)
from .input import (
    _rg_calculate_horizontal_scale,
    _rg_compute_trail_stats,
    _rg_convert_then_center_coordinates,
    _rg_interpolate_path_curve,
    _rg_load_coordinates,
    _rg_validate_inputs,
)
from .output import (
    _rg_apply_texture,
    _rg_assign_materials,
    _rg_export,
    _rg_finalize_metadata,
    _rg_set_material_preview,
    _rg_stamp_trail_stats,
)
from .terrain_gen import (
    _cleanup_build_area,
    _rg_build_trail_curves,
    _rg_create_map_object,
    _rg_create_satellite_plane,
    _rg_displace_terrain_with_curve,
    _rg_extrude_terrain,
    _rg_fetch_elevation,
    _rg_prepare_trail_coords,
    _rg_start_osm_prefetch,
    _rg_start_satellite_prefetch,
)

# ---------------------------------------------------------------------------
# Generation feature flags
# Each type integer maps to a frozenset of capability strings used throughout
# the pipeline instead of scattered `if type == X` comparisons.
# ---------------------------------------------------------------------------

_GEN_FLAGS = {
    0: frozenset({"gpx_file", "trail", "stats"}),
    1: frozenset({"gpx_chain", "trail", "stats", "separate_paths"}),
    2: frozenset({"jmap"}),
    3: frozenset({"jmap_bbox"}),
    4: frozenset({"gpx_file", "jmap", "trail", "trail_map"}),
    10: frozenset({"gpx_file", "stats"}),
    11: frozenset({"gpx_chain", "stats", "separate_paths"}),
    20: frozenset({"gpx_file", "trail", "stats", "append_collection"}),
    21: frozenset(
        {"gpx_chain", "trail", "stats", "separate_paths", "append_collection"}
    ),
}

# ---------------------------------------------------------------------------
# Main generation orchestrator
# ---------------------------------------------------------------------------


def _sidebar_trail_paths(flags):
    """The trail files a sidebar generation with FLAGS reads: the GPX/IGC
    file, or every file in the chain folder."""
    import os

    tp3d = bpy.context.scene.tp3d
    if "gpx_file" in flags:
        return [tp3d.file_path]
    if "gpx_chain" in flags:
        folder = bpy.path.abspath(tp3d.chain_path) if tp3d.chain_path else ""
        if os.path.isdir(folder):
            return os.listdir(folder)
    return []


def runGeneration(type, locked_scale=None):
    """Orchestrate the full 3D map generation pipeline. A trail from an IGC
    file is always built extruded (props.igc_trail_generation)."""
    from ...props import igc_trail_generation  # deferred to avoid circular import at load time

    with igc_trail_generation(_sidebar_trail_paths(_GEN_FLAGS[type])):
        return _run_generation(type, locked_scale)


def _run_generation(type, locked_scale=None):
    """runGeneration's body."""

    flags = _GEN_FLAGS[type]
    overlay = _progress.ProgressOverlay.get()

    try:
        _progress.WarningsOverlay.clear()
        # --- Phase 1: Validate inputs and load all scene settings ---
        gen: GenerationContext = _rg_validate_inputs(
            flags, gen_type=type, locked_scale=locked_scale
        )
        gen.runtime.keepEdge = True
        overlay.start()
        overlay.update(0.03, "Initializing", "Validating inputs…")

        start_time = gen.runtime.start_time

        overlay.add_completed_step("Inputs validated")

        # --- Phase 2: Load coordinate data from GPX / synthetic source ---
        overlay.update(0.08, "Loading Data", "Reading GPX file…")
        _rg_load_coordinates(gen)

        # --- Phase 3: Calculate and store trail statistics ---
        overlay.update(
            0.12, "Trail Statistics", "Computing distances & elevation gain…"
        )
        _rg_compute_trail_stats(gen)

        # --- Phase 4: Interpolate path to at least 300 points for a smooth curve ---
        overlay.update(0.16, "Path Interpolation", "Smoothing trail curve…")
        _rg_interpolate_path_curve(gen)

        # --- Phase 5: Calculate horizontal scale factor ---
        overlay.update(0.20, "Scale Calculation", "Computing horizontal scale…")
        _rg_calculate_horizontal_scale(gen)

        # --- Phase 6: Convert to Blender coordinates and find map center ---
        overlay.update(0.24, "Coordinate Conversion", "Converting to Blender space…")
        _rg_convert_then_center_coordinates(gen)

        # --- Phase 7: Remove previously generated objects at the same location ---
        overlay.update(0.28, "Scene Cleanup", "Removing previous objects…")
        _cleanup_build_area(gen)

        overlay.add_completed_step(
            f"GPX loaded  —  {gen.runtime.gpx_stats.length:.1f} km, {int(gen.runtime.gpx_stats.elevation)} m gain"
            if "stats" in flags and gen.runtime.gpx_stats.length > 0
            else "GPX data loaded"
        )

        # --- Phase 8: Create base map shape ---
        overlay.update(0.33, "Building Map Shape", "Creating base mesh…")

        _rg_create_map_object(gen)

        overlay.add_completed_step(
            f"Map shape created  ({gen.settings.shape.capitalize()}, {round(gen.runtime.mapKm or 0, 1)} km)"
        )
        overlay.set_fetch_items(build_fetch_items(gen.runtime.mapKm))

        # --- OSM background prefetch: start now so Overpass requests overlap with elevation download ---
        # Skipped entirely when elementChoice is off (the sidebar "Map Elements" master
        # toggle) -- no point pre-fetching data for elements that won't be built below.
        if gen.settings.elementChoice:
            _rg_start_osm_prefetch(gen)
            _rg_start_satellite_prefetch(gen)

        if gen.fetch.fetchThread is not None:
            print("OSM prefetch started (overlapping elevation download)")

        # --- Phase 9: Fetch terrain elevation data ---
        overlay.update(
            0.38, "Fetching Elevation Data", "Querying API — this may take a moment…"
        )

        _rg_fetch_elevation(gen)

        print("Elevation Data fetched")
        overlay.sub_percent = None  # hide sub-bar now that elevation is done
        overlay.set_fetch_done("elevation", success=True)
        overlay.add_completed_step(
            f"Elevation fetched  ({len(gen.runtime.tileVerts or [])} pts)"
        )
        overlay.update(
            0.65, "Elevation Data Ready", f"{len(gen.runtime.tileVerts or [])} points fetched"
        )

        # --- Phase 10a: Prepare trail Blender coordinates ---
        overlay.update(
            0.67, "Preparing Trail", "Converting and simplifying coordinates…"
        )
        _rg_prepare_trail_coords(gen)

        # --- Phase 10b: Build trail curves ---
        overlay.update(0.70, "Building Trail", "Creating curve objects…")
        _rg_build_trail_curves(gen)

        curveObjs = gen.runtime.curveObjs
        if curveObjs and gen.runtime.mapObject is not None:
            from ..trail_outside import map_outline_world, warn_trail_outside  # deferred, circular import

            by_file = gen.runtime.blenderPathSegsByFile
            warn_trail_outside(
                [seg for segs in by_file for seg in segs] if by_file
                else gen.runtime.blenderPathSegs or [gen.runtime.blenderCoords or []],
                map_outline_world(gen.runtime.mapObject),
                gen.settings.pathThickness,
            )
        if curveObjs:
            bpy.context.scene.tp3d.currentTrail = curveObjs[0]

        _n_segs = len(curveObjs) if curveObjs else 0
        _n_pts = len(gen.runtime.blenderCoords) if gen.runtime.blenderCoords else 0
        overlay.add_completed_step(
            f"Trail built  —  {_n_segs} seg{'s' if _n_segs != 1 else ''}, {_n_pts} pts"
        )

        # --- Phase 11: Apply terrain elevation to mesh vertices ---
        overlay.update(0.75, "Applying Terrain", "Displacing mesh vertices…")

        _rg_displace_terrain_with_curve(gen)

        overlay.update(0.80, "Terrain Ready", "Vertices displaced…")
        overlay.sub_percent = None

        _rg_extrude_terrain(gen)

        # --- Phase 12-13: Create text / plate overlays for text-based shapes ---
        overlay.update(0.82, "Shape Overlays", "Adding text and plate elements…")

        _rg_create_text_and_overlays(gen)

        # --- Phase 14: Create terrain overlay elements ---
        overlay.update(0.83, "Terrain Elements", "Adding elements…")
        _rg_create_satellite_plane(gen)
        if gen.fetch.fetchThread is not None:
            gen.fetch.fetchThread.join()
        # elementChoice is the sidebar's "Map Elements" master toggle -- when it's off,
        # no water/forest/roads/buildings/etc. should be generated at all, regardless of
        # each element's own (still-saved) active flag. This only applies to the regular
        # Generate flow: the tile-based generator pickers (puzzle/multitile) call
        # _rg_build_terrain_elements directly via tile_orchestrator.py and always honor
        # each element's own selection, independent of this scene-level toggle.
        if gen.settings.elementChoice:
            _rg_build_terrain_elements(gen, prefetched_osm=gen.fetch.fetchResult)
        else:
            gen.runtime.elements = {}

        # --- Phase 15: Single color mode processing ---
        overlay.update(0.95, "Coloring", "Applying single extruder mode…")
        _rg_apply_single_color_mode(gen)

        # --- Phase 16: Assign materials ---
        # 0.97+: single color mode's own remesh steps span 0.95-0.97.
        overlay.update(0.97, "Finalizing", "Assigning materials…")
        _rg_assign_materials(gen)
        _rg_stamp_trail_stats(gen)

        # --- Phase 17: Rasterise OSM polygons into UV texture ---
        # Not gated on elementChoice: with Map Elements off the texture still
        # carries the terrain and, with "Trail in texture" on, the trail --
        # _rg_export leaves the trail curve out in that case, so skipping
        # this would drop the trail from the export entirely.
        if gen.texture.useTexture:
            overlay.update(0.98, "Texture", "Rasterising OSM texture…")
            _rg_apply_texture(gen)
            _lo = bpy.context.scene.tp3d.lowestZ
            _hi = bpy.context.scene.tp3d.highestZ
            overlay.add_completed_step(f"Terrain applied  —  z {_lo:.1f} to {_hi:.1f}")

        # --- Phase 18: Export ---
        overlay.update(0.99, "Exporting", "Exporting files…")
        _rg_export(gen)

        # Calculate script durations for prints and overlay updates
        duration = _rg_finalize_metadata(gen, start_time)
        bpy.context.scene.tp3d.sRunDuration = round(duration)

        if gen.runtime.mapObject:
            gen.runtime.mapObject["GenerationTime"] = round(duration)
            # The popup's warnings and empty/failed elements, for the
            # Post-processing page's Model info panel.
            from ..metadata import stamp_generation_notes  # deferred to avoid circular import at load time

            # The sidebar's Map Elements master toggle applies here (only).
            stamp_generation_notes(gen.runtime.mapObject, elements_on=gen.settings.elementChoice)

        print(
            f"Finished. Generating Map took {duration:.0f} seconds",
            "----------------------------------------------------------------",
            " ",
        )
        
        # Check for/set material preview mode
        _rg_set_material_preview()

        _elapsed = int(time.time() - overlay._start_time) if overlay._start_time else 0
        _m, _s = divmod(_elapsed, 60)
        overlay.update(1.0, "Done", "")
        overlay.add_completed_step(f"Done  —  {_m:02d}:{_s:02d} total")
    except ValidationError as e:
        print(f"Validation Failed: {e}")
        # Validation messages are user-facing and already translated.
        _progress.WarningsOverlay.add_warning(str(e), icon="error")

    except GenerationError as e:
        print(f"Generation phase failed: {e}")
        _progress.WarningsOverlay.add_warning(str(e), icon="error")

    except Exception as e:  # noqa: BLE001 - runGeneration could raise many kinds of errors, for now I don't have a concrete list so.. bare exception.
        import traceback

        traceback.print_exc()
        print(f"Generation failed: {e}")
        _progress.WarningsOverlay.add_warning(
            _rpt("There was an error, see console for details.")
        )

    finally:
        overlay.finish()
        _progress.WarningsOverlay.get().show()


