# Blender Object and Scene Utilities

*Covers `astrocanvas/blender/objects.py` and the scene basics at the top of `astrocanvas/blender/scene.py`.*

Small building blocks that the `blender.json` builders use: resolving objects by name, assigning materials,
adding Geometry Nodes modifiers, clearing the scene, placing the camera and setting the background.
Normally `astrocanvas render` calls them for you; lights and render settings are plain `blender.json` keys
(`lights`, `render`, see [blender.json](blender_json.md)).

## Controlling the Objects

### `resolve_object(obj) -> bpy.types.Object`

Accepts either:

- a `bpy.types.Object`, or
- an object name string.

This is the standard entry point used by many AstroCanvas helpers.

```python
from astrocanvas.blender.objects import resolve_object

gas_obj = resolve_object("Gas_density_l0_b0")
```

### `create_object(obj_name) -> bpy.types.Object`

Creates a fresh mesh object in the active collection. If an object or mesh of the same name already exists, it is removed first.

```python
from astrocanvas.blender.objects import create_object

obj = create_object("DebugMesh")
```

### `set_object_shader(obj, shader_name=None)`

Assign a material to an object.

- if `shader_name` is a string, AstroCanvas looks up that material by name,
- if it is already a `bpy.types.Material`, AstroCanvas uses it directly,
- if it is omitted, AstroCanvas tries to find the first material whose name contains the object name.

```python
from astrocanvas.blender.objects import set_object_shader

set_object_shader("Gas_density_l0_b0", "Gas_volmat")
```

### Modifier helper

- `add_gn_modifier(obj, mod_name)`

This is useful when building Geometry Nodes workflows incrementally.

```python
from astrocanvas.blender.objects import add_gn_modifier

modifier, node_group = add_gn_modifier("Impact_debris", "Impact_debris_fragments")
```

## Scene basics (`astrocanvas/blender/scene.py`)

### `clear_scene()`

Removes every object, collection and unused data block (materials, meshes, volumes, lights, cameras, curves),
but keeps the open `.blend` and its script, so `blender.json` can be run again from the Scripting tab.

### `set_camera(location, look_at, lens=50.0) -> bpy.types.Object`

The scene camera (made if there is none) at `location`, looking at `look_at`.

### `set_world(color=(0, 0, 0, 1), strength=0.0, stars=0.0)`

A plain background colour.

```python
from astrocanvas.blender.scene import clear_scene, set_camera
from astrocanvas.blender.world import set_world
from astrocanvas.blender.objects import set_object_shader

clear_scene()
set_world((0.0, 0.0, 0.0, 1.0), 0.02)
set_camera((8, -8, 5), (0, 0, 0), lens=45)
set_object_shader("Gas", "Gas_volmat")
```

## See also

- [`Animation_setup.md`](Animation_setup.md)
- [`Node_and_shading.md`](Node_and_shading.md)
- [`../index.md`](../index.md)
