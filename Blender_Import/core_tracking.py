"""
Camera that follows a collapsing core through an AMR level sequence.

A pipeline with an AMR "levels" volume layer stores, for every frame, where the
densest gas is (`facts.<layer>.core` in sequence.json, and `extra.core` in each
level's `.vdb.json` sidecar). `compute_core_track` turns those positions into a
smooth path: the camera stays on `home` until the core has formed (its peak value
first reaches `form_value`), then eases onto the core over `zoom_frames` frames
and follows it, smoothed in time so it does not jump between dense clumps.
`setup_core_tracking_camera` keyframes the scene camera along that path and
returns the per-frame fade sphere to hand to `amr_level_band_material(frame_fade=...)`.
The path itself is computed by Backend/camera_path.py, which the WebGL viewer
(Viewer/make_viewer.py) uses too, so both cameras move the same way.
"""

import json
import os

import bpy
from mathutils import Vector


def _read_cores(data_path: str) -> dict:
    """{frame: core} from sequence.json (per-frame facts, or the first sidecar of each
    frame that has one), or the frame_XXXX/ folders of older exports."""
    from ..Backend.vdb_io import read_sequence_manifest
    manifest = read_sequence_manifest(data_path)
    if manifest is not None:
        cores = {}
        for rec in manifest.get("frames", []):
            fact = next((f["core"] for f in (rec.get("facts") or {}).values() if f.get("core")), None)
            if fact:
                cores[rec["frame"]] = fact
                continue
            for rel in rec.get("files", []):
                side = os.path.join(data_path, rel) + ".json"
                if not os.path.exists(side):
                    continue
                with open(side) as fh:
                    core = json.load(fh).get("extra", {}).get("core")
                if core:
                    cores[rec["frame"]] = core
                    break
        return cores
    cores = {}
    for d in sorted(os.listdir(data_path)):
        sub = os.path.join(data_path, d)
        if not (d.startswith("frame_") and os.path.isdir(sub)):
            continue
        for f in sorted(os.listdir(sub)):
            if not f.endswith(".vdb.json"):
                continue
            with open(os.path.join(sub, f)) as fh:
                core = json.load(fh).get("extra", {}).get("core")
            if core:
                cores[int(d.split("_")[1])] = core
                break
    return cores


def compute_core_track(
    data_path: str,
    form_value: float = 5.0,
    zoom_frames: int = 20,
    smooth: float = 2.0,
    home: tuple = (0.0, 0.0, 0.0),
    start_frame: int = None,
    end_frame: int = None,
) -> dict:
    """
    Build a camera path that locks onto the core once it forms.

    Args:
        data_path:   output folder of a pipeline with an AMR "levels" volume layer (has sequence.json).
        form_value:  the core counts as formed on the first frame whose peak (log10
                     density for a log export) reaches this value.
        zoom_frames: frames over which the camera eases from `home` onto the core.
        smooth:      Gaussian smoothing of the core path, in frames (0 = none).
        home:        where the camera looks before anything has formed.

    Returns {frame: {"center", "progress", "core", "max"}}, where progress goes
    from 0 (looking at home) to 1 (locked on the core). Frames with no core
    information are left out.
    """
    from ..Backend.camera_path import core_track
    cores = {f: c for f, c in _read_cores(data_path).items()
             if (start_frame is None or f >= start_frame) and (end_frame is None or f <= end_frame)}
    if not cores:
        print(f"Warning: no core positions found under {data_path}; re-export with "
              "a pipeline whose volume layer is loaded with layout \"levels\" to add them.")
        return {}
    return core_track(cores, form_value=form_value, zoom_frames=zoom_frames, smooth=smooth, home=home)


def setup_core_tracking_camera(
    track: dict,
    far: tuple = (165.0, (22.0, 48.0)),
    near: tuple = (2.6, (0.9, 1.6)),
    direction: tuple = (1.0, 0.75, 0.6),
    zoom: bool = True,
    camera: bpy.types.Object = None,
) -> dict:
    """
    Keyframe the camera along a path from `compute_core_track`.

    far / near: (camera distance, (fade r0, fade r1)) before formation and once
    locked on the core. With zoom=True the camera flies in from `far` to `near`
    while it locks on (distances and fade radii are interpolated in log space,
    so the zoom looks steady); with zoom=False it keeps the `far` distance and
    only re-aims. The camera looks along -`direction`.

    The clip start is keyframed with the distance, and Eevee's volumetric range
    follows it through a frame-change handler.
    Returns {frame: (center, (r0, r1))} for amr_level_band_material(frame_fade=...).
    """
    from ..Backend.camera_path import zoom_distance
    scene = bpy.context.scene
    cam = camera or scene.camera
    if cam is None:
        cam_data = bpy.data.cameras.new("Camera")
        cam = bpy.data.objects.new("Camera", cam_data)
        scene.collection.objects.link(cam)
        scene.camera = cam

    target = bpy.data.objects.get("CoreTarget")
    if target is None:
        target = bpy.data.objects.new("CoreTarget", None)
        scene.collection.objects.link(target)
    for c in list(cam.constraints):
        if c.type == 'TRACK_TO':
            cam.constraints.remove(c)
    con = cam.constraints.new('TRACK_TO')
    con.target = target
    con.track_axis = 'TRACK_NEGATIVE_Z'
    con.up_axis = 'UP_Y'

    d_hat = Vector(direction).normalized()
    frame_fade, eevee_range = {}, {}
    for f, t in sorted(track.items()):
        p = t["progress"] if zoom else 0.0
        dist = zoom_distance(p, far[0], near[0])
        fade = (zoom_distance(p, far[1][0], near[1][0]), zoom_distance(p, far[1][1], near[1][1]))
        center = Vector(t["center"])

        target.location = center
        target.keyframe_insert(data_path="location", frame=f)
        cam.location = center + d_hat * dist
        cam.keyframe_insert(data_path="location", frame=f)
        cam.data.clip_start = dist * 1e-3
        cam.data.keyframe_insert(data_path="clip_start", frame=f)
        eevee_range[f] = (dist * 0.3, dist * 2.0)
        frame_fade[f] = (tuple(center), fade)

    # Eevee's volumetric range can't be keyframed, so set it from a frame-change
    # handler (active for renders started from this script, e.g. blender -b --python ... -a).
    _EEVEE_RANGE.clear(); _EEVEE_RANGE.update(eevee_range)
    handlers = bpy.app.handlers.frame_change_pre
    if _set_eevee_range not in handlers:
        handlers.append(_set_eevee_range)
    _set_eevee_range(scene)
    return frame_fade


_EEVEE_RANGE = {}


def _set_eevee_range(scene, *args):
    if not _EEVEE_RANGE:
        return
    frames = sorted(_EEVEE_RANGE)
    f = min(frames, key=lambda k: abs(k - scene.frame_current))
    scene.eevee.volumetric_start, scene.eevee.volumetric_end = _EEVEE_RANGE[f]
