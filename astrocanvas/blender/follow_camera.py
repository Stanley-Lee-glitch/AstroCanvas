"""Smooth follow-target camera track for Blender orbit cameras (pure Python / NumPy).

Computes per-frame camera targets and distances from exported mesh sequences (for example
the condensed planet surface in a giant impact), keeping the main bodies in frame at a
fixed viewing angle while ignoring small debris and outlier vertices.
"""

import math

import numpy as np

FOLLOW_KEYS = ("object", "smooth_frames", "margin", "min_dist", "max_dist", "percentile", "max_step")


def validate_follow_config(follow: dict) -> dict:
    """Validate and normalize a ``camera.follow`` dictionary."""
    if not isinstance(follow, dict):
        raise ValueError(f"camera.follow must be an object, got {type(follow).__name__}")
    unknown = sorted(set(follow) - set(FOLLOW_KEYS))
    if unknown:
        raise ValueError(
            f"camera.follow: unknown setting(s) {unknown}; valid options are {list(FOLLOW_KEYS)}"
        )
    obj = follow.get("object")
    if not isinstance(obj, str) or not obj.strip():
        raise ValueError("camera.follow.object must be a non-empty string naming an object to follow")

    smooth_frames = int(follow.get("smooth_frames", 15))
    if smooth_frames < 1:
        raise ValueError(f"camera.follow.smooth_frames must be >= 1, got {smooth_frames!r}")

    margin = float(follow.get("margin", 1.35))
    if margin <= 0.0:
        raise ValueError(f"camera.follow.margin must be > 0, got {margin!r}")

    min_dist = float(follow.get("min_dist", 0.0))
    if min_dist < 0.0:
        raise ValueError(f"camera.follow.min_dist must be >= 0, got {min_dist!r}")

    max_dist_raw = follow.get("max_dist")
    max_dist = None if max_dist_raw is None else float(max_dist_raw)
    if max_dist is not None and max_dist < max(min_dist, 1e-6):
        raise ValueError(
            f"camera.follow.max_dist ({max_dist!r}) must be >= min_dist ({min_dist!r}) and > 0"
        )

    percentile = float(follow.get("percentile", 98.0))
    if not (0.0 < percentile <= 100.0):
        raise ValueError(f"camera.follow.percentile must be in (0, 100], got {percentile!r}")

    max_step = float(follow.get("max_step", 0.01))
    if max_step <= 0.0:
        raise ValueError(f"camera.follow.max_step must be > 0, got {max_step!r}")

    return {
        "object": obj.strip(),
        "smooth_frames": smooth_frames,
        "margin": margin,
        "min_dist": min_dist,
        "max_dist": max_dist,
        "percentile": percentile,
        "max_step": max_step,
    }


def body_center_and_radius(vertices, percentile: float = 98.0):
    """Return ``(center, radius)`` of an ``(N, 3)`` vertex array, ignoring outliers.

    Uses the midpoint of the ``[q, 100 - q]`` coordinate quantiles (where
    ``q = (100 - percentile) / 2``) so two separating or colliding bodies stay
    symmetrically framed without stray droplets pulling the camera.
    """
    pts = np.asarray(vertices, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) == 0:
        return np.zeros(3, dtype=np.float64), 1.0
    q = (100.0 - float(percentile)) * 0.5
    if q > 0.0:
        lo = np.percentile(pts, q, axis=0)
        hi = np.percentile(pts, 100.0 - q, axis=0)
    else:
        lo = np.min(pts, axis=0)
        hi = np.max(pts, axis=0)
    center = 0.5 * (lo + hi)
    dists = np.linalg.norm(pts - center, axis=1)
    radius = float(np.percentile(dists, percentile))
    return center, max(radius, 1e-6)


def smooth_series(values, smooth_frames: int) -> np.ndarray:
    """Zero-phase Gaussian smoothing over axis 0 with edge-clamped padding."""
    arr = np.asarray(values, dtype=np.float64)
    if smooth_frames <= 1 or len(arr) <= 1:
        return arr.copy()
    sigma = max(float(smooth_frames) / 3.0, 1e-6)
    half = max(1, int(math.ceil(3.0 * sigma)))
    offsets = np.arange(-half, half + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (offsets / sigma) ** 2)
    kernel /= kernel.sum()

    def _smooth_1d(col: np.ndarray) -> np.ndarray:
        padded = np.pad(col, half, mode="edge")
        return np.convolve(padded, kernel, mode="valid")

    if arr.ndim == 1:
        return _smooth_1d(arr)
    out = np.empty_like(arr)
    for j in range(arr.shape[1]):
        out[:, j] = _smooth_1d(arr[:, j])
    return out


def limit_speed(centers: np.ndarray, log_dist: np.ndarray, max_step: float):
    """Slow down sudden moves, for example when a fragment starts or stops counting as part of the body.

    Between neighbouring frames the distance changes by at most ``max_step`` (natural log) and the target by at
    most ``max_step`` times the distance. The camera starts to zoom out early rather than lag behind.
    """
    dist = log_dist.copy()
    for i in range(1, len(dist)):
        dist[i] = max(dist[i], dist[i - 1] - max_step)
    for i in range(len(dist) - 2, -1, -1):
        dist[i] = max(dist[i], dist[i + 1] - max_step)
    reach = max_step * np.exp(dist)
    passes = []
    for order in (range(1, len(dist)), range(len(dist) - 2, -1, -1)):
        out = centers.copy()
        for i in order:
            prev = i - order.step
            move = out[i] - out[prev]
            length = np.linalg.norm(move)
            limit = min(reach[i], reach[prev])
            if length > limit:
                out[i] = out[prev] + move * (limit / length)
        passes.append(out)
    return 0.5 * (passes[0] + passes[1]), dist


def compute_follow_track(
    frame_vertices: dict,
    fov_deg: float,
    follow: dict,
) -> dict:
    """Compute a smoothed ``{frame: {"target": (x, y, z), "distance": float}}`` track."""
    cfg = validate_follow_config(follow)
    fov_deg = float(fov_deg)
    if not (0.0 < fov_deg < 180.0):
        raise ValueError(f"fov must be in (0, 180) degrees, got {fov_deg!r}")
    if not frame_vertices:
        raise ValueError("camera.follow: no frames available for target object")

    frames = sorted(frame_vertices)
    sin_half = math.sin(math.radians(fov_deg) * 0.5)
    centers = []
    raw_dists = []
    for f in frames:
        c, r = body_center_and_radius(frame_vertices[f], percentile=cfg["percentile"])
        d = cfg["margin"] * r / max(sin_half, 1e-6)
        if cfg["min_dist"] > 0.0:
            d = max(d, cfg["min_dist"])
        if cfg["max_dist"] is not None:
            d = min(d, cfg["max_dist"])
        centers.append(c)
        raw_dists.append(max(d, 1e-6))

    smooth_c = smooth_series(np.vstack(centers), cfg["smooth_frames"])
    smooth_d = smooth_series(np.log(np.asarray(raw_dists, dtype=np.float64)), cfg["smooth_frames"])
    smooth_c, smooth_d = limit_speed(smooth_c, smooth_d, cfg["max_step"])
    smooth_d = np.exp(smooth_d)

    return {
        int(f): {"target": (float(c[0]), float(c[1]), float(c[2])), "distance": float(d)}
        for f, c, d in zip(frames, smooth_c, smooth_d)
    }
