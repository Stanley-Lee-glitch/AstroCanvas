"""
One way to write VDB files, with a JSON metadata sidecar for every file.

Every exporter in AstroCanvas (write_volume below and the plugins that use it)
writes through ``write_vdb``, so each
``<name>.vdb`` always has a ``<name>.vdb.json`` next to it. The Blender side reads it
with ``read_vdb_metadata`` instead of guessing from file names.

Sidecar schema (version 1)
--------------------------
{
  "astrovis_vdb": 1,
  "vdb": "<file name of the .vdb>",
  "object_name": "<optional name for the Blender object>",
  "grids": [                         # one entry per grid in the file
    {"name": "density",              # grid name inside the VDB (Blender attribute name)
     "field": "density",             # source field
     "log": true,                    # values are log10(field)
     "range": [min, max],            # value range written
     "background": b,                # VDB background value
     "left_edge": [x, y, z],         # world-space box of this grid (after scale)
     "right_edge": [x, y, z],
     "cell_size": [dx, dy, dz],
     "dims": [nx, ny, nz],
     "units": "g/cm**3",             # unit of the field before any log (when known)
     "type": "vec3"}                 # only for vector grids (3 values per voxel; range = length)
  ],
  "bounds": {"left_edge": [...], "right_edge": [...]},   # union of all grids
  "scale": s,                        # world units per data unit
  "extra": {...}                     # exporter-specific (layers, AMR level, core, ...)
}

Voxel placement: voxel (i, j, k) is centred at left_edge + (i + 0.5) * cell_size, i.e. the
VDB covers exactly [left_edge, right_edge] with no stretch and no half-cell shift.
"""

import json
import os
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from ..load.volume_data import data_bounds

import logging
logger = logging.getLogger("astrocanvas")

SCHEMA_VERSION = 1


def sidecar_path(vdb_path: str) -> str:
    """``run_0060.vdb`` -> ``run_0060.vdb.json``"""
    return vdb_path + ".json"


def vdb_file_path(file_path: str) -> str:
    """Accept a path with or without the ``.vdb`` extension."""
    return file_path if file_path.lower().endswith(".vdb") else f"{file_path}.vdb"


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


def make_grid_entry(
    name: str,
    data: np.ndarray,
    left_edge: Sequence[float],
    cell_size: Sequence[float],
    field: Optional[str] = None,
    log: bool = False,
    background: Optional[float] = None,
) -> dict:
    """One grid for ``write_vdb`` (world-space ``left_edge`` and ``cell_size``)."""
    return {"name": name, "data": np.asarray(data, dtype=np.float32), "left_edge": np.asarray(left_edge, dtype=np.float64),
            "cell_size": np.asarray(cell_size, dtype=np.float64), "field": field or name, "log": bool(log),
            "background": background}


