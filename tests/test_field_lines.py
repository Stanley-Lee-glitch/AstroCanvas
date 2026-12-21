import numpy as np

from backend.calculate.field_lines import (
    UniformField, LevelField, SphereView, LineTracker, trace, seeds_flux_sphere, dedupe, advect,
)
from backend.load.volume_data import FieldHierarchy, GridBlock


def _uniform_bz(n=32):
    x = (np.arange(n) + 0.5) / n - 0.5
    z = np.zeros((n, n, n), np.float32)
    return UniformField(x, [z, z, z + 2.0], {"rho": z + 1.0})


def _make_hierarchy(level_specs, time=0.0):
    """Build a synthetic layout='levels' FieldHierarchy from [(level, le, re, dims, fields_dict), ...]."""
    h = FieldHierarchy(unit={"length": "1", "mass": "1", "time": "1"}, layout="levels")
    for L, le, re, dims, fields in level_specs:
        le = np.asarray(le, dtype=np.float64)
        re = np.asarray(re, dtype=np.float64)
        dims = np.asarray(dims, dtype=np.int64)
        dx = (re - le) / dims
        block = GridBlock(block_id=L, left_edge=le, right_edge=re, dims=dims, fields=fields)
        h.add_block(level=L, block=block, cell_size=dx)
    h.time = time
    coarsest = h.levels[min(h.levels)].blocks[0]
    h.domain = (coarsest.left_edge.copy(), coarsest.right_edge.copy())
    return h


def _cell_centres(le, re, dims):
    dx = (np.asarray(re, float) - np.asarray(le, float)) / np.asarray(dims, float)
    axes = [le[a] + (np.arange(dims[a]) + 0.5) * dx[a] for a in range(3)]
    return np.meshgrid(*axes, indexing="ij")


def test_trace_follows_uniform_field():
    F = _uniform_bz()
    L = trace(F, np.array([[0.1, -0.05, 0.0]]), ds=0.01, max_len=0.8)
    assert L.n_lines == 1
    p = L.line(0)
    assert np.allclose(p[:, 0], 0.1, atol=1e-5) and np.allclose(p[:, 1], -0.05, atol=1e-5)
    assert p[:, 2].min() < -0.35 and p[:, 2].max() > 0.35
    assert np.allclose(L.fields["Bmag"], 2.0)


def test_sphere_view_limits_and_dedupe():
    V = SphereView(_uniform_bz(), (0, 0, 0), 0.3)
    rng = np.random.default_rng(0)
    s = seeds_flux_sphere(V, 20, 0.15, rng)
    L = trace(V, s, ds=0.005, max_len=1.2)
    assert np.linalg.norm(L.points, axis=1).max() <= 0.3 + 1e-6
    D = dedupe(L, 0.05)
    assert 0 < D.n_lines <= L.n_lines


def _rotating(n=48, omega=2.0):
    """Uniform Bz with gas in solid-body rotation about z."""
    x = (np.arange(n) + 0.5) / n - 0.5
    X, Y, _ = np.meshgrid(x, x, x, indexing="ij")
    z = np.zeros((n, n, n), np.float32)
    return UniformField(x, [z, z, z + 1.0], {"rho": z + 1.0}, vel=[-omega * Y, omega * X, z])


def test_advect_follows_rotation():
    F = _rotating()
    p0 = np.array([[0.2, 0.0, 0.1], [0.0, -0.15, -0.2]])
    p1 = advect(F, F, p0, dt=np.pi / 4)                  # quarter turn at omega = 2
    want = np.array([[0.0, 0.2, 0.1], [0.15, 0.0, -0.2]])
    assert np.allclose(p1, want, atol=2e-3)


def test_resample_keeps_seed_in_the_middle():
    from backend.calculate.field_lines import resample_lines
    F = _uniform_bz()
    L = trace(F, np.array([[0.0, 0.0, 0.1]]), ds=0.01, max_len=0.6)
    R = resample_lines(L, 33)
    assert R.shape == (1, 33, 3)
    assert np.allclose(R[0, 16], [0.0, 0.0, 0.1], atol=1e-5)
    assert np.all(np.diff(R[0, :, 2]) > 0)                # still ordered along +B


