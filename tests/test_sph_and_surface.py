"""SPH deposition and surface placement (needs numba and scikit-image, no yt)."""
import numpy as np
import pytest

pytest.importorskip("numba")

from astrocanvas.backend.load.particle_data import SPHParticleData, SPHFields
from astrocanvas.backend.calculate.sph_to_grid import kernel, kernel_gamma, scatter, sph_to_grid
from astrocanvas.backend.load.volume_data import GridBlock


def _particles(left=(10.0, 10.0, 10.0), size=(1.0, 1.0, 1.0), n=12, mass=2.0, temp=None):
    """A lattice of particles filling the middle half of a box that starts at `left`."""
    left, size = np.asarray(left, float), np.asarray(size, float)
    side = size.min()
    g = (np.arange(n) + 0.5) / n
    pts = np.stack(np.meshgrid(g, g, g, indexing="ij"), -1).reshape(-1, 3)
    coords = left + size / 2 + (pts - 0.5) * side / 2
    N = len(coords)
    spacing = side / 2 / n
    m = np.full(N, mass)
    rho = np.full(N, mass * N / (side / 2) ** 3)
    fields = {"temperature": np.full(N, 100.0) if temp is None else temp}
    return SPHParticleData(coordinates=coords, smoothing_lengths=np.full(N, 1.5 * spacing),
                           masses=m, densities=rho, fields=SPHFields(fields), time=0.0,
                           left_edge=left, right_edge=left + size)


def test_density_is_mass_density_and_conserves_mass():
    p = _particles()
    grid = sph_to_grid(p, fields=["density"], res=48, center=False)
    np.testing.assert_allclose(grid.left_edge, [10, 10, 10])
    np.testing.assert_allclose(grid.right_edge, [11, 11, 11])
    cell_volume = np.prod((grid.right_edge - grid.left_edge) / grid.dims)
    total = grid.fields["density"].sum() * cell_volume
    assert total == pytest.approx(p.masses.sum(), rel=0.02)
    # the gas sits in the middle half of the box, not at the origin corner
    d = grid.fields["density"]
    assert d[24, 24, 24] > 0 and d[2, 2, 2] == 0
    assert d[24, 24, 24] == pytest.approx(p.densities[0], rel=0.1)


def test_intensive_average_and_extensive_density_do_not_crash():
    p = _particles()
    grid = sph_to_grid(p, fields=["temperature", "density"], res=32, intensive=True)
    t = grid.fields["temperature"]
    assert np.allclose(t[t > 0], 100.0, rtol=1e-3)
    grid = sph_to_grid(p, fields=["density"], res=32, intensive=False)
    assert grid.fields["density"].max() > 0


def test_non_cubic_domain_uses_a_cube_and_centres():
    p = _particles(left=(0.0, -2.0, 5.0), size=(2.0, 1.0, 1.0))
    grid = sph_to_grid(p, fields=["density"], res=16, center=False)
    np.testing.assert_allclose(grid.right_edge - grid.left_edge, [2, 2, 2])
    np.testing.assert_allclose(grid.left_edge, [0, -2, 5])
    grid = sph_to_grid(p, fields=["density"], res=16, center=True)
    np.testing.assert_allclose(grid.left_edge, [-1, -1, -1])


def _sphere_block(le, n=32, r=0.25):
    le = np.asarray(le, float)
    c = (np.arange(n) + 0.5) / n
    X, Y, Z = np.meshgrid(c, c, c, indexing="ij")
    f = np.sqrt((X - 0.6) ** 2 + (Y - 0.5) ** 2 + (Z - 0.4) ** 2)
    return GridBlock(block_id=0, left_edge=le, right_edge=le + 1, dims=np.array([n, n, n]), fields={"density": f})


def test_surface_vertices_are_in_data_units():
    pytest.importorskip("skimage")
    from astrocanvas.backend.calculate.field_ops import grid_to_surface
    block = _sphere_block((3.0, 4.0, 5.0))
    s = grid_to_surface(block, threshold=0.25, field="density")
    np.testing.assert_allclose(s.vertices.mean(axis=0), [3.6, 4.5, 5.4], atol=0.01)
    r = np.linalg.norm(s.vertices - [3.6, 4.5, 5.4], axis=1)
    assert r.mean() == pytest.approx(0.25, abs=0.01)


