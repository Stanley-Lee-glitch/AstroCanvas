# `pipeline.json`: the backend

Every backend export is described by one file, `pipeline.json`, and run by one command:

```bash
astrocanvas run pipeline.json              # after pip install -e .
python path/to/astrocanvas/cli.py run pipeline.json   # from a clone without pip install
```

```python
import astrocanvas
astrocanvas.run("pipeline.json")           # the same from Python
astrocanvas.run("pipeline.json", snapshot={"frames": {"start": 0, "end": 4}})   # with overrides on top
```

The file says **what to compute**. How it looks (colours, camera, lights) is set in
`blender.json`, for Blender and the web page alike, so changing the look never re-runs the backend.

## Sections

A pipeline has four sections, in the order the work happens, plus the plugin files it uses.
Two rules keep data flow explicit: **calculation makes arrays, export only writes them**, and
**`loading` reads every field the run needs** — each calculation step names the loaded (or
previously computed) fields it uses, and `astrocanvas check` rejects steps naming unloaded fields.

```text
snapshot -> loading -> calculation -> export -> files in output/  (+ output/sequence.json)
which files  file -> data   steps, in order   one file per object per frame
```

| Section | What it says | Example |
|---|---|---|
| `plugins` | Python files that add steps (a bare name is a file in `astrocanvas/backend/plugin/`) | `["aneos_phase", "planet_impact.py"]` |
| `snapshot` | the name, which snapshot files, which frames | `{"name": "Impact", "input": {"dir": "Data", "pattern": "*.hdf5"}}` |
| `loading` | the loader and its options | `{"type": "volume", "fields": ["density"], "layout": "levels"}` |
| `calculation` | one ordered list of steps | `[{"op": "phase_fields"}, {"op": "impact_center", "once": true}, {"op": "deposit", ...}]` |
| `export` | world units, where to write, and the objects | `{"space": {"scale": 100}, "blender": {"enabled": true, "dir": "Output"}, "viewer": {"enabled": true, "dir": "Viewer", "res": 128, "every": 1}, "objects": [...]}` |

Paths are relative to the folder of `pipeline.json`. `loading.type` must be given; every other setting
that is left out has a default. Keys that
start with `_` (`"_comment"`, `"_res"`, ...) are notes and are ignored.

Planet Impact in full:

```json
{
  "plugins": ["aneos_phase", "planet_impact.py"],
  "snapshot": {"name": "Impact", "input": {"dir": "Data", "pattern": "*.hdf5"}, "frames": {"interpolate": false}},
  "loading": {"type": "particles", "ptype": "PartType0",
              "fields": ["particle_mass", "smoothing_length", "density",
                         "InternalEnergies", "MaterialIDs", "Velocities", "ParticleIDs"]},
  "calculation": [
    {"op": "phase_fields",
     "input": {"material_field": "MaterialIDs", "energy_field": "InternalEnergies", "density_field": "density", "eos_dir": "Data/EoS"}},
    {"op": "impact_center", "once": true, "input": {"mass": "particle_mass"}, "settings": {"surface_density": 1.0}},
    {"op": "impact_fields",
     "input": {"mass": "particle_mass", "density": "density", "smoothing_length": "smoothing_length",
               "velocity": "Velocities", "id": "ParticleIDs"},
     "settings": {"spray_density": "context:surface_density"}},
    {"op": "deposit",
     "input": {"field": "m_cond", "smoothing_length": "smoothing_length"},
     "settings": {"intensive": false, "res": 384, "box": {"center": "context:impact_center", "size": 110.0},
                  "scale": "context:density_unit_cgs", "blur": 1.5},
     "output": {"grid": "planet", "field": "condensed"}},
    {"op": "deposit",
     "input": {"field": "m_vap", "smoothing_length": "smoothing_length"},
     "settings": {"intensive": false, "res": 384, "box": {"center": "context:impact_center", "size": 110.0},
                  "kernel_scale": 2.5, "blur": 2.0},
     "output": {"grid": "gas", "field": "vapour"}},
    {"op": "debris", "settings": {"threshold": "context:surface_density"}},
    {"op": "filter_particles", "input": {"where": "debris"}, "settings": {"origin": "context:impact_center"},
     "output": {"particles": "debris"}},
    {"op": "isosurface", "input": {"grid": "planet", "field": "condensed"}, "settings": {"threshold": "context:surface_density"}}
  ],
  "export": {
    "blender": {"enabled": true, "dir": "Output"},
    "viewer": {"enabled": true, "dir": "Viewer", "res": 192, "every": 10},
    "objects": [
      {"type": "volume", "name": "Impact_gas", "grid": "gas", "fields": ["vapour"]},
      {"type": "surface", "name": "Impact_surface"},
      {"type": "particles", "name": "Impact_debris", "particles": "debris", "fields": ["T_K", "vel"]}
    ]
  }
}
```

