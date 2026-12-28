"""
The calculation steps pipeline.json names under "calculation": [{"op": ...}] (see backend/pipeline.py).

    flow_coordinates   where each particle was at two reference snapshots (for textures that move with the matter)
    smoothing_length   a smoothing length from the nearest neighbours, for particles that have none
    deposit       particle field(s) -> fields of a named grid (data.grids[grid])
    filter_particles   a selection of the particles -> data.particle_sets[as]
    ridges        <f>_ridge (f / height of the nearest ridge) and optionally <f>_ridge_surface
    bands         glass-shell band fields of a grid
    isosurface    a triangle mesh where a grid field == threshold -> data.surfaces[as]
    field_lines   magnetic field lines (tracked over time)       -> data.lines[as]

Every step makes arrays and stores them on the data; export objects (backend/export/objects.py)
only write them. Steps tied to one simulation code or material are plugins (backend/plugin/).
"""

import functools
import json
import logging
from dataclasses import replace

import numpy as np

from ..registry import get_plugin, register
from ..settings import step_options

logger = logging.getLogger("astrocanvas")


# ==================================================================
# Helpers shared by the steps (and the export objects)
# ==================================================================

def is_particles(data):
    return hasattr(data, "kernel_gamma")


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


def no_grid(cfg, name):
    """What check says about a grid that no step makes. "output.field" of a deposit is easily taken for the grid's name."""
    steps = [step_options("deposit", s) for s in cfg.get("calculation") or [] if s.get("op") == "deposit"]
    text = f"grid {name!r} has no earlier \"deposit\" step."
    if any(name in _as_list(o["output"]["field"] or []) for o in steps):
        text += f" {name!r} is a field (\"output.field\"); the grid's name is the step's \"output.grid\"."
    if steps:
        text += f" Grids made by \"deposit\": {sorted({o['output']['grid'] for o in steps})}."
    return text


def _as_list(v):
    return v if isinstance(v, list) else [v]


def _unnamed(o, *names, prefix="input."):
    """What check says about options that name an input and were left out: a step never picks a field by itself."""
    return [f"\"{prefix}{n}\" is missing: name the field to use." for n in names if not o[n]]


def _particle_fields(cfg):
    """The particle fields a pipeline has: loading.fields and what the built-in steps make."""
    made = {step_options("smoothing_length", s)["output"]["field"]
            for s in cfg.get("calculation") or [] if s.get("op") == "smoothing_length"}
    return set(_as_list(cfg["loading"].get("fields") or [])) | made | _flow_fields_from_steps(cfg)


def _not_loaded(cfg, name, option=None):
    where = f"field {name!r}" if option is None else f"{option} names {name!r}, which"
    hint = (" If the snapshot has none (dark matter, stars), calculate it with a {\"op\": \"smoothing_length\"} step."
            if option in ("smoothing_length", "input.smoothing_length") else "")
    return (f"{where} is not in loading.fields; loaded: {_as_list(cfg['loading'].get('fields') or [])}. "
            f"Add it to loading.fields.{hint}")


# ==================================================================
# flow_coordinates
# ==================================================================

def flow_names(prefix):
    """The fields a flow_coordinates step makes: the way back to two references (a, b) and the weight of the second."""
    return [f"{prefix}_{part}{axis}" for part in "ab" for axis in "xyz"] + [f"{prefix}_b"]


def flow_references(index, period):
    """
    (snapshot a, snapshot b, weight of b) for snapshot number ``index`` of the run. Each reference stays the same
    for ``period`` snapshots and then moves on; that happens while its weight is 0, so nothing jumps.
    """
    half = period // 2
    a = index // period * period
    b = (index + half) // period * period - half
    return a, max(b, 0), abs(1.0 - 2.0 * (index - a) / period)


@functools.lru_cache(maxsize=3)
def _sorted_positions(path, loading, id_field):
    """(sorted particle ids, their positions) of one snapshot."""
    loading = json.loads(loading)
    loader = get_plugin("loader", "particles")
    p = loader(path, {**loader.options, **{k: v for k, v in loading.items() if k in ("ptype", "yt")}, "fields": [id_field]}, {}, {})
    ids = np.asarray(p[id_field])
    order = np.argsort(ids)
    return ids[order], np.asarray(p.coordinates)[order]


