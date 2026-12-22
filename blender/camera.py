"""
Camera that follows a collapsing core through an AMR level sequence.

The pipeline computes the track once for a whole run and writes it into sequence.json
("camera_track", backend/calculate/camera_path.py): where the camera looks per frame and how
far it has flown in (progress 0..1), with settings automatic from the data. The WebGL viewer
reads the same track, so both cameras move the same way. `setup_core_tracking_camera`
keyframes the scene camera along it and returns the per-frame fade sphere to hand to
`amr_level_band_material(frame_fade=...)`.
"""

import math

import bpy
from mathutils import Vector


def apply_vertical_fov(camera: bpy.types.Object, fov_deg: float) -> float:
    """Set a Blender camera's vertical field of view in degrees to match WebGL's perspective.

    Uses ``sensor_fit = "VERTICAL"`` and sets ``lens = sensor_height / (2 * tan(fov / 2))``.
    Returns the computed focal length in mm.
    """
    fov_deg = float(fov_deg)
    if not (0.0 < fov_deg < 180.0):
        raise ValueError(f"fov must be in (0, 180) degrees, got {fov_deg!r}")
    cam_data = camera.data
    cam_data.sensor_fit = "VERTICAL"
    lens = cam_data.sensor_height / (2.0 * math.tan(math.radians(fov_deg) / 2.0))
    cam_data.lens = lens
    return lens


def setup_core_tracking_camera(
    track: dict,
    far: tuple = (165.0, (22.0, 48.0)),
    near: tuple = (2.6, (0.9, 1.6)),
    direction: tuple = (1.0, 0.75, 0.6),
    zoom: bool = True,
    camera: bpy.types.Object = None,
) -> dict:
    """
    Keyframe the camera along a track {frame: {"center", "progress"}} (from read_camera_track).

    far / near: (camera distance, (fade r0, fade r1)) before formation and once
    locked on the core. With zoom=True the camera flies in from `far` to `near`
    while it locks on (distances and fade radii are interpolated in log space,
    so the zoom looks steady); with zoom=False it keeps the `far` distance and
    only re-aims. The camera looks along -`direction`.

    The clip start is keyframed with the distance, and Eevee's volumetric range
    follows it through a frame-change handler.
    Returns {frame: (center, (r0, r1))} for amr_level_band_material(frame_fade=...).
    """
    from ..backend.calculate.camera_path import zoom_distance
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
