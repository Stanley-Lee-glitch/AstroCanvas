"""Automatic focus and zoom (backend/calculate/auto_camera.py) on small made-up boxes."""
import json
import pathlib
import subprocess
import sys

import numpy as np

from astrocanvas.backend.calculate.auto_camera import (camera_mode, focus_ladder, focus_path,
                                                       sequence_auto_camera, volume_ladder)
from astrocanvas.backend.load.volume_data import FieldHierarchy, GridBlock

BOX = (np.zeros(3), np.ones(3))


def _coords(n):
    c = (np.arange(n) + 0.5) / n
    return np.meshgrid(c, c, c, indexing="ij")


def _level(a, lo=(0, 0, 0), size=1.0):
    return (np.full(3, size / a.shape[0]), [(np.asarray(lo, float), a)])


def _disc(center, size, n=96, inside=1e4):
    """A small spiral-ish disc of radius size/4 in a zoomed-in grid of side `size`, in thin gas."""
    x, y, z = ((g - 0.5) * size for g in _coords(n))
    r, phi = np.hypot(x, y), np.arctan2(y, x)
    arms = 1 + 0.9 * np.cos(2 * phi - 40 * r / size)
    return 1 + inside * arms * (r < size / 4) * np.exp(-(z / (size / 40)) ** 2)


def _disc_box(center, size=0.05):
    lo = np.asarray(center) - size / 2
    return [_level(np.ones((64,) * 3)), _level(_disc(center, size), lo, size)]


def test_uniform_box_stays_on_the_whole_box():
    p = focus_path({i: focus_ladder([_level(np.ones((64,) * 3))], BOX) for i in range(3)})
    for q in p.values():
        assert q["view"] >= 0.5 and np.allclose(q["target"], 0.5, atol=0.01)


def test_finds_a_small_off_centre_object():
    c = (0.7, 0.3, 0.6)
    q = focus_path({0: focus_ladder(_disc_box(c), BOX)})[0]
    assert np.allclose(q["target"], c, atol=0.01)
    assert 0.0125 < q["view"] < 0.05                    # disc radius 0.0125: in the frame and not tiny


def test_flies_in_when_something_forms_and_never_jumps():
    # the run is planned as a whole, so the fly-in starts a little before the object forms
    empty, full = focus_ladder([_level(np.ones((64,) * 3))], BOX), focus_ladder(_disc_box((0.6, 0.5, 0.5)), BOX)
    p = focus_path({i: empty if i < 10 else full for i in range(40)})
    v = np.array([p[i]["view"] for i in range(40)])
    assert v[0] > 0.3 and v[-1] < 0.05 and (np.diff(v) < 1e-9).all()
    assert np.abs(np.diff(np.log(v))).max() < 0.6


def test_one_odd_snapshot_does_not_move_the_camera():
    a, odd = focus_ladder(_disc_box((0.6, 0.5, 0.5)), BOX), focus_ladder([_level(np.ones((64,) * 3))], BOX)
    p = focus_path({i: odd if i == 10 else a for i in range(20)})
    assert max(q["view"] for q in p.values()) < 0.1


def test_units_do_not_matter():
    lv = _disc_box((0.6, 0.5, 0.5))
    big = [(dx * 1e3, [(le * 1e3, a * 1e-20) for le, a in b]) for dx, b in lv]
    p, q = focus_path({0: focus_ladder(lv, BOX)})[0], focus_path({0: focus_ladder(big, (BOX[0], BOX[1] * 1e3))})[0]
    assert np.isclose(q["view"], 1e3 * p["view"]) and np.allclose(q["target"], np.multiply(p["target"], 1e3))


def test_mode_hand_settings_win():
    assert camera_mode(None) == camera_mode({"type": "views", "direction": [1, 0, 0], "fov": 40}) == "auto"
    assert camera_mode({"views": {"full": 165}}) == camera_mode({"form_value": 3}) == "core"
    assert camera_mode({"views": {"full": 165}, "track": "auto"}) == "auto"
    assert camera_mode({"keyframes": []}) == "auto"


def test_loaded_data_in_exported_coordinates():
    n, size = 96, 0.05
    lo = np.array([0.7, 0.3, 0.6]) - size / 2
    h = FieldHierarchy(unit={}, layout="levels", domain=BOX)
    for lvl, a, le, w in ((0, np.ones((64,) * 3), np.zeros(3), 1.0), (5, _disc(None, size, n), lo, size)):
        h.add_block(lvl, GridBlock(lvl, le, le + w, np.array(a.shape), {"density": a}), np.full(3, w / a.shape[0]))
    ladder = volume_ladder(h, "density", scale=100.0, shift=-0.5)
    json.dumps(ladder)
    q = sequence_auto_camera({"frames": [{"frame": 0, "facts": {"Cloud": {"focus": ladder}}}]})["frames"][0]
    assert np.allclose(q["target"], [20, -20, 10], atol=1) and 1.25 < q["view"] < 5
    # one frame without a ladder (an old output resumed): no automatic camera rather than half of one
    assert sequence_auto_camera({"frames": [{"frame": 0, "facts": {"Cloud": {"focus": ladder}}}, {"frame": 1}]}) == {}
    empty = GridBlock(0, np.zeros(3), np.ones(3), np.array([32] * 3), {"density": np.zeros((32,) * 3)})
    assert volume_ladder(empty, "density") is None


def test_blender_can_import_it_without_scipy():
    """Blender ships numpy but not scipy, and blender/scene.py reads the camera through this module."""
    code = ("import sys, importlib.util; sys.modules['scipy'] = None; "
            f"spec = importlib.util.spec_from_file_location('auto_camera', {auto_camera_file()!r}); "
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); assert m.camera_mode({}) == 'auto'")
    subprocess.run([sys.executable, "-c", code], check=True)


def auto_camera_file():
    return str(pathlib.Path(__file__).resolve().parents[1] / "astrocanvas" / "backend" / "calculate" / "auto_camera.py")
