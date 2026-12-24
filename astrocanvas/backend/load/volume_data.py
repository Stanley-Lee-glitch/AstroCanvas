import numpy as np
from dataclasses import dataclass, field
from typing import Union, Dict, Tuple, List, Optional, Callable

import logging
logger = logging.getLogger("astrocanvas")


@dataclass
class GridBlock:
    """
    A uniform rectangular grid, containing field data and metadata.
    This is the basic unit of volume data that will be converted to VDB
    and imported into Blender.
    """
    block_id: int
    left_edge: np.ndarray   # (3,) array of floats
    right_edge: np.ndarray  # (3,) array of floats
    dims: np.ndarray        # (3,) array of ints
    fields: Dict[str, np.ndarray]
    def keys(self):
        return list(self.fields.keys())

@dataclass
class GridLevel:
    """
    For AMR datasets, we group blocks by their refinement level. Each
    level contains multiple blocks of the same cell size. It may or may
    not be contiguous in space.
    """
    level: int
    cell_size: np.ndarray  # (3,) array of floats
    blocks: List[GridBlock] = field(default_factory=list)


@dataclass
class FieldHierarchy:
    """
    A hierarchical structure for organizing AMR volume data by level and
    block, with units.
    """
    unit: Dict[str, str]
    field_units: Dict[str, object] = field(default_factory=dict)
    levels: Dict[int, GridLevel] = field(default_factory=dict)
    object_name: Optional[str] = None
    # "blocks": the simulation's own blocks (they must not overlap)
    # "levels": one complete uniform grid per refinement level, block_id == level
    #           (coarser levels are also filled where a finer level covers them)
    layout: str = "blocks"
    domain: Optional[Tuple[np.ndarray, np.ndarray]] = None

    def add_block(self, level: int, block: GridBlock, cell_size):
        if level not in self.levels:
            self.levels[level] = GridLevel(level=level, cell_size=cell_size)
        self.levels[level].blocks.append(block)

    @staticmethod
    def analyze_grid_structure(ds) -> "GridStructureReport":
        """
        Inspect a yt dataset's AMR grid hierarchy and check whether blocks overlap.
        This is the dataset-level structure analysis used by load_volume().
        """
        grids_by_level: Dict[int, List] = {}
        for g in ds.index.grids:
            grids_by_level.setdefault(int(g.Level), []).append(g)

        overlapping_pairs: List[Tuple[int, int, int]] = []
        for lvl, grids in grids_by_level.items():
            if len(grids) <= 1:
                continue
            for i in range(len(grids)):
                for j in range(i + 1, len(grids)):
                    g1_left, g1_right = grids[i].LeftEdge.v, grids[i].RightEdge.v
                    g2_left, g2_right = grids[j].LeftEdge.v, grids[j].RightEdge.v
                    if np.all(g1_left < g2_right) and np.all(g1_right > g2_left):
                        overlapping_pairs.append((lvl, int(grids[i].id), int(grids[j].id)))

        # Codes that keep parent grids under their refined children (Enzo, FLASH, ...)
        # overlap across levels: the parent's cells there would be drawn as well.
        overlapping_pairs += _cross_level_overlaps(ds.index.grids)

        refine_by = int(np.atleast_1d(getattr(ds, "refine_by", 2))[0])

        return GridStructureReport(
            levels=sorted(grids_by_level.keys()),
            grids_per_level={lvl: len(g) for lvl, g in grids_by_level.items()},
            has_overlap=len(overlapping_pairs) > 0,
            overlapping_pairs=overlapping_pairs,
            refine_by=refine_by,
        )

@dataclass
class GridStructureReport:
    """
    Result of analyze_grid_structure().
    """
    levels: List[int]
    grids_per_level: Dict[int, int]
    has_overlap: bool
    overlapping_pairs: List[Tuple[int, int, int]]  # (level, grid_id_1, grid_id_2)
    refine_by: int


# Loading

def data_bounds(data) -> Tuple[np.ndarray, np.ndarray]:
    """Box of a GridBlock, a FieldHierarchy (union of all blocks) or particles."""
    if hasattr(data, "levels"):
        blocks = [b for lvl in data.levels.values() for b in lvl.blocks]
        le = np.min([np.asarray(b.left_edge, dtype=np.float64) for b in blocks], axis=0)
        re = np.max([np.asarray(b.right_edge, dtype=np.float64) for b in blocks], axis=0)
        return le, re
    return np.asarray(data.left_edge, dtype=np.float64), np.asarray(data.right_edge, dtype=np.float64)


