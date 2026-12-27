# Plugins

Every stage of `pipeline.json` is a **plugin** picked by name: the `type` of `loading`, each `op` in
`calculation`, each `type` in `export.objects`. AstroCanvas ships a few built-in ones; your own go in a small
Python file listed under `"plugins"`, and are then used by name exactly like the built-in ones.

```bash
astrocanvas plugins                  # every built-in plugin, with its options and defaults
astrocanvas plugins pipeline.json    # the same, plus the plugins of that pipeline's files
```

There are four kinds, applied in this order to every snapshot:

```text
file ──loader──► data ──calculation steps (ops)──► fields and named grids ──export objects──► files
a step with "once": true runs on the first snapshot only ──► context (read as "context:key" later)
```

A plugin only needs to **calculate**: an op returns `{name: array}`, and pipeline.json then says
which object is written from which field or grid. Export objects only write; each writes its own
file per frame.

## Built-in plugins

| Kind | Name | Does |
|---|---|---|
| loader | `volume` | yt AMR or uniform-grid snapshot -> `FieldHierarchy`. Options: `fields`, `vtype`, `layout` (`"levels"`, `"blocks"`, `"auto"`), `levels`, `yt` (extra `yt.load` arguments) |
| loader | `particles` | yt SPH snapshot -> `SPHParticleData`. Options: `ptype`, `fields`, `derived` (list of derived plugins), `yt` |
| op | `smoothing_length` | a smoothing length for particles that have none (dark matter), from their nearest `neighbours`; new field `as` |
| op | `deposit` | particle `field` (or a list) onto the named `grid`, as `as`, with the kernel sizes from the field `smoothing_length`: `intensive` (an average, weighted by the fields `mass` and `density`), `res`, `box`, `kernel_scale`, `where` (a boolean particle field), `blur` (cells), `scale` (number or `"context:key"`). The first deposit into a grid sets its `res` and `box`; later ones add fields on the same cells. The only way particles reach a grid |
| op | `filter_particles` | a named set of particles for a `particles` object: only those `where` a boolean field is true, shifted by `origin`, inside `box`; result `as`. The loaded particles stay as they are |
| op | `flow_coordinates` | the way from each particle back to its place at two reference snapshots (`period`), so that a texture can move with the matter; fields `flow_ax` ... `flow_b` |
| op | `ridges` | ridge detection on `grid` fields: adds `f_ridge` (fraction of the nearest ridge's height) and, with `surface`, `f_ridge_surface` (isosurface at 0 = ridge surface) |
| op | `bands` | glass-shell band fields of a `grid`: `bands` [{`field`, `mode`, `level`, `width`}], `smooth`, `both_modes`, `as`; `"ridge"` bands use `f_ridge` |
| op | `isosurface` | triangle mesh where a `grid` `field` equals `threshold` (marching cubes, normals outward); `attributes` samples grid fields onto the vertices (`{"logT": {"field": "logT", "inward": 1.5}}`); result `as` for a `surface` object |
| op | `field_lines` | magnetic field lines traced on the loaded `levels` grids using `magnetic_field`, `velocity` (for `track`) and `density`, `n_lines` over all scales; result `as` for a `lines` object |
| object | `volume` | a named `grid` (or the loaded grids) written as `<name>/<name>_NNNN.vdb` with `fields`, `log`, `background`, `half_float`. AMR: `split` = `"single"` (one file) or `"levels"` (one file per level) |
| object | `surface` | the mesh of an `isosurface` step, in world units, written as `<name>/<name>_NNNN.h5` |
| object | `particles` | particle positions (world units) and `fields` of the loaded particles, or of a `filter_particles` set (`particles`), written as `<name>/<name>_NNNN.h5` |
| object | `lines` | the lines of a `field_lines` step, written as `<name>/<name>_NNNN.h5` (`astrocanvas/backend/export/lines.py`) |

The full option tables are in [pipeline.json](pipeline_json.md#exportobjects-the-full-object-settings).

Run `astrocanvas plugins` for every option and its default.

## Example plugins (`astrocanvas/backend/plugin/`)

The built-in plugins work for any simulation. Code tied to one simulation code or material is kept
out of them, in `astrocanvas/backend/plugin/`, as ordinary plugin files written the same way as your own. A
pipeline.json names one by file name, without a path:

| File | Kind | Name | Does | Used by |
|---|---|---|---|---|
| `swift_chimes_species.py` | derived | `species_fraction` | SWIFT/CHIMES ion fractions (`NI_fraction`, `NII_fraction`, ...) of one `element` | Strömgren |
| `aneos_phase.py` | op | `phase_fields` | ANEOS temperature, phase state, melt and vapour fractions of planetary SPH particles ([Planetary material states](Planetary_EoS.md)) | Planet Impact |

```json
"plugins": ["swift_chimes_species"],
"loading": {"type": "particles", "derived": [{"type": "species_fraction", "element": "N"}]}
```

They are the two ways to define your own arrays:

- **Derived field** (`swift_chimes_species.py`): a function `f(ds, options)` that returns
  `{"name": getter}`, where `getter(data)` reads the yt data and returns one numpy array. The loader
  reads every named field through it, for every snapshot.
- **Op** (`aneos_phase.py`): a function `f(particles, options, context)` that returns
  `{"name": array}`, one value per particle. Here the arrays come from an external table
  (downloaded once); later steps, `deposit` and export objects use them by name.

Your plugin can use the standard calculations in `astrocanvas/backend/calculate/` (for example
`from astrocanvas.backend.calculate.field_ops import detect_ridges` or `sph_to_grid`), the same
code the built-in steps call.

To write your own, copy one into your example folder, change the calculation and list the file
(a path relative to pipeline.json) under `"plugins"`.

## Writing your own

A plugin file registers functions or classes by name. List it in `"plugins"` and use the names:

```python
# my_steps.py
import numpy as np
from astrocanvas import register

@register("op", "temperature")
def temperature(data, options, context):
    """T = factor x internal energy (a new particle field)."""
    src = options["input"]["field"]
    return {options["output"]["field"]: options["settings"]["factor"] * np.asarray(data.fields[src])}
temperature.options = {
    "input": {"field": "InternalEnergies"},
    "settings": {"factor": 1.0},
    "output": {"field": "T"},
}     # defaults per group; also the list of allowed keys
```

```json
{
  "plugins": ["my_steps.py"],
  "loading": {"type": "particles", "fields": ["particle_mass", "smoothing_length", "density", "InternalEnergies"]},
  "calculation": [{"op": "temperature", "settings": {"factor": 72.0}},
                  {"op": "deposit",
                   "input": {"field": "T", "smoothing_length": "smoothing_length",
                             "mass": "particle_mass", "density": "density"}}],
  "export": {"blender": {"enabled": true, "dir": "Output"},
             "objects": [{"type": "volume", "grid": "grid", "fields": ["T"], "log": true}]}
}
```

| Kind | Signature | Returns |
|---|---|---|
| `loader` | `f(path, options, cfg, context)` | the data of one snapshot (with `.time` if known) |
| `derived` | `f(ds, options)` (called once, on the first snapshot) | `{field name: getter}` added to the particle loader |
| `op` | `f(data, options, context)` | `{name: array}`: new particle fields, or `{"grid/field": array}` for a field of a named grid (`data.grids`); or the changed data. Run with `"once": true`, the dict goes into `context` instead (e.g. `{"impact_center": [x, y, z]}`) |
| `object` | a class with `options`, `kind`, `interpolable`, `prepare(data, o, cfg, context)` and `write(obj, name, frame, o, cfg, context)` | `write` returns `{"files": [...], "facts": {...}}` |

An object's `prepare` runs in the load phase (it picks the grid or particles to write, so interpolation
happens on them); `write` writes one file for one frame. An optional `validate(o, cfg)` returns a list of problems for
`check`. Options that a plugin does not declare are reported as mistakes. A setting given as
`"context:key"` (for example a box centre) is read from what a `"once"` step returned.

## Rules worth knowing

- **Options are declared.** The `options` dict on a function or class lists every allowed key with
  its default. A key in `pipeline.json` that the plugin does not declare is reported by
  `astrocanvas check` as a mistake, with the known keys beside it.
- **Interpolation.** An object with `interpolable = False` (particles, or anything that is not a grid)
  switches gap filling off for the whole run, so missing snapshots stay missing.
- **Parallel runs.** With `export.workers > 1` each snapshot runs in its own process, so a plugin must
  not keep state between frames except what a `"once"` step put in `context`.
- **Skipped snapshots.** A viewer-only run with `export.viewer.every` above 1 computes only the snapshots the page
  shows. A step that must see all of them in order says so with
  `my_step.needs_every_snapshot = lambda options: True`.
- **Names.** Registering a name that already exists replaces it, so a plugin file can override a built-in.

## A full example: Planet Impact

`Example/Planet_Impact/planet_impact.py` only calculates; its `pipeline.json` says what is written.
Each frame has three objects: a gas volume, the planet surface and debris particles.

**A `"once"` step** picks one fixed box for the whole animation, centred on the target body at the first
snapshot, and stores it (plus the density unit and `surface_density`) in the context:

```python
@register("op", "impact_center")
def impact_center(first, options, context):
    solid = first["phase_state"] == 0
    center = np.average(first.coordinates[solid], axis=0, weights=first[options["input"]["mass"]][solid])
    ...
    return {"impact_center": center.tolist(), "density_unit_cgs": rho_cgs,
            "surface_density": float(options["settings"]["surface_density"])}
impact_center.options = {"input": {"mass": "particle_mass"}, "settings": {"surface_density": 1.0}, "output": {}}
```

It is listed with `"once": true` after `phase_fields`, so the `phase_state` field from the `phase_fields` op (`astrocanvas/backend/plugin/aneos_phase.py`) is already there.

**Ops that return arrays.** `impact_fields` splits every particle's mass into condensed and vapour
mass and adds the fields the grids and the debris need; `gas_temperature` and `debris` work on the
grids made by `deposit`:

```python
@register("op", "impact_fields")
def impact_fields(p, o, context):
    m, fv = p[o["input"]["mass"]], p["vapour_fraction"]
    return {"m_cond": m * (1 - fv), "m_vap": m * fv, "logT": ..., "spray": ..., "T_K": ..., ...}

@register("op", "debris")
def debris(p, o, context):
    g = p.grids["planet"]                          # made by "deposit" (see below)
    local = ...                                    # condensed density at each particle
    threshold = float(from_context(o["settings"]["threshold"], context))
    return {"debris": (local < threshold) & (p["fv"] < 0.9)}
```

**pipeline.json** runs them in one `calculation` list (after `impact_center`, so `"context:..."` values
exist), builds the grids with `deposit`, and declares each object under `export.objects` (shortened):

```json
{
  "plugins": ["aneos_phase", "planet_impact.py"],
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
     "input": {"field": ["logT", "melt", "fv"], "smoothing_length": "smoothing_length", "mass": "particle_mass", "density": "density"},
     "output": {"grid": "planet", "field": ["logT", "melt", "vapour_fraction"]}},
    {"op": "deposit",
     "input": {"field": "m_vap", "smoothing_length": "smoothing_length"},
     "settings": {"kernel_scale": 2.5, ...}, "output": {"grid": "gas", "field": "vapour"}},
    {"op": "deposit",
     "input": {"field": "m_cond", "where": "spray", ...}, "output": {"grid": "gas", "field": "spray"}},
    {"op": "deposit",
     "input": {"field": "logT", "smoothing_length": "smoothing_length", "mass": "particle_mass", "density": "density"},
     "settings": {"blur": 2.0}, "output": {"grid": "gas"}},
    {"op": "gas_temperature"},
    {"op": "debris", "settings": {"threshold": "context:surface_density"}},
    {"op": "filter_particles", "input": {"where": "debris"}, "settings": {"origin": "context:impact_center"},
     "output": {"particles": "debris"}},
    {"op": "isosurface",
     "input": {"grid": "planet", "field": "condensed",
               "attributes": {"logT": {"field": "logT", "inward": 1.5}, "melt": "melt", "vapour_fraction": "vapour_fraction"}},
     "settings": {"threshold": "context:surface_density"}}
  ],
  "export": {"blender": {"enabled": true, "dir": "Output"}, "objects": [
    {"type": "volume", "name": "Impact_gas", "grid": "gas", "fields": ["vapour", "spray", "logT"],
     "background": {"vapour": 0.0, "spray": 0.0, "logT": 3.0}},
    {"type": "surface", "name": "Impact_surface"},
    {"type": "particles", "name": "Impact_debris", "particles": "debris",
     "fields": ["T_K", "vel", "kernel", "melt", "fluidity", "pid"]}
  ]}
}
```

Output per frame, one file per object: `Impact_gas/Impact_gas_NNNN.vdb`,
`Impact_surface/Impact_surface_NNNN.h5` and `Impact_debris/Impact_debris_NNNN.h5`. Blender reads them through `blender.json` objects (`volume` and
`mesh_sequence`) with no extra Blender code.
