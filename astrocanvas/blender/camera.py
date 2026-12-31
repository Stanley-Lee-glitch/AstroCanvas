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
    fade_ratio: float = 0.3,
    camera: bpy.types.Object = None,
) -> dict:
    """
    Keyframe the camera along a track {frame: {"center", "progress"}} (from read_camera_track).

    A track entry with its own "distance" (the automatic camera) uses that instead of far, near and
    progress, with a fade sphere of fade_ratio x distance.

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
        if t.get("distance"):
            dist = t["distance"]
            fade = (dist * fade_ratio * 0.46, dist * fade_ratio)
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
    # handler (active for renders started from this script, e.g. `astrocanvas render`).
    _EEVEE_RANGE.clear(); _EEVEE_RANGE.update(eevee_range)
    handlers = bpy.app.handlers.frame_change_pre
    if _set_eevee_range not in handlers:
        handlers.append(_set_eevee_range)
    _set_eevee_range(scene)
    return frame_fade


def setup_keyframe_camera(
    keyframes: list,
    views: dict = None,
    cores: dict = None,
    direction: tuple = (1.0, 0.75, 0.6),
    fade_ratio: float = 0.3,
    camera: bpy.types.Object = None,
) -> dict:
    """Keyframe the camera along an explicit list of viewer-style keyframes.

    Each keyframe is either ``{"frame": int, "view": "<name>"}`` (resolved via ``views``)
    or ``{"frame": int, "distance": float, "direction": [x, y, z], "follow": "origin"|"core"}``.
    Interpolates distance in log space, viewing direction linearly (normalized), and target
    with smoothstep ease-in-out between consecutive keyframes sorted by frame.
    Returns ``{frame: (center, (r0, r1))}`` for ``amr_level_band_material(frame_fade=...)``.
    """
    if not keyframes:
        raise ValueError("keyframes must be a non-empty list")
    views = views or {}
    cores = cores or {}
    default_dir = Vector(direction).normalized()

    resolved = []
    for kf in keyframes:
        frame = int(kf["frame"])
        if "view" in kf and kf["view"] is not None:
            vname = kf["view"]
            if vname not in views:
                raise ValueError(f"keyframe view {vname!r} not in views {sorted(views)}")
            vspec = views[vname]
            if isinstance(vspec, (list, tuple)):
                dist = float(vspec[0])
                fade = (float(vspec[1][0]), float(vspec[1][1]))
            else:
                dist = float(vspec)
                fade = (dist * fade_ratio * 0.46, dist * fade_ratio)
            d_vec = Vector(kf.get("direction", direction)).normalized()
            follow = kf.get("follow", "core" if vname == "inner" else "origin")
        else:
            dist = float(kf["distance"])
            fade = (dist * fade_ratio * 0.46, dist * fade_ratio)
            d_vec = Vector(kf.get("direction", direction)).normalized() if kf.get("direction") is not None else default_dir.copy()
            follow = kf.get("follow", "origin")
        if dist <= 0:
            raise ValueError(f"keyframe distance must be > 0, got {dist!r}")
        resolved.append({"frame": frame, "dist": dist, "dir": d_vec, "follow": follow, "fade": fade})

    resolved.sort(key=lambda item: item["frame"])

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

    core_frames = sorted(cores)

    def _core_at(f):
        if not core_frames:
            return Vector((0.0, 0.0, 0.0))
        if f in cores:
            return Vector(cores[f])
        nearest = min(core_frames, key=lambda k: abs(k - f))
        return Vector(cores[nearest])

    f_start, f_end = resolved[0]["frame"], resolved[-1]["frame"]
    frame_fade, eevee_range = {}, {}
    for f in range(f_start, f_end + 1):
        a = resolved[0]
        b = resolved[-1]
        for idx in range(len(resolved) - 1):
            if resolved[idx]["frame"] <= f <= resolved[idx + 1]["frame"]:
                a, b = resolved[idx], resolved[idx + 1]
                break
        if b["frame"] > a["frame"]:
            u = (f - a["frame"]) / float(b["frame"] - a["frame"])
            e = u * u * (3.0 - 2.0 * u)
        else:
            e = 0.0
        dist = math.exp(math.log(a["dist"]) + (math.log(b["dist"]) - math.log(a["dist"])) * e)
        d_vec = a["dir"].lerp(b["dir"], e)
        if d_vec.length > 1e-8:
            d_vec.normalize()
        else:
            d_vec = a["dir"].copy()
        core_pos = _core_at(f)
        ta = core_pos if a["follow"] == "core" else Vector((0.0, 0.0, 0.0))
        tb = core_pos if b["follow"] == "core" else Vector((0.0, 0.0, 0.0))
        center = ta.lerp(tb, e)
        r0 = math.exp(math.log(max(a["fade"][0], 1e-6)) + (math.log(max(b["fade"][0], 1e-6)) - math.log(max(a["fade"][0], 1e-6))) * e)
        r1 = math.exp(math.log(max(a["fade"][1], 1e-6)) + (math.log(max(b["fade"][1], 1e-6)) - math.log(max(a["fade"][1], 1e-6))) * e)

        target.location = center
        target.keyframe_insert(data_path="location", frame=f)
        cam.location = center + d_vec * dist
        cam.keyframe_insert(data_path="location", frame=f)
        cam.data.clip_start = dist * 1e-3
        cam.data.keyframe_insert(data_path="clip_start", frame=f)
        eevee_range[f] = (dist * 0.3, dist * 2.0)
        frame_fade[f] = (tuple(center), (r0, r1))

    _EEVEE_RANGE.clear(); _EEVEE_RANGE.update(eevee_range)
    handlers = bpy.app.handlers.frame_change_pre
    if _set_eevee_range not in handlers:
        handlers.append(_set_eevee_range)
    _set_eevee_range(scene)
    return frame_fade


def setup_follow_orbit_camera(
    track: dict,
    elev: float = 30.0,
    az: float = 0.0,
    camera: bpy.types.Object = None,
) -> bpy.types.Object:
    """Keyframe an orbit camera at a fixed viewing angle along a smoothed follow track.

    ``track`` maps ``frame -> {"target": (x, y, z), "distance": float}``.
    """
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

    el, az_rad = math.radians(elev), math.radians(az)
    d_hat = Vector((math.cos(el) * math.cos(az_rad), math.cos(el) * math.sin(az_rad), math.sin(el)))
    for f, t in sorted(track.items()):
        center = Vector(t["target"])
        dist = float(t["distance"])
        target.location = center
        target.keyframe_insert(data_path="location", frame=f)
        cam.location = center + d_hat * dist
        cam.keyframe_insert(data_path="location", frame=f)
        cam.data.clip_start = max(dist * 1e-3, 1e-4)
        cam.data.keyframe_insert(data_path="clip_start", frame=f)
    return cam


_EEVEE_RANGE = {}


def _set_eevee_range(scene, *args):
    if not _EEVEE_RANGE:
        return
    frames = sorted(_EEVEE_RANGE)
    now = scene.frame_current * scene.render.frame_map_old / scene.render.frame_map_new      # counted in snapshots
    f = min(frames, key=lambda k: abs(k - now))
    scene.eevee.volumetric_start, scene.eevee.volumetric_end = _EEVEE_RANGE[f]
