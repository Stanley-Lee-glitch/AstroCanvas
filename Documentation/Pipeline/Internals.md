# Pipeline internals

*How `astrocanvas run pipeline.json` works inside: `cli.py`, `backend/pipeline.py`,
`backend/steps.py` and `backend/snapshot_loop.py`.*

## From the command to the loop

```text
astrocanvas run pipeline.json --set layers.0.res=128
  cli.py            parse arguments, turn --set into an overrides dict
  pipeline.run      load_config -> check -> setup plugins -> export_sequence -> finish sequence.json
  snapshot_loop.export_sequence
                    for every snapshot: load_frame (load, ops, layer.prepare)
                                        [interpolate gaps]
                                        write_frame (layer.write) -> sequence.json updated
```

## `cli.py`

| Command | Calls |
|---|---|
| `astrocanvas run pipeline.json [--start N] [--end M] [--workers K] [--resume] [--set KEY=VALUE ...] [--quiet]` | `pipeline.run(path, **overrides)` |
| `astrocanvas check pipeline.json` | `pipeline.check(path)`, prints every problem |
| `astrocanvas plugins [pipeline.json]` | `pipeline.available()` and each plugin's `options` |

`--set a.b=value` reads the value as JSON when it parses (numbers, `true`, lists), else as a string.
`--set layers.N.key=value` edits a copy of the layer list, because lists can't be merged by key.
Without a pip install, `python <clone>/cli.py run pipeline.json` does the same.

## `backend/pipeline.py`

### The plugin registry

| Function | Does |
|---|---|
| `register(kind, name=None)` | decorator: adds a function or class to the registry under `kind` (`loader`, `derived`, `op`, `setup`, `layer`) |
| `get_plugin(kind, name)` | looks it up; an unknown name raises with the list of available ones |
| `available(kind=None)` | the registered names, per kind |
| `load_plugin_file(path)` | imports a plugin file, which registers its plugins as it is imported |

The built-in plugins register themselves when `backend/steps.py` is imported.

### Settings

`load_config(config, overrides=None)` takes a path or a dict and returns complete settings:

1. merges the file over `DEFAULTS` (and `overrides` over that), key by key;
2. ignores keys starting with `_` (comments);
3. makes every path absolute, relative to the folder of `pipeline.json` (stored as `cfg["_base"]`);
4. sets `name`, if missing, to the folder that holds the output folder (the example folder);
5. imports the files listed in `plugins`.

`check(config, raise_on_error=False)` collects every problem at once: unknown top-level keys, unknown
plugin names, options a plugin does not declare (with the known ones beside them), missing required
options, a layer's own `validate(o, cfg)` results, and an input folder with no matching snapshots.
`run` calls it first and stops on any problem.

### One frame

| Function | Does |
|---|---|
| `load_frame(cfg, context, path)` | loader → every op in `ops`, then `compute` (`run_ops`; an op's `{name: array}` result is stored by `add_results`) → each layer's `prepare`; returns a `Frame` (a dict of prepared data per layer, with `.time`) |
| `write_frame(cfg, context, frame, frame_num, interpolated)` | each layer's `write`; returns `{"files": [...], "facts": {layer: {...}}}` for `sequence.json` |

Heavy work belongs in `prepare` (it runs in the load phase), because interpolation between two
snapshots works on prepared frames: for particles, the deposited grid is interpolated, not the
particles.

### `run(config, **overrides)`

1. `load_config` and `check`.
2. If there are `setup` plugins: load the first snapshot, apply `ops` (not `compute`), call each setup plugin, and
   merge what they return into `context`.
3. Decide whether gaps can be interpolated (only if every layer is `interpolable`).
4. Hand `load_frame` and `write_frame` to `snapshot_loop.export_sequence`, together with the static part of
   the manifest: the layers, the context, and the whole pipeline with paths relative to the output folder.
5. Compute the global value range of every written field and finish `sequence.json`.

## `backend/steps.py`

| Plugin | Function / class | Notes |
|---|---|---|
| loader `volume` | `load_volume_snapshot` | `yt.load` then `volume_data.load_volume` ([Volume data](Volume_Data.md)) |
| loader `particles` | `load_particle_snapshot` | `yt.load` then `particle_data.load_particles`, through yt's standard particle fields, so any yt SPH frontend works ([Particle data](Particle_Data.md)) |
| layer `volume` | `VolumeLayer` | particles: `crop_particles` + `sph_to_grid` in `prepare`; then `export.vdb.write_volume` |
| layer `surface` | `SurfaceLayer` | `grid_to_surface`, merges AMR blocks (`merge_surfaces`, `drop_faces_inside`), writes `.h5` |
| layer `particles` | `ParticlesLayer` | positions in world units (`space`) and fields, writes `.h5` |

## `backend/plugin/` (example plugins, named in `"plugins"`)

| Plugin | File / function | Notes |
|---|---|---|
| derived `species_fraction` | `swift_chimes_species.species_fraction` | ion fraction getters (`generate_species_fraction_fields`) |
| op `phase_fields` | `aneos_phase.phase_fields` | `add_phase_fields` ([Planetary material states](Planetary_EoS.md)) |

`load_config` resolves a `"plugins"` entry that is a bare name (no path) and is not a file next to
pipeline.json to `backend/plugin/<name>.py`.

`crop_particles(p, box, kernel_scale, context, mask)` is public: plugins use it to cut a region before
depositing.

## `backend/snapshot_loop.py`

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

`write_volume(data, stream, frame=None, fields=None, log=False, space=None, split="auto", bands=None,
band_options=None, half_float=False, object_name=None, extra=None, units=None, core_field=None)`
writes a `GridBlock` or a `FieldHierarchy` and returns the sidecar paths
(details: [Volume data](Volume_Data.md)).
