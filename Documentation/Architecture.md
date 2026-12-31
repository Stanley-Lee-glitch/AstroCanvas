# Architecture

*Covers what is in the repository, how the modules fit together, the export loop (`astrocanvas/backend/snapshot_loop.py`), the `.vdb.json` sidecar (`astrocanvas/backend/export/vdb.py`), `sequence.json` (`astrocanvas/backend/export/manifest.py`) and the calculations (`astrocanvas/backend/calculate/field_ops.py`).*

## What is in the repository

```text
AstroCanvas/
├── astrocanvas/        the Python package: everything `import astrocanvas` can reach
│   ├── cli.py            the `astrocanvas` command
│   ├── backend/          snapshots -> files (normal Python)
│   ├── viewer/           the web page and its builder (normal Python, JavaScript)
│   └── blender/          files -> Blender scene (inside Blender)
├── cli.py              the same command from a clone without pip install: python cli.py run pipeline.json
├── local_import.py     makes `import astrocanvas` work without pip install (Blender, notebooks)
├── Tools/              download the examples; the website's list of viewers
├── Documentation/      this site
├── tests/              python -m pytest tests
└── Example/            the examples, after Tools/get_example_data.py (not in git)
```

## The layers

AstroCanvas is split into five layers. Each layer only uses the layers before it, so the science
(loading, maths, file writing) runs in a normal Python environment and Blender only reads finished files.
`tests/test_structure.py` checks this. The `astrocanvas/backend/` folders follow the layers:

```text
 snapshots ──► 1. Load ──► 2. Calculate ──► 3. Export ──► .vdb + .vdb.json / .h5 ──► 5. Blender, web page
               load/        calculate/       export/                                  blender/, viewer/
               (yt)         (numpy/scipy)    (openvdb, h5py)
              └──── 4. Sequence: pipeline.py + snapshot_loop.py ────┘
```

```text
astrocanvas/backend/
├── pipeline.py        runs pipeline.json: load, calculate and write every snapshot
├── settings.py        reads pipeline.json: defaults, load_config, check
├── registry.py        register: the names pipeline.json can use; logging
├── snapshot_loop.py   the loop over snapshots: export_sequence, gaps, interpolation, workers, resume
├── load/              snapshot -> data (the only code that uses yt)
│   ├── loaders.py       the loaders pipeline.json names: volume, particles
│   ├── fields.py        `astrocanvas fields`: what is in a snapshot
│   ├── volume_data.py   GridBlock, FieldHierarchy, load_volume
│   ├── particle_data.py SPHParticleData, load_particles
│   └── athena_ghosts.py reads Athena++ files that hold ghost cells
├── calculate/         arrays from the data
│   ├── steps.py         the calculation steps pipeline.json names: smoothing_length, deposit, filter_particles, ridges, bands, isosurface, field_lines
│   ├── sph_to_grid.py   particles -> grid
│   ├── bands.py         automatic density bands and their colours
│   ├── field_ops.py     ridges, bands, isosurface, densest point, particle crop
│   ├── surface.py       SurfaceData (a triangle mesh), joining the meshes of AMR levels
│   ├── field_lines.py   LevelField (AMR level grids), seeding, tracing and tracking over all scales
│   ├── auto_camera.py   automatic camera for any volume (Blender and the web page)
│   ├── camera_path.py   core-following camera path (Blender and the web page)
│   ├── colormaps.py     colours of the density bands
│   └── distribution.py  value distribution of a volume (sidecar extra.distribution, automatic bands)
├── export/            arrays -> files
│   ├── objects.py       the export objects pipeline.json names: volume, surface, particles, lines
│   ├── vdb.py           write_volume, write_vdb and the .vdb.json sidecar
│   ├── manifest.py      sequence.json: write, read, software versions
│   ├── bands.py         reads the density bands of an export (the rule for them is in calculate/bands.py)
│   ├── h5.py            save, load (meshes and particles)
│   └── lines.py         field lines .h5 per frame: write_lines, read_lines (Blender, viewer)
└── plugin/            example plugins tied to one code or material, named in "plugins"
    ├── swift_chimes_species.py  derived species_fraction
    └── aneos_phase.py           op phase_fields

astrocanvas/viewer/
├── viewer.html        the web page: drawing code only, the same file for every dataset
├── build.py           pipeline output -> the page's data folder
├── surfaces.py        surfaces and particles of any data for the page
├── close_views.py     the Mid and Inner buttons (needs only numpy and Pillow)
└── quick_view.py      astrocanvas.view(ds)

astrocanvas/blender/
├── scene.py           reads blender.json and builds the scene
├── looks.py, presets/ the looks of blender.json and the presets they extend
├── volume_prep.py, media.py, lights.py, world.py, compositor.py
│                      the five parts of a look: volume prep, medium, lighting rig, backdrop, grade
├── volume.py, mesh.py, field_lines.py   import .vdb and .h5 sequences
├── material.py, glass_bands.py, fragments.py   looks
└── camera.py, objects.py, compat.py     camera moves, object helpers, Blender version differences
```

