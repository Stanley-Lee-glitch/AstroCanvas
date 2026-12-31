# Setting up Animation

*Covers `astrocanvas/blender/mesh.py`, `astrocanvas/blender/volume.py`, and `astrocanvas/blender/camera.py`.*

Once backend data has been exported, the `blender/` modules turn it into animated Blender objects.

- **HDF5** (`.h5` / `.hdf5`) is used for particle and surface animations.
- **OpenVDB** (`.vdb`) is used for volume animations.
- In normal use `astrocanvas render` calls these for you from `blender.json`.

## Mesh animation

### ```setup_mesh_animation(frames_data, object=None, scale=None, target_size=200, center=False, start_frame=0, end_frame=None, material=None) -> bpy.types.Object```

Registers a frame-change handler that rebuilds one Blender mesh object from a time series of particle or surface frames.

| Param | Default | Meaning |
|---|---|---|
| `frames_data` | — | One `SPHParticleData`, one `SurfaceData`, or a list of either type. |
| `object` | `None` | Existing `bpy.types.Object` or object name string. If a name is given and no object exists yet, a new mesh object is created. |
| `scale` | `None` | Fixed coordinate scale applied on every frame. |
| `target_size` | `200` | Used only when `scale` is `None`; auto-computes a scale from the first frame's extent. |
| `center` | `False` | Recenter coordinates/vertices around their mean on each frame update. |
| `material` | `None` | Optional material assigned to the object. |
| `start_frame`, `end_frame` | `0`, `None` | Only show these frames. |

### Methodology

- If `frames_data` contains **particles**, the mesh's vertex count is resized as needed, point positions are rewritten every frame, and every field in `frame.fields` is exposed as a Blender `FLOAT` / `POINT` attribute.
- If `frames_data` contains a **surface**, the mesh is fully rebuilt every frame from `vertices` and `faces`.
- Animation is driven by a `bpy.app.handlers.frame_change_post` callback rather than baked keyframes.
- Re-registering animation for the same object replaces the old handler via `remove_existing_handler`, so repeated calls do not stack duplicate callbacks.

```python
from astrocanvas.blender.mesh import setup_mesh_animation

setup_mesh_animation(surface_frames, object="ShockSurface", target_size=150)
```

### Known limitations

- Auto-scaling uses the **first frame only**. If the object's physical extent changes significantly later, the rendered size will drift relative to the original target.
- `center=True` recenters each frame independently, which is useful for inspection but removes absolute motion through the scene.

## Volume animation

### ```setup_volume_animation(vdb_folder, material=None, start_frame=0, end_frame=None)```

Imports the VDB streams listed in the folder's `sequence.json` (written by every `astrocanvas run`): each stream
(one AMR level, one volume export object) becomes one volume object that plays its numbered files
`<stream>/<stream>_NNNN.vdb` as a Blender VDB sequence, with `frame_start`, `frame_offset` and `frame_duration`
set so file N shows on scene frame N. Frames inside a stream's range that have no file (unfilled gaps) are hidden
with keyframes. The first sidecar is stored on the object as `astrocanvas_meta` (read it with
`json.loads(obj["astrocanvas_meta"])`). Returns `{frame: [volume objects]}`.

| Param | Default | Meaning |
|---|---|---|
| `vdb_folder` | — | The pipeline's output folder (with `sequence.json`). |
| `material` | `None` | A `bpy` Material for every object, or a callable `material(obj, {frame: sidecar}) -> Material` that builds one per object (e.g. `amr_level_band_material(...)`, which keyframes the per-frame level boxes and fade as object properties). |
| `start_frame`, `end_frame` | `0`, `None` | Only import these frames. |

```python
from astrocanvas.blender.volume import setup_volume_animation
from astrocanvas.blender.material import amr_level_band_material
from astrocanvas.backend.export.bands import read_emission_bands

# AMR levels exported by a pipeline with loading.layout "levels": the backend's band list,
# drawn per level and blended into its neighbours using the level boxes from the sidecars
bands = read_emission_bands("Output")["bands"]
frames = setup_volume_animation("Output", material=amr_level_band_material(bands, fade=(22, 48)))
```

