"""
Loader behaviour needed for data from codes other than Athena++ and SWIFT
(found by running yt sample data: Enzo IsolatedGalaxy, GIZMO gizmo_mhd_mwdisk).
No yt needed: tiny stand-ins for the yt objects.
"""
import numpy as np
import pytest

from astrocanvas.backend.load.particle_data import load_particles
from astrocanvas.backend.load.volume_data import (
    FieldHierarchy, GridBlock, _cross_level_overlaps,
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


def test_preview_with_blocks_of_different_shapes(tmp_path):
    pytest.importorskip("matplotlib")
    h = FieldHierarchy(unit={})
    h.add_block(0, GridBlock(block_id=0, left_edge=np.zeros(3), right_edge=np.ones(3),
                             dims=np.array([8, 8, 8]), fields={"density": np.ones((8, 8, 8))}),
                cell_size=np.full(3, 1 / 8))
    h.add_block(1, GridBlock(block_id=1, left_edge=np.full(3, 0.25), right_edge=np.array([0.75, 0.75, 0.625]),
                             dims=np.array([8, 8, 6]), fields={"density": np.ones((8, 8, 6))}),
                cell_size=np.full(3, 1 / 16))
    out = tmp_path / "preview.png"
    h.analyze_field_data(fields="density", output_path=str(out), slice_pos=0.5)
    assert out.exists()
