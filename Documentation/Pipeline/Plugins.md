# Plugins

Every stage of `pipeline.json` is a **plugin** picked by name: the `type` of `load`, each `op` in `ops`
and `compute`, each `type` in `setup` and `layers`. AstroCanvas ships a few built-in ones; your own go in a small
Python file listed under `"plugins"`, and are then used by name exactly like the built-in ones.

```bash
astrocanvas plugins                  # every built-in plugin, with its options and defaults
astrocanvas plugins pipeline.json    # the same, plus the plugins of that pipeline's files
```

There are five kinds, applied in this order to every snapshot:

```text
file ──loader──► data ──ops──► data ──compute ops──► fields and named grids ──layers──► files
setup: once, on the first snapshot, after "ops" ──► context (used by "compute" and the layers)
```

A plugin only needs to **calculate**: an op can return `{name: array}`, and pipeline.json then says
which object is written from which field or grid. One frame can hold several objects (a volume, a
surface and particles), each a built-in layer.

## Built-in plugins

| Kind | Name | Does |
|---|---|---|
| loader | `volume` | yt AMR or uniform-grid snapshot -> `FieldHierarchy`. Options: `fields`, `vtype`, `layout` (`"levels"`, `"blocks"`, `"auto"`), `levels`, `yt` (extra `yt.load` arguments) |
| loader | `particles` | yt SPH snapshot -> `SPHParticleData`. Options: `ptype`, `fields`, `derived` (list of derived plugins), `yt` |
| op | `deposit` | particle `field` (or a list) onto the named `grid`, as `as`: `intensive`, `res`, `box`, `kernel_scale`, `where` (a boolean particle field), `blur` (cells), `scale` (number or `"context:key"`). The first deposit into a grid sets its `res` and `box`; later ones add fields on the same cells |
| layer | `volume` | grids, or particles deposited on a grid (`res`, `intensive`, `kernel_scale`, `box`), or a named `grid` from `deposit`, written as VDB with `fields`, `log` and `background` (a number or `{field: number}`), or as glass `bands`. AMR data: `split` = `"levels"` (one seamless grid per level), `"blocks"`, or `"single"` |
| layer | `surface` | isosurface of `field` at `threshold` (of the data, or of a named `grid`), or a ridge surface (`ridge: true`). `attributes` samples grid fields onto the vertices (`{"logT": {"field": "logT", "inward": 1.5}}`), `flip_faces` reverses the winding. Written as `<name>/<name>_NNNN.h5` |
| layer | `particles` | particle positions (world units) and `fields`, only those `where` a boolean field is true, shifted by `origin`, written as `<name>/<name>_NNNN.h5` |

`surface` and `particles` also take `file`: several layers with the same `file` go into one
`<file>/<file>_NNNN.h5`, one object per layer name.

Run `astrocanvas plugins` for every option and its default.

## Example plugins (`Backend/plugin/`)

The built-in plugins work for any simulation. Code tied to one simulation code or material is kept
out of them, in `Backend/plugin/`, as ordinary plugin files written the same way as your own. A
pipeline.json names one by file name, without a path:

| File | Kind | Name | Does | Used by |
|---|---|---|---|---|
| `swift_chimes_species.py` | derived | `species_fraction` | SWIFT/CHIMES ion fractions (`NI_fraction`, `NII_fraction`, ...) of one `element` | Strömgren |
| `aneos_phase.py` | op | `phase_fields` | ANEOS temperature, phase state, melt and vapour fractions of planetary SPH particles ([Planetary material states](Planetary_EoS.md)) | Planet Impact |

```json
"plugins": ["swift_chimes_species"],
"load": {"type": "particles", "derived": [{"type": "species_fraction", "element": "N"}]}
```

They are the two ways to define your own arrays:

- **Derived field** (`swift_chimes_species.py`): a function `f(ds, options)` that returns
  `{"name": getter}`, where `getter(data)` reads the yt data and returns one numpy array. The loader
  reads every named field through it, for every snapshot.
- **Op** (`aneos_phase.py`): a function `f(particles, options, context)` that returns
  `{"name": array}`, one value per particle. Here the arrays come from an external table
  (downloaded once); later ops, `deposit` and layers use them by name.

Your plugin can use the standard calculations in `Backend/calculate/` (for example
`from astrocanvas.Backend.calculate.field_ops import detect_ridges` or `sph_to_grid`), the same
code the built-in steps call.

To write your own, copy one into your example folder, change the calculation and list the file
(a path relative to pipeline.json) under `"plugins"`.

## Writing your own

A plugin file registers functions or classes by name. List it in `"plugins"` and use the names:

