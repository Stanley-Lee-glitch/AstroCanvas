# Viewer internals

*How the web viewer is built and drawn: `Viewer/viewer.html`, `Viewer/make_viewer.py`, the other
builders in `Viewer/`, and `Tools/record_viewer.js`.*

## One page, many data folders

```text
snapshots / Output/ ──make_viewer.py──► <folder>/index.html   copy of Viewer/viewer.html (drawing code only)
                                                  data.json    what the data is (written by the builder)
                                                  view.json    how it looks (edit and reload)
                                                  data/        volumes as PNG mosaics, lines and meshes as JSON
```

`viewer.html` holds no data and no settings. When it opens it reads `data.json` and `view.json` from
its own folder (or from `?data=`), fills every missing `view.json` key with a default computed from the
data, and draws. So the same page works for every dataset, and a newer page can be dropped into old
folders with `make_viewer.py update`.

## `data.json`

Written by the builder; rebuild rather than edit.

| Holds | For example |
|---|---|
| the kind of scene | volume with AMR levels, glass shells, impact (mesh + volume + points) |
| frames | snapshot numbers and times, one entry per animation frame |
| boxes | the box of every AMR level per frame, and the core position for the auto camera |
| quantisation | the value range each 8-bit PNG maps back to |
| files | the PNG mosaics and JSON files under `data/`, per frame |
| camera path | the precomputed auto camera (Star Formation) |
| line sets | the field-line sets and which frames they cover |

Volumes are stored as **grayscale PNG mosaics**: each 3D grid is cut into slices that are tiled into
images of at most 4 megapixels (`make_viewer.pack`). PNG compresses these better than gzip and every
static host serves it.

## `viewer.html`

A single file of WebGL 2 code, in parts:

| Part | Does |
|---|---|
| boot | reads `data.json` / `view.json` (or asks for the folder when opened from disk) and sets defaults |
| download | fetches frames in the background with a progress bar; decodes PNG mosaics into 3D textures |
| volume ray marcher | marches every AMR level in one pass, finest level wins; maps log value to the density band look (`bands`) |
| glass shells | renders each shell and combines them with the `tone` settings, like Blender's composite |
| impact | surface mesh, vapour/spray volume and debris points, coloured by temperature |
| field lines | tubes per line set, coloured by log \|B\|; tracked lines move smoothly between snapshots |
| camera | orbit, pan, zoom, fly; named views; auto camera that follows the time slider |
| side panel | view presets, look sliders, histogram, band toggles, time slider |

The look follows the Blender materials (same bands, colours and composite), but the lighting is
simpler than Cycles: no shadows or reflections.

## `make_viewer.py`

| Command | Builds |
|---|---|
| `make_viewer.py sf <athdf files> --out DIR` | Star Formation: AMR snapshots as an animation (one file = a still). `--lines` adds field-line sets, `--bfield OUTPUT_DIR` adds the pipeline's field lines |
| `make_viewer.py strom <band .npz> --out DIR` | Strömgren glass shells, colours and tone taken from the example's `blender.json` |
| `make_viewer.py bfield DIR OUTPUT_DIR` | adds the field lines the pipeline wrote (`OUTPUT_DIR/B_lines/`) to a built Star Formation folder |
| `make_viewer.py camera DIR --form-value 3.3 --zoom-snapshots 40` | recomputes the auto camera path without the snapshots |
| `make_viewer.py update DIR ...` | copies the current `viewer.html` into built folders; data untouched |

`--inline` writes one self-contained `index.html` (data embedded) that opens with a double-click.

**Field lines.** The pipeline calculates and tracks them (`field_lines` step, `lines` object; see
[pipeline.json](../Pipeline/pipeline_json.md)); `bfield` only converts `OUTPUT_DIR/B_lines/*.h5` to the page's
JSON, matching pipeline frames to viewer frames by snapshot number. The tracking accuracy per gap is in
`OUTPUT_DIR/sequence.json` (frame facts). `view.json` `lines` sets each set's name, ribbon `radius` and
|B| colour range `bmin`/`bmax` (default: 5th–99th percentile over all frames).

**Auto camera.** `backend/calculate/camera_path.py` (`core_track`, `auto_camera_path`) computes one path from
the core positions stored in the data: frame the cloud, fly in over `zoom_snapshots` once the peak log
density reaches `form_value`, then follow the core. Blender's `"view": "track"` camera uses the same
functions, so the viewer and the render move the same way.

## Other builders

| Script | Does |
|---|---|
| `Viewer/build_stromgren.py SNAPSHOT OUT RES` | computes the four Strömgren band fields from a snapshot, for `make_viewer.py strom` |
| `Viewer/build_impact.py FRAMES_DIR OUT_DIR` | Planet Impact viewer from per-frame surface, debris and gas arrays |
| `Viewer/vdb_to_npz.py` | VDB grids to numpy arrays (needs `openvdb`), for `build_impact.py` |
| `Viewer/amr_levels.py` | helpers for nested AMR level boxes |

## Publishing and recording

The example viewers are not in git; they live in the AstroCanvas Drive folder. The docs site
downloads them when it builds (`.github/workflows/pages.yml`). After rebuilding one,
`python Tools/get_example_data.py --pack-viewer star_formation` zips it into parts under 7 MB and
prints what to upload and which ids and checksums to put in `Tools/example_data.json`.

`Tools/record_viewer.js` (Playwright) records the Gallery videos from a viewer served locally
(`python -m http.server 8765` from the repository root).
