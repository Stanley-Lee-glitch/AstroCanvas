# Pipeline internals

*How `astrocanvas run pipeline.json` works inside: `astrocanvas/cli.py`, `registry.py`, `settings.py` and `pipeline.py` in `astrocanvas/backend/`, the built-in
plugins (`astrocanvas/backend/load/loaders.py`, `astrocanvas/backend/calculate/steps.py`, `astrocanvas/backend/export/objects.py`) and
`astrocanvas/backend/snapshot_loop.py`.*

## From the command to the loop

```text
astrocanvas run pipeline.json --set calculation.3.settings.res=128
  cli.py            parse arguments, turn --set into an overrides dict
  pipeline.run      load_config -> check -> "once" steps -> export_sequence -> finish sequence.json
  snapshot_loop.export_sequence
                    for every snapshot: load_frame (loading, calculation steps, object.prepare)
                                        [interpolate gaps]
                                        write_frame (object.write, one file each) -> sequence.json updated
```

## `cli.py`

| Command | Calls |
|---|---|
| `astrocanvas run pipeline.json [--start N] [--end M] [--workers K] [--resume] [--set KEY=VALUE ...] [--quiet]` | `pipeline.run(path, **overrides)` |
| `astrocanvas check pipeline.json` | `pipeline.check(path)`, prints every problem (settings and required Python packages) |
| `astrocanvas plugins [pipeline.json]` | `pipeline.available()` and each plugin's `options` |
| `astrocanvas fields <snapshot>` | lists what is in a snapshot: its fields, AMR levels or particle types |

`--set a.b=value` reads the value as JSON when it parses (numbers, `true`, lists), else as a string.
`--set calculation.N.settings.key=value` or `--set export.objects.N.key=value` edits a copy of that list, because
lists can't be merged by key.
Without a pip install, `python <clone>/cli.py run pipeline.json` does the same.

## The plugin registry (`astrocanvas/backend/registry.py`)

| Function | Does |
|---|---|
| `register(kind, name=None)` | decorator: adds a function or class to the registry under `kind` (`loader`, `derived`, `op`, `object`) |
| `get_plugin(kind, name)` | looks it up; an unknown name raises with the list of available ones |
| `available(kind=None)` | the registered names, per kind |

The built-in plugins register themselves when `pipeline.py` imports their three modules, one per stage:
loaders in `load/loaders.py`, calculation steps in `calculate/steps.py`, export objects in `export/objects.py`.

## Settings (`astrocanvas/backend/settings.py`)

`load_config(config, overrides=None)` takes a path or a dict and returns complete settings:

1. merges the file over `DEFAULTS` (and `overrides` over that), key by key;
2. ignores keys starting with `_` (comments);
3. makes every path absolute, relative to the folder of `pipeline.json` (stored as `cfg["_base"]`);
4. sets `snapshot.name`, if missing, to the folder that holds the output folder (the example folder);
5. imports the files listed in `plugins` (`load_plugin_file`), which register their plugins as they are imported.

`check(config, raise_on_error=False)` collects every problem at once: unknown sections and keys, unknown
plugin names, options a plugin does not declare (with the known ones beside them), missing required
options, a step's or object's own `validate(o, cfg)` results (including steps naming unloaded fields), a step or object that needs a grid on
particle data but has no `grid`, and an input folder with no matching snapshots.
`run` calls it first and stops on any problem.

## Running (`astrocanvas/backend/pipeline.py`)

### One frame

