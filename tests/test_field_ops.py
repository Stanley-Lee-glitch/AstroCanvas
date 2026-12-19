import numpy as np
import pytest
from scipy import ndimage

from astrocanvas.backend.calculate.field_ops import (
    band_crossings, band_fields, band_gradient_fields, band_gradient_name, band_grid_name, detect_ridges, fill_from_finer, find_core, hessian_ridge_mask,
)


def _shell(n=40, r0=12.0, width=1.5, seed=0):
    """A noisy spherical shell: the ridge is the sphere of radius r0."""
    z, y, x = np.mgrid[:n, :n, :n] - (n - 1) / 2
    r = np.sqrt(x * x + y * y + z * z)
    rng = np.random.default_rng(seed)
    return np.exp(-(r - r0) ** 2 / (2 * width ** 2)) + 0.02 * rng.standard_normal((n, n, n))


def _ridge_mask_loop(volume, sigma=1.2, lambda_pct=10):
    """The original per-voxel loop of grid_to_ridge_surface (steps 1, before vectorising)."""
    volume = np.asarray(volume)
    if volume.max() > 50:
        volume = np.log1p(volume - volume.min())
    smoothed = ndimage.gaussian_filter(volume, sigma=sigma)
    shape = smoothed.shape
    grad_z, grad_y, grad_x = np.gradient(smoothed)
    Izz, Izy, Izx = np.gradient(grad_z)
    _, Iyy, Iyx = np.gradient(grad_y)
    _, _, Ixx = np.gradient(grad_x)
    H = np.zeros((volume.size, 3, 3))
    H[:, 0, 0] = Ixx.ravel(); H[:, 1, 1] = Iyy.ravel(); H[:, 2, 2] = Izz.ravel()
    H[:, 0, 1] = H[:, 1, 0] = Iyx.ravel()
    H[:, 0, 2] = H[:, 2, 0] = Izx.ravel()
    H[:, 1, 2] = H[:, 2, 1] = Izy.ravel()
    eigvals, eigvecs = np.linalg.eigh(H)
    l3 = eigvals[:, 0].reshape(shape)
    l2 = eigvals[:, 1].reshape(shape)
    v3 = eigvecs[:, :, 0].reshape((*shape, 3))
    zone = (l3 < np.percentile(l3, lambda_pct)) & (l3 < l2)
    mask = np.zeros(shape, dtype=bool)
    for z, y, x in zip(*np.where(zone)):
        if z in (0, shape[0] - 1) or y in (0, shape[1] - 1) or x in (0, shape[2] - 1):
            continue
        normal = v3[z, y, x]
        step = np.round(normal).astype(int)
        if np.all(step == 0):
            ax = np.argmax(np.abs(normal))
            step[ax] = 1 if normal[ax] > 0 else -1
        dz, dy, dx = step
        c = smoothed[z, y, x]
        if c >= smoothed[z + dz, y + dy, x + dx] and c >= smoothed[z - dz, y - dy, x - dx]:
            mask[z, y, x] = True
    return mask


def test_vectorised_ridges_match_original_loop():
    vol = _shell()
    fast, _ = hessian_ridge_mask(vol)
    assert fast.sum() > 100
    np.testing.assert_array_equal(fast, _ridge_mask_loop(vol))


def test_detect_ridges_finds_the_shell():
    vol = _shell()
    mask = detect_ridges(vol, min_cluster_size=50)["mask"]
    z, y, x = np.nonzero(mask)
    r = np.sqrt(sum((a - 19.5) ** 2 for a in (x, y, z)))
    assert abs(np.median(r) - 12.0) < 1.0


def test_log_transform_is_explicit():
    vol = _shell() * 1000 + 1
    auto, _ = hessian_ridge_mask(vol)
    forced, _ = hessian_ridge_mask(vol, log_transform=True)
    np.testing.assert_array_equal(auto, forced)


def test_band_fields_names_and_modes():
    vol = np.clip(_shell(n=32, r0=9), 0, 1)
    layers = [dict(field="a", mode="contour", level=0.5, width=0.05),
              dict(field="a", mode="ridge", level=0.9, width=0.05)]
    out = band_fields({"a": vol}, layers, ridge_kwargs=dict(min_cluster_size=20))
    assert set(out) == {"a", "a_ridge"} == {band_grid_name(l) for l in layers}
    assert out["a_ridge"].dtype == np.float32
    with pytest.raises(ValueError):
        band_fields({"a": vol}, [dict(field="a", mode="other", level=0.5, width=0.1)])


def test_fill_from_finer_averages_only_the_hole():
    r = 2
    coarse = np.full((8, 8, 8), 5.0)
    coarse[2:6, 2:6, 2:6] = 0.0                      # covered by the finer level
    fine = np.arange(8 ** 3, dtype=float).reshape(8, 8, 8)
    out = fill_from_finer(coarse, [0, 0, 0], [1, 1, 1], fine, [2, 2, 2], r)
    expect = fine.reshape(4, 2, 4, 2, 4, 2).mean(axis=(1, 3, 5))
    np.testing.assert_allclose(out[2:6, 2:6, 2:6], expect)
    assert out[0, 0, 0] == 5.0 and coarse[2, 2, 2] == 0.0   # input untouched


def test_find_core_peak_and_centroid():
    a = np.ones((10, 10, 10))
    a[7, 2, 4] = 1e6
    core = find_core(a, left_edge=[-1, -1, -1], cell_size=[0.2, 0.2, 0.2])
    np.testing.assert_allclose(core["peak"], [-1 + 7.5 * 0.2, -1 + 2.5 * 0.2, -1 + 4.5 * 0.2])
    np.testing.assert_allclose(core["position"], core["peak"])
    assert core["max"] == pytest.approx(6.0)


def test_band_gradient_points_across_the_shell_and_counts_two_crossings():
    n = 48
    z, y, x = (np.mgrid[:n, :n, :n] - (n - 1) / 2) / n          # box of side 1
    r = np.sqrt(x * x + y * y + z * z)
    frac = np.clip(1 - r / 0.4, 0, 1)                             # contour 0.5 at r = 0.2
    layer = dict(field="a", mode="contour", level=0.5, width=0.05)
    arrays = band_fields({"a": frac}, [layer], smooth_sigma=0)
    grads = band_gradient_fields(arrays, [layer], cell_size=1.0 / n, smooth_sigma=0)
    g = grads[band_gradient_name(layer)]
    assert g.shape == (n, n, n, 3)
    on = np.abs(arrays["a"] - 0.5) < 0.05
    # the normal is radial and the length is |d frac / dr| = 1 / 0.4
    radial = np.stack([z, y, x], -1)[on] / r[on][:, None]   # array axes 0, 1, 2 = VDB x, y, z
    cos = np.abs(np.sum(g[on] * radial, -1)) / np.linalg.norm(g[on], axis=-1)
    assert np.median(cos) > 0.99
    np.testing.assert_allclose(np.median(np.linalg.norm(g[on], axis=-1)), 2.5, rtol=0.05)
    assert not g[np.abs(arrays["a"] - 0.5) > 0.2].any()          # zero far from the shell
    # a line of sight through a closed shell crosses it twice
    cross = band_crossings(arrays, grads, [layer], cell_size=1.0 / n)
    assert 1.7 < cross["a"] < 2.3
