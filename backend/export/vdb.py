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
from typing import Dict, List, Optional, Sequence

import numpy as np

import logging
logger = logging.getLogger("astrocanvas")

SCHEMA_VERSION = 1


def sidecar_path(vdb_path: str) -> str:
    """``run_0060.vdb`` -> ``run_0060.vdb.json``"""
    return vdb_path + ".json"


def vdb_file_path(file_path: str) -> str:
    """Accept a path with or without the ``.vdb`` extension."""
    return file_path if file_path.lower().endswith(".vdb") else f"{file_path}.vdb"


def prepare_values(values, log: bool = False, floor: float = 1e-10) -> np.ndarray:
    """float32 array, optionally log10 with a floor (avoids -inf)."""
    a = np.asarray(values, dtype=np.float64)
    if log:
        a = np.log10(np.clip(a, floor, None))
    return np.nan_to_num(a).astype(np.float32)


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
) -> str:
    """
    Write ``grids`` (entries from ``make_grid_entry``) into one VDB plus its JSON
    sidecar. Returns the sidecar path.

    npz : also write the same arrays as ``<name>.npz`` next to the ``.vdb``, so tools
          without openvdb (the web viewer builder) can read them (read_volume_arrays).

    half_float : store the values as 16-bit floats (OpenVDB saveFloatAsHalf). About
                 1/3 of the file size; ~3 significant digits, which is plenty for
                 fractions and band fields (Blender reads it as usual).

    The background of each grid defaults to (minimum - 1): strictly below the data,
    so ``copyFromArray`` keeps every voxel. A background equal to the minimum drops
    the uniform ambient voxels and Blender then shows the box edge.
    """
    import openvdb as vdb

    path = vdb_file_path(file_path)
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)

    vdb_grids, entries = [], []
    lo = np.full(3, np.inf)
    hi = np.full(3, -np.inf)
    for g in grids:
        a = g["data"]
        vector = a.ndim == 4 and a.shape[-1] == 3
        if vector:
            # Vec3 grid (e.g. a gradient): background (0, 0, 0), so only non-zero voxels are stored
            bg = 0.0
            grid = vdb.Vec3SGrid((0.0, 0.0, 0.0))
        else:
            bg = float(a.min()) - 1.0 if g.get("background") is None else float(g["background"])
            grid = vdb.FloatGrid(bg)
            grid.gridClass = vdb.GridClass.FOG_VOLUME
        grid.name = g["name"]
        dx = g["cell_size"]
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
    vdb.write(path, grids=vdb_grids)
    if npz:
        np.savez_compressed(path[:-len(".vdb")] + ".npz", **{
            g["name"]: np.asarray(g["data"], np.float16 if half_float else np.float32) for g in grids})

    meta = {
        "astrovis_vdb": SCHEMA_VERSION,
        "vdb": os.path.basename(path),
        "object_name": object_name,
        "grids": entries,
        "bounds": {"left_edge": lo.tolist(), "right_edge": hi.tolist()},
        "scale": float(scale),
        "extra": extra or {},
    }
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


# ------------------------------------------------------------------
# Sequence manifest: one sequence.json per export folder
# ------------------------------------------------------------------
MANIFEST_NAME = "sequence.json"
MANIFEST_VERSION = 2
SUPPORTED_MANIFEST_VERSIONS = (1, 2)


def manifest_path(folder: str) -> str:
    """``Output`` -> ``Output/sequence.json``"""
    return os.path.join(folder, MANIFEST_NAME)


def write_sequence_manifest(folder: str, manifest: dict) -> str:
    """Write ``folder/sequence.json`` atomically (readers never see half a file)."""
    os.makedirs(folder, exist_ok=True)
    path = manifest_path(folder)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(manifest, fh, indent=2)
    os.replace(tmp, path)
    return path


