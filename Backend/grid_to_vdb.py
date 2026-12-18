import json
import os
from typing import List, Optional

import numpy as np
from .volume_data import FieldHierarchy, GridLevel, GridBlock
from .vdb_io import make_grid_entry, prepare_values, write_vdb, vdb_file_path
from .field_ops import band_fields, band_grid_name, band_gradient_fields, band_gradient_name, band_crossings


def grid_to_vdb(
    grid_data: GridBlock,
    field: str = "density",
    scale: float = 1.0,
    file_path: str = None,
    log: bool = True,
    verbose: bool = True,
    fields: Optional[List[str]] = None,
    normalize: bool = False,
    object_name: Optional[str] = None,
    extra: Optional[dict] = None,
    background: Optional[float] = None,
    half_float: bool = False,
) -> str:
    """
    Converts a GridBlock to one VDB file (one grid per field) plus its JSON
    metadata sidecar ``<file>.vdb.json`` (see vdb_io.py). Returns the sidecar path.

    field / fields : field to export, or a list of fields (each becomes a grid of that name)
    scale          : world units per data unit (ignored when normalize=True)
    normalize      : centre the box on the origin and scale its longest side to 1
    file_path      : output path, with or without ".vdb" (default Block_<id>.vdb)
    extra          : exporter-specific metadata stored in the sidecar's "extra"
    background     : VDB background value (default: just below each grid's minimum)
    half_float     : store 16-bit floats (smaller file, see vdb_io.write_vdb)
    """
    names = list(fields) if fields else [field]
    le = np.asarray(grid_data.left_edge, dtype=np.float64)
    re = np.asarray(grid_data.right_edge, dtype=np.float64)
    if normalize:
        s = 1.0 / float((re - le).max())
        shift = -(le + re) / 2.0
    else:
        s, shift = float(scale), np.zeros(3)

    entries = []
    for name in names:
        a = prepare_values(grid_data.fields[name], log=log)
        cell = (re - le) / np.asarray(a.shape[:3]) * s
        entries.append(make_grid_entry(name, a, (le + shift) * s, cell, field=name, log=log,
                                       background=background))
        if verbose:
            print(f"Block {grid_data.block_id}: {name} dx={cell[0]:.4g}, left_edge={(le + shift) * s}")

    path = vdb_file_path(file_path if file_path is not None else f"Block_{grid_data.block_id}")
    info = {"normalized": bool(normalize), "block_id": int(grid_data.block_id)}
    info.update(extra or {})
    return write_vdb(path, entries, object_name=object_name, scale=s, extra=info, half_float=half_float)


## One vdb with all grids for each frame
def hierarchy_to_vdb(
    hierarchy: FieldHierarchy,
    field: str = 'density',
    file_name_prefix: str = "volume",
    scale: float = 1.0,
    log: bool = True,
    file_path: str = None,
):
    """
    Converts a FieldHierarchy to a single VDB file containing all grids for the specified
    field (one grid per block, named <object>_l<level>_b<block>), plus its JSON sidecar.
    Note: Only can run in CYCLE mode. `file_path` (with or without .vdb) overrides
    `file_name_prefix`. Returns the sidecar path.
    """
    grid_name_base = hierarchy.object_name if hierarchy.object_name is not None else field
    entries = []
    for level_id, level in hierarchy.levels.items():
        for block_data in level.blocks:
            if field not in block_data.fields.keys():
                print(f"Warning: Block {block_data.block_id} does not have field '{field}'. Skipping.")
                continue
            a = prepare_values(block_data.fields[field], log=log)
            le = np.asarray(block_data.left_edge, dtype=np.float64)
            re = np.asarray(block_data.right_edge, dtype=np.float64)
            cell = (re - le) / np.asarray(a.shape[:3]) * scale
            entries.append(make_grid_entry(f'{grid_name_base}_l{level_id}_b{block_data.block_id}', a,
                                           le * scale, cell, field=field, log=log))

    path = vdb_file_path(file_path if file_path is not None else file_name_prefix)
    return write_vdb(path, entries, object_name=hierarchy.object_name, scale=scale,
                     extra={"layout": "hierarchy_single_file"})


