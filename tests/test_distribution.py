"""Tests for backend/calculate/distribution.py."""
import numpy as np

from astrocanvas.backend.calculate.distribution import PERCENTILES, value_distribution
from astrocanvas.backend.load.volume_data import FieldHierarchy, GridBlock, LevelData


def _block(values, field="density"):
    return GridBlock(
        left_edge=np.zeros(3),
        right_edge=np.ones(3),
        dimensions=np.array(values.shape),
        fields={field: np.asarray(values, dtype=np.float64)},
    )


def test_value_distribution_linear_and_log():
    arr = np.array([[[1.0, 10.0], [100.0, 1000.0]]])
    b = _block(arr)

    lin = value_distribution(b, "density", log=False, bins=8)
    assert lin["field"] == "density"
    assert lin["log"] is False
    assert lin["min"] == 1.0
    assert lin["max"] == 1000.0
    assert set(lin["percentiles"]) == {str(p) for p in PERCENTILES}
    assert len(lin["histogram"]["counts"]) == 8
    assert sum(lin["histogram"]["counts"]) == 4

    lg = value_distribution(b, "density", log=True, bins=6)
    assert lg["log"] is True
    assert lg["min"] == 0.0
    assert lg["max"] == 3.0
    assert sum(lg["histogram"]["counts"]) == 4


def test_value_distribution_hierarchy_aggregates_blocks():
    b0 = _block(np.array([[[1.0, 2.0]]]))
    b1 = _block(np.array([[[3.0, 4.0]]]))
    h = FieldHierarchy(
        levels={
            0: LevelData(level=0, blocks=[b0]),
            1: LevelData(level=1, blocks=[b1]),
        }
    )
    dist = value_distribution(h, "density", log=False, bins=4)
    assert dist["min"] == 1.0
    assert dist["max"] == 4.0
    assert sum(dist["histogram"]["counts"]) == 4


def test_value_distribution_edge_cases_return_none():
    b = _block(np.array([[[0.0, -5.0]]]))
    # Missing field
    assert value_distribution(b, "temperature", log=False) is None
    # No positive values under log=True
    assert value_distribution(b, "density", log=True) is None
    # Only NaN/Inf values
    bad = _block(np.array([[[np.nan, np.inf, -np.inf]]]))
    assert value_distribution(bad, "density", log=False) is None
