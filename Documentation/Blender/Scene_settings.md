# Blender scene settings: `blender.json`

Each example is three JSON files and no code:

| File | Read by | What it says |
|---|---|---|
| `pipeline.json` | `astrocanvas run pipeline.json` | the backend: snapshots → `Output/` (VDB, HDF5) + `Output/sequence.json` |
| `blender.json` | `blender_scene.py` (top of the clone) | the Blender scene: objects and materials, camera, lights, render settings |
| `view.json` | the web viewer | the viewer's look and camera |

`blender_scene.py` is one script for every example. Run it headless from the example folder:

```bash
blender -b --factory-startup --python ../../blender_scene.py -o "//Blender_Plot/frame_" -a -- blender.json
blender -b --factory-startup --python ../../blender_scene.py -f 20 -- blender.json --set camera.view=mid --set render.samples=16
```

Blender's own options (`-o`, `-f`, `-a`, ...) go before `--` (Blender ignores everything after it);
the settings file and `--set` go after it. Or open the example's `.blend` (the script is in its Scripting tab) and press **Run Script**: it
reads `blender.json` next to the `.blend`. Edit `blender.json` and run again; the `.blend` does not
need rebuilding. `--set key.sub=value` changes one setting for one run (values are read as JSON,
list items by index). `FRAME_START` / `FRAME_END` in the environment import only those frames.
`python blender_scene.py --describe` (with `bpy` installed) lists every type below with its options.

## Layout

```json
{
  "output": "Output",
  "frames": {"start": 0, "end": null},
  "palettes": {"amber": {"range": [3.25, 4.1], "stops": [[0.0, [0.05, 0.008, 0.002]], [1.0, [1, 0.95, 0.85]]]}},
  "camera": {"type": "orbit", "target": [0, 0, 0], "dist": 100, "elev": 35, "az": -90},
  "objects": {
    "gas": {"type": "volume", "material": {"type": "glow_gas", "densities": {"vapour": 3.0}, "palette": "amber", "attribute": "logT"}}
  },
  "lights": [{"type": "SUN", "energy": 2.0, "color": [1, 0.75, 0.5], "angle": 0.1, "rotation_deg": [40, 0, -40]}],
  "world": {"color": [0, 0, 0, 1], "strength": 0},
  "render": {"engine": "CYCLES", "samples": 64, "view_transform": "AgX", "resolution": [1920, 1080], "resolution_percentage": 50}
}
```

Keys starting with `_` are comments. Paths are relative to `blender.json`. The objects are built
in the order they are listed, after the camera.

### `camera`

| `type` | Keys |
|---|---|
| `look_at` | `location`, `look_at`, `lens` |
| `orbit` | `target`, `dist`, `elev` (degrees above the xy plane), `az` (degrees from +x), `lens` |
| `views` | `views` (`name: [distance, [fade r0, r1]]`), `view` (one of them, or `track`), `direction`; for `track`: `far`, `near`, `form_value`, `zoom_snapshots`, `smooth_snapshots`, `snapshot_step` (core-tracking camera, `compute_core_track`) |

All take `clip_start`, `clip_end`. A `views` camera also sets the fade sphere that an `amr_level_bands` material with `"fade": "camera"` uses.

### `objects`

| `type` | What it imports | Keys |
|---|---|---|
| `volume` | the VDB sequence in `Output/` (one object per AMR level for level exports) | `material` |
| `mesh_sequence` | per-frame meshes from the `.h5` files in `Output/` | `dataset` (default: the object's name), `material`, `fragments` (`particle_fragments` options plus their own `material`) |
| `glass_bands` | the VDB sequence as glass-like shells (`glass_bands.py`) | `layers` (per field: `color`, `gain`, `fade_faces`, `live_gain`, `live_face`), `tone`, `live`, `fade`, `absorption`, `samples`, `render` (`none` / `live` / `composite`), `reuse_layers`, `render_dir`, `prefix` |
| `field_lines` | tracked magnetic field lines from a built viewer folder | `dir`, `sets`, `frames_per_snapshot`, `scale`, `strength`, `radius_scale`, `resolution` |

Every object takes `"enabled": false` to leave it out.

### Materials

| `type` | Look | Keys |
|---|---|---|
| `amr_level_bands` | Gaussian bands in log density across AMR levels | `centers`, `widths`, `amplitudes` (`{"base", "slope"}` or a list), `cmap`, `vmin`, `vmax`, `fade` (`[r0, r1]` or `"camera"`), `absorption`, `blend` |
| `glow_gas` | emitting volume, coloured by a palette | `densities` (`{grid: weight}`), `glow`, `color`, `attribute`, `log10`, `palette` |
| `glow_surface` | Principled surface coloured and glowing by a palette | `attribute`, `log10`, `palette`, `melt` (attribute: solid → melt), `solid_glow`, `melt_glow`, `rough_solid`, `rough_melt`, or without `melt`: `roughness`, `glow`; `specular`, `speckle_scale` |

`palette` is a name from `palettes` or an inline `{"range", "stops"}`. Every material takes `name`.

### `render`

`engine`, `device` (GPU falls back to CPU), `samples`, `denoise`, `volume_bounces`, `max_bounces`,
`transparent_max_bounces`, `volume_step_rate`, `volume_max_steps` (Blender 5: also switches on
biased ray marching), `view_transform`, `look`, `resolution`, `resolution_percentage`, `filepath`.

## Adding a type

The builders are plain functions in `Blender_Effect/scene_config.py`, registered in `CAMERAS`,
`OBJECTS` and `MATERIALS`. A new look that needs code goes there once, and every example can then
use it from JSON.
