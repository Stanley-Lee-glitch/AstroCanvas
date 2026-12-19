import os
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
    field_ranges: Dict[str, Tuple[float, float]] = field(default_factory=dict)

    def keys(self):
        return list(self.fields.keys())

    def get_field_value_ranges(
        self,
        fields: Union[str, List[str]] = None,
        log: bool = False,
    ) -> Dict[str, Tuple[float, float]]:
        """Compute and cache min/max values for this block."""
        if fields is None:
            fields = list(self.fields.keys())
        elif isinstance(fields, str):
            fields = [fields]

        ranges = {}
        for field_name in fields:
            if field_name not in self.fields:
                continue
            values = self.fields[field_name].ravel()
            if log:
                values = np.log10(np.clip(values, a_min=1e-10, a_max=None))
            ranges[field_name] = (float(np.min(values)), float(np.max(values)))

        self.field_ranges = ranges
        return dict(ranges)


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
    field_ranges: Dict[str, Tuple[float, float]] = field(default_factory=dict)

    @property
    def num_blocks(self) -> int:
        return len(self.blocks)

    def get_field_value_ranges(
        self,
        fields: Union[str, List[str]] = None,
        log: bool = False,
    ) -> Dict[str, Tuple[float, float]]:
        """Compute and cache min/max values aggregated over this level."""
        if not self.blocks:
            self.field_ranges = {}
            return {}

        if fields is None:
            fields = sorted({field_name for block in self.blocks for field_name in block.fields})
        elif isinstance(fields, str):
            fields = [fields]

        ranges = {}
        for field_name in fields:
            values = [
                block.get_field_value_ranges(fields=[field_name], log=log)[field_name]
                for block in self.blocks
                if field_name in block.fields
            ]
            if not values:
                continue
            mins = [v[0] for v in values]
            maxs = [v[1] for v in values]
            ranges[field_name] = (float(min(mins)), float(max(maxs)))

        self.field_ranges = ranges
        return dict(ranges)