| Function | Does |
|---|---|
| `load_frame(cfg, context, path)` | loader → every calculation step not marked `"once"` (`run_steps`; an op's `{name: array}` result is stored by `add_results`) → each object's `prepare`; returns a `Frame` (a dict of prepared data per object, with `.time`) |
| `write_frame(cfg, context, frame, frame_num, interpolated)` | each object's `write` (one file each); returns `{"files": [...], "facts": {object: {...}}}` for `sequence.json` |

The calculation runs in the load phase, and interpolation between two snapshots works on prepared
frames: for particles, the deposited grid is interpolated, not the particles. Meshes, particles and
lines can't be interpolated, so a pipeline with such an object leaves missing snapshots missing.

### `run(config, **overrides)`

1. `load_config` and `check`.
2. If a calculation step has `"once": true` (`run_once_steps`): load the first snapshot and run the steps
   in order up to the last `"once"` step; each `"once"` step's dict goes into `context`.
3. Decide whether gaps can be interpolated (only if every object is `interpolable`).
4. Hand `load_frame` and `write_frame` to `snapshot_loop.export_sequence`, together with the static part of
   the manifest: the objects, the context, and the whole pipeline with paths relative to the output folder.
5. Compute the global value range of every written field and finish `sequence.json`.

## The built-in plugins

Each stage has one module: `astrocanvas/backend/load/loaders.py` (loaders, the only code that calls `yt.load`),
`astrocanvas/backend/calculate/steps.py` (calculation steps: they make arrays and store them on the data) and
`astrocanvas/backend/export/objects.py` (export objects: they only pick what a step made, move it into world space
and write it).

| Plugin | Function / class | Notes |
|---|---|---|
| loader `volume` | `load_volume_snapshot` | `yt.load` then `volume_data.load_volume` ([Volume data](Volume_Data.md)) |
| loader `particles` | `load_particle_snapshot` | `yt.load` then `particle_data.load_particles`, with yt's standard particle field names, so any yt SPH frontend works ([Particle data](Particle_Data.md)) |
| op `smoothing_length` | `smoothing_length` | `field_ops.neighbour_smoothing_length` |
| op `deposit` | `deposit` | `crop_particles` + `sph_to_grid` onto `data.grids[grid]` |
| op `filter_particles` | `filter_particles` | mask, shift and `crop_particles`; stored in `data.particle_sets[as]` |
| op `ridges` | `ridges` | `field_ops.ridge_relative_field`; with `surface`, `detect_ridges` + `poisson_chi` |
| op `bands` | `bands` | band fields; stores the band list on the grid |
| op `flow_coordinates` | `flow_coordinates` | `flow_references` picks the two snapshots; `_sorted_positions` reads them (the last three are kept) and matches particles by id |
| op `isosurface` | `isosurface` | `field_ops.grid_to_surface` (faces outward); AMR levels merged (`merge_surfaces`, `drop_faces_inside`); `attributes` sampled at the vertices; stored in `data.surfaces[as]` with the grid's box |
| op `field_lines` | `field_lines` | `calculate.field_lines`: `UnifiedLineTracker` (kept in the run's context, one `step` per snapshot) or `trace_unified`; samples the loaded `levels` grids via `LevelField` using the configured `magnetic_field`, `velocity` and `density` fields |
| object `volume` | `VolumeObject` | `export.vdb.write_volume`; a `bands` grid is written as glass bands; the sidecar gets `extra.distribution` (`calculate.distribution.value_distribution`) |
| object `surface` | `SurfaceObject` | an `isosurface` mesh in world units (`export.space`), writes `.h5` |
| object `particles` | `ParticlesObject` | positions in world units (`export.space`) and fields, writes `.h5` |
| object `lines` | `LinesObject` | `export.lines.write_lines`; facts = line counts and tracking accuracy per set |

## `astrocanvas/backend/plugin/` (example plugins, named in `"plugins"`)

| Plugin | File / function | Notes |
|---|---|---|
| derived `species_fraction` | `swift_chimes_species.species_fraction` | ion fraction getters (`generate_species_fraction_fields`) |
| op `phase_fields` | `aneos_phase.phase_fields` | `add_phase_fields` ([Planetary material states](Planetary_EoS.md)) |

`load_config` resolves a `"plugins"` entry that is a bare name (no path) and is not a file next to
pipeline.json to `astrocanvas/backend/plugin/<name>.py`.

`crop_particles(p, box, smoothing_length, kernel_scale, mask)` (in `calculate/field_ops.py`) is public: plugins use it to cut a region before
depositing.

## `astrocanvas/backend/snapshot_loop.py`

`export_sequence` is the loop every run goes through: it sorts the snapshots, runs frames in parallel
when `workers > 1`, fills gaps, skips finished frames with `resume`, and rewrites `sequence.json` after
every frame. Its arguments, the gap rules and the `sequence.json` and `.vdb.json` formats are in
[Architecture](../Architecture.md#the-export-loop-export_sequence).

## Without a pipeline

The building blocks stay public for scripts and notebooks:

```python
from astrocanvas.backend.snapshot_loop import export_sequence
from astrocanvas.backend.load.volume_data import load_volume
from astrocanvas.backend.export.vdb import write_volume
import yt

def load_fn(path):
    return load_volume(yt.load(path), fields=["density"], layout="levels")

def write_fn(hierarchy, frame, interpolated):
    sidecars = write_volume(hierarchy, "Out/Cloud", frame=frame, fields="density", log=True,
                            space={"scale": 100})
    return {"files": [p[:-5] for p in sidecars]}

export_sequence("Data", "Out", load_fn, write_fn, interp_field="density", workers=1)
```

`write_volume(data, stream, frame=None, fields=None, log=False, space=None, split=None,
half_float=False, npz=False, vdb_file=True, object_name=None, extra=None, background=None, units=None, core_field=None)`
writes a `GridBlock` or a `FieldHierarchy` and returns the sidecar paths
(details: [Volume data](Volume_Data.md)).
