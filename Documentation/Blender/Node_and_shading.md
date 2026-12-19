# Blender Shading and Geometry Nodes

*Covers `blender/material.py`, `blender/glass_bands.py` and `blender/nodes.py`. For object and scene helpers, see [`Object_and_scene.md`](Object_and_scene.md).*

These modules sit on top of imported AstroCanvas data and handle the Blender-side presentation layer:

- **`material.py`** builds shader node trees procedurally.
- **`node.py`** builds Geometry Nodes modifiers for particle-to-volume/mesh conversion and selection.

### Current API notes

The Blender helpers intentionally favor names and object handles over raw data arrays. In practice, the public functions accept either:

- a Blender object such as `bpy.types.Object`,
- an object name string, or
- a list mixing those forms for batch operations.

They normalize those inputs before creating or replacing materials and node groups so repeated calls overwrite old results instead of stacking duplicates. The naming pattern is consistent across the modules: generated object names, material names, and Geometry Nodes group names are all derived from the source species object name.

## Shader factories

All material factories accept `species_names` as a single name, a `bpy.types.Object`, or a list mixing either form. Internally they normalize this via `_normalize_species_names`, rebuild any same-named material from scratch, and optionally apply the result directly to matching scene objects.

### ```create_volume_materials(species_names, field_attribute="density", species_colors_map=None, emission_multiplier=0.1, apply=True) -> dict```

Creates one solid-color volume material per species. The field attribute drives **emission strength**, while color stays fixed per species.

| Param | Default | Meaning |
|---|---|---|
| `field_attribute` | `"density"` | Named volume attribute read by the shader. |
| `species_colors_map` | `None` | Optional `{species_name: (R, G, B, A)}` mapping; otherwise colors are auto-generated. |
| `emission_multiplier` | `0.1` | Scales emission strength from the input attribute. |
| `apply` | `True` | If true, assign each material to the matching object immediately. |

### ```create_mesh_materials(species_names, base_color=None, emission_color=None, emission_strength=0.15, apply=True) -> dict```

Creates a plain Principled BSDF material per species for mesh objects.

### ```create_field_volume_material(species_names, field="density", field_min=0.0, field_max=1.0, emission_multiplier=0.1, cmap_name="viridis", apply=True) -> dict```

Creates the main data-driven volume shader. The named attribute is remapped through `[field_min, field_max]`, sampled through a matplotlib colormap, then used for emission color, emission strength, and gradual volume density so lower values stay more transparent.

### ```create_combined_grid_material(species_names, field_min=0.0, field_max=1.0, emission_multiplier=0.1, cmap_name="viridis", apply=True) -> dict```

Builds one volume material for a **single Blender volume object containing many internal VDB grids**. Each internal grid gets its own attribute-driven sub-shader, and all sub-shaders are combined through an `AddShader` reduction tree.

Use this with single-object multi-grid volumes produced by `hierarchy_to_vdb`, not with per-block imported objects from `hierarchy_to_multiple_vdbs`.

### ```create_transparent_mesh_materials(species_names, refractive_index=1.1, constrast_index=(0.0, 1.0), base_color=None, emission_color=None, emission_strength=5, apply=True) -> dict```

Creates a Fresnel-driven transparent/emissive mesh shader. Head-on views remain more transparent while grazing angles become more visible and emissive.

### ```create_band_material(name, bands, fade=None, fade_center=(0,0,0), fade_interpolation="SMOOTHSTEP", level_box=None, child_box=None, blend=(0.8, 0.95), absorption=0.0, absorb_bands=None) -> bpy.types.Material```