### Known limitations

- VDB objects keep the world coordinates written by the exporter (`export.space` in pipeline.json); there is no auto-scaling on import.

## Automatic camera

`astrocanvas/backend/calculate/auto_camera.py` chooses where to look and how close, for any volume, with no settings:

1. **Per snapshot** (`volume_ladder`, stored as the frame fact `focus`): spheres shrinking onto the mass
   ([Power et al. 2003](../References.md#power-2003)), and spheres growing
   from the densest point. Each sphere gets a value for the detail seen in it: how much the logarithm of the projected
   brightness varies, at four scales, along x, y and z. Spheres too small for the grid are marked down.
2. **Per run** (`sequence_auto_camera`): the path through those spheres with the most detail, where zooming and panning
   have a price, then smoothed.

The result is `auto_camera` in `sequence.json`: per frame the `target` and `view`, half the height the camera should see.
The distance is `view / tan(fov / 2)`, times `camera.zoom`. `camera_mode(camera)` decides between this camera and the
hand-set one (see [blender.json](blender_json.md#camera)).

It frames the main structure. With several separate objects (two jets, say) it may choose one of them, and very coarse
grids stay wide; set `zoom` or `views` there. Glass-shell volumes do not get an automatic camera.

## Core-tracking camera

For AMR level exports (a `volume` object on data loaded with `layout: "levels"`), each level sidecar stores the
position of the densest gas (`extra["core"]`, from `field_ops.find_core`). After the snapshot loop the pipeline turns
those positions into one camera track for the whole run and writes it into `sequence.json` (`camera_track`, from
`astrocanvas/backend/calculate/camera_path.py`; plain Python, no Blender): the camera starts on the whole cloud and flies in to
follow the core once it forms. Its settings are chosen from the data; the web page's **Moving camera** reads the same
track, so both move the same way.

### ```read_camera_track(folder, override=None) -> dict``` (`astrocanvas.backend.calculate.camera_path`)

| Param | Default | Meaning |
|---|---|---|
| `folder` | — | Pipeline output folder (with `sequence.json`). |
| `override` | `None` | Any of `form_value` (peak at which the core counts as formed; log10 density for a log export), `zoom_snapshots` (length of the fly-in), `smooth_snapshots` (path smoothing), in snapshots. Given, the track is computed again from the stored cores. |

Returns `{"form_value", "zoom_snapshots", "smooth_snapshots", "auto", "formed_frame", "frames": {frame: {"target", "progress"}}}`,
where `progress` goes from 0 (looking at the box centre) to 1 (locked on the core), and `auto` lists the settings chosen from the data.

### ```setup_core_tracking_camera(track, far=(165.0, (22.0, 48.0)), near=(2.6, (0.9, 1.6)), direction=(1.0, 0.75, 0.6), zoom=True, fade_ratio=0.3, camera=None) -> dict```

Keyframes the scene camera (or `camera`) along a track `{frame: {"center", "progress"}}`. `far` and `near` are `(camera distance, (fade r0, fade r1))`
before formation and once locked on (a track with its own `"distance"` per frame, like the automatic camera's, uses that instead); with `zoom=True` both are interpolated in log space while the camera locks on,
with `zoom=False` the camera keeps the `far` distance and only re-aims. The camera looks along `-direction`. The clip
start follows the distance, and Eevee's volumetric range follows it through a frame-change handler.

Returns `{frame: (center, (r0, r1))}`, to pass as `frame_fade` to `amr_level_band_material`, so the fade sphere moves with the camera.

```python
from astrocanvas.blender.scene import set_camera
from astrocanvas.backend.calculate.camera_path import read_camera_track
from astrocanvas.blender.camera import setup_core_tracking_camera
from astrocanvas.blender.volume import setup_volume_animation
from astrocanvas.blender.material import amr_level_band_material
from astrocanvas.backend.export.bands import read_emission_bands

set_camera((165, 0, 0), (0, 0, 0))
track = {f: {"center": t["target"], "progress": t["progress"]} for f, t in read_camera_track("Output")["frames"].items()}
frame_fade = setup_core_tracking_camera(track, far=(165, (22, 48)), near=(2.6, (0.9, 1.6)))

bands = read_emission_bands("Output")["bands"]
setup_volume_animation("Output", material=amr_level_band_material(bands, fade=(22, 48), frame_fade=frame_fade))
```

`Example/Star_Formation/blender.json` sets up the same scene without code (camera type `views`, material type `amr_level_bands`, see [Blender scene settings](blender_json.md)).

## Magnetic field lines

### ```import_field_lines(output_dir, object_name="B_lines", sets=None, frame_start=0, frames_per_snapshot=1.0, scale=None, radius_scale=1.0, resolution=6, strength=6.0, collection=None, name_prefix="BField", r_bands=None, min_separation=0.0, density=1.0, colors=None, opacity=1.0, fade=None, fade_center=(0, 0, 0), frame_fade=None) -> dict```

One glowing tube object per line set that the pipeline wrote with a `lines` object (`Output/B_lines/B_lines_NNNN.h5`). The `field_lines` step makes one set, `unified`. Blender only draws them. Returns `{set id: object}`.

- **output_dir**, **object_name**: the pipeline's output folder and the `lines` object's name.
- **sets**: set ids or names to import (default: all), or `{set id: {"radius", "bmin", "bmax"}}` to also set each set's look: tube radius as a fraction of the distance to the camera, so lines look equally thick at any zoom (default 0.0006), and |B| colour range (default the 5th–99th percentile over all frames).
- **frame_start**, **frames_per_snapshot**: Blender frame of pipeline frame 0, and Blender frames between pipeline frames. The lines still move smoothly with 2, 4, ... frames per snapshot.
- **scale**: Blender units per code unit. Default: the `export.space` rule of the pipeline run, stored in the files, so the lines line up with the run's volumes.
- **radius_scale**, **resolution**, **strength**: tube thickness factor, tube sides, emission strength.
- **colors**, **opacity**, **fade**, **fade_center**, **frame_fade**: the look of the web page: colour stops over log |B|, opacity, and the soft sphere outside which lines disappear.
- **r_bands**, **min_separation**, **density**: which lines to draw: ranges of line scale, the smallest gap between lines, and the share of lines kept. The page's export writes them so that Blender draws the lines the page showed.

### Methodology

The pipeline's `field_lines` step follows the same lines through the snapshots (`astrocanvas/backend/calculate/field_lines.UnifiedLineTracker`): each line's seed point is carried with the gas velocity from one snapshot to the next (field lines are frozen into the gas in ideal MHD), the line is traced again from there, and every line is resampled to a fixed number of points with its seed in the middle. The importer turns that into one mesh of polylines per set that stores, for each snapshot k, the positions (`P_k`), the normalised log |B| (`B_k`) and whether the line exists (`A_k`). A Geometry Nodes modifier mixes them by the scene frame with hat weights between neighbouring snapshots, drops lines that do not exist, makes tubes whose radius follows "exists" (new lines grow in, ending lines shrink away) and passes |B| to an emission material (`bnorm` attribute, the viewer's blue-cyan-yellow-white map). Nothing runs in Python at render time, so command-line renders need nothing extra. Works in Blender 4.2 and 5.x.

```python
import_field_lines("Output", "B_lines", frames_per_snapshot=1)
```

In `blender.json` this is an object of type `field_lines` (`objects.field_lines` in `Example/Star_Formation/blender.json`, off by default).

## See also

- [`Volume_Data`](../Pipeline/Volume_Data.md) — how grid data is loaded and exported to VDB
- [`Node_and_shading`](Node_and_shading.md) — assigning materials and adding Geometry Nodes effects after import