def stream_file_path(stream: str, frame: Optional[int] = None) -> str:
    """
    ``Output/Cloud_level_2`` -> ``Output/Cloud_level_2/Cloud_level_2_0005.vdb`` for frame 5
    (the numbered file sequence Blender reads), or ``Output/Cloud_level_2.vdb`` for frame=None.
    """
    if frame is None:
        return vdb_file_path(stream)
    name = os.path.basename(stream.rstrip(os.sep))
    return os.path.join(stream, f"{name}_{int(frame):04d}.vdb")


## Multiple VDBs for each frame
def hierarchy_to_multiple_vdbs(
    hierarchy: FieldHierarchy,
    field: str = 'density',
    file_name_prefix: str = None,
    scale: float = 1.0,
    log: bool = True,
    verbose: bool = False,
    frame: Optional[int] = None,
) -> List[str]:
    """
    Converts a FieldHierarchy to multiple VDB files, each with its JSON sidecar.

    layout "blocks": one file per block, stream name ``<prefix>_l<level>_b<block>``.
    layout "levels": one file per AMR level, stream name ``<prefix>_level_<L>``.

    frame=None : each file is ``<stream>.vdb``.
    frame=N    : each file is ``<stream>/<stream>_NNNN.vdb``, one folder per stream, so
                 every level is a numbered file sequence that Blender plays on one
                 object (setup_volume_animation). Pass the prefix with its folder, e.g.
                 ``Output/Star_Formation``. Each sidecar's
    ``extra`` then holds what Blender needs to blend the levels without seams:
    ``level``, ``coarsest``, ``child_bounds`` (box of the next finer level, or None)
    and ``core`` (densest gas, see field_ops.find_core), all in world units.

    Returns the sidecar paths.
    """
    from .field_ops import find_core

    if file_name_prefix is None:
        file_name_prefix = f"{hierarchy.object_name}_{field}" if hierarchy.object_name else field
    by_level = getattr(hierarchy, "layout", "blocks") == "levels"

    print(f"\n{'='*50}")
    print(f"Exporting hierarchy to multiple VDB files with prefix '{file_name_prefix}'"
          f" ({'one per level' if by_level else 'one per block'})")
    print(f"Scale: {scale}")
    if log:
        print("Applying log scale to the data.")

    level_ids = sorted(hierarchy.levels)
    core = None
    if by_level:
        finest = hierarchy.levels[level_ids[-1]].blocks[0]
        if field in finest.fields:
            c = find_core(finest.fields[field], finest.left_edge, hierarchy.levels[level_ids[-1]].cell_size)
            core = {"peak": [v * scale for v in c["peak"]], "position": [v * scale for v in c["position"]],
                    "max": c["max"], "level": int(level_ids[-1])}

    paths = []
    global_min, global_max = float('inf'), float('-inf')
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for k, level_id in enumerate(level_ids):
        level = hierarchy.levels[level_id]
        for block_data in level.blocks:
            if field not in block_data.fields.keys():
                print(f"Warning: Block {block_data.block_id} does not have field '{field}'. Skipping.")
                continue
            le = np.asarray(block_data.left_edge, dtype=np.float64) * scale
            re = np.asarray(block_data.right_edge, dtype=np.float64) * scale
            lo, hi = np.minimum(lo, le), np.maximum(hi, re)
            if by_level:
                child = None
                if k + 1 < len(level_ids):
                    cb = hierarchy.levels[level_ids[k + 1]].blocks[0]
                    child = {"left_edge": (np.asarray(cb.left_edge, dtype=np.float64) * scale).tolist(),
                             "right_edge": (np.asarray(cb.right_edge, dtype=np.float64) * scale).tolist()}
                stream = f"{file_name_prefix}_level_{level_id}"
                extra = {"layout": "amr_level", "level": int(level_id), "coarsest": k == 0,
                         "child_bounds": child, "core": core}
            else:
                stream = f"{file_name_prefix}_l{level_id}_b{block_data.block_id}"
                extra = {"layout": "hierarchy_block", "level": int(level_id)}
            file_name = stream_file_path(stream, frame)
            path = grid_to_vdb(block_data, field=field, scale=scale, file_path=file_name, log=log,
                               verbose=verbose, object_name=hierarchy.object_name, extra=extra)
            paths.append(path)
            with open(path) as fh:
                rng = json.load(fh)["grids"][0]["range"]
            global_min, global_max = min(global_min, rng[0]), max(global_max, rng[1])

    print(f"Field range: Min: {global_min:.4f}, Max: {global_max:.4f}")
    print(f"Global left edge: {lo}, Global right edge: {hi}")
    print(f"Finished exporting {len(paths)} VDB files.")
    print(f"{'='*50}\n")
    return paths


