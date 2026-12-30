import base64

import numpy as np
import pytest

from astrocanvas.backend.calculate.field_lines import (
    LevelField, UnifiedLineTracker, trace_adaptive, advect,
)
from astrocanvas.backend.load.volume_data import FieldHierarchy, GridBlock


class UniformField:
    """Vector field on a uniform cell-centred grid; x = 1D cell centres (same on all axes),
    comps = three arrays indexed [x, y, z]."""

    def __init__(self, x, comps, scalars=None, vel=None):
        self.x0, self.dx = float(x[0]), float(x[1] - x[0])
        self.comps, self.scalars, self.vcomps = comps, scalars or {}, vel
        self.lo, self.hi = float(x[0]), float(x[-1])

    def _idx(self, p):
        return ((p - self.x0) / self.dx).T

    def vec(self, p):
        from scipy.ndimage import map_coordinates
        i = self._idx(p)
        return np.stack([map_coordinates(c, i, order=1, mode="nearest") for c in self.comps], -1)

    def scalar(self, name, p):
        from scipy.ndimage import map_coordinates
        return map_coordinates(self.scalars[name], self._idx(p), order=1, mode="nearest")

    def vel(self, p):
        from scipy.ndimage import map_coordinates
        i = self._idx(p)
        return np.stack([map_coordinates(c, i, order=1, mode="nearest") for c in self.vcomps], -1)

    def cell_size(self, p):
        return np.full(len(p), self.dx)

    def inside(self, p):
        return np.all((p >= self.lo) & (p <= self.hi), axis=1)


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
    L = trace_adaptive(F, np.array([[0.1, -0.05, 0.0]]), 0.1, 0.5, max_len=0.8)
    assert L.n_lines == 1
    p = L.line(0)
    assert np.allclose(p[:, 0], 0.1, atol=1e-5) and np.allclose(p[:, 1], -0.05, atol=1e-5)
    assert p[:, 2].min() < -0.35 and p[:, 2].max() > 0.35
    assert np.allclose(L.fields["Bmag"], 2.0)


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
    from astrocanvas.backend.calculate.field_lines import resample_lines
    F = _uniform_bz()
    L = trace_adaptive(F, np.array([[0.0, 0.0, 0.1]]), 0.1, 0.5, max_len=0.6)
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
    L = trace_adaptive(F, np.array([[0.1, -0.05, 0.0]]), 0.1, 0.5, max_len=0.8)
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

    # the tracker keeps a velocity-only snapshot in prev and tracks across steps cleanly
    tracker = UnifiedLineTracker(n_lines=16, npts=24, log=lambda *_: None)
    fr0, gap0 = tracker.step(F0)
    assert gap0 is None and len(fr0["sets"]["unified"]["ids"]) > 0
    assert tracker.prev.B == () and tracker.prev.rho is None and tracker.prev.V == ("vx", "vy", "vz")
    fr1, gap1 = tracker.step(F1)
    assert gap1["carried"] == len(fr0["sets"]["unified"]["ids"]) and gap1["survived"] > 0


def test_line_tracker_max_jump_rejection_and_core_follows_the_densest_cell():
    n = 16
    le, re, dims = [-0.5] * 3, [0.5] * 3, [n] * 3
    X, Y, Z = _cell_centres(le, re, dims)
    z = np.zeros((n, n, n), np.float64)
    # Frame 0: uniform B along z, peak density near (0.0, 0.0, 0.0)
    rho0 = np.exp(-(X**2 + Y**2 + Z**2) / 0.02)
    f0 = {"Bx": z, "By": z, "Bz": z + 1.0, "vx": z, "vy": z, "vz": z, "density": rho0}
    # Frame 1: B abruptly rotated 90 deg to x (simulating a separatrix/topological jump), peak shifted to (0.2, 0, 0)
    rho1 = np.exp(-((X - 0.2) ** 2 + Y**2 + Z**2) / 0.02)
    f1 = {"Bx": z + 1.0, "By": z, "Bz": z, "vx": z, "vy": z, "vz": z, "density": rho1}
    F0 = LevelField(_make_hierarchy([(0, le, re, dims, f0)], time=0.0), ("Bx", "By", "Bz"), ("vx", "vy", "vz"), "density")
    F1 = LevelField(_make_hierarchy([(0, le, re, dims, f1)], time=0.1), ("Bx", "By", "Bz"), ("vx", "vy", "vz"), "density")

    tracker = UnifiedLineTracker(n_lines=24, npts=24, max_jump=0.15, log=lambda *_: None)
    fr0, _ = tracker.step(F0)
    ids0 = set(fr0["sets"]["unified"]["ids"])
    fr1, gap1 = tracker.step(F1)
    assert gap1["jumped"] > 0
    # Rejected lines must not keep their old ids
    assert gap1["survived"] < len(ids0)
    # a centre that lags behind would put the smallest lines beside the core
    assert np.allclose(fr1["core"], F1.densest())


