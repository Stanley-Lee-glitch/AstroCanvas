"""Log export in any units: the floor follows the data, never a fixed number."""
import json

import numpy as np
import pytest

from astrocanvas.backend.export.manifest import write_sequence_manifest
from astrocanvas.backend.export.vdb import (EMPTY_LOG, log_floor, prepare_values, read_vdb_metadata,
                                            read_volume_arrays, write_volume)
from astrocanvas.viewer.build import build
from astrocanvas.backend.load.volume_data import FieldHierarchy, GridBlock, GridLevel


def _block(a, block_id=0, le=0.0, re=1.0):
    return GridBlock(block_id=block_id, left_edge=np.full(3, le), right_edge=np.full(3, re),
                     dims=np.array(a.shape), fields={"density": a})


def _cloud(n=16):
    x = (np.arange(n) + 0.5) / n - 0.5
    r2 = x[:, None, None] ** 2 + x[None, :, None] ** 2 + x[None, None, :] ** 2
    return 10 ** (3 * np.exp(-r2 / 0.05))


@pytest.mark.parametrize("unit", [1e-40, 1e-26, 1.0, 1e30])
def test_log_values_only_shift_with_the_unit(unit):
    a = _cloud()
    a[0, 0, 0], a[0, 0, 1], a[0, 0, 2] = 0.0, -5.0, np.nan
    out = prepare_values(a * unit, log=True)
    np.testing.assert_allclose(out - np.log10(unit), prepare_values(a, log=True), atol=1e-5)
    low = np.log10(a[a > 0].min() * unit)
    np.testing.assert_allclose([out.min(), *out[0, 0, :3]], low, rtol=1e-6)      # no logarithm: the lowest value


def test_log_floor():
    assert log_floor([np.array([0.0, 3e-26]), np.array([-1.0, np.nan, 2e-27, np.inf])]) == 2e-27
    assert log_floor([np.zeros(3), -np.ones(2)]) is None
    assert (prepare_values(np.zeros(4), log=True) == EMPTY_LOG).all()
    assert (prepare_values(np.array([0.0, -2.0, 1e-26])) == np.array([0.0, -2.0, 1e-26], np.float32)).all()


def test_all_levels_share_one_floor(tmp_path):
    fine = np.full((4, 4, 4), 1e-24); fine[0] = 0.0
    coarse = np.full((4, 4, 4), 1e-27); coarse[0] = 0.0
    h = FieldHierarchy(levels={0: GridLevel(0, np.full(3, 0.25), [_block(coarse)]), 1: GridLevel(1, np.full(3, 0.125), [_block(fine, 1, 0.25, 0.75)])}, unit="cm")
    h.layout = "levels"
    paths = write_volume(h, str(tmp_path / "v"), log=True, vdb_file=False)
    assert [round(read_vdb_metadata(p[:-5])["grids"][0]["range"][0], 3) for p in paths] == [-27.0, -27.0]


def _page(tmp_path, arrays):
    """The page's data.json for one frame per array, exported in log."""
    from astrocanvas.backend import pipeline  # noqa: F401  (registers the volume object)
    from astrocanvas.backend.export.objects import VolumeObject
    cfg = {"export": {"space": {"center": True, "fit": 100}, "viewer": {"enabled": True, "dir": str(tmp_path / "Viewer")}}}
    o = dict(VolumeObject.options, log=True)
    frames, ranges = [], []
    for i, a in enumerate(arrays):
        r = VolumeObject().write(_block(a), "Cloud", i, o, cfg, {})
        ranges += r["facts"]["ranges"].values()
        frames.append({"frame": i, "snapshot_number": i, "facts": {"Cloud": r["facts"]},
                       "files": [f"Cloud/Cloud_{i:04d}.vdb"]})
    write_sequence_manifest(str(tmp_path / "Viewer_work"), {
        "astrovis_sequence": 2, "object_name": "Cloud", "objects": [{"name": "Cloud", "type": "volume", "kind": "volume"}],
        "field_ranges": {"Cloud": {"density": [min(r[0] for r in ranges), max(r[1] for r in ranges)]}}, "frames": frames})
    build(str(tmp_path / "Viewer_work"), str(tmp_path / "Viewer"), res=16)
    return json.loads((tmp_path / "Viewer" / "data.json").read_text())


def test_page_range_covers_low_densities(tmp_path):
    d = _page(tmp_path, [_cloud() * 1e-26])
    assert (d["lo"], d["hi"]) == (-26, -23) and all(d["lo"] < v < d["hi"] for v in d["bands"]["levels"])


def test_a_frame_without_gas_does_not_change_the_range(tmp_path):
    d = _page(tmp_path, [np.zeros((16, 16, 16)), _cloud() * 1e-26])
    assert (d["lo"], d["hi"]) == (-26, -23)
    assert (read_volume_arrays(str(tmp_path / "Viewer_work/Cloud/Cloud_0000.vdb"))["density"] == EMPTY_LOG).all()


def test_near_zero_cells_do_not_blur_the_bands(tmp_path):
    a = _cloud() * 1e-26
    a[0, 0, 0] = 1e-290
    d = _page(tmp_path, [a])
    assert (d["hi"] - d["lo"]) / 255 <= 1.1 * d["bands"]["width"]
    assert d["lo"] <= min(d["bands"]["levels"]) - 1


def test_uniform_field_still_makes_a_page(tmp_path):
    d = _page(tmp_path, [np.full((16, 16, 16), 1e-26)])
    assert d["hi"] > d["lo"]