def flow_coordinates(data, options, context):
    """
    Where each particle was at two reference snapshots, found again by its id, as the way from its place now:
    fields <as>_ax, _ay, _az (to the first reference), <as>_bx, _by, _bz (to the second one) and <as>_b (weight of
    the second, 0 to 1). A texture that is looked up at place + way moves with the matter, instead of the matter
    moving through the texture. Two references that take turns keep the texture from being stretched more and more
    (see flow_references). The way is stored, not the place, because it is smooth: a grid averages it well.
    """
    if not is_particles(data):
        raise ValueError("flow_coordinates needs the particles loader.")
    inp, s_opts, out_opts = options["input"], options["settings"], options["output"]
    files = context["snapshots"]
    first, second, weight = flow_references(files.index(data.snapshot), s_opts["period"])
    ids = np.asarray(data[inp["id_field"]])
    here = np.asarray(data.coordinates)
    names = flow_names(out_opts["prefix"])
    out = {names[-1]: np.full(len(ids), weight, dtype=np.float32)}
    for part, ref in enumerate((first, second)):
        known, places = _sorted_positions(files[ref], json.dumps(context["loading"], sort_keys=True), inp["id_field"])
        at = np.minimum(np.searchsorted(known, ids), len(known) - 1)
        way = np.where((known[at] == ids)[:, None], places[at] - here, 0.0)       # 0 for a particle that is new
        out.update({names[3 * part + i]: way[:, i].astype(np.float32) for i in range(3)})
    return out


def _flow_fields_from_steps(cfg):
    """The particle fields that the flow_coordinates steps of a pipeline make."""
    return {n for s in cfg.get("calculation") or [] if s.get("op") == "flow_coordinates"
            for n in flow_names(step_options("flow_coordinates", s)["output"]["prefix"])}


def _flow_validate(o, cfg):
    inp, s_opts = o["input"], o["settings"]
    problems = []
    if not isinstance(s_opts["period"], int) or s_opts["period"] < 2 or s_opts["period"] % 2:
        problems.append(f"settings.period must be an even number of snapshots, not {s_opts['period']!r}")
    if cfg["loading"].get("type") == "particles" and inp["id_field"] not in _as_list(cfg["loading"].get("fields") or []):
        problems.append(f"input.id_field {inp['id_field']!r} is not in loading.fields; add it.")
    return problems


flow_coordinates.options = {
    "input": {
        "id_field": "ParticleIDs",   # particle field that names each particle in every snapshot
    },
    "settings": {
        "period": 40,                # snapshots after which a reference moves on: less = less stretched, more = steadier
    },
    "output": {
        "prefix": "flow",            # prefix of the new fields
    },
}
flow_coordinates.validate = _flow_validate
register("op", "flow_coordinates")(flow_coordinates)


# ==================================================================
# smoothing_length
# ==================================================================

def smoothing_length(data, options, context):
    """A smoothing length for particles whose snapshot has none, from their nearest neighbours: a new particle field."""
    from .field_ops import neighbour_smoothing_length
    if not is_particles(data):
        raise ValueError("smoothing_length needs the particles loader.")
    neighbours = options["settings"]["neighbours"]
    logger.info(f"  smoothing_length: finding the {neighbours} nearest neighbours of {data.N} particles")
    return {options["output"]["field"]: neighbour_smoothing_length(data, neighbours)}


def _smoothing_length_validate(o, cfg):
    s_opts, out_opts = o["settings"], o["output"]
    problems = []
    if cfg["loading"].get("type") != "particles":
        problems.append("smoothing_length needs the \"particles\" loader.")
    if not isinstance(s_opts["neighbours"], int) or isinstance(s_opts["neighbours"], bool) or s_opts["neighbours"] < 2:
        problems.append(f"settings.neighbours must be a whole number >= 2, not {s_opts['neighbours']!r}")
    if out_opts["field"] in _as_list(cfg["loading"].get("fields") or []):
        problems.append(f"{out_opts['field']!r} is already in loading.fields: leave out this step, or give it another \"output.field\".")
    return problems


smoothing_length.options = {
    "input": {},
    "settings": {
        "neighbours": 64,           # each kernel ends at the particle with this number, counted from the particle itself
    },
    "output": {
        "field": "smoothing_length",   # name of the new particle field
    },
}
smoothing_length.validate = _smoothing_length_validate
register("op", "smoothing_length")(smoothing_length)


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
    inp, s_opts, out_opts = options["input"], options["settings"], options["output"]
    grids = getattr(data, "grids", None)
    if grids is None:
        grids = data.grids = {}
    fields = _as_list(inp["field"])
    names = _as_list(out_opts["field"] or fields)
    if len(names) != len(fields):
        raise ValueError(f"deposit: \"output.field\" needs one name per field ({fields}).")
    old = grids.get(out_opts["grid"])
    box, res = (old.box, old.res) if old is not None else (box_from_context(s_opts["box"], context), s_opts["res"])
    mask = data.fields[inp["where"]] if inp["where"] else None
    h = inp["smoothing_length"]
    q = crop_particles(data, box, h, s_opts["kernel_scale"], mask=mask)
    if s_opts["kernel_gamma"] is not None:
        q = replace(q, kernel_gamma=float(s_opts["kernel_gamma"]))
    logger.debug(f"  deposit {fields}: kernels end at {q.kernel_gamma:g} x {h}")
    g = sph_to_grid(q, fields=fields, smoothing_length=h, mass=inp["mass"], density=inp["density"],
                    res=res, intensive=s_opts["intensive"], center=False)
    scale = float(from_context(s_opts["scale"], context))
    for f, n in zip(fields, names):
        a = g.fields[f] * scale if scale != 1.0 else g.fields[f]
        if s_opts["blur"]:
            a = gaussian_filter(a, s_opts["blur"])
        g.fields[n] = a
    if old is None:
        g.fields = {n: g.fields[n] for n in names}
        g.box, g.res = box, res
        grids[out_opts["grid"]] = g
    else:
        old.fields.update({n: g.fields[n] for n in names})
    return data