| Layer | Folder | Rule |
|---|---|---|
| 1. Load | `load/` | The only layer that uses `yt`. Returns plain containers: `FieldHierarchy` / `GridBlock` / `SPHParticleData`. |
| 2. Calculate | `calculate/` | numpy / scipy / numba only. Arrays in, arrays out; no files, no `bpy`. |
| 3. Export | `export/` | Writes and reads files. `write_volume` writes any grid or hierarchy; only `write_vdb` imports `openvdb`, and it always writes the sidecar. Meshes and particles go to `.h5`. |
| 4. Sequence | `pipeline.py`, `snapshot_loop.py` | `run(pipeline.json)` picks a loader (`load/loaders.py`), calculation steps (`calculate/steps.py`) and export objects (`export/objects.py`) by name and hands them to one loop (`export_sequence`) over a snapshot folder. A step makes arrays; an object only writes them. |
| 5. Web page | `astrocanvas/viewer/` | Encodes the finished files for the browser; calculates nothing new. |
| 5. Blender | `astrocanvas/blender/` | Runs inside Blender. Reads the sidecar from each imported object (`astrocanvas_meta`), never parses file names for physics. |

Import each function from the module that holds it, for example
`from astrocanvas.backend.export.vdb import write_volume` (normal Python) or
`from astrocanvas.blender.material import create_band_material` (inside Blender).
Plugins only need `from astrocanvas import register`.

## Which function to use

Every run is a `pipeline.json` (see [pipeline.json](Pipeline/pipeline_json.md)) and a `blender.json` (see [blender.json](Blender/blender_json.md)); the table says what to put in each.

