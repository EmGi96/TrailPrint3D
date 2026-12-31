# TrailPrint3D

A Blender addon that turns GPS trails and geographic data into 3D-printable miniature maps.

**Current version: 4.1.0** · Blender 5.1+

[TrailPrint3D.com](https://www.trailprint3d.com/) · [Discord](https://discord.gg/C67H9EJFbz) · [Patreon (Premium)](https://www.patreon.com/c/EmGi3D)

[Video Tutorial](https://www.youtube.com/watch?v=2NzwC3188HY) <sub>Outdated — it still shows the old sidebar workflow. An updated video tutorial will follow soon; until then, use the step-by-step tutorials built into the Generator pages.</sub>

## Features

### Generator Pages
Most of the work happens in browser-based Generator pages that open from the **Quick Access** buttons in Blender's top bar. You draw the map area on a 2D map, adjust the settings and click **Generate**.

Use the language selector above the generator menu to switch between English, Simplified Chinese and Spanish. The picker remembers your selection across sessions. Browsers with built-in translation may offer additional languages.

- **Map Generator** — a single map around one GPX/IGC trail, or around several trails <sup>_Premium_</sup>
- **Multi Tile Generator** <sup>_Premium_</sup> — arrange several map tiles side by side; import a GeoJSON border to build multi-tile maps with custom outlines, such as a country
- **Puzzle Configurator** — turn a map into an interlocking jigsaw puzzle with configurable rows and columns; hexagonal and concentric-ring pieces <sup>_Premium_</sup>
- **Sliding Puzzle Generator** <sup>_Premium_</sup> — square tiles with optional text and terrain on the frame
- **Medal Holder Generator** and **Backplate Generator** — accessories built to fit your maps
- **Post-processing page** — a 3D view of your existing maps with every post-processing tool (see below)
- Location search (city or lat/lon), several map backgrounds, a generation history, built-in tutorials and a Settings menu on every page
- A copy button beside Generate on the Map Generator: a link that opens the same area, shape and settings in the web app

### Map Generation
- Import trails from **GPX** and **IGC** files
- Map shapes: Hexagon, Rectangle (independent width/height), Circle, Octagon <sup>_Premium_</sup>, Ellipse <sup>_Premium_</sup>, Heart <sup>_Premium_</sup>, plus custom outlines from **GeoJSON** or **SVG** files
- Shape rotation
- Shape extras: inner/outer/front text with icons, a medal handle, and a protective shell around the map
- Elevation scaling, trail thickness and height, and trails as curves or flat-topped meshes
- Elevation from online sources or your own **local GeoTIFF DEM** files, with optional terrain smoothing where the data hits its resolution limit
- Three **Element Modes**:
  - **Paint on Map** — elements are painted onto the map for multi-color printers, optionally baked into a texture (requires the 3MF addon)
  - **Single Extruder** — every element becomes its own printable piece, for single-color printers
  - **Multi Extruder** — elements are printed in place as separate shells
- **Color Styles** — built-in and custom color schemes, and recoloring of existing maps
- Each new generation replaces the previous one in the scene; save the maps you want to keep to **My Maps** on the Post-processing page

### Map Elements
Fetches geographic data from [OpenStreetMap](https://www.openstreetmap.org/) or uses land-cover data from [ESA WorldCover](https://esa-worldcover.org/):
- **OSM elements:** water (ponds, small and big rivers, bays), ocean <sup>Experimental</sup>, forests, scree, glaciers, farmland, greenspaces, city boundaries, 3D buildings with roof shapes, and roads with configurable road types, plus railways
- **Extras:** ski slopes & lifts, ski areas, beach / sand, golf courses, airport runways, sports pitches / tracks and city walls
- **Custom elements** — up to 5 elements defined by your own OSM tags, for experienced users
- **ESA WorldCover** — colors the terrain from a land-cover classification instead of individual OSM elements, with toggles for each category. It has no map size limit.
- Toggle elements quickly in the Generator pages
- Prefetch elements while you draw (ALT-click expands junctions, ALT box-drag disables sections)
- Element smoothing, water flattening and Water Insert

### Post-Processing
All tools are on the **Post-processing page**. It has a 3D preview of your maps, an exploded view that lifts the parts apart, its own undo, and a **My Maps** library to save and reopen maps.
- **Color by Height** — stacked elevation color bands, printed as separate Single Extruder pieces or as Multi Extruder shells in place on the map
- **Contour Lines** — printable contour line bands, spaced in mm or in real-world meters
- **Trees** — places printable trees on the map's forests or wherever you put them by hand, in several crown shapes
- **Snow** — procedural snow cover based on height, slope and terrain, with adjustable coverage and patchiness
- **Magnet Holes** — holes for magnets with configurable diameter and depth
- **Dovetail Cutouts** — dovetail joints for tiling maps
- **Bottom Mark** — engraves a mark on the bottom face
- **Text / SVG Import** — custom text or SVG outlines as 3D objects
- **Pin** — places a pin at GPS coordinates, with an optional socket cut into the terrain; pin on city name <sup>_Premium_</sup>
- **Backplate** — a backplate with text, made for your map
- **2D Heightmap** <sup>_Premium_</sup> — imports a 2D image as a heightmap
- **Map files** — *Save map file* makes a small `.tp3d` file with everything needed to build the map again, including the post-processing. Open it with *Open map file* in the menu (☰), here or in the web app

### Export
- Export to **STL**, **OBJ** and **3MF** (3MF uses the [3MF Addon by Clonephaze](https://github.com/Clonephaze/3MF-Blender-Add-on---Maintained))
- 3MF slicer profiles, custom filenames and a default 3MF export profile
- Configurable default export folder in the addon preferences
- Optional auto-export after generation

### Languages
The interface is available in English, German, Spanish, French, Italian, Brazilian Portuguese, Russian and Simplified Chinese.

## Requirements
- Blender **5.1** or newer (required for the bundled Python 3.13 geometry wheels)
- Internet connection for elevation and map data
- A browser for the Generator pages (a Chromium-based browser such as Chrome or Edge gives the best experience)
- (Optional) OpenTopography API key — free at [portal.opentopography.org](https://portal.opentopography.org)
- (Optional) [3MF Addon by Clonephaze](https://github.com/Clonephaze/3MF-Blender-Add-on---Maintained) for 3MF export and textures

## Installation
1. Download the latest release zip (or get it from [TrailPrint3D.com](https://www.trailprint3d.com/)).
2. In Blender, open **Edit → Preferences → Get Extensions**.
3. Click the **⌄** menu in the top-right corner, choose **Install from Disk…** and select the downloaded zip.
4. Open the Generators from the **Quick Access** buttons in Blender's top bar. The TrailPrint3D sidebar tab (press **N** in the 3D Viewport) has the remaining settings.

[Video Tutorial for the Installation](https://www.youtube.com/watch?v=qfpxZbYOvvk)

## Data Sources & Attribution

TrailPrint3D downloads data from the following services. Please credit them when you share or sell maps made with their data, as their licenses require.

### Elevation
| Provider | Used for | License / Attribution |
| --- | --- | --- |
| [Mapterhorn](https://mapterhorn.com/) | Terrain height (default source) | Open terrain tiles built from many open DEM sources; see [mapterhorn.com](https://mapterhorn.com/) for each source's attribution |
| [Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) (Mapzen / Tilezen, hosted on AWS) | Terrain height | See the [Terrain Tiles attribution](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) (SRTM, GMTED, ETOPO1 and others) |
| [OpenTopoData](https://www.opentopodata.org) | Terrain height | Depends on the selected dataset; see [opentopodata.org](https://www.opentopodata.org) |
| [OpenTopography](https://opentopography.org) | High-resolution terrain height (API key required) | Depends on the selected dataset; see [opentopography.org](https://opentopography.org) |
| Your own GeoTIFF files | Terrain height (Local DEM) | Your data's own license |

### Map Elements & Land Cover
| Provider | Used for | License / Attribution |
| --- | --- | --- |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) via the [Overpass API](https://overpass-api.de/) (fallback: [overpass.private.coffee](https://overpass.private.coffee/)) | Map Elements | © OpenStreetMap contributors, [ODbL](https://opendatacommons.org/licenses/odbl/) |
| [OSM Water Polygons](https://osmdata.openstreetmap.de/data/water-polygons.html) by openstreetmapdata / FOSSGIS | Ocean | © OpenStreetMap contributors, [ODbL](https://opendatacommons.org/licenses/odbl/) |
| [ESA WorldCover](https://esa-worldcover.org/) via [Microsoft Planetary Computer](https://planetarycomputer.microsoft.com/dataset/esa-worldcover) | WorldCover terrain colors and the land-cover reference plane | © ESA WorldCover project / contains modified Copernicus Sentinel data, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |

### Generator Page Maps & Search
| Provider | Used for | License / Attribution |
| --- | --- | --- |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) tiles | "OpenStreetMap" background | © OpenStreetMap contributors |
| [OpenTopoMap](https://opentopomap.org) | "Topographic" background | Map data © OpenStreetMap contributors, SRTM · Style © OpenTopoMap, [CC BY-SA](https://creativecommons.org/licenses/by-sa/3.0/) |
| [Mapterhorn](https://mapterhorn.com/) | "Satellite" background | [© Mapterhorn](https://mapterhorn.com/attribution) · Contains modified Copernicus Sentinel data · © swisstopo · NASA Blue Marble |
| [Nominatim](https://nominatim.org/) | Location search | © OpenStreetMap contributors, [usage policy](https://operations.osmfoundation.org/policies/nominatim/) |

### Libraries & Assets
| Component | Used for | License |
| --- | --- | --- |
| [Shapely](https://github.com/shapely/shapely) (bundled wheel, with GEOS) | 2D geometry for elements and trails | BSD 3-Clause (GEOS: LGPL 2.1) |
| [shapelysmooth](https://github.com/philipschall/shapelysmooth) (bundled wheel) | Element smoothing | Unlicense |
| [pyshp](https://github.com/GeospatialPython/pyshp) (bundled wheel) | Reading the ocean water-polygon shapefiles | MIT |
| [Leaflet](https://leafletjs.com/) and [Leaflet.draw](https://github.com/Leaflet/Leaflet.draw) (loaded from CDN) | 2D maps in the Generator pages | BSD 2-Clause / MIT |
| [three.js](https://threejs.org/) (loaded from CDN) | 3D previews in the Generator pages | MIT |
| [Material Design Icons](https://pictogrammers.com/library/mdi/) by Pictogrammers | Text icons | Pictogrammers Free License (Apache 2.0 / SIL OFL) |
| [Draradech's jigsaw generator](https://github.com/Draradech/jigsaw) | Basis for the puzzle tab-curve algorithm | Ported and adapted |
| [3MF Addon by Clonephaze](https://github.com/Clonephaze/3MF-Blender-Add-on---Maintained) (optional, installed separately) | 3MF export and textures | GPL |

### Sample Files
- `BetweenLakes.gpx` — route exported from [komoot](https://www.komoot.com/)
- `germany.json` — Germany border from [Natural Earth](https://www.naturalearthdata.com/) (public domain)

## Contributors
Thanks to everyone who contributed features, including [Clonephaze](https://github.com/Clonephaze) (3MF export, textures, roof shapes, smoothing, custom shapes and more) and Louisefeige (GeoJSON boundary import).

## License

Copyright (C) 2026 EmGi.<br/>
Released under the [GNU General Public License](https://www.gnu.org/licenses/gpl-3.0.html).<br/>
Models generated by this addon may be used commercially.

`multitile_generator.html` (the Multi Tile Generator's frontend, a Premium-only feature) is excluded from this license — all rights reserved, no license is granted to copy, modify, or redistribute it.