_BUILTIN_OPS = {"flow_coordinates", "smoothing_length", "deposit", "filter_particles", "ridges", "bands", "isosurface",
                "field_lines"}


def _has_custom_fields(cfg, before):
    """True if a "derived" loader or a plugin step in front of ``before(step)`` may have made more particle fields."""
    if cfg["loading"].get("derived"):
        return True
    for step in cfg.get("calculation") or []:
        if before(step):
            return False
        if step.get("op") not in _BUILTIN_OPS:
            return True
    return False


def _deposit_validate(o, cfg):
    inp, s_opts, out_opts = o["input"], o["settings"], o["output"]
    problems = _unnamed(inp, "field", "smoothing_length", *(["mass"] if s_opts["intensive"] else []))
    def _is_this(s):
        if s.get("op") != "deposit":
            return False
        so = step_options("deposit", s)
        return so["output"]["grid"] == out_opts["grid"] and so["input"]["field"] == inp["field"]
    if cfg["loading"].get("type") != "particles" or _has_custom_fields(cfg, _is_this):
        return problems
    available = _particle_fields(cfg)
    problems += [_not_loaded(cfg, f) for f in _as_list(inp["field"] or []) if f not in available]
    problems += [_not_loaded(cfg, inp[k], f"input.{k}") for k in ("smoothing_length", "mass", "density", "where")
                 if inp[k] and inp[k] not in available]
    return problems


deposit.options = {
    "input": {
        "field": None,           # particle field (or list) to deposit
        "smoothing_length": None,   # particle field with the smoothing lengths: sets the size of every kernel
        "mass": None,            # average only: particle field with the masses
        "density": None,         # average only: particle field with the densities. Each particle then counts with its
                                 # volume, mass / density; without it, with its mass
        "where": None,           # only particles where this (boolean) particle field is true
    },
    "settings": {
        "intensive": True,       # average of the field (True), or sum per volume (False: particle_mass gives the density)
        "res": 256,              # cells per side (first deposit into the grid)
        "box": None,             # {"center": [x, y, z] or "context:key", "size": L} (first deposit; default: all particles)
        "kernel_scale": 1.0,     # widen every kernel by this factor
        "kernel_gamma": None,    # kernel radius / smoothing length (default: that of the code, 1.936 for SWIFT and AREPO, else 1)
        "blur": 0.0,             # Gaussian blur, in cells
        "scale": 1.0,            # multiply the values (number or "context:key"), e.g. a unit factor
    },
    "output": {
        "grid": "grid",          # name of the grid; later steps and export objects use it with "grid"
        "field": None,           # name(s) on the grid (default: the particle field names)
    },
}
deposit.validate = _deposit_validate
register("op", "deposit")(deposit)


# ==================================================================
# filter_particles
# ==================================================================

def filter_particles(data, options, context):
    """
    Filter, shift, crop, and project SPH particles into a named particle set
    ``data.particle_sets[output.particles]`` so export objects only write what calculation prepared.
    """
    from .field_ops import crop_particles
    if not is_particles(data):
        raise ValueError("filter_particles needs the particles loader.")
    inp, s_opts, out_opts = options["input"], options["settings"], options["output"]
    p = data
    if inp["where"]:
        p = p.filter(np.asarray(p.fields[inp["where"]], dtype=bool))
    if s_opts["origin"] is not None:
        c = np.asarray(from_context(s_opts["origin"], context), dtype=np.float64)
        p = replace(p, coordinates=np.asarray(p.coordinates) - c, left_edge=np.asarray(p.left_edge) - c,
                    right_edge=np.asarray(p.right_edge) - c, period=None)
    p = crop_particles(p, box_from_context(s_opts["box"], context), inp["smoothing_length"], s_opts["kernel_scale"])
    sets = getattr(data, "particle_sets", None)
    if sets is None:
        sets = data.particle_sets = {}
    sets[out_opts["particles"]] = p
    return data


def _filter_particles_validate(o, cfg):
    inp, s_opts, out_opts = o["input"], o["settings"], o["output"]
    def _is_this(s):
        return s.get("op") == "filter_particles" and step_options("filter_particles", s)["output"]["particles"] == out_opts["particles"]
    if cfg["loading"].get("type") != "particles" or _has_custom_fields(cfg, _is_this):
        return []
    available = _particle_fields(cfg)
    problems = [_not_loaded(cfg, inp[k], f"input.{k}") for k in ("where", "smoothing_length") if inp[k] and inp[k] not in available]
    if s_opts["kernel_scale"] != 1.0 and not inp["smoothing_length"]:
        problems.append("settings.kernel_scale needs \"input.smoothing_length\": the field it widens.")
    return problems