def _serial_scatter(x, y, z, m, h, res, box_x=0.0, box_y=0.0, box_z=0.0):
    """Reference serial SPH scatter matching the original swiftsimio loop."""
    image = np.zeros((res, res, res), dtype=np.float32)
    max_idx = res - 1
    float_res = np.float32(res)
    pixel_width = np.float32(1.0) / float_res
    drop_to_single_cell = pixel_width * np.float32(0.5)
    inv_cell_vol = float_res * float_res * float_res

    xshift_min, xshift_max = (0, 1) if box_x == 0.0 else (-1, int(np.ceil(1.0 / box_x) + 1))
    yshift_min, yshift_max = (0, 1) if box_y == 0.0 else (-1, int(np.ceil(1.0 / box_y) + 1))
    zshift_min, zshift_max = (0, 1) if box_z == 0.0 else (-1, int(np.ceil(1.0 / box_z) + 1))

    for x0, y0, z0, mass, hsml in zip(x, y, z, m, h):
        kw = np.float32(kernel_gamma * hsml)
        span = int(1.0 + kw * float_res)
        for xs in range(xshift_min, xshift_max):
            for ys in range(yshift_min, yshift_max):
                for zs in range(zshift_min, zshift_max):
                    xp = x0 + xs * box_x
                    yp = y0 + ys * box_y
                    zp = z0 + zs * box_z
                    cx = int(np.floor(res * xp))
                    cy = int(np.floor(res * yp))
                    cz = int(np.floor(res * zp))
                    if (
                        cx + span < 0 or cx - span > max_idx
                        or cy + span < 0 or cy - span > max_idx
                        or cz + span < 0 or cz - span > max_idx
                    ):
                        continue
                    if kw < drop_to_single_cell:
                        if 0 <= cx <= max_idx and 0 <= cy <= max_idx and 0 <= cz <= max_idx:
                            image[cx, cy, cz] += mass * inv_cell_vol
                    else:
                        for ix in range(max(0, cx - span), min(cx + span, res)):
                            dx = (np.float32(ix) + np.float32(0.5)) * pixel_width - np.float32(xp)
                            dx2 = dx * dx
                            for iy in range(max(0, cy - span), min(cy + span, res)):
                                dy = (np.float32(iy) + np.float32(0.5)) * pixel_width - np.float32(yp)
                                dy2 = dy * dy
                                for iz in range(max(0, cz - span), min(cz + span, res)):
                                    dz = (np.float32(iz) + np.float32(0.5)) * pixel_width - np.float32(zp)
                                    r = np.sqrt(dx2 + dy2 + dz * dz)
                                    image[ix, iy, iz] += mass * kernel(r, kw)
    return image


@pytest.mark.parametrize("periodic", [False, True])
def test_parallel_scatter_matches_serial_and_conserves_mass(periodic):
    rng = np.random.default_rng(42)
    n = 300
    x = rng.uniform(0.0, 1.0, n).astype(np.float64)
    y = rng.uniform(0.0, 1.0, n).astype(np.float64)
    z = rng.uniform(0.0, 1.0, n).astype(np.float64)
    m = rng.uniform(0.5, 2.5, n).astype(np.float32)
    # Mix of resolved kernels and tiny smoothing lengths (single-cell PIC branch)
    h = rng.uniform(0.02, 0.08, n).astype(np.float32)
    h[:30] = np.float32(0.001)

    res = 32
    box = 1.0 if periodic else 0.0

    got = scatter(x, y, z, m, h, res, box, box, box)
    ref = _serial_scatter(x, y, z, m, h, res, box, box, box)

    np.testing.assert_allclose(got, ref, rtol=1e-5, atol=1e-6)
    cell_vol = (1.0 / res) ** 3
    if periodic:
        # With periodic wrapping, all particle mass stays inside [0, 1]^3
        assert got.sum() * cell_vol == pytest.approx(m.sum(), rel=0.05)
    else:
        assert got.sum() * cell_vol == pytest.approx(ref.sum() * cell_vol, rel=1e-5)


