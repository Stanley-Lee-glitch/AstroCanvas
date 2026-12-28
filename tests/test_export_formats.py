"""Tests for separated export.blender and export.viewer configuration and fast-fail checks."""
import json
import sys

import numpy as np
import pytest

yt = pytest.importorskip("yt")
pytest.importorskip("PIL")

from astrocanvas.backend import pipeline, registry, settings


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
        "loading": {"type": "volume", "layout": "levels", "fields": ["density"]},
        "export": exp,
    }


def test_check_requires_at_least_one_target_and_validates_fields(tmp_path):
    (tmp_path / "Data").mkdir()
    # Neither blender nor viewer enabled
    assert any("at least one" in p for p in pipeline.check(_cfg(tmp_path)))
    assert any("at least one" in p for p in pipeline.check(
        _cfg(tmp_path, blender={"dir": "Output", "enabled": False}, viewer={"dir": "Viewer", "enabled": False})))
    # Valid combinations
    # (the settings only: these must pass without openvdb)
    assert pipeline.check(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")}), check_env=False) == []
    assert pipeline.check(_cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")})) == []
    assert pipeline.check(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")},
                               viewer={"dir": str(tmp_path / "Viewer"), "res": 64, "every": 2}), check_env=False) == []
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
    vdir, work = tmp_path / "Viewer", tmp_path / "Viewer_work"
    assert not work.exists()                       # deleted once the page is built
    # the viewer folder is what gets uploaded: nothing but the page
    assert sorted(f.name for f in vdir.iterdir()) == ["blender.json", "data", "data.json", "index.html"]
    view = json.loads((vdir / "blender.json").read_text())
    assert view["title"] == "HTML Only Cloud"
    assert res["viewer_path"] == str(vdir / "index.html")


def test_viewer_only_keeps_the_work_folder_when_the_page_fails(tmp_path, amr_snapshots, monkeypatch):
    from astrocanvas.viewer import build as viewer_build
    amr_snapshots((0, 1))
    cfg = _cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")})
    work = tmp_path / "Viewer_work"

    def fail(*args, **kwargs):
        raise RuntimeError("no page")
    with monkeypatch.context() as m:
        m.setattr(viewer_build, "build", fail)
        with pytest.raises(RuntimeError, match="no page"):
            pipeline.run(cfg)
    assert (work / "Cloud_level_0" / "Cloud_level_0_0000.npz").exists()
    assert (work / "Cloud_level_0" / "Cloud_level_0_0000.vdb.json").exists()
    # resume uses it (.npz + .vdb.json, there is no .vdb), and then it goes
    res = pipeline.run(cfg, export={"resume": True})
    assert res["resumed_frames"] == [0, 1] and _page_snapshots(tmp_path) == [0, 1]
    assert not work.exists()


def test_viewer_only_never_deletes_other_files(tmp_path, amr_snapshots):
    amr_snapshots((0,))
    work = tmp_path / "Viewer_work"
    work.mkdir()
    (work / "notes.txt").write_text("mine")
    pipeline.run(_cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")}))
    assert (work / "notes.txt").read_text() == "mine"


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


def test_viewer_only_run_leaves_the_blender_output_alone(tmp_path, amr_snapshots):
    pytest.importorskip("openvdb")
    amr_snapshots((0, 1))
    both = _cfg(tmp_path, blender={"dir": str(tmp_path / "Output")}, viewer={"dir": str(tmp_path / "Viewer")})
    pipeline.run(both)
    before = (tmp_path / "Output" / "sequence.json").read_bytes()
    page = _viewer_data(tmp_path / "Viewer")
    pipeline.run(both, export={"blender": {"enabled": False}})
    assert (tmp_path / "Output" / "sequence.json").read_bytes() == before
    assert _viewer_data(tmp_path / "Viewer") == page       # the same page without the Blender files


def test_resume_after_viewer_only_writes_the_vdb_files(tmp_path, amr_snapshots, keep_work_folder):
    pytest.importorskip("openvdb")
    amr_snapshots((0, 1))
    # Viewer-only writes .npz into its work folder; enabling blender there with resume writes .vdb
    pipeline.run(_cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")}))
    res = pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Viewer_work")},
                            viewer={"dir": str(tmp_path / "Viewer")}, extra_export={"resume": True}))
    assert res["resumed_frames"] == []
    for n in (0, 1):
        assert (tmp_path / "Viewer_work" / "Cloud_level_0" / f"Cloud_level_0_{n:04d}.vdb").exists()
    # now they are there, so a second resume has nothing to do
    res = pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Viewer_work")}, extra_export={"resume": True}))
    assert res["resumed_frames"] == [0, 1]


def test_viewer_only_rerun_ignores_old_vdb_files(tmp_path, amr_snapshots):
    pytest.importorskip("openvdb")
    amr_snapshots((0,))
    pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Viewer_work")},
                      viewer={"dir": str(tmp_path / "Viewer")}))
    old = _viewer_data(tmp_path / "Viewer")
    changed = _cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")})
    changed["export"]["objects"][0]["log"] = False
    pipeline.run(changed)
    rerun = _viewer_data(tmp_path / "Viewer")
    changed["export"]["viewer"]["dir"] = str(tmp_path / "Clean")
    pipeline.run(changed)
    assert rerun == _viewer_data(tmp_path / "Clean") != old


