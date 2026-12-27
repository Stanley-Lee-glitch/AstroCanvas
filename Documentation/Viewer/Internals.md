# Viewer internals

*How the web viewer is built and drawn: `astrocanvas/viewer/viewer.html`, `astrocanvas/viewer/build.py` (run by `astrocanvas viewer`).*

## One page, many data folders

```text
pipeline Output/ ──astrocanvas viewer──► <folder>/index.html   viewer.html with Blender's look presets embedded (page.py)
                                                  data.json    what the data is (written by the builder)
                                                  blender.json how it looks (edit and reload)
                                                  data/        volumes as PNG mosaics, lines and meshes as JSON
```

`viewer.html` holds no data and no settings. `astrocanvas/viewer/page.py` (`page_html()`) embeds the JSON presets from
`astrocanvas/blender/presets/` into `index.html` when the page is built or updated, so a `look` in `blender.json` that
`"extends"` a preset by name works in the standalone page. When the page opens it reads `data.json` and `blender.json`
from its own folder (or from `?data=`), fills every missing key with a default computed from the data, and draws. So the
same page works for every dataset, and a newer page can be dropped into old folders with `astrocanvas viewer --update`.

## `data.json`

Written by the builder; rebuild rather than edit.

| Holds | For example |
|---|---|
| the kind of scene | volume with AMR levels, glass shells, glowing gas (`vapour`, `spray`, `logT`) with a surface and debris |
| surfaces and particles | per object: field, value range, log10 or not; the meshes and points are in one JSON file per snapshot |
| frames | snapshot numbers and times, one entry per animation frame |
| boxes | the box of every AMR level per frame, and the core position for the moving camera |
| quantisation | the value range each 8-bit PNG maps back to |
| files | the PNG mosaics and JSON files under `data/`, per frame |
| camera path | the automatic camera and, for AMR levels, the core-following track from `sequence.json` |
| line sets | the field-line sets and which frames they cover |

Volumes are stored as **grayscale PNG mosaics**: each 3D grid is cut into slices that are tiled into
images of at most 4 megapixels (`build.pack`). PNG compresses these better than gzip and every
static host serves it.

## `viewer.html`

A single file of WebGL 2 code, in parts:

| Part | Does |
|---|---|
| boot | reads `data.json` / `blender.json` (or asks for the folder when opened from disk) and sets defaults |
| download | fetches frames in the background with a progress bar; decodes PNG mosaics into 3D textures (Planet Impact: in up to 3 web workers, so the page does not stall) |
| volume ray marcher | marches every AMR level in one pass, finest level wins; maps log value to the density band look (`bands`) |
| glass shells | renders each shell and combines them with the `tone` settings, like Blender's composite |
| surfaces and particles | meshes and points of any data, opaque, drawn before the volume with their distance, so they hide the gas, lines and slice behind them; the nearest snapshot is shown, not a blend |
| glowing gas (Planet Impact) | surface mesh, vapour/spray volume and debris points, coloured by temperature |
| cinematic | optional Scientific / Cinematic switch when `blender.json` names a supported `look` (`lit_dust` on a log volume, or `glow_gas` with a surface) using built-in presets by name; opens in Scientific, adds procedural wisps/relief, starfield, AgX tone mapping and bloom in Cinematic; on a volume page it draws only the gas, without field lines, surfaces and particles; export stays scientific |
| field lines | tubes per line set, coloured by log \|B\|; tracked lines move smoothly between snapshots |
| camera | orbit, pan, zoom, fly; named views; moving camera that follows the time slider, or the keyframe table |
| export | the page's state written into the loaded `blender.json` (`exportVolume`, `exportGlass`, `exportImpact`; plain functions, tested in node by `tests/test_viewer_look.py`) |
| side panel | view presets, look sliders, histogram, band toggles, time slider |

The look follows the Blender materials (same bands, colours and composite), but the lighting is
simpler than Cycles: no shadows or reflections.

## `astrocanvas viewer`

| Command | Builds |
|---|---|
| `astrocanvas viewer OUTPUT_DIR --out DIR` | the viewer of a pipeline output folder (`sequence.json` + one folder per export object); the look from `blender.json` next to `OUTPUT_DIR` (or `--look`) |
| `astrocanvas viewer OUTPUT_DIR --out DIR --every N` | the same with only every N-th snapshot |
| `astrocanvas viewer --update DIR ...` | copies the current `viewer.html` into built folders; data untouched |