def write_vdb(
    file_path: str,
    grids: List[dict],
    object_name: Optional[str] = None,
    scale: float = 1.0,
    extra: Optional[dict] = None,
    half_float: bool = False,
    npz: bool = False,
    vdb_file: bool = True,
    memory: Optional[dict] = None,
) -> str:
    """
    Write ``grids`` (entries from ``make_grid_entry``) into one VDB plus its JSON
    sidecar. Returns the sidecar path.

    vdb_file : write the ``.vdb`` file (needs openvdb). When False (viewer-only run),
               openvdb is not imported and ``npz`` is forced to True so the arrays are
               saved as ``<name>.npz`` alongside the ``.vdb.json`` sidecar.

    npz : also write the same arrays as ``<name>.npz`` next to the ``.vdb``, so tools
          without openvdb (the web viewer builder) can read them (read_volume_arrays).

    memory : optional dict (with ``vdb_meta`` and ``vdb_arrays`` dicts). When given,
             nothing is written to disk; the sidecar dict and arrays are stored in
             memory instead (used when ``export.blender`` is disabled).

    half_float : store the values as 16-bit floats (OpenVDB saveFloatAsHalf). About
                 1/3 of the file size; ~3 significant digits, which is plenty for
                 fractions and band fields (Blender reads it as usual).

    The background of each grid defaults to (minimum - 1): strictly below the data,
    so ``copyFromArray`` keeps every voxel. A background equal to the minimum drops
    the uniform ambient voxels and Blender then shows the box edge.
    """
    if memory is not None:
        vdb_file = False
        npz = False
    elif vdb_file:
        import openvdb as vdb
    else:
        npz = True

    path = vdb_file_path(file_path)
    if memory is None:
        folder = os.path.dirname(os.path.abspath(path))
        os.makedirs(folder, exist_ok=True)

    vdb_grids, entries = [], []
    lo = np.full(3, np.inf)
    hi = np.full(3, -np.inf)
    for g in grids:
        a = g["data"]
        vector = a.ndim == 4 and a.shape[-1] == 3
        bg = 0.0 if vector else (float(a.min()) - 1.0 if g.get("background") is None else float(g["background"]))
        dx = g["cell_size"]
        if vdb_file:
            if vector:
                # Vec3 grid (e.g. a gradient): background (0, 0, 0), so only non-zero voxels are stored
                grid = vdb.Vec3SGrid((0.0, 0.0, 0.0))
            else:
                grid = vdb.FloatGrid(bg)
                grid.gridClass = vdb.GridClass.FOG_VOLUME
            grid.name = g["name"]
            m = np.diag([dx[0], dx[1], dx[2], 1.0])
            # Blender (Cycles and Eevee) draws voxel i over [i, i+1] in index space, not
            # centred on i as OpenVDB tools do. With the origin at the left edge, cell i
            # lands on [left_edge + i*dx, left_edge + (i+1)*dx], i.e. where the data and the
            # sidecar bounds say it is. Origin + dx/2 shifted every level by half of its own
            # cell, so neighbouring AMR levels were off by a quarter coarse cell.
            m[3, :3] = g["left_edge"]
            grid.transform = vdb.createLinearTransform(m)
            # pyopenvdb wants a tolerance of the grid's value type
            grid.copyFromArray(a, tolerance=(0.0, 0.0, 0.0) if vector else 0)
            grid.saveFloatAsHalf = bool(half_float)
            vdb_grids.append(grid)

        le = g["left_edge"]
        shape = a.shape[:3]
        re = le + dx * np.asarray(shape)
        lo, hi = np.minimum(lo, le), np.maximum(hi, re)
        mag = np.linalg.norm(a, axis=-1) if vector else a
        entry = {
            "name": g["name"], "field": g["field"], "log": g["log"],
            "range": [float(mag.min()), float(mag.max())], "background": bg,
            "left_edge": le.tolist(), "right_edge": re.tolist(),
            "cell_size": dx.tolist(), "dims": list(shape),
        }
        if vector:
            entry["type"] = "vec3"   # "range" is then the range of the vector length
        if g.get("units"):
            entry["units"] = g["units"]
        entries.append(entry)
    if vdb_file:
        vdb.write(path, grids=vdb_grids)
    if npz:
        np.savez_compressed(path[:-len(".vdb")] + ".npz", **{
            g["name"]: np.asarray(g["data"], np.float16 if half_float else np.float32) for g in grids})

    meta = {
        "astrovis_vdb": SCHEMA_VERSION,
        "vdb": os.path.basename(path),
        "written": [k for k, on in (("vdb", vdb_file), ("npz", npz)) if on],
        "object_name": object_name,
        "grids": entries,
        "bounds": {"left_edge": lo.tolist(), "right_edge": hi.tolist()},
        "scale": float(scale),
        "extra": extra or {},
    }
    if memory is not None:
        memory.setdefault("vdb_meta", {})[path] = meta
        memory.setdefault("vdb_arrays", {})[path] = {
            g["name"]: np.asarray(g["data"], np.float16 if half_float else np.float32) for g in grids
        }
        return sidecar_path(path)
    with open(sidecar_path(path), "w") as fh:
        json.dump(meta, fh, indent=2)
    return sidecar_path(path)


def read_vdb_metadata(vdb_path: str, required: bool = True) -> Optional[dict]:
    """
    Read ``<vdb_path>.json``. With ``required=True`` a missing sidecar is an error
    (every AstroCanvas export writes one); otherwise None is returned.
    """
    p = sidecar_path(vdb_path)
    if not os.path.exists(p):
        if required:
            raise FileNotFoundError(f"No metadata sidecar for {vdb_path} (expected {p}). "
                                    f"Re-export with AstroCanvas so the .vdb.json is written.")
        return None
    with open(p) as fh:
        meta = json.load(fh)
    if meta.get("astrovis_vdb") != SCHEMA_VERSION:
        logger.warning(f"  Warning: {p} has schema version {meta.get('astrovis_vdb')}, expected {SCHEMA_VERSION}.")
    return meta


