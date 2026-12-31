"""Unit tests for the smooth follow-target orbit camera helper (no bpy needed)."""

import math

import numpy as np
import pytest

from astrocanvas.blender.follow_camera import (
    FOLLOW_KEYS,
    body_center_and_radius,
    compute_follow_track,
    smooth_series,
    validate_follow_config,
)


def _cube_vertices(center, half_size=1.0, n_side=4):
    """Return a grid of vertices covering a cube centered at ``center``."""
    ax = np.linspace(-half_size, half_size, n_side)
    gx, gy, gz = np.meshgrid(ax, ax, ax, indexing="ij")
    pts = np.column_stack([gx.ravel(), gy.ravel(), gz.ravel()])
    return pts + np.asarray(center, dtype=np.float64)


def test_known_answer_two_bodies():
    left = _cube_vertices((-10.0, 0.0, 0.0), half_size=2.0, n_side=4)
    right = _cube_vertices((10.0, 0.0, 0.0), half_size=2.0, n_side=4)
    verts = np.vstack([left, right])
    fov = 40.0
    margin = 1.5
    track = compute_follow_track(
        {0: verts, 1: verts},
        fov_deg=fov,
        follow={"object": "surface", "smooth_frames": 1, "margin": margin, "percentile": 100.0},
    )
    center, radius = body_center_and_radius(verts, percentile=100.0)
    expected_dist = margin * radius / math.sin(math.radians(fov) * 0.5)
    assert np.allclose(center, [0.0, 0.0, 0.0], atol=1e-6)
    assert np.allclose(track[0]["target"], [0.0, 0.0, 0.0], atol=1e-6)
    assert math.isclose(track[0]["distance"], expected_dist, rel_tol=1e-6)


def test_outliers_do_not_steer_camera():
    body = _cube_vertices((5.0, -2.0, 1.0), half_size=2.0, n_side=6)  # 216 points
    outlier = np.array([[500.0, 500.0, 500.0], [-400.0, 300.0, -200.0]])
    verts = np.vstack([body, outlier])
    c_clean, r_clean = body_center_and_radius(body, percentile=98.0)
    c_out, r_out = body_center_and_radius(verts, percentile=98.0)
    assert np.allclose(c_out, c_clean, atol=0.5)
    assert r_out < r_clean * 1.5


def test_smooth_series_removes_step_jump():
    # Step jump from 0 to 10 at frame 15
    raw = np.array([0.0] * 15 + [10.0] * 15)
    smoothed = smooth_series(raw, smooth_frames=12)
    max_step = float(np.max(np.abs(np.diff(smoothed))))
    assert max_step < 2.0
    assert math.isclose(smoothed[0], 0.0, abs_tol=0.1)
    assert math.isclose(smoothed[-1], 10.0, abs_tol=0.1)


@pytest.mark.parametrize(
    "bad,needle",
    [
        ({"object": "surface", "bogus": 1}, "bogus"),
        ({"object": ""}, "object"),
        ({"object": "surface", "smooth_frames": 0}, "smooth_frames"),
        ({"object": "surface", "margin": 0.0}, "margin"),
        ({"object": "surface", "min_dist": -1.0}, "min_dist"),
        ({"object": "surface", "min_dist": 50.0, "max_dist": 20.0}, "max_dist"),
        ({"object": "surface", "percentile": 0.0}, "percentile"),
        ({"object": "surface", "percentile": 120.0}, "percentile"),
    ],
)
def test_validate_follow_config_errors(bad, needle):
    with pytest.raises(ValueError) as exc:
        validate_follow_config(bad)
    assert needle in str(exc.value)
    if "bogus" in bad:
        for k in FOLLOW_KEYS:
            assert k in str(exc.value)


def test_a_sudden_jump_is_spread_over_many_frames():
    rng = np.random.default_rng(0)
    body = rng.normal(size=(2000, 3))
    wide = np.vstack([body, body + [40.0, 0.0, 0.0]])          # a far piece starts to count at frame 100
    track = compute_follow_track({i: body if i < 100 else wide for i in range(400)}, 40.0, {"object": "surface"})
    dist = np.array([track[i]["distance"] for i in range(400)])
    target = np.array([track[i]["target"] for i in range(400)])
    assert np.abs(np.diff(dist) / dist[:-1]).max() < 0.011
    assert (np.linalg.norm(np.diff(target, axis=0), axis=1) / dist[:-1]).max() < 0.011
    assert abs(target[-1][0] - 20.0) < 1.0 and abs(target[0][0]) < 1.0       # both ends are where they should be
