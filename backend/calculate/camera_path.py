"""
Automatic camera path for a collapsing core (pure Python, no Blender, no numpy).

The pipeline computes the track once for a whole run (camera_track, after the snapshot loop)
and writes it into sequence.json as "camera_track"; Blender and the WebGL viewer read it
(read_camera_track), so both move the camera the same way. Its settings are automatic from the
data (auto_track_settings); blender.json / view.json can override any of them.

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


# ------------------------------------------------------------------
# Automatic track of a whole sequence (written into sequence.json)
# ------------------------------------------------------------------

TRACK_KEYS = ("form_value", "zoom_snapshots", "smooth_snapshots")


def auto_track_settings(cores: dict, snapshot_step: float = 1.0) -> dict:
    """
    Track settings chosen from the data, so nobody has to know the peaks beforehand.

    cores: {frame: {"max": peak, ...}} (frames sorted by snapshot). snapshot_step: snapshots per frame.
      form_value       = a quarter of the way (in the peak's own units, log for a log export) from the
                         first frame's peak to the highest peak: the core counts as formed once the
                         peak has made a quarter of its whole rise
      zoom_snapshots   = a third of the snapshots left after formation (the fly-in)
      smooth_snapshots = 1.5% of the snapshots in the run (path smoothing)
    """
    frames = sorted(cores)
    peaks = [float(cores[f]["max"]) for f in frames]
    first, top = peaks[0], max(peaks)
    form = first + 0.25 * (top - first)
    i0 = next((i for i, p in enumerate(peaks) if p >= form), len(peaks) - 1)
    left = max(1, len(frames) - 1 - i0)
    return {"form_value": round(form, 3),
            "zoom_snapshots": round(max(1.0, left / 3.0) * snapshot_step, 2),
            "smooth_snapshots": round(0.015 * max(1, len(frames) - 1) * snapshot_step, 2)}


def camera_track(cores: dict, snapshot_step: float = 1.0, override: dict = None) -> dict:
    """
    The camera track of a sequence: settings automatic from the data (auto_track_settings), any of
    them replaced by ``override`` (blender.json / view.json). Returns
      {"form_value", "zoom_snapshots", "smooth_snapshots", "auto": [keys chosen automatically],
       "formed_frame": first frame at or above form_value (None if never),
       "frames": {frame: {"target": [x, y, z], "progress": p}}}
    target is where the camera looks (home before formation, then the smoothed core); progress goes
    from 0 (whole view) to 1 (locked on the core). The distance is up to the reader (zoom_distance
    between its own far and near views), so it stays a matter of look.
    """
    if not cores:
        return {}
    given = {k: v for k, v in (override or {}).items() if k in TRACK_KEYS and v is not None}
    s = dict(auto_track_settings(cores, snapshot_step), **given)
    step = max(float(snapshot_step), 1e-9)
    tr = core_track(cores, form_value=float(s["form_value"]), zoom_frames=float(s["zoom_snapshots"]) / step,
                    smooth=float(s["smooth_snapshots"]) / step, verbose=False)
    formed = next((f for f in sorted(cores) if cores[f]["max"] >= float(s["form_value"])), None)
    return dict(s, auto=[k for k in TRACK_KEYS if k not in given], formed_frame=formed,
                frames={f: {"target": [round(float(x), 6) for x in t["center"]], "progress": round(t["progress"], 6)}
                        for f, t in tr.items()})


def sequence_cores(manifest: dict) -> dict:
    """{frame: core} from sequence.json: the "core" fact of the first object that has one."""
    cores = {}
    for rec in manifest.get("frames", []):
        core = next((f["core"] for f in (rec.get("facts") or {}).values() if isinstance(f, dict) and f.get("core")), None)
        if core:
            cores[int(rec["frame"])] = core
    return cores


def snapshot_step(manifest: dict) -> float:
    """Snapshots per frame of a sequence (from the frames' snapshot numbers; 1 if unknown)."""
    fr = sorted((int(r["frame"]), r.get("snapshot_number")) for r in manifest.get("frames", []))
    fr = [(f, s) for f, s in fr if s is not None]
    if len(fr) < 2 or fr[-1][0] == fr[0][0]:
        return 1.0
    return max(1e-9, (fr[-1][1] - fr[0][1]) / (fr[-1][0] - fr[0][0]))


def read_camera_track(folder: str, override: dict = None) -> dict:
    """
    The camera track of a pipeline output (folder with sequence.json, or the file itself): the one the
    pipeline wrote ("camera_track"), or, when ``override`` changes a setting (form_value, zoom_snapshots,
    smooth_snapshots, e.g. from blender.json or view.json), the track computed again with it. Frames
    are ints. {} when the sequence has no core positions (no AMR "levels" volume).
    """
    import json
    import os
    path = folder if folder.lower().endswith(".json") else os.path.join(folder, "sequence.json")
    with open(path) as fh:
        manifest = json.load(fh)
    stored = manifest.get("camera_track") or {}
    given = {k: v for k, v in (override or {}).items() if k in TRACK_KEYS and v is not None}
    if stored and all(stored.get(k) == v for k, v in given.items()):
        return dict(stored, frames={int(f): t for f, t in stored.get("frames", {}).items()})
    return camera_track(sequence_cores(manifest), snapshot_step(manifest), override=given)