def read_sequence_manifest(folder: str, required: bool = False) -> Optional[dict]:
    """
    Read ``folder/sequence.json`` (or the file itself if a .json path is given).
    Returns None when there is none and required=False.

    Schema (version 2; version 1 files are still read):
      astrovis_sequence : 2
      complete          : False while the export is still running
      object_name       : name of the run (pipeline "name")
      layers            : [{name, type, kind}] one per pipeline layer (kind: volume, surface, points)
      field_ranges      : {layer: {grid: [min, max]}} over all frames, as written (log10 if logged)
      field, field_range: the same, when the run wrote exactly one grid
      snapshot_step     : spacing of the snapshot numbers
      frames  : [{frame, snapshot_number, source, time, interpolated,
                  files: [paths relative to folder],
                  facts: {layer: {ranges, core, vertices, count, ...}}}]   per-frame values
      streams : {name: {dir, format, frames}}: each stream is one numbered file sequence
                ``<dir>/<name>_NNNN.vdb`` (or .h5) that Blender plays on one object
      missing_snapshot_numbers, failed_frames, unfilled_frames, irregular_gaps
      context : values computed once for the run by setup plugins
      versions: {astrocanvas, astrocanvas_commit, python, numpy, yt, openvdb, ...}
      export  : {function, arguments (the whole pipeline), astrovis_commit, written}
    """
    path = folder if folder.lower().endswith(".json") else manifest_path(folder)
    if not os.path.exists(path):
        if required:
            raise FileNotFoundError(f"No {MANIFEST_NAME} in {folder}; export it again with AstroCanvas.")
        return None
    with open(path) as fh:
        meta = json.load(fh)
    if meta.get("astrovis_sequence") not in SUPPORTED_MANIFEST_VERSIONS:
        logger.warning(f"  Warning: {path} has manifest version {meta.get('astrovis_sequence')}, expected {MANIFEST_VERSION}.")
    return meta


def auto_emission_bands(distributions, count: int = 10) -> dict:
    """
    Automatic emission bands from the value distributions of a sequence (extra.distribution of
    its sidecars): ``count`` levels evenly spaced over 10%..90% of [lo, hi], where lo is the
    lowest 1st percentile and hi the highest maximum over all frames (so the dense core that
    forms late, in a tiny volume, still gets bands). width = 0.12 x the level spacing (0.09 dex
    for levels 0.75 dex apart), cmap_range = levels -/+ 0.3, amplitude base 0.003, slope 0.55.
    """
    lo = min(d["percentiles"]["1"] for d in distributions)
    hi = max(d["max"] for d in distributions)
    if not hi > lo:
        hi = lo + 1.0
    levels = [round(lo + (hi - lo) * (0.1 + 0.8 * i / max(count - 1, 1)), 3) for i in range(count)]
    step = (levels[-1] - levels[0]) / max(count - 1, 1) or 1.0
    return {"levels": levels, "width": round(0.12 * step, 4), "cmap": "turbo",
            "cmap_range": [round(levels[0] - 0.3, 3), round(levels[-1] + 0.3, 3)],
            "amplitude": {"base": 0.003, "slope": 0.55}}


