"""Automatic focus and zoom (backend/calculate/auto_camera.py) on small made-up boxes."""
import numpy as np

from astrocanvas.backend.calculate.auto_camera import focus_ladder, focus_path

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