```python
# my_steps.py
import numpy as np
from astrocanvas.backend import register

@register("op", "temperature")
def temperature(data, options, context):
    """T = factor x internal energy (a new particle field)."""
    return {"T": options["factor"] * np.asarray(data.fields["InternalEnergies"])}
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
| `op` | `f(data, options, context)` | `{name: array}`: new particle fields, or `{"grid/field": array}` for a field of a named grid (`data.grids`); or the changed data |
| `setup` | `f(data, options, cfg)` (once, on the first snapshot, after the ops) | a dict merged into `context` (e.g. `{"impact_center": [x, y, z]}`) |
| `layer` | a class with `options`, `kind`, `interpolable`, `prepare(data, o, cfg, context)` and `write(obj, name, frame, o, cfg, context)` | `write` returns `{"files": [...], "facts": {...}}` |

A layer's `prepare` runs in the load phase (heavy work, such as an SPH deposit, so interpolation happens on
its result); `write` writes one frame. An optional `validate(o, cfg)` returns a list of problems for
`check`. Options that a plugin does not declare are reported as mistakes. A setting given as
`"context:key"` (for example a box centre) is read from what a setup plugin returned.

## Rules worth knowing

- **Options are declared.** The `options` dict on a function or class lists every allowed key with
  its default. A key in `pipeline.json` that the plugin does not declare is reported by
  `astrocanvas check` as a mistake, with the known keys beside it.
- **Interpolation.** A layer with `interpolable = False` (particles, or anything that is not a grid)
  switches gap filling off for the whole run, so missing snapshots stay missing.
- **Parallel runs.** With `output.workers > 1` each snapshot runs in its own process, so a plugin must
  not keep state between frames except what a setup plugin put in `context`.
- **Names.** Registering a name that already exists replaces it, so a plugin file can override a built-in.

## A full example: Planet Impact

`Example/Planet_Impact/planet_impact.py` only calculates; its `pipeline.json` says what is written.
Each frame has three objects: a gas volume, the planet surface and debris particles.

**A setup plugin** picks one fixed box for the whole animation, centred on the target body at the first
snapshot, and stores it (plus the density unit) in the context:

```python
@register("setup", "impact_center")
def impact_center(first, options, cfg):
    solid = first["phase_state"] == 0
    center = np.average(first.coordinates[solid], axis=0, weights=first.masses[solid])
    ...
    return {"impact_center": center.tolist(), "density_unit_cgs": rho_cgs}
impact_center.options = {}
```

It runs after `ops`, so the `phase_state` field from the `phase_fields` op (`Backend/plugin/aneos_phase.py`) is already there.

**Ops that return arrays.** `impact_fields` splits every particle's mass into condensed and vapour
mass and adds the fields the grids and the debris need; `gas_temperature` and `debris` work on the
grids made by `deposit`:

```python
@register("op", "impact_fields")
def impact_fields(p, o, context):
    m, fv = p.masses, p["vapour_fraction"]
    return {"m_cond": m * (1 - fv), "m_vap": m * fv, "logT": ..., "spray": ..., "T_K": ..., ...}

@register("op", "debris")
def debris(p, o, context):
    g = p.grids["planet"]                          # made by "deposit" (see below)
    local = ...                                    # condensed density at each particle
    return {"debris": (local < o["threshold"]) & (p["fv"] < 0.9)}
```

**pipeline.json** runs them under `compute` (after setup, so `"context:..."` values exist), builds the
grids with `deposit`, and declares each object with a built-in layer (shortened):

```json
{
  "plugins": ["aneos_phase", "planet_impact.py"],
  "ops":   [{"op": "phase_fields", "eos_dir": "Data/EoS"}],
  "setup": [{"type": "impact_center"}],
  "compute": [
    {"op": "impact_fields"},
    {"op": "deposit", "grid": "planet", "field": "m_cond", "as": "condensed", "intensive": false,
     "res": 384, "box": {"center": "context:impact_center", "size": 110.0},
     "scale": "context:density_unit_cgs", "blur": 1.5},
    {"op": "deposit", "grid": "planet", "field": ["logT", "melt", "fv"], "as": ["logT", "melt", "vapour_fraction"]},
    {"op": "deposit", "grid": "gas", "field": "m_vap", "as": "vapour", "kernel_scale": 2.5, ...},
    {"op": "deposit", "grid": "gas", "field": "m_cond", "as": "spray", "where": "spray", ...},
    {"op": "deposit", "grid": "gas", "field": "logT", "blur": 2.0},
    {"op": "gas_temperature"},
    {"op": "debris", "threshold": 1.0}
  ],
  "layers": [
    {"type": "volume", "name": "Impact_gas", "grid": "gas", "fields": ["vapour", "spray", "logT"],
     "background": {"vapour": 0.0, "spray": 0.0, "logT": 3.0}},
    {"type": "surface", "name": "Impact_surface", "grid": "planet", "field": "condensed", "threshold": 1.0,
     "attributes": {"logT": {"field": "logT", "inward": 1.5}, "melt": "melt", "vapour_fraction": "vapour_fraction"},
     "flip_faces": true, "file": "Impact_mesh"},
    {"type": "particles", "name": "Impact_debris", "where": "debris", "origin": "context:impact_center",
     "fields": ["T_K", "vel", "kernel", "melt", "fluidity", "pid"], "file": "Impact_mesh"}
  ]
}
```

Output per frame: `Impact_gas/Impact_gas_NNNN.vdb` and `Impact_mesh/Impact_mesh_NNNN.h5` (objects
`Impact_surface` and `Impact_debris`). Blender reads them through `blender.json` objects (`volume` and
`mesh_sequence`) with no extra Blender code.