def read_emission_bands(folder: str, obj: Optional[str] = None, override: Optional[dict] = None) -> dict:
    """
    The emission bands Blender and the web viewer draw on a volume export, from its folder's
    sidecars. Each key comes from, first to last: ``override`` (blender.json material /
    view.json bands), the object's "emission_bands" in pipeline.json (extra.emission_bands),
    then the automatic rule (auto_emission_bands) over every frame's extra.distribution.
    ``obj`` picks one export object by name (default: the first volume). The result also has
    "auto": the keys that were computed automatically.
    """
    manifest = read_sequence_manifest(folder, required=True)
    base = os.path.dirname(folder) if folder.lower().endswith(".json") else folder
    declared, dists = None, []
    for rec in manifest.get("frames", []):
        for f in rec.get("files", []):
            if not f.endswith(".vdb") or (obj is not None and not os.path.basename(f).startswith(obj)):
                continue
            extra = (read_vdb_metadata(os.path.join(base, f), required=False) or {}).get("extra") or {}
            if extra.get("layout") == "glass_bands":
                continue
            obj = obj or os.path.basename(os.path.dirname(f)).split("_level_")[0] or None
            if declared is None:
                declared = extra.get("emission_bands") or {}
            if extra.get("distribution"):
                dists.append(extra["distribution"])
    given = dict(declared or {})
    for k, v in (override or {}).items():
        if k == "amplitude":
            given["amplitude"] = dict(given.get("amplitude", {}), **v)
        elif not k.startswith("_"):
            given[k] = v
    auto_keys = [k for k in ("levels", "width", "cmap", "cmap_range", "amplitude") if k not in given]
    if auto_keys and not dists:
        raise KeyError(f"No value distribution in the sidecars of {folder} to set {auto_keys} automatically; "
                       f"export again with this AstroCanvas, or give them in emission_bands.")
    auto = auto_emission_bands(dists, int(given.get("count", 10))) if dists else {}
    out = {k: given.get(k, auto.get(k)) for k in ("levels", "width", "cmap")}
    out["amplitude"] = dict(auto.get("amplitude", {"base": 0.003, "slope": 0.55}), **given.get("amplitude", {}))
    out["levels"] = [float(x) for x in out["levels"]]
    out["cmap_range"] = given.get("cmap_range") or [min(out["levels"]) - 0.3, max(out["levels"]) + 0.3]
    out["auto"] = auto_keys
    if dists:
        out["data_range"] = [min(d["min"] for d in dists), max(d["max"] for d in dists)]
    return out


# ===========================================================================
# Grids -> VDB files
# ===========================================================================

"""
One way to turn a volume (a GridBlock or an AMR FieldHierarchy) into VDB files.

``write_volume`` replaces the old grid_to_vdb, hierarchy_to_vdb, hierarchy_to_multiple_vdbs
and grid_to_band_vdb. It always writes through ``write_vdb``, so every ``.vdb`` has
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
    from ..calculate.field_ops import band_fields, band_grid_name, band_gradient_fields, band_gradient_name, band_crossings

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
    npz: bool = False,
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
        return [write_vdb(path, entries, object_name=name, scale=s, extra=info, half_float=half_float, npz=npz)]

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
                          half_float=half_float, npz=npz)]

    core = None
    if split == "levels":
        from ..calculate.field_ops import find_core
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
                                   extra=info, half_float=half_float, npz=npz))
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
    from ..calculate.field_ops import band_gradient_fields, band_gradient_name, band_crossings, band_grid_name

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


def read_volume_arrays(vdb_path: str, names: Optional[List[str]] = None) -> Dict[str, np.ndarray]:
    """
    {grid name: dense float32 array, indexed [x, y, z]} of a ``.vdb`` written by ``write_vdb``
    (its sidecar gives each grid's dims and background). Reads the ``.vdb`` with openvdb; where
    openvdb is not installed, reads ``<name>.npz`` next to it instead (written with npz=True,
    i.e. ``"npz": true`` on the volume object in pipeline.json). Vector grids are skipped.
    """
    meta = read_vdb_metadata(vdb_path)
    want = [g for g in meta["grids"] if g.get("type") != "vec3" and (names is None or g["name"] in names)]
    npz_path = vdb_file_path(vdb_path)[:-len(".vdb")] + ".npz"
    try:
        import openvdb as vdb
    except ImportError:
        vdb = None
    if vdb is None or not os.path.exists(vdb_file_path(vdb_path)):
        if not os.path.exists(npz_path):
            raise ImportError(f"Reading {vdb_path} needs openvdb (conda install -c conda-forge openvdb), or an .npz "
                              f"copy: add \"npz\": true to the volume object in pipeline.json and run it again.")
        with np.load(npz_path) as z:
            return {g["name"]: z[g["name"]].astype(np.float32) for g in want}
    out = {}
    for g in want:
        a = np.full(g["dims"], g["background"], np.float32)
        vdb.read(vdb_file_path(vdb_path), g["name"]).copyToArray(a, ijk=(0, 0, 0))
        out[g["name"]] = a
    return out
