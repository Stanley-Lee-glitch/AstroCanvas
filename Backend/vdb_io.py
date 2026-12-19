"""
One way to write VDB files, with a JSON metadata sidecar for every file.

Every exporter in AstroCanvas (volume_export.write_volume and the plugins that use it)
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
) -> str:
    """
    Write ``grids`` (entries from ``make_grid_entry``) into one VDB plus its JSON
    sidecar. Returns the sidecar path.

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
