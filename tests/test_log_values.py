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
    """The page's data.json for one frame per array, exported in log (in memory)."""
    import os
    from astrocanvas.backend import pipeline  # noqa: F401  (registers the volume object)
    from astrocanvas.backend.export.objects import VolumeObject
    from astrocanvas.backend.settings import output_dir
    cfg = {"export": {"space": {"center": True, "fit": 100}, "viewer": {"enabled": True, "dir": str(tmp_path / "Viewer")}}}
    o = dict(VolumeObject.options, log=True)
    root = output_dir(cfg)
    frames, ranges = [], []
    mem = {"vdb_meta": {}, "vdb_arrays": {}, "objects": {}}
    for i, a in enumerate(arrays):
        r = VolumeObject().write(_block(a), "Cloud", i, o, cfg, {})
        for k in ("vdb_meta", "vdb_arrays"):
            for p, val in r["_memory"][k].items():
                rel = os.path.relpath(os.path.abspath(p), os.path.abspath(root)).replace(os.sep, "/")
                mem[k][rel] = val
        ranges += r["facts"]["ranges"].values()
        frames.append({"frame": i, "snapshot_number": i, "facts": {"Cloud": r["facts"]},
                       "files": [f"Cloud/Cloud_{i:04d}.vdb"]})
    mem["manifest"] = {
        "astrovis_sequence": 2, "object_name": "Cloud", "objects": [{"name": "Cloud", "type": "volume", "kind": "volume"}],
        "field_ranges": {"Cloud": {"density": [min(r[0] for r in ranges), max(r[1] for r in ranges)]}}, "frames": frames}
    build(mem, str(tmp_path / "Viewer"), res=16)
    return json.loads((tmp_path / "Viewer" / "data.json").read_text()), mem


def test_page_range_covers_low_densities(tmp_path):
    d, _ = _page(tmp_path, [_cloud() * 1e-26])
    assert (d["lo"], d["hi"]) == (-26, -23) and all(d["lo"] < v < d["hi"] for v in d["bands"]["levels"])


def test_a_frame_without_gas_does_not_change_the_range(tmp_path):
    d, mem = _page(tmp_path, [np.zeros((16, 16, 16)), _cloud() * 1e-26])
    assert (d["lo"], d["hi"]) == (-26, -23)
    assert (mem["vdb_arrays"]["Cloud/Cloud_0000.vdb"]["density"] == EMPTY_LOG).all()


def test_near_zero_cells_do_not_blur_the_bands(tmp_path):
    a = _cloud() * 1e-26
    a[0, 0, 0] = 1e-290
    d, _ = _page(tmp_path, [a])
    assert (d["hi"] - d["lo"]) / 255 <= 1.1 * d["bands"]["width"]
    assert d["lo"] <= min(d["bands"]["levels"]) - 1


def test_uniform_field_still_makes_a_page(tmp_path):
    d, _ = _page(tmp_path, [np.full((16, 16, 16), 1e-26)])
    assert d["hi"] > d["lo"]


def test_log_is_set_field_by_field(tmp_path):
    """density in log, velocity as it is, in one volume; the page shows the first field on its own scale."""
    from astrocanvas.backend import pipeline
    yt = pytest.importorskip("yt")
    a = _cloud()
    v = np.linspace(-2e5, 3e5, a.size).reshape(a.shape)
    ds = yt.load_uniform_grid({"density": (a, "g/cm**3"), "velocity_x": (v, "cm/s")}, a.shape)
    (tmp_path / "Data").mkdir()
    (tmp_path / "Data/snap_0000.h5").write_text("")
    pages = {}
    for first, second in (("density", "velocity_x"), ("velocity_x", "density")):
        out = tmp_path / first
        with pytest.MonkeyPatch.context() as m:
            m.setattr(yt, "load", lambda *args, **k: ds)
            pipeline.run({"snapshot": {"name": "Box", "input": {"dir": str(tmp_path / "Data")}},
                          "loading": {"type": "volume", "fields": [first, second]},
                          "export": {"viewer": {"dir": str(out)},
                                     "objects": [{"type": "volume", "log": {"density": True}}]}})
        assert not (tmp_path / f"{first}_work").exists()
        pages[first] = json.loads((out / "data.json").read_text())
    assert pages["density"]["field"] == "density" and pages["density"]["log"] and pages["density"]["hi"] < 10
    assert pages["velocity_x"]["field"] == "velocity_x" and not pages["velocity_x"]["log"]
    assert (pages["velocity_x"]["lo"], pages["velocity_x"]["hi"]) == pytest.approx((-2e5, 3e5))


def test_check_reports_a_wrong_log(tmp_path):
    from astrocanvas.backend import pipeline
    cfg = lambda log: {"snapshot": {"input": {"dir": str(tmp_path)}}, "loading": {"type": "volume", "fields": ["density"]},
                       "export": {"viewer": {"dir": "V"}, "objects": [{"type": "volume", "fields": ["density"], "log": log}]}}
    assert pipeline.check(cfg({"density": True})) == [] == pipeline.check(cfg(True))
    assert "not in this object's fields" in pipeline.check(cfg({"dens": True}))[0]
    assert "log must be" in pipeline.check(cfg({"density": "yes"}))[0]