`--inline` writes one self-contained `index.html` (data embedded) that opens with a double-click; `--res` sets
the size of the viewer's cubes.

The builder calculates nothing from the data. Everything comes from the pipeline output, and it only encodes:

| Export objects | Viewer | Read from the output | Encoding done here |
|---|---|---|---|
| volume, AMR `levels` | nested levels with density bands (Star Formation) | one `.vdb` per level, its box, `extra.core`, `extra.distribution` (bands), `field_ranges`, `camera_track` | each level resampled onto a cube around its box (box-averaged where coarser; outside the level's data, the coarser cube), 8 bits over the whole run's value range. Blocks in one file (layout `blocks`) are joined to one grid per level first |
| volume from a `bands` step | glass shells (Strömgren) | the shell fields and `extra.layers` (field, mode, level, width) | one 8-bit channel per shell |
| surface, particles | meshes and points of any data, over a volume or on their own | `<name>/<name>_NNNN.h5` and one field of each | positions and values as 32-bit floats, normals in 8 bits; above 500,000 particles per snapshot an even sample is drawn, and the page says so |
| volume with `vapour`, `spray` and `logT` grids + surface or particles | Planet Impact | `vapour`, `spray`, `logT` grids, the surface mesh with its `logT` / `melt` attributes, the debris | grids halved, vapour and spray as two channels (the page mixes them with `html.impact`), temperatures in 8 bits over the gas cells' range |
| lines | field lines over a volume | `<name>/<name>_NNNN.h5` | points as int16 in units of each set's radius |

Surfaces and particles are not drawn with glass shells yet; the builder says so.

Volumes are read with `openvdb` (`read_volume_arrays` in `astrocanvas/backend/export/vdb.py`); without it, from the `.npz`
copies the pipeline writes in a viewer-only run or when the volume object has `"npz": true`.

**Data box.** A cube has `res` cells per side, so it is wider than the simulation box when the coarsest grid has fewer
cells or is not a cube. `box` of each frame in `data.json` (`[[x, y, z], [x, y, z]]`) is where there is data: the page
draws, slices, probes and counts (histogram) only inside it. `half` is half of its longest side.

**Field lines.** The pipeline calculates and tracks them (`field_lines` step, `lines` object; see
[pipeline.json](../Pipeline/pipeline_json.md)). How many lines survived each gap is in `OUTPUT_DIR/sequence.json`
(frame facts). `field_lines.sets` in `blender.json` sets the ribbon `radius` and |B| colour range `bmin`/`bmax`
(default: 5th–99th percentile over all frames).

**Automatic camera.** `sequence.json` `auto_camera` becomes `autoview` in `data.json` (per snapshot `[x, y, z, view]`).
The page uses it unless `blender.json` sets the camera by hand
([rule](../Blender/blender_json.md#camera)). `close_views` holds the Mid and Inner balls: `radius` and one centre per snapshot
(`astrocanvas/viewer/close_views.py`). **Full** is calculated in the page.

**Hand-set moving camera.** The pipeline computes the track after the snapshot loop and writes it into `sequence.json`
(`camera_track`: per frame the target and the fly-in progress 0..1; `astrocanvas/backend/calculate/camera_path.py`). Its
settings are automatic from the stored core peaks: the fly-in starts when the peak has made a quarter of its rise
(`form_value`), lasts a third of the snapshots left (`zoom_snapshots`), and the path is smoothed over 1.5% of the run
(`smooth_snapshots`). The same keys in `blender.json` `camera` override any of them (the builder then computes the track again from
the stored cores); the page turns progress into a distance between the views `camera.far` and `camera.near`.
Blender's `"view": "track"` camera reads the same track, so the viewer and the render move the same way.

## Publishing

The examples and their viewers are not in git; they live in the AstroCanvas Drive folder. The docs site
downloads them when it builds and lists them on the [viewers page](../Viewers.md) and in the menu under **Viewers** (`Tools/docs_viewers.py`; `.github/workflows/pages.yml`,
`get_example_data.py all --viewer-only --site Documentation`). After rebuilding one,
`python Tools/get_example_data.py --pack-viewer star_formation` zips it into parts under 7 MB and
prints what to upload and which ids and checksums to put in `Tools/example_data.json`.
