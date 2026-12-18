# Setting up Animation

*Covers `Blender_Import/high_level_import.py`, `Blender_Import/mesh_animation.py`, `Blender_Import/volume_animation.py`, and `Blender_Import/core_tracking.py`.*

Once backend data has been exported, the `Blender_Import` layer turns it into animated Blender objects.

- **HDF5** (`.h5` / `.hdf5`) is used for particle and surface animations.
- **OpenVDB** (`.vdb`) is used for volume animations.
- `setup_animation` is the high-level entry point that can import both in one call.

## High-level import

### ```setup_animation(data_path, object_material=None, scale=None, target_size=200, center=False, start_frame=0, end_frame=None, suppress_vdb_warnings=True) -> dict```

Scans a folder for any combination of HDF5 animation files and VDB volume sequences, then sets up everything it finds.

| Param | Default | Meaning |
|---|---|---|
| `data_path` | — | Folder containing exported animation data. |
| `object_material` | `None` | Dict `{object_name: bpy.types.Material or None}`. For HDF5, its keys restrict loading to these objects and each value is applied as that object's material. For VDB, the material is looked up by the object name parsed from the `.vdb` filenames (e.g. `Star_Formation` from `Star_Formation_frame_120_l0_b0.vdb`). Required in practice for volume rendering; optional for mesh objects. For AMR level exports (`layout="levels"`) and glass bands, call `setup_volume_animation` directly with a material builder instead. |
| `scale` | `None` | Fixed scale forwarded to mesh animation. |
| `target_size` | `200` | If `scale` is not given, mesh data is auto-scaled toward this size. |
| `center` | `False` | Forwarded to mesh animation to optionally recenter mesh/particle positions per frame. |
| `start_frame`, `end_frame` | `0`, `None` | Frame range to set up. |
| `suppress_vdb_warnings` | `True` | Hides repeated OpenVDB version warnings from the terminal during scripted VDB import. |

Returns:

```python
{
    "mesh": {object_name: bpy.types.Object, ...},
    "volume": [object_name, ...],
}
```

```python
from astrocanvas.api import setup_animation

setup_animation("path/to/exported_frames/", object_material={"Gas": my_material})
```

### Methodology

`setup_animation` performs two independent import passes:

1. **HDF5 pass** — every discovered file is read with `save_load_hdf5.load`, then every object inside it is registered through `setup_mesh_animation`.
2. **VDB pass** — if the folder also contains a valid VDB sequence, it is registered through `setup_volume_animation`.

For the HDF5 path, `scale=None` with a non-`None` `target_size` triggers a single auto-computed scale factor based on the largest loaded object's extent, so all imported mesh objects from that call share one consistent size convention.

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
from astrocanvas.api import setup_mesh_animation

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
| `material` | `None` | A material assigned through `Blender_Effect.object.set_object_shader`, or a callable `material(obj, meta, frame) -> Material` that builds one per object from its sidecar metadata. For sequences, a callable with a `for_sequence(obj, {frame: meta})` method (e.g. `amr_level_band_material(...)`) builds one material per stream and keyframes the per-frame values as object properties. |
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
3. The `.vdb.json` sidecar is stored on the object as the custom property `astrovis_meta` (read it with `get_vdb_metadata(obj)`), and the material is assigned (or built from that metadata).
4. Visibility is keyframed so those objects are hidden before the frame, visible on their frame, then hidden again immediately after.

This means the full sequence exists in the scene at once, with playback driven purely by hide/unhide keyframes.

When `suppress_vdb_warnings=True`, AstroCanvas temporarily captures terminal stderr during the operator call, suppresses only the repeated warning `unsupported VDB file format ... got version 225`, and replays any other diagnostics. If stderr capture is unavailable in the current Blender environment, AstroCanvas falls back to the normal unsuppressed operator call.

AstroCanvas also resets imported VDB objects back to zero location and zero rotation after the operator import so the result does not depend on the current 3D cursor or add-object orientation settings. If Blender's native operator does not return exactly one new volume object, AstroCanvas falls back to direct `bpy.data.volumes` creation for compatibility.

```python
from astrocanvas.api import setup_volume_animation

frames = setup_volume_animation("path/to/vdb_frames/", object_name="Gas", material=gas_material)
# frames == {frame_number: [volume objects]}

# AMR levels exported with export_volume_vdb_sequence(layout="levels"): one band material per level,
# blended into its neighbours using the level boxes from the sidecars
from astrocanvas.api import amr_level_band_material, log_band_amplitudes
centers = [-1.0, 0.4, 2.0, 4.2, 6.2]
setup_volume_animation("Output", material=amr_level_band_material(
    centers, widths=0.09, amplitudes=log_band_amplitudes(centers), fade=(22, 48)))
```

### Known limitations

- All frame objects remain loaded simultaneously, so memory usage scales with the total frame count and number of partitions.
- VDB objects keep the world coordinates written by the exporter (`scale` / `normalize` in the backend); there is no auto-scaling on import.

## Core-tracking camera

