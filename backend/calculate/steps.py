"""
The calculation steps pipeline.json names under "calculation": [{"op": ...}] (see backend/pipeline.py).

    deposit       particle field(s) -> fields of a named grid (data.grids[grid])
    ridges        <f>_ridge (f / height of the nearest ridge) and optionally <f>_ridge_surface
    bands         glass-shell band fields (and their gradients) of a grid
    isosurface    a triangle mesh where a grid field == threshold -> data.surfaces[as]
    field_lines   magnetic field lines (tracked over time)       -> data.lines[as]

Every step makes arrays and stores them on the data; export objects (backend/export/objects.py)
only write them. Steps tied to one simulation code or material are plugins (backend/plugin/).
"""

import logging

import numpy as np

from ..pipeline import register

logger = logging.getLogger("astrocanvas")


# ==================================================================
# Helpers shared by the steps (and the export objects)
# ==================================================================

def is_particles(data):
    return hasattr(data, "smoothing_lengths")


def from_context(value, context):
    """"context:key" -> context[key] (a value a "once" step returned); anything else as it is."""
    if isinstance(value, str) and value.startswith("context:"):
        return (context or {})[value.split(":", 1)[1]]
    return value


def box_from_context(box, context):
    """A "box" option with a "context:key" centre replaced by the value a "once" step returned."""
    if not box:
        return box
    return dict(box, center=from_context(box.get("center", [0.0, 0.0, 0.0]), context))


def named_grid(data, name):
    """A grid made by "deposit" (or "bands")."""
    grids = getattr(data, "grids", {}) or {}
    if name not in grids:
        raise KeyError(f"No grid {name!r}; grids made by \"deposit\": {sorted(grids)}.")
    return grids[name]


def grid_or_data(data, name, what):
    """The named grid, or the loaded grids themselves (volume loader) when ``name`` is None."""
    if name:
        return named_grid(data, name)
    if is_particles(data):
        raise ValueError(f"{what} of particle data needs \"grid\": put the particles on a grid "
                         f"with a \"deposit\" step first.")
    return data


def _as_list(v):
    return v if isinstance(v, list) else [v]


# ==================================================================
# deposit
# ==================================================================

def deposit(data, options, context):
    """
    Particle field(s) -> fields of the named grid ``data.grids[grid]``, which export objects then
    write ({"type": "volume", "grid": ...}). The first deposit into a grid sets its box and res;
    later ones add fields on the same cells.
    """
    from scipy.ndimage import gaussian_filter
    from .sph_to_grid import sph_to_grid
    from .field_ops import crop_particles
    if not is_particles(data):
        raise ValueError("deposit needs the particles loader.")
    grids = getattr(data, "grids", None)
    if grids is None:
        grids = data.grids = {}
    fields = _as_list(options["field"])
    names = _as_list(options["as"] or fields)
    if len(names) != len(fields):
        raise ValueError(f"deposit: \"as\" needs one name per field ({fields}).")
    old = grids.get(options["grid"])
    box, res = (old.box, old.res) if old is not None else (box_from_context(options["box"], context), options["res"])
    mask = data.fields[options["where"]] if options["where"] else None
    q = crop_particles(data, box, options["kernel_scale"], mask=mask)
    g = sph_to_grid(q, fields=fields, res=res, intensive=options["intensive"], center=False)
    scale = float(from_context(options["scale"], context))
    for f, n in zip(fields, names):
        a = g.fields[f] * scale if scale != 1.0 else g.fields[f]
        if options["blur"]:
            a = gaussian_filter(a, options["blur"])
        g.fields[n] = a
    if old is None:
        g.fields = {n: g.fields[n] for n in names}
        g.box, g.res = box, res
        grids[options["grid"]] = g
    else:
        old.fields.update({n: g.fields[n] for n in names})
    return data


deposit.options = {
    "grid": "grid",          # name of the grid; later steps and export objects use it with "grid"
    "field": "density",      # particle field (or list) to deposit
    "as": None,              # name(s) on the grid (default: the particle field names)
    "intensive": True,       # kernel-weighted average (True) or per-volume deposit of an extensive field
    "res": 256,              # cells per side (first deposit into the grid)
    "box": None,             # {"center": [x, y, z] or "context:key", "size": L} (first deposit; default: all particles)
    "kernel_scale": 1.0,     # widen every kernel by this factor
    "where": None,           # only particles where this (boolean) particle field is true
    "blur": 0.0,             # Gaussian blur, in cells
    "scale": 1.0,            # multiply the values (number or "context:key"), e.g. a unit factor
}
register("op", "deposit")(deposit)