@pytest.mark.parametrize("size", [(1.0, 1.0, 1.0), (2.0, 1.0, 1.0)])
def test_periodic_box_keeps_the_mass_of_edge_particles(size):
    """A uniform gas that fills a periodic box: same density at the edges as inside, and no mass lost."""
    n = 10
    left, size = np.array([3.0, -1.0, 0.0]), np.array(size)
    axes = [np.arange(round(n * s)) / n for s in size]        # the first layer sits exactly on the edge
    coords = left + np.stack(np.meshgrid(*axes, indexing="ij"), -1).reshape(-1, 3)
    N = len(coords)
    p = SPHParticleData(coordinates=coords, smoothing_lengths=np.full(N, 0.15), masses=np.full(N, 1e-3),
                        densities=np.ones(N), fields=SPHFields({"temperature": np.full(N, 100.0)}), time=0.0,
                        left_edge=left, right_edge=left + size, period=size)
    res = 40
    grid = sph_to_grid(p, fields=["density", "temperature"], res=res, center=False)
    ny = round(res / size[0])                                 # cells beside a short side stay empty
    d, t = grid.fields["density"], grid.fields["temperature"]
    np.testing.assert_allclose(d[:, :ny, :ny], 1.0, rtol=0.03)
    np.testing.assert_allclose(t[:, :ny, :ny], 100.0, rtol=1e-3)
    assert not d[:, ny:].any() and not d[:, :, ny:].any()
    assert d.sum() * (size[0] / res) ** 3 == pytest.approx(p.masses.sum(), rel=0.005)
    p.period = None
    assert sph_to_grid(p, fields=["density"], res=res).fields["density"].sum() < 0.95 * d.sum()


def test_period_of_trusts_only_swift_and_cosmological_runs():
    from types import SimpleNamespace
    from astrocanvas.backend.load.particle_data import period_of
    width = SimpleNamespace(to_value=lambda unit: np.array([1.0, 2.0, 3.0]))
    ds = lambda kind, periodic=(True,) * 3, cosmo=0: SimpleNamespace(
        dataset_type=kind, periodicity=periodic, cosmological_simulation=cosmo, domain_width=width)
    np.testing.assert_array_equal(period_of(ds("swift")), [1, 2, 3])
    assert period_of(ds("swift", (False,) * 3)) is None
    assert period_of(ds("gadget_hdf5")) is None               # yt calls every GADGET run periodic
    np.testing.assert_array_equal(period_of(ds("gadget_hdf5", cosmo=1)), [1, 2, 3])


def test_builtin_colormaps_match_matplotlib():
    import importlib.util, os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "astrocanvas", "backend", "calculate", "colormaps.py")
    spec = importlib.util.spec_from_file_location("astrovis_colormaps", path)
    cmaps = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cmaps)    # no bpy needed
    mpl = pytest.importorskip("matplotlib")
    np.testing.assert_allclose([cmaps.get_cmap("grey")(t)[:3] for t in (0, 1)], [[0.25] * 3, [1] * 3])   # the web page's own grey
    pytest.importorskip("cmyt")                       # registers yt's colormaps in matplotlib
    for name in set(cmaps.available()) - {"grey"}:
        reference = mpl.colormaps["cmyt.arbre" if name == "arbre" else name]
        for t in np.linspace(0, 1, 101):
            np.testing.assert_allclose(cmaps.get_cmap(name)(t)[:3], reference(t)[:3], atol=0.03)


def test_particle_file_without_kernel_gamma_loads(tmp_path):
    """The Planet Impact output on Drive was written before kernel_gamma was stored."""
    import h5py
    from astrocanvas.backend.export import h5
    from astrocanvas.backend.load.particle_data import SPHFields, SPHParticleData
    one = np.ones(2)
    path = str(tmp_path / "p.h5")
    h5.save(path, {"p": [SPHParticleData(coordinates=np.zeros((2, 3)), masses=one, densities=one, smoothing_lengths=one, time=0.0,
                                         fields=SPHFields(data={}), units={}, left_edge=np.zeros(3), right_edge=np.ones(3))]})
    with h5py.File(path, "a") as f:
        del f["p/frame_0"].attrs["kernel_gamma"]
    assert h5.load(path)["p"][0].kernel_gamma == pytest.approx(kernel_gamma)