For AMR level exports (`export_volume_vdb_sequence(..., layout="levels")`), each level sidecar stores the
position of the densest gas (`extra["core"]`, from `field_ops.find_core`). These two functions turn that into
a camera that starts on the whole cloud and flies in to follow the core once it forms. The path itself comes from
`Backend/camera_path.py` (`core_track`, `auto_camera_path`; plain Python, no Blender), which the WebGL viewer's
auto camera uses as well, so both move the same way.

### ```compute_core_track(data_path, form_value=5.0, zoom_frames=20, smooth=2.0, home=(0,0,0), start_frame=None, end_frame=None) -> dict```

| Param | Default | Meaning |
|---|---|---|
| `data_path` | — | Export folder of the level VDBs (reads `sequence.json`, or `frame_XXXX/` folders of older exports). |
| `form_value` | `5.0` | The core counts as formed on the first frame whose peak (log10 density for a log export) reaches this value. |
| `zoom_frames` | `20` | Frames over which the camera eases from `home` onto the core. |
| `smooth` | `2.0` | Gaussian smoothing of the core path, in frames (0 = none). |
| `home` | `(0,0,0)` | Where the camera looks before anything has formed. |

Returns `{frame: {"center", "progress", "core", "max"}}`, where `progress` goes from 0 (looking at `home`) to 1 (locked on the core).

### ```setup_core_tracking_camera(track, far=(165.0, (22.0, 48.0)), near=(2.6, (0.9, 1.6)), direction=(1.0, 0.75, 0.6), zoom=True, camera=None) -> dict```

Keyframes the scene camera (or `camera`) along the track. `far` and `near` are `(camera distance, (fade r0, fade r1))`
before formation and once locked on; with `zoom=True` both are interpolated in log space while the camera locks on,
with `zoom=False` the camera keeps the `far` distance and only re-aims. The camera looks along `-direction`. The clip
start follows the distance, and Eevee's volumetric range follows it through a frame-change handler.

Returns `{frame: (center, (r0, r1))}`, to pass as `frame_fade` to `amr_level_band_material`, so the fade sphere moves with the camera.

```python
from astrocanvas.api import (SceneManager, compute_core_track, setup_core_tracking_camera,
                          setup_volume_animation, amr_level_band_material, log_band_amplitudes)

scene = SceneManager()
scene.set_camera(location=(165, 0, 0), look_at=(0, 0, 0))
track = compute_core_track("Output", form_value=5.0, zoom_frames=4, smooth=0.4)   # every 5th snapshot
frame_fade = setup_core_tracking_camera(track, far=(165, (22, 48)), near=(2.6, (0.9, 1.6)))

centers = [-1.0, 0.4, 2.0, 4.2, 6.2]
setup_volume_animation("Output", object_name="Star_Formation", material=amr_level_band_material(
    centers, amplitudes=log_band_amplitudes(centers), fade=(22, 48), frame_fade=frame_fade))
```

See `Example/Star_Formation/Star_Formation_Blender.py` for the full script.

## Magnetic field lines

### ```import_field_lines(viewer_dir, sets=None, frame_start=0, frames_per_snapshot=1.0, scale=100.0, radius_scale=1.0, resolution=6, strength=6.0, collection=None, name_prefix="BField") -> dict```

One glowing tube object per line set (Cloud, Core, Disk) of a built viewer folder (`Viewer/make_viewer.py bfield`). Returns `{set id: object}`.

- **viewer_dir**: folder with `data.json`, `view.json` and `data/lines_*.json`.
- **sets**: set ids or names to import (default: all).
- **frame_start**, **frames_per_snapshot**: Blender frame of the first viewer frame, and Blender frames between viewer frames. The lines still move smoothly with 2, 4, ... frames per snapshot.
- **scale**: Blender units per code unit (Star Formation: 100, so the box is -50..50).
- **radius_scale**, **resolution**, **strength**: tube thickness factor (on top of view.json `radius` x the set's R), tube sides, emission strength.

### Methodology

`make_viewer.py bfield` follows the same lines through the snapshots (`Backend/field_lines.track_line_sets`): each line's seed point is carried with the gas velocity from one snapshot to the next (field lines are frozen into the gas in ideal MHD), the line is traced again from there, and every line is resampled to a fixed number of points with its seed in the middle. The importer turns that into one mesh of polylines per set that stores, for each snapshot k, the positions (`P_k`), the normalised log |B| (`B_k`) and whether the line exists (`A_k`). A Geometry Nodes modifier mixes them by the scene frame with hat weights between neighbouring snapshots, drops lines that do not exist, makes tubes whose radius follows "exists" (new lines grow in, ending lines shrink away) and passes |B| to an emission material (`bnorm` attribute, the viewer's blue-cyan-yellow-white map). Nothing runs in Python at render time, so command-line renders need nothing extra. Works in Blender 4.2 and 5.x.

```python
import_field_lines("Example/Star_Formation/Viewer", sets=["cloud", "core"], frames_per_snapshot=1)
```

See `Example/Star_Formation/Star_Formation_BField_Blender.py`.

## See also

- [`Volume_Data`](../Backend/Volume_Data.md) — how grid data is loaded and exported to VDB
- [`Node_and_shading`](Node_and_shading.md) — assigning materials and adding Geometry Nodes effects after import
