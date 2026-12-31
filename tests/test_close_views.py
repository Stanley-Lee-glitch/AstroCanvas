"""The page's Mid and Inner views: balls that hold 25 % and 10 % of the gas (astrocanvas/viewer/close_views.py)."""
import numpy as np
import pytest

from astrocanvas.viewer.close_views import close_views, gas

BOX = [[-50] * 3, [50] * 3]


def snapshot(centre, width, N=64):
    """A Gaussian cloud in two nested levels, as the page's 8-bit cubes of log10 density."""
    boxes = [[0, 0, 0, 50], [0, 0, 0, 25]]
    q = []
    for *c, h in boxes:
        x = (np.arange(N) + 0.5) * 2 * h / N - h
        z, y, x = np.meshgrid(x, x, x, indexing="ij")
        r2 = (x - centre[0]) ** 2 + (y - centre[1]) ** 2 + (z - centre[2]) ** 2
        q.append(np.clip(np.round((-r2 / (2 * width ** 2) * np.log10(np.e) + 6) / 6 * 255), 0, 255))
    return np.array(q, np.uint8), boxes


def test_every_place_counts_once():
    q, boxes = snapshot([0, 0, 0], 6)
    p, m, _ = gas(np.full_like(q, 255), boxes, BOX, 0, 6, True)
    assert m.sum() == pytest.approx(100 ** 3, rel=1e-5)
    assert gas(q, boxes, [[0, -50, -50], [50, 50, 50]], 0, 6, True)[0][:, 0].min() > 0      # only inside the data box


def test_size_from_the_most_concentrated_snapshot_and_centres_follow():
    centres = [[0, 0, 0], [5, 0, -3], [10, 2, -6]]
    clouds = [gas(*snapshot(c, w), BOX, 0, 6, True) for c, w in zip(centres, (9, 5, 7))]
    views = close_views(clouds)
    # radius that holds 25 % and 10 % of a Gaussian: 1.10 and 0.76 widths
    assert views["mid"]["radius"] == pytest.approx(5 * 1.10, rel=0.05) and views["inner"]["radius"] == pytest.approx(5 * 0.76, rel=0.08)
    for v in views.values():
        assert np.allclose(v["centres"], centres, atol=1)


def test_two_equal_clouds_show_one_of_them_not_the_gap():
    a, boxes = snapshot([-15, 0, 0], 4)
    b, _ = snapshot([15, 0, 0], 4)
    inner = close_views([gas(np.maximum(a, b), boxes, BOX, 0, 6, True)])["inner"]
    assert abs(inner["centres"][0][0]) == pytest.approx(15, abs=1)