@dataclass
class FieldHierarchy:
    """
    A hierarchical structure for organizing AMR volume data by level and
    block, with units.
    """
    unit: Dict[str, str]
    field_units: Dict[str, object] = field(default_factory=dict)
    levels: Dict[int, GridLevel] = field(default_factory=dict)
    field_ranges: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    object_name: Optional[str] = None
    # "blocks": the simulation's own blocks (they must not overlap)
    # "levels": one complete uniform grid per refinement level, block_id == level
    #           (coarser levels are also filled where a finer level covers them)
    layout: str = "blocks"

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

    def get_field_value_ranges(
        self,
        fields: Union[str, List[str]] = None,
        log: bool = False,
    ) -> Dict[str, Tuple[float, float]]:
        """Compute and cache the global min/max range for this hierarchy."""
        if not self.levels:
            self.field_ranges = {}
            return {}

        if fields is None:
            fields = sorted({field_name for level in self.levels.values() for block in level.blocks for field_name in block.fields})
        elif isinstance(fields, str):
            fields = [fields]

        ranges = {}
        for field_name in fields:
            values = [
                level.get_field_value_ranges(fields=[field_name], log=log).get(field_name)
                for level in self.levels.values()
                if field_name in {b_name for block in level.blocks for b_name in block.fields}
            ]
            values = [v for v in values if v is not None]
            if not values:
                continue
            mins = [v[0] for v in values]
            maxs = [v[1] for v in values]
            ranges[field_name] = (float(min(mins)), float(max(maxs)))

        self.field_ranges = ranges
        return dict(ranges)

    def analyze_field_data(
        self,
        fields: Union[str, List[str]] = None,
        log: bool = False,
        axis: int = 0,
        percentile: float = 50.0,
        slice_pos: float = None,
        levels: List[int] = None,
        output_path: str = None,
        value_ranges: Optional[Union[Tuple[float, float], Dict[str, Tuple[float, float]]]] = None,
    ) -> Dict[str, object]:
        """High-level analysis for this hierarchy, including optional preview generation."""
        def _transform_values(values: np.ndarray) -> np.ndarray:
            if not log:
                return values
            return np.log10(np.clip(values, a_min=1e-10, a_max=None))

        def _collect_blocks():
            level_ids = sorted(self.levels.keys()) if levels is None else sorted(levels)
            blocks = [
                (lvl, block)
                for lvl in level_ids if lvl in self.levels
                for block in self.levels[lvl].blocks
            ]
            cell_size_map = {
                lvl: self.levels[lvl].cell_size for lvl in level_ids if lvl in self.levels
            }
            return blocks, cell_size_map

        def _resolve_preview_range(field_name: str):
            if value_ranges is None:
                return None
            if isinstance(value_ranges, dict):
                if field_name not in value_ranges:
                    return None
                range_values = value_ranges[field_name]
            else:
                range_values = value_ranges
            if len(range_values) != 2:
                raise ValueError("value_ranges entries must be (min, max) pairs.")
            range_min, range_max = float(range_values[0]), float(range_values[1])
            if range_min >= range_max:
                raise ValueError("value_ranges entries must satisfy min < max.")
            return range_min, range_max

        all_blocks, cell_size_map = _collect_blocks()
        if not all_blocks:
            return {"fields": [], "ranges": {}, "preview": None}

        if fields is None:
            fields = sorted({field_name for _, block in all_blocks for field_name in block.fields})
        elif isinstance(fields, str):
            fields = [fields]

        valid_fields = [f for f in fields if any(f in block.fields for _, block in all_blocks)]
        for field_name in fields:
            if field_name not in valid_fields:
                logger.warning(f"  Field '{field_name}' not found in any block; skipping.")
        if not valid_fields:
            return {"fields": [], "ranges": {}, "preview": None}

        ranges = self.get_field_value_ranges(fields=valid_fields, log=log)

        preview = None
        if output_path is not None:
            import matplotlib.pyplot as plt
            all_left = np.min([block.left_edge for _, block in all_blocks], axis=0)
            all_right = np.max([block.right_edge for _, block in all_blocks], axis=0)
            if slice_pos is None:
                pct = min(max(percentile, 0.0), 100.0)
                slice_pos = all_left[axis] + (pct / 100.0) * (all_right[axis] - all_left[axis])

            remaining_axes = [a for a in (0, 1, 2) if a != axis]
            row_axis, col_axis = remaining_axes

            fig, axes_grid = plt.subplots(len(valid_fields), 2, figsize=(12, 5 * len(valid_fields)), squeeze=False)
            fig.suptitle(f"Field Preview  |  axis={axis}  |  slice_pos={slice_pos:.4g}")

            plot_ranges = {
                fname: _resolve_preview_range(fname) or ranges[fname]
                for fname in valid_fields
            }

            for row, field_name in enumerate(valid_fields):
                ax_img, ax_hist = axes_grid[row, 0], axes_grid[row, 1]
                hits = []
                for lvl, block in all_blocks:
                    if field_name not in block.fields:
                        continue
                    if not (block.left_edge[axis] <= slice_pos < block.right_edge[axis]):
                        continue
                    cell = cell_size_map[lvl]
                    idx = int((slice_pos - block.left_edge[axis]) / cell[axis])
                    idx = min(max(idx, 0), block.dims[axis] - 1)
                    slice_2d = np.take(block.fields[field_name], idx, axis=axis)
                    slice_2d = _transform_values(slice_2d)
                    hits.append((lvl, block, slice_2d))

                if not hits:
                    ax_img.set_title(f"'{field_name}'  |  no blocks intersect slice")
                    ax_hist.set_visible(False)
                    continue

                vmin, vmax = plot_ranges[field_name]
                for lvl, block, slice_2d in hits:
                    extent = [
                        block.left_edge[col_axis], block.right_edge[col_axis],
                        block.left_edge[row_axis], block.right_edge[row_axis],
                    ]
                    ax_img.imshow(
                        slice_2d, cmap='viridis', origin='lower',
                        extent=extent, vmin=vmin, vmax=vmax,
                    )

                ax_img.set_xlim(all_left[col_axis], all_right[col_axis])
                ax_img.set_ylim(all_left[row_axis], all_right[row_axis])
                ax_img.set_title(f"{field_name} | axis={axis}")

                ax_img.set_xlabel(['x', 'y', 'z'][col_axis])
                ax_img.set_ylabel(['x', 'y', 'z'][row_axis])

                combined = np.concatenate([v.ravel() for _, _, v in hits])
                ax_hist.hist(combined.ravel(), bins=50, range=(vmin, vmax), color='C0')
                ax_hist.set_title("Value distribution")
                ax_hist.set_xlabel("value")
                ax_hist.set_ylabel("count")

            fig.tight_layout(rect=[0, 0, 1, 0.97])
            fig.savefig(output_path, dpi=180)
            plt.close(fig)
            preview = {"path": output_path, "axis": axis, "slice_pos": slice_pos}
            logger.debug(f"  Preview saved to: {output_path}  |  axis={axis}  |  slice_pos={slice_pos:.4g}")

        return {
            "fields": valid_fields,
            "ranges": ranges,
            "preview": preview,
        }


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

def load_volume(
    ds,
    vtype: str = "gas",
    fields: Union[str, List[str], Dict[str, Callable], None] = None,
    levels: Optional[List[int]] = None,
    region=None,
    verbose: bool = None,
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
                                  levels=levels, region=region, verbose=bool(verbose), object_name=object_name)
    if layout != "blocks":
        raise ValueError(f"Unknown layout '{layout}'; use 'auto', 'blocks' or 'levels'.")
    if report.has_overlap:
        logger.warning("  layout='blocks' on overlapping grids: overlapping cells will be drawn twice.")
    return _load_amr_volume(ds, vtype=vtype, field_names=field_names, field_callables=field_callables,
                            levels=levels, region=region, verbose=bool(verbose), object_name=object_name)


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