filter_particles.options = {
    "input": {
        "where": None,           # only particles where this (boolean) particle field is true
        "smoothing_length": None,   # box: keep a particle only if its whole kernel is inside (default: its centre)
    },
    "settings": {
        "origin": None,          # subtract this point from positions ([x, y, z] or "context:key")
        "box": None,             # {"center": [x, y, z] or "context:key", "size": L}
        "kernel_scale": 1.0,     # multiply the smoothing_length field of the set by this factor
    },
    "output": {
        "particles": "particles",   # name of the particle set (read by export particles "particles": ...)
    },
}
filter_particles.validate = _filter_particles_validate
register("op", "filter_particles")(filter_particles)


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
    inp, s_opts = options["input"], options["settings"]
    g = named_grid(data, inp["grid"])
    find = {k: s_opts[k] for k in ("sigma", "lambda_pct", "min_cluster_size")}
    for f in _as_list(inp["field"]):
        a = np.nan_to_num(np.asarray(g.fields[f], dtype=np.float64))
        if s_opts["smooth"]:
            a = gaussian_filter(a, s_opts["smooth"])
        floor = s_opts["min_height"] * float(a.max()) if a.size else 0.0
        g.fields[f"{f}_ridge"] = ridge_relative_field(a, max_distance=s_opts["max_distance"],
                                                      min_height=floor, **find).astype(np.float32)
        if s_opts["surface"]:
            mask = detect_ridges(a, **find)["mask"]
            chi, iso = poisson_chi(mask, normal_k=s_opts["normal_k"], grid_sigma=s_opts["grid_sigma"],
                                   isovalue_pct=s_opts["isovalue_pct"])
            g.fields[f"{f}_ridge_surface"] = chi - iso
    return data


def _ridges_validate(o, cfg):
    inp = o["input"]
    if not inp["field"]:
        return _unnamed(inp, "field")
    grid = inp["grid"]
    deposited = set()
    has_custom = False
    for step in cfg.get("calculation") or []:
        op_name = step.get("op")
        if op_name == "ridges":
            so = step_options("ridges", step)
            if so["input"]["grid"] == grid and so["input"]["field"] == inp["field"]:
                break
        if op_name == "deposit":
            so = step_options("deposit", step)
            if so["output"]["grid"] == grid:
                names = so["output"]["field"] or so["input"]["field"] or []
                deposited.update(_as_list(names))
        elif op_name not in _BUILTIN_OPS:
            has_custom = True
    if has_custom:
        return []
    if not deposited:
        return [no_grid(cfg, grid)]
    problems = []
    for f in _as_list(inp["field"]):
        if f not in deposited:
            problems.append(f"input.field {f!r} is not on grid {grid!r}; deposited: {sorted(deposited)}.")
    return problems


ridges.options = {
    "input": {
        "grid": "grid",          # grid made by "deposit"
        "field": None,           # field (or list) to find ridges in
    },
    "settings": {
        "smooth": 0.8,           # Gaussian smoothing (cells) first
        "sigma": 1.2,            # smoothing of the Hessian ridge finder
        "lambda_pct": 10,        # percentile of the Hessian eigenvalue that counts as a ridge (higher: more)
        "min_cluster_size": 250, # drop ridge pieces smaller than this (cells)
        "max_distance": 12.0,    # f_ridge is 0 further than this (cells) from any ridge
        "min_height": 1e-3,      # ignore ridges lower than this fraction of the field's maximum
        "surface": False,        # also make f_ridge_surface (isosurface at 0 = the ridge surface)
        "normal_k": 20, "grid_sigma": 1.5, "isovalue_pct": 50,   # surface: Poisson reconstruction
    },
    "output": {},
}
ridges.validate = _ridges_validate
register("op", "ridges")(ridges)


def _parse_quantile(value):
    """Parse a quantile string like 'p95' or 'p99.5' into a float percentile in (0, 100], or None."""
    if isinstance(value, str) and len(value) > 1 and value[0] in ("p", "P"):
        try:
            q = float(value[1:])
        except ValueError:
            return None
        if 0.0 < q <= 100.0:
            return q
    return None


def _validate_threshold(value, name="threshold", allow_context=False):
    """Return an error string if value is not None, 'auto', a number, a 'p<N>' quantile, or (if allowed) 'context:<key>'."""
    if value is None or value == "auto" or isinstance(value, (int, float)) and not isinstance(value, bool):
        return None
    if allow_context and isinstance(value, str) and value.startswith("context:") and len(value) > len("context:"):
        return None
    if _parse_quantile(value) is not None:
        return None
    if allow_context:
        return f"{name} {value!r} must be a number, \"auto\", a percentile like \"p95\" (0 < p <= 100), or \"context:<key>\"."
    return f"{name} {value!r} must be a number, \"auto\", or a percentile like \"p95\" (0 < p <= 100)."


