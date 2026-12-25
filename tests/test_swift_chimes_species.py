"""Tests for backend/plugin/swift_chimes_species.py."""
import logging
import numpy as np

from astrocanvas.backend.plugin.swift_chimes_species import (
    ELEMENT_MAP,
    MOLECULE_MAP,
    generate_species_fraction_fields,
    species_fraction,
)


class _FakeData(dict):
    pass


class _FakeDS:
    def __init__(self, arr):
        self._data = _FakeData({("PartType0", "SpeciesFractions"): arr})

    def all_data(self):
        return self._data


def test_element_species_normalizes_and_handles_zero_total():
    # 3 particles, 160 species columns; H uses columns 1 (HI), 2 (HII), 3 (Hm)
    arr = np.zeros((3, 160), dtype=np.float64)
    arr[0, [1, 2, 3]] = [1.0, 3.0, 0.0]   # total = 4.0 -> [0.25, 0.75, 0.0]
    arr[1, [1, 2, 3]] = [0.0, 0.0, 0.0]   # total = 0.0 -> stays [0, 0, 0] (no NaN)
    arr[2, [1, 2, 3]] = [2.0, 2.0, 4.0]   # total = 8.0 -> [0.25, 0.25, 0.5]

    ds = _FakeDS(arr)
    fields = generate_species_fraction_fields(ds, "H")
    assert set(fields) == {"HI_fraction", "HII_fraction", "Hm_fraction"}

    # Called without data -> reads ds.all_data()
    hi = fields["HI_fraction"]()
    hii = fields["HII_fraction"]()
    hm = fields["Hm_fraction"]()
    assert hi.flags["C_CONTIGUOUS"]
    assert np.allclose(hi, [0.25, 0.0, 0.25])
    assert np.allclose(hii, [0.75, 0.0, 0.25])
    assert np.allclose(hm, [0.0, 0.0, 0.5])

    # Called with explicit data -> reads the passed snapshot instead of ds
    arr2 = np.zeros((2, 160), dtype=np.float64)
    arr2[0, [1, 2, 3]] = [3.0, 1.0, 0.0]
    other = _FakeData({("PartType0", "SpeciesFractions"): arr2})
    assert np.allclose(fields["HI_fraction"](other), [0.75, 0.0])


def test_molecule_species_reads_column_directly():
    arr = np.zeros((2, 160), dtype=np.float64)
    arr[:, MOLECULE_MAP["CO"]] = [0.12, 0.34]
    ds = _FakeDS(arr)
    fields = generate_species_fraction_fields(ds, "CO")
    assert list(fields) == ["CO_fraction"]
    out = fields["CO_fraction"]()
    assert out.flags["C_CONTIGUOUS"]
    assert np.allclose(out, [0.12, 0.34])


def test_unknown_species_returns_empty_and_warns(caplog):
    ds = _FakeDS(np.zeros((2, 160), dtype=np.float64))
    with caplog.at_level(logging.WARNING, logger="astrocanvas"):
        fields = generate_species_fraction_fields(ds, "Unobtainium")
    assert fields == {}
    assert "Unobtainium" in caplog.text


def test_species_fraction_plugin_entrypoint():
    ds = _FakeDS(np.zeros((2, 160), dtype=np.float64))
    fields = species_fraction(ds, {"element": "N"})
    expected = {f"{name}_fraction" for name, _ in ELEMENT_MAP["N"]}
    assert set(fields) == expected


def test_free_electrons_are_read_as_they_are():
    arr = np.zeros((2, 160))
    arr[:, 0] = [0.1, 1.1]
    fields = species_fraction(_FakeDS(arr), {"element": "elec"})
    assert np.allclose(fields["elec_fraction"](), [0.1, 1.1])