def test_smallest_scale_follows_the_finest_cells():
    from astrocanvas.backend.calculate.field_lines import _domain_scales
    h, *_ = _general_box((0, 0, 0), (1, 1, 1), (64, 64, 64), levels=3)
    F = LevelField(h, ("Bx", "By", "Bz"), None, "density")
    assert _domain_scales(F) == (0.5, pytest.approx(8 / 64 / 16))


def test_long_line_keeps_its_bend_close_to_the_core():
    from astrocanvas.backend.calculate.field_lines import _resample
    x = np.linspace(-50, 50, 20001)
    line = np.stack([x, np.full_like(x, 0.1), np.zeros_like(x)], 1)
    near = lambda p: np.linalg.norm(np.diff(p, axis=0), axis=1)[np.abs(p[:-1, 0]).argmin()]
    even, spaced = _resample(line, 96), _resample(line, 96, np.zeros(3), 0.1)
    assert near(spaced) < 0.05 * near(even)
    assert np.allclose(spaced[[0, -1]], line[[0, -1]]) and np.linalg.norm(np.diff(spaced, axis=0), axis=1).max() < 8 * near(even)


def test_jump_check_is_relative_to_the_size_of_each_line():
    """A small line around the core that is swapped for another one is replaced, although it moved by
    little compared with the box; the large lines around it did not change and all stay."""
    n = 32
    lv = []
    for turned in (False, True):
        specs = []
        for L, half in enumerate((0.5, 0.05, 0.005)):
            X, Y, Z = _cell_centres([-half] * 3, [half] * 3, [n] * 3)
            z = np.zeros((n, n, n))
            turn = np.exp(-(X**2 + Y**2 + Z**2) / 0.006**2) if turned else z
            specs.append((L, [-half] * 3, [half] * 3, [n] * 3,
                          {"Bx": 20 * turn, "By": z, "Bz": z + 1.0, "vx": z, "vy": z, "vz": z,
                           "density": np.exp(-(X**2 + Y**2 + Z**2) / 1e-5)}))
        lv.append(LevelField(_make_hierarchy(specs, time=0.1 * turned), ("Bx", "By", "Bz"), ("vx", "vy", "vz"), "density"))
    tracker = UnifiedLineTracker(n_lines=60, npts=48, log=lambda *_: None)
    d0 = tracker.step(lv[0])[0]["sets"]["unified"]
    fr1, gap = tracker.step(lv[1])
    kept = set(fr1["sets"]["unified"]["ids"][~fr1["sets"]["unified"]["new"]])
    assert gap["jumped"] > 0
    large = set(d0["ids"][d0["r_scale"] > 0.05])
    assert len(large) and len(large - kept) <= 6                 # at most the tenth that is renewed anyway


def test_field_lines_step():
    from astrocanvas.backend.calculate.steps import field_lines

    n = 16
    z = np.zeros((n, n, n), np.float64)
    fields = {"Bx": z, "By": z, "Bz": z + 1.0, "vx": z, "vy": z, "vz": z, "density": z + 1.0}

    h_amr = _make_hierarchy([
        (0, [-0.5] * 3, [0.5] * 3, [n] * 3, fields),
        (1, [-0.1] * 3, [0.1] * 3, [n] * 3, fields),
        (2, [-0.01] * 3, [0.01] * 3, [n] * 3, fields),
    ], time=0.0)

    cfg = {
        "loading": {"type": "volume", "layout": "levels", "fields": ["Bx", "By", "Bz", "vx", "vy", "vz", "density"]},
        "export": {"workers": 1, "resume": True},
    }
    from astrocanvas.backend.settings import step_options
    opts = step_options(field_lines, {"op": "field_lines",
                                      "input": {"magnetic_field": ["Bx", "By", "Bz"], "velocity": ["vx", "vy", "vz"], "density": "density"},
                                      "settings": {"n_lines": 24, "points_per_line": 16}})
    assert field_lines.validate(opts, cfg) == []
    ctx = {}
    field_lines(h_amr, opts, ctx)
    assert "field_lines" in h_amr.lines
    assert set(h_amr.lines["field_lines"]["sets"].keys()) == {"unified"}
    u = h_amr.lines["field_lines"]["sets"]["unified"]
    assert "r_scale" in u and "logB" in u