def _auto_band_width(arr):
    """Derive a glass-band shell width from the data's range (~4% of [p1, p99])."""
    v = np.asarray(arr, dtype=np.float64).ravel()
    v = v[np.isfinite(v)]
    if v.size == 0:
        return 0.03
    pos = v[v > 0]
    sample = pos if pos.size > 0 else v
    lo, hi = float(np.percentile(sample, 1.0)), float(np.percentile(sample, 99.0))
    span = hi - lo if hi > lo else float(sample.max() - sample.min())
    w = 0.04 * (span if span > 0 else 1.0)
    return float(f"{w:.3g}")


def _resolve_band_level(arr, mode, level):
    """Resolve a glass-band level: explicit float, 'p<N>' quantile, or 'auto'/None."""
    if level is not None and level != "auto":
        q = _parse_quantile(level)
        if q is None:
            return float(level)
    else:
        if mode == "ridge":
            return 0.9
        q = 95.0
    v = np.asarray(arr, dtype=np.float64).ravel()
    v = v[np.isfinite(v)]
    if v.size == 0:
        return 0.5
    pos = v[v > 0]
    val = float(np.percentile(pos if pos.size > 0 else v, q))
    return float(f"{val:.3g}")


def bands(data, options, context):
    """
    Glass-shell band fields of a grid: each band lights one thin shell of one field
    ("contour": where the field == level; "ridge": where f_ridge from a "ridges" step ==
    level, i.e. at that fraction of the nearest ridge's height). ``level`` and ``width``
    may be omitted or set to "auto" (or a quantile like "p95") for automatic defaults.
    """
    import copy
    from scipy.ndimage import gaussian_filter
    from .field_ops import band_grid_name
    inp, s_opts, out_opts = options["input"], options["settings"], options["output"]
    g = named_grid(data, inp["grid"])
    arrays = {}
    for b in s_opts["bands"]:
        name = band_grid_name(b)
        if name in arrays:
            continue
        if b.get("mode", "contour") == "ridge":
            if name not in g.fields:
                raise KeyError(f"bands: a \"ridge\" band of {b['field']!r} needs {name!r}; add "
                               f"{{\"op\": \"ridges\", \"input\": {{\"field\": \"{b['field']}\"}}}} before \"bands\".")
            arrays[name] = np.asarray(g.fields[name], dtype=np.float32)
        elif b.get("mode", "contour") == "contour":
            a = np.nan_to_num(np.asarray(g.fields[b["field"]], dtype=np.float64))
            if s_opts["smooth"]:
                a = gaussian_filter(a, s_opts["smooth"])
            arrays[name] = a.astype(np.float32)
        else:
            raise ValueError(f"bands: mode {b.get('mode')!r}; use \"contour\" or \"ridge\".")
    grid_key = out_opts["grid"] or inp["grid"]
    cache = context.setdefault("auto_bands", {}) if context is not None else {}
    cached = cache.get(grid_key)
    layers = []
    for idx, b in enumerate(s_opts["bands"]):
        mode = b.get("mode", "contour")
        gname = band_grid_name(b)
        if cached is not None and idx < len(cached):
            level, width = cached[idx]
        else:
            level = _resolve_band_level(arrays[gname], mode, b.get("level"))
            width = b.get("width")
            if width is None or width == "auto":
                width = _auto_band_width(arrays[gname])
        layers.append(dict(b, grid=gname, level=float(level), width=float(width)))
    if cached is None:
        cache[grid_key] = [(l["level"], l["width"]) for l in layers]
    if s_opts["both_modes"]:
        for layer in layers:
            other = _other_form(g, layer, arrays, s_opts["smooth"])
            if other:
                layer["other"] = other
    out = copy.copy(g)
    out.fields, out.band_layers = arrays, layers
    data.grids[grid_key] = out
    return data


def _other_form(g, layer, arrays, smooth):
    """The contour form of a ridge band, or the ridge form of a contour band (None without a "ridges"
    step for its field), added to ``arrays``: {"mode", "level", "width", "grid"}. It starts at half
    of the field's maximum (contour) or at 0.9 of the local peak (ridge), with the band's own width."""
    from scipy.ndimage import gaussian_filter
    from .field_ops import band_grid_name
    f = layer["field"]
    mode = "contour" if layer.get("mode", "contour") == "ridge" else "ridge"
    name = band_grid_name({"field": f, "mode": mode})
    if name not in g.fields:
        return None
    if name not in arrays:
        a = np.nan_to_num(np.asarray(g.fields[name], dtype=np.float64))
        if mode == "contour" and smooth:
            a = gaussian_filter(a, smooth)
        arrays[name] = a.astype(np.float32)
    level = 0.9 if mode == "ridge" else float(f"{0.5 * float(arrays[name].max()):.2g}")
    return {"mode": mode, "level": level, "width": layer["width"], "grid": name}


