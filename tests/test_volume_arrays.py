import sys

import numpy as np
import pytest

from astrocanvas.backend.export.vdb import make_grid_entry, read_volume_arrays, write_vdb


def test_vdb_and_npz_copy_read_back_the_same(tmp_path, monkeypatch):
    pytest.importorskip("openvdb")
    a = np.random.default_rng(0).random((6, 5, 4)).astype(np.float32)
    entry = make_grid_entry("density", a, np.zeros(3), np.full(3, 0.5), field="density")
    path = str(tmp_path / "cloud_0000.vdb")
    write_vdb(path, [entry], object_name="cloud", npz=True)
    from_vdb = read_volume_arrays(path)["density"]
    assert np.allclose(from_vdb, a)
    monkeypatch.setitem(sys.modules, "openvdb", None)              # as if openvdb were not installed
    assert np.allclose(read_volume_arrays(path)["density"], a)