Emission-only volume material made of Gaussian bands ("layers", the yt / swiftsimio transfer function):
each band adds `amplitude * color * exp(-(f - level)^2 / 2 width^2)` of its VDB grid, so gas glows only near
the chosen values. `bands` are dicts with `grid`, `level`, `width` and optional `amplitude` and `color`;
`gaussian_bands(centers, widths, amplitudes, colors, cmap_name, vmin, vmax, grid)` builds them, and
`log_band_amplitudes(centers)` gives amplitudes that grow with log density. A spatial weight can fade the
emission between two radii (`fade`, object coordinates) and blend AMR levels (`level_box`, `child_box`: the
level's box and the next finer one, from the sidecar). `absorption > 0` adds black absorption proportional to
the summed bands. Used by the glass-band renderer (`blender/glass_bands.py`, one white band per pass)
and by `amr_level_band_material`.

### ```amr_level_band_material(centers, widths=0.09, amplitudes=None, colors=None, cmap_name="turbo", vmin=None, vmax=None, fade=None, fade_center=(0,0,0), frame_fade=None, blend=(0.8, 0.95), absorption=0.0)```

Returns a builder for `setup_volume_animation(..., material=...)` on exports made with
a `volume` layer on `layout: "levels"` data: for each imported level it reads the grid name, the level box
and the next finer box from the sidecar and calls `create_band_material`. `frame_fade` (`{frame: (center, (r0, r1))}`,
e.g. from `setup_core_tracking_camera`) moves the fade sphere per frame.

### Methodology

Most shader factories are composed from the same internal helpers:

- `_add_attr_node` reads a named Blender attribute.
- `_add_map_range` normalizes raw field values into `[0, 1]`.
- `_add_color_ramp` turns normalized values into a colormap.
- `_add_emission_math` scales brightness.
- `_add_volume_principled` or `_add_principled_bsdf` emits the final shader branch.

`sample_matplotlib_cmap` provides the color stops, and `autogenerate_colors` provides fallback per-species colors when no explicit mapping is supplied.

```python
from astrocanvas.blender.material import create_field_volume_material

create_field_volume_material("Gas", field="density", field_min=-5, field_max=1, cmap_name="inferno")
```

## Glass bands

*`blender/glass_bands.py`*

Glass-like rendering of thin shells (e.g. one shell per ion in the Strömgren example), in the style of
swiftsimio's `visualise_render`. The look does not come from ray-traced glass: each shell (layer) is rendered
on its own with a white band material, normalised on its own, and the layers are combined with a per-pixel
**maximum** instead of a sum. A thin shell is brightest where you see it edge-on, so edges glow while faces stay
see-through, and overlapping shells never add up to white.

The layers come from the VDB sidecar written by a `volume` layer with `bands` (or `write_volume(..., bands=...)`),
so after `setup_volume_animation` nothing else needs to be passed.

### ```render_glass_bands(output_path, layers=None, objects=None, samples=8, absorption=0.0, fade=(0.42, 0.5), tone=None, keep_layer_images=True) -> str```

| Param | Default | Meaning |
|---|---|---|
| `layers` | `None` | Default: read from the objects' `astrovis_meta`. Or a `.vdb.json` path, or a list of layer dicts (`field`, `mode`, `level`, `width`, `color`, `gain`, `fade_faces`). |
| `objects` | `None` | Volume object(s) holding the band VDB. Default: every volume visible at the current frame. |
| `samples` | `8` | Cycles samples per layer (emission-only volumes denoise well). |
| `absorption` | `0.0` | Black absorption by all layers; large values darken the image quickly. |
| `fade` | `(0.42, 0.5)` | Soft radial fade (object coordinates; the band box is `[-0.5, 0.5]`) so the box edge doesn't show. |
| `tone` | `None` | Overrides for `DEFAULT_TONE`: `percentile`, `soft`, `saturation`, `exposure`, `gamma`, `face_keep` (brightness kept on face-on parts, default 0.57), `edge_lo`, `edge_hi`. |
| `keep_layer_images` | `True` | Keep `<name>_layer_<i>.exr` next to the PNG for re-compositing. |

The scene is switched to Cycles with the Standard view transform while the layers render; the scene camera is used as is.

### ```composite_glass_bands(layer_images, layers, tone=None) -> ndarray```

Combines per-layer images into one RGB image in `[0, 1]`. Pure numpy, so colours, gains and tone can be changed in
seconds from the kept EXRs without rendering again (see `Example/Stromgren_Ionization_Front/retune.py`).
`load_layers(layers=None, objects=())` returns the layer list from an explicit list, a sidecar path or the objects' metadata.

```python
from astrocanvas.blender.scene_manager import SceneManager
from astrocanvas.blender.volume import setup_volume_animation
from astrocanvas.blender.glass_bands import render_glass_bands
import bpy

scene = SceneManager()
scene.clear_scene(use_empty=True)
scene.set_camera(location=(1.05, -1.45, 0.9), look_at=(0, 0, 0), lens=50)
frames = setup_volume_animation("Output/Stromgren")
for frame in sorted(frames):
    bpy.context.scene.frame_set(frame)
    render_glass_bands(f"Render/Stromgren_{frame:04d}.png", tone=dict(face_keep=0.57))
```

### ```setup_live_glass_view(objects=None, layers=None, fade=(0.42, 0.5), tone=None, live=None, viewport=True) -> Material```

Shows the glass look **live** (Eevee viewport in Rendered mode, or F12) without the per-layer renders: puts `create_live_glass_material` on the band volumes, switches the scene to Eevee (black world, Raw view transform with the tone gamma, fine volumetrics) and, when Blender has a window, sets every 3D viewport to Rendered through the scene camera. Same `objects`, `layers`, `fade` and `tone` as `render_glass_bands`.

The shader needs the gradient grids that `write_volume(..., bands=...)` writes (`<grid>_grad`, Vec3, only near each shell, plus `crossings` per layer in the sidecar). For a band VDB exported before they existed, run `backend.add_band_gradients("<file>.vdb")` once. Each shell crossing gets the same brightness however thick the shell is, times `face / sqrt(|N.I|^2 + face^2)` (1 edge-on, `face` face-on), divided by the layer's `crossings`.

| `live` key | Default | Meaning |
|---|---|---|
| `face` | `0.1` | Brightness of a shell seen face-on (edge-on = 1). `fade_faces` layers use `face x face_keep`. |
| `brightness` | `0.6` | Overall brightness (on top of `tone.exposure`). |
| `specular`, `shininess`, `light_dir` | `0`, `60`, `(0.6, -0.3, 0.75)` | Optional white glints on the shells (off: the composite has none). |
| `volumetric_samples`, `volumetric_tile_size`, `taa_samples` | `128`, `"2"`, `64` | Eevee volume quality. Thin shells need many depth samples. |

Per layer, `live_gain` and `live_face` change only the live look. Differences from the composite: layers add up instead of taking the per-pixel maximum, there is no per-image percentile normalisation, and Eevee volumes are softer than Cycles. Use `render_glass_bands` for final images.

```python
frames = setup_volume_animation("Output")
setup_live_glass_view()            # then look at the viewport, or press F12
```

## Geometry Nodes effects

### ```sph_point_to_volume(obj, attribute_name=None, material_name=None, voxel_size=0.02, density=0.2, math_multiplier=0.03) -> bpy.types.NodeTree```

Adds a Geometry Nodes modifier that converts a particle point cloud into a volume.

- `obj` can be an object name or a `bpy.types.Object`.
- If `attribute_name` is provided, that named particle attribute is multiplied by `math_multiplier` and used as the point radius input.
- `material_name` must already exist in `bpy.data.materials`.

### ```sph_point_to_mesh(obj, radius_attr=None, material_name=None, voxel_size=0.3, density=1.0, radius_multiplier=1.1)```

Adds a Geometry Nodes pipeline of **Points to Volume → Volume to Mesh → Set Shade Smooth → Set Material**, producing a renderable surface around the point cloud.

### ```select(obj, new_object_name, mode="attribute", attribute_name=None, compare_value=None, operation="GREATER", target_obj=None, target_element="POINTS", distance=1.0) -> bpy.types.Object```

Duplicates `obj` and adds a Geometry Nodes selection modifier to the duplicate.

Two selection modes are supported:

1. **`mode="attribute"`** — compare a named attribute against `compare_value` with `GREATER`, `LESS`, `EQUAL`, or `NOT_EQUAL`.
2. **`mode="proximity"`** — keep only points within `distance` of `target_obj`, measured against `POINTS`, `EDGES`, or `FACES`.

### Methodology

The Geometry Nodes helpers all rely on `object.resolve_object` and `object.add_gn_modifer` first, so repeated calls replace prior node groups/modifiers of the same generated name instead of stacking duplicates.

```python
from astrocanvas.blender.nodes import sph_point_to_mesh

sph_point_to_mesh("Dust", radius_attr="smoothing_length", material_name="Dust_meshmat")
```

## See also

- [`Animation_setup`](Animation_setup.md) — import animated HDF5 and VDB data before applying these effects
- [`Volume_Data`](../Pipeline/Volume_Data.md) — backend volume export paths that feed Blender volume materials
- [`Object_and_scene`](Object_and_scene.md) — practical usage guide for `object.py` and `scene.py`