| You want to… | `pipeline.json` | `blender.json` |
|---|---|---|
| Look at one snapshot, nothing written | none: `astrocanvas.view(ds)` in Jupyter ([web page](Viewer/html_settings.md#a-quick-page-in-jupyter-astrocanvasview)) | none |
| Build only the web page | `export.viewer` without `export.blender` | optional |
| Render AMR/grid snapshots as a volume | `loading: {"type": "volume", "layout": "levels"}`, `export.objects: [{"type": "volume"}]` | `volume` object with an `amr_level_bands` material |
| Let the camera frame the data by itself | the same | leave the camera distances out ([automatic camera](Blender/Animation_setup.md#automatic-camera)) |
| Follow a collapsing core with the camera | the same (each level sidecar stores the core) | `camera: {"type": "views", "view": "track"}` |
| Render SPH snapshots as a volume | `loading: {"type": "particles", "fields": ["particle_mass", "smoothing_length"]}`, `calculation: [{"op": "deposit", "input": {"field": "particle_mass", "smoothing_length": "smoothing_length"}, "settings": {"intensive": false, "res": 256}, "output": {"field": "density"}}]`, `export.objects: [{"type": "volume", "grid": "grid"}]` | `volume` object with a `glow_gas` material |
| Render glass-like species shells | a `deposit` step, then `ridges` / `bands` steps, a `volume` object of that grid, `space: {"center": true, "fit": 1}` | `glass_bands` object |
| Render an isosurface / ridge surface as a mesh | `calculation: [..., {"op": "isosurface", "input": {"field": ...}, "settings": {"threshold": ...}}]`, `export.objects: [{"type": "surface"}]` (ridge surface: a `ridges` step with `settings.surface: true`, then `"input": {"field": "<f>_ridge_surface"}, "settings": {"threshold": 0}`) | `mesh_sequence` object with a `glow_surface` material |
| Animate raw particles | `export.objects: [{"type": "particles", "fields": [...]}]` | `mesh_sequence` object |
| Add your own calculation or output | a plugin file with an `op` or `object` (see [Plugins](Pipeline/Plugins.md)) | a new look preset, or a new type in `astrocanvas/blender/media.py` or `scene.py` (see [Blender internals](Blender/Internals.md)) |
| Loop over snapshots in your own script | `export_sequence(input_dir, output_dir, load_fn, write_fn)` | the functions in [Blender functions](Blender/Animation_setup.md) |

## The export loop: `export_sequence`

### ```export_sequence(input_dir, output_dir, load_fn, write_fn, start_frame=None, end_frame=None, interpolate_missing=True, max_interp_gap=3, interp_field=None, patterns=None, manifest=None, workers=1, resume=False, volume_format="vdb", every=1) -> dict```

`astrocanvas.run` calls this with the pipeline's loader, steps and objects; call it yourself for a one-off script.

| Param | Meaning |
|---|---|
| `load_fn(path)` | Loads one snapshot and returns its data (`FieldHierarchy`, `GridBlock` or particles). |
| `write_fn(data, frame_num, interpolated)` | Writes one frame; may return `{"files": [...], "facts": {...}}`, which goes into `sequence.json`. |
| `start_frame`, `end_frame` | **Positions in the sorted snapshot list**, not snapshot numbers. |
| `interpolate_missing`, `max_interp_gap` | Fill gaps of at most this many missing or failed snapshots by linear interpolation of the neighbours. |
| `interp_field` | Field to interpolate (`None` = every field). |
| `patterns` | Glob pattern(s) for the snapshots; default: the usual names of each code ([list](Pipeline/pipeline_json.md#snapshot)). |
| `manifest` | Static entries for `sequence.json` (object name, objects, ...). |
| `workers` | Export this many frames at once, one process each (`load_fn` and `write_fn` must be picklable: top-level functions or `functools.partial` of them). |
| `resume` | Skip frames that an earlier run listed in `sequence.json` and whose files are all still there. |
| `every` | Process only every N-th snapshot, starting from the first; frames keep their numbers. Ignored when missing snapshots have to be interpolated. |

What it does:

1. `resolve_slot` lists the files (`collect_snapshot_files`, natural sort on the trailing number),
   infers the snapshot spacing, and marks missing numbers. Gaps that aren't a whole number of steps
   are reported in `irregular_gaps`, not filled.
2. Each snapshot is loaded and written in turn. A snapshot that fails to load counts as missing.
3. Missing frames are filled by `interpolate_frame` from their neighbours. Only the snapshots next to a
   gap are kept in memory, so long runs don't fill the RAM.
4. Frame numbers are positions in the sorted list, so a missing snapshot keeps its frame slot.

Returns `exports`, `interpolated_frames`, `unfilled_frames`, `failed_frames`, `resumed_frames`,
`missing_snapshot_numbers`, `snapshot_count`, `irregular_gaps`, `output_dir`.

```python
import yt
from astrocanvas.backend.snapshot_loop import export_sequence
from astrocanvas.backend.load.volume_data import load_volume
from astrocanvas.backend.export.vdb import write_volume

def load_fn(path):
    return load_volume(yt.load(path), fields=["temperature"], layout="levels")

def write_fn(hierarchy, frame, interpolated):
    level = hierarchy.levels[max(hierarchy.levels)]
    sidecars = write_volume(level.blocks[0], "out/T", frame=frame, fields="temperature")   # out/T/T_NNNN.vdb
    return {"files": [p[:-5] for p in sidecars]}

summary = export_sequence("snapshots", "out", load_fn, write_fn, interp_field="temperature")
```

## The `.vdb.json` sidecar

Every VDB that AstroCanvas writes has a JSON file next to it (`run_0060.vdb` → `run_0060.vdb.json`).
It says what is in the file, so the Blender side never has to guess from file names.
A shortened example for one Star Formation AMR level:

```text
{
  "astrocanvas_vdb": 1,
  "vdb": "Star_Formation_level_3_0024.vdb",
  "object_name": "Star_Formation",
  "grids": [
    {"name": "density", "field": "density", "log": true,
     "range": [-1.2, 6.4], "background": -2.2,
     "left_edge": [-6.25, -6.25, -6.25], "right_edge": [6.25, 6.25, 6.25],
     "cell_size": [0.098, 0.098, 0.098], "dims": [128, 128, 128], "units": "code_mass/code_length**3"}
  ],
  "bounds": {"left_edge": [-6.25, -6.25, -6.25], "right_edge": [6.25, 6.25, 6.25]},
  "scale": 100.0,
  "extra": {"layout": "amr_level", "level": 3, "coarsest": false,
            "child_bounds": {"left_edge": [...], "right_edge": [...]}, "core": {...}, "block_id": 0}
}
```

| Key | Meaning |
|---|---|
| `grids[]` | One entry per grid in the file. `name` is the Blender attribute name; `log` says the values are `log10(field)`; `range` is the written min/max; boxes are in world units (after the `space` rule); `units` is the field's unit before `log`. |
| `background` | VDB background value. Defaults to just below the grid minimum so every voxel is kept (a background equal to the minimum drops the uniform voxels and Blender shows the box edge). |
| `bounds` | Union of all grid boxes. |
| `extra` | Exporter-specific. AMR levels: `level`, `coarsest`, `child_bounds` (box of the next finer level), `core` (from `find_core`). Glass bands: `layout: "glass_bands"` and `layers`. |

Voxel `(i, j, k)` is centred at `left_edge + (i + 0.5) * cell_size`, so the VDB covers exactly
`[left_edge, right_edge]`.

Functions (`astrocanvas/backend/export/vdb.py`):

| Function | Meaning |
|---|---|
| `make_grid_entry(name, data, left_edge, cell_size, field=None, log=False, background=None)` | One grid for `write_vdb`. |
| `write_vdb(file_path, grids, object_name=None, scale=1.0, extra=None)` | Writes the VDB and its sidecar; returns the sidecar path. Needs `openvdb`. |
| `read_vdb_metadata(vdb_path, required=True)` | Reads the sidecar (error if missing and `required`). |
| `sidecar_path(vdb_path)` | `x.vdb` → `x.vdb.json`. |

In Blender, `setup_volume_animation` stores the sidecar on each object as the custom property
`astrocanvas_meta`; read it back with `json.loads(obj["astrocanvas_meta"])`.

## The sequence manifest: `sequence.json`

Every export (`astrocanvas run`, or `export_sequence` directly) writes `output_dir/sequence.json` (`astrocanvas_sequence: 2`). It is
rewritten after every finished frame with `"complete": false`, and a last time with
`"complete": true`, so a renderer running next to the export (the examples' `run.sh`) knows
which frames are done.

| Key | Meaning |
|---|---|
| `frames[]` | `frame`, `snapshot_number`, `source` (snapshot file), `time` (code units), `interpolated`, `files` (relative to the folder), `facts` (per object: value `ranges`, AMR `core`, ...) |
| `streams` | `{name: {dir, frames, format}}`: each stream is one numbered file sequence `<dir>/<name>_NNNN.vdb` or `.h5` (one AMR level, one volume, one mesh or particle object) that Blender plays on one object |
| `objects` | name, type and kind (`volume`, `surface`, `points`, ...) of each export object |
| `field_ranges` | global min/max of every written field, per object; `field` and `field_range` too when there is only one |
| `camera_track` | when frames have an AMR `core`: the core-following camera track of the whole run, per frame `target` and fly-in `progress` (0..1), with its settings (`form_value`, `zoom_snapshots`, `smooth_snapshots`) chosen from the data (`auto`); Blender and the web viewer read it and can override the settings |
| `auto_camera` | the automatic camera: per frame `target` and `view` (half the height to show), from the `focus` fact of each frame; used when `blender.json` sets no camera distances |
| `emission_bands` | the finished density bands of every volume object (levels, width, colours), automatic from the data unless `pipeline.json` sets them |
| `object_name`, `kind`, `context` | the pipeline's name, `"pipeline"`, and what the `"once"` steps returned (e.g. a fixed box centre) |
| `snapshot_step`, `missing_snapshot_numbers`, `failed_frames`, `unfilled_frames`, `irregular_gaps` | Gap bookkeeping |
| `export` | The export call: `function` (`astrocanvas.run`), `arguments` (the whole pipeline, paths relative to the output folder), `written` (UTC) |
| `versions` | astrocanvas version and commit, Python, numpy, scipy, yt, h5py, scikit-image, numba, openvdb |

VDB exports use one folder per stream:

```
Output/
  sequence.json
  Star_Formation_level_0/Star_Formation_level_0_0000.vdb (+ .vdb.json), ..._0001.vdb, ...
  Star_Formation_level_1/...
```

`setup_volume_animation(folder)` reads the manifest and makes one volume object per stream with
Blender's VDB sequence playback, so building the scene does not slow down with more frames.
`read_sequence_manifest(folder)` and `write_sequence_manifest(folder, manifest)` are in `export/manifest.py`.

## Calculations: `calculate/field_ops.py`

Pure numpy/scipy functions, shared by the plugins and usable on any 3D array.

| Function | Meaning |
|---|---|
| `hessian_ridge_mask(volume, sigma=1.2, lambda_pct=10, log_transform=None)` | Ridge step 1: smooth, keep voxels whose most negative Hessian eigenvalue is below its `lambda_pct` percentile, thin them with non-maximum suppression. Returns `(mask, smoothed)`. |
| `filter_ridge_components(mask, min_cluster_size=250)` | Ridge step 2: drop small 26-connected components. |
| `detect_ridges(volume, ...)` | Steps 1 + 2; returns `mask`, `raw_mask`, `smoothed`. Used by the `ridges` step. |
| `ridge_relative_field(volume, ..., max_distance=12.0)` | `volume / height of the nearest ridge`, so a level of 0.9 means "90 % of the local peak". |
| `band_fields(fields, layers, smooth_sigma=0.8, ridge_kwargs=None)` | The field each glass-band layer is drawn on (`mode="contour"`: the smoothed field; `mode="ridge"`: `ridge_relative_field`). |
| `band_grid_name(layer)` | VDB grid name of a layer (`<field>` or `<field>_ridge`). |
| `grid_to_surface(block, threshold, field)` | Marching-cubes isosurface in data coordinates, faces wound outward. Used by the `isosurface` step. |
| `poisson_chi(mask, ...)` | Smooth field whose isosurface runs through a ridge mask (the ridge surface). |
| `find_core(data, left_edge, cell_size, window=1.0)` | Densest cell (`peak`), field-weighted centroid within `window` dex of it (`position`) and `log10` of the peak (`max`). Stored in each AMR level sidecar for the core-tracking camera. |

## See also

- [`Volume_Data`](Pipeline/Volume_Data.md) and [`Particle_Data`](Pipeline/Particle_Data.md): the load and convert layers in detail
- [`Animation_setup`](Blender/Animation_setup.md) and [`Node_and_shading`](Blender/Node_and_shading.md): the Blender layer
