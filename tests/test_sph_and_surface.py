"""SPH deposition and surface placement (needs numba and scikit-image, no yt)."""
import numpy as np
import pytest

pytest.importorskip("numba")

from astrocanvas.Backend.particle_data import SPHParticleData, SPHFields
from astrocanvas.Backend.sph_particle_to_grid import sph_to_grid
from astrocanvas.Backend.volume_data import FieldHierarchy, GridBlock
from astrocanvas.Backend.workflow import _frame_range, _preview_slab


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


def test_surface_vertices_are_in_world_units():
    pytest.importorskip("skimage")
    from astrocanvas.Backend.grid_to_surface import grid_to_surface
    block = _sphere_block((3.0, 4.0, 5.0))
    s = grid_to_surface(block, threshold=0.25, field="density", center=False, plot_surface=False)
    np.testing.assert_allclose(s.vertices.mean(axis=0), [3.6, 4.5, 5.4], atol=0.01)
    s = grid_to_surface(block, threshold=0.25, field="density", center=True, plot_surface=False)
    np.testing.assert_allclose(s.vertices.mean(axis=0), [0.1, 0.0, -0.1], atol=0.01)
    r = np.linalg.norm(s.vertices - [0.1, 0.0, -0.1], axis=1)
    assert r.mean() == pytest.approx(0.25, abs=0.01)


def test_write_obj(tmp_path):
    from astrocanvas.Backend.grid_to_surface import write_obj
    path = tmp_path / "t.obj"
    write_obj(str(path), np.eye(3), np.array([[0, 1, 2]]))
    lines = path.read_text().splitlines()
    assert lines[-1] == "f 1 2 3" and sum(l.startswith("v ") for l in lines) == 3


def test_num_snapshot_is_a_count():
    assert _frame_range(None, None, 10) == (None, 9)
    assert _frame_range(5, None, 10) == (5, 14)
    assert _frame_range(2, 7, None) == (2, 7)
    with pytest.raises(ValueError):
        _frame_range(0, 5, 3)


def test_preview_slab_keeps_one_cell():
    h = FieldHierarchy(unit={}, layout="levels")
    big = np.random.default_rng(0).random((8, 8, 8))
    h.add_block(level=0, block=GridBlock(block_id=0, left_edge=np.zeros(3), right_edge=np.ones(3),
                                         dims=np.array([8, 8, 8]), fields={"density": big}),
                cell_size=np.full(3, 1 / 8))
    slab, pos = _preview_slab(h, "density")
    b = slab.levels[0].blocks[0]
    assert pos == 0.5 and b.fields["density"].shape == (1, 8, 8)
    np.testing.assert_array_equal(b.fields["density"][0], big[4])
    assert h.levels[0].blocks[0].fields["density"].shape == (8, 8, 8)


def test_builtin_colormaps_match_matplotlib():
    import importlib.util, os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Blender_Effect", "colormaps.py")
    spec = importlib.util.spec_from_file_location("astrovis_colormaps", path)
    cmaps = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cmaps)    # no bpy needed
    mpl = pytest.importorskip("matplotlib")
    for name in cmaps.available():
        for t in np.linspace(0, 1, 101):
            np.testing.assert_allclose(cmaps.get_cmap(name)(t)[:3], mpl.colormaps[name](t)[:3], atol=0.03)
