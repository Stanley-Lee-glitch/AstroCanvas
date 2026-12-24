# `blender.json`: the look

The Blender scene of each example is set by `blender.json` and built by one shared script (`astrocanvas/blender/blender_scene.py`), so there is no Blender code to write. The web page reads the same file, plus its own `html` block: see [the web page](../Viewer/html_settings.md), which can also export a `blender.json` for the view on screen.

Run it from the example folder:

```bash
astrocanvas render blender.json                                                      # every frame -> Images/
astrocanvas render blender.json --frames 20 --set camera.view=mid --set render.samples=16   # one frame, with other settings
astrocanvas render --open blender.json                                               # the scene in Blender's window
```

It looks for Blender on the PATH, in the usual install folder and in the `BLENDER` variable; or give `--blender PATH`. `--out PATH` puts the pictures
somewhere else. Or open the example's `.blend` (the script is in its Scripting tab) and press **Run Script**: it
reads `blender.json` next to the `.blend`. Edit `blender.json` and run again; the `.blend` does not
need rebuilding. `--set key.sub=value` changes one setting for one run (values are read as JSON,
list items by index; e.g. `--set frames.start=0 --set frames.end=10` to import only those frames).
`astrocanvas render --describe` lists every type below with its options.

For other Blender options, start Blender yourself; its options go before `--`:

```bash
blender -b --factory-startup <Blender options> --python <astrocanvas folder>/blender/blender_scene.py -- blender.json --render
```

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
| `look_at` | `location`, `look_at` |
| `orbit` | `target`, `dist`, `elev` (degrees above the xy plane), `az` (degrees from +x) |
| `views` | `views` (`name: [distance, [fade r0, r1]]`), `view` (one of them, or `track`), `direction`; for `track` (core-tracking camera along `Output/sequence.json` `camera_track`, which the pipeline computes with settings chosen from the data): `far`, `near`, and `form_value`, `zoom_snapshots`, `smooth_snapshots` to override the automatic settings. Without any of these keys: the automatic camera, see below |

**Automatic camera.** The pipeline stores a target and distance for every frame in `Output/sequence.json` (`auto_camera`).
A `views` camera uses them when none of `views`, `far`, `near`, `keyframes`, `form_value`, `zoom_snapshots`,
`smooth_snapshots` is set, and so does a `blender.json` without a `camera`. Optional keys:

| Key | Default | Meaning |
|---|---|---|
| `zoom` | `1` | times the automatic distance: `2` = twice as far, `0.5` = half as far |
| `track` | from the keys above | `"auto"` or `"core"` (the core-following camera) forces one of the two |
| `direction`, `fov` | `[1, 0.75, 0.6]`, `35` | where the camera looks from, vertical field of view in degrees |
| `fade_ratio` | `0.3` | width of the soft edge for materials with `"fade": "camera"` |

The web page reads the same keys except `fade_ratio`, which its export writes.

#### Camera keyframes

`camera.keyframes` of a `views` camera (Blender and the page) replaces the automatic or tracking path
with your own list. The page's **Camera keyframes** table writes them for you.

```json
"camera": {
  "type": "views",
  "views": {"full": 165, "inner": 2.6},
  "keyframes": [
    {"frame": 0, "view": "full"},
    {"frame": 20, "distance": 40, "direction": [1, 0.5, 0.4], "follow": "core"},
    {"frame": 28, "view": "inner"}
  ]
}
```

| Key | Default | Meaning |
|---|---|---|
| `frame` | (needed) | Blender frame (the position of the snapshot in the run) |
| `view` or `distance` | (one is needed) | a name from `views`, or a camera distance |
| `direction` | the camera's `direction` | where the camera looks from |
| `follow` | `"core"` for a view called `inner`, else `"origin"` | aim at the moving target of that frame, or at the box centre |

Between two keyframes the distance changes at a steady rate of zoom, and the direction and target move smoothly.

All take `lens` (mm) or `fov` (vertical, degrees), `clip_start` and `clip_end`. A `views` camera also sets the fade sphere that an `amr_level_bands` material with `"fade": "camera"` uses.

### `objects`

