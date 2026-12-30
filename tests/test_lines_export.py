import os

import numpy as np

from astrocanvas.backend.calculate.field_lines import dense_lines
from astrocanvas.backend.export.lines import write_lines, read_frame, read_lines, frame_files
from astrocanvas.backend.pipeline import check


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
    (s,) = dense_lines(read_lines(d, "L"))
    assert s["id"] == "core" and list(s["keys"]) == [0, 2] and s["points"].shape == (2, 2, 8, 3)
    assert s["alive"].tolist() == [[True, False], [True, True]]
    # code units: x = centre + R * x_rel
    assert np.allclose(s["points"][1, 0, :, 0], 0.1 + 0.03 * 0.5)
    assert np.allclose(s["points"][0, 1], s["points"][1, 1])          # not alive yet: holds its first shape


def test_tracked_lines_need_one_worker(tmp_path):
    (tmp_path / "Data").mkdir()
    cfg = {"snapshot": {"name": "x", "input": {"dir": str(tmp_path / "Data")}},
           "loading": {"type": "volume", "layout": "levels",
                       "fields": ["density", "magnetic_field_x", "magnetic_field_y", "magnetic_field_z",
                                  "velocity_x", "velocity_y", "velocity_z"]},
           "calculation": [{"op": "field_lines",
                            "input": {"magnetic_field": ["magnetic_field_x", "magnetic_field_y", "magnetic_field_z"],
                                      "velocity": ["velocity_x", "velocity_y", "velocity_z"],
                                      "density": "density"},
                            "settings": {"n_lines": 10}}],
           "export": {"workers": 2, "blender": {"dir": str(tmp_path / "Out")}, "objects": [{"type": "lines"}]}}
    problems = check(cfg)
    assert any("workers" in p for p in problems), problems
    cfg["export"]["workers"] = 1
    assert not [p for p in check(cfg) if "field_lines" in p]


def test_field_lines_check_rejects_unloaded_fields(tmp_path):
    (tmp_path / "Data").mkdir()
    # Explicit magnetic_field / velocity missing from loading.fields
    cfg = {"snapshot": {"name": "x", "input": {"dir": str(tmp_path / "Data")}},
           "loading": {"type": "volume", "layout": "levels", "fields": ["density"]},
           "calculation": [{"op": "field_lines",
                            "input": {"magnetic_field": ["magnetic_field_x", "magnetic_field_y", "magnetic_field_z"],
                                      "velocity": ["velocity_x", "velocity_y", "velocity_z"],
                                      "density": "density"},
                            "settings": {"n_lines": 10}}],
           "export": {"blender": {"dir": str(tmp_path / "Out")}, "objects": [{"type": "lines"}]}}
    problems = check(cfg)
    assert any('magnetic_field names "magnetic_field_x" which is not in loading.fields' in p for p in problems), problems
    assert any('velocity names "velocity_x" which is not in loading.fields' in p for p in problems), problems

    # A step never picks its fields by itself, also when loading.fields has them
    cfg["calculation"][0]["input"].pop("magnetic_field")
    cfg["calculation"][0]["input"].pop("velocity")
    problems2 = check(cfg)
    assert any("magnetic_field is missing" in p for p in problems2), problems2
    assert any("velocity is missing" in p for p in problems2), problems2

    cfg["loading"]["fields"] = ["density", "magnetic_field_x", "magnetic_field_y", "magnetic_field_z",
                                "velocity_x", "velocity_y", "velocity_z"]
    assert any("magnetic_field is missing" in p for p in check(cfg))
