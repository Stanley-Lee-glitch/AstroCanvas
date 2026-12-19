"""
One way to turn a volume (a GridBlock or an AMR FieldHierarchy) into VDB files.

``write_volume`` replaces the old grid_to_vdb, hierarchy_to_vdb, hierarchy_to_multiple_vdbs
and grid_to_band_vdb. It always writes through ``vdb_io.write_vdb``, so every ``.vdb`` has
its ``.vdb.json`` sidecar.

Where the files go (``stream`` is a path prefix such as ``Output/Star_Formation``):

    GridBlock                         <stream>/<name>_NNNN.vdb               (one stream)
    FieldHierarchy, split="levels"    <stream>_level_<L>/..._level_<L>_NNNN.vdb   (one stream per level)
    FieldHierarchy, split="blocks"    <stream>_l<L>_b<B>/..._l<L>_b<B>_NNNN.vdb   (one stream per block)
    FieldHierarchy, split="single"    <stream>/<name>_NNNN.vdb, every block a grid in one file

Each stream is a numbered file sequence that Blender plays on one object. With
``frame=None`` the file is ``<stream>.vdb`` instead.

Space: data coordinates become world (Blender) coordinates with one rule, ``space``:

    {"scale": s}               world = data * s                       (default s = 1)
    {"center": true}           move the centre of the data box to the origin first
    {"fit": L}                 scale so the longest side of the box is L (overrides scale)

``{"center": true, "fit": 1}`` is the old ``normalize=True``.
"""

import logging
import os
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from .vdb_io import make_grid_entry, prepare_values, vdb_file_path, write_vdb

logger = logging.getLogger("astrocanvas")


# ------------------------------------------------------------------
# Space rule
# ------------------------------------------------------------------

def space_transform(left_edge: Sequence[float], right_edge: Sequence[float],
                    space: Optional[dict] = None) -> Tuple[float, np.ndarray]:
    """(s, shift) so that world = (data + shift) * s for a box [left_edge, right_edge]."""
    space = {k: v for k, v in (space or {}).items() if not str(k).startswith("_")}
    unknown = set(space) - {"scale", "center", "fit"}
    if unknown:
        raise ValueError(f"Unknown space option(s) {sorted(unknown)}; use scale, center, fit.")
    le = np.asarray(left_edge, dtype=np.float64)
    re = np.asarray(right_edge, dtype=np.float64)
    shift = -(le + re) / 2.0 if space.get("center") else np.zeros(3)
    if space.get("fit") is not None:
        s = float(space["fit"]) / float((re - le).max())
    else:
        s = float(space.get("scale", 1.0))
    return s, shift


def data_bounds(data) -> Tuple[np.ndarray, np.ndarray]:
    """Box of a GridBlock, a FieldHierarchy (union of all blocks) or particles."""
    if hasattr(data, "levels"):
        blocks = [b for lvl in data.levels.values() for b in lvl.blocks]
        le = np.min([np.asarray(b.left_edge, dtype=np.float64) for b in blocks], axis=0)
        re = np.max([np.asarray(b.right_edge, dtype=np.float64) for b in blocks], axis=0)
        return le, re
    return np.asarray(data.left_edge, dtype=np.float64), np.asarray(data.right_edge, dtype=np.float64)


# ------------------------------------------------------------------
# File names
# ------------------------------------------------------------------

def stream_file_path(stream: str, frame: Optional[int] = None) -> str:
    """
    ``Output/Cloud_level_2`` -> ``Output/Cloud_level_2/Cloud_level_2_0005.vdb`` for frame 5
    (the numbered file sequence Blender reads), or ``Output/Cloud_level_2.vdb`` for frame=None.
    """
    if frame is None:
        return vdb_file_path(stream)
    name = os.path.basename(stream.rstrip(os.sep))
    return os.path.join(stream, f"{name}_{int(frame):04d}.vdb")


# ------------------------------------------------------------------
# write_volume
# ------------------------------------------------------------------

def _band_arrays(block, layers: List[dict], cell: float, smooth_sigma: float, ridge_kwargs: Optional[dict],
                 gradients: bool) -> Tuple[Dict[str, np.ndarray], List[dict]]:
    """Band fields (and their gradients) of one block, and the layer list for the sidecar."""
    from .field_ops import band_fields, band_grid_name, band_gradient_fields, band_gradient_name, band_crossings

    arrays = band_fields(block.fields, layers, smooth_sigma=smooth_sigma, ridge_kwargs=ridge_kwargs)
    layers_out = [dict(layer, grid=band_grid_name(layer)) for layer in layers]
    if gradients:
        grads = band_gradient_fields(arrays, layers, cell)
        cross = band_crossings(arrays, grads, layers, cell)
        arrays.update(grads)
        layers_out = [dict(layer, gradient=band_gradient_name(layer), crossings=cross[layer["grid"]])
                      for layer in layers_out]
    return arrays, layers_out