# ==================================================================
# ridges and bands
# ==================================================================

def ridges(data, options, context):
    """
    Ridge detection on fields of a grid, shared by the "bands" and "isosurface" steps.
    For each field f it adds ``f_ridge``: f / height of the nearest ridge (0.9 = 90 % of the
    local peak; a "ridge" band uses it), and with ``surface`` also ``f_ridge_surface``, whose
    isosurface at 0 is the ridge surface ({"op": "isosurface", "field": "f_ridge_surface",
    "threshold": 0}).
    """
    from scipy.ndimage import gaussian_filter
    from .field_ops import ridge_relative_field, detect_ridges, poisson_chi
    g = named_grid(data, options["grid"])
    find = {k: options[k] for k in ("sigma", "lambda_pct", "min_cluster_size")}
    for f in _as_list(options["field"]):
        a = np.nan_to_num(np.asarray(g.fields[f], dtype=np.float64))
        if options["smooth"]:
            a = gaussian_filter(a, options["smooth"])
        floor = options["min_height"] * float(a.max()) if a.size else 0.0
        g.fields[f"{f}_ridge"] = ridge_relative_field(a, max_distance=options["max_distance"],
                                                      min_height=floor, **find).astype(np.float32)
        if options["surface"]:
            mask = detect_ridges(a, **find)["mask"]
            chi, iso = poisson_chi(mask, normal_k=options["normal_k"], grid_sigma=options["grid_sigma"],
                                   isovalue_pct=options["isovalue_pct"])
            g.fields[f"{f}_ridge_surface"] = chi - iso
    return data


ridges.options = {
    "grid": "grid",          # grid made by "deposit"
    "field": "density",      # field (or list) to find ridges in
    "smooth": 0.8,           # Gaussian smoothing (cells) first
    "sigma": 1.2,            # smoothing of the Hessian ridge finder
    "lambda_pct": 10,        # percentile of the Hessian eigenvalue that counts as a ridge (higher: more)
    "min_cluster_size": 250, # drop ridge pieces smaller than this (cells)
    "max_distance": 12.0,    # f_ridge is 0 further than this (cells) from any ridge
    "min_height": 1e-3,      # ignore ridges lower than this fraction of the field's maximum
    "surface": False,        # also make f_ridge_surface (isosurface at 0 = the ridge surface)
    "normal_k": 20, "grid_sigma": 1.5, "isovalue_pct": 50,   # surface: Poisson reconstruction
}
register("op", "ridges")(ridges)


def bands(data, options, context):
    """
    Glass-shell band fields of a grid: each band lights one thin shell of one field
    ("contour": where the field == level; "ridge": where f_ridge from a "ridges" step ==
    level, i.e. at that fraction of the nearest ridge's height). The grid ``as`` (default:
    the same grid, whose fields are replaced) then holds one field per band (and its
    gradient), and remembers the band list, which the volume object writes into the
    sidecar for Blender.
    """
    import copy
    from scipy.ndimage import gaussian_filter
    from ..export.vdb import space_transform, data_bounds
    from .field_ops import band_grid_name, band_gradient_fields, band_gradient_name, band_crossings
    g = named_grid(data, options["grid"])
    lo, hi = data_bounds(g)
    s, _ = space_transform(lo, hi, context.get("space") or {})
    first = next(iter(g.fields.values()))
    cell = float(((hi - lo) / np.asarray(np.shape(first)[:3])).max()) * s   # world units, as written
    arrays = {}
    for b in options["bands"]:
        name = band_grid_name(b)
        if name in arrays:
            continue
        if b.get("mode", "contour") == "ridge":
            if name not in g.fields:
                raise KeyError(f"bands: a \"ridge\" band of {b['field']!r} needs {name!r}; add "
                               f"{{\"op\": \"ridges\", \"field\": \"{b['field']}\"}} before \"bands\".")
            arrays[name] = np.asarray(g.fields[name], dtype=np.float32)
        elif b.get("mode", "contour") == "contour":
            a = np.nan_to_num(np.asarray(g.fields[b["field"]], dtype=np.float64))
            if options["smooth"]:
                a = gaussian_filter(a, options["smooth"])
            arrays[name] = a.astype(np.float32)
        else:
            raise ValueError(f"bands: mode {b.get('mode')!r}; use \"contour\" or \"ridge\".")
    layers = [dict(b, grid=band_grid_name(b)) for b in options["bands"]]
    if options["gradients"]:
        grads = band_gradient_fields(arrays, options["bands"], cell)
        cross = band_crossings(arrays, grads, options["bands"], cell)
        arrays.update(grads)
        layers = [dict(b, gradient=band_gradient_name(b), crossings=cross[b["grid"]]) for b in layers]
    out = copy.copy(g)
    out.fields, out.band_layers = arrays, layers
    data.grids[options["as"] or options["grid"]] = out
    return data


