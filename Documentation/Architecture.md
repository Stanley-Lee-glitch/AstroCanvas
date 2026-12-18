# Architecture

*Covers how the modules fit together, `Backend/workflow.py` (the export loop), `Backend/vdb_io.py` (the `.vdb.json` sidecar) and `Backend/field_ops.py` (the calculations).*

AstroCanvas is split into five layers. Each layer only uses the layers before it, so the science
(loading, maths, file writing) runs in a normal Python environment and Blender only reads finished files.

```text
 snapshots ──► 1. Load ──► 2. Calculate ──► 3. Convert ──► .vdb + .vdb.json / .hdf5 ──► 5. Blender
                 (yt)       (numpy/scipy)     (openvdb, h5py)                              (bpy)
              └──────────────── 4. Sequence: one loop over all snapshots ────────────────┘
```

| Layer | Modules | Rule |
|---|---|---|
| 1. Load | `volume_data.py` (`load_volume`), `particle_data.py` (`load_particles`), `swift_species_map.py` | The only layer that uses `yt`. Returns plain containers: `FieldHierarchy` / `GridBlock` / `SPHParticleData`. |
| 2. Calculate | `field_ops.py`, `sph_particle_to_grid.py` | numpy / scipy / numba only. Arrays in, arrays out; no files, no `yt`, no `bpy`. |
| 3. Convert | `vdb_io.py`, `grid_to_vdb.py`, `grid_to_surface.py`, `save_load_hdf5.py` | Writes files. Only `vdb_io.write_vdb` imports `openvdb`, and it always writes the sidecar. |
| 4. Sequence | `workflow.py` | One loop (`export_sequence`) over a snapshot folder. The `export_*_sequence` functions are presets that only say how to load one snapshot and write one frame. |
| 5. Blender | `Blender_Import/`, `Blender_Effect/` | Runs inside Blender. Reads the sidecar from each imported object (`astrovis_meta`), never parses file names for physics. |

Import the first four layers from `astrocanvas.backend` (normal Python) and the Blender layer from
`astrocanvas.api` (inside Blender).

## Which function to use

| You want to… | Use |
|---|---|
| Render AMR/grid snapshots as a volume | `export_volume_vdb_sequence(..., layout="levels")` → `setup_volume_animation(..., material=amr_level_band_material(...))` |
| Follow a collapsing core with the camera | `compute_core_track` + `setup_core_tracking_camera` on a `layout="levels"` export |
| Render SPH snapshots as a volume | `export_particle_vdb_sequence` → `setup_volume_animation` + `create_band_material` / `create_field_volume_material` |
| Render glass-like species shells | `export_particle_vdb_sequence(..., bands=LAYERS, normalize=True)` → `setup_volume_animation` → `render_glass_bands` |
| Render an isosurface / ridge surface as a mesh | `export_volume_surface_sequence` or `export_particle_surface_sequence` → `setup_animation` |
| Animate raw particles | `export_particle_particle_sequence` → `setup_animation` |
| Write your own exporter for another file type | `export_sequence(input_dir, output_dir, load_fn, write_fn)` |

## The export loop: `export_sequence`

### ```export_sequence(input_dir, output_dir, load_fn, write_fn, start_frame=None, end_frame=None, interpolate_missing=True, max_interp_gap=3, interp_field=None, patterns=None) -> dict```

| Param | Meaning |
|---|---|
| `load_fn(path)` | Loads one snapshot and returns its data (`FieldHierarchy`, `GridBlock` or particles). |
| `write_fn(data, frame_num, interpolated)` | Writes one frame; may return a dict describing what it wrote. |
| `start_frame`, `end_frame` | **Positions in the sorted snapshot list**, not snapshot numbers. |
| `interpolate_missing`, `max_interp_gap` | Fill gaps of at most this many missing or failed snapshots by linear interpolation of the neighbours. |
| `interp_field` | Field to interpolate (`None` = every field). |
| `patterns` | Glob pattern(s) for the snapshot files; default `.athdf`, `.hdf5`, `.h5`. |

