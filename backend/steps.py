"""
The general plugins that ship with AstroCanvas (see pipeline.py for how plugins work).

loader   volume      yt AMR or uniform grid data -> FieldHierarchy
         particles   yt SPH particles            -> SPHParticleData
op       deposit     particle field(s) -> a named grid (data.grids), for export objects to use

Plugins tied to one code or material (SWIFT CHIMES species, ANEOS phases) are in
backend/plugin/; a pipeline.json names them under "plugins" by file name.

object   volume      -> <name>/<name>_NNNN.vdb   (grids as they are, or particles deposited on a grid)
         surface     -> <name>/<name>_NNNN.h5    (isosurface or ridge surface)
         particles   -> <name>/<name>_NNNN.h5    (selected particles)

Every export object writes its own file per frame, named after the object.
"""

import copy
import logging
import os

import numpy as np

from .pipeline import register
from .calculate.field_ops import crop_particles, merge_surfaces, drop_faces_inside

logger = logging.getLogger("astrocanvas")


def _yt_load(path, options):
    import yt
    yt.set_log_level(40)
    return yt.load(path, **(options.get("yt") or {}))


def _base_dir(cfg):
    return os.path.dirname(cfg["export"]["output"]["dir"].rstrip(os.sep))


# ==================================================================
# Loaders
# ==================================================================

def load_volume_snapshot(path, options, cfg, context):
    """AMR or uniform grid snapshot -> FieldHierarchy (with .time in code units)."""
    from .load.volume_data import load_volume
    ds = _yt_load(path, options)
    hierarchy = load_volume(ds, vtype=options["vtype"], fields=options["fields"], levels=options["levels"],
                            object_name=cfg["snapshot"]["name"], layout=options["layout"])
    hierarchy.time = float(ds.current_time.to("code_time").value)
    return hierarchy


load_volume_snapshot.options = {
    "fields": ["density"],   # yt field names (of field type vtype)
    "vtype": "gas",          # yt field type
    "layout": "auto",        # "levels": one complete grid per AMR level; "blocks": the code's blocks
    "levels": None,          # only these refinement levels (default all)
    "yt": {},                # extra arguments for yt.load, e.g. {"units_override": {...}}
}
register("loader", "volume")(load_volume_snapshot)


def load_particle_snapshot(path, options, cfg, context):
    """SPH particle snapshot -> SPHParticleData (fields from "fields" plus "derived")."""
    from .load.particle_data import load_particles, resolve_ptype
    from .pipeline import _derived_getters
    ds = _yt_load(path, options)
    ptypes = sorted({t for t, _ in ds.field_list})
    ptype = resolve_ptype(ds, options["ptype"])
    if ptype not in ptypes:
        from .snapshot_loop import ConfigError
        raise ConfigError(f"load.ptype {options['ptype']!r} is not in {os.path.basename(path)}; "
                          f"its particle/field types are {ptypes}")
    fields = list(options["fields"] or [])
    getters = _derived_getters(cfg, ds) if options.get("derived") else {}
    if getters:
        # plain names are read by a getter too, so one dict carries everything
        spec = {f: (lambda data=None, f=f: data[ptype, f].to_value()) for f in fields}
        spec.update(getters)
    else:
        spec = fields or None
    return load_particles(ds, ptype=ptype, fields=spec)


load_particle_snapshot.options = {
    "fields": [],            # extra particle fields to read (coordinates, smoothing lengths,
                             # masses and densities are always read)
    "ptype": "PartType0",    # yt particle type; "gas" = the dataset's SPH type (any code)
    "derived": [],           # field getters built from the first snapshot by a "derived"
                             # plugin, e.g. [{"type": "species_fraction", "element": "N"}]
                             # (backend/plugin/swift_chimes_species.py)
    "yt": {},
}
register("loader", "particles")(load_particle_snapshot)


# ==================================================================
# Ops
# ==================================================================

def _is_particles(data):
    return hasattr(data, "smoothing_lengths")


def from_context(value, context):
    """"context:key" -> context[key] (a value a setup plugin returned); anything else as it is."""
    if isinstance(value, str) and value.startswith("context:"):
        return (context or {})[value.split(":", 1)[1]]
    return value


def _box(box, context):
    """An object's "box" with a "context:key" centre replaced by the value a "once" step returned."""
    if not box:
        return box
    return dict(box, center=from_context(box.get("center", [0.0, 0.0, 0.0]), context))


