"""
Loader behaviour needed for data from codes other than Athena++ and SWIFT
(found by running yt sample data: Enzo IsolatedGalaxy, GIZMO gizmo_mhd_mwdisk).
No yt needed: tiny stand-ins for the yt objects.
"""
import numpy as np
import pytest

from astrocanvas.backend.load.particle_data import load_particles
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
    p = load_particles(_DS(), ptype="PartType0")
    assert p.N == 50
    assert np.all(p.smoothing_lengths == 0.1)
    assert np.all(p.masses == 2.0)
    assert np.all(p.densities == 3.0)


def test_gas_means_the_sph_particle_type():
    p = load_particles(_DS(), ptype="gas")
    assert p.N == 50 and np.all(p.masses == 2.0)


def test_missing_standard_fields_fall_back_with_warnings():
    with pytest.warns(UserWarning):
        p = load_particles(_DS(), ptype="PartType4")
    assert p.N == 5 and np.all(p.masses == 1.0) and np.all(p.smoothing_lengths == 1.0)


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
    p = load_particles(ds, ptype="gas")
    assert np.all(p.smoothing_lengths == 0.1)     # as on disk
    save(str(tmp_path / "p.h5"), {"gas": p})
    # the ratio survives cropping, filtering, and saving
    for q, scale in ((p, 1), (p.filter(np.ones(1, dtype=bool)), 1), (load(str(tmp_path / "p.h5"))["gas"][0], 1),
                     (crop_particles(p, None, 2.0), 2), (crop_particles(p, {"center": [0.5] * 3, "size": 1.0}), 1)):
        rho = sph_to_grid(q, fields="density", res=64).fields["density"]
        x = np.abs((np.arange(64) + 0.5) / 64 - 0.5)[np.nonzero(rho.any(axis=(1, 2)))[0]].max()
        assert x < 0.1 * radius * scale < x + 2 / 64
        assert rho.sum() / 64 ** 3 == pytest.approx(2.0, rel=0.03)      # all the mass
