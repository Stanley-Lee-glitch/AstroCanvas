"""Tests for separated export.blender and export.viewer configuration and fast-fail checks."""
import json
import sys

import numpy as np
import pytest

yt = pytest.importorskip("yt")
pytest.importorskip("PIL")

from astrocanvas.backend import pipeline


def _amr(i):
    x = np.linspace(-1, 1, 8)
    X, Y, Z = np.meshgrid(x, x, x, indexing="ij")
    rho = lambda X, Y, Z: np.exp(-(X ** 2 + Y ** 2 + Z ** 2) / 0.2) * (1 + i) + 0.01
    x1 = np.linspace(-0.5, 0.5, 8)
    X1, Y1, Z1 = np.meshgrid(x1, x1, x1, indexing="ij")
    grids = [
        dict(left_edge=[-1] * 3, right_edge=[1] * 3, level=0, dimensions=[8] * 3, density=rho(X, Y, Z)),
        dict(left_edge=[-0.5] * 3, right_edge=[0.5] * 3, level=1, dimensions=[8] * 3, density=rho(X1, Y1, Z1)),
    ]
    return yt.load_amr_grids(grids, [8] * 3, bbox=np.array([[-1, 1]] * 3), sim_time=float(i))


@pytest.fixture
def amr_snapshots(tmp_path, monkeypatch):
    def make(numbers=(0, 1)):
        d = tmp_path / "Data"
        d.mkdir(exist_ok=True)
        for n in numbers:
            (d / f"snap_{n:04d}.hdf5").write_text(str(n))
        return str(d)

    monkeypatch.setattr(yt, "load", lambda path, *a, **k: _amr(int(open(path).read().strip())))
    return make


def _cfg(tmp_path, blender=None, viewer=None, extra_export=None):
    exp = {"objects": [{"type": "volume", "log": True}]}
    if blender is not None:
        exp["blender"] = blender
    if viewer is not None:
        exp["viewer"] = viewer
    if extra_export:
        exp.update(extra_export)
    return {
        "snapshot": {"name": "Cloud", "input": {"dir": str(tmp_path / "Data"), "pattern": "*.hdf5"}},
        "loading": {"type": "volume", "layout": "levels"},
        "export": exp,
    }


