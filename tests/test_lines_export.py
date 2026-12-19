import os

import numpy as np

from backend.export.lines import write_lines, read_frame, read_lines, frame_files
from backend.pipeline import check


def _frame(ids, xs, n=8):
    z = np.linspace(-0.5, 0.5, n)
    P = np.concatenate([np.stack([np.full(n, x), np.zeros(n), z], 1) for x in xs]).astype(np.float32)
    return dict(time=1.0, core=[0.1, 0, 0], sets={"Core": dict(
        points=P, offsets=np.arange(len(ids) + 1) * n, bmag=np.linspace(1, 2, len(P)), ids=np.array(ids),
        new=np.array([True] * len(ids)), centre=[0.1, 0, 0], R=0.03, gap={"carried": 1, "survived": 1})})


def test_lines_roundtrip(tmp_path):
    d = str(tmp_path)
    write_lines(os.path.join(d, "L", "L_0000.h5"), _frame([0], [0.0]))
    write_lines(os.path.join(d, "L", "L_0002.h5"), _frame([0, 1], [0.5, -0.5]))
    assert list(frame_files(d, "L")) == [0, 2]
    f = read_frame(os.path.join(d, "L", "L_0002.h5"))
    assert f["sets"]["Core"]["gap"]["survived"] == 1 and list(f["sets"]["Core"]["ids"]) == [0, 1]
    (s,) = read_lines(d, "L")
    assert s["id"] == "core" and list(s["keys"]) == [0, 2] and s["points"].shape == (2, 2, 8, 3)
    assert s["alive"].tolist() == [[True, False], [True, True]]
    # code units: x = centre + R * x_rel
    assert np.allclose(s["points"][1, 0, :, 0], 0.1 + 0.03 * 0.5)
    assert np.allclose(s["points"][0, 1], s["points"][1, 1])          # not alive yet: holds its first shape


def test_tracked_lines_need_one_worker(tmp_path):
    (tmp_path / "Data").mkdir()
    cfg = {"snapshot": {"name": "x", "input": {"dir": str(tmp_path / "Data")}},
           "loading": {"type": "volume"},
           "calculation": [{"op": "field_lines", "sets": [{"name": "A", "radius": 0.1}]}],
           "export": {"output": {"dir": str(tmp_path / "Out"), "workers": 2}, "objects": [{"type": "lines"}]}}
    problems = check(cfg)
    assert any("workers" in p for p in problems), problems
    cfg["export"]["output"]["workers"] = 1
    assert not [p for p in check(cfg) if "field_lines" in p]
