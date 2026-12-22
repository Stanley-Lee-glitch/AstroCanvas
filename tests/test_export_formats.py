"""Tests for export.output.formats (blender, html, or both) and fast-fail checks."""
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


def _cfg(tmp_path, formats=None, extra_output=None):
    out = {"dir": str(tmp_path / "Output")}
    if formats is not None:
        out["formats"] = formats
    if extra_output:
        out.update(extra_output)
    return {
        "snapshot": {"name": "Cloud", "input": {"dir": str(tmp_path / "Data"), "pattern": "*.hdf5"}},
        "loading": {"type": "volume", "layout": "levels"},
        "export": {"output": out, "objects": [{"type": "volume", "log": True}]},
    }


def test_check_rejects_invalid_formats(tmp_path):
    (tmp_path / "Data").mkdir()
    for bad in ([], ["pdf"], "html", ["html", "html"]):
        problems = pipeline.check(_cfg(tmp_path, formats=bad))
        assert any("export.output.formats" in p for p in problems), f"Expected error for {bad!r}, got {problems}"
    for good in (["blender"], ["html"], ["blender", "html"]):
        assert pipeline.check(_cfg(tmp_path, formats=good)) == []


def test_blender_only_writes_vdb_and_no_viewer(tmp_path, amr_snapshots):
    pytest.importorskip("openvdb")
    amr_snapshots((0,))
    pipeline.run(_cfg(tmp_path, formats=["blender"]))
    out = tmp_path / "Output"
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb").exists()
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb.json").exists()
    assert not (out / "Viewer").exists()


def test_html_only_works_without_openvdb(tmp_path, amr_snapshots, monkeypatch):
    amr_snapshots((0, 1))
    monkeypatch.setitem(sys.modules, "openvdb", None)
    (tmp_path / "view.json").write_text(json.dumps({"title": "HTML Only Cloud"}))
    p = tmp_path / "pipeline.json"
    p.write_text(json.dumps(_cfg(tmp_path, formats=["html"])))

    res = pipeline.run(str(p))
    out = tmp_path / "Output"
    assert not (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb").exists()
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.npz").exists()
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb.json").exists()
    assert (out / "Viewer" / "index.html").exists()
    assert (out / "Viewer" / "data.json").exists()
    view = json.loads((out / "Viewer" / "view.json").read_text())
    assert view["title"] == "HTML Only Cloud"
    assert res["viewer_path"] == str(out / "Viewer" / "index.html")

    # resume works in HTML-only mode (checks .npz + .vdb.json when .vdb is absent)
    res2 = pipeline.run(str(p), export={"output": {"resume": True}})
    assert res2["resumed_frames"] == [0, 1]


def test_blender_and_html_writes_both(tmp_path, amr_snapshots):
    pytest.importorskip("openvdb")
    amr_snapshots((0,))
    pipeline.run(_cfg(tmp_path, formats=["blender", "html"]))
    out = tmp_path / "Output"
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb").exists()
    assert (out / "Cloud_level_0" / "Cloud_level_0_0000.vdb.json").exists()
    assert (out / "Viewer" / "index.html").exists()
    assert (out / "Viewer" / "data.json").exists()


def test_missing_openvdb_with_blender_fails_before_calculation(tmp_path, amr_snapshots, monkeypatch):
    amr_snapshots((0,))
    monkeypatch.setitem(sys.modules, "openvdb", None)
    called = []
    monkeypatch.setattr(yt, "load", lambda *a, **k: called.append(1))
    with pytest.raises(ImportError, match="openvdb"):
        pipeline.run(_cfg(tmp_path, formats=["blender"]))
    assert called == []


def test_zero_frames_written_raises_error(tmp_path, monkeypatch):
    d = tmp_path / "Data"
    d.mkdir()
    (d / "snap_0000.hdf5").write_text("bad")

    def broken_load(*a, **k):
        raise RuntimeError("corrupt snapshot")

    monkeypatch.setattr(yt, "load", broken_load)
    with pytest.raises(RuntimeError, match="No frames were written"):
        pipeline.run(_cfg(tmp_path, formats=["html"]))
