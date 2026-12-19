# Setting up Animation

*Covers `blender/mesh.py`, `blender/volume.py`, and `blender/camera.py`.*

Once backend data has been exported, the `blender/` modules turn it into animated Blender objects.

- **HDF5** (`.h5` / `.hdf5`) is used for particle and surface animations.
- **OpenVDB** (`.vdb`) is used for volume animations.
- In normal use `blender_scene.py` calls these for you from `blender.json`.

## Mesh animation

### ```setup_mesh_animation(frames_data, object=None, scale=None, target_size=200, center=False, material=None) -> bpy.types.Object```

Registers a frame-change handler that rebuilds one Blender mesh object from a time series of particle or surface frames.

| Param | Default | Meaning |
|---|---|---|
| `frames_data` | — | One `SPHParticleData`, one `SurfaceData`, or a list of either type. |
| `object` | `None` | Existing `bpy.types.Object` or object name string. If a name is given and no object exists yet, a new mesh object is created. |
| `scale` | `None` | Fixed coordinate scale applied on every frame. |
| `target_size` | `200` | Used only when `scale` is `None`; auto-computes a scale from the first frame's extent. |
| `center` | `False` | Recenter coordinates/vertices around their mean on each frame update. |
| `material` | `None` | Optional material assigned to the object. |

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

### ```setup_volume_animation(vdb_folder, object_name="Volume", material=None, suppress_vdb_warnings=True, start_frame=0, end_frame=None)```

Imports a VDB time series. With a `sequence.json` in the folder (every AstroCanvas export), each stream (one AMR level, one particle export) becomes one volume object that plays its numbered files as a Blender VDB sequence. Older exports with `frame_*` folders import as one collection per frame, with per-frame visibility keyframes.

| Param | Default | Meaning |
|---|---|---|
| `vdb_folder` | — | An export folder with `sequence.json`, or (older exports) a flat VDB sequence or `frame_*` subfolders. |
| `object_name` | `"Volume"` | Prefix for each created Blender volume object name. |
| `material` | `None` | A material assigned through `blender.objects.set_object_shader`, or a callable `material(obj, meta, frame) -> Material` that builds one per object from its sidecar metadata. For sequences, a callable with a `for_sequence(obj, {frame: meta})` method (e.g. `amr_level_band_material(...)`) builds one material per stream and keyframes the per-frame values as object properties. |
| `suppress_vdb_warnings` | `True` | Temporarily silences terminal warnings emitted by Blender/OpenVDB while each VDB file is imported. |

### Layouts

1. **Stream sequences (current exports)** — `sequence.json` plus one folder per stream, `<stream>/<stream>_NNNN.vdb`. One object per stream: `volume.is_sequence` is on, with `frame_start`, `frame_offset` and `frame_duration` set so file N shows on scene frame N. Frames inside a stream's range that have no file (unfilled gaps) are hidden with keyframes.
2. **Flat sequence (older)** — `.vdb` files directly under `vdb_folder`, one file per frame.
3. **Partitioned sequence (older)** — `frame_*/` subfolders, each containing one or more `.vdb` files for that frame.

The methodology below is the one for the older layouts.

### Methodology

For each detected frame:

1. A Blender collection named `frame_{NNN}` is created.
2. Every `.vdb` file for that frame is imported through Blender's native `bpy.ops.object.volume_import` path, then moved into the frame collection.
3. The `.vdb.json` sidecar is stored on the object as the custom property `astrovis_meta` (read it with `json.loads(obj["astrovis_meta"])`), and the material is assigned (or built from that metadata).
4. Visibility is keyframed so those objects are hidden before the frame, visible on their frame, then hidden again immediately after.

This means the full sequence exists in the scene at once, with playback driven purely by hide/unhide keyframes.

When `suppress_vdb_warnings=True`, AstroCanvas temporarily captures terminal stderr during the operator call, suppresses only the repeated warning `unsupported VDB file format ... got version 225`, and replays any other diagnostics. If stderr capture is unavailable in the current Blender environment, AstroCanvas falls back to the normal unsuppressed operator call.

AstroCanvas also resets imported VDB objects back to zero location and zero rotation after the operator import so the result does not depend on the current 3D cursor or add-object orientation settings. If Blender's native operator does not return exactly one new volume object, AstroCanvas falls back to direct `bpy.data.volumes` creation for compatibility.

```python
from astrocanvas.blender.volume import setup_volume_animation

frames = setup_volume_animation("path/to/vdb_frames/", object_name="Gas", material=gas_material)
# frames == {frame_number: [volume objects]}

# AMR levels exported by a pipeline with load.layout "levels": one band material per level,
# blended into its neighbours using the level boxes from the sidecars
from astrocanvas.blender.material import amr_level_band_material, log_band_amplitudes
centers = [-1.0, 0.4, 2.0, 4.2, 6.2]
setup_volume_animation("Output", material=amr_level_band_material(
    centers, widths=0.09, amplitudes=log_band_amplitudes(centers), fade=(22, 48)))
```

### Known limitations

- All frame objects remain loaded simultaneously, so memory usage scales with the total frame count and number of partitions.
- VDB objects keep the world coordinates written by the exporter (`scale` / `normalize` in the backend); there is no auto-scaling on import.

## Core-tracking camera

For AMR level exports (a `volume` layer on data loaded with `layout: "levels"`), each level sidecar stores the
position of the densest gas (`extra["core"]`, from `field_ops.find_core`). After the snapshot loop the pipeline turns
those positions into one camera track for the whole run and writes it into `sequence.json` (`camera_track`, from
`backend/calculate/camera_path.py`; plain Python, no Blender): the camera starts on the whole cloud and flies in to
follow the core once it forms. Its settings are chosen from the data; the WebGL viewer's auto camera reads the same
track, so both move the same way.