def grid_to_band_vdb(
    grid_data: GridBlock,
    layers: List[dict],
    file_path: str,
    normalize: bool = True,
    smooth_sigma: float = 0.8,
    ridge_kwargs: Optional[dict] = None,
    object_name: Optional[str] = None,
    half_float: bool = False,
    gradients: bool = True,
) -> str:
    """
    Write the fields for glass-like shell rendering ("bands") to one VDB. The
    layers are stored in the sidecar (``extra["layers"]``), so the Blender side
    (``Blender_Effect/glass_bands.py``) reads them from the imported object.

    Each layer lights one thin shell of one field:
        field      : grid field name, e.g. "NII_fraction"
        mode       : "contour" (shell where field == level) or
                     "ridge"   (shell at level x height of the nearest ridge)
        level      : contour value, or fraction of the local ridge peak
        width      : shell thickness (Gaussian width)
        color, gain, fade_faces : used only when compositing in Blender

    normalize    : scale the box to [-0.5, 0.5] so cameras and fades do not depend on units
    smooth_sigma : light Gaussian smoothing (voxels) before banding
    ridge_kwargs : passed to field_ops.ridge_relative_field (sigma, lambda_pct,
                   min_cluster_size, max_distance)
    half_float   : store 16-bit floats (about 1/3 of the file size, same render)
    gradients    : also write each band field's gradient near its shell (Vec3 grid
                   ``<grid>_grad``, see field_ops.band_gradient_fields). Blender uses it
                   to show the glass look live in the viewport
                   (glass_bands.create_live_glass_material), and stores each layer's
                   ``crossings`` (field_ops.band_crossings) in the sidecar.
    Returns the sidecar path.
    """
    arrays = band_fields(grid_data.fields, layers, smooth_sigma=smooth_sigma, ridge_kwargs=ridge_kwargs)
    layers_out = [dict(layer, grid=band_grid_name(layer)) for layer in layers]
    if gradients:
        le = np.asarray(grid_data.left_edge, dtype=np.float64)
        re = np.asarray(grid_data.right_edge, dtype=np.float64)
        cell = float(((re - le) / np.asarray(next(iter(arrays.values())).shape)).max())
        if normalize:
            cell /= float((re - le).max())
        grads = band_gradient_fields(arrays, layers, cell)
        cross = band_crossings(arrays, grads, layers, cell)
        arrays.update(grads)
        layers_out = [dict(layer, gradient=band_gradient_name(layer), crossings=cross[layer["grid"]])
                      for layer in layers_out]
    bands = GridBlock(block_id=grid_data.block_id, left_edge=grid_data.left_edge,
                      right_edge=grid_data.right_edge, dims=grid_data.dims, fields=arrays)
    # background 0: band fields are 0 (fraction) or exactly 0 (ridge) far from any shell
    path = grid_to_vdb(bands, fields=list(arrays), file_path=file_path, log=False, normalize=normalize,
                       verbose=False, object_name=object_name, background=0.0, half_float=half_float,
                       extra={"layout": "glass_bands", "layers": layers_out})
    print(f"  Wrote {vdb_file_path(file_path)} with grids {list(arrays)}")
    return path


def add_band_gradients(vdb_path: str, half_float: bool = True, smooth_sigma: float = 0.7,
                       cutoff: float = 3.0) -> str:
    """
    Add the gradient grids (see ``grid_to_band_vdb(gradients=True)``) to a band VDB
    written without them, in place, so older exports can be shown live in Blender
    without running the whole export again. Returns the sidecar path.
    """
    import openvdb as vdb
    from .vdb_io import read_vdb_metadata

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
    for name, a in grads.items():
        entries.append(make_grid_entry(name, a, ref["left_edge"], ref["cell_size"], field=name))
    cross = band_crossings(arrays, grads, layers, float(max(ref["cell_size"])))
    extra["layers"] = [dict(layer, gradient=band_gradient_name(layer), crossings=cross[band_grid_name(layer)])
                       for layer in layers]
    path = write_vdb(vdb_path, entries, object_name=meta.get("object_name"), scale=meta.get("scale", 1.0),
                     extra=extra, half_float=half_float)
    print(f"  Added gradient grids {list(grads)} to {vdb_path}")
    return path
