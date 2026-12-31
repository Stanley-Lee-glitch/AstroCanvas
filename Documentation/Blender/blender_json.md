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
  "render": {"engine": "CYCLES", "samples": 64, "view_transform": "Standard", "resolution": [1920, 1080], "resolution_percentage": 50}
}
```

Keys starting with `_` are comments. Paths are relative to `blender.json`. The objects are built
in the order they are listed, after the camera.

### `camera`

| `type` | Keys |
|---|---|
| `look_at` | `location`, `look_at` |
| `orbit` | `target`, `dist`, `elev` (degrees above the xy plane), `az` (degrees from +x), optional `follow` (`object`, `smooth_frames`, `margin`, `min_dist`, `max_dist`, `percentile`, `max_step`: the largest move between two frames, as a share of the distance, 0.01) |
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
| `volume` | the VDB sequence in `Output/` (one object per AMR level for level exports) | `object`: the name of a volume object in pipeline.json (default: every volume), `material`, `prep` (merge the levels into one grid, for `lit_dust`; see [Volume prep](#volume-prep)) |
| `mesh_sequence` | per-frame meshes from `Output/<object>/<object>_NNNN.h5` | `object`: the name of a surface or particles object in pipeline.json's `export.objects` (default: this object's name), `material`, `fragments` (`particle_fragments` options plus their own `material`) |
| `glass_bands` | the VDB sequence as glass-like shells (`glass_bands.py`) | `object` (as for `volume`), `layers` (per field: `color`, `gain`, `fade_faces`, `mode`, `level`, `width`, `enabled`), `tone`, `live`, `fade`, `absorption`, `samples`, `render` (`none` / `live` / `composite`), `reuse_layers`, `render_dir`, `prefix` |
| `field_lines` | the magnetic field lines of a pipeline `lines` object, as glowing tubes | `object` (default `B_lines`), `sets` (list, or `{set: {radius, bmin, bmax}}` for the look), `frames_per_snapshot`, `scale`, `strength`, `radius_scale`, `resolution`, `colors` (`[[0-1, [r, g, b]], ...]` over log \|B\|), `opacity`, `fade` (`[r0, r1]` or `"camera"`), `fade_center`, `r_bands`, `min_separation`, `density` (the page's export writes these) |

Every object takes `"enabled": false` to leave it out.

### Materials

| `type` | Look | Keys |
|---|---|---|
| `amr_level_bands` | Gaussian bands in log density across AMR levels. Bands are automatic from the data in the sidecars (or `emission_bands` in pipeline.json); override with `levels`, `count`, `width`, `cmap`, `cmap_range`, `cmap_start` (where on the colour map the range begins, default `0.15`; the web page `0`), `amplitude` (`{"base", "slope"}`) | `fade` (`[r0, r1]` or `"camera"`), `fade_center`, `absorption`, `blend`, `object` (export object to take the bands from) |
| `lit_dust` | gas as dust that scatters and blocks light, lit by the `lights`; only for `volume` objects with `prep`. See [Lit dust](#lit-dust) | `opacity`, `contrast`, `glow`, `lines` and more |
| `glow_gas` | emitting volume, coloured by a palette | `densities` (`{grid: weight}`) and `glow` (each a number, or `[[hours, value], ...]` over time), `color`, `anisotropy`, `attribute`, `log10`, `palette`, `wisps` (thins the gas into wisps: `scale` per length unit, `range` and `density` of the noise, `drift` per frame) |
| `glow_surface` | Principled surface coloured and glowing by a palette | `attribute`, `log10`, `palette`, `melt` (attribute: solid → melt), `solid_glow`, `melt_glow` (a number, or in Blender and the page's cinematic mode `[[hours, value], ...]` over time), `rough_solid`, `rough_melt`, or without `melt`: `roughness`, `glow`; `specular`, `speckle_scale`; `relief` (bumps: `scale` per length unit, `height`); `follow`: prefix of a [`flow_coordinates`](../Pipeline/pipeline_json.md) step, so that speckle and bumps move with the matter (`speckle_scale` is then per length unit) |

`palette` is a name from `palettes` or an inline `{"range", "stops"}`. `"interpolation"` says how Blender mixes neighbouring stops: `"EASE"` (default, as on the web page) or another colour ramp mode of Blender, such as `"B_SPLINE"` or `"LINEAR"`. Every material takes `name`.

### `lights` and `world`

Each light takes `type` (`SUN`, `POINT`, `AREA`, ...), `name`, `energy`, `color`, `angle` (sun: apparent size in radians),
`rotation_deg` and `location`. The type `internal_star` is a star at the core of a `volume` with `prep`: it follows the core and is
as bright in the picture at every zoom. It takes `power`, `color`, `size` and `hole` (`[empty, full]`: the gas it has cleared), both as fractions of the
view radius, `switch_on` (`[a, b]`: it switches on while log10 of the highest density goes from `a` to `b`; default: always on), `disc` (brightness of
the star itself; `0`: only its light is seen) and `object` (which volume, default: the first). `world` is the background: `color`, `strength` and `stars`.

### `render`

`engine`, `device` (`GPU`: the kind chosen in Blender's preferences, else CUDA, OptiX, HIP, Metal or oneAPI, whichever is found first, and the CPU with a warning if there is none; `CUDA`, `OPTIX`, `HIP`, `METAL` or `ONEAPI`: only that kind; `CPU`; the first lines of the output say which one is used), `samples`, `denoise`, `volume_bounces`, `max_bounces`,
`transparent_max_bounces`, `volume_step_rate`, `volume_max_steps` (Blender 5: also switches on
biased ray marching), `view_transform`, `look`, `exposure` (stops), `bloom` (a soft glow around bright parts, `0` to `1`), `streaks` (a cross on the brightest points, `0` to `1`), `resolution`, `resolution_percentage`, `filepath`.

## Looks

One file holds the scientific settings and one or more looks. `looks.<name>` lists only what differs, and `look` picks one:

```json
"look": "cinematic",
"looks": {
  "cinematic": {
    "extends": "cinematic_nebula",
    "objects": {"density": {"material": {"opacity": 0.9}}},
    "render": {"bloom": 0.3}
  }
}
```

`--set look=null` renders the plain settings (density bands, glass shells), `--set look=cinematic` picks a look. Other `--set` values
change the picked look. The web page ignores looks: it always draws the plain settings.

A look is made of five parts, each in its own file in `astrocanvas/blender/`:

| Part | In blender.json | File |
|---|---|---|
| Volume prep | `objects.<name>.prep` | `volume_prep.py` |
| Medium | `objects.<name>.material` | `media.py` |
| Lighting rig | `lights` | `lights.py` |
| Backdrop | `world` | `world.py` |
| Grade | `render`: `view_transform`, `look`, `exposure`, `bloom`, `streaks` | `compositor.py` |

### Presets

`"extends"` starts from a preset, so an example only writes what is special about it. Presets are files in `astrocanvas/blender/presets/`:

| Preset | For | Used by |
|---|---|---|
| `cinematic_nebula` | gas as dust in the light of a star, with fine threads and a cool light from behind | Star Formation, Strömgren |
| `cinematic_impact` | rock and vapour in hard sunlight | Planet Impact |

It can also be your own file (`"extends": "my_look.json"`, relative to blender.json), and a preset can extend another one. Settings are
merged: the plain ones, then the preset, then the look's own. Lists such as `lights` are replaced as a whole, and so is a material of another `type`.
A preset does not know the names of your objects, so it can hold `"by_type": {"volume": {...}}`, for every enabled object of that type.

Cinematic looks are for beauty, not for reading values: the shapes come from the data, but the light, the glow, the background stars
and the fine texture (`texture`, `wisps`, `relief`) do not.

### In-between frames

`"frames": {"in_between": 2}` renders two extra frames between every two snapshots, for a smooth video. The gas of both snapshots is
blended around the camera's target, and texture and light are added afterwards. This is not simulated motion: gas that moves far
between two snapshots fades from one place to the other. A missing snapshot is bridged the same way. It works when every enabled
object is a `volume` with a `prep` block. `--frames 100:120` still counts snapshots; the pictures are numbered on (snapshot 100 is
picture 300 with two in-between frames).

The blended frames come out a little darker and softer than the snapshots. Even out the brightness when you make the video, or it pulses faintly:

```bash
ffmpeg -framerate 30 -i Images/cinematic_%04d.png -vf deflicker=size=3:mode=am -pix_fmt yuv420p video.mp4
```

### Volume prep

A `volume` with a `prep` block (`{}` for the defaults) becomes one grid around the camera's target per frame. Blender makes it the first time it shows a frame
(6 s at `res` 320, 25 s with `texture`, on 4 CPU cores) and keeps it in `Output/<object>_view/`. You can delete that
folder at any time. It needs the `openvdb` module that comes with Blender.

| Key | Default | Meaning |
|---|---|---|
| `field` | the first | the density grid |
| `res`, `detail` | `320`, `0.35` | cells along the grid; sharpening (`0`: exactly the data) |
| `texture` | none | invented fine structure: `amount` (log10 density), `size` (largest cells, as a fraction of the view), `octaves`, `stretch` (above 0: threads along the gas streams), `warp` (bends all shapes), `seed` |
| `ionized` | none | `{"fraction", "warm", "hot"}`: grids of ion fractions, for the `lines` of `lit_dust` |
| `repeat` | none | only for a periodic box: the view reaches this many half box widths (`1.5`), and the box repeats beyond its sides, so the gas fills the background |
| `cutaway` | none | `{"direction": [x, y, z], "range": [a, b]}`: the gas fades out from `a` to `b` (in view radii) in that direction |

The texture stays continuous in a video. It is fixed in space around the camera's target, with the same random numbers in every frame. When the camera
zooms, larger cells fade out while smaller ones fade in, so nothing slides or jumps.

### Lit dust

| Key | Default | Meaning |
|---|---|---|
| `opacity` | `0.7` | how much light the thick gas in view blocks; higher is darker. The same at every zoom |
| `contrast` | `1.5` | how much more dense gas blocks than thin gas |
| `glow`, `glow_color` | `0.045`, orange | warm light of dense gas near the core |
| `extinction`, `color` | reddish dust | how strongly red, green and blue are blocked; the share that is scattered on |
| `anisotropy` | `0.35` | above 0, gas in front of a light shines |
| `lines` | none | light of ionized gas (needs `prep.ionized`): `{"hot" \| "warm" \| "front" \| "edges": {"color", "strength"}}` |
| `ionized_dust` | `0.03` | share of the dust that is left in ionized gas |
| `edge`, `glow_contrast`, `glow_max`, `glow_radius`, `max_opacity` | | fine tuning, see `astrocanvas/blender/media.py` |

## Adding a type

How the file is turned into a scene: [Blender internals](Internals.md).

The builders are plain functions, registered in `CAMERAS` and `OBJECTS` (`astrocanvas/blender/scene.py`)
and `MATERIALS` (`astrocanvas/blender/media.py`). A new look that needs code goes there once, and every example can then
use it from JSON.