def test_level_field_uniform_constant_and_trace():
    n = 16
    z = np.zeros((n, n, n), np.float64)
    h = _make_hierarchy([(0, [-0.5] * 3, [0.5] * 3, [n] * 3,
                          {"Bx": z, "By": z, "Bz": z + 2.0, "density": z + 1.0})])
    F = LevelField(h, ("Bx", "By", "Bz"), density="density")
    pts = np.array([[0.0, 0.0, 0.0], [0.2, -0.3, 0.1], [-0.45, 0.45, -0.45]])
    assert np.allclose(F.vec(pts), [0.0, 0.0, 2.0])
    L = trace(F, np.array([[0.1, -0.05, 0.0]]), ds=0.01, max_len=0.8)
    assert L.n_lines == 1
    p = L.line(0)
    assert np.allclose(p[:, 0], 0.1, atol=1e-5) and np.allclose(p[:, 1], -0.05, atol=1e-5)
    assert p[:, 2].min() < -0.35 and p[:, 2].max() > 0.35
    assert np.allclose(L.fields["Bmag"], 2.0)


def test_level_field_nested_linear_seam_cell_size_and_densest():
    k = 3.5
    # Level 0: [-0.5, 0.5]^3 with 16^3 -> dx0 = 1/16 = 0.0625
    # Level 1: [-0.25, 0.25]^3 with 16^3 -> dx1 = 1/32 = 0.03125
    specs = []
    for L, half in ((0, 0.5), (1, 0.25)):
        le, re, dims = [-half] * 3, [half] * 3, [16] * 3
        X, Y, Z = _cell_centres(le, re, dims)
        rho = np.exp(-((X - 0.05) ** 2 + (Y + 0.04) ** 2 + (Z - 0.02) ** 2) / 0.01)
        specs.append((L, le, re, dims, {"Bx": k * X, "By": k * Y, "Bz": k * Z, "density": rho}))
    h = _make_hierarchy(specs)
    F = LevelField(h, ("Bx", "By", "Bz"), density="density")

    dx0, dx1 = 1.0 / 16, 1.0 / 32
    # Points: deep inside fine box, right on the fine-margin seam (1 cell inside fine edge),
    # half a cell inside fine edge (falls back to coarse), and well outside fine box.
    pts = np.array([
        [0.02, -0.03, 0.04],
        [0.25 - dx1, -0.25 + dx1, 0.1],
        [0.25 - 0.5 * dx1, 0.0, 0.0],
        [0.35, -0.35, 0.2],
    ])
    got = F.vec(pts)
    assert np.allclose(got, k * pts, atol=1e-5)

    cs = F.cell_size(pts)
    assert np.allclose(cs, [dx1, dx1, dx0, dx0])

    # densest() returns the centre of the maximum cell on the finest level
    g_fine = h.levels[1].blocks[0]
    ijk = np.unravel_index(int(np.argmax(g_fine.fields["density"])), g_fine.fields["density"].shape)
    want_core = g_fine.left_edge + (np.array(ijk) + 0.5) * dx1
    assert np.allclose(F.densest(), want_core)


def test_level_field_advect_rotation_and_tracker():
    n, omega = 32, 2.0
    le, re, dims = [-0.5] * 3, [0.5] * 3, [n] * 3
    X, Y, _ = _cell_centres(le, re, dims)
    z = np.zeros((n, n, n), np.float64)
    fields = {"Bx": z, "By": z, "Bz": z + 1.0,
              "vx": -omega * Y, "vy": omega * X, "vz": z,
              "density": z + 1.0}
    F0 = LevelField(_make_hierarchy([(0, le, re, dims, fields)], time=0.0),
                    ("Bx", "By", "Bz"), ("vx", "vy", "vz"), "density")
    F1 = LevelField(_make_hierarchy([(0, le, re, dims, fields)], time=np.pi / 4),
                    ("Bx", "By", "Bz"), ("vx", "vy", "vz"), "density")

    p0 = np.array([[0.2, 0.0, 0.1], [0.0, -0.15, -0.2]])
    p1 = advect(F0, F1, p0, dt=np.pi / 4)
    want = np.array([[0.0, 0.2, 0.1], [0.15, 0.0, -0.2]])
    assert np.allclose(p1, want, atol=2e-3)

    # LineTracker stores a velocity-only snapshot in prev and tracks across steps cleanly
    tracker = LineTracker([("Cloud", 0.3, "origin", 8, 0.25, 0.1)], steps_per_radius=40, npts=24, log=lambda *_: None)
    fr0, gap0 = tracker.step(F0)
    assert gap0 is None and len(fr0["sets"]["Cloud"]["ids"]) > 0
    assert tracker.prev.B == () and tracker.prev.rho is None and tracker.prev.V == ("vx", "vy", "vz")
    fr1, gap1 = tracker.step(F1)
    assert gap1 is not None and gap1["sets"]["Cloud"]["survived"] > 0