def volume_files(vdb_path: str) -> List[str]:
    """
    Which of "vdb" and "npz" hold the current data of ``vdb_path``: the ones its sidecar says the
    last export wrote and that still exist. A file left by an earlier run in the other format is
    not listed, so nothing reads old data.
    """
    path = vdb_file_path(vdb_path)
    meta = read_vdb_metadata(path, required=False)
    if meta is None:
        return []
    files = {"vdb": path, "npz": path[:-len(".vdb")] + ".npz"}
    return [k for k in meta["written"] if os.path.exists(files[k])]


# ===========================================================================
# Grids -> VDB files
# ===========================================================================
#
# write_volume turns a volume (a GridBlock or an AMR FieldHierarchy) into VDB files, always
# through write_vdb, so every .vdb has its .vdb.json sidecar. Where the files go (``stream``
# is a path prefix such as Output/Star_Formation):
#
#     GridBlock                         <stream>/<name>_NNNN.vdb               (one stream)
#     FieldHierarchy, split="levels"    <stream>_level_<L>/..._level_<L>_NNNN.vdb   (one stream per level)
#     FieldHierarchy, split="single"    <stream>/<name>_NNNN.vdb, every block a grid in one file
#
# Each stream is a numbered file sequence that Blender plays on one object. With frame=None
# the file is <stream>.vdb instead.
#
# Space: data coordinates become world (Blender) coordinates with one rule, ``space``:
#
#     {"scale": s}               world = data * s                       (default s = 1)
#     {"center": true}           move the centre of the data box to the origin first
#     {"fit": L}                 scale so the longest side of the box is L (overrides scale)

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