def _resolve_field_units(ds, vtype, field_names, field_callables):
    """Real yt fields get their unit from ds.field_info; callables have no registered unit."""
    units = {f: str(ds.field_info[(vtype, f)].units) for f in field_names}
    units.update({name: "derived" for name in field_callables})
    return units


def _load_amr_volume(ds, vtype, field_names, field_callables, levels, region, verbose=False, object_name=None) -> "FieldHierarchy":
    """Load blocks directly from ds.index.grids."""

    hierarchy = FieldHierarchy(
        unit={
            "length": ds.length_unit,
            "mass": ds.mass_unit,
            "time": ds.time_unit,
        },
        field_units=_resolve_field_units(ds, vtype, field_names, field_callables),
        object_name=object_name,
    )

    all_field_names = field_names + list(field_callables.keys())
    logger.debug(f"{'-'*50}")
    logger.debug(f"Loading volume data directly...")
    logger.debug(f"  Unit: length={ds.length_unit}, mass={ds.mass_unit}, time={ds.time_unit}")
    logger.debug(f"  Field units: {hierarchy.field_units}")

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

        field_dict = {f: data_source[(vtype, f)].in_base("code").v for f in field_names}
        for name, fn in field_callables.items():
            field_dict[name] = fn(data_source)

        block = GridBlock(
            block_id=grid.id,
            left_edge=left_edge,
            right_edge=right_edge,
            dims=dims,
            fields=field_dict,
        )
        hierarchy.add_block(level=level, block=block, cell_size=cell_size)

        if verbose:
            logger.debug(f"  Added Block {grid.id} at Level {level}: Left Edge: {left_edge}, Right Edge: {right_edge}, Dims: {dims}")

    hierarchy.get_field_value_ranges(fields=all_field_names, log=False)
    logger.debug(f"{'='*50}")
    logger.debug(f"Field ranges: {hierarchy.field_ranges}")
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


def _load_level_volume(ds, vtype, field_names, field_callables, levels=None, region=None,
                       verbose=False, object_name=None) -> "FieldHierarchy":
    """
    Resample an AMR dataset to one complete uniform grid per level (layout="levels").

    Each level L becomes one GridBlock (block_id = L) covering the bounding box of
    all level-L blocks at level-L resolution. Cells that yt's covering_grid leaves
    empty because only a finer level has data there are filled with the average of
    the finer level (field_ops.fill_from_finer), finest level first.
    """
    from .field_ops import fill_from_finer

    hierarchy = FieldHierarchy(
        unit={"length": ds.length_unit, "mass": ds.mass_unit, "time": ds.time_unit},
        field_units=_resolve_field_units(ds, vtype, field_names, field_callables),
        object_name=object_name,
        layout="levels",
    )
    all_field_names = field_names + list(field_callables.keys())
    logger.debug(f"{'-'*50}")
    logger.debug("Loading volume data as one grid per AMR level...")

    boxes = _level_boxes(ds)
    dx0 = (ds.domain_width / ds.domain_dimensions).to("code_length").value
    r = int(ds.refine_by)
    dle = ds.domain_left_edge.to("code_length").value
    dre = ds.domain_right_edge.to("code_length").value
    # Some outputs (e.g. Athena++ with ghost zones) store blocks with ghost cells, so
    # blocks stick out of the domain. Count them in cells of the coarsest level present
    # (early snapshots can start at level 1) and trim every level box by as many of its
    # own cells.
    lmin = min(boxes)
    n_ghost = np.maximum(np.round((dle - boxes[lmin][0]) / (dx0 / r ** lmin)), 0).astype(int)
    if n_ghost.any():
        logger.debug(f"  Blocks include {n_ghost} ghost cells per side; trimming them.")
    bbox = _region_bbox(region)
    for L in list(boxes):
        dxl = dx0 / r ** L
        le, re = boxes[L]
        le, re = np.maximum(le + n_ghost * dxl, dle), np.minimum(re - n_ghost * dxl, dre)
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
        data = {f: grid[(vtype, f)].in_base("code").v.copy() for f in field_names}
        for name, fn in field_callables.items():
            data[name] = np.array(fn(grid), copy=True)
        if finer is not None:
            for name in data:
                data[name] = fill_from_finer(data[name], le, dx, finer.fields[name], finer.left_edge, r)
        if verbose:
            unfilled = {k: int((v == 0).sum()) for k, v in data.items()}
            logger.debug(f"  Level {L}: box {np.round(le, 5)} .. {np.round(re, 5)}, dims {dims}, zero cells: {unfilled}")
        block = GridBlock(block_id=L, left_edge=le, right_edge=re, dims=dims, fields=data)
        hierarchy.add_block(level=L, block=block, cell_size=dx)
        finer = block

    hierarchy.levels = dict(sorted(hierarchy.levels.items()))
    hierarchy.get_field_value_ranges(fields=all_field_names, log=False)
    logger.debug(f"  Levels: {list(hierarchy.levels)}")
    logger.debug(f"{'='*50}")
    return hierarchy
