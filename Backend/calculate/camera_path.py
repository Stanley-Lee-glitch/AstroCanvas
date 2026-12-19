"""
Automatic camera path for a collapsing core (pure Python, no Blender, no numpy).

Shared by the Blender camera (Blender_Import/core_tracking.py) and the WebGL viewer
(Viewer/make_viewer.py), so both move the camera the same way:

* before the core forms, the camera looks at `home` from the `far` distance (the whole cloud);
* once the peak value first reaches `form_value`, it eases onto the core over `zoom_frames`
  frames while flying in from `far` to `near` (distance interpolated in log space, so the zoom
  looks steady);
* afterwards it follows the core, smoothed in time so it does not jump between dense clumps.
"""

import math

import logging
logger = logging.getLogger("astrocanvas")


def _smoothstep(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return x * x * (3.0 - 2.0 * x)


def _lerp(a, b, t):
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def core_track(
    cores: dict,
    form_value: float = 5.0,
    zoom_frames: float = 20,
    smooth: float = 2.0,
    home: tuple = (0.0, 0.0, 0.0),
    verbose: bool = True,
) -> dict:
    """
    Turn per-frame core positions into a smooth camera target path.

    Args:
        cores:       {frame: {"position": (x, y, z), "max": peak}}; frames are sorted, gaps are fine.
        form_value:  the core counts as formed on the first frame whose peak reaches this value.
        zoom_frames: number of (listed) frames over which the camera eases from home onto the core.
        smooth:      Gaussian smoothing of the core path, in frames (0 = none).
        home:        where the camera looks before anything has formed.

    Returns {frame: {"center", "progress", "core", "max"}}: progress goes from 0 (looking at
    home) to 1 (locked on the core).
    """
    frames = sorted(cores)
    if not frames:
        return {}
    i0 = next((i for i, f in enumerate(frames) if cores[f]["max"] >= form_value), None)
    raw = [tuple(float(v) for v in cores[f]["position"]) for f in frames]
    # before formation the "core" is just the densest bit of noise: hold the first formed position
    if i0 is not None:
        raw = [raw[i0]] * i0 + raw[i0:]
    if smooth > 0:
        n, r = len(raw), int(math.ceil(3 * smooth))
        sm = []
        for i in range(n):
            acc, wsum = [0.0, 0.0, 0.0], 0.0
            for j in range(max(0, i - r), min(n, i + r + 1)):
                w = math.exp(-0.5 * ((i - j) / smooth) ** 2)
                acc = [a + w * b for a, b in zip(acc, raw[j])]
                wsum += w
            sm.append(tuple(a / wsum for a in acc))
        raw = sm

    home = tuple(float(v) for v in home)
    track = {}
    for i, f in enumerate(frames):
        if i0 is None:
            p = 0.0
        elif i0 == 0:
            p = 1.0     # already formed when the sequence starts: no fly-in
        else:
            p = _smoothstep((i - i0) / max(zoom_frames, 1))
        track[f] = {
            "center": _lerp(home, raw[i], p),
            "progress": p,
            "core": tuple(cores[f]["position"]),
            "max": cores[f]["max"],
        }
    if verbose:
        if i0 is None:
            logger.debug(f"Core tracking: peak never reaches {form_value}; camera stays on home.")
        else:
            logger.debug(f"Core tracking: core forms at frame {frames[i0]} (peak {cores[frames[i0]]['max']:.2f}); "
                  f"locked on by frame {frames[min(i0 + int(math.ceil(zoom_frames)), len(frames) - 1)]}.")
    return track


def zoom_distance(progress: float, far: float, near: float) -> float:
    """Camera distance (or any length, e.g. a fade radius) at a zoom progress, in log space."""
    return far ** (1.0 - progress) * near ** progress


def auto_camera_path(
    cores: dict,
    far: float,
    near: float,
    form_value: float = 3.3,
    zoom_frames: float = 8,
    smooth: float = 0.4,
    home: tuple = (0.0, 0.0, 0.0),
    zoom: bool = True,
    verbose: bool = True,
) -> dict:
    """
    {frame: {"target": (x, y, z), "distance": d, "progress": p}}: where the camera should look and
    how far away it should be on each frame (the viewing direction is up to the caller).
    With zoom=False the camera keeps the `far` distance and only re-aims.
    """
    out = {}
    for f, t in core_track(cores, form_value, zoom_frames, smooth, home, verbose).items():
        p = t["progress"] if zoom else 0.0
        out[f] = {"target": t["center"], "distance": zoom_distance(p, far, near), "progress": t["progress"]}
    return out