What it does:

1. `resolve_slot` lists the files (`collect_snapshot_files`, natural sort on the trailing number),
   infers the snapshot spacing, and marks missing numbers. Gaps that aren't a whole number of steps
   are reported in `irregular_gaps`, not filled.
2. Each snapshot is loaded and written in turn. A snapshot that fails to load counts as missing.
3. Missing frames are filled by `interpolate_frame` from their neighbours. Only the snapshots next to a
   gap are kept in memory, so long runs don't fill the RAM.
4. Frame numbers are positions in the sorted list, so a missing snapshot keeps its frame slot.

Returns `exports`, `interpolated_frames`, `unfilled_frames`, `failed_frames`,
`missing_snapshot_numbers`, `snapshot_count`, `irregular_gaps`, `output_dir`.

```python
import yt
from astrocanvas.backend import export_sequence, load_volume, grid_to_vdb

def load_fn(path):
    return load_volume(yt.load(path), fields=["temperature"], layout="levels")

def write_fn(hierarchy, frame, interpolated):
    level = hierarchy.levels[max(hierarchy.levels)]
    grid_to_vdb(level.blocks[0], field="temperature", file_path=f"out/frame_{frame:04d}/T")

summary = export_sequence("snapshots", "out", load_fn, write_fn, interp_field="temperature")
```

## The `.vdb.json` sidecar

Every VDB that AstroCanvas writes has a JSON file next to it (`run_0060.vdb` → `run_0060.vdb.json`).
It says what is in the file, so the Blender side never has to guess from file names.
A shortened example for one Star Formation AMR level:

```text
{
  "astrovis_vdb": 1,
  "vdb": "Star_Formation_frame_24_level_3.vdb",
  "object_name": "Star_Formation",
  "grids": [
    {"name": "density", "field": "density", "log": true,
     "range": [-1.2, 6.4], "background": -2.2,
     "left_edge": [-6.25, -6.25, -6.25], "right_edge": [6.25, 6.25, 6.25],
     "cell_size": [0.098, 0.098, 0.098], "dims": [128, 128, 128]}
  ],
  "bounds": {"left_edge": [-6.25, -6.25, -6.25], "right_edge": [6.25, 6.25, 6.25]},
  "scale": 100.0,
  "extra": {"layout": "amr_level", "level": 3, "coarsest": false,
            "child_bounds": {"left_edge": [...], "right_edge": [...]}, "core": {...}}
}
```

| Key | Meaning |
|---|---|
| `grids[]` | One entry per grid in the file. `name` is the Blender attribute name; `log` says the values are `log10(field)`; `range` is the written min/max; boxes are in world units (after `scale`). |
| `background` | VDB background value. Defaults to just below the grid minimum so every voxel is kept (a background equal to the minimum drops the uniform voxels and Blender shows the box edge). |
| `bounds` | Union of all grid boxes. |
| `extra` | Exporter-specific. AMR levels: `level`, `coarsest`, `child_bounds` (box of the next finer level), `core` (from `find_core`). Glass bands: `layout: "glass_bands"` and `layers`. |

Voxel `(i, j, k)` is centred at `left_edge + (i + 0.5) * cell_size`, so the VDB covers exactly
`[left_edge, right_edge]`.

Functions (`Backend/vdb_io.py`):

| Function | Meaning |
|---|---|
| `make_grid_entry(name, data, left_edge, cell_size, field=None, log=False, background=None)` | One grid for `write_vdb`. |
| `write_vdb(file_path, grids, object_name=None, scale=1.0, extra=None)` | Writes the VDB and its sidecar; returns the sidecar path. Needs `openvdb`. |
| `read_vdb_metadata(vdb_path, required=True)` | Reads the sidecar (error if missing and `required`). |
| `sidecar_path(vdb_path)` | `x.vdb` → `x.vdb.json`. |