(shortened; the real file is `Example/Planet_Impact/pipeline.json`).

## Options

### `snapshot`

| Key | Default | Choices |
|---|---|---|
| `name` | the example folder's name | name stem of the output files and Blender objects |
| `input.dir` | `"Data"` | folder of snapshots |
| `input.pattern` | the usual names of each code | glob, e.g. `"snapshot_*"`. Found without it: `.athdf`, `.hdf5`, `.h5`, numbered `.vtk` (Athena), `*_hdf5_plt_cnt_0100` and `*_hdf5_chk_0100` (FLASH), `DD0043/DD0043` (Enzo), `output_00080/info_00080.txt` (RAMSES, found but not readable as a volume yet) and `plt00100` folders (AMReX: Castro, Nyx, ...). Set it for other names, or when the folder holds more than one series |
| `frames.start`, `frames.end` | all | positions in the sorted snapshot list (not snapshot numbers); `end` included |
| `frames.interpolate` | `true` | fill missing or failed snapshots from their neighbours |
| `frames.max_gap` | `3` | longest run of missing snapshots that is filled |

### `loading`: read one snapshot (`"type"` picks the loader and must be given)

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

### `calculation`: one ordered list of steps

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

**`flow_coordinates`**: the way from each particle back to where it was at two reference snapshots, found by its id. Blender uses it so that
bumps on a surface move with the rock (`"follow"` in [blender.json](../Blender/blender_json.md#materials)), instead of the rock moving
through them. It makes the particle fields `flow_ax`, `flow_ay`, `flow_az` (to the first reference), `flow_bx`, `flow_by`, `flow_bz`
(to the second) and `flow_b` (weight of the second, 0 to 1). Deposit them on the surface's grid and list them in `input.attributes` of the
`isosurface` step. The two references take turns and each moves on while its weight is 0, so nothing jumps.
`export.space` must keep the lengths of the data. Each snapshot also reads its two references (positions and ids only).

| Option | Default | Meaning |
|---|---|---|
| `input.id_field` | `"ParticleIDs"` | particle field that names each particle; must be in `loading.fields` |
| `settings.period` | `40` | snapshots after which a reference moves on (even number). Less: the texture is stretched less; more: it stays the same for longer |
| `output.prefix` | `"flow"` | prefix of the new fields |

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

**`isosurface`**: a triangle mesh where a grid field equals `threshold` (marching cubes,
[Lewiner et al. 2003](../References.md#lewiner-2003)), for a
`surface` export object. Normals point outward (from high values to low). On AMR grids every level is
meshed and the faces a finer level covers are dropped.

| Option | Default | Meaning |
|---|---|---|
| `input.grid` | the loaded grids | a grid made by `deposit` |
| `input.field` | must be given | field of the surface |
| `input.attributes` | `{}` | uniform grid: per-vertex values from grid fields, `{name: field}` or `{name: {"field": f, "inward": cells}}` |
| `settings.threshold` | `None` | surface value, in the field's own units, a percentile of the positive values such as `"p90"`, or `"context:<key>"` (from a `"once"` step). When omitted or `"auto"`, chosen from `percentile`. Automatic values come from the first snapshot and are fixed for the whole sequence; override with a physical value. A ridge surface is `"input": {"field": "f_ridge_surface"}`, `"settings": {"threshold": 0}` after a `ridges` step with `surface: true` |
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
ion fractions; Strömgren). Your own steps return `{name: array}` ([Plugins](Plugins.md)).

### `export`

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

### `export.objects`: the full object settings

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

### Notes

**Frames.** `start` and `end` are positions in the sorted snapshot list (not snapshot numbers); `end` is
included. Files are sorted by the number at the end of their name. A missing number counts as a gap, and
gaps of up to `max_gap` snapshots are filled by interpolating their neighbours when `interpolate` is
true. Objects that can't be interpolated (particles) leave gaps empty.

**Space** (`export.space`). One rule for all objects, so a volume and a mesh of the same run line up:

| Rule | World position |
|---|---|
| `{"scale": s}` | code position x s (the domain centre stays where it is) |
| `{"center": true}` | the box is moved so its centre is at the origin |
| `{"fit": L}` | scaled so the longest side of the box is L |
| `{"center": true, "fit": 1}` | centred, in [-0.5, 0.5]: cameras and fades no longer depend on units |

**Long runs.** `workers: N` exports N snapshots at once, one process each (memory grows with N). `resume: true`
skips frames an earlier run already wrote (listed in `sequence.json`, every file still there), so a killed job can
carry on.

## Check before you run

```bash
astrocanvas check pipeline.json
```

lists every problem at once (unknown keys with the known ones beside them, missing options, steps naming
fields that are not loaded, an empty input folder, a plugin name that does not exist, and missing Python
packages required by the pipeline such as `yt`, `h5py`, `scipy`, `numpy`, `numba` for SPH `deposit`,
`scikit-image` for `isosurface`, `pillow` for the viewer, or
`openvdb` when `export.blender` writes a `volume` object) before anything heavy
starts. `run` checks the settings the same way first and stops on a problem.

## Command line

```bash
astrocanvas run pipeline.json --start 0 --end 4         # a few frames
astrocanvas run pipeline.json --workers 4 --resume      # 4 processes, skip finished frames
astrocanvas run pipeline.json --set calculation.3.settings.res=128          # override any setting (dotted key = JSON value)
astrocanvas run pipeline.json --set calculation.3.settings.box.size=80     # list entries by position
astrocanvas run pipeline.json --set export.blender.dir=Output_test --quiet
astrocanvas plugins [pipeline.json]                     # every plugin, its options and defaults
astrocanvas fields <snapshot>      # what is in a snapshot: fields, AMR levels or particle types
```

## What gets written

```text
Output/
  sequence.json                         frames, objects, value ranges, the whole pipeline, versions
  <name>/<name>_NNNN.vdb (+ .vdb.json)  a volume object (split "levels": <name>_level_<L>/...)
  <name>/<name>_NNNN.h5                 a surface, particles or lines object
Viewer/                                 the web page (index.html, data.json, blender.json, data/)
```

`sequence.json` (version 2) is rewritten after every finished frame with `"complete": false` until the
end, so Blender (or `run.sh`) can render a frame as soon as it is listed. It holds:

| Key | Meaning |
|---|---|
| `frames` | one entry per frame: snapshot number, time, files, interpolated or not, and `facts` per object (value `ranges`, the AMR `core`, ...) |
| `objects` | name, type and kind of every export object |
| `streams` | one entry per file sequence: the numbered file pattern, frame range and `format` (`vdb` or `h5`) |
| `field_ranges` | global value range of every written field per object (`field` / `field_range` when there is only one) |
| `export` | `"function": "astrocanvas.run"` and `arguments`: the whole pipeline as it ran, paths relative to the output folder |
| `auto_camera` | the automatic camera: where to look and how much to show, per frame ([how](../Blender/Animation_setup.md#automatic-camera)) |
| `camera_track` | AMR levels: the camera path that follows the densest point |
| `emission_bands` | the density bands of each volume object |
| `versions` | astrocanvas version and commit, Python, numpy, scipy, yt, h5py, scikit-image, numba, openvdb |
| `context` | what the `"once"` steps returned (e.g. the box centre) |

Every `.vdb.json` sidecar still records each grid's name, value range, `log`, units, box and the extra
values Blender needs. Version 1 manifests (from before `pipeline.json`) are still read.

## Next

- [Plugins](Plugins.md): the built-in loaders, steps and objects, and how to add your own.
- [Pipeline internals](Internals.md): what `astrocanvas run` does step by step.
- Details per data type: [volume (AMR) data](Volume_Data.md), [particle (SPH) data](Particle_Data.md),
  [planetary material states](Planetary_EoS.md), [HDF5 files](Save_and_load.md).