def deposit(data, options, context):
    """
    Particle field(s) -> fields of the named grid ``data.grids[grid]``, which export objects then
    write ({"type": "volume", "grid": ...}, {"type": "surface", "grid": ...}). The first
    deposit into a grid sets its box and res; later ones add fields on the same cells.
    """
    from scipy.ndimage import gaussian_filter
    from .calculate.sph_to_grid import sph_to_grid
    if not _is_particles(data):
        raise ValueError("deposit needs the particles loader.")
    grids = getattr(data, "grids", None)
    if grids is None:
        grids = data.grids = {}
    fields = options["field"] if isinstance(options["field"], list) else [options["field"]]
    names = options["as"] or fields
    names = names if isinstance(names, list) else [names]
    if len(names) != len(fields):
        raise ValueError(f"deposit: \"as\" needs one name per field ({fields}).")
    box = options["box"]
    if box:
        box = dict(box, center=from_context(box.get("center", [0.0, 0.0, 0.0]), context))
    old = grids.get(options["grid"])
    res = options["res"]
    if old is not None:
        box, res = old.box, old.res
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
    "grid": "grid",          # name of the grid; layers use it with "grid"
    "field": "density",      # particle field (or list) to deposit
    "as": None,              # name(s) on the grid (default: the particle field names)
    "intensive": True,       # kernel-weighted average (True) or per-volume deposit of an extensive field
    "res": 256,              # cells per side (first deposit into the grid)
    "box": None,             # {"center": [x, y, z] or "context:key", "size": L} (first deposit)
    "kernel_scale": 1.0,     # widen every kernel by this factor
    "where": None,           # only particles where this (boolean) particle field is true
    "blur": 0.0,             # Gaussian blur, in cells
    "scale": 1.0,            # multiply the values (number or "context:key"), e.g. a unit factor
}
register("op", "deposit")(deposit)


def ridges(data, options, context):
    """
    Ridge detection on fields of a grid, shared by the volume and the surface objects.
    For each field f it adds ``f_ridge``: f / height of the nearest ridge (0.9 = 90 % of the
    local peak; a "ridge" band uses it), and with ``surface`` also ``f_ridge_surface``, whose
    isosurface at 0 is the ridge surface ({"type": "surface", "field": "f_ridge_surface",
    "threshold": 0}).
    """
    from scipy.ndimage import gaussian_filter
    from .calculate.field_ops import ridge_relative_field, detect_ridges, poisson_chi
    g = _named_grid(data, options["grid"])
    fields = options["field"] if isinstance(options["field"], list) else [options["field"]]
    find = {k: options[k] for k in ("sigma", "lambda_pct", "min_cluster_size")}
    for f in fields:
        a = np.nan_to_num(np.asarray(g.fields[f], dtype=np.float64))
        if options["smooth"]:
            a = gaussian_filter(a, options["smooth"])
        g.fields[f"{f}_ridge"] = ridge_relative_field(a, max_distance=options["max_distance"],
                                                      min_height=options["min_height"], **find).astype(np.float32)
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
    "min_height": 1e-3,      # ridges lower than this are ignored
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
    from scipy.ndimage import gaussian_filter
    from .export.vdb import space_transform, data_bounds
    from .calculate.field_ops import band_grid_name, band_gradient_fields, band_gradient_name, band_crossings
    g = _named_grid(data, options["grid"])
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


def field_lines(data, options, context):
    """Magnetic field lines of the snapshot, in line sets (each a sphere of radius R about the origin or
    the densest cell). With "track" the same lines are followed from snapshot to snapshot: their seeds move
    with the gas velocity, so the B field and velocity (yt fields magnetic_field_*, velocity_*) must be in
    the snapshots. The lines go to data.lines[<as>], for a "lines" export object."""
    from .calculate.field_lines import LineTracker, trace_line_sets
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
    if not hasattr(data, "lines") or data.lines is None:
        data.lines = {}
    data.lines[options["as"]] = lines
    return data


def _gap_summary(t0, t1, name, g):
    from .calculate.field_lines import gap_report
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


# ==================================================================
# Export objects: they only write what the calculation made
# ==================================================================


def _grid_or_data(data, o, kind):
    """The object's named grid, or the loaded grids themselves (volume loader)."""
    if o["grid"]:
        return _named_grid(data, o["grid"])
    if _is_particles(data):
        raise ValueError(f"A {kind} object of particle data needs \"grid\": put the particles on a grid "
                         f"with a \"deposit\" step under calculation first.")
    return data


def _named_grid(data, name):
    """A grid made by "deposit", with the snapshot time and its box for the sidecar."""
    grids = getattr(data, "grids", {}) or {}
    if name not in grids:
        raise KeyError(f"No grid {name!r}; grids made by \"deposit\": {sorted(grids)}.")
    g = grids[name]
    g.time = data.time
    g.extra = {"time": float(data.time)}
    if g.box:
        g.extra.update(center=np.asarray(g.box["center"], dtype=float).tolist(), box=float(g.box["size"]))
    return g