def load_volume(
    ds,
    vtype: str = "gas",
    fields: Union[str, List[str], Dict[str, Callable], None] = None,
    levels: Optional[List[int]] = None,
    region=None,
    object_name: Optional[str] = None,
    layout: str = "auto",
) -> "FieldHierarchy":
    """
    Load AMR volume data from a yt dataset, grouped by level.

    Grid structure is inspected by analyze_grid_structure and load
    directly from ds.index.grids ("blocks") or as one covering grid per level ("levels").

    Parameters
    ----------
    ds : yt.Dataset
        The yt dataset object.
    vtype : str
        yt field type (default: "gas")
    fields : str | list[str] | dict[str, Callable] | None
        Field name(s) to fetch, e.g. ["density", "temperature"]. Default: ["density"].
        Also accepts a single {name: callable} dict for a derived field not
        directly stored as a yt field. 
        Example:
            def OI_fraction(data_source, vtype="gas"):
                frac = data_source[(vtype, "SpeciesFractions")]
                return np.ascontiguousarray(np.asarray(frac)[..., 23])

            hierarchy = load_volume(ds, fields={"OI_fraction": OI_fraction})
        
    levels : list or None
        AMR levels to include (native path only); None = all
    region : yt data container or None
        Optional region selector.
    layout : "auto" | "blocks" | "levels"
        "blocks": one GridBlock per simulation block (ds.index.grids). Only
        correct when blocks do not overlap.
        "levels": one complete uniform grid per refinement level (block_id is
        the level). Cells of a level that a finer level covers are filled with
        the average of the finer cells, so every level grid has no holes and
        neighbouring levels can be blended without seams. Assumes nested
        refinement (one refined region per level, as in the Star_Formation run);
        with several disjoint regions the level box is their bounding box.
        "auto" (default): "blocks" when no blocks overlap, else "levels".
    object_name : str or None
        Stored on the returned FieldHierarchy as `.object_name` -- an
        identity for this hierarchy paralleling the dict key you'd use in
        save({object_name: [...]}) for particle/surface data. Optional;
        used by write_volume for naming when set,
        falls back to the field name otherwise (unchanged from before this
        was added).

    Returns
    -------
    FieldHierarchy
        A structured hierarchy of grid blocks organized by AMR level,
        containing field data and units.
    """
    
    def _resolve_volume_fields(fields: Union[str, List[str], Dict[str, Callable], None]):
        if fields is None:
            return ["density"], {}
        if isinstance(fields, str):
            return [fields], {}
        if isinstance(fields, dict):
            return [], dict(fields)
        return list(fields), {}

    field_names, field_callables = _resolve_volume_fields(fields)

    logger.debug(f"Loading volume data from dataset: {ds}. Inspecting grid structure...")
    logger.debug(f"{'-'*50}")

    report = FieldHierarchy.analyze_grid_structure(ds)
    logger.debug(f"  Levels found: {report.levels}")
    logger.debug(f"  Grids per level: {report.grids_per_level}")

    if layout == "auto":
        layout = "levels" if report.has_overlap else "blocks"
        if report.has_overlap:
            logger.debug(f"  Overlapping grids detected ({len(report.overlapping_pairs)} pair(s)); using layout='levels'.")
        else:
            logger.debug("  No overlapping grids detected; using layout='blocks'.")
    if layout == "levels":
        return _load_level_volume(ds, vtype=vtype, field_names=field_names, field_callables=field_callables,
                                  levels=levels, region=region, object_name=object_name)
    if layout != "blocks":
        raise ValueError(f"Unknown layout '{layout}'; use 'auto', 'blocks' or 'levels'.")
    if report.has_overlap:
        logger.warning("  layout='blocks' on overlapping grids: overlapping cells will be drawn twice.")
    return _load_amr_volume(ds, vtype=vtype, field_names=field_names, field_callables=field_callables,
                            levels=levels, region=region, object_name=object_name)


