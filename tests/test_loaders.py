"""Tests for backend/load/loaders.py."""
import numpy as np
import pytest

from astrocanvas.backend.load import loaders
from astrocanvas.backend.snapshot_loop import ConfigError


class _FakeQuantity:
    def __init__(self, arr):
        self._arr = np.asarray(arr, dtype=np.float64)

    def to_value(self, *args, **kwargs):
        return self._arr


class _FakeAllData(dict):
    pass


class _FakeParticleDS:
    def __init__(self, ptype="PartType0", extra_fields=None):
        self.current_time = _FakeQuantity(1.25)
        self.length_unit = None
        self.mass_unit = None
        self.time_unit = None
        base = {
            (ptype, "Coordinates"): _FakeQuantity(np.zeros((2, 3))),
            (ptype, "SmoothingLength"): _FakeQuantity(np.ones(2)),
            (ptype, "Masses"): _FakeQuantity(np.ones(2)),
            (ptype, "Density"): _FakeQuantity(np.full(2, 2.0)),
        }
        for name, vals in (extra_fields or {}).items():
            base[(ptype, name)] = _FakeQuantity(vals)
        self._data = _FakeAllData(base)
        self.field_list = list(base.keys())
        self.derived_field_list = []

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