def _block_entries(block, names, s, shift, log10, background, grid_name=None, units=None):
    le = np.asarray(block.left_edge, dtype=np.float64)
    re = np.asarray(block.right_edge, dtype=np.float64)
    entries = []
    for name in names:
        a = block.fields[name]
        vector = np.ndim(a) == 4 and np.shape(a)[-1] == 3
        a = np.asarray(a, dtype=np.float32) if vector else prepare_values(a, log=log10)
        cell = (re - le) / np.asarray(a.shape[:3]) * s
        entry = make_grid_entry(grid_name or name, a, (le + shift) * s, cell, field=name,
                                log=False if vector else log10,
                                background=background.get(name) if isinstance(background, dict) else background)
        if units and name in units:
            entry["units"] = units[name]
        entries.append(entry)
    return entries


def write_volume(
    data,
    stream: str,
    frame: Optional[int] = None,
    fields: Optional[Union[str, List[str]]] = None,
    log: bool = False,
    space: Optional[dict] = None,
    split: str = "auto",
    bands: Optional[List[dict]] = None,
    band_options: Optional[dict] = None,
    half_float: bool = False,
    object_name: Optional[str] = None,
    extra: Optional[dict] = None,
    background: Optional[Union[float, Dict[str, float]]] = None,
    units: Optional[Dict[str, str]] = None,
    core_field: Optional[str] = None,
) -> List[str]:
    """
    Write a GridBlock or a FieldHierarchy to VDB files (see the module docstring for the
    file layout and the ``space`` rule). Returns the sidecar paths.

    fields  : field name(s) to write, each becomes a grid of that name (default: all fields)
    log     : store log10 of the values (recorded per grid in the sidecar)
    split   : FieldHierarchy only. "auto" = "levels" for a hierarchy loaded with
              layout="levels", else "blocks"; or "levels", "blocks", "single"
    bands   : glass-band layers (see field_ops.band_fields). Instead of ``fields``, the
              band fields of each layer (and their gradients) are written, the layers go
              into the sidecar's ``extra["layers"]``, and the background is 0.
              Each layer: field, mode ("contour" or "ridge"), level, width, and the
              Blender-only color, gain, fade_faces.
    band_options : smooth_sigma (0.8), ridge_kwargs, gradients (True)
    units   : {field: unit string}, stored per grid
    core_field : field used to find the core (densest point) of a "levels" export,
                 stored in each level's sidecar (default: the first field)
    """
    box_le, box_re = data_bounds(data)
    s, shift = space_transform(box_le, box_re, space)
    base_extra = dict(extra or {})
    name = object_name or os.path.basename(stream.rstrip(os.sep))

    if not hasattr(data, "levels"):
        # ---- one uniform grid
        names = [fields] if isinstance(fields, str) else list(fields or data.fields)
        info = {"block_id": int(getattr(data, "block_id", 0))}
        if bands:
            opts = dict(smooth_sigma=0.8, ridge_kwargs=None, gradients=True)
            opts.update(band_options or {})
            first = next(iter(data.fields.values()))
            cell = float(((box_re - box_le) / np.asarray(np.shape(first)[:3])).max()) * s
            arrays, layers_out = _band_arrays(data, bands, cell, **opts)
            data = type(data)(block_id=getattr(data, "block_id", 0), left_edge=data.left_edge,
                              right_edge=data.right_edge, dims=data.dims, fields=arrays)
            names, log, background = list(arrays), False, 0.0
            info.update(layout="glass_bands", layers=layers_out)
        info.update(base_extra)
        entries = _block_entries(data, names, s, shift, log, background, units=units)
        path = stream_file_path(stream, frame)
        logger.debug(f"  {path}: grids {names}, cell {entries[0]['cell_size'][0]:.4g}")
        return [write_vdb(path, entries, object_name=name, scale=s, extra=info, half_float=half_float)]

    # ---- AMR hierarchy
    if bands:
        raise ValueError("bands work on a uniform grid; resample the hierarchy first.")
    hierarchy = data
    if split == "auto":
        split = "levels" if getattr(hierarchy, "layout", "blocks") == "levels" else "blocks"
    if split not in ("levels", "blocks", "single"):
        raise ValueError(f"split must be auto, levels, blocks or single, not {split!r}")
    level_ids = sorted(hierarchy.levels)
    all_names = sorted({f for lvl in hierarchy.levels.values() for b in lvl.blocks for f in b.fields})
    names = [fields] if isinstance(fields, str) else list(fields or all_names)

    if split == "single":
        entries = []
        for level_id in level_ids:
            for block in hierarchy.levels[level_id].blocks:
                for f in names:
                    if f not in block.fields:
                        logger.warning(f"Block {block.block_id} has no field '{f}'; skipped.")
                        continue
                    gname = f"{name}_l{level_id}_b{block.block_id}" + ("" if len(names) == 1 else f"_{f}")
                    entries += _block_entries(block, [f], s, shift, log, background, grid_name=gname, units=units)
        info = {"layout": "hierarchy_single_file"}
        info.update(base_extra)
        return [write_vdb(stream_file_path(stream, frame), entries, object_name=name, scale=s, extra=info,
                          half_float=half_float)]

    core = None
    if split == "levels":
        from .field_ops import find_core
        cf = core_field or names[0]
        finest = hierarchy.levels[level_ids[-1]].blocks[0]
        if cf in finest.fields:
            c = find_core(finest.fields[cf], finest.left_edge, hierarchy.levels[level_ids[-1]].cell_size)
            to_world = lambda p: ((np.asarray(p, dtype=np.float64) + shift) * s).tolist()
            core = {"peak": to_world(c["peak"]), "position": to_world(c["position"]),
                    "max": c["max"], "level": int(level_ids[-1])}

    paths = []
    for k, level_id in enumerate(level_ids):
        for block in hierarchy.levels[level_id].blocks:
            present = [f for f in names if f in block.fields]
            if not present:
                logger.warning(f"Block {block.block_id} has none of the fields {names}; skipped.")
                continue
            if split == "levels":
                child = None
                if k + 1 < len(level_ids):
                    cb = hierarchy.levels[level_ids[k + 1]].blocks[0]
                    child = {"left_edge": ((np.asarray(cb.left_edge, dtype=np.float64) + shift) * s).tolist(),
                             "right_edge": ((np.asarray(cb.right_edge, dtype=np.float64) + shift) * s).tolist()}
                sub = f"{stream}_level_{level_id}"
                info = {"layout": "amr_level", "level": int(level_id), "coarsest": k == 0,
                        "child_bounds": child, "core": core}
            else:
                sub = f"{stream}_l{level_id}_b{block.block_id}"
                info = {"layout": "hierarchy_block", "level": int(level_id)}
            info["block_id"] = int(block.block_id)
            info.update(base_extra)
            entries = _block_entries(block, present, s, shift, log, background, units=units)
            paths.append(write_vdb(stream_file_path(sub, frame), entries, object_name=name, scale=s,
                                   extra=info, half_float=half_float))
    logger.debug(f"  wrote {len(paths)} VDB files for {name} (split={split})")
    return paths


