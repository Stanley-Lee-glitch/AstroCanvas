"""
The calculation steps pipeline.json names under "calculation": [{"op": ...}] (see backend/pipeline.py).

    deposit       particle field(s) -> fields of a named grid (data.grids[grid])
    ridges        <f>_ridge (f / height of the nearest ridge) and optionally <f>_ridge_surface
    bands         glass-shell band fields of a grid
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


_BUILTIN_OPS = {"deposit", "ridges", "bands", "isosurface", "field_lines"}
_PARTICLE_BUILTIN_FIELDS = {"density", "masses", "densities", "smoothing_lengths"}


def _deposit_validate(o, cfg):
    if cfg["loading"].get("type") != "particles":
        return []
    if cfg["loading"].get("derived"):
        return []
    # If an earlier plugin op ran before this deposit, it may have created particle fields.
    steps = cfg.get("calculation") or []
    for step in steps:
        op_name = step.get("op")
        if op_name == "deposit" and step.get("grid", "grid") == o["grid"] and step.get("field", "density") == o["field"]:
            break
        if op_name not in _BUILTIN_OPS:
            return []
    loaded = _as_list(cfg["loading"].get("fields") or []) if cfg["loading"].get("fields") else []
    available = _PARTICLE_BUILTIN_FIELDS | set(loaded)
    problems = []
    for f in _as_list(o["field"]):
        if f not in available:
            problems.append(f"field {f!r} is not in loading.fields; loaded: {loaded}. Add it to loading.fields.")
    if o["where"] and o["where"] not in available:
        problems.append(f"where names {o['where']!r} which is not in loading.fields; loaded: {loaded}. Add it to loading.fields.")
    return problems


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
deposit.validate = _deposit_validate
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


def _ridges_validate(o, cfg):
    grid = o["grid"]
    deposited = set()
    has_custom = False
    for step in cfg.get("calculation") or []:
        op_name = step.get("op")
        if op_name == "ridges" and step.get("grid", "grid") == grid and step.get("field", "density") == o["field"]:
            break
        if op_name == "deposit" and step.get("grid", "grid") == grid:
            names = step.get("as") or step.get("field", "density")
            deposited.update(_as_list(names))
        elif op_name not in _BUILTIN_OPS:
            has_custom = True
    if has_custom:
        return []
    if not deposited:
        return [f"grid {grid!r} has no earlier \"deposit\" step."]
    problems = []
    for f in _as_list(o["field"]):
        if f not in deposited:
            problems.append(f"field {f!r} is not on grid {grid!r}; deposited: {sorted(deposited)}.")
    return problems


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
ridges.validate = _ridges_validate
register("op", "ridges")(ridges)


def bands(data, options, context):
    """
    Glass-shell band fields of a grid: each band lights one thin shell of one field
    ("contour": where the field == level; "ridge": where f_ridge from a "ridges" step ==
    level, i.e. at that fraction of the nearest ridge's height). The grid ``as`` (default:
    the same grid, whose fields are replaced) then holds one field per band, and remembers
    the band list, which the volume object writes into the sidecar for Blender.
    """
    import copy
    from scipy.ndimage import gaussian_filter
    from .field_ops import band_grid_name
    g = named_grid(data, options["grid"])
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
    out = copy.copy(g)
    out.fields, out.band_layers = arrays, layers
    data.grids[options["as"] or options["grid"]] = out
    return data


def _grid_fields_from_steps(cfg, grid, stop_fn=None):
    """Return (fields_set, has_custom) on `grid` produced by calculation steps before `stop_fn(step)`."""
    fields = set()
    has_custom = False
    for step in cfg.get("calculation") or []:
        if stop_fn and stop_fn(step):
            break
        op_name = step.get("op")
        if op_name == "deposit" and step.get("grid", "grid") == grid:
            names = step.get("as") or step.get("field", "density")
            fields.update(_as_list(names))
        elif op_name == "ridges" and step.get("grid", "grid") == grid:
            for f in _as_list(step.get("field", "density")):
                fields.add(f"{f}_ridge")
                if step.get("surface"):
                    fields.add(f"{f}_ridge_surface")
        elif op_name == "bands" and (step.get("as") or step.get("grid", "grid")) == grid:
            band_fields = set()
            for b in step.get("bands") or []:
                if isinstance(b, dict) and "field" in b:
                    band_fields.add(f"{b['field']}_ridge" if b.get("mode", "contour") == "ridge" else b["field"])
            fields = band_fields
        elif op_name not in _BUILTIN_OPS:
            has_custom = True
    return fields, has_custom


def _bands_validate(o, cfg):
    grid = o["grid"]
    deposited = set()
    ridged = set()
    has_custom = False
    for step in cfg.get("calculation") or []:
        op_name = step.get("op")
        if op_name == "bands" and step.get("grid", "grid") == grid and step.get("bands", []) == o["bands"]:
            break
        if op_name == "deposit" and step.get("grid", "grid") == grid:
            names = step.get("as") or step.get("field", "density")
            deposited.update(_as_list(names))
        elif op_name == "ridges" and step.get("grid", "grid") == grid:
            ridged.update(_as_list(step.get("field", "density")))
        elif op_name not in _BUILTIN_OPS:
            has_custom = True
    if has_custom:
        return []
    if not deposited:
        return [f"grid {grid!r} has no earlier \"deposit\" step."]
    problems = []
    for b in o["bands"] or []:
        if not isinstance(b, dict) or "field" not in b:
            continue
        f = b["field"]
        mode = b.get("mode", "contour")
        if mode not in ("contour", "ridge"):
            problems.append(f"band mode {mode!r} is not \"contour\" or \"ridge\".")
            continue
        if f not in deposited:
            problems.append(f"band field {f!r} is not on grid {grid!r}; deposited: {sorted(deposited)}.")
        elif mode == "ridge" and f not in ridged:
            problems.append(f"\"ridge\" band of {f!r} on grid {grid!r} needs an earlier \"ridges\" step covering {f!r}.")
    return problems


bands.options = {
    "grid": "grid",          # grid made by "deposit"
    "as": None,              # name of the band grid (default: replace the fields of "grid")
    "bands": [],             # [{"field", "mode": "contour" | "ridge", "level", "width"}]
    "smooth": 0.8,           # contour bands: Gaussian smoothing (cells) first
}
bands.validate = _bands_validate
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


def _auto_threshold(src, field, percentile=95.0):
    """Automatic isosurface threshold: `percentile` of positive finite values (or all finite values)."""
    blocks = [b for lvl in src.levels.values() for b in lvl.blocks] if hasattr(src, "levels") else [src]
    vals = [np.asarray(b.fields[field], dtype=np.float64).ravel() for b in blocks if field in getattr(b, "fields", {})]
    if not vals:
        return None
    v = np.concatenate(vals)
    v = v[np.isfinite(v)]
    if v.size == 0:
        return None
    pos = v[v > 0]
    return float(np.percentile(pos if pos.size > 0 else v, float(percentile)))


def isosurface(data, options, context):
    """
    Triangle mesh where a grid field == ``threshold`` (marching cubes), with outward normals
    (from high values to low) -> ``data.surfaces[as]``, for a "surface" export object. When
    ``threshold`` is None, picks ``percentile`` (default 95) of positive values automatically.
    On AMR grids every level is meshed and faces that a finer level covers are dropped.
    """
    from ..export.vdb import data_bounds
    from .field_ops import grid_to_surface, merge_surfaces, drop_faces_inside
    src = grid_or_data(data, options["grid"], "isosurface")
    field, threshold = options["field"], options["threshold"]
    if threshold is None:
        cache = context.setdefault("auto_thresholds", {}) if context is not None else {}
        key = f"{options['as']}:{options['grid'] or ''}:{field}"
        if key in cache:
            threshold = cache[key]
        else:
            threshold = _auto_threshold(src, field, options["percentile"])
            if threshold is None:
                logger.warning(f"  isosurface: no finite values for {field!r}; skipping")
                if getattr(data, "surfaces", None) is None:
                    data.surfaces = {}
                data.surfaces[options["as"]] = None
                return data
            cache[key] = threshold
            logger.info(f"  isosurface: automatic threshold for {field!r} (p{options['percentile']:g}) = {threshold:.6g}")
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
        surface.threshold = float(threshold)
    if getattr(data, "surfaces", None) is None:
        data.surfaces = {}
    data.surfaces[options["as"]] = surface
    return data


def _isosurface_validate(o, cfg):
    problems = []
    if o["threshold"] is None:
        pct = o["percentile"]
        if not isinstance(pct, (int, float)) or not (0 < float(pct) < 100):
            problems.append(f"percentile must be between 0 and 100, not {pct!r}")
    grid = o["grid"]
    field = o["field"]
    attrs = o["attributes"] or {}
    stop = lambda s: (s.get("op") == "isosurface" and s.get("grid") == grid
                      and s.get("field", "density") == field and s.get("as", "surface") == o["as"])
    if grid is None:
        if cfg["loading"].get("type") == "volume":
            has_custom = False
            for step in cfg.get("calculation") or []:
                if stop(step):
                    break
                if step.get("op") not in _BUILTIN_OPS:
                    has_custom = True
            if not has_custom:
                raw_fields = cfg["loading"].get("fields", ["density"])
                loaded = _as_list(raw_fields) if raw_fields is not None else ["density"]
                available = set(loaded)
                if field not in available:
                    problems.append(f"field {field!r} is not in loading.fields; loaded: {loaded}. Add it to loading.fields.")
                for aname, spec in attrs.items():
                    af = spec if isinstance(spec, str) else (spec.get("field") if isinstance(spec, dict) else None)
                    if af and af not in available:
                        problems.append(f"attribute {aname!r} field {af!r} is not in loading.fields; loaded: {loaded}.")
    else:
        grid_fields, has_custom = _grid_fields_from_steps(cfg, grid, stop_fn=stop)
        if not has_custom:
            if not grid_fields:
                problems.append(f"grid {grid!r} has no earlier \"deposit\" step.")
            else:
                if field not in grid_fields:
                    problems.append(f"field {field!r} is not on grid {grid!r}; available: {sorted(grid_fields)}.")
                for aname, spec in attrs.items():
                    af = spec if isinstance(spec, str) else (spec.get("field") if isinstance(spec, dict) else None)
                    if af and af not in grid_fields:
                        problems.append(f"attribute {aname!r} field {af!r} is not on grid {grid!r}; available: {sorted(grid_fields)}.")
    return problems


isosurface.options = {
    "grid": None,            # a grid made by "deposit" (default: the loaded grids)
    "field": "density",
    "threshold": None,       # surface value in linear units (None = automatic from percentile)
    "percentile": 95.0,      # used when threshold is None (percentile of positive finite values)
    "attributes": {},        # uniform grid: per-vertex values sampled from grid fields,
                             # {name: field} or {name: {"field": f, "inward": cells}}
    "as": "surface",         # name of the mesh, for the "surface" export object
}
isosurface.validate = _isosurface_validate
register("op", "isosurface")(isosurface)


# ==================================================================
# field_lines
# ==================================================================

def _find_vector_triple(loaded, kind):
    """Find a 3-component vector field in `loaded` (for kind 'magnetic_field' or 'velocity')."""
    s = set(loaded)
    known = (
        [("magnetic_field_x", "magnetic_field_y", "magnetic_field_z"), ("Bcc1", "Bcc2", "Bcc3"),
         ("B_x", "B_y", "B_z"), ("Bx", "By", "Bz"), ("B1", "B2", "B3")]
        if kind == "magnetic_field" else
        [("velocity_x", "velocity_y", "velocity_z"), ("vel1", "vel2", "vel3"),
         ("v_x", "v_y", "v_z"), ("vx", "vy", "vz"), ("v1", "v2", "v3")]
    )
    for triple in known:
        if all(f in s for f in triple):
            return list(triple)
    hints = ("mag", "b") if kind == "magnetic_field" else ("vel", "v")
    for f in loaded:
        for a, b, c in (("_x", "_y", "_z"), ("1", "2", "3")):
            if f.endswith(a):
                stem = f[:-len(a)]
                if stem and any(h in stem.lower() for h in hints) and (stem + b) in s and (stem + c) in s:
                    return [f, stem + b, stem + c]
    return None


def _resolve_field_lines_fields(o, loaded):
    """Return (B, V, rho, problems) against the list of `loaded` field names."""
    problems = []
    loaded_list = list(loaded)
    loaded_set = set(loaded_list)

    def _check_triple(opt_name, required):
        val = o.get(opt_name)
        if val is None:
            if not required:
                return None
            found = _find_vector_triple(loaded_list, opt_name)
            if found is None:
                problems.append(f"{opt_name} is not set and no {opt_name} triple (*_x/_y/_z or *1/*2/*3) "
                                f"was found in loading.fields; loaded: {loaded_list}. Add it to loading.fields.")
            return found
        if not isinstance(val, (list, tuple)) or len(val) != 3 or not all(isinstance(x, str) for x in val):
            problems.append(f"{opt_name} must be a list of 3 field names, not {val!r}")
            return None
        for f in val:
            if f not in loaded_set:
                problems.append(f"{opt_name} names \"{f}\" which is not in loading.fields; "
                                f"loaded: {loaded_list}. Add it to loading.fields.")
        return list(val)

    B = _check_triple("magnetic_field", required=True)
    V = _check_triple("velocity", required=bool(o["track"]))
    rho = o["density"]
    if not isinstance(rho, str) or not rho:
        problems.append(f"density must be a loaded field name, not {rho!r}")
    elif rho not in loaded_set:
        problems.append(f"density names \"{rho}\" which is not in loading.fields; "
                        f"loaded: {loaded_list}. Add it to loading.fields.")
    return B, V, rho, problems


def field_lines(data, options, context):
    """Magnetic field lines of the snapshot. Default ("sets": "auto" or "unified") traces one unified
    global pool of lines across all scales with per-line r_scale and logB metadata (no sphere clipping).
    An explicit list of sphere sets is also supported. Reads the loaded AMR 'levels' grids (magnetic_field,
    density, and velocity when "track" is true). With "track" the same lines are followed from snapshot
    to snapshot: their seeds move with the gas velocity. The lines go to data.lines[<as>]."""
    from .field_lines import (LevelField, LineTracker, UnifiedLineTracker,
                              trace_line_sets, trace_unified)
    if not hasattr(data, "levels") or getattr(data, "layout", None) != "levels":
        raise ValueError("field_lines needs the volume loader with layout=\"levels\".")
    first_block = next(iter(data.levels.values())).blocks[0]
    loaded = list(first_block.fields.keys())
    B, V, rho, problems = _resolve_field_lines_fields(options, loaded)
    if problems:
        raise ValueError("field_lines: " + "; ".join(problems))
    F = LevelField(data, B, V if options["track"] else None, rho, time=getattr(data, "time", 0.0))
    raw_sets = options["sets"]
    use_unified = raw_sets in ("auto", "unified", None, "") or (isinstance(raw_sets, list) and len(raw_sets) == 0)
    if use_unified:
        if options["track"]:
            trackers = context.setdefault("_line_trackers", {})
            if options["as"] not in trackers:
                tr = UnifiedLineTracker(
                    n_lines=options["n_lines"], seed=options["seed"],
                    npts=options["points_per_line"], max_jump=options["max_jump"],
                    core_smooth=options["core_smooth"], log=logger.info,
                )
                _maybe_restore_tracker(tr, options, B, V, rho, context)
                trackers[options["as"]] = tr
            fr, _ = trackers[options["as"]].step(F)
            lines = dict(time=fr["time"], core=fr["core"], sets={})
            for name, d in fr["sets"].items():
                L, n = d["points"].shape[:2]
                lines["sets"][name] = dict(
                    points=d["points"].reshape(-1, 3), offsets=np.arange(L + 1) * n,
                    bmag=d["bmag"].reshape(-1), ids=d["ids"], new=d["new"],
                    r_scale=d["r_scale"], logB=d["logB"],
                    centre=d["centre"], R=d["R"], gap=None,
                )
        else:
            lines = trace_unified(F, n_lines=options["n_lines"], seed=options["seed"],
                                  npts=options["points_per_line"])
    else:
        sets = [(s["name"], float(s["radius"]), s.get("centre", "origin"), int(s.get("seeds", 35)),
                 float(s.get("dense_seeds", 0.3)), float(s.get("min_separation", 0.1))) for s in raw_sets]
        if options["track"]:
            trackers = context.setdefault("_line_trackers", {})
            if options["as"] not in trackers:
                tr = LineTracker(sets, options["steps_per_radius"], options["seed"],
                                 options["points_per_line"], options["track_separation"],
                                 max_jump=options["max_jump"],
                                 core_smooth=options["core_smooth"],
                                 log=logger.info)
                _maybe_restore_tracker(tr, options, B, V, rho, context)
                trackers[options["as"]] = tr
            fr, gap = trackers[options["as"]].step(F)
            lines = dict(time=fr["time"], core=fr["core"], sets={})
            for name, d in fr["sets"].items():
                L, n = d["points"].shape[:2]
                g = (gap or {}).get("sets", {}).get(name)
                lines["sets"][name] = dict(points=d["points"].reshape(-1, 3), offsets=np.arange(L + 1) * n,
                                           bmag=d["bmag"].reshape(-1), ids=d["ids"], new=d["new"], centre=d["centre"],
                                           R=d["R"], gap=_gap_summary(gap["t0"], gap["t1"], name, g) if g else None)
        else:
            lines = trace_line_sets(F, sets, options["steps_per_radius"], options["seed"])
    if getattr(data, "lines", None) is None:
        data.lines = {}
    data.lines[options["as"]] = lines
    return data


def _maybe_restore_tracker(tracker, options, B, V, rho, context):
    """If resuming (--resume), restore `tracker` from the last exported HDF5 frame + its velocity field."""
    res = (context or {}).get("_resume_lines", {}).get(options["as"])
    if not res:
        return
    from .field_lines import LevelField
    prev_data = res["load_prev"]()
    prev_F = LevelField(prev_data, B, V, rho, time=getattr(prev_data, "time", res["frame_dict"]["time"]))
    tracker.restore_from_frame(res["frame_dict"], prev_F, k=res["k"])
    logger.info(f"field_lines: resumed '{options['as']}' from frame {res['frame_num']}")


def _gap_summary(t0, t1, name, g):
    from .field_lines import gap_report
    row = gap_report([dict(t0=t0, t1=t1, sets={name: g})])[0]
    return {k: (round(v, 5) if isinstance(v, float) else v) for k, v in row.items()}


def _field_lines_validate(o, cfg):
    problems = []
    loading = cfg["loading"]
    if loading.get("type") != "volume":
        problems.append("field_lines needs the \"volume\" loader with layout \"levels\"")
    elif loading.get("layout") == "blocks":
        problems.append("field_lines needs loading.layout \"levels\" (not \"blocks\")")
    else:
        raw_fields = loading.get("fields", ["density"])
        loaded = _as_list(raw_fields) if raw_fields is not None else ["density"]
        _, _, _, field_problems = _resolve_field_lines_fields(o, loaded)
        problems.extend(field_problems)
    raw_sets = o["sets"]
    if raw_sets not in ("auto", "unified", None, "") and not (isinstance(raw_sets, list) and len(raw_sets) == 0):
        if not isinstance(raw_sets, list):
            problems.append(f"sets must be \"auto\" or a list of set dicts, not {raw_sets!r}")
        else:
            for s in raw_sets:
                if not isinstance(s, dict) or "name" not in s or "radius" not in s:
                    problems.append(f"each set needs \"name\" and \"radius\": {s!r}")
                elif s.get("centre", "origin") not in ("origin", "core"):
                    problems.append(f"set {s['name']}: centre must be \"origin\" or \"core\"")
    if o["track"]:
        out = cfg["export"]["output"]
        if out.get("workers", 1) > 1:
            problems.append("tracked lines follow the snapshots in order: set export.output.workers to 1")
    return problems


field_lines.options = {
    "magnetic_field": None,  # 3 loaded fields, e.g. ["magnetic_field_x", "magnetic_field_y", "magnetic_field_z"]
    "velocity": None,        # 3 loaded fields; needed when track is true
    "density": "density",    # loaded field used for the core and the dense seeds
    "sets": "auto",          # "auto" / "unified" (one global pool across all scales) or
                             # [{name, radius (code units), centre "origin" | "core" (densest cell),
                             #   seeds (on a sphere, by magnetic flux), dense_seeds (extra seeds in dense gas,
                             #   fraction of seeds), min_separation (x radius)}]
    "n_lines": 200,          # unified mode: total number of field lines in the global pool
    "track": True,           # follow the same lines over time (seeds move with the gas); false: new lines per snapshot
    "points_per_line": 96,   # tracked lines: every line resampled to this many points
    "steps_per_radius": 150, # integration step = radius / this
    "track_separation": 0.3, # tracked lines: an older line wins over a newer one closer than this x min_separation
    "max_jump": 0.25,        # tracked lines: reject retraced lines whose median distance to advected line > max_jump * R
    "core_smooth": 0.35,     # tracked lines: exponential moving average alpha for smoothed core centre
    "seed": 1,               # random seed of the seeding
    "as": "field_lines",     # name of the line data, for the "lines" export object
}
field_lines.validate = _field_lines_validate
register("op", "field_lines")(field_lines)
