# Processing Volume Data

*Covers `astrocanvas/backend/load/volume_data.py`, `astrocanvas/backend/calculate/field_ops.py`, `astrocanvas/backend/calculate/surface.py` and `astrocanvas/backend/export/vdb.py`.*

Volume data refers to simulation snapshots produced by **grid-based** codes, often using an **Adaptive Mesh Refinement (AMR)** algorithm, which represent the fluid on a hierarchy of nested rectangular grid blocks — finer blocks are added on top of coarser ones wherever extra resolution is needed. [Athena++](https://www.athena-astro.app/) is one example of a grid-based (Godunov) hydrodynamics code, and is used as the running example throughout this page.

## Overview of Volume Data Pipeline

The recommended reading order is: start with the `pipeline.json` example, then drill down into the lower-level API if you need finer control. A pipeline is the simplest way to go from a snapshot directory to Blender-friendly VDB files, while the lower-level routines stay available for custom inspection and your own scripts.

### A high-level pipeline: `pipeline.json`

One settings file turns a snapshot directory into Blender-ready files (all keys: [Pipeline](pipeline_json.md)).
See also the [Readme Quickstart](https://github.com/Stanley-Lee-glitch/AstroCanvas#quickstart) for the Blender-side import.

**Volume → VDB sequence**, for volume rendering:
```json
{
  "snapshot": {"name": "Gas", "input": {"dir": "snapshots"}},
  "loading":  {"type": "volume", "vtype": "gas", "fields": ["density"], "layout": "auto"},
  "export":   {"blender": {"enabled": true, "dir": "exports"}, "objects": [{"type": "volume", "log": true}]}
}
```
```python
import astrocanvas
result = astrocanvas.run("pipeline.json")      # or: astrocanvas run pipeline.json
print(result["field_ranges"])          # global (min, max) of each field, for material scaling
print(result["interpolated_frames"])   # missing / failed snapshots filled from their neighbours
```

`layout`: `"levels"` for one seamless grid per AMR level, `"blocks"` for the simulation's blocks, `"auto"`
for `"levels"` when blocks overlap. Every VDB is written with a `.vdb.json` sidecar (grid names, value
ranges, units, boxes, and `extra` data such as the AMR level box or the core position). The Blender side
reads this file instead of guessing from file names.

**Volume → surface HDF5 sequence**, for isosurface rendering instead of a volume: an `isosurface` step
makes the mesh and a `surface` object writes it (it can sit next to the `volume` object in the same pipeline):
```json
"calculation": [{"op": "isosurface", "input": {"field": "density"}, "settings": {"threshold": 1e-21}}],
"export": {"blender": {"enabled": true, "dir": "Output"}, "objects": [{"type": "surface"}]}
```
> **Note:** on AMR data the surface is stitched together per block (or, with `layout="levels"`, per
> level, dropping triangles inside the next finer level), and hasn't been validated across a wide range
> of AMR layouts. Treat the merged surface as a starting point, not a guaranteed-watertight mesh.

What a run does:

1. `export_sequence()` (in `astrocanvas/backend/snapshot_loop.py`, see [Architecture](../Architecture.md#the-export-loop-export_sequence)) walks the snapshot list: it finds gaps in the
   numbering, loads each snapshot, and fills missing or failed snapshots (up to `frames.max_gap`
   in a row) by linear interpolation of their neighbours. Only those neighbours stay in memory.
   With `export.workers` it exports several snapshots at once; with `export.resume` it skips
   frames an earlier run finished.
2. each snapshot is loaded by the `volume` loader (`yt.load()` + `load_volume()`)
3. the `volume` object calls `write_volume(..., frame=N)`: one file per level, `Output/<name>_level_<L>/<name>_level_<L>_NNNN.vdb`, each with its `.vdb.json` sidecar; `Output/sequence.json` lists every frame (see [Architecture](../Architecture.md#the-sequence-manifest-sequencejson))
4. the global min/max of every field goes into `sequence.json` (`field_ranges`), so the Blender material can reuse the same scale

### A Lower-Level example: load + inspect + export

```python
import yt
from astrocanvas.backend.load.volume_data import load_volume
from astrocanvas.backend.export.vdb import write_volume

# 1) load a single snapshot
snapshot = "snapshot_000.hdf5"
ds = yt.load(snapshot)
hierarchy = load_volume(ds, vtype="gas", fields=["density"])

# 2) look at the values (the volume object stores the same summary in each sidecar)
from astrocanvas.backend.calculate.distribution import value_distribution
print(value_distribution(hierarchy, "density", log=True)["percentiles"])

# 3) export the frame to VDB files: density.vdb (every block a grid), or density_level_<L>.vdb for layout="levels"
write_volume(hierarchy, "density", fields="density", log=True)
```

## Data Structures

### `GridBlock`
The basic unit of volume data — a single uniform rectangular grid.

| Attribute | Type | Meaning |
|---|---|---|
| `block_id` | `int` | Identifier, unique within a level |
| `left_edge`, `right_edge` | `(3,) ndarray` | Physical bounds of the block |
| `dims` | `(3,) ndarray` | Voxel resolution along each axis |
| `fields` | `dict[str, ndarray]` | Field name → 3D array |

### `GridLevel`
Groups all `GridBlock`s at one AMR refinement level (same `cell_size`, not necessarily spatially contiguous).

| Attribute | Type | Meaning |
|---|---|---|
| `level` | `int` | AMR refinement level |
| `cell_size` | `(3,) ndarray` | Physical spacing at this level |
| `blocks` | `list[GridBlock]` | Blocks that belong to the level |

### `FieldHierarchy`
The full multi-level AMR volume.

| Attribute | Type | Meaning |
|---|---|---|
| `unit` | `dict` | Length/mass/time units |
| `field_units` | `dict` | Unit of each field's values as loaded: yt's code units (e.g. `code_mass/code_length**3`), `"derived"` for a callable |
| `levels` | `dict[int, GridLevel]` | All levels, keyed by level index |
| `layout` | `str` | `"blocks"` or `"levels"` (see below) |

## Loading the Data

### ```load_volume(ds, vtype="gas", fields=None, levels=None, region=None, object_name=None, layout="auto") -> FieldHierarchy```

| Param | Default | Meaning |
|---|---|---|
| `vtype` | `"gas"` | yt field type. Available `(vtype, field)` combinations can be checked via `ds.derived_field_list` / `ds.field_list`. |
| `fields` | `None` → `['density']` | Field name(s) to load. |
| `levels` | `None` | Restrict to these AMR levels. `None` = all. Valid range is `0` to `ds.max_level`. |
| `region` | `None` | yt data container (sphere, box, ...) to restrict loading to, instead of the full domain. |
| `layout` | `"auto"` | `"blocks"`, `"levels"`, or `"auto"` (`"levels"` when blocks overlap, else `"blocks"`). See below. |

```python
ds = yt.load("dataset")
hierarchy = load_volume(ds, vtype="gas", fields=["density", "pressure"])
```
With region constraint:
```python
box = ds.box([-0.5, -0.5, -0.5], [0.5, 0.5, 0.5])
hierarchy = load_volume(ds, fields=["density"], region=box)
```

### Methodology

`load_volume` has two layouts, stored on the result as `hierarchy.layout`:

1. **`"blocks"`** — reads blocks straight from `ds.index.grids`, one `GridBlock` per simulation
   block. Used by `"auto"` when `analyze_grid_structure` finds no overlapping grids.
2. **`"levels"`** — one complete uniform grid per refinement level (`block_id` = level). Used by
   `"auto"` when grids overlap (e.g. Enzo and FLASH, which keep coarse grids under refined ones).
   - Each level's box is the bounding box of all its blocks, filled with `ds.covering_grid` at that
     level's resolution.
   - Cells that only a finer level covers are filled with the average of the finer cells
     (`fill_from_finer`), finest level first, so every level grid is complete.
   - In Blender, `amr_level_band_material` blends each level into the next finer one with a smooth
     window, so the hand-over between levels shows no seam (separate block objects show their
     borders as lines and planes).
   - Assumes nested refinement (one refined region per level). Off-centre and non-cubic regions are
     fine; with several disjoint regions per level the level box is their bounding box.
   - `region` clips every level box to the region's bounding box (snapped to whole cells).

`write_volume` writes a `"levels"` hierarchy as `<stream>_level_<L>.vdb`; each
sidecar's `extra` holds `level`, `coarsest`, `child_bounds` (the next finer box) and `core` (densest
gas, `field_ops.find_core`), all in world units.

Athena++ files written with ghost zones (copies of the neighbouring cells around every block) are
read without them (`astrocanvas/backend/load/athena_ghosts.py`), so their blocks do not overlap and every cell
keeps the simulation's own value.

## Accessing the Data

`GridBlock` fields are a plain dict and can be accessed by key.
`FieldHierarchy` blocks are reached by indexing into `.levels`.

Useful attributes and methods:

| Member | Meaning |
|---|---|
| `GridBlock.keys()` | Shortcut for `.fields.keys()` |
| `FieldHierarchy.add_block(level, block, cell_size)` | Insert a `GridBlock` |

```python
density = block.fields["density"]     # raw field array
block.keys()                          # ['density', 'pressure']

finest_level = max(hierarchy.levels)
for block in hierarchy.levels[finest_level].blocks:
    print(block.block_id, block.dims)
```

### ```analyze_grid_structure(ds) -> GridStructureReport```

Inspects `ds.index.grids`, grouping by level and checking pairwise for overlap. Returns a report with:
- levels present, grid counts per level, and `refine_by`
- whether overlaps exist, and the overlapping pairs

It's useful for inspecting a dataset's grid layout in detail.

## Exporting to VDB

To bring a volume into Blender for volume rendering (rather than extracting a surface from it), export to [OpenVDB](https://www.openvdb.org/) (`.vdb`) — a hierarchical, sparse volumetric format used across VFX/rendering tools (Blender, Houdini, ...) that Blender imports natively.

`write_volume` is the one VDB writer for grids and AMR hierarchies (the `volume` object of a pipeline
calls it). It writes through `write_vdb`, so each `.vdb` gets a `.vdb.json` sidecar
(see [Architecture](../Architecture.md#the-vdbjson-sidecar)), and it returns the sidecar paths.

### ```write_volume(data, stream, frame=None, fields=None, log=False, space=None, split=None, half_float=False, npz=False, vdb_file=True, object_name=None, extra=None, background=None, units=None, core_field=None) -> list[str]```

| Param | Default | Meaning |
|---|---|---|
| `data` | | a `GridBlock` (one grid, e.g. an SPH deposit) or a `FieldHierarchy` |
| `stream` | | output path stem, e.g. `"Output/Gas"`. With `frame=N` the file is `Output/Gas/Gas_NNNN.vdb` (the numbered sequence Blender plays on one object); with `frame=None` it is `Output/Gas.vdb` |
| `fields` | all | field name or list; each becomes a grid with that name |
| `log` | `False` | `True`, or `{field: True}` for some fields: write `log10` of the field for fields spanning many decades, in any units; zero, negative and NaN cells get the smallest positive value of the frame; recorded per grid in the sidecar |
| `space` | `None` | code units -> world units: `{"scale": s}`, `{"center": true}`, `{"fit": L}` or a mix (`{"center": true, "fit": 1}` = box in [-0.5, 0.5]). The same rule as a pipeline's `space` |
| `split` | `None` | `FieldHierarchy` only, see below |
| `half_float` | `False` | 16-bit floats, about 1/3 of the file size |
| `object_name` | stream name | name stored in the sidecar and used for grid names |
| `extra` | `None` | anything else you want Blender to know, stored in the sidecar's `extra` |
| `background` | `None` | VDB background value (default: just below each grid's minimum) |
| `units` | `None` | `{field: unit}` stored per grid |
| `core_field` | first field | `split="levels"`: field whose densest point is stored as `core` |
| `npz` | `False` | also write the arrays as `.npz` next to each `.vdb`, which the web page can be built from without `openvdb` |
| `vdb_file` | `True` | `False`: only the `.npz` and the sidecar, no `openvdb` needed (what a viewer-only run does) |

**`split`** decides how a `FieldHierarchy` becomes files, i.e. whether it becomes one Blender object or many:

| `split` | Files | Blender result |
|---|---|---|
| `"levels"` (the default for `layout="levels"`) | one per AMR level, `<stream>_level_<L>` | one object per level; the sidecar's `extra` holds `level`, `coarsest`, `child_bounds` (box of the next finer level) and `core` (densest gas, from the finest level), all in world units. `amr_level_band_material` and the core-tracking camera read these. Seamless AMR rendering |
| `"single"` (the default otherwise) | one file, one internal grid per block (`<name>_l<L>_b<B>`) | one volume object that holds every block as its own grid; a material of your own has to add up the grids by name |

Use `split="levels"` with `layout="levels"` for AMR data: the materials of `blender.json` and the web page work with it.

## Extracting Surfaces from a Volume

In a pipeline an `isosurface` calculation step makes the mesh and a `surface` export object writes it
([pipeline.json](pipeline_json.md)). The step calls these functions, which you can also use by hand on a
`GridBlock` (or one block of a `FieldHierarchy`).

### `SurfaceData`
The resulting container.

| Attribute | Type | Meaning |
|---|---|---|
| `vertices` | `(N,3) ndarray` | Mesh vertices |
| `faces` | `(M,3) ndarray` | Mesh faces |
| `normals` | `(N,3) ndarray`, optional | Per-vertex normals |
| `attributes` | `dict[str, (N,) ndarray]` | Per-vertex values (Blender point attributes) |

### ```grid_to_surface(block, threshold, field="density") -> SurfaceData```

A marching-cubes isosurface at `threshold` of `field` (via `skimage.measure.marching_cubes`, the method of
[Lewiner et al. 2003](../References.md#lewiner-2003)), in data
coordinates (voxel i centred at `left_edge + (i + 0.5) * cell`, as in the VDB export), with faces wound
outward (from high values to low). `None` if the field never reaches `threshold`. The `surface` export
object moves it into world units with `export.space`.

```python
block = hierarchy.levels[max(hierarchy.levels)].blocks[0]  # a single finest-level block
surface = grid_to_surface(block, threshold=1.5, field="density")
```

### Ridge surfaces

For **filament/ridge-like structures** (e.g. shocks, dense filaments), where no single threshold cleanly
separates structure from background, a `ridges` step with `"surface": true` adds `<f>_ridge_surface`, and an
`isosurface` step at threshold 0 of that field is the ridge surface:

1. **Ridge detection** (`detect_ridges`) — Gaussian-smooths the field (`sigma`), computes the Hessian at every voxel, and finds voxels where the smallest eigenvalue `l3` is below a percentile threshold (`lambda_pct`) *and* less than the second eigenvalue `l2` (indicating a ridge rather than a blob or plane). Non-maximum suppression along the dominant eigenvector direction thins this into a 1-voxel-wide ridge.
2. **Component filtering** — connected-component labeling on the ridge voxels; components smaller than `min_cluster_size` are discarded as noise.
3. **Poisson surface reconstruction** (`poisson_chi`) — estimates a normal vector at each ridge point via local PCA of its `normal_k` nearest neighbors (oriented outward from the point cloud centroid), splats the normal field onto the grid, smooths it (`grid_sigma`), and solves the Poisson equation for an implicit scalar field `chi` via FFT. `<f>_ridge_surface` is `chi` minus its `isovalue_pct` percentile, so the surface is where it is 0.

`sigma`, `lambda_pct` and `min_cluster_size` are dataset-dependent; check them on a new field.

### Saving the surface
You can save the surface into a .hdf5 file and prepare it for Blender.
### `save(file_path, data, mode="w", compression="gzip", compression_opts=4)`

`data` is `{object_name: instance_or_list_of_instances}` — a list represents animation frames, and must be a single consistent type per object.  
`mode="a"` appends/replaces named objects while leaving other objects in an existing file untouched while `mode="w"` overwrites the whole file.


```python
save("stromgren_sphere.hdf5", {
    "OI_surface":       [OI_frame_0, OI_frame_1, ...],
    "OII_surface":      [OII_frame_0, OII_frame_1, ...],
})
```
## See also
- [`Animation`](../Blender/Animation_setup.md) — importing a VDB sequence produced here as an animated Blender volume
- [`Particle_Data`](Particle_Data.md) — the SPH-native counterpart to this module
