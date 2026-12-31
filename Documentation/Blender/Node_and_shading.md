# Blender Shading and Geometry Nodes

*Covers `astrocanvas/blender/material.py`, `astrocanvas/blender/glass_bands.py` and `astrocanvas/blender/fragments.py`. For object and scene helpers, see [`Object_and_scene.md`](Object_and_scene.md).*

These modules draw what the backend already calculated; they compute nothing from the data:

- **`material.py`** draws emission bands in the volume shader (the band list comes from the backend).
- **`glass_bands.py`** renders and composites glass-like shells.
- **`fragments.py`** turns particles into debris fragments with Geometry Nodes (only the look).

## Band materials

### ```create_band_material(name, bands, fade=None, fade_center=(0,0,0), fade_interpolation="SMOOTHSTEP", level_box=None, child_box=None, blend=(0.8, 0.95), absorption=0.0, absorb_bands=None, volume_interpolation="CUBIC", per_object=False) -> bpy.types.Material```

Emission-only volume material made of Gaussian bands ("layers", the yt / swiftsimio transfer function):
each band adds `amplitude * color * exp(-(f - level)^2 / 2 width^2)` of its VDB grid, so gas glows only near
the chosen values. `bands` are dicts with `grid`, `level`, `width` and optional `amplitude` and `color`: the backend's
`read_emission_bands(folder)["bands"]` (see [pipeline.json](../Pipeline/pipeline_json.md), `emission_bands`) plus the grid name. A spatial weight can fade the
emission between two radii (`fade`, object coordinates) and blend AMR levels (`level_box`, `child_box`: the
level's box and the next finer one, from the sidecar). `absorption > 0` adds black absorption proportional to
the summed bands. Used by the glass-band renderer (`astrocanvas/blender/glass_bands.py`, one white band per pass)
and by `amr_level_band_material`.

### ```amr_level_band_material(bands, fade=None, fade_center=(0,0,0), frame_fade=None, blend=(0.8, 0.95), absorption=0.0)```

Returns a builder for `setup_volume_animation(..., material=...)` on exports made with
a `volume` object on `layout: "levels"` data. `bands` is the finished list from the backend
(`read_emission_bands(...)["bands"]`: level, width, amplitude, colour each). For each level object it reads the
grid name, the level box and the next finer box from the sidecars and builds one `create_band_material`.
`frame_fade` (`{frame: (center, (r0, r1))}`, e.g. from `setup_core_tracking_camera`) moves the fade sphere per frame.

## Glass bands

*`astrocanvas/blender/glass_bands.py`*

Glass-like rendering of thin shells (e.g. one shell per ion in the Strömgren example), in the style of
swiftsimio's `visualise_render`. The look does not come from ray-traced glass: each shell (layer) is rendered
on its own with a white band material, normalised on its own, and the layers are combined with a per-pixel
**maximum** instead of a sum. A thin shell is brightest where you see it edge-on, so edges glow while faces stay
see-through, and overlapping shells never add up to white.

The layers come from the VDB sidecar written by a `volume` object of a `bands` grid,
so after `setup_volume_animation` nothing else needs to be passed.

### ```render_glass_bands(output_path, layers=None, objects=None, samples=8, absorption=0.0, fade=(0.42, 0.5), tone=None, keep_layer_images=True, reuse_layer_images=False) -> str```

| Param | Default | Meaning |
|---|---|---|
| `layers` | `None` | Default: read from the objects' `astrocanvas_meta`. Or a `.vdb.json` path, or a list of layer dicts (`field`, `mode`, `level`, `width`, `color`, `gain`, `fade_faces`). |
| `objects` | `None` | Volume object(s) holding the band VDB. Default: every volume visible at the current frame. |
| `samples` | `8` | Cycles samples per layer (emission-only volumes denoise well). |
| `absorption` | `0.0` | Black absorption by all layers; large values darken the image quickly. |
| `fade` | `(0.42, 0.5)` | Soft radial fade (object coordinates; the band box is `[-0.5, 0.5]`) so the box edge doesn't show. |
| `tone` | `None` | Overrides for `DEFAULT_TONE`: `percentile`, `soft`, `saturation`, `exposure`, `gamma`, `face_keep` (brightness kept on face-on parts, default 0.57), `edge_lo`, `edge_hi`. |
| `keep_layer_images` | `True` | Keep `<name>_layer_<i>.exr` next to the PNG for re-compositing. |
| `reuse_layer_images` | `False` | Use those kept images and redo only the composite (`reuse_layers` in `blender.json`). |

The scene is switched to Cycles with the Standard view transform while the layers render; the scene camera is used as is.

### ```composite_glass_bands(layer_images, layers, tone=None) -> ndarray```

Combines per-layer images into one RGB image in `[0, 1]`. Pure numpy, so colours, gains and tone can be changed in
seconds from the kept EXRs without rendering again (`--set objects.shells.reuse_layers=true`).
`load_layers(layers=None, objects=())` returns the layer list from an explicit list, a sidecar path or the objects' metadata.

```python
from astrocanvas.blender.scene import clear_scene, set_camera
from astrocanvas.blender.volume import setup_volume_animation
from astrocanvas.blender.glass_bands import render_glass_bands
import bpy

clear_scene()
set_camera((1.05, -1.45, 0.9), (0, 0, 0), lens=50)
frames = setup_volume_animation("Output")
for frame in sorted(frames):
    bpy.context.scene.frame_set(frame)
    render_glass_bands(f"Images/Stromgren_{frame:04d}.png", tone=dict(face_keep=0.57))
```

### ```setup_live_composite_view(objects=None, layers=None, fade=(0.42, 0.5), tone=None, live=None, viewport=True, ...) -> dict```

Shows the glass look **live** (Eevee viewport in Rendered mode, or F12) for up to 4 layers: the layers are packed into
the R, G, B and alpha of Eevee's image, and the viewport compositor runs the composite's steps on them (normalise,
face fade, colour, per-pixel MAX). One Eevee render at the render size measures each layer's percentile when it is
called. Same `objects`, `layers`, `fade` and `tone` as `render_glass_bands`; it matches it up to Eevee's coarser
volume sampling.

| `live` key | Default | Meaning |
|---|---|---|
| `volumetric_samples`, `volumetric_tile_size`, `taa_samples` | `128`, `"2"`, `64` | Eevee volume quality. Thin shells need many depth samples; tile size `"1"` is closest to the composite (about 4x the GPU memory). |

```python
frames = setup_volume_animation("Output")
setup_live_composite_view()        # then look at the viewport, or press F12
```

## Debris fragments

*`astrocanvas/blender/fragments.py`*

### ```particle_fragments(obj, material=None, radius_attr="kernel", velocity_attr="vel", id_attr="pid", melt_attr="melt", radius_scale=0.35, size_spread=1.3, max_pieces=3, trail_time=0.0, ...)```

Geometry Nodes modifier that turns the particles of a mesh (from a `particles` export object) into small
fragments with trails along their velocity, fused into one mesh (Points to Volume, Volume to Mesh). Used by
`blender.json` `mesh_sequence` objects with `"fragments"` (Planet Impact's debris). Size, trail length and melt
state all come from per-particle attributes of the export; only the shape is made up. `rock_detail` (0: off) roughens
the surface of solid pieces by up to about half that length, with bumps of size 1 / `rock_scale`; melt stays smooth.
The shape of a piece stays the same as it flies.

## See also

- [`Animation_setup`](Animation_setup.md) — import animated HDF5 and VDB data before applying these effects
- [`Volume_Data`](../Pipeline/Volume_Data.md) — backend volume export paths that feed Blender volume materials
- [`Object_and_scene`](Object_and_scene.md) — object helpers and the scene basics in `scene.py`