def add_band_gradients(vdb_path: str, half_float: bool = True, smooth_sigma: float = 0.7,
                       cutoff: float = 3.0) -> str:
    """
    Add the gradient grids (see ``write_volume(bands=...)``) to a band VDB written
    without them, in place, so older exports can be shown live in Blender without
    running the whole export again. Returns the sidecar path.
    """
    import openvdb as vdb
    from .vdb_io import read_vdb_metadata
    from .field_ops import band_gradient_fields, band_gradient_name, band_crossings, band_grid_name

    meta = read_vdb_metadata(vdb_path)
    extra = dict(meta.get("extra", {}))
    layers = extra.get("layers")
    if extra.get("layout") != "glass_bands" or not layers:
        raise ValueError(f"{vdb_path} is not a band VDB (no glass_bands layers in its sidecar).")
    entries, arrays = [], {}
    for g in meta["grids"]:
        if g.get("type") == "vec3":
            continue   # old gradients are recomputed
        a = np.zeros(g["dims"], dtype=np.float32)
        vdb.read(vdb_path, g["name"]).copyToArray(a)
        arrays[g["name"]] = a
        entries.append(make_grid_entry(g["name"], a, g["left_edge"], g["cell_size"], field=g["field"],
                                       log=g["log"], background=g["background"]))
    ref = meta["grids"][0]
    grads = band_gradient_fields(arrays, layers, float(max(ref["cell_size"])),
                                 smooth_sigma=smooth_sigma, cutoff=cutoff)
    for gname, a in grads.items():
        entries.append(make_grid_entry(gname, a, ref["left_edge"], ref["cell_size"], field=gname))
    cross = band_crossings(arrays, grads, layers, float(max(ref["cell_size"])))
    extra["layers"] = [dict(layer, gradient=band_gradient_name(layer), crossings=cross[band_grid_name(layer)])
                       for layer in layers]
    path = write_vdb(vdb_path, entries, object_name=meta.get("object_name"), scale=meta.get("scale", 1.0),
                     extra=extra, half_float=half_float)
    logger.info(f"  Added gradient grids {list(grads)} to {vdb_path}")
    return path