def test_check_viewer_needs_something_to_draw(tmp_path):
    (tmp_path / "Data").mkdir()
    cfg = _cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer")})
    cfg["calculation"] = [{"op": "isosurface", "input": {"field": "density"}, "settings": {"threshold": 1.0}}]
    cfg["export"]["objects"] = [{"type": "surface"}]
    assert pipeline.check(cfg) == []
    cfg["export"]["objects"] = [{"type": "lines"}]
    assert any("the web viewer needs a" in p for p in pipeline.check(cfg))
    cfg["export"]["objects"] = [{"type": "surface"}]
    cfg["export"].pop("viewer")
    cfg["export"]["blender"] = {"dir": str(tmp_path / "Output")}
    assert pipeline.check(cfg) == []


def _page_snapshots(tmp_path):
    return [f["snap"] for f in json.loads((tmp_path / "Viewer" / "data.json").read_text())["frames"]]


def test_viewer_every_with_blender_exports_every_snapshot(tmp_path, amr_snapshots):
    pytest.importorskip("openvdb")
    amr_snapshots(range(5))
    res = pipeline.run(_cfg(tmp_path, blender={"dir": str(tmp_path / "Output")},
                            viewer={"dir": str(tmp_path / "Viewer"), "every": 2}))
    assert len(res["exports"]) == 5
    assert _page_snapshots(tmp_path) == [0, 2, 4]


def test_viewer_only_computes_just_the_snapshots_of_the_page(tmp_path, amr_snapshots, keep_work_folder):
    amr_snapshots(range(5))
    cfg = _cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer"), "every": 2})
    res = pipeline.run(cfg)
    assert [r["frame"] for r in res["exports"]] == [0, 2, 4]           # they keep their frame numbers
    assert _page_snapshots(tmp_path) == [0, 2, 4]
    # camera settings are in snapshots, so the run records that a listed frame is 2 of them
    from astrocanvas.backend.calculate.camera_path import snapshot_step
    assert snapshot_step(json.loads((tmp_path / "Viewer_work" / "sequence.json").read_text())) == 2
    # asking for all of them later only computes the rest
    cfg["export"].update(resume=True)
    cfg["export"]["viewer"]["every"] = 1
    res = pipeline.run(cfg)
    assert res["resumed_frames"] == [0, 2, 4] and _page_snapshots(tmp_path) == [0, 1, 2, 3, 4]


def test_viewer_only_every_computes_all_when_others_are_needed(tmp_path, amr_snapshots, monkeypatch):
    # snapshot 2 is missing and interpolated from 1 and 3, which the page itself doesn't show
    amr_snapshots((0, 1, 3, 4))
    cfg = _cfg(tmp_path, viewer={"dir": str(tmp_path / "Viewer"), "every": 2})
    res = pipeline.run(cfg)
    assert res["interpolated_frames"] == [2] and _page_snapshots(tmp_path) == [0, 2, 4]
    # not interpolated: the page takes every second snapshot there is
    res = pipeline.run(cfg, snapshot={"frames": {"interpolate": False}})
    assert [r["frame"] for r in res["exports"]] == [0, 3] and _page_snapshots(tmp_path) == [0, 3]
    # a step that follows the snapshots in order needs them all
    seen = []

    def follow(data, options, context):
        seen.append(float(data.time))
        return data
    follow.options = {}
    follow.needs_every_snapshot = lambda options: True
    monkeypatch.setitem(registry._REGISTRY["op"], "follow", follow)
    cfg["calculation"] = [{"op": "follow"}]
    pipeline.run(cfg, snapshot={"frames": {"interpolate": False}})
    assert seen == [0, 1, 3, 4] and _page_snapshots(tmp_path) == [0, 3]


def test_tracked_field_lines_need_every_snapshot():
    needs = pipeline.get_plugin("op", "field_lines").needs_every_snapshot
    assert needs({"settings": {"track": True}}) and not needs({"settings": {"track": False}})


@pytest.mark.parametrize("example", ["Planet_Impact", "Star_Formation", "Stromgren_Ionization_Front"])
def test_examples_write_out_the_blender_and_viewer_settings(example):
    import pathlib
    exp = json.loads((pathlib.Path(__file__).parent / "examples" / example / "pipeline.json").read_text())["export"]
    assert set(exp["blender"]) == set(settings.BLENDER_DEFAULTS)
    assert set(exp["viewer"]) == set(settings.VIEWER_DEFAULTS) and exp["viewer"]["res"] is not None