def _grid_fields_from_steps(cfg, grid, stop_fn=None):
    """Return (fields_set, has_custom) on `grid` produced by calculation steps before `stop_fn(step)`."""
    fields = set()
    has_custom = False
    for step in cfg.get("calculation") or []:
        if stop_fn and stop_fn(step):
            break
        op_name = step.get("op")
        if op_name == "deposit":
            so = step_options("deposit", step)
            if so["output"]["grid"] == grid:
                names = so["output"]["field"] or so["input"]["field"] or []
                fields.update(_as_list(names))
        elif op_name == "ridges":
            so = step_options("ridges", step)
            if so["input"]["grid"] == grid:
                for f in _as_list(so["input"]["field"] or []):
                    fields.add(f"{f}_ridge")
                    if so["settings"]["surface"]:
                        fields.add(f"{f}_ridge_surface")
        elif op_name == "bands":
            so = step_options("bands", step)
            if (so["output"]["grid"] or so["input"]["grid"]) == grid:
                band_fields = set()
                for b in so["settings"]["bands"] or []:
                    if isinstance(b, dict) and "field" in b:
                        names = {b["field"], f"{b['field']}_ridge"}
                        own = f"{b['field']}_ridge" if b.get("mode", "contour") == "ridge" else b["field"]
                        band_fields |= (names & fields) | {own} if so["settings"]["both_modes"] else {own}
                fields = band_fields
        elif op_name not in _BUILTIN_OPS:
            has_custom = True
    return fields, has_custom


def _bands_validate(o, cfg):
    inp, s_opts = o["input"], o["settings"]
    grid = inp["grid"]
    deposited = set()
    ridged = set()
    has_custom = False
    for step in cfg.get("calculation") or []:
        op_name = step.get("op")
        if op_name == "bands":
            so = step_options("bands", step)
            if so["input"]["grid"] == grid and so["settings"]["bands"] == s_opts["bands"]:
                break
        if op_name == "deposit":
            so = step_options("deposit", step)
            if so["output"]["grid"] == grid:
                names = so["output"]["field"] or so["input"]["field"] or []
                deposited.update(_as_list(names))
        elif op_name == "ridges":
            so = step_options("ridges", step)
            if so["input"]["grid"] == grid:
                ridged.update(_as_list(so["input"]["field"] or []))
        elif op_name not in _BUILTIN_OPS:
            has_custom = True
    if has_custom:
        return []
    if not deposited:
        return [no_grid(cfg, grid)]
    problems = []
    for b in s_opts["bands"] or []:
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
        err = _validate_threshold(b.get("level"), "band level")
        if err:
            problems.append(err)
        w = b.get("width")
        if w is not None and w != "auto" and not (isinstance(w, (int, float)) and not isinstance(w, bool) and w > 0):
            problems.append(f"band width {w!r} must be a positive number or \"auto\".")
    return problems


