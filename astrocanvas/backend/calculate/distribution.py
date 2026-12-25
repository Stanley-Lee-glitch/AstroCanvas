"""
The value distribution of a volume (min, max, percentiles, histogram).

Each volume object stores it in its sidecars (extra.distribution): a preview of the data,
and what the automatic emission band levels are computed from (export/bands.read_emission_bands),
so pipeline.json never needs to know the data's range in advance.
"""

import numpy as np

PERCENTILES = [0.1, 1, 5, 25, 50, 75, 95, 99, 99.9]


def value_distribution(grid, field, log, bins=64):
    """min, max, percentiles and a histogram of ``field`` over every block of a GridBlock or
    FieldHierarchy (log10 of the positive values with ``log``). None when there are no values."""
    blocks = [b for lev in grid.levels.values() for b in lev.blocks] if hasattr(grid, "levels") else [grid]
    vals = [np.asarray(b.fields[field], dtype=np.float64).ravel() for b in blocks if field in getattr(b, "fields", {})]
    if not vals:
        return None
    v = np.concatenate(vals)
    if log:
        v = np.log10(v[v > 0])
    v = v[np.isfinite(v)]
    if v.size == 0:
        return None
    counts, edges = np.histogram(v, bins=bins)
    r = lambda x: round(float(x), 4) if log else float(f"{float(x):.6g}")     # without log: any size of number
    return {"field": field, "log": bool(log), "min": r(v.min()), "max": r(v.max()),
            "percentiles": {str(k): r(x) for k, x in zip(PERCENTILES, np.percentile(v, PERCENTILES))},
            "histogram": {"edges": [r(e) for e in edges], "counts": counts.tolist()}}
