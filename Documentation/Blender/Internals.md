# Blender internals

*How `blender.json` becomes a scene: `blender_scene.py` and `scene.py`, both in `astrocanvas/blender/`,
and which lower-level functions each type calls.*

## From the command to the scene

```text
astrocanvas render blender.json --frames 20 --set camera.view=mid
  launch.find_blender     --blender, the BLENDER variable, the PATH, the usual install folder
  launch.render           start: blender -b --factory-startup --python blender_scene.py -- blender.json --render ...
    blender_scene.py      (inside Blender) make `import astrocanvas` work, read the arguments after "--"
      scene.load_config   read blender.json, drop "_" keys, apply every --set
      scene.build_scene   clear the scene -> camera -> objects -> lights -> world -> render settings
      scene.render_frames render the frames
```

`blender_scene.py` is the same file for every example; the `.blend` files hold a copy in their Scripting
tab (`Tools/build_example_blends.py` refreshes the copies). Run from inside a `.blend` (Run Script), it finds
`astrocanvas/` two folders above the `.blend` and reads the `blender.json` next to it. It loads only the
`astrocanvas` folder, not the rest of your Python's packages: those are built for another Python than Blender's.

## `astrocanvas/blender/scene.py`

### Reading the settings

| Function | Does |
|---|---|
| `load_config(path, sets=())` | reads the JSON, removes `_` comment keys, puts the picked look on top (`looks.py`), applies each `--set`, remembers the file's folder for relative paths |
| `apply_set(cfg, "a.b.c=value")` | one override; the value is read as JSON when it parses, list items by index |
| `describe()` | every camera, object and material type with its options, taken from the builders' docstrings |

### The registries

Every `type` in `blender.json` is a key in one of three dicts, each mapping to a builder function:

| Registry | Types | Builder signature |
|---|---|---|
| `CAMERAS` | `look_at`, `orbit`, `views` | `f(ctx, camera_settings)` |
| `OBJECTS` | `volume`, `mesh_sequence`, `glass_bands`, `field_lines` | `f(ctx, object_settings, name)` → what the object built |
| `MATERIALS` (in `media.py`) | `amr_level_bands`, `glow_gas`, `glow_surface`, `lit_dust` | `f(ctx, material_settings, name)` → a `bpy` material |

`Context` is what the builders share: the settings, the frame range, the output
folder, named palettes, the camera fade (for materials with `"fade": "camera"`), and every object
built so far.

### What each type calls

| Type | Calls | Documented in |
|---|---|---|
| camera `look_at`, `orbit` | `set_camera` (top of `scene.py`) | [Objects and scene](Object_and_scene.md#scene-basics-astrocanvasblenderscenepy) |
| camera `views` (`"view": "track"`) | `read_camera_track` (`astrocanvas/backend/calculate/camera_path.py`, the track the pipeline wrote into `sequence.json`), `setup_core_tracking_camera` | [Animation setup](Animation_setup.md) |
| camera `views` with `keyframes` | `setup_keyframe_camera` (`astrocanvas/blender/camera.py`) | [blender.json](blender_json.md#camera-keyframes) |
| camera `views` without distances | `sequence.json` `auto_camera`, `camera_mode` and `camera_distance` (`astrocanvas/backend/calculate/auto_camera.py`), `setup_core_tracking_camera` | [Animation setup](Animation_setup.md#automatic-camera) |
| object `volume` | `setup_volume_animation` on `Output/` (one object per AMR level) | [Animation setup](Animation_setup.md) |
| object `volume` with `prep` | `ViewVolume` (`volume_prep.py`): one merged grid per frame, made in a frame handler; `internal_star` lights follow it | [blender.json](blender_json.md#volume-prep) |
| object `mesh_sequence` | reads the `.h5` series listed in `sequence.json`, then `setup_mesh_animation`; debris `fragments` via `particle_fragments` (Geometry Nodes) | [Animation setup](Animation_setup.md), [Nodes and shading](Node_and_shading.md#debris-fragments) |
| object `glass_bands` | `setup_volume_animation`, then the live viewport look or `render_glass_bands` (final composite) | [Nodes and shading](Node_and_shading.md#glass-bands) |
| object `field_lines` | `import_field_lines` from the pipeline's `lines` files | [Animation setup](Animation_setup.md) |
| material `amr_level_bands` | `read_emission_bands` (backend: the finished band list), then `amr_level_band_material` draws it | [Nodes and shading](Node_and_shading.md#band-materials) |
| material `glow_gas`, `glow_surface`, `lit_dust` | node trees built in `astrocanvas/blender/media.py` from a palette (colour ramp over a log attribute) | [blender.json](blender_json.md#materials) |
| `lights`, `world`, `render` | `add_lights` (`lights.py`), `set_world` (`world.py`), `apply_render`, which calls `apply_grade` (`compositor.py`) | [Objects and scene](Object_and_scene.md) |

Every importer reads `Output/sequence.json` and each file's `.vdb.json` sidecar (stored on the object as
`astrovis_meta`), never file names, to know frames, value ranges, boxes and the AMR core
([Architecture](../Architecture.md#the-vdbjson-sidecar)).

### `build_scene(cfg)` in order

1. Clear the scene (the open `.blend` and its script stay).
2. Build the camera (a `views` camera also sets the fade used by `"fade": "camera"` materials).
3. Apply `render.resolution` early, because the glass live look measures an image at that size.
4. Build every object whose `enabled` is not `false`, in file order; each makes its own material.
5. Add lights, set the world, apply the render settings (GPU falls back to CPU).

`render_frames(ctx, render, frames, out)` then renders the frames to files (`--render`, `--frames`, `--out`). `glass_bands`
has its own two ways: `"live"` renders the Eevee look per
frame, `"composite"` renders each shell and composites them into `Images/<prefix>_NNNN.png`
(`reuse_layers` redoes only the composite).

## Adding a type

A new look that needs code is one function added to `astrocanvas/blender/media.py` and to its registry:

```python
def material_my_glow(ctx, m, name):
    """Emission coloured by a palette. Options: attribute, palette, strength."""
    mat, nt = _new_material(m.get("name", name))      # the material and its (empty or default) node tree
    ...
    return mat

MATERIALS["my_glow"] = material_my_glow
```

Every example can then use `{"type": "my_glow", ...}` from `blender.json`, and `--describe` lists it
from the docstring. The lower-level functions on the next pages are what the builders are made of, and
stay public for your own Blender scripts.