bands.options = {
    "input": {
        "grid": "grid",          # grid made by "deposit"
    },
    "settings": {
        "bands": [],             # [{"field", "mode": "contour" | "ridge", "level", "width"}]
        "smooth": 0.8,           # contour bands: Gaussian smoothing (cells) first
        "both_modes": False,     # keep each field as contour and as ridge, so the viewer can switch
    },
    "output": {
        "grid": None,            # name of the band grid (default: replace the fields of "input.grid")
    },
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
    from ..load.volume_data import data_bounds
    from .field_ops import grid_to_surface
    from .surface import drop_faces_inside, merge_surfaces
    inp, s_opts, out_opts = options["input"], options["settings"], options["output"]
    src = grid_or_data(data, inp["grid"], "isosurface")
    field, threshold = inp["field"], from_context(s_opts["threshold"], context)
    q_thresh = _parse_quantile(threshold)
    if threshold is None or threshold == "auto" or q_thresh is not None:
        pct = q_thresh if q_thresh is not None else s_opts["percentile"]
        cache = context.setdefault("auto_thresholds", {}) if context is not None else {}
        key = f"{out_opts['surface']}:{inp['grid'] or ''}:{field}:p{pct:g}"
        if key in cache:
            threshold = cache[key]
        else:
            threshold = _auto_threshold(src, field, pct)
            if threshold is None:
                logger.warning(f"  isosurface: no finite values for {field!r}; skipping")
                if getattr(data, "surfaces", None) is None:
                    data.surfaces = {}
                data.surfaces[out_opts["surface"]] = None
                return data
            cache[key] = threshold
            logger.info(f"  isosurface: automatic threshold for {field!r} (p{pct:g}) = {threshold:.6g}")
    if hasattr(src, "levels"):
        if inp["attributes"]:
            raise ValueError("isosurface: \"input.attributes\" need a uniform grid (a \"deposit\" grid).")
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
        if surface is not None and inp["attributes"]:
            surface = _sample_attributes(surface, src, inp["attributes"])
    if surface is None:
        logger.warning(f"  isosurface: no surface of {field!r} at {threshold}")
    else:
        surface.bounds = data_bounds(src)       # the grid's box, for export.space
        surface.threshold = float(threshold)
    if getattr(data, "surfaces", None) is None:
        data.surfaces = {}
    data.surfaces[out_opts["surface"]] = surface
    return data


def _isosurface_validate(o, cfg):
    inp, s_opts, out_opts = o["input"], o["settings"], o["output"]
    problems = _unnamed(inp, "field")
    if problems:
        return problems
    if s_opts["threshold"] is None:
        pct = s_opts["percentile"]
        if not isinstance(pct, (int, float)) or not (0 < float(pct) < 100):
            problems.append(f"settings.percentile must be between 0 and 100, not {pct!r}")
    grid = inp["grid"]
    field = inp["field"]
    err = _validate_threshold(s_opts.get("threshold"), "settings.threshold", allow_context=True)
    if err:
        problems.append(err)
    attrs = inp["attributes"] or {}
    def stop(s):
        if s.get("op") != "isosurface":
            return False
        so = step_options("isosurface", s)
        return (so["input"]["grid"] == grid and so["input"]["field"] == field
                and so["output"]["surface"] == out_opts["surface"])
    if grid is None:
        if cfg["loading"].get("type") == "volume":
            has_custom = False
            for step in cfg.get("calculation") or []:
                if stop(step):
                    break
                if step.get("op") not in _BUILTIN_OPS:
                    has_custom = True
            if not has_custom:
                loaded = _as_list(cfg["loading"].get("fields") or [])
                available = set(loaded)
                if field not in available:
                    problems.append(f"input.field {field!r} is not in loading.fields; loaded: {loaded}. Add it to loading.fields.")
                for aname, spec in attrs.items():
                    af = spec if isinstance(spec, str) else (spec.get("field") if isinstance(spec, dict) else None)
                    if af and af not in available:
                        problems.append(f"input.attributes {aname!r} field {af!r} is not in loading.fields; loaded: {loaded}.")
    else:
        grid_fields, has_custom = _grid_fields_from_steps(cfg, grid, stop_fn=stop)
        if not has_custom:
            if not grid_fields:
                problems.append(no_grid(cfg, grid))
            else:
                if field not in grid_fields:
                    problems.append(f"input.field {field!r} is not on grid {grid!r}; available: {sorted(grid_fields)}.")
                for aname, spec in attrs.items():
                    af = spec if isinstance(spec, str) else (spec.get("field") if isinstance(spec, dict) else None)
                    if af and af not in grid_fields:
                        problems.append(f"input.attributes {aname!r} field {af!r} is not on grid {grid!r}; available: {sorted(grid_fields)}.")
    return problems


isosurface.options = {
    "input": {
        "grid": None,            # a grid made by "deposit" (default: the loaded grids)
        "field": None,           # field whose surface is taken
        "attributes": {},        # uniform grid: per-vertex values sampled from grid fields,
                                 # {name: field} or {name: {"field": f, "inward": cells}}
    },
    "settings": {
        "threshold": None,       # surface value in linear units, "auto", "p<N>", or "context:<key>" (None = automatic from percentile)
        "percentile": 95.0,      # used when threshold is None (percentile of positive finite values)
    },
    "output": {
        "surface": "surface",    # name of the mesh, for the "surface" export object
    },
}
isosurface.validate = _isosurface_validate
register("op", "isosurface")(isosurface)


# ==================================================================
# field_lines
# ==================================================================

def _resolve_field_lines_fields(o, loaded):
    """Return (B, V, rho, problems) against the list of `loaded` field names."""
    inp, s_opts = o["input"], o["settings"]
    problems = []
    loaded_list = list(loaded)
    loaded_set = set(loaded_list)

    def _check_triple(opt_name, required):
        val = inp.get(opt_name)
        if val is None:
            if not required:
                return None
            problems.append(f"input.{opt_name} is missing: name its 3 fields, e.g. [\"{opt_name}_x\", \"{opt_name}_y\", \"{opt_name}_z\"].")
            return None
        if not isinstance(val, (list, tuple)) or len(val) != 3 or not all(isinstance(x, str) for x in val):
            problems.append(f"input.{opt_name} must be a list of 3 field names, not {val!r}")
            return None
        for f in val:
            if f not in loaded_set:
                problems.append(f"input.{opt_name} names \"{f}\" which is not in loading.fields; "
                                f"loaded: {loaded_list}. Add it to loading.fields.")
        return list(val)

    B = _check_triple("magnetic_field", required=True)
    V = _check_triple("velocity", required=bool(s_opts["track"]))
    rho = inp["density"]
    if not isinstance(rho, str) or not rho:
        problems.append(f"input.density must be the name of a loaded field, not {rho!r}")
    elif rho not in loaded_set:
        problems.append(f"input.density names \"{rho}\" which is not in loading.fields; "
                        f"loaded: {loaded_list}. Add it to loading.fields.")
    return B, V, rho, problems


def field_lines(data, options, context):
    """Magnetic field lines of the snapshot: one pool of ``n_lines`` lines over all scales, from the whole
    box down to the finest AMR level, each with its r_scale (closest approach to the densest cell) and logB.
    Reads the loaded AMR 'levels' grids (magnetic_field, density, and velocity when "track" is true).
    With "track" the same lines are followed from snapshot to snapshot: their seeds move with the gas
    velocity. The lines go to data.lines[<output.lines>]."""
    from .field_lines import LevelField, UnifiedLineTracker, trace_unified
    if not hasattr(data, "levels") or getattr(data, "layout", None) != "levels":
        raise ValueError("field_lines needs the volume loader with layout=\"levels\".")
    s_opts, out_opts = options["settings"], options["output"]
    first_block = next(iter(data.levels.values())).blocks[0]
    loaded = list(first_block.fields.keys())
    B, V, rho, problems = _resolve_field_lines_fields(options, loaded)
    if problems:
        raise ValueError("field_lines: " + "; ".join(problems))
    F = LevelField(data, B, V if s_opts["track"] else None, rho, time=getattr(data, "time", 0.0))
    if s_opts["track"]:
        trackers = context.setdefault("_line_trackers", {})
        if out_opts["lines"] not in trackers:
            tr = UnifiedLineTracker(
                n_lines=s_opts["n_lines"], seed=s_opts["seed"],
                npts=s_opts["points_per_line"], max_jump=s_opts["max_jump"],
                log=logger.info,
            )
            _maybe_restore_tracker(tr, options, B, V, rho, context)
            trackers[out_opts["lines"]] = tr
        fr, gap = trackers[out_opts["lines"]].step(F)
        lines = dict(time=fr["time"], core=fr["core"], sets={})
        for name, d in fr["sets"].items():
            L, n = d["points"].shape[:2]
            lines["sets"][name] = dict(
                points=d["points"].reshape(-1, 3), offsets=np.arange(L + 1) * n,
                bmag=d["bmag"].reshape(-1), ids=d["ids"], new=d["new"],
                r_scale=d["r_scale"], logB=d["logB"],
                centre=d["centre"], R=d["R"], gap=gap,
            )
    else:
        lines = trace_unified(F, n_lines=s_opts["n_lines"], seed=s_opts["seed"],
                              npts=s_opts["points_per_line"])
    lines["bounds"] = (F.lo, F.hi)          # the data box, for export.space
    if getattr(data, "lines", None) is None:
        data.lines = {}
    data.lines[out_opts["lines"]] = lines
    return data


def _maybe_restore_tracker(tracker, options, B, V, rho, context):
    """If resuming (--resume), restore `tracker` from the last exported HDF5 frame + its velocity field."""
    name = options["output"]["lines"]
    res = (context or {}).get("_resume_lines", {}).get(name)
    if not res:
        return
    from .field_lines import LevelField
    prev_data = res["load_prev"]()
    prev_F = LevelField(prev_data, B, V, rho, time=getattr(prev_data, "time", res["frame_dict"]["time"]))
    tracker.restore_from_frame(res["frame_dict"], prev_F, k=res["k"])
    logger.info(f"field_lines: resumed '{name}' from frame {res['frame_num']}")


def _field_lines_validate(o, cfg):
    problems = []
    loading = cfg["loading"]
    if loading.get("type") != "volume":
        problems.append("field_lines needs the \"volume\" loader with layout \"levels\"")
    elif loading.get("layout") == "blocks":
        problems.append("field_lines needs loading.layout \"levels\" (not \"blocks\")")
    else:
        loaded = _as_list(loading.get("fields") or [])
        _, _, _, field_problems = _resolve_field_lines_fields(o, loaded)
        problems.extend(field_problems)
    if o["settings"]["track"]:
        if cfg["export"].get("workers", 1) > 1:
            problems.append("tracked lines follow the snapshots in order: set export.workers to 1")
    return problems


field_lines.options = {
    "input": {
        "magnetic_field": None,  # 3 loaded fields, e.g. ["magnetic_field_x", "magnetic_field_y", "magnetic_field_z"]
        "velocity": None,        # 3 loaded fields; needed when track is true
        "density": None,         # loaded field used for the core and the dense seeds
    },
    "settings": {
        "n_lines": 200,          # number of field lines, shared by all scales
        "track": True,           # follow the same lines over time (seeds move with the gas); false: new lines per snapshot
        "points_per_line": 96,   # tracked lines: every line resampled to this many points
        "max_jump": 0.25,        # tracked lines: replace a line that moved further than this x its own size (1/4 of its
                                 # length) from where the gas carried it
        "seed": 1,               # random seed of the seeding
    },
    "output": {
        "lines": "field_lines",  # name of the line data, for the "lines" export object
    },
}
field_lines.validate = _field_lines_validate
field_lines.needs_every_snapshot = lambda o: bool(o["settings"]["track"])      # each snapshot continues the lines of the last
register("op", "field_lines")(field_lines)
