"""
Loader behaviour needed for data from codes other than Athena++ and SWIFT
(found by running yt sample data: Enzo IsolatedGalaxy, GIZMO gizmo_mhd_mwdisk).
No yt needed: tiny stand-ins for the yt objects.
"""
import numpy as np
import pytest
from scipy.spatial import cKDTree

from astrocanvas.backend.load.particle_data import load_particles, periodic_match
from astrocanvas.backend.load.volume_data import (
    _cross_level_overlaps,
)


class _Arr:
    def __init__(self, v):
        self.v = np.asarray(v, dtype=np.float64)
        self.value = self.v
        self.units = "code"

    def to_value(self, unit=None):
        return self.v

    def to(self, unit):
        return self


class _DS:
    """A GIZMO-like particle dataset: yt gives the standard fields whatever the on-disk names."""
    _sph_ptypes = ("PartType0",)

    def __init__(self, n=50):
        rng = np.random.default_rng(0)
        self._data = {
            ("PartType0", "Coordinates"): rng.uniform(0, 1, (n, 3)),
            ("PartType0", "Masses"): np.full(n, 2.0),
            ("PartType4", "Coordinates"): rng.uniform(0, 1, (5, 3)),
        }
        self.field_list = list(self._data)
        self._data.update({
            ("PartType0", "particle_position"): self._data["PartType0", "Coordinates"],
            ("PartType0", "smoothing_length"): np.full(n, 0.1),
            ("PartType0", "particle_mass"): np.full(n, 2.0),
            ("PartType0", "density"): np.full(n, 3.0),
            ("PartType4", "particle_position"): self._data["PartType4", "Coordinates"],
        })
        self.derived_field_list = list(self._data)
        self.particle_types = ("PartType0", "PartType4")
        self.domain_left_edge = _Arr([0, 0, 0])
        self.domain_right_edge = _Arr([1, 1, 1])
        self.domain_width, self.periodicity = _Arr([1, 1, 1]), (True, True, True)
        self.length_unit = self.mass_unit = self.time_unit = _Arr(1.0)
        self.current_time = _Arr(0.0)

    def all_data(self):
        return {k: _Arr(v) for k, v in self._data.items()}


def test_load_particles_reads_yt_standard_fields():
    p = load_particles(_DS(), ptype="PartType0", fields=["smoothing_length", "particle_mass", "density"])
    assert p.N == 50
    assert np.all(p["smoothing_length"] == 0.1)
    assert np.all(p["particle_mass"] == 2.0)
    assert np.all(p["density"] == 3.0)


def test_gas_means_the_sph_particle_type():
    p = load_particles(_DS(), ptype="gas", fields="particle_mass")
    assert p.N == 50 and np.all(p["particle_mass"] == 2.0)


def test_only_named_fields_are_read():
    assert list(load_particles(_DS(), ptype="PartType0").fields.keys()) == []


def test_missing_smoothing_length_says_what_to_do(monkeypatch):
    from astrocanvas.backend.load import loaders
    from astrocanvas.backend.settings import ConfigError
    monkeypatch.setattr(loaders, "_yt_load", lambda path, options: _DS())
    options = {"ptype": "PartType4", "fields": ["smoothing_length"], "derived": [], "yt": {}}
    with pytest.raises(ConfigError, match='"op": "smoothing_length"'):
        loaders.load_particle_snapshot("snap.hdf5", options, {}, {})