def test_check_requires_at_least_one_target_and_validates_fields(tmp_path):
    (tmp_path / "Data").mkdir()
    # Neither blender nor viewer enabled
    assert any("at least one" in p for p in pipeline.check(_cfg(tmp_path)))
    assert any("at least one" in p for p in pipeline.check(
        _cfg(tmp_path, blender={"dir": "Output", "enabled": False}, viewer={"dir": "Viewer", "enabled": False})))
    # Valid combinations
    assert pipeline.check(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")})) == []
    assert pipeline.check(_cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")})) == []
    assert pipeline.check(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")},
                               viewer={"dir": str(tmp_path / "Viewer"), "res": 64, "every": 2})) == []
    # Invalid viewer.res / viewer.every / workers
    for bad in (0, 7, 1.5, True):
        assert any("export.viewer.res" in p for p in pipeline.check(
            _cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer"), "res": bad})))
    for bad in (0, 1.5, True, None):
        assert any("export.viewer.every" in p for p in pipeline.check(
            _cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer"), "every": bad})))


def test_blender_only_writes_vdb_and_no_viewer(tmp_path, amr_snapshots):
    pytest.importorskip("openvdb")
    amr_snapshots((0,))
    pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")}))
    out = tmp_path / "Output"
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb").exists()
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb.json").exists()
    assert not (tmp_path / "Viewer").exists()


def test_viewer_only_works_without_openvdb(tmp_path, amr_snapshots, monkeypatch):
    amr_snapshots((0, 1))
    monkeypatch.setitem(sys.modules, "openvdb", None)
    (tmp_path / "blender.json").write_text(json.dumps({"title": "HTML Only Cloud"}))
    p = tmp_path / "pipeline.json"
    p.write_text(json.dumps(_cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")})))

    res = pipeline.run(str(p))
    vdir = tmp_path / "Viewer"
    assert not (vdir / "Cloud_level_0" / "Cloud_level_0_0000.vdb").exists()
    assert (vdir / "Cloud_level_0" / "Cloud_level_0_0000.npz").exists()
    assert (vdir / "Cloud_level_0" / "Cloud_level_0_0000.vdb.json").exists()
    assert (vdir / "index.html").exists()
    assert (vdir / "data.json").exists()
    view = json.loads((vdir / "blender.json").read_text())
    assert view["title"] == "HTML Only Cloud"
    assert res["viewer_path"] == str(vdir / "index.html")

    # resume works in viewer-only mode (checks .npz + .vdb.json when .vdb is absent)
    res2 = pipeline.run(str(p), export={"resume": True})
    assert res2["resumed_frames"] == [0, 1]


def test_blender_and_viewer_writes_both(tmp_path, amr_snapshots):
    pytest.importorskip("openvdb")
    amr_snapshots((0,))
    pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")},
                      viewer={"dir": str(tmp_path / "Viewer")}))
    out = tmp_path / "Output"
    vdir = tmp_path / "Viewer"
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb").exists()
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb.json").exists()
    assert (vdir / "index.html").exists()
    assert (vdir / "data.json").exists()


def test_missing_openvdb_with_blender_fails_before_calculation(tmp_path, amr_snapshots, monkeypatch):
    amr_snapshots((0,))
    monkeypatch.setitem(sys.modules, "openvdb", None)
    called = []
    monkeypatch.setattr(yt, "load", lambda *a, **k: called.append(1))
    with pytest.raises(ImportError, match="openvdb"):
        pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")}))
    assert called == []


def test_zero_frames_written_raises_error(tmp_path, monkeypatch):
    d = tmp_path / "Data"
    d.mkdir()
    (d / "snap_0000.hdf5").write_text("bad")

    def broken_load(*a, **k):
        raise RuntimeError("corrupt snapshot")

    monkeypatch.setattr(yt, "load", broken_load)
    with pytest.raises(RuntimeError, match="No frames were written"):
        pipeline.run(_cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")}))


def _viewer_data(folder):
    return {f.name: f.read_bytes() for f in sorted((folder / "data").iterdir())}


def test_resume_after_viewer_only_writes_the_vdb_files(tmp_path, amr_snapshots):
    pytest.importorskip("openvdb")
    amr_snapshots((0, 1))
    # Viewer-only writes .npz into Output; then enabling blender with resume writes .vdb
    pipeline.run(_cfg(tmp_path, viewer={"dir": str(tmp_path / "Output")}))
    res = pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")},
                            viewer={"dir": str(tmp_path / "Viewer")}, extra_export={"resume": True}))
    assert res["resumed_frames"] == []
    for n in (0, 1):
        assert (tmp_path / "Output" / "Cloud_level_0" / f"Cloud_level_0_{n:04d}.vdb").exists()
    # now they are there, so a second resume has nothing to do
    res = pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")}, extra_export={"resume": True}))
    assert res["resumed_frames"] == [0, 1]


def test_viewer_only_rerun_ignores_old_vdb_files(tmp_path, amr_snapshots):
    pytest.importorskip("openvdb")
    amr_snapshots((0,))
    pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")},
                      viewer={"dir": str(tmp_path / "Output")}))
    old = _viewer_data(tmp_path / "Output")
    changed = _cfg(tmp_path, viewer={"dir": str(tmp_path / "Output")})
    changed["export"]["objects"][0]["log"] = False
    pipeline.run(changed)
    rerun = _viewer_data(tmp_path / "Output")
    changed["export"]["viewer"]["dir"] = str(tmp_path / "Clean")
    pipeline.run(changed)
    assert rerun == _viewer_data(tmp_path / "Clean") != old


def test_check_viewer_needs_a_volume_object(tmp_path):
    (tmp_path / "Data").mkdir()
    cfg = _cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")})
    cfg["calculation"] = [{"op": "isosurface", "field": "density", "threshold": 1.0}]
    cfg["export"]["objects"] = [{"type": "surface"}]
    assert any("needs a \"volume\" object" in p for p in pipeline.check(cfg))
    cfg["export"].pop("viewer")
    cfg["export"]["blender"] = {"dir": str(tmp_path / "Output")}
    assert pipeline.check(cfg) == []


def test_viewer_every_keeps_every_nth_snapshot_in_the_page(tmp_path, amr_snapshots):
    amr_snapshots(range(5))
    cfg = _cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer"), "every": 2})
    res = pipeline.run(cfg)
    assert len(res["exports"]) == 5                    # the output itself keeps every snapshot
    data = json.loads((tmp_path / "Viewer" / "data.json").read_text())
    assert [f["snap"] for f in data["frames"]] == [0, 2, 4]
