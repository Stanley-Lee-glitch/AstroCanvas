# `pipeline.json`: the backend

Every backend export is described by one file, `pipeline.json`, and run by one command:

```bash
astrocanvas run pipeline.json              # after pip install -e .
python path/to/astrocanvas/cli.py run pipeline.json   # from a clone without pip install
```

```python
import astrocanvas
astrocanvas.run("pipeline.json")           # the same from Python
astrocanvas.run("pipeline.json", frames={"start": 0, "end": 4})   # with overrides on top
```

The file says **what to compute**. How it looks (colours, camera, lights) is set on the Blender side or
in the viewer's `view.json`, so changing the look never re-runs the backend.

## Stages

Every snapshot goes through the same stages. Each stage is a **plugin** picked by name:

```text
input  -> load -> ops -> compute -> layers -> files in output/  (+ output/sequence.json)
          ^ loader  ^ op   ^ op      ^ layer (several per frame)
setup: runs once, on the first snapshot after "ops", before the loop (e.g. pick a fixed box)
space: one rule for code units -> Blender/world units, used by every layer
```

| Key | What it says | Example |
|---|---|---|
| `name` | name stem of the files and of the Blender objects (default: the example folder's name) | `"Star_Formation"` |
| `input` | which snapshot files | `{"dir": "Data", "pattern": "*.athdf"}` |
| `frames` | which snapshots, and gap filling | `{"start": 0, "end": 28, "interpolate": true, "max_gap": 3}` |
| `load` | the loader plugin and its options | `{"type": "volume", "fields": ["density"], "layout": "levels"}` |
| `ops` | op plugins, applied in order to every snapshot | `[{"op": "phase_fields", "eos_dir": "Data/EoS"}]` |
| `setup` | setup plugins, run once on the first snapshot; what they return is shared with every layer | `[{"type": "impact_center"}]` |
| `compute` | ops run on every snapshot after setup: your plugin's calculations and `deposit` onto named grids | `[{"op": "deposit", "grid": "gas", "field": "m_vap"}]` |
| `layers` | one entry per output object: a layer plugin and its options | `[{"type": "volume", "log": true}]` |
| `space` | code units -> world units | `{"scale": 100}` |
| `output` | where and how | `{"dir": "Output", "workers": 4, "resume": true}` |
| `plugins` | your own plugin files (paths relative to `pipeline.json`) | `["planet_impact.py"]` |

Paths are relative to the folder of `pipeline.json`. Everything that is not given has a default. Keys that
start with `_` (`"_comment"`, `"_res"`, ...) are notes and are ignored.

## Options

**Top level**

| Key | Default | Choices |
|---|---|---|
| `name` | the example folder's name | name stem of the output files and Blender objects |
| `input.dir` | `"Data"` | folder of snapshots |
| `input.pattern` | `.athdf`, `.hdf5`, `.h5` | glob, e.g. `"*.athdf"`; set it for files with no extension |
| `frames.start`, `frames.end` | all | positions in the sorted snapshot list (not snapshot numbers); `end` included |
| `frames.interpolate` | `true` | fill missing or failed snapshots from their neighbours |
| `frames.max_gap` | `3` | longest run of missing snapshots that is filled |
| `space` | none (code units) | `{"scale": s}`, `{"center": true}`, `{"fit": L}`, or a mix: `{"center": true, "fit": 1}` puts the box in [-0.5, 0.5] |
| `output.dir` | `"Output"` | where files and `sequence.json` go |
| `output.workers` | `1` | snapshots exported at once (one process each) |
| `output.resume` | `false` | skip frames an earlier run already wrote |
| `ops` | `[]` | steps applied to every snapshot, in order, e.g. `[{"op": "phase_fields", "eos_dir": "Data/EoS"}]` |
| `setup` | `[]` | steps run once on the first snapshot (e.g. pick a fixed box centre) |
| `compute` | `[]` | ops run on every snapshot after setup, so they can use `"context:key"` values; see [Several objects per frame](#several-objects-per-frame) |
| `plugins` | `[]` | your own Python files that add loaders, ops, setups or layers |

**`load`: read one snapshot** (`"type"` picks the loader)

| Loader | Option | Default | Meaning |
|---|---|---|---|
| `volume` (grid/AMR: Athena++, Enzo, ...) | `fields` | `["density"]` | yt fields to read |
| | `vtype` | `"gas"` | yt field type |
| | `layout` | `"auto"` | `"levels"`: one seamless grid per AMR level; `"blocks"`: the code's own blocks; `"auto"`: levels when blocks overlap |
| | `levels` | all | only these refinement levels |
| | `yt` | `{}` | extra `yt.load` arguments, e.g. `{"units_override": {...}}` |
| `particles` (SPH: SWIFT, GIZMO, ...) | `ptype` | `"PartType0"` | yt particle type (a wrong one stops the run and lists the types in the file) |
| | `fields` | `[]` | extra particle fields (positions, masses, densities and smoothing lengths are always read) |
| | `derived` | `[]` | computed fields, e.g. `[{"type": "species_fraction", "element": "N"}]` for `NI_fraction`, `NII_fraction`, ... |
| | `yt` | `{}` | extra `yt.load` arguments |

**`layers`: what to write**, one entry per object (`"type"` picks the layer; `"name"` sets its file and object name)

| Layer | Option | Default | Meaning |
|---|---|---|---|
| `volume` → VDB | `fields` | all loaded (particles: `["density"]`) | fields to write, one VDB grid each |
| | `log` | `false` | write log10 of the values |
| | `split` | `"auto"` | AMR: `"levels"`, `"blocks"`, or `"single"` (one file) |
| | `bands` | none | glass shells instead of fields: `[{"field", "mode": "contour" or "ridge", "level", "width"}]` |
| | `band_options` | `{}` | `smooth_sigma`, `ridge_kwargs` |
| | `half_float` | `false` | 16-bit floats, about 1/3 of the size |
| | `core_field` | first field | AMR levels: field whose peak is stored as the core (for the tracking camera) |
| | `grid` | none | write this named grid (made by `deposit` under `compute`) |
| | `background` | min - 1 | value outside the data: a number or `{field: number}` |
| `surface` → mesh `.h5` | `field` | `"density"` | field of the surface |
| | `threshold` | (needed) | isosurface value |
| | `ridge`, `ridge_options` | `false`, `{}` | a ridge surface instead of an isosurface |
| | `grid` | none | the surface of this named grid |
| | `attributes` | `{}` | per-vertex values from grid fields: `{name: field}` or `{name: {"field": f, "inward": cells}}` |
| | `flip_faces` | `false` | reverse the face winding |
| `particles` → points `.h5` | `fields` | all loaded | values stored on each point |
| | `where` | all | only particles where this boolean field is true |
| | `origin` | none | subtract this point from positions (`[x, y, z]` or `"context:key"`) |
| `surface`, `particles` | `file` | the layer name | layers with the same `file` share `<file>/<file>_NNNN.h5`, one object per layer |
| particles in any layer | `res` | `256` | grid cells per side for the SPH deposit |
| | `intensive` | `true` | kernel-weighted average (fractions, temperature) or per-volume deposit (mass) |
| | `kernel_scale` | `1.0` | widen every particle's kernel |
| | `box` | all particles | only a region: `{"center": [x, y, z], "size": L}` in code units |

Built-in op: `deposit` (below).

Ops and derived fields tied to one code or material are example plugins in `Backend/plugin/`,
named under `"plugins"` by file name: `"aneos_phase"` (op `phase_fields`: ANEOS temperature, phase,
melt and vapour fractions; Planet Impact) and `"swift_chimes_species"` (derived `species_fraction`:
SWIFT/CHIMES ion fractions; Strömgren). They show how to define your own arrays
([Plugins](Plugins.md)).

### Several objects per frame

One frame can hold any number of objects (a gas volume, a surface and particles, say), each a
built-in layer that names what it is made from. Your plugin only calculates: an op returns
`{name: array}` (new particle fields), and the built-in `deposit` op puts particle fields onto a
**named grid** that layers share:

| `deposit` option | Default | Meaning |
|---|---|---|
| `grid` | `"grid"` | grid name; layers use it with `"grid"` |
| `field`, `as` | `"density"`, same | particle field (or list) and its name(s) on the grid |
| `intensive` | `true` | kernel-weighted average, or per-volume deposit (`false`, for mass) |
| `res`, `box` | `256`, all | cells per side and region; set by the first deposit into a grid |
| `kernel_scale` | `1.0` | widen every kernel |
| `where` | all | only particles where this boolean field is true |
| `blur` | `0` | Gaussian blur, in cells |
| `scale` | `1` | multiply the values (number or `"context:key"`, e.g. a unit factor) |

```json
"compute": [
  {"op": "impact_fields"},
  {"op": "deposit", "grid": "gas", "field": "m_vap", "as": "vapour", "intensive": false, "res": 384,
   "box": {"center": "context:impact_center", "size": 110.0}}
],
"layers": [
  {"type": "volume", "name": "Impact_gas", "grid": "gas", "fields": ["vapour"]},
  {"type": "particles", "name": "Impact_debris", "where": "debris", "fields": ["T_K", "vel"]}
]
```

`ops` run before setup (setup can use their fields); `compute` runs after it, so its options can read
`"context:key"`. Planet Impact is the full example ([Plugins](Plugins.md#a-full-example-planet-impact)).

### Notes

**Frames.** `start` and `end` are positions in the sorted snapshot list (not snapshot numbers); `end` is
included. Files are sorted by the number at the end of their name. A missing number counts as a gap, and
gaps of up to `max_gap` snapshots are filled by interpolating their neighbours when `interpolate` is
true. Layers that can't be interpolated (particles) leave gaps empty.

**Space.** One rule for all layers, so a volume and a mesh of the same run line up:

| Rule | World position |
|---|---|
| `{"scale": s}` | code position x s (the domain centre stays where it is) |
| `{"center": true}` | the box is moved so its centre is at the origin |
| `{"fit": L}` | scaled so the longest side of the box is L |
| `{"center": true, "fit": 1}` | centred, in [-0.5, 0.5]: cameras and fades no longer depend on units |

**Output.** `workers: N` exports N snapshots at once, one process each (memory grows with N).
`resume: true` skips frames an earlier run already wrote (listed in `sequence.json`, every file still
there), so a killed job can carry on.

## Check before you run

```bash
astrocanvas check pipeline.json
```

lists every problem at once (unknown keys with the known ones beside them, missing options, an empty
input folder, a plugin name that does not exist) before anything heavy starts. `run` does the same check
first and stops on a problem.

## Command line

```bash
astrocanvas run pipeline.json --start 0 --end 4         # a few frames
astrocanvas run pipeline.json --workers 4 --resume      # 4 processes, skip finished frames
astrocanvas run pipeline.json --set layers.0.res=128    # override any setting (dotted key = JSON value)
astrocanvas run pipeline.json --set compute.1.box.size=80   # list entries by position (layers, compute, ops, setup)
astrocanvas run pipeline.json --set output.dir=Output_test --quiet
astrocanvas plugins [pipeline.json]                     # every plugin, its options and defaults
```

## What gets written

```text
Output/
  sequence.json                         frames, layers, value ranges, the whole pipeline, versions
  <name>/<name>_NNNN.vdb (+ .vdb.json)  a volume layer (AMR levels: <name>_level_<L>/...)
  <name>/<name>_NNNN.h5                 a surface or particles layer (or <file>/<file>_NNNN.h5, shared)
```

`sequence.json` (version 2) is rewritten after every finished frame with `"complete": false` until the
end, so Blender (or `run.sh`) can render a frame as soon as it is listed. It holds:

| Key | Meaning |
|---|---|
| `frames` | one entry per frame: snapshot number, time, files, interpolated or not, and `facts` per layer (value `ranges`, the AMR `core`, ...) |
| `layers` | name, type and kind of every layer |
| `streams` | one entry per file sequence: the numbered file pattern, frame range and `format` (`vdb` or `h5`) |
| `field_ranges` | global value range of every written field per layer (`field` / `field_range` when there is only one) |
| `export` | `"function": "astrocanvas.run"` and `arguments`: the whole pipeline as it ran, paths relative to the output folder |
| `versions` | astrocanvas version and commit, Python, numpy, scipy, yt, h5py, scikit-image, numba, openvdb |
| `context` | what the setup plugins found (e.g. the box centre) |

Every `.vdb.json` sidecar still records each grid's name, value range, `log`, units, box and the extra
values Blender needs. Version 1 manifests (from before `pipeline.json`) are still read.

## Next

- [Plugins](Plugins.md): the built-in loaders, ops and layers, and how to add your own.
- [Pipeline internals](Internals.md): what `astrocanvas run` does step by step.
- Details per data type: [volume (AMR) data](Volume_Data.md), [particle (SPH) data](Particle_Data.md),
  [planetary material states](Planetary_EoS.md), [HDF5 files](Save_and_load.md).