def _file_path(cfg, name, frame):
    """<output>/<name>/<name>_NNNN.h5: one file per object and frame."""
    return os.path.join(cfg["export"]["output"]["dir"], name, f"{name}_{frame:04d}.h5")


def _save_object(path, name, obj):
    from .export.h5 import save
    os.makedirs(os.path.dirname(path), exist_ok=True)
    save(path, {name: obj}, mode="w")


def _units_of(data, fields):
    """Unit strings of the written fields, where the loader knows them."""
    if hasattr(data, "field_units"):
        return {f: str(u) for f, u in (data.field_units or {}).items() if f in fields}
    return {}


BAND_KEYS = ("levels", "count", "width", "cmap", "cmap_range", "amplitude")


def emission_bands(spec):
    """Check the optional "emission_bands" of a volume export object: any of levels, count,
    width, cmap, cmap_range, amplitude {base, slope}. Missing keys are filled in automatically
    from the data by backend.export.vdb.read_emission_bands, so none is needed."""
    if not isinstance(spec, dict):
        raise TypeError("give a dict with any of " + ", ".join(BAND_KEYS))
    out = {k: v for k, v in spec.items() if not k.startswith("_")}
    unknown = set(out) - set(BAND_KEYS)
    if unknown:
        raise KeyError(f"unknown keys {sorted(unknown)}")
    if "levels" in out:
        out["levels"] = [float(v) for v in out["levels"]]
        if not out["levels"]:
            raise ValueError("levels is empty")
    if "cmap_range" in out and not out["cmap_range"][0] < out["cmap_range"][1]:
        raise ValueError(f"cmap_range {out['cmap_range']} must go from low to high")
    if set(out.get("amplitude", {})) - {"base", "slope"}:
        raise KeyError("amplitude takes base and slope")
    return out


def value_distribution(grid, field, log, bins=64):
    """min, max, percentiles and a histogram of the values a volume object writes (log10 with
    log), over every block. Stored in each sidecar as extra.distribution: a preview of the data,
    and what the automatic emission band levels are computed from."""
    blocks = [b for lev in grid.levels.values() for b in lev.blocks] if hasattr(grid, "levels") else [grid]
    vals = [np.asarray(b.fields[field], dtype=np.float64).ravel() for b in blocks if field in getattr(b, "fields", {})]
    if not vals:
        return None
    v = np.concatenate(vals)
    if log:
        v = np.log10(v[v > 0])
    v = v[np.isfinite(v)]
    if v.size == 0:
        return None
    q = [0.1, 1, 5, 25, 50, 75, 95, 99, 99.9]
    counts, edges = np.histogram(v, bins=bins)
    r = lambda x: round(float(x), 4)
    return {"field": field, "log": bool(log), "min": r(v.min()), "max": r(v.max()),
            "percentiles": {str(k): r(x) for k, x in zip(q, np.percentile(v, q))},
            "histogram": {"edges": [r(e) for e in edges], "counts": counts.tolist()}}