bands.options = {
    "grid": "grid",          # grid made by "deposit"
    "as": None,              # name of the band grid (default: replace the fields of "grid")
    "bands": [],             # [{"field", "mode": "contour" | "ridge", "level", "width"}]
    "smooth": 0.8,           # contour bands: Gaussian smoothing (cells) first
    "gradients": True,       # also write each band's gradient (Blender uses it to fade face-on parts)
}
register("op", "bands")(bands)


# ==================================================================
# isosurface
# ==================================================================

def _sample_attributes(surface, block, attributes):
    """Per-vertex values sampled from the block's fields ({name: field} or {name: {"field", "inward"}})."""
    from scipy.ndimage import map_coordinates
    le, re = np.asarray(block.left_edge, float), np.asarray(block.right_edge, float)
    first = next(iter(block.fields.values()))
    cell = (re - le) / np.asarray(np.shape(first)[:3])
    idx = (np.asarray(surface.vertices) - le) / cell - 0.5          # data -> voxel index
    attrs = dict(surface.attributes or {})
    for aname, spec in attributes.items():
        spec = {"field": spec} if isinstance(spec, str) else spec
        at = idx - float(spec.get("inward", 0.0)) * np.asarray(surface.normals)
        attrs[aname] = map_coordinates(block.fields[spec["field"]], at.T, order=1, mode="nearest").astype(np.float32)
    surface.attributes = attrs
    return surface


def isosurface(data, options, context):
    """
    Triangle mesh where a grid field == ``threshold`` (marching cubes), with outward normals
    (from high values to low) -> ``data.surfaces[as]``, for a "surface" export object. On AMR
    grids every level is meshed and faces that a finer level covers are dropped.
    """
    from ..export.vdb import data_bounds
    from .field_ops import grid_to_surface, merge_surfaces, drop_faces_inside
    src = grid_or_data(data, options["grid"], "isosurface")
    field, threshold = options["field"], options["threshold"]
    if hasattr(src, "levels"):
        if options["attributes"]:
            raise ValueError("isosurface: \"attributes\" need a uniform grid (a \"deposit\" grid).")
        level_ids = sorted(src.levels)
        parts = []
        for k, level in enumerate(level_ids):
            for block in src.levels[level].blocks:
                s = grid_to_surface(block, threshold, field) if field in block.fields else None
                if s is not None and src.layout == "levels" and k + 1 < len(level_ids):
                    child = src.levels[level_ids[k + 1]].blocks[0]
                    s = drop_faces_inside(s, child.left_edge, child.right_edge)
                if s is not None:
                    parts.append(s)
        surface = merge_surfaces(parts) if parts else None
    else:
        surface = grid_to_surface(src, threshold, field)
        if surface is not None and options["attributes"]:
            surface = _sample_attributes(surface, src, options["attributes"])
    if surface is None:
        logger.warning(f"  isosurface: no surface of {field!r} at {threshold}")
    else:
        surface.bounds = data_bounds(src)       # the grid's box, for export.space
    if getattr(data, "surfaces", None) is None:
        data.surfaces = {}
    data.surfaces[options["as"]] = surface
    return data


def _isosurface_validate(o, cfg):
    if o["threshold"] is None:
        return ["an isosurface needs a \"threshold\" (in the field's own units, one value for every frame)"]
    return []