def _block_entries(block, names, s, shift, log10, background, grid_name=None, units=None, floors=None):
    le = np.asarray(block.left_edge, dtype=np.float64)
    re = np.asarray(block.right_edge, dtype=np.float64)
    entries = []
    for name in names:
        a = block.fields[name]
        vector = np.ndim(a) == 4 and np.shape(a)[-1] == 3
        a = np.asarray(a, dtype=np.float32) if vector else prepare_values(a, log=log_of(log10, name), floor=(floors or {}).get(name))
        cell = (re - le) / np.asarray(a.shape[:3]) * s
        entry = make_grid_entry(grid_name or name, a, (le + shift) * s, cell, field=name,
                                log=False if vector else log_of(log10, name),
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
    log: Union[bool, Dict[str, bool]] = False,
    space: Optional[dict] = None,
    split: Optional[str] = None,
    half_float: bool = False,
    npz: bool = False,
    vdb_file: bool = True,
    object_name: Optional[str] = None,
    extra: Optional[dict] = None,
    background: Optional[Union[float, Dict[str, float]]] = None,
    units: Optional[Dict[str, str]] = None,
    core_field: Optional[str] = None,
    memory: Optional[dict] = None,
) -> List[str]:
    """
    Write a GridBlock or a FieldHierarchy to VDB files (see the module docstring for the
    file layout and the ``space`` rule). Returns the sidecar paths.

    fields  : field name(s) to write, each becomes a grid of that name (default: all fields)
    log     : store log10 of the values, for every field or field by field as {field: true/false}
              (recorded per grid in the sidecar). Zero, negative and NaN
              cells get the smallest positive value of the field in this frame, in any units
    split   : FieldHierarchy only. "levels" (one stream per level, the default for a hierarchy
              loaded with layout="levels") or "single" (every block a grid in one file)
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
        info.update(base_extra)
        entries = _block_entries(data, names, s, shift, log, background, units=units,
                                 floors=_log_floors([data], names) if log else None)
        path = stream_file_path(stream, frame)
        logger.debug(f"  {path}: grids {names}, cell {entries[0]['cell_size'][0]:.4g}")
        return [write_vdb(path, entries, object_name=name, scale=s, extra=info, half_float=half_float, npz=npz, vdb_file=vdb_file, memory=memory)]

    # ---- AMR hierarchy
    hierarchy = data
    if split is None:
        split = "levels" if getattr(hierarchy, "layout", "blocks") == "levels" else "single"
    if split not in ("levels", "single"):
        raise ValueError(f"split must be levels or single, not {split!r}")
    level_ids = sorted(hierarchy.levels)
    all_names = sorted({f for lvl in hierarchy.levels.values() for b in lvl.blocks for f in b.fields})
    names = [fields] if isinstance(fields, str) else list(fields or all_names)

    floors = _log_floors([b for lvl in hierarchy.levels.values() for b in lvl.blocks], names) if log else None

    if split == "single":
        entries = []
        for level_id in level_ids:
            for block in hierarchy.levels[level_id].blocks:
                for f in names:
                    if f not in block.fields:
                        logger.warning(f"Block {block.block_id} has no field '{f}'; skipped.")
                        continue
                    gname = f"{name}_l{level_id}_b{block.block_id}" + ("" if len(names) == 1 else f"_{f}")
                    entries += _block_entries(block, [f], s, shift, log, background, grid_name=gname, units=units,
                                              floors=floors)
        info = {"layout": "hierarchy_single_file"}
        info.update(base_extra)
        return [write_vdb(stream_file_path(stream, frame), entries, object_name=name, scale=s, extra=info,
                          half_float=half_float, npz=npz, vdb_file=vdb_file, memory=memory)]

    # split "levels": one stream per level; each sidecar knows the next finer box and the core
    from ..calculate.field_ops import find_core
    to_world = lambda p: ((np.asarray(p, dtype=np.float64) + shift) * s).tolist()
    core = None
    finest = hierarchy.levels[level_ids[-1]].blocks[0]
    cf = core_field or names[0]
    if cf in finest.fields:
        c = find_core(finest.fields[cf], finest.left_edge, hierarchy.levels[level_ids[-1]].cell_size)
        core = {"peak": to_world(c["peak"]), "position": to_world(c["position"]),
                "max": c["max"], "level": int(level_ids[-1])}

    paths = []
    for k, level_id in enumerate(level_ids):
        for block in hierarchy.levels[level_id].blocks:
            present = [f for f in names if f in block.fields]
            if not present:
                logger.warning(f"Block {block.block_id} has none of the fields {names}; skipped.")
                continue
            child = None
            if k + 1 < len(level_ids):
                cb = hierarchy.levels[level_ids[k + 1]].blocks[0]
                child = {"left_edge": to_world(cb.left_edge), "right_edge": to_world(cb.right_edge)}
            info = {"layout": "amr_level", "level": int(level_id), "coarsest": k == 0,
                    "child_bounds": child, "core": core, "block_id": int(block.block_id)}
            info.update(base_extra)
            entries = _block_entries(block, present, s, shift, log, background, units=units, floors=floors)
            paths.append(write_vdb(stream_file_path(f"{stream}_level_{level_id}", frame), entries, object_name=name,
                                   scale=s, extra=info, half_float=half_float, npz=npz, vdb_file=vdb_file, memory=memory))
    logger.debug(f"  wrote {len(paths)} VDB files for {name} (split={split})")
    return paths


def read_volume_arrays(vdb_path: str, names: Optional[List[str]] = None) -> Dict[str, np.ndarray]:
    """
    {grid name: dense float32 array, indexed [x, y, z]} of a ``.vdb`` written by ``write_vdb``
    (its sidecar gives each grid's dims and background). Reads the ``.vdb`` with openvdb; where
    openvdb is not installed or the last export wrote no ``.vdb``, reads ``<name>.npz`` next to it
    (written by a viewer-only run, or with ``"npz": true`` on the volume object). Vector grids are skipped.
    """
    meta = read_vdb_metadata(vdb_path)
    want = [g for g in meta["grids"] if g.get("type") != "vec3" and (names is None or g["name"] in names)]
    npz_path = vdb_file_path(vdb_path)[:-len(".vdb")] + ".npz"
    try:
        import openvdb as vdb
    except ImportError:
        vdb = None
    files = volume_files(vdb_path)
    if not files:
        raise FileNotFoundError(f"The data of {vdb_path} (.vdb or .npz) is missing: run the pipeline again.")
    if vdb is None or "vdb" not in files:
        if "npz" not in files:
            raise ImportError(f"Reading {vdb_path} needs openvdb (conda install -c conda-forge openvdb), or an .npz "
                              f"copy: run the pipeline again with \"npz\": true on the volume object.")
        with np.load(npz_path) as z:
            return {g["name"]: z[g["name"]].astype(np.float32) for g in want}
    out = {}
    for g in want:
        a = np.full(g["dims"], g["background"], np.float32)
        vdb.read(vdb_file_path(vdb_path), g["name"]).copyToArray(a, ijk=(0, 0, 0))
        out[g["name"]] = a
    return out
