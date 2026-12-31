# AstroCanvas

**AstroCanvas** turns astrophysical simulation data into physically interpretable renders in Blender
and into interactive 3D web viewers (one HTML page that runs in any browser). It bridges scientific
data libraries like `yt` with Blender's rendering engine and WebGL, so the same data gives final
ray-traced frames and a view you can explore and share, with automated, reproducible workflows.

Comparison with other visualization tools:

| Capability | AstroCanvas | [`yt`](https://doi.org/10.1088/0067-0049/192/1/9) | [ParaView](https://www.paraview.org) / [VisIt](https://github.com/visit-dav/visit) | [AstroBlend](https://doi.org/10.1016/j.ascom.2016.02.002) | [Houdini-astro](https://doi.org/10.1088/1538-3873/aa51b3) | [SciBlend](https://doi.org/10.1016/j.cag.2025.104264) | [3D Slicer](https://www.slicer.org) |
|---|---|---|---|---|---|---|---|
| Particle-based snapshot input | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | — |
| Grid-based (AMR) snapshot input | ✓ | ✓ | ~ | ~ | ✓ | ~ | ~ |
| Volume rendering | ✓ | ✓ | ✓ | — | ✓ | — | ✓ |
| Feature extraction (isosurface/ridge) | ✓ | ✓ | ✓ | ~ | ~ | ~ | ~ |
| Physically-based ray-traced rendering | ✓ | — | ~ | ✓ | ✓ | ✓ | — |
| Field-driven color/opacity mapping | ✓ | ✓ | ✓ | ~ | ~ | ✓ | ✓ |
| Multi-frame 3D animation | ✓ | ~ | ~ | ~ | ✓ | ✓ | ~ |
| Open-source | ✓ | ✓ | ✓ | ✓ | — | ✓ | ✓ |

See more in the documentation:
https://stanley-lee-glitch.github.io/AstroCanvas/

## Installation

The repository is about 5 MB: code, documentation and tests. The examples (settings, notebooks, `.blend` files,
snapshots and web viewers) are downloaded separately (step 4) from
**[AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing)**.

### Step 1: Get the code

```bash
git clone --depth 1 https://github.com/Stanley-Lee-glitch/AstroCanvas
cd AstroCanvas
```

Leave out `--depth 1` if you want the full history.

### Step 2: Install the `astrocanvas` package

AstroCanvas is a pip package. It targets **Python 3.11** (3.9 or newer works). From inside your clone:

```bash
pip install -e .
```

This installs `astrocanvas` and its dependencies (`numpy`, `scipy`, `h5py`, `matplotlib`,
`scikit-image`, `numba`, `yt`).

`requirements.txt` lists the exact tested versions: `pip install -r requirements.txt -e .`.

**VDB export (`openvdb`)** is needed for Blender volume exports (`export.blender` in `pipeline.json`).
Install it with conda into the same environment:

```bash
conda install -c conda-forge openvdb
```

Without it, viewer-only runs (`export.viewer` without `export.blender`), `astrocanvas.view(ds)`, surface, and particle (HDF5) exports still work.

### Quick 3D preview in Jupyter (one line, no `openvdb` or `pipeline.json`)

```python
import yt, astrocanvas

ds = yt.load("path/to/snapshot")
astrocanvas.view(ds, field="density", height=600)
```

Pass `center=[x, y, z], size=L` to zoom into a sub-region (in simulation code units), or `out="preview.html"` to write a self-contained HTML file instead of an inline notebook iframe.
All options: [the web page](Documentation/Viewer/html_settings.md#a-quick-page-in-jupyter-astrocanvasview).

### Step 3: Set up Blender's Python

Blender has its own bundled Python. AstroCanvas supports Blender 4.2 LTS and 5.x.

**(A) Make `astrocanvas` importable in Blender.** In the **Scripting** tab:

```python
import runpy
runpy.run_path(r"C:\path\to\AstroCanvas\local_import.py")   # inside your clone
import astrocanvas.blender.scene
```

**(B) Install `h5py` into Blender's Python** (only needed to import `.h5` files; VDB workflows run in stock Blender):

```bash
"<path-to-blender-python>" -m ensurepip
"<path-to-blender-python>" -m pip install h5py
```

Blender's Python is by default under `<blender_install>/<version>/python/bin/`
(Windows: `C:\Program Files\Blender Foundation\Blender <version>\<version>\python\bin\python.exe`).

### Step 4: Get the example data (optional)

The examples are not in git: their settings, snapshots and web viewers live in the public
[AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing) Google Drive
folder. Run the following from the root of the cloned repo to put them into `Example/`:

```bash
python Tools/get_example_data.py --list               # all examples, their sizes, and what you already have
python Tools/get_example_data.py sedov_blast          # 40 MB: four snapshots of a point explosion
python Tools/get_example_data.py stromgren            # 254 MB: one SPH snapshot
python Tools/get_example_data.py planet_impact        # 3.9 GB: 300 SPH snapshots
python Tools/get_example_data.py star_formation       # 9.8 GB: 29 Athena++ snapshots
python Tools/get_example_data.py all --settings-only  # the JSON files, notebooks and scripts of every example
python Tools/get_example_data.py all --viewer-only    # only the web viewers
```

`--data-only` skips the viewer and `--only PATTERN` picks some snapshots (the settings always come along). Files you
already have are skipped, and a settings file you changed is kept (`--reset-settings` puts the original back).

## Architecture: Two JSON files control everything

The pipeline for visualization:

```text
snapshots --pipeline.json--> Output/ (.vdb, .h5, sequence.json) --blender.json--> renders
                                                                                  \-> web viewer
```

| File | Controls | Run with |
|---|---|---|
| `pipeline.json` | the backend: which snapshots, which fields, what to compute and write | `astrocanvas run pipeline.json` |
| `blender.json` | the look, in Blender and on the web page: objects and materials, camera, lights, render, page texts | `astrocanvas render` (no code to write), or reload the page |

### 1. `pipeline.json`: the backend

Reads the raw simulation snapshots and produces a sequence of files and metadata in `Output/`,
which are rendered in Blender or the web viewer.

It has four sections, in the order the work happens: **snapshot** (which files), **loading**
(file -> data; reads every field the run needs), **calculation** (one ordered list of steps that make
arrays from loaded or previously computed fields) and **export** (the objects to write, one file per
object per frame). Export objects only write what the calculation made, and `astrocanvas check` rejects
steps naming unloaded fields.

```json
{
  "snapshot": {"name": "Star_Formation", "input": {"dir": "Data", "pattern": "*.athdf"}},
  "loading":  {"type": "volume", "fields": ["density"], "layout": "levels"},
  "export":   {"space": {"scale": 100},
               "blender": {"enabled": true, "dir": "Output"},
               "viewer": {"enabled": true, "dir": "Viewer", "res": 128, "every": 1},
               "objects": [{"type": "volume", "log": true}]}
}
```

Only `export.objects` and one of `export.blender` / `export.viewer` are needed. Keys starting with `_` (`"_comment"`) are notes and are ignored. Paths
are relative to the folder of `pipeline.json`. `"plugins"` lists Python files that add steps (a bare
name is a file in `astrocanvas/backend/plugin/`).

**`snapshot`**

| Key | Default | Choices |
|---|---|---|
| `name` | the example folder's name | name stem of the output files and Blender objects |
| `input.dir` | `"Data"` | folder of snapshots |
| `input.pattern` | the usual names of each code | glob, e.g. `"snapshot_*"`. Found without it: `.athdf`, `.hdf5`, `.h5`, numbered `.vtk` (Athena), `*_hdf5_plt_cnt_0100` and `*_hdf5_chk_0100` (FLASH), `DD0043/DD0043` (Enzo), `output_00080/info_00080.txt` (RAMSES, found but not readable as a volume yet) and `plt00100` folders (AMReX: Castro, Nyx, ...). Set it for other names, or when the folder holds more than one series |
| `frames.start`, `frames.end` | all | positions in the sorted snapshot list (not snapshot numbers); `end` included |
| `frames.interpolate` | `true` | fill missing or failed snapshots from their neighbours |
| `frames.max_gap` | `3` | longest run of missing snapshots that is filled |

**`loading`: read one snapshot** (`"type"` picks the loader)

| Loader | Option | Default | Meaning |
|---|---|---|---|
| `volume` (grid/AMR: Athena++, Enzo, ...) | `fields` | must be given | yt fields to read (list every field that calculation steps or export objects need) |
| | `vtype` | `"gas"` | yt field type |
| | `layout` | `"auto"` | `"levels"`: one seamless grid per AMR level; `"blocks"`: the code's own blocks; `"auto"`: levels when blocks overlap |
| | `levels` | all | only these refinement levels |
| | `yt` | `{}` | extra `yt.load` arguments, e.g. `{"units_override": {...}}` |
| `particles` (SPH: SWIFT, GIZMO, ...) | `ptype` | `"gas"` | yt particle type (a wrong one stops the run and lists the types in the file) |
| | `fields` | `[]` | every particle field the run uses; only the positions are read without being named. yt's names `particle_mass`, `smoothing_length` and `density` work for every code (in code units); names on disk work too |
| | `derived` | `[]` | computed fields, e.g. `[{"type": "species_fraction", "element": "N"}]` for `NI_fraction`, `NII_fraction`, ... |
| | `yt` | `{}` | extra `yt.load` arguments |

**`calculation`: one ordered list of steps**

Each step is `{"op": name, "input": {...}, "settings": {...}, "output": {...}}` and runs on every snapshot, in the order written. A group may be left out when every key in it has a default. A step with
**`"once": true`** runs only on the first snapshot of the data (also when `--start` is later), at its place in the list, and what it returns goes
into the **context**; later steps (and export objects) read it as `"context:<key>"`. Planet Impact's
`impact_center` is such a step: it needs the phases from `phase_fields` before it, and the deposits
after it use its centre. The context is also stored in `sequence.json`.

**`"only": "blender"`** on a step or an export object leaves it out of a viewer-only run (`export.blender` off).

Built-in steps:

**`smoothing_length`**: a smoothing length for particles whose snapshot has none, as a new particle field. Gas from an SPH code has one
(load it: `"smoothing_length"` in `loading.fields`); dark matter feels only gravity, so most codes save none for it. The kernel of
each particle then ends at its 64th nearest particle: small in a halo, large in a void. In a periodic box neighbours across the edge count.

| Option | Default | Meaning |
|---|---|---|
| `settings.neighbours` | `64` | the kernel ends at the particle with this number, counted from the particle itself. More: smoother; fewer: sharper and noisier |
| `output.field` | `"smoothing_length"` | name of the new particle field |

```json
"loading": {"type": "particles", "ptype": "PartType1", "fields": ["particle_mass"]},
"calculation": [
  {"op": "smoothing_length", "settings": {"neighbours": 64}, "output": {"field": "smoothing_length"}},
  {"op": "deposit",
   "input": {"field": "particle_mass", "smoothing_length": "smoothing_length"},
   "settings": {"intensive": false, "res": 256},
   "output": {"grid": "dm", "field": "dm_density"}}
]
```

**`deposit`**: particle field(s) onto a named grid. This is the only way particles reach a grid. Each particle is spread over a kernel
whose size comes from its smoothing length, so every deposit names that field.

| Option | Default | Meaning |
|---|---|---|
| `input.field`, `output.field` | must be given, same | particle field (or list) and its name(s) on the grid |
| `input.smoothing_length` | must be given | particle field with the smoothing lengths |
| `input.mass` | must be given for an average | particle field with the masses |
| `input.density` | none | for an average: particle field with the densities, so that each particle counts with its volume, mass / density. Without it (dark matter, stars) it counts with its mass |
| `input.where` | all | only particles where this boolean field is true |
| `settings.intensive` | `true` | average of the field (fractions, temperature), or sum per volume (`false`): `"input": {"field": "particle_mass"}`, `"settings": {"intensive": false}` gives the density |
| `settings.res`, `settings.box` | `256`, all | cells per side and region `{"center": [x, y, z] or "context:key", "size": L}`; set by the first deposit into a grid |
| `settings.kernel_scale` | `1.0` | widen every kernel |
| `settings.kernel_gamma` | the code's own | kernel radius / smoothing length: 1.936 for SWIFT and AREPO, 1 for other codes. Set `1` for a field that is already a radius, such as `SubfindHsml` (IllustrisTNG dark matter) |
| `settings.blur` | `0` | Gaussian blur, in cells |
| `settings.scale` | `1` | multiply the values (number or `"context:key"`, e.g. a unit factor) |
| `output.grid` | `"grid"` | grid name; export objects use it with `"grid"` |

**`flow_coordinates`**: the way from each particle back to where it was at two reference snapshots, so bumps on a surface move with the matter (`"follow"` in `blender.json`). Options: `input.id_field` (`"ParticleIDs"`), `settings.period` (`40`), `output.prefix` (`"flow"`).

**`filter_particles`**: a named set of particles for a `particles` export object. The loaded particles
stay as they are, with all their fields, so later steps still see every particle.

| Option | Default | Meaning |
|---|---|---|
| `input.where` | all | only particles where this boolean field is true |
| `input.smoothing_length` | none | particle field with the smoothing lengths, for `box` and `kernel_scale` |
| `settings.origin` | none | subtract this point from positions (`[x, y, z]` or `"context:key"`) |
| `settings.box` | all | region `{"center": [x, y, z] or "context:key", "size": L}`: only particles inside, with their whole kernel if `smoothing_length` is given; positions are then measured from its centre |
| `settings.kernel_scale` | `1.0` | multiply the `smoothing_length` field of the set by this |
| `output.particles` | `"particles"` | name of the set; the export object picks it with `"particles"` |

**`ridges`**: ridge detection on grid fields, shared by `bands` and `isosurface`. For each field `f` it adds
`f_ridge` (f / the height of the nearest ridge, so 0.9 = 90 % of the local peak) and, with
`surface`, `f_ridge_surface`, whose isosurface at 0 is the ridge surface.

| Option | Default | Meaning |
|---|---|---|
| `input.grid` | `"grid"` | a grid made by `deposit` |
| `input.field` | must be given | field (or list) to find ridges in |
| `settings.smooth` | `0.8` | Gaussian smoothing (cells) first |
| `settings.sigma`, `lambda_pct`, `min_cluster_size` | `1.2`, `10`, `250` | the Hessian ridge finder: its smoothing, the eigenvalue percentile that counts as a ridge (higher: more), the smallest ridge piece kept (cells) |
| `settings.max_distance`, `min_height` | `12`, `0.001` | `f_ridge` is 0 further than this (cells) from a ridge, or near ridges lower than this fraction of the field's maximum |
| `settings.surface` | `false` | also make `f_ridge_surface`; then `normal_k` (20), `grid_sigma` (1.5), `isovalue_pct` (50: lower grows the surface) tune the Poisson reconstruction |

**`bands`**: glass-shell fields of a grid (Strömgren). Each band lights one thin shell of one field.

| Option | Default | Meaning |
|---|---|---|
| `input.grid` | `"grid"` | a grid made by `deposit` |
| `settings.bands` | `[]` | `[{"field", "mode", "level", "width"}]`; `mode` `"contour"`: shell where field = `level`; `"ridge"`: shell where `field_ridge` (from a `ridges` step) = `level`; `width`: shell thickness. `level` can be a number, a percentile of the positive values such as `"p90"`, or `"auto"` / left out (`"p95"`; `0.9` for a ridge). `width` can be a number, or `"auto"` / left out (4 % of the range between the 1st and 99th percentile). Automatic values come from the first snapshot and stay fixed for the whole sequence, so set the level by hand for a field that is still zero there |
| `settings.smooth` | `0.8` | contour bands: Gaussian smoothing (cells) first |
| `settings.both_modes` | `false` | keep each field both as contour and as ridge (ridge needs a `ridges` step for that field), so the web page can switch each shell; a shell starts in its own `mode`. The other form starts at half of the field's maximum (contour) or at `0.9` (ridge). Makes the output and the page's data up to twice as big; the page downloads a form only when it is chosen |
| `output.grid` | same grid | name of the band grid (by default the grid's fields are replaced by the band fields) |

Field names `bands` puts on the grid: one shell field per band, `f` for a contour band and `f_ridge` for a
ridge band (e.g. `NII_fraction_ridge`). The volume object writes them; list them in its `fields` to make them visible.

**`isosurface`**: a triangle mesh where a grid field equals `threshold` (marching cubes), for a
`surface` export object. Normals point outward (from high values to low). On AMR grids every level is
meshed and the faces a finer level covers are dropped.

| Option | Default | Meaning |
|---|---|---|
| `input.grid` | the loaded grids | a grid made by `deposit` |
| `input.field` | must be given | field of the surface |
| `input.attributes` | `{}` | uniform grid: per-vertex values from grid fields, `{name: field}` or `{name: {"field": f, "inward": cells}}` |
| `settings.threshold` | `None` | surface value, in the field's own units, `"context:<key>"`, or a percentile of the positive values such as `"p90"`. When omitted or `"auto"`, chosen from `percentile`. Automatic values come from the first snapshot and are fixed for the whole sequence; override with a physical value. A ridge surface is `"input": {"field": "f_ridge_surface"}`, `"settings": {"threshold": 0}` after a `ridges` step with `surface: true` |
| `settings.percentile` | `95.0` | percentile of positive field values used when `threshold` is `None` or `"auto"` |
| `output.surface` | `"surface"` | name of the mesh, for a `surface` export object |

**`field_lines`**: magnetic field lines traced on the loaded `levels` grids (`loading.layout: "levels"`).
One pool of `n_lines` lines covers every scale, from the whole box down to the finest AMR level around the
densest cell, so there are no regions or radii to choose. It works for any box (any size, shape or
position) and for a single grid as well as for AMR. With `track`, up to a
tenth of the lines per snapshot is renewed when one scale holds too many, so a run that zooms in keeps lines
at every scale. The smallest scale is 8 cells of the finest level. Each line stores its scale (closest
approach to the densest cell), which the web page uses to show the lines that fit the current zoom: when
fewer than a fifth of the lines fit, it adds the next larger ones that still enter the view.
Tracked lines keep their ids: each seed moves with the gas velocity to the next snapshot and the line is
traced again from there (field lines are frozen into the gas in ideal MHD). Every field named below must
be listed in `loading.fields`.

| Option | Default | Meaning |
|---|---|---|
| `input.magnetic_field` | must be given | 3 loaded fields for **B** (and \|B\| colour), e.g. `["magnetic_field_x", "magnetic_field_y", "magnetic_field_z"]` |
| `input.velocity` | must be given when `track` is `true` | 3 loaded fields for gas velocity, e.g. `["velocity_x", "velocity_y", "velocity_z"]` |
| `input.density` | must be given | loaded field used to find the densest cell, which the small-scale lines are placed around |
| `settings.n_lines` | `200` | number of lines, shared by all scales |
| `settings.track` | `true` | follow the same lines over time (needs `export.workers` 1); `false`: new lines in every snapshot |
| `settings.points_per_line` | `96` | tracked lines: every line resampled to this many points, seed in the middle, closer together near the densest cell |
| `settings.max_jump` | `0.25` | tracked lines: a line that ends up further than this × its own size (a quarter of its length) from where the gas carried it is replaced by a new one |
| `settings.seed` | `1` | random seed |
| `output.lines` | `"field_lines"` | name of the result, for a `lines` export object |

Steps tied to one code or material are example plugins in `astrocanvas/backend/plugin/`, named under
`"plugins"` by file name: `"aneos_phase"` (step `phase_fields`: ANEOS temperature, phase, melt and
vapour fractions; Planet Impact) and `"swift_chimes_species"` (derived `species_fraction`: SWIFT/CHIMES
ion fractions; Strömgren) ([Plugins](Documentation/Pipeline/Plugins.md)).

**`export`**

| Key | Default | Choices |
|---|---|---|
| `space` | none (code units) | `{"scale": s}`, `{"center": true}`, `{"fit": L}`, or a mix: `{"center": true, "fit": 1}` puts the box in [-0.5, 0.5] |
| `workers` | `1` | snapshots exported at once (one process each) |
| `resume` | `false` | skip frames an earlier run already wrote |
| `blender.enabled` | `true` | write the files Blender reads (`.vdb`, which needs `openvdb`, and `.h5`) |
| `blender.dir` | `"Output"` | where they and `sequence.json` go |
| `viewer.enabled` | `true` | build the web page |
| `viewer.dir` | `"Viewer"` | the folder of the page |
| `viewer.res` | automatic | cells per side of the volumes on the page. Automatic: 128 for AMR levels, the grid's own size up to 256 for glass shells, half the grid for Planet Impact |
| `viewer.every` | `1` | show only every N-th snapshot, starting from the first (`10`: every 10th). Blender always gets every snapshot |
| `objects` | (needed) | one entry per object, below |

Write out a `blender` block, a `viewer` block or both; a block that is left out is off, and at least one must be on:

```json
"export": {
  "blender": {"enabled": true, "dir": "Output"},
  "viewer": {"enabled": true, "dir": "Viewer", "res": 128, "every": 1},
  "objects": [{"type": "volume", "log": true}]
}
```

With `blender` off, the run needs no `openvdb` and leaves only the page, in `Viewer/`. While it runs, its working files
(`.npz`, `.h5`, `sequence.json`) are in `<viewer.dir>_work`; that folder is deleted once the page is built. When the run
stops or a snapshot fails, the folder stays, and `--resume` continues from there. `astrocanvas viewer` builds a page again
only from a run with `blender` on. Such a page-only run also computes only the snapshots the page shows, except when tracked field lines or
the interpolation of missing snapshots need the others. Its colour range and automatic camera then come from those
snapshots alone. So a quick review looks like this (use the position of your own `deposit` step; a volume without
one has no `res` to lower):

```bash
astrocanvas run pipeline.json --set export.blender.enabled=false --set export.viewer.every=10 --set calculation.0.settings.res=64
```

**`export.objects`: the full object settings**

Each object writes **its own file per frame**, named after the object: `<output>/<name>/<name>_NNNN.vdb`
or `.h5`. `"type"` picks the object, `"name"` its name (default: the snapshot name, or
`<name>_<type><i>` when there are several). Blender's `blender.json` points at an object by this name.
Objects only write what the calculation made (a grid, a mesh from `isosurface`, particles, lines); they
never compute new arrays. With particle data, a volume takes a `grid` from a `deposit` step.

| Object | Option | Default | Meaning |
|---|---|---|---|
| `volume` → `.vdb` | `grid` | the loaded grids | a grid made by `deposit` or `bands` |
| | `fields` | all fields of the grid | fields to write, one VDB grid each (set e.g. `["density"]` when extra fields are loaded for calculation steps so only density goes into the VDB) |
| | `log` | `false` | write log10 of the values, field by field: `{"density": true, "velocity_x": false}` (a field left out is not log), or one `true` / `false` for all (zero, negative and NaN cells get the smallest positive value of the frame) |
| | `background` | min - 1 | value outside the data: a number or `{field: number}` |
| | `half_float` | `false` | 16-bit floats, about 1/3 of the size |
| | `npz` | `false` | also write each `.vdb`'s arrays as `.npz` next to it, so the web viewer can be built where `openvdb` is not installed |
| | `split` | `"levels"` when `loading.layout` is `"levels"`, else `"single"` | AMR: `"single"` (all blocks in one file) or `"levels"` (one file per level, which Blender blends) |
| | `core_field` | first field | `split: "levels"`: field whose peak is stored as the core (for the tracking camera) |
| | `emission_bands` | automatic | optional. Every volume sidecar stores `extra.distribution` of the written field (min, max, percentiles, a 64-bin histogram), and Blender and the web viewer pick shader band levels from it: 10 levels evenly over 10–90% of [lowest 1st percentile, highest max] of the whole sequence, width 0.12 × the level spacing, turbo colours (inferno for dark matter: particles of `ptype` `PartType1` or one named dark matter) over levels ± 0.3, amplitude `0.003 × 10^(0.55 × (level − lowest level))`. Give any of `levels`, `count`, `width`, `cmap`, `cmap_range`, `amplitude {base, slope}` here to fix it for both; `blender.json` can still override each key. The result, with the finished band list (`bands`: level, width, amplitude, colour, which Blender only draws), is written to `sequence.json` under `emission_bands.<object>` |
| `surface` → mesh `.h5` | `surface` | the only `isosurface` result | which `isosurface` step's mesh (its `output.surface`). Meshes are not interpolated over missing snapshots |
| `particles` → points `.h5` | `particles` | the loaded particles | which `filter_particles` set (its `output.particles`) |
| | `fields` | all loaded | values stored on each point |
| `lines` → lines `.h5` | `lines` | the only `field_lines` result | which `field_lines` step's lines (its `output.lines`). One group, `unified`: points (units of its R about its centre), offsets, \|B\|, line ids and scales; `sequence.json` facts give the line count and, for tracked lines, how many were carried over from the previous snapshot, survived and jumped |

```bash
astrocanvas check pipeline.json     # lists mistakes before anything runs
astrocanvas run pipeline.json       # --workers 4, --resume, --start/--end, --set calculation.3.settings.res=128
astrocanvas plugins                 # every loader, step and object, with its options
astrocanvas fields <snapshot>        # what is in a snapshot: fields, AMR levels or particle types
```

Your own steps go in a small Python file listed under `"plugins"`; see
[Plugins](Documentation/Pipeline/Plugins.md) for how to write one.

### 2. `blender.json`: the look

No Blender code to write: `astrocanvas render` starts Blender, which builds the scene from this file. Run it from the example folder, or open the example's `.blend` and press
**Run Script** (it reads `blender.json` next to the `.blend`; edit and run again, no rebuild):

```bash
astrocanvas render blender.json                                                      # every frame -> Images/
astrocanvas render blender.json --frames 20 --set camera.view=mid --set render.samples=16   # one frame, with other settings
astrocanvas render --open blender.json                                               # the scene in Blender's window
```

`--set key=value` changes a setting for one run only. It looks for Blender on the PATH, in the usual install folder and in the `BLENDER` variable; or give `--blender PATH`.
`astrocanvas render --describe` lists every type and option.

```json
{
  "output": "Output",
  "frames": {"start": 0, "end": null},
  "palettes": {"amber": {"range": [3.25, 4.1], "stops": [[0.0, [0.05, 0.008, 0.002]], [1.0, [1, 0.95, 0.85]]]}},
  "camera": {"type": "orbit", "target": [0, 0, 0], "dist": 100, "elev": 35, "az": -90},
  "objects": {
    "gas": {"type": "volume", "material": {"type": "glow_gas", "densities": {"vapour": 3.0}, "palette": "amber", "attribute": "logT"}}
  },
  "lights": [{"type": "SUN", "energy": 2.0, "color": [1, 0.75, 0.5], "angle": 0.1, "rotation_deg": [40, 0, -40]}],
  "world": {"color": [0, 0, 0, 1], "strength": 0},
  "render": {"engine": "CYCLES", "samples": 64, "view_transform": "Standard", "resolution": [1920, 1080], "resolution_percentage": 50}
}
```

Keys starting with `_` are comments; paths are relative to `blender.json`.

**Top level**

| Key | Choices |
|---|---|
| `output` | the backend's output folder (`"Output"`) |
| `frames` | `start`, `end`: which frames to import |
| `palettes` | named colour maps: `{"range": [lo, hi], "stops": [[position, [r, g, b]], ...]}` |
| `world` | background `color`, `strength` and `stars` |
| `lights` | list of lights: `type` (`SUN`, `POINT`, `AREA`, `internal_star`, ...), `name`, `energy`, `color`, `angle`, `rotation_deg`, `location`; `internal_star` is a star at the core of a `volume` with `prep` |

**`camera`** (`"type"` picks it; all take `lens` in mm or `fov` in vertical degrees, and `clip_start`, `clip_end`)

| Type | Keys |
|---|---|
| `look_at` | `location`, `look_at` |
| `orbit` | `target`, `dist`, `elev` (degrees above the xy plane), `az` (degrees from +x) |
| `views` | `views` (`name: [distance, [fade r0, r1]]`), `view` (one of them, or `track`), `direction`; for `track` (core-tracking camera, along `Output/sequence.json` `camera_track`): `far`, `near`, and to override the automatic track `form_value`, `zoom_snapshots`, `smooth_snapshots`; with none of `views`, `far`, `near`, `keyframes`, `form_value`, `zoom_snapshots`, `smooth_snapshots` the automatic camera is used, with `zoom` (times its distance: `2` = twice as far), `fade_ratio` (width of the edge fade, `0.3`), `fov` (`35`); `track`: `"auto"` or `"core"` forces one; `keyframes`: [your own camera path](Documentation/Blender/blender_json.md#camera-keyframes) |

**`objects`** (one entry per object, `"type"` picks it; every object takes `"enabled": false`)

| Type | Imports | Keys |
|---|---|---|
| `volume` | the VDB sequence in `Output/` (one object per AMR level for level exports) | `material`, `prep` (merge levels into one grid, for `lit_dust`) |
| `mesh_sequence` | per-frame meshes from `Output/<object>/<object>_NNNN.h5` | `object` (the export object's name in pipeline.json), `material`, `fragments` (debris fragments with their own `material`) |
| `glass_bands` | the VDB as glass-like shells | `layers` (per field: `color`, `gain`, `fade_faces`, `mode`, `level`, `width`, `enabled`), `tone`, `live`, `fade`, `absorption`, `samples`, `render` (`none` / `live` / `composite`), `reuse_layers`, `render_dir`, `prefix` |
| `field_lines` | the magnetic field lines of a pipeline `lines` object, as glowing tubes | `object` (default `B_lines`), `sets` (list, or `{set: {radius, bmin, bmax}}` for the look), `frames_per_snapshot`, `scale`, `strength`, `radius_scale`, `resolution`, `colors` (`[[0-1, [r, g, b]], ...]` over log \|B\|), `opacity`, `fade` (`[r0, r1]` or `"camera"`), `fade_center`, `r_bands`, `min_separation`, `density` (the page's export writes these) |

**Materials** (`"type"` picks it; every material takes `name`)

| Type | Look | Keys |
|---|---|---|
| `amr_level_bands` | Gaussian bands in log density across AMR levels. Bands are automatic from the data in the sidecars (or `emission_bands` in pipeline.json); override with `levels`, `count`, `width`, `cmap`, `cmap_range`, `cmap_start` (where on the colour map the range begins, default `0.15`; the web page `0`), `amplitude` (`{"base", "slope"}`) | `fade` (`[r0, r1]` or `"camera"`), `fade_center`, `absorption`, `blend`, `object` (export object to take the bands from) |
| `lit_dust` | gas as dust that scatters and blocks light, lit by the `lights` (for `volume` with `prep`) | `opacity`, `contrast`, `glow`, `glow_color`, `extinction`, `color`, `anisotropy`, `lines`, `ionized_dust` |
| `glow_gas` | emitting volume coloured by a palette | `densities` (`{grid: weight}`), `glow`, `color`, `attribute`, `log10`, `palette` |
| `glow_surface` | glowing surface coloured by a palette | `attribute`, `log10`, `palette`, `melt`, `solid_glow`, `melt_glow`, `rough_solid`, `rough_melt` (or `roughness`, `glow`), `specular`, `speckle_scale` |

**`render`**: `engine`, `device` (`GPU`, `CUDA`, `OPTIX`, `HIP`, `METAL`, `ONEAPI` or `CPU`; `GPU` falls back to the CPU with a warning), `samples`, `denoise`, `volume_bounces`,
`max_bounces`, `transparent_max_bounces`, `volume_step_rate`, `volume_max_steps`, `view_transform`,
`look`, `exposure` (stops), `bloom` (soft glow around bright parts, `0` to `1`), `streaks` (cross on the brightest points, `0` to `1`), `resolution`, `resolution_percentage`, `filepath`.

**Looks.** The three examples hold a cinematic look next to their plain settings: `"look": "cinematic"` with
`"looks": {"cinematic": {"extends": "cinematic_nebula", ...}}`, where the preset lies in `astrocanvas/blender/presets/`.
`--set look=null` renders the plain (scientific) settings; the web page always uses those. All keys:
[Looks](Documentation/Blender/blender_json.md#looks).

All details: [Blender scene settings](Documentation/Blender/blender_json.md).

#### The web page

The page reads the same `blender.json`, so bands and shells are set once.

**What the page takes from the Blender settings**

| Page | From `blender.json` |
|---|---|
| density bands | the `material` of the first `volume` object: `levels`, `count`, `width`, `cmap`, `cmap_range`, `cmap_start`, `amplitude {base, slope}`; a missing key is automatic from the data |
| surfaces and particles | the `mesh_sequence` object that shows them: `enabled`, and in its `material` (for particles, `fragments.material`) `attribute`, `log10` and `palette`. Without one: the first field in alphabetical order that has one number per point and is not the same everywhere, in log10 when positive and spanning more than a factor of 10, from its 1st to its 99th percentile over all snapshots |
| glass shells | the `glass_bands` object: `layers` (`color`, `gain`, `fade_faces`, `mode`, `level`, `width`, `enabled`), `tone`, `fade` |
| moving camera | `camera`: `views`, `direction`, `fov`, `far`, `near`, `keyframes`, and `form_value`, `zoom_snapshots`, `smooth_snapshots` (these three need a rebuild). With none of `views`, `far`, `near`, `keyframes` or these three: the automatic camera, with `zoom` (times its distance) and `track` (`"auto"` / `"core"`) |

**The `html` block** (only for the page; Blender ignores it; where both say something, `html` wins)

| Key | Default | Choices |
|---|---|---|
| `title`, `subtitle`, `note`, `description` | title from the data | texts shown on the page |
| `theme` | `"night"` (`"ember"` for impacts) | page colours |
| `camera.fov` | `35` (glass `30`, impact `25`) | vertical field of view in degrees |
| `camera.direction` | `[1, 0.75, 0.6]` | the direction the camera looks from |
| `camera.views` | automatic camera: `{"full", "mid", "inner"}` found from the data, else `{"full", "mid", "inner"}` | named camera distances, one button each. Without them, the buttons fit the gas ([how](https://stanley-lee-glitch.github.io/AstroCanvas/Viewers/#automatic-camera)) |
| `camera.follow_views` | automatic camera: all but `full`, else `["inner"]` when cores are stored | views that follow the moving target |
| `camera.view` | none: the automatic camera moves | the named view the page opens on, such as `"full"`; `camera.start` wins |
| `camera.start` | none | the view the page opens on: `frame` (Blender frame), `target`, `distance`, `direction`. Written by the export |
| `camera.elevation`, `azimuth`, `distance`, `target`, `zoom_limits` | `55`, `-90`, first view, `[0, 0, 0]`, from the box size | Planet Impact: starting camera, closest and farthest zoom |
| `lines_visible` | the `field_lines` object's `enabled` | show the magnetic field lines at start (`?bfield=0` or `1` in the URL overrides it) |
| `impact.point_radius` | `0.04` | debris point size |
| `impact.t_range` | the surface palette's `range` | log10 T range of the colours |
| `impact.vapour_density`, `impact.vapour_emission` | the `glow_gas` material's vapour density, and that x its `glow` | vapour opacity and glow: a number, or `[[hours, value], ...]` over time, linear in between |
| `impact.spray_density` | the `glow_gas` material's spray density | how much denser spray looks than vapour |
| `sliders` | none | page-only sliders (quality, fade radius, edge highlight, line width, particle size, ...). Written by the export |
| `bands`, `shells`, `tone`, `fade`, `lines` | the Blender objects | make the page differ from Blender: the keys of the volume material, a list of `{field, color, gain, ...}`, the glass `tone` and `fade`, and a list of `{id, radius, bmin, bmax}` |

For Planet Impact, the palette, surface glow and roughness, debris glow, gas densities and `SUN` lights come from the
Blender part of the same `blender.json`, so a change there changes both. `html.impact` is only for making the page differ.

The page always draws with the Standard colour tone (plain sRGB), whatever `render.view_transform` says; that key is
Blender's. The plain settings of the examples use Standard too, so `--set look=null` renders what the page shows; their
cinematic looks, which only Blender draws, use AgX. An exported `blender.json` is always Standard.

**Export blender.json** (under **Render** on the page) saves a complete `blender.json` for what you see: the
camera and snapshot, bands or shells with brightness, hidden ones left out, and everything else kept from the
file the page loaded. Put it next to `pipeline.json`: Blender renders that view, and the page opens on it after
the next build. With several snapshots, **Export blender.json (animation)** writes the moving camera over all
snapshots instead (not on Planet Impact pages).

Three things have no Blender version, and the page says so when you export: edge highlight, the slice plane, and
a moment between two snapshots (the nearest snapshot is used). Lighting stays simpler on the page than in
Cycles, so Planet Impact is close rather than identical.

## Your own data

1. `astrocanvas fields <snapshot>` lists the fields, AMR levels or particle types of your file.
2. Write a `pipeline.json`: copy the example closest to your simulation code and change `snapshot` and `loading`.
   `astrocanvas check pipeline.json` lists mistakes.
3. Build only the web page, with few snapshots: `astrocanvas run pipeline.json --set export.blender.enabled=false --set export.viewer.every=10`.
4. Set the look on the page and press **Export blender.json**; put the file next to `pipeline.json`.
5. `astrocanvas run pipeline.json` for all snapshots, then `astrocanvas render blender.json`.

[Getting started](Documentation/Getting_started.md#6-your-own-data) shows each step with a small public dataset.

## Quickstart

There are ten runnable examples; [download](#step-4-get-the-example-data-optional) one into `Example/` first. The three below have a notebook that
walks through it, a `pipeline.json` (the backend, step 1: `astrocanvas run pipeline.json`)
and a `blender.json` (the Blender scene, step 2: `astrocanvas render`, no Blender code to write). Start with [`Star_Formation`](https://stanley-lee-glitch.github.io/AstroCanvas/Examples/#star-formation).

| Example | Demonstrates | Needs |
|---|---|---|
| [`Star_Formation`](https://stanley-lee-glitch.github.io/AstroCanvas/Examples/#star-formation) | AMR snapshots → one seamless VDB per AMR level (`layout="levels"`) → Gaussian-band volume render with a camera that follows the collapsing core | `astrocanvas` + `openvdb`, Star Formation data |
| [`Stromgren_Ionization_Front`](https://stanley-lee-glitch.github.io/AstroCanvas/Examples/#stromgren-ionisation-front) | SPH snapshot → ion-fraction grids → band VDB → glass-band render (one shell per ion) | `astrocanvas` + `openvdb`, Stromgren data |
| [`Planet_Impact`](https://stanley-lee-glitch.github.io/AstroCanvas/Examples/#planet-impact) | SPH snapshots → material state from ANEOS → gas VDB + surface mesh + debris fragments; all of the look in `blender.json` | `astrocanvas` + `openvdb` (snapshots downloaded separately) |

Seven smaller ones, made from public Enzo, FLASH, Athena and other datasets, are listed under [Examples](https://stanley-lee-glitch.github.io/AstroCanvas/Examples/).

Each example also has an interactive browser viewer in `Viewer/`, see [Interactive viewer](#interactive-viewer-no-blender).

Running an example from the command line looks like this (Star Formation shown):

```bash
cd Example/Star_Formation
astrocanvas run pipeline.json               # writes Output/Star_Formation_level_<L>/*_NNNN.vdb + Output/sequence.json
                                            # (without pip install: python ../../cli.py run pipeline.json)
astrocanvas render blender.json --frames 0:28
```

Or open the example's `.blend` in Blender (`Star_Formation.blend`, `Stromgren_Ionization_Front.blend`, `Planet_Impact.blend`):
it holds no data, only a copy of `astrocanvas/blender/blender_scene.py` in the Scripting tab, which reads `blender.json` next to the .blend. Run step 1 first so `Output/`
exists (Strömgren ships its `Output/` precomputed, so it can skip step 1), then press **Run Script** (Star Formation: then F12 / Ctrl+F12 to render; Strömgren shows its glass
bands live in the viewport, in Rendered mode with Eevee, and renders the final composite only with `objects.shells.render` set to `composite`). Edit `blender.json` and press Run Script again to change the look.

The shipped Star Formation data is every 5th snapshot, so frame *N* is snapshot 5*N*. The
`run.sh` next to each script runs both steps in one (Slurm) job and renders each frame as soon as
`Output/sequence.json` lists it.

## Interactive viewer (no Blender)

[`astrocanvas/viewer/viewer.html`](astrocanvas/viewer/viewer.html) is **one generic WebGL page for every dataset**. It holds only drawing code
(ray-marched volumes and nested AMR levels, glass-band shells, surface meshes, points, field lines) and reads
everything else from a data folder, so the same page works for any data AstroCanvas exports:

| File in the folder | What it holds |
|---|---|
| `index.html` | a copy of `astrocanvas/viewer/viewer.html` (the page reads the folder it sits in) |
| `data.json` | what the data is: frames, AMR boxes, value ranges, file names. Written by the builder; rebuild rather than edit |
| `blender.json` | how it looks (a copy of the example's `blender.json`). Edit and reload; every key is optional and has an automatic default, so a folder without it still shows a sensible picture |
| `data/` | volumes as PNG mosaics, field lines and meshes as JSON |

Drag to orbit, scroll to zoom, W A S D Q E to fly. It ray-marches the same density bands / glass-band shells /
impact look as the Blender scripts, in real time, but with simpler lighting than Cycles (no shadows or reflections),
so use it to explore and tune, and Blender for final frames. Open the examples online at
**https://stanley-lee-glitch.github.io/AstroCanvas/Viewers/**, or download the viewer folders next to each
example with `python Tools/get_example_data.py all --viewer-only`.

Three ways to open a folder, none needs a server of ours:

```bash
cd Example/Star_Formation/Viewer && python -m http.server 8000   # 1. any static web server: open http://localhost:8000
```

2. `viewer.html?data=<folder>/` on any static host (GitHub Pages) or in Jupyter, e.g.
   `IFrame("Viewer/index.html", "100%", 650)` in the example notebooks (last cell).
3. Double-click `index.html`: browsers do not let a page opened from disk read the files next to it, so the page
   asks you to drop or pick the folder, and reads it locally (nothing is uploaded).

`astrocanvas run` builds the viewer when `export.viewer` is on in `pipeline.json`, with or without the Blender files
(see [`export`](#1-pipelinejson-the-backend)).
You can also build or rebuild a viewer separately from an existing `Output/` folder:

```bash
astrocanvas viewer Example/Star_Formation/Output --out Example/Star_Formation/Viewer
astrocanvas viewer Example/Stromgren_Ionization_Front/Output --out Example/Stromgren_Ionization_Front/Viewer
astrocanvas viewer Example/Planet_Impact/Output --out Example/Planet_Impact/Viewer --every 10
astrocanvas viewer --update Example/*/Viewer   # put the newest viewer.html into built folders (data untouched)
```

The builder calculates nothing itself: levels, bands, shells, field lines and the camera track all come from `Output/`
(`sequence.json` and the `.vdb` / `.npz` / `.vdb.json` / `.h5` files); it only resamples and packs them for the
browser. The look comes from `blender.json` next to `pipeline.json` (or `Output/`), which is copied next to the page.

The example viewers are not in git; the docs site downloads them from Drive when it builds. To publish a new or rebuilt
one, see [Adding an example](https://stanley-lee-glitch.github.io/AstroCanvas/Examples/#adding-an-example).

`--inline` writes a single self-contained `index.html` instead (settings and data embedded), `--res` sets the size
of the viewer's cubes. `astrocanvas viewer --help` lists the options.

The field lines are calculated by the pipeline (`field_lines` step and `lines` object in
`Example/Star_Formation/pipeline.json`), *tracked*: each line's seed is carried with the gas velocity from
snapshot to snapshot and the line is traced again, so the page moves the same lines smoothly between snapshots.
`Output/sequence.json` reports, per frame, how many lines carried over, survived and were replaced. The same files go into Blender as glowing tubes (`objects.field_lines` in
`Example/Star_Formation/blender.json`, off by default). Their look (tube radius, |B| colour range) is set in
`blender.json`.

**Automatic camera.** The pipeline chooses where to look and how close for every snapshot, from the data, and stores
it in `Output/sequence.json` (`auto_camera`). The page and Blender use it when `blender.json` sets no camera distances,
so new data needs no camera settings. Any of `views`, `far`, `near`, `keyframes`, `form_value`, `zoom_snapshots` or
`smooth_snapshots` in `blender.json` `camera` switches to your own camera. To keep the automatic one but stand further
back or closer, set only `"camera": {"zoom": 1.5}` (1.5 times the distance).

The Star Formation example sets its distances by hand. It opens with **Moving camera** (button or `C`): the camera frames the cloud, flies in
as the core collapses and follows it, the same path as the Blender example's `camera.view` `track`. The pipeline
computes that track once per run and writes it into `Output/sequence.json` (`camera_track`), with settings chosen
from the data: the fly-in starts when the peak density has made a quarter of its rise from the first frame to its
highest value, and lasts a third of the snapshots left after that. `form_value`, `zoom_snapshots`
and `smooth_snapshots` in `blender.json` `camera` override them.

## Tests

The calculation, conversion and sequence layers have a test suite that needs neither example data
nor Blender (the VDB tests are skipped without `openvdb`):

```bash
pip install -e ".[test]"     # AstroCanvas + pytest
python -m pytest tests
```

## Citing

[References](Documentation/References.md) lists what to cite for each example's data and simulation code,
and for the methods and software inside, with a [BibTeX file](Documentation/assets/astrocanvas.bib).

## Next steps

The [documentation](https://stanley-lee-glitch.github.io/AstroCanvas/) has a page for each JSON file and one on how each works inside:

- [Getting started](Documentation/Getting_started.md) and [Examples](Documentation/Examples.md)
- `pipeline.json`: [options](Documentation/Pipeline/pipeline_json.md), [plugins](Documentation/Pipeline/Plugins.md), [internals](Documentation/Pipeline/Internals.md)
- `blender.json`: [options](Documentation/Blender/blender_json.md), [internals](Documentation/Blender/Internals.md)
- the web page: [look and export](Documentation/Viewer/html_settings.md), [internals](Documentation/Viewer/Internals.md)
- [Architecture](Documentation/Architecture.md): the five layers (load, calculate, convert, sequence, Blender), the export loop and the file formats