class VolumeObject:
    """Grids -> <name>/<name>_NNNN.vdb per frame (one file per AMR level with split "levels")."""
    kind = "volume"
    interpolable = True
    options = {
        "grid": None,            # a grid made by "deposit" / "bands" (default: the loaded grids)
        "fields": None,          # fields to write (default: every field of the grid)
        "log": False,            # write log10 of the values
        "background": None,      # value outside the data: a number or {field: number} (default: min - 1)
        "half_float": False,     # 16-bit floats, about 1/3 of the file size
        "npz": False,            # also write each .vdb's arrays as .npz (for the web viewer without openvdb)
        "split": None,           # AMR: "single" (every block a grid in one file) or "levels" (one file
                                 # per level); default "levels" for loading layout "levels", else "single"
        "core_field": None,      # split "levels": field whose peak is the "core" (default: first field)
        "emission_bands": None,  # optional: fix some of the shader bands (levels, count, width, cmap, cmap_range,
                                 # amplitude); the rest are automatic from the data (see emission_bands)
    }

    @staticmethod
    def validate(o, cfg):
        if o["split"] not in (None, "single", "levels"):
            return [f"split must be \"single\" or \"levels\", not {o['split']!r}"]
        if o["emission_bands"] is not None:
            try:
                emission_bands(o["emission_bands"])
            except (KeyError, TypeError, ValueError) as e:
                return [f"emission_bands: {e}"]
        return []

    def prepare(self, data, o, cfg, context):
        return _grid_or_data(data, o, "volume")

    def write(self, grid, name, frame, o, cfg, context):
        from .export.vdb import write_volume
        from .export.vdb import read_vdb_metadata
        fields, log, background = o["fields"], o["log"], o["background"]
        extra = dict(getattr(grid, "extra", None) or {})
        if getattr(grid, "band_layers", None):     # a grid made by "bands"
            log, background = False, 0.0
            extra.update(layout="glass_bands", layers=grid.band_layers)
        if o["emission_bands"] is not None:
            extra["emission_bands"] = emission_bands(o["emission_bands"])
        if not getattr(grid, "band_layers", None):
            names = fields if isinstance(fields, list) else ([fields] if fields else list(getattr(grid, "field_units", {}) or []))
            if not names and hasattr(grid, "levels"):
                names = list(next(iter(grid.levels.values())).blocks[0].fields)
            elif not names and hasattr(grid, "fields"):
                names = list(grid.fields)
            field = o["core_field"] or (names[0] if names else None)
            dist = value_distribution(grid, field, log) if field else None
            if dist:
                extra["distribution"] = dist
        split = o["split"] or ("levels" if getattr(grid, "layout", None) == "levels" else "single")
        units = _units_of(grid, fields or getattr(grid, "field_units", {}) or [])
        sidecars = write_volume(grid, os.path.join(cfg["export"]["output"]["dir"], name), frame=frame, fields=fields,
                                log=log, space=cfg["export"]["space"], split=split,
                                half_float=o["half_float"], npz=o["npz"], object_name=name,
                                units=units, core_field=o["core_field"], background=background,
                                extra=extra or None)
        ranges, core = {}, None
        for sc in sidecars:
            meta = read_vdb_metadata(sc[:-len(".json")])
            for g in meta["grids"]:
                lo, hi = g["range"]
                r = ranges.setdefault(g["name"], [lo, hi])
                r[0], r[1] = min(r[0], lo), max(r[1], hi)
            core = core or (meta.get("extra") or {}).get("core")
        facts = {"ranges": ranges}
        if core:
            facts["core"] = core
        return {"files": [sc[:-len(".json")] for sc in sidecars], "facts": facts}


register("object", "volume")(VolumeObject)


def _to_world(points, data, space):
    from .export.vdb import space_transform, data_bounds
    s, shift = space_transform(*data_bounds(data), space)
    return (np.asarray(points, dtype=np.float64) + shift) * s


class SurfaceObject:
    """Isosurface of one field -> <name>/<name>_NNNN.h5 per frame; normals point outward
    (from high values to low)."""
    kind = "surface"
    interpolable = True
    options = {
        "grid": None,            # a grid made by "deposit" (default: the loaded grids)
        "field": "density",
        "threshold": None,       # isosurface value, in the field's own (linear) units
        "attributes": {},        # uniform grid: per-vertex values sampled from grid fields,
                                 # {name: field} or {name: {"field": f, "inward": cells}}
    }

    @staticmethod
    def validate(o, cfg):
        if o["threshold"] is None:
            return ["an isosurface needs a \"threshold\" (one value for every frame)"]
        return []

    def prepare(self, data, o, cfg, context):
        return _grid_or_data(data, o, "surface")

    @staticmethod
    def _decorate(surface, block, o):
        """Vertex attributes sampled from the grid's fields, and the face winding."""
        from scipy.ndimage import map_coordinates
        if o["attributes"]:
            le, re = np.asarray(block.left_edge, float), np.asarray(block.right_edge, float)
            first = next(iter(block.fields.values()))
            cell = (re - le) / np.asarray(np.shape(first)[:3])
            idx = (np.asarray(surface.vertices) - le) / cell - 0.5          # world -> voxel index
            attrs = dict(surface.attributes or {})
            for aname, spec in o["attributes"].items():
                spec = {"field": spec} if isinstance(spec, str) else spec
                at = idx - float(spec.get("inward", 0.0)) * np.asarray(surface.normals)
                attrs[aname] = map_coordinates(block.fields[spec["field"]], at.T, order=1,
                                               mode="nearest").astype(np.float32)
            surface.attributes = attrs
        return surface

    def _extract(self, block, o):
        from .calculate.field_ops import grid_to_surface
        if o["field"] not in block.fields:
            return None
        s = grid_to_surface(block, threshold=o["threshold"], field=o["field"], center=False, scale=1.0,
                            plot_surface=False)
        if s is not None:      # marching cubes winds faces inward for "high inside": turn them outward
            s.faces = np.ascontiguousarray(np.asarray(s.faces)[:, ::-1])
        return s

    def write(self, data, name, frame, o, cfg, context):
        if hasattr(data, "levels"):
            level_ids = sorted(data.levels)
            parts = []
            for k, level in enumerate(level_ids):
                for block in data.levels[level].blocks:
                    s = self._extract(block, o)
                    if s is None:
                        continue
                    if data.layout == "levels" and k + 1 < len(level_ids):
                        child = data.levels[level_ids[k + 1]].blocks[0]
                        s = drop_faces_inside(s, child.left_edge, child.right_edge)
                    parts.append(s)
            surface = merge_surfaces(parts) if parts else None
        else:
            surface = self._extract(data, o)
            if surface is not None:
                surface = self._decorate(surface, data, o)
        path = _file_path(cfg, name, frame)
        if surface is None:
            logger.warning(f"  Frame {frame}: no surface for {name!r} at threshold {o['threshold']}")
            return {"files": [], "facts": {"vertices": 0}}
        surface.vertices = _to_world(surface.vertices, data, cfg["export"]["space"])
        _save_object(path, name, surface)
        return {"files": [path], "facts": {"vertices": int(len(surface.vertices)), "threshold": o["threshold"]}}