### ```read_camera_track(folder, override=None) -> dict``` (`astrocanvas.backend.calculate.camera_path`)

| Param | Default | Meaning |
|---|---|---|
| `folder` | — | Pipeline output folder (with `sequence.json`). |
| `override` | `None` | Any of `form_value` (peak at which the core counts as formed; log10 density for a log export), `zoom_snapshots` (length of the fly-in), `smooth_snapshots` (path smoothing), in snapshots. Given, the track is computed again from the stored cores. |

Returns `{"form_value", "zoom_snapshots", "smooth_snapshots", "auto", "formed_frame", "frames": {frame: {"target", "progress"}}}`,
where `progress` goes from 0 (looking at the box centre) to 1 (locked on the core), and `auto` lists the settings chosen from the data.

### ```setup_core_tracking_camera(track, far=(165.0, (22.0, 48.0)), near=(2.6, (0.9, 1.6)), direction=(1.0, 0.75, 0.6), zoom=True, camera=None) -> dict```

Keyframes the scene camera (or `camera`) along a track `{frame: {"center", "progress"}}`. `far` and `near` are `(camera distance, (fade r0, fade r1))`
before formation and once locked on; with `zoom=True` both are interpolated in log space while the camera locks on,
with `zoom=False` the camera keeps the `far` distance and only re-aims. The camera looks along `-direction`. The clip
start follows the distance, and Eevee's volumetric range follows it through a frame-change handler.

Returns `{frame: (center, (r0, r1))}`, to pass as `frame_fade` to `amr_level_band_material`, so the fade sphere moves with the camera.

```python
from astrocanvas.blender.scene_manager import SceneManager
from astrocanvas.backend.calculate.camera_path import read_camera_track
from astrocanvas.blender.camera import setup_core_tracking_camera
from astrocanvas.blender.volume import setup_volume_animation
from astrocanvas.blender.material import amr_level_band_material, log_band_amplitudes

scene = SceneManager()
scene.set_camera(location=(165, 0, 0), look_at=(0, 0, 0))
track = {f: {"center": t["target"], "progress": t["progress"]} for f, t in read_camera_track("Output")["frames"].items()}
frame_fade = setup_core_tracking_camera(track, far=(165, (22, 48)), near=(2.6, (0.9, 1.6)))

centers = [-1.0, 0.4, 2.0, 4.2, 6.2]
setup_volume_animation("Output", object_name="Star_Formation", material=amr_level_band_material(
    centers, amplitudes=log_band_amplitudes(centers), fade=(22, 48), frame_fade=frame_fade))
```

`Example/Star_Formation/blender.json` sets up the same scene without code (camera type `views`, material type `amr_level_bands`, see [Blender scene settings](blender_json.md)).

## Magnetic field lines

### ```import_field_lines(output_dir, object_name="B_lines", sets=None, frame_start=0, frames_per_snapshot=1.0, scale=100.0, radius_scale=1.0, resolution=6, strength=6.0, collection=None, name_prefix="BField") -> dict```

One glowing tube object per line set (Cloud, Core, Disk) that the pipeline wrote (a `lines` object of `pipeline.json`: `Output/B_lines/B_lines_NNNN.h5`). Blender only draws them. Returns `{set id: object}`.

- **output_dir**, **object_name**: the pipeline's output folder and the `lines` object's name.
- **sets**: set ids or names to import (default: all), or `{set id: {"radius", "bmin", "bmax"}}` to also set each set's look: tube radius in units of the set's R (default 0.003) and |B| colour range (default the 5th–99th percentile over all frames).
- **frame_start**, **frames_per_snapshot**: Blender frame of pipeline frame 0, and Blender frames between pipeline frames. The lines still move smoothly with 2, 4, ... frames per snapshot.
- **scale**: Blender units per code unit (Star Formation: 100, so the box is -50..50).
- **radius_scale**, **resolution**, **strength**: tube thickness factor, tube sides, emission strength.

### Methodology

The pipeline's `field_lines` step follows the same lines through the snapshots (`backend/calculate/field_lines.LineTracker`): each line's seed point is carried with the gas velocity from one snapshot to the next (field lines are frozen into the gas in ideal MHD), the line is traced again from there, and every line is resampled to a fixed number of points with its seed in the middle. The importer turns that into one mesh of polylines per set that stores, for each snapshot k, the positions (`P_k`), the normalised log |B| (`B_k`) and whether the line exists (`A_k`). A Geometry Nodes modifier mixes them by the scene frame with hat weights between neighbouring snapshots, drops lines that do not exist, makes tubes whose radius follows "exists" (new lines grow in, ending lines shrink away) and passes |B| to an emission material (`bnorm` attribute, the viewer's blue-cyan-yellow-white map). Nothing runs in Python at render time, so command-line renders need nothing extra. Works in Blender 4.2 and 5.x.

```python
import_field_lines("Example/Star_Formation/Output", "B_lines", sets=["cloud", "core"], frames_per_snapshot=1)
```

In `blender.json` this is an object of type `field_lines` (`objects.field_lines` in `Example/Star_Formation/blender.json`, off by default).

## See also

- [`Volume_Data`](../Pipeline/Volume_Data.md) — how grid data is loaded and exported to VDB
- [`Node_and_shading`](Node_and_shading.md) — assigning materials and adding Geometry Nodes effects after import