def _cross_level_overlaps(grids, chunk: int = 512) -> List[Tuple[int, int, int]]:
    """(level of the finer grid, finer id, coarser id) for grids overlapping a grid of another level."""
    if len(grids) < 2:
        return []
    le = np.array([g.LeftEdge.to("code_length").value for g in grids], dtype=np.float64)
    re = np.array([g.RightEdge.to("code_length").value for g in grids], dtype=np.float64)
    lv = np.array([int(g.Level) for g in grids])
    ids = np.array([int(g.id) for g in grids])
    tol = 1e-9 * float(np.max(re - le))
    pairs = []
    for start in range(0, len(grids), chunk):
        sl = slice(start, start + chunk)
        hit = (np.all(le[sl, None, :] < re[None, :, :] - tol, axis=2)
               & np.all(re[sl, None, :] > le[None, :, :] + tol, axis=2)
               & (lv[sl, None] > lv[None, :]))
        for i, j in zip(*np.nonzero(hit)):
            pairs.append((int(lv[start + i]), int(ids[start + i]), int(ids[j])))
    return pairs


def _read_fields(source, vtype, field_names, field_callables, field_units):
    """
    {name: array} of one yt grid, in code units. `field_units` gets the unit each array is really in:
    ds.field_info names the unit yt shows by default (g/cm**3 for Enzo), not the one read here.
    """
    data = {}
    for f in field_names:
        values = source[(vtype, f)].in_base("code")
        data[f] = values.v
        unit = str(values.units)
        field_units[f] = "" if unit == "dimensionless" else unit
    for name, fn in field_callables.items():
        data[name] = fn(source)
        field_units[name] = "derived"          # a callable has no registered unit
    return data


def _load_amr_volume(ds, vtype, field_names, field_callables, levels, region, object_name=None) -> "FieldHierarchy":
    """Load blocks directly from ds.index.grids."""

    hierarchy = FieldHierarchy(
        unit={
            "length": ds.length_unit,
            "mass": ds.mass_unit,
            "time": ds.time_unit,
        },
        object_name=object_name,
        domain=(ds.domain_left_edge.to("code_length").value.astype(np.float64),
                ds.domain_right_edge.to("code_length").value.astype(np.float64)),
    )

    logger.debug(f"{'-'*50}")
    logger.debug("Loading volume data directly...")
    logger.debug(f"  Unit: length={ds.length_unit}, mass={ds.mass_unit}, time={ds.time_unit}")

    for grid in ds.index.grids:
        level = int(grid.Level)
        if levels is not None and level not in levels:
            continue

        if region is not None:
            selector = region & grid
            if selector is None:
                continue
            data_source = selector
        else:
            data_source = grid

        dims = np.array([int(d) for d in data_source.ActiveDimensions])
        left_edge = np.array([float(d) for d in data_source.LeftEdge.to_value()])
        right_edge = np.array([float(d) for d in data_source.RightEdge.to_value()])
        cell_size = np.array([float(d) for d in data_source.dds.to("code_length").value])

        field_dict = _read_fields(data_source, vtype, field_names, field_callables, hierarchy.field_units)

        block = GridBlock(
            block_id=grid.id,
            left_edge=left_edge,
            right_edge=right_edge,
            dims=dims,
            fields=field_dict,
        )
        hierarchy.add_block(level=level, block=block, cell_size=cell_size)

        logger.debug(f"  Added Block {grid.id} at Level {level}: Left Edge: {left_edge}, Right Edge: {right_edge}, Dims: {dims}")

    logger.debug(f"{'='*50}")
    logger.debug(f"  Field units: {hierarchy.field_units}")
    logger.debug(f"Finished loading volume dataset {ds}.")
    return hierarchy


def _region_bbox(region) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """(left, right) of a yt region in code units, or None."""
    if region is None:
        return None
    if hasattr(region, "left_edge") and hasattr(region, "right_edge"):
        return (np.array([float(x) for x in region.left_edge.to("code_length").value]),
                np.array([float(x) for x in region.right_edge.to("code_length").value]))
    if hasattr(region, "get_bbox"):
        left, right = region.get_bbox()
        return np.array([float(x) for x in left]), np.array([float(x) for x in right])
    logger.warning("  Could not read a bounding box from `region`; loading the full levels.")
    return None


def _level_boxes(ds) -> Dict[int, Tuple[np.ndarray, np.ndarray]]:
    """Bounding box (left, right) of all grids at each level, in code units."""
    boxes = {}
    for g in ds.index.grids:
        L = int(g.Level)
        le, re = g.LeftEdge.to("code_length").value, g.RightEdge.to("code_length").value
        if L in boxes:
            boxes[L] = (np.minimum(boxes[L][0], le), np.maximum(boxes[L][1], re))
        else:
            boxes[L] = (np.array(le, dtype=np.float64), np.array(re, dtype=np.float64))
    return boxes


