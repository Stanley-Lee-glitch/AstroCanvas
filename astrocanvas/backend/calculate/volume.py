"""
Volume preparation before export: log10 scaling with a shared floor across blocks/levels,
and finding the densest core of an AMR hierarchy.
"""

from dataclasses import replace
from typing import Dict, List, Optional, Sequence, Union

import numpy as np

from .field_ops import find_core

EMPTY_LOG = -300.0   # log10 value written everywhere in a grid without a single positive value


def log_of(log: Union[bool, Dict[str, bool]], field: str) -> bool:
    """Whether ``field`` is written as log10: ``log`` is one answer for every field, or {field: true/false}
    (a field that is not listed is written as it is)."""
    return bool(log.get(field, False)) if isinstance(log, dict) else bool(log)


def log_floor(arrays) -> Optional[float]:
    """The smallest positive value in ``arrays``, or None when nothing is positive. Log grids store
    it where there is no logarithm (zero, negative, NaN), so it follows the data's own units."""
    lows = []
    for a in arrays:
        a = np.asarray(a, dtype=np.float64)
        a = a[(a > 0) & np.isfinite(a)]
        if a.size:
            lows.append(float(a.min()))
    return min(lows) if lows else None


def prepare_values(values, log: bool = False, floor: Optional[float] = None) -> np.ndarray:
    """float32 array, optionally log10. Values without a logarithm become log10(floor); the default
    floor is log_floor of the array, so give one floor to the blocks and levels that are drawn together."""
    a = np.asarray(values, dtype=np.float64)
    if log:
        floor = floor or log_floor([a]) or 10 ** EMPTY_LOG
        a = np.log10(np.where((a > 0) & np.isfinite(a), a, floor))
    return np.nan_to_num(a).astype(np.float32)


def _log_floors(blocks, names) -> Dict[str, float]:
    """{field: its log_floor over every block}, so all blocks and levels of a frame share one floor."""
    return {n: log_floor(b.fields[n] for b in blocks if n in b.fields) or 10 ** EMPTY_LOG for n in names}


def _prepare_block(block, names, log, floors):
    new_fields = {}
    for name in names:
        if name not in block.fields:
            continue
        a = block.fields[name]
        vector = np.ndim(a) == 4 and np.shape(a)[-1] == 3
        new_fields[name] = (
            np.asarray(a, dtype=np.float32)
            if vector
            else prepare_values(a, log=log_of(log, name), floor=(floors or {}).get(name))
        )
    out = replace(block, fields=new_fields)
    for attr in ("extra", "time", "box", "field_units", "band_layers"):
        if hasattr(block, attr):
            setattr(out, attr, getattr(block, attr))
    return out


def prepare_volume_data(
    data,
    fields: Optional[Union[str, List[str]]] = None,
    log: Union[bool, Dict[str, bool]] = False,
):
    """Return a copy of ``data`` (GridBlock or FieldHierarchy) with float32 arrays,
    taking log10 of each logged field with one shared floor across all blocks and levels."""
    if not hasattr(data, "levels"):
        names = [fields] if isinstance(fields, str) else list(fields or data.fields)
        floors = _log_floors([data], names) if log else None
        return _prepare_block(data, names, log, floors)

    all_names = sorted({f for lvl in data.levels.values() for b in lvl.blocks for f in b.fields})
    names = [fields] if isinstance(fields, str) else list(fields or all_names)
    floors = _log_floors([b for lvl in data.levels.values() for b in lvl.blocks], names) if log else None
    new_levels = {}
    for level_id, lvl in data.levels.items():
        new_levels[level_id] = replace(
            lvl,
            blocks=[_prepare_block(b, names, log, floors) for b in lvl.blocks],
        )
    out = replace(data, levels=new_levels)
    for attr in ("extra", "time", "box", "layout", "field_units", "band_layers"):
        if hasattr(data, attr):
            setattr(out, attr, getattr(data, attr))
    return out


def volume_core(hierarchy, field: str, scale: float, shift: Sequence[float]) -> Optional[dict]:
    """Densest cell of the finest level of ``hierarchy``, in world coordinates."""
    if not hasattr(hierarchy, "levels") or not hierarchy.levels:
        return None
    level_ids = sorted(hierarchy.levels)
    finest = hierarchy.levels[level_ids[-1]].blocks[0]
    if field not in finest.fields:
        return None
    c = find_core(finest.fields[field], finest.left_edge, hierarchy.levels[level_ids[-1]].cell_size)
    sh = np.asarray(shift, dtype=np.float64)
    to_world = lambda p: ((np.asarray(p, dtype=np.float64) + sh) * scale).tolist()
    return {
        "peak": to_world(c["peak"]),
        "position": to_world(c["position"]),
        "max": c["max"],
        "level": int(level_ids[-1]),
    }
