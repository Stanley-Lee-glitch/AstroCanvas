"""Tests for backend/load/loaders.py."""
import numpy as np
import pytest

from astrocanvas.backend.load import loaders
from astrocanvas.backend.snapshot_loop import ConfigError


class _FakeQuantity:
    def __init__(self, arr):
        self._arr = np.asarray(arr, dtype=np.float64)
        self.v = self._arr
        self.value = self._arr
        self.units = "code"

    def to_value(self, *args, **kwargs):
        return self._arr

    def to(self, *args, **kwargs):
        return self


class _FakeAllData(dict):
    pass


class _FakeParticleDS:
    def __init__(self, ptype="PartType0", extra_fields=None):
        self.current_time = _FakeQuantity(1.25)
        self.domain_left_edge = _FakeQuantity([0.0, 0.0, 0.0])
        self.domain_right_edge = _FakeQuantity([1.0, 1.0, 1.0])
        self.length_unit = _FakeQuantity(1.0)
        self.mass_unit = _FakeQuantity(1.0)
        self.time_unit = _FakeQuantity(1.0)
        base = {
            (ptype, "Coordinates"): _FakeQuantity(np.zeros((2, 3))),
            (ptype, "SmoothingLength"): _FakeQuantity(np.ones(2)),
            (ptype, "Masses"): _FakeQuantity(np.ones(2)),
            (ptype, "Density"): _FakeQuantity(np.full(2, 2.0)),
        }
        for name, vals in (extra_fields or {}).items():
            base[(ptype, name)] = _FakeQuantity(vals)
        self.field_list = list(base.keys())
        base.update({
            (ptype, "particle_position"): base[(ptype, "Coordinates")],
            (ptype, "smoothing_length"): base[(ptype, "SmoothingLength")],
            (ptype, "particle_mass"): base[(ptype, "Masses")],
            (ptype, "density"): base[(ptype, "Density")],
        })
        self._data = _FakeAllData(base)
        self.derived_field_list = list(base.keys())

    def all_data(self):
        return self._data


def test_load_particle_snapshot_unknown_ptype_raises_config_error(monkeypatch):
    ds = _FakeParticleDS(ptype="PartType0")
    monkeypatch.setattr(loaders, "_yt_load", lambda path, opts: ds)
    options = {"ptype": "PartType9", "fields": [], "derived": [], "yt": {}}
    with pytest.raises(ConfigError, match="PartType9"):
        loaders.load_particle_snapshot("snap_0000.hdf5", options, {"snapshot": {"name": "s"}}, {})


def test_load_particle_snapshot_combines_fields_and_derived(monkeypatch):
    ds = _FakeParticleDS(ptype="PartType0", extra_fields={"Temperature": [100.0, 200.0]})
    monkeypatch.setattr(loaders, "_yt_load", lambda path, opts: ds)
    monkeypatch.setattr(
        loaders,
        "_derived_getters",
        lambda cfg, ds_: {"double_temp": lambda data=None: 2.0 * data["PartType0", "Temperature"].to_value()},
    )
    options = {
        "ptype": "PartType0",
        "fields": ["Temperature"],
        "derived": [{"type": "dummy"}],
        "yt": {},
    }
    pdata = loaders.load_particle_snapshot("snap_0000.hdf5", options, {"snapshot": {"name": "s"}}, {})
    assert np.allclose(pdata["Temperature"], [100.0, 200.0])
    assert np.allclose(pdata["double_temp"], [200.0, 400.0])
