# Pipeline: one settings file for the whole backend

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
input  -> load -> ops -> layers -> files in output/  (+ output/sequence.json)
          ^ loader  ^ op    ^ layer
setup: runs once, on the first snapshot, before the loop (e.g. pick a fixed box)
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
| `layers` | one entry per output object: a layer plugin and its options | `[{"type": "volume", "log": true}]` |
| `space` | code units -> world units | `{"scale": 100}` |
| `output` | where and how | `{"dir": "Output", "workers": 4, "resume": true}` |
| `plugins` | your own plugin files (paths relative to `pipeline.json`) | `["planet_impact.py"]` |

Paths are relative to the folder of `pipeline.json`. Everything that is not given has a default. Keys that
start with `_` (`"_comment"`, `"_res"`, ...) are notes and are ignored.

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
astrocanvas run pipeline.json --set output.dir=Output_test --quiet
astrocanvas plugins [pipeline.json]                     # every plugin, its options and defaults
```

## Built-in plugins

| Kind | Name | Does |
|---|---|---|
| loader | `volume` | yt AMR or uniform-grid snapshot -> `FieldHierarchy`. Options: `fields`, `vtype`, `layout` (`"levels"`, `"blocks"`, `"auto"`), `levels`, `yt` (extra `yt.load` arguments) |
| loader | `particles` | yt SPH snapshot -> `SPHParticleData`. Options: `ptype`, `fields`, `derived` (list of derived plugins), `yt` |
| derived | `species_fraction` | SWIFT/CHIMES ion fractions (`NI_fraction`, `NII_fraction`, ...) of one `element` |
| op | `phase_fields` | ANEOS temperature, phase state, melt and vapour fractions of planetary SPH particles ([Planetary material states](Backend/Planetary_EoS.md)) |
| layer | `volume` | grids, or particles deposited on a grid (`res`, `intensive`, `kernel_scale`, `box`), written as VDB with `fields` and `log`, or as glass `bands`. AMR data: `split` = `"levels"` (one seamless grid per level), `"blocks"`, or `"single"` |
| layer | `surface` | isosurface of `field` at `threshold`, or a ridge surface (`ridge: true`), written as a mesh sequence `<name>/<name>_NNNN.h5` |
| layer | `particles` | particle positions (world units) and `fields`, written as `<name>/<name>_NNNN.h5` |

Run `astrocanvas plugins` for every option and its default.

## What gets written

```text
Output/
  sequence.json                         frames, layers, value ranges, the whole pipeline, versions
  <name>/<name>_NNNN.vdb (+ .vdb.json)  a volume layer (AMR levels: <name>_level_<L>/...)
  <name>/<name>_NNNN.h5                 a surface or particles layer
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

## Your own plugin

A plugin file registers functions or classes by name. List it in `"plugins"` and use the names:

```python
# my_steps.py
import numpy as np
from astrocanvas.backend import register

@register("op", "temperature")
def temperature(data, options, context):
    """T = factor x internal energy (a new particle field)."""
    data.fields.data["T"] = options["factor"] * np.asarray(data.fields["InternalEnergies"])
    return data
temperature.options = {"factor": 1.0}     # defaults; also the list of allowed keys
```

```json
{
  "plugins": ["my_steps.py"],
  "load": {"type": "particles", "fields": ["InternalEnergies"]},
  "ops": [{"op": "temperature", "factor": 72.0}],
  "layers": [{"type": "volume", "fields": ["T"], "log": true}]
}
```

| Kind | Signature | Returns |
|---|---|---|
| `loader` | `f(path, options, cfg, context)` | the data of one snapshot (with `.time` if known) |
| `derived` | `f(ds, options)` (called once, on the first snapshot) | `{field name: getter}` added to the particle loader |
| `op` | `f(data, options, context)` | the changed data |
| `setup` | `f(data, options, cfg)` (once, on the first snapshot, after the ops) | a dict merged into `context` (e.g. `{"impact_center": [x, y, z]}`) |
| `layer` | a class with `options`, `kind`, `interpolable`, `prepare(data, o, cfg, context)` and `write(obj, name, frame, o, cfg, context)` | `write` returns `{"files": [...], "facts": {...}}` |

A layer's `prepare` runs in the load phase (heavy work, such as an SPH deposit, so interpolation happens on
its result); `write` writes one frame. An optional `validate(o, cfg)` returns a list of problems for
`check`. Options that a plugin does not declare are reported as mistakes. A setting given as
`"context:key"` (for example a box centre) is read from what a setup plugin returned.
`Example/Planet_Impact/planet_impact.py` is a complete example: a setup plugin that fixes the box on the
target body, and a layer that writes a gas VDB, a surface mesh and debris particles per frame.

## Without a pipeline

The building blocks stay public for scripts and notebooks:

```python
from astrocanvas.backend import export_sequence, load_volume, write_volume
import yt

def load_fn(path):
    return load_volume(yt.load(path), fields=["density"], layout="levels")

def write_fn(hierarchy, frame, interpolated):
    sidecars = write_volume(hierarchy, "Out/Cloud", frame=frame, fields="density", log=True,
                            space={"scale": 100})
    return {"files": [p[:-5] for p in sidecars]}

export_sequence("Data", "Out", load_fn, write_fn, interp_field="density", workers=1)
```

`write_volume(data, stream, frame=None, fields=None, log=False, space=None, split="auto", bands=None,
band_options=None, half_float=False, object_name=None, extra=None, units=None, core_field=None)`
writes a `GridBlock` or a `FieldHierarchy` and returns the sidecar paths
(details: [Volume data](Backend/Volume_Data.md)).