def _general_box(lo, size, n, strength=1.0, levels=1):
    """Tilted field that strengthens towards the densest cell, which sits away from the box centre."""
    lo, size = np.asarray(lo, float), np.asarray(size, float)
    core = lo + 0.6 * size
    specs = []
    for L in range(levels):
        half = 0.5 * size / 4 ** L
        mid = lo + 0.5 * size if L == 0 else core
        le, re = mid - half, mid + half
        X, Y, Z = _cell_centres(le, re, n)
        r2 = ((X - core[0]) ** 2 + (Y - core[1]) ** 2 + (Z - core[2]) ** 2) / np.min(size) ** 2
        z = np.zeros(X.shape)
        specs.append((L, le, re, n, {"Bx": z + 0.3 * strength, "By": z, "Bz": strength * (1 + 1 / (1 + 50 * r2)),
                                     "vx": z, "vy": z, "vz": z, "density": 1 / (1e-3 + r2)}))
    return _make_hierarchy(specs), lo, lo + size


@pytest.mark.parametrize("lo, size, n, strength, levels", [
    ([0, 0, 0], [1, 1, 1], [32] * 3, 1.0, 1),                      # corner at the origin, one grid
    ([0, 0, 0], [1, 1, 1], [32] * 3, 1.0, 3),                      # the same with AMR levels
    ([-2, 10, 5], [1, 1, 4], [16, 16, 64], 1e-6, 1),               # far from the origin, not cubic, weak field
    ([3e21, 3e21, 3e21], [1e21, 1e21, 1e21], [32] * 3, 1e6, 1),    # cm and a strong field
])
def test_field_lines_work_in_any_box(tmp_path, monkeypatch, lo, size, n, strength, levels):
    from astrocanvas.backend.calculate.field_lines import dense_lines
    from astrocanvas.backend.calculate.steps import field_lines
    from astrocanvas.backend.export.lines import read_lines
    from astrocanvas.backend.export.objects import LinesObject
    from astrocanvas.viewer import build as viewer
    size = np.asarray(size, float)
    h, lo, hi = _general_box(lo, size, n, strength, levels)
    from astrocanvas.backend.settings import step_options
    field_lines(h, step_options(field_lines, {"op": "field_lines",
                                              "input": {"magnetic_field": ["Bx", "By", "Bz"], "velocity": ["vx", "vy", "vz"], "density": "density"},
                                              "settings": {"n_lines": 60, "points_per_line": 32}}), {})
    d = h.lines["field_lines"]["sets"]["unified"]
    assert len(d["ids"]) > 30 and np.abs(d["points"]).max() <= 1.0001
    P = d["points"] * d["R"] + d["centre"]
    span = P.max(0) - P.min(0)
    assert np.all(P >= lo - 1e-5 * size) and np.all(P <= hi + 1e-5 * size) and np.all(span > 0.5 * np.min(size))

    # export.space moves and scales the lines like the volumes: here into [-5, 5] along the longest side
    cfg = {"export": {"blender": {"dir": str(tmp_path)}, "space": {"center": True, "fit": 10}}}
    res = LinesObject().write(h.lines["field_lines"], "L", 0, {}, cfg, {})
    (s,) = dense_lines(read_lines(str(tmp_path), "L"))
    world = (s["points"] + s["shift"][:, None, None]) * s["scale"]
    want = 5 * size / np.max(size)
    assert np.all(np.abs(world) <= want * 1.001) and np.all(np.ptp(world[0], axis=(0, 1)) > 0.5 * np.min(want))

    # the web page gets the same positions, and |B| survives whatever its unit
    monkeypatch.setattr(viewer, "object_files", lambda rec, name: res["files"])
    (e,) = viewer.line_sets("", {"frames": [{"frame": 0}]}, "L", {0: 0})
    fr = e["_frame_arrays"]["0"]
    raw = np.frombuffer(base64.b64decode(fr["points"]), "<" + fr["points_dtype"]).reshape(-1, 3)
    page = (raw / 32767 if fr["points_dtype"] == "i2" else raw) * e["R"] + fr["centre"]
    assert np.allclose(page, world[0].reshape(-1, 3), atol=2e-3)
    b = np.frombuffer(base64.b64decode(fr["bmag"]), "<" + fr["bmag_dtype"])
    assert np.all(np.isfinite(b)) and np.allclose(b, s["bmag"][0].ravel(), rtol=2e-3)
    assert 0 < e["bmin"] < e["bmax"]


def test_new_lines_go_to_the_scales_with_the_fewest():
    from astrocanvas.backend.calculate.field_lines import LineData, _pick_scarce
    line = lambda r: np.stack([np.full(8, r), np.zeros(8), np.linspace(-r, r, 8)], 1)
    radii = [0.4] * 5 + [0.01] * 5
    L = LineData(np.concatenate([line(r) for r in radii]), np.arange(len(radii) + 1) * 8)
    pick = lambda have: _pick_scarce(L, list(range(10)), 4, np.zeros(3), 0.005, 0.5, have or ())
    assert sum(i >= 5 for i in pick(None)) == 2                               # both scales alike
    assert all(i >= 5 for i in pick([line(0.4)] * 6))               # large lines are there already