def fill_from_finer(
    coarse: np.ndarray,
    coarse_left_edge,
    coarse_cell_size,
    fine: np.ndarray,
    fine_left_edge,
    refine_by: int,
    hole: Optional[np.ndarray] = None,
) -> np.ndarray:
    """
    Fill the cells of ``coarse`` that are covered only by a finer level with the
    average of the ``refine_by**3`` fine cells inside each of them.

    ``hole`` marks the cells to fill (default: cells equal to 0, which is what yt's
    ``covering_grid`` leaves where only a finer level has data). Proper nesting is
    assumed, so the fine box starts on a whole coarse cell. Returns a new array.
    """
    out = np.array(coarse, copy=True)
    hole = (out == 0) if hole is None else np.asarray(hole, dtype=bool)
    r = int(refine_by)
    dx = np.asarray(coarse_cell_size, dtype=np.float64)
    i0 = np.round((np.asarray(fine_left_edge, dtype=np.float64)
                   - np.asarray(coarse_left_edge, dtype=np.float64)) / dx).astype(int)
    n = np.array(fine.shape) // r
    f = np.asarray(fine)[: n[0] * r, : n[1] * r, : n[2] * r]
    avg = f.reshape(n[0], r, n[1], r, n[2], r).mean(axis=(1, 3, 5))
    sl = tuple(slice(i0[k], i0[k] + n[k]) for k in range(3))
    sub, subhole = out[sl], hole[sl]
    sub[subhole] = avg[subhole]
    out[sl] = sub
    return out


def _load_level_volume(ds, vtype, field_names, field_callables, levels=None, region=None,
                       object_name=None) -> "FieldHierarchy":
    """
    Resample an AMR dataset to one complete uniform grid per level (layout="levels").

    Each level L becomes one GridBlock (block_id = L) covering the bounding box of
    all level-L blocks at level-L resolution. Cells that yt's covering_grid leaves
    empty because only a finer level has data there are filled with the average of
    the finer level (fill_from_finer), finest level first.
    """
    boxes = _level_boxes(ds)
    dx0 = (ds.domain_width / ds.domain_dimensions).to("code_length").value
    r = int(ds.refine_by)
    dle = ds.domain_left_edge.to("code_length").value.astype(np.float64)
    dre = ds.domain_right_edge.to("code_length").value.astype(np.float64)
    hierarchy = FieldHierarchy(
        unit={"length": ds.length_unit, "mass": ds.mass_unit, "time": ds.time_unit},
        object_name=object_name,
        layout="levels",
        domain=(dle.copy(), dre.copy()),
    )
    logger.debug(f"{'-'*50}")
    logger.debug("Loading volume data as one grid per AMR level...")
    bbox = _region_bbox(region)
    for L in list(boxes):
        dxl = dx0 / r ** L
        le, re = boxes[L]
        le, re = np.maximum(le, dle), np.minimum(re, dre)
        if bbox is not None:
            # snap the region to whole level cells so levels stay aligned
            le = np.maximum(le, dle + np.floor((bbox[0] - dle) / dxl) * dxl)
            re = np.minimum(re, dle + np.ceil((bbox[1] - dle) / dxl) * dxl)
        if np.any(re <= le) or (levels is not None and L not in levels):
            del boxes[L]
            continue
        boxes[L] = (le, re)

    finer = None
    for L in sorted(boxes, reverse=True):          # finest first, so it can fill coarser holes
        le, re = boxes[L]
        dx = dx0 / r ** L
        dims = np.round((re - le) / dx).astype(int)
        grid = ds.covering_grid(level=L, left_edge=le, dims=dims)
        data = {f: np.array(a, copy=True) for f, a in
                _read_fields(grid, vtype, field_names, field_callables, hierarchy.field_units).items()}
        if finer is not None:
            for name in data:
                data[name] = fill_from_finer(data[name], le, dx, finer.fields[name], finer.left_edge, r)
        logger.debug(f"  Level {L}: box {np.round(le, 5)} .. {np.round(re, 5)}, dims {dims}")
        block = GridBlock(block_id=L, left_edge=le, right_edge=re, dims=dims, fields=data)
        hierarchy.add_block(level=L, block=block, cell_size=dx)
        finer = block

    hierarchy.levels = dict(sorted(hierarchy.levels.items()))
    logger.debug(f"  Levels: {list(hierarchy.levels)}")
    logger.debug(f"  Field units: {hierarchy.field_units}")
    logger.debug(f"{'='*50}")
    return hierarchy