isosurface.options = {
    "grid": None,            # a grid made by "deposit" (default: the loaded grids)
    "field": "density",
    "threshold": None,       # surface value, in the field's own (linear) units
    "attributes": {},        # uniform grid: per-vertex values sampled from grid fields,
                             # {name: field} or {name: {"field": f, "inward": cells}}
    "as": "surface",         # name of the mesh, for the "surface" export object
}
isosurface.validate = _isosurface_validate
register("op", "isosurface")(isosurface)


# ==================================================================
# field_lines
# ==================================================================

def field_lines(data, options, context):
    """Magnetic field lines of the snapshot, in line sets (each a sphere of radius R about the origin or
    the densest cell). With "track" the same lines are followed from snapshot to snapshot: their seeds move
    with the gas velocity, so the B field and velocity (yt fields magnetic_field_*, velocity_*) must be in
    the snapshots. The lines go to data.lines[<as>], for a "lines" export object."""
    from .field_lines import LineTracker, trace_line_sets
    path = getattr(data, "source_path", None)
    if path is None:
        raise ValueError("field_lines needs the snapshot file (volume loader).")
    sets = [(s["name"], float(s["radius"]), s.get("centre", "origin"), int(s.get("seeds", 35)),
             float(s.get("dense_seeds", 0.3)), float(s.get("min_separation", 0.1))) for s in options["sets"]]
    if options["track"]:
        trackers = context.setdefault("_line_trackers", {})
        if options["as"] not in trackers:
            trackers[options["as"]] = LineTracker(sets, options["steps_per_radius"], options["seed"],
                                                  options["points_per_line"], options["track_separation"],
                                                  log=logger.info)
        fr, gap = trackers[options["as"]].step(path)
        lines = dict(time=fr["time"], core=fr["core"], sets={})
        for name, d in fr["sets"].items():
            L, n = d["points"].shape[:2]
            g = (gap or {}).get("sets", {}).get(name)
            lines["sets"][name] = dict(points=d["points"].reshape(-1, 3), offsets=np.arange(L + 1) * n,
                                       bmag=d["bmag"].reshape(-1), ids=d["ids"], new=d["new"], centre=d["centre"],
                                       R=d["R"], gap=_gap_summary(gap["t0"], gap["t1"], name, g) if g else None)
    else:
        lines = trace_line_sets(path, sets, options["steps_per_radius"], options["seed"])
    if getattr(data, "lines", None) is None:
        data.lines = {}
    data.lines[options["as"]] = lines
    return data


def _gap_summary(t0, t1, name, g):
    from .field_lines import gap_report
    row = gap_report([dict(t0=t0, t1=t1, sets={name: g})])[0]
    return {k: (round(v, 5) if isinstance(v, float) else v) for k, v in row.items()}


def _field_lines_validate(o, cfg):
    problems = []
    if not o["sets"]:
        problems.append("give at least one line set in \"sets\"")
    for s in o["sets"] or []:
        if not isinstance(s, dict) or "name" not in s or "radius" not in s:
            problems.append(f"each set needs \"name\" and \"radius\": {s!r}")
        elif s.get("centre", "origin") not in ("origin", "core"):
            problems.append(f"set {s['name']}: centre must be \"origin\" or \"core\"")
    if o["track"]:
        out = cfg["export"]["output"]
        if out.get("workers", 1) > 1:
            problems.append("tracked lines follow the snapshots in order: set export.output.workers to 1")
        if out.get("resume"):
            problems.append("tracked lines must start from the first snapshot: export.output.resume can't be used")
    return problems


field_lines.options = {
    "sets": [],              # [{name, radius (code units), centre "origin" | "core" (densest cell),
                             #   seeds (on a sphere, by magnetic flux), dense_seeds (extra seeds in dense gas,
                             #   fraction of seeds), min_separation (x radius)}]
    "track": True,           # follow the same lines over time (seeds move with the gas); false: new lines per snapshot
    "points_per_line": 96,   # tracked lines: every line resampled to this many points
    "steps_per_radius": 150, # integration step = radius / this
    "track_separation": 0.3, # tracked lines: an older line wins over a newer one closer than this x min_separation
    "seed": 1,               # random seed of the seeding
    "as": "field_lines",     # name of the line data, for the "lines" export object
}
field_lines.validate = _field_lines_validate
register("op", "field_lines")(field_lines)