register("object", "surface")(SurfaceObject)


class ParticlesObject:
    """Particles (positions in world units, chosen fields) -> <name>/<name>_NNNN.h5 per frame."""
    kind = "points"
    interpolable = False      # particles differ in number and order between snapshots
    options = {
        "fields": None,          # particle fields to write (default: all)
        "where": None,           # only particles where this (boolean) particle field is true
        "origin": None,          # subtract this point from the positions ([x, y, z] or "context:key")
        "box": None, "kernel_scale": 1.0,   # keep only particles inside the box (as in "volume")
    }

    def prepare(self, data, o, cfg, context):
        from .load.particle_data import SPHParticleData
        if not _is_particles(data):
            raise ValueError("The particles object needs the particles loader.")
        p = data
        if o["where"]:
            p = p.filter(np.asarray(p.fields[o["where"]], dtype=bool))
        if o["origin"] is not None:
            c = np.asarray(from_context(o["origin"], context), dtype=np.float64)
            p = SPHParticleData(coordinates=np.asarray(p.coordinates) - c, smoothing_lengths=p.smoothing_lengths,
                                masses=p.masses, densities=p.densities, fields=p.fields, time=p.time, units=p.units,
                                left_edge=np.asarray(p.left_edge) - c, right_edge=np.asarray(p.right_edge) - c)
        p = crop_particles(p, _box(o["box"], context), o["kernel_scale"])
        if o["fields"] is not None:
            p.fields = type(p.fields)(data={f: p.fields[f] for f in o["fields"]})
        return p

    def write(self, p, name, frame, o, cfg, context):
        from .load.particle_data import SPHParticleData
        out = SPHParticleData(coordinates=_to_world(p.coordinates, p, cfg["export"]["space"]),
                              smoothing_lengths=p.smoothing_lengths, masses=p.masses, densities=p.densities,
                              fields=p.fields, time=p.time, units=p.units,
                              left_edge=p.left_edge, right_edge=p.right_edge)
        path = _file_path(cfg, name, frame)
        _save_object(path, name, out)
        return {"files": [path], "facts": {"count": int(p.N)}}


register("object", "particles")(ParticlesObject)


class LinesObject:
    """Field lines made by a "field_lines" step -> <name>/<name>_NNNN.h5 per frame (backend/export/lines.py)."""
    kind = "lines"
    interpolable = False      # lines differ in number between snapshots
    options = {
        "lines": None,           # which field_lines result ("as" of the step; default: the only one)
    }

    def prepare(self, data, o, cfg, context):
        lines = getattr(data, "lines", None) or {}
        if not lines:
            raise ValueError("The lines object needs a \"field_lines\" step under calculation.")
        if o["lines"] is None and len(lines) > 1:
            raise ValueError(f"Several field_lines results {sorted(lines)}: say which with \"lines\".")
        return lines[o["lines"] or next(iter(lines))]

    def write(self, lines, name, frame, o, cfg, context):
        from .export.lines import write_lines
        path = os.path.join(cfg["export"]["output"]["dir"], name, f"{name}_{frame:04d}.h5")
        write_lines(path, lines)
        facts = {}
        for s, d in lines["sets"].items():
            f = {"lines": int(len(d["offsets"]) - 1)}
            if d.get("new") is not None:
                f["new"] = int(np.sum(d["new"]))
            if d.get("gap"):
                f["gap"] = d["gap"]
            facts[s] = f
        return {"files": [path], "facts": {"sets": facts}}


register("object", "lines")(LinesObject)