In Blender, `setup_volume_animation` stores the sidecar on each object as the custom property
`astrovis_meta`; read it back with `get_vdb_metadata(obj)`.

## The sequence manifest: `sequence.json`

Every `export_*_sequence` (through `export_sequence`) writes `output_dir/sequence.json`. It is
rewritten after every finished frame with `"complete": false`, and a last time with
`"complete": true`, so a renderer running next to the export (the examples' `run.sh`) knows
which frames are done.

| Key | Meaning |
|---|---|
| `frames[]` | `frame`, `snapshot_number`, `source` (snapshot file), `time` (code units), `interpolated`, `files` (relative to the folder) |
| `streams` | `{name: {dir, frames}}`: each stream is one numbered file sequence `<dir>/<name>_NNNN.vdb` (one AMR level, or one particle export) that Blender plays on one object |
| `field`, `field_range`, `log`, `scale`, `layout`, `object_name` | What was exported; `field_range` is the global min/max over all frames |
| `snapshot_step`, `missing_snapshot_numbers`, `failed_frames`, `unfilled_frames`, `irregular_gaps` | Gap bookkeeping |
| `export` | The export call: `function`, `arguments`, `astrovis_commit`, `written` (UTC) |

VDB exports use one folder per stream:

```
Output/
  sequence.json
  Star_Formation_level_0/Star_Formation_level_0_0000.vdb (+ .vdb.json), ..._0001.vdb, ...
  Star_Formation_level_1/...
```

`setup_volume_animation(folder)` reads the manifest and makes one volume object per stream with
Blender's VDB sequence playback, so building the scene does not slow down with more frames.
Older exports with `frame_XXXX/` folders still import the old way (one object per file).
`read_sequence_manifest(folder)` and `write_sequence_manifest(folder, manifest)` are in `vdb_io.py`.

## Calculations: `field_ops.py`

Pure numpy/scipy functions, shared by the exporters and usable on any 3D array.

| Function | Meaning |
|---|---|
| `hessian_ridge_mask(volume, sigma=1.2, lambda_pct=10, log_transform=None)` | Ridge step 1: smooth, keep voxels whose most negative Hessian eigenvalue is below its `lambda_pct` percentile, thin them with non-maximum suppression. Returns `(mask, smoothed)`. |
| `filter_ridge_components(mask, min_cluster_size=250)` | Ridge step 2: drop small 26-connected components. |
| `detect_ridges(volume, ...)` | Steps 1 + 2; returns `mask`, `raw_mask`, `smoothed`. Used by `grid_to_ridge_surface`. |
| `ridge_relative_field(volume, ..., max_distance=12.0)` | `volume / height of the nearest ridge`, so a level of 0.9 means "90 % of the local peak". |
| `band_fields(fields, layers, smooth_sigma=0.8, ridge_kwargs=None)` | The field each glass-band layer is drawn on (`mode="contour"`: the smoothed field; `mode="ridge"`: `ridge_relative_field`). |
| `band_grid_name(layer)` | VDB grid name of a layer (`<field>` or `<field>_ridge`). |
| `fill_from_finer(coarse, ..., fine, ..., refine_by)` | Fills coarse cells that only a finer AMR level covers with the average of the fine cells. Used by `load_volume(layout="levels")`. |
| `find_core(data, left_edge, cell_size, window=1.0)` | Densest cell (`peak`), field-weighted centroid within `window` dex of it (`position`) and `log10` of the peak (`max`). Stored in each AMR level sidecar for the core-tracking camera. |

## See also

- [`Volume_Data`](Backend/Volume_Data.md) and [`Particle_Data`](Backend/Particle_Data.md): the load and convert layers in detail
- [`Animation_setup`](Blender/Animation_setup.md) and [`Node_and_shading`](Blender/Node_and_shading.md): the Blender layer