@pytest.mark.parametrize("dataset_type", ["swift", "gadget_hdf5"])
def test_neighbour_smoothing_length(dataset_type):
    pytest.importorskip("numba")
    from astrocanvas.backend.calculate.steps import smoothing_length
    from astrocanvas.backend.calculate.sph_to_grid import sph_to_grid
    n = 3000
    ds = _DS()
    ds.dataset_type, ds.cosmological_simulation = dataset_type, True
    x = np.random.default_rng(1).uniform(0, 1, (n, 3))
    x[: n // 2] = 0.005 + 0.01 * x[: n // 2]              # half of it in a clump next to the edges
    x[0] = [-1e-18, 1.0, 0.5]                             # on the edge
    ds._data.update({("PartType1", "particle_position"): x, ("PartType1", "particle_mass"): np.full(n, 1.0 / n)})
    ds.derived_field_list = list(ds._data)
    p = load_particles(ds, ptype="PartType1", fields=["particle_mass"])
    p.fields.data.update(smoothing_length(p, smoothing_length.options, {}))
    rho = sph_to_grid(p, "particle_mass", "smoothing_length", res=32, intensive=False).fields["particle_mass"]
    assert rho.mean() == pytest.approx(1.0, rel=0.03)     # all the mass
    radius = p["smoothing_length"] * p.kernel_gamma       # the same radius whatever the code's kernel_gamma
    for i in (0, 10, 2000, 2999, int(np.argmax(x[:, 0]))):
        d = np.abs(x - x[i]) % 1.0
        d = np.sqrt((np.minimum(d, 1 - d) ** 2).sum(axis=1))      # across the periodic edges
        assert radius[i] == pytest.approx(np.sort(d)[63])
    assert np.median(radius[1:1500]) < 0.05 * np.median(radius[1500:])


@pytest.mark.parametrize("n", [1, 5])
def test_neighbour_smoothing_length_of_few_particles(n):
    from astrocanvas.backend.calculate.field_ops import neighbour_smoothing_length
    from astrocanvas.backend.load.particle_data import SPHFields, SPHParticleData
    p = SPHParticleData(coordinates=np.random.default_rng(0).uniform(0, 1, (n, 3)), fields=SPHFields(), time=0.0)
    h = neighbour_smoothing_length(p)
    assert np.all(np.isfinite(h)) and np.all((h > 0) == (n > 1))


def test_unknown_ptype_names_the_ones_there():
    with pytest.raises(KeyError, match="PartType4"):
        load_particles(_DS(), ptype="stars")


class _Grid:
    def __init__(self, gid, level, le, re):
        self.id, self.Level = gid, level
        self.LeftEdge, self.RightEdge = _Arr(le), _Arr(re)


def test_nested_grids_count_as_overlap():
    # Enzo/FLASH keep the parent grid under its refined child
    parent = _Grid(1, 0, [0, 0, 0], [1, 1, 1])
    child = _Grid(2, 1, [0.25, 0.25, 0.25], [0.75, 0.75, 0.75])
    assert _cross_level_overlaps([parent, child]) == [(1, 2, 1)]


def test_leaf_only_grids_touching_faces_do_not_overlap():
    # Athena++ stores leaves only: a fine block next to a coarse one shares a face
    coarse = _Grid(1, 0, [0, 0, 0], [0.5, 1, 1])
    fine = _Grid(2, 1, [0.5, 0, 0], [0.75, 0.25, 0.25])
    assert _cross_level_overlaps([coarse, fine]) == []


@pytest.mark.parametrize("dataset_type, radius", [("swift", 1.936492), ("gadget_hdf5", 1.0), ("gizmo_hdf5", 1.0),
                                                  ("arepo_hdf5", 1.936492), ("tipsy", 1.0)])
def test_kernel_radius_follows_the_code(dataset_type, radius, tmp_path):
    """GADGET, GIZMO and Tipsy give the full radius; SWIFT (and yt for AREPO) a shorter length."""
    pytest.importorskip("numba")
    from astrocanvas.backend.calculate.field_ops import crop_particles
    from astrocanvas.backend.calculate.sph_to_grid import sph_to_grid
    from astrocanvas.backend.export.h5 import load, save

    ds = _DS(n=1)
    ds.dataset_type = dataset_type
    ds._data["PartType0", "particle_position"] = np.array([[0.5, 0.5, 0.5]])
    p = load_particles(ds, ptype="gas", fields=["particle_mass", "smoothing_length"])
    assert np.all(p["smoothing_length"] == 0.1)     # as on disk
    save(str(tmp_path / "p.h5"), {"gas": p})
    # the ratio survives cropping, filtering, and saving
    for q, scale in ((p, 1), (p.filter(np.ones(1, dtype=bool)), 1), (load(str(tmp_path / "p.h5"))["gas"][0], 1),
                     (crop_particles(p, None, "smoothing_length", 2.0), 2), (crop_particles(p, {"center": [0.5] * 3, "size": 1.0}, "smoothing_length"), 1)):
        rho = sph_to_grid(q, "particle_mass", "smoothing_length", res=64, intensive=False).fields["particle_mass"]
        x = np.abs((np.arange(64) + 0.5) / 64 - 0.5)[np.nonzero(rho.any(axis=(1, 2)))[0]].max()
        assert x < 0.1 * radius * scale < x + 2 / 64
        assert rho.sum() / 64 ** 3 == pytest.approx(2.0, rel=0.03)      # all the mass


@pytest.mark.parametrize("wraps", [True, False])
def test_periodic_match_tells_a_periodic_box_from_a_cut_out(wraps):
    rng = np.random.default_rng(1)
    big = rng.uniform(0, 1, (20000, 3))
    if wraps:      # densities summed in the periodic unit box itself
        x, around = big, {"boxsize": 1.0}
    else:          # densities summed in a box twice as large, then the middle cut out
        big = rng.uniform(-0.5, 1.5, (160000, 3))
        x, around = big[((big >= 0) & (big < 1)).all(axis=1)], {}
    h, m = 0.09, 1.0
    source = cKDTree(big, **around)
    rho = np.empty(len(x))
    for i, near in enumerate(source.query_ball_point(x, h)):
        d = big[near] - x[i]
        if wraps:
            d -= np.round(d)
        u = np.linalg.norm(d, axis=1) / h
        rho[i] = 8 / np.pi / h ** 3 * np.where(u < 0.5, 1 - 6 * u ** 2 + 6 * u ** 3, 2 * (1 - u) ** 3).sum()
    inside, faces = periodic_match(x, np.full(len(x), h), np.full(len(x), m), rho, [1.0, 1.0, 1.0])
    assert inside > 0.99
    assert (faces > 0.99) if wraps else (faces < 0.75 * inside)      # the rule of checked_period
