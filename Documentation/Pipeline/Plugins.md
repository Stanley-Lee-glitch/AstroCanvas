# Plugins

Every stage of `pipeline.json` is a **plugin** picked by name: the `type` of `load`, each `op` in `ops`,
each `type` in `setup` and `layers`. AstroCanvas ships a few built-in ones; your own go in a small
Python file listed under `"plugins"`, and are then used by name exactly like the built-in ones.

```bash
astrocanvas plugins                  # every built-in plugin, with its options and defaults
astrocanvas plugins pipeline.json    # the same, plus the plugins of that pipeline's files
```

There are five kinds, applied in this order to every snapshot:

```text
file ──loader──► data (+ derived fields) ──op──► ... ──op──► data ──layer──► files
setup: once, on the first snapshot, after the ops ──► context (shared by every layer)
```

## Built-in plugins

| Kind | Name | Does |
|---|---|---|
| loader | `volume` | yt AMR or uniform-grid snapshot -> `FieldHierarchy`. Options: `fields`, `vtype`, `layout` (`"levels"`, `"blocks"`, `"auto"`), `levels`, `yt` (extra `yt.load` arguments) |
| loader | `particles` | yt SPH snapshot -> `SPHParticleData`. Options: `ptype`, `fields`, `derived` (list of derived plugins), `yt` |
| derived | `species_fraction` | SWIFT/CHIMES ion fractions (`NI_fraction`, `NII_fraction`, ...) of one `element` |
| op | `phase_fields` | ANEOS temperature, phase state, melt and vapour fractions of planetary SPH particles ([Planetary material states](Planetary_EoS.md)) |
| layer | `volume` | grids, or particles deposited on a grid (`res`, `intensive`, `kernel_scale`, `box`), written as VDB with `fields` and `log`, or as glass `bands`. AMR data: `split` = `"levels"` (one seamless grid per level), `"blocks"`, or `"single"` |
| layer | `surface` | isosurface of `field` at `threshold`, or a ridge surface (`ridge: true`), written as a mesh sequence `<name>/<name>_NNNN.h5` |
| layer | `particles` | particle positions (world units) and `fields`, written as `<name>/<name>_NNNN.h5` |

Run `astrocanvas plugins` for every option and its default.

## Writing your own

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

`Example/Planet_Impact/planet_impact.py` adds two plugins that the built-in ones can't do.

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

It runs after the ops, so the `phase_state` field from the built-in `phase_fields` op is already there.

**A layer plugin** splits each snapshot by material state and writes three outputs per frame:

```python
class PlanetImpactLayer:
    kind = "volume+surface+points"
    interpolable = False                 # particles can't be interpolated between snapshots
    options = {"res": 384, "box": 110.0, "threshold": 1.0, "gas_kernel_scale": 2.5, ...}

    def prepare(self, p, o, cfg, context):
        return p                         # nothing heavy before the frame is written

    def write(self, p, name, frame, o, cfg, context):
        center = context["impact_center"]    # from the setup plugin
        # vapour + spray + temperature   -> Impact_gas/Impact_gas_NNNN.vdb   (write_vdb)
        # condensed density isosurface   -> Impact_mesh/Impact_mesh_NNNN.h5  (grid_to_surface, save)
        # condensed particles outside it -> debris, in the same .h5
        return {"files": [vdb, mesh_path], "facts": {"time_h": ..., "debris": ...}}

register("layer", "planet_impact")(PlanetImpactLayer)
```

It builds on public backend functions (`sph_to_grid`, `crop_particles`, `grid_to_surface`,
`write_vdb`, `save`), described in [Particle data](Particle_Data.md), [Volume data](Volume_Data.md) and
[Save and load](Save_and_load.md). Its `pipeline.json` then only names them:

```json
{
  "plugins": ["planet_impact.py"],
  "ops":    [{"op": "phase_fields", "eos_dir": "Data/EoS"}],
  "setup":  [{"type": "impact_center"}],
  "layers": [{"type": "planet_impact", "name": "Impact", "res": 384, "box": 110.0}]
}
```

Blender reads the three outputs through `blender.json` objects (`volume` and `mesh_sequence`) with
no extra Blender code.