| `type` | What it imports | Keys |
|---|---|---|
| `volume` | the VDB sequence in `Output/` (one object per AMR level for level exports) | `material` |
| `mesh_sequence` | per-frame meshes from `Output/<object>/<object>_NNNN.h5` | `object`: the name of a surface or particles object in pipeline.json's `export.objects` (default: this object's name), `material`, `fragments` (`particle_fragments` options plus their own `material`) |
| `glass_bands` | the VDB sequence as glass-like shells (`glass_bands.py`) | `layers` (per field: `color`, `gain`, `fade_faces`, `width`, `enabled`), `tone`, `live`, `fade`, `absorption`, `samples`, `render` (`none` / `live` / `composite`), `reuse_layers`, `render_dir`, `prefix` |
| `field_lines` | the magnetic field lines of a pipeline `lines` object, as glowing tubes | `object` (default `B_lines`), `sets` (list, or `{set: {radius, bmin, bmax}}` for the look), `frames_per_snapshot`, `scale`, `strength`, `radius_scale`, `resolution`, `colors` (`[[0-1, [r, g, b]], ...]` over log \|B\|), `opacity`, `fade` (`[r0, r1]` or `"camera"`), `fade_center`, `r_bands`, `min_separation`, `density` (the page's export writes these) |

Every object takes `"enabled": false` to leave it out.

### Materials

| `type` | Look | Keys |
|---|---|---|
| `amr_level_bands` | Gaussian bands in log density across AMR levels. Bands are automatic from the data in the sidecars (or `emission_bands` in pipeline.json); override with `levels`, `count`, `width`, `cmap`, `cmap_range`, `cmap_start` (where on the colour map the range begins, default `0.15`; the web page `0`), `amplitude` (`{"base", "slope"}`) | `fade` (`[r0, r1]` or `"camera"`), `fade_center`, `absorption`, `blend`, `object` (export object to take the bands from) |
| `lit_dust` | gas as dust that scatters and blocks light, lit by a star at the core and by the `lights`; only for `volume` objects. See [Cinematic look](#cinematic-look) | `opacity`, `contrast`, `glow`, `star`, `res`, `detail` and more |
| `glow_gas` | emitting volume, coloured by a palette | `densities` (`{grid: weight}`), `glow`, `color`, `attribute`, `log10`, `palette` |
| `glow_surface` | Principled surface coloured and glowing by a palette | `attribute`, `log10`, `palette`, `melt` (attribute: solid → melt), `solid_glow`, `melt_glow`, `rough_solid`, `rough_melt`, or without `melt`: `roughness`, `glow`; `specular`, `speckle_scale` |

`palette` is a name from `palettes` or an inline `{"range", "stops"}`. Every material takes `name`.

### `lights` and `world`

Each light takes `type` (`SUN`, `POINT`, `AREA`, ...), `name`, `energy`, `color`, `angle` (sun: apparent size in radians),
`rotation_deg` and `location`. `world` is the background: `color`, `strength` and `stars`.

### `render`

`engine`, `device` (GPU falls back to CPU), `samples`, `denoise`, `volume_bounces`, `max_bounces`,
`transparent_max_bounces`, `volume_step_rate`, `volume_max_steps` (Blender 5: also switches on
biased ray marching), `view_transform`, `look`, `exposure` (stops), `bloom` (a soft glow around bright parts, `0` to `1`), `resolution`, `resolution_percentage`, `filepath`.

## Looks

One file can hold several looks. `looks.<name>` lists only the settings that differ, and `look` picks one:

```json
"look": "cinematic",
"looks": {
  "cinematic": {
    "objects": {"density": {"material": {"type": "lit_dust", "opacity": 1.33}}},
    "lights": [{"type": "SUN", "energy": 1.8, "color": [0.27, 0.58, 1.0], "rotation_deg": [63.8, 0, -116.6]}],
    "world": {"stars": 1.0},
    "render": {"look": "AgX - High Contrast", "bloom": 0.2}
  }
}
```

`--set look=null` renders the settings without a look, `--set look=cinematic` picks one. Other `--set` values
change the picked look. The web page ignores looks: it always draws the plain settings.

### Cinematic look

Star Formation uses `lit_dust` by default. It is made for beauty, not for reading values: the shapes of the gas come
from the data, but the light, the glow and the background stars do not. For values use the web page, or `look: null`
for the density bands.

Blender merges the AMR levels into one grid around the camera's target, the first time it shows a frame (a few seconds),
and keeps it in `Output/<object>_view/` (about 30 MB per frame at `res` 320). You can delete that folder at any time.
It needs the `openvdb` module that comes with Blender.

| Key | Default | Meaning |
|---|---|---|
| `opacity` | `1.33` | how much light the thick gas in view blocks; higher is darker. The same at every zoom |
| `contrast` | `1.2` | how much more dense gas blocks than thin gas |
| `glow`, `glow_color` | `0.07`, orange | warm light of dense gas near the core |
| `star` | see below | the light at the core, or `null` for none: `power`, `color`, `size`, `hole` (gas cleared around it) and `density` `[a, b]`: it switches on while log10 of the highest density goes from `a` to `b` (default: always on) |
| `extinction`, `color` | reddish dust | how strongly red, green and blue are blocked; the share that is scattered on |
| `anisotropy` | `0.35` | above 0, gas in front of a light shines |
| `res`, `detail` | `320`, `0.35` | cells along the merged grid; sharpening (`0`: exactly the data) |
| `edge`, `glow_contrast`, `glow_max`, `glow_radius`, `max_opacity`, `field` | | fine tuning, see `astrocanvas/blender/dust.py` |

## Adding a type

How the file is turned into a scene: [Blender internals](Internals.md).

The builders are plain functions in `astrocanvas/blender/scene.py`, registered in `CAMERAS`,
`OBJECTS` and `MATERIALS`. A new look that needs code goes there once, and every example can then
use it from JSON.
