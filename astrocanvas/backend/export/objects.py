"""
The export objects pipeline.json names under "export": {"objects": [{"type": ...}]} (see backend/pipeline.py).

    volume      grids              -> <name>/<name>_NNNN.vdb (+ .vdb.json)   (export/vdb.py)
    surface     a mesh             -> <name>/<name>_NNNN.h5                  (export/h5.py)
    particles   selected particles -> <name>/<name>_NNNN.h5
    lines       field lines        -> <name>/<name>_NNNN.h5                  (export/lines.py)

An object only writes what the calculation made (backend/calculate/steps.py): it picks the
data, moves it into world space (export.space) and writes one file per frame. It never
makes new arrays.
"""

import logging
import os

import numpy as np

from ..registry import register
from ..settings import blender_enabled, output_dir
from ..calculate.steps import (
    is_particles, from_context, box_from_context, grid_or_data,
    _as_list, _BUILTIN_OPS, _PARTICLE_BUILTIN_FIELDS, _grid_fields_from_steps, _flow_fields_from_steps,
)

logger = logging.getLogger("astrocanvas")


def _file_path(cfg, name, frame):
    """<output>/<name>/<name>_NNNN.h5: one file per object and frame."""
    return os.path.join(output_dir(cfg), name, f"{name}_{frame:04d}.h5")


def _save_object(path, name, obj):
    from .h5 import save
    os.makedirs(os.path.dirname(path), exist_ok=True)
    save(path, {name: obj}, mode="w")


def _to_world(points, bounds, space):
    """Data coordinates -> world coordinates (export.space) for data in the box ``bounds``."""
    from .vdb import space_transform
    s, shift = space_transform(*bounds, space)
    return (np.asarray(points, dtype=np.float64) + shift) * s


# ==================================================================
# volume
# ==================================================================

BAND_KEYS = ("levels", "count", "width", "cmap", "cmap_range", "cmap_start", "amplitude")


def emission_bands(spec):
    """Check the optional "emission_bands" of a volume export object: any of levels, count,
    width, cmap, cmap_range, cmap_start, amplitude {base, slope}. Missing keys are filled in automatically
    from the data by backend/export/bands.py read_emission_bands, so none is needed."""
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


def _volume_source(data, name):
    """The grids a volume object writes, with the snapshot time (and a deposit box) for the sidecar."""
    g = grid_or_data(data, name, "A volume object")
    if name:
        g.time = data.time
        g.extra = {"time": float(data.time)}
        if g.box:
            g.extra.update(center=np.asarray(g.box["center"], dtype=float).tolist(), box=float(g.box["size"]))
    return g


def _field_names(grid, fields):
    if fields:
        return fields if isinstance(fields, list) else [fields]
    if getattr(grid, "field_units", None):
        return list(grid.field_units)
    if hasattr(grid, "levels"):
        return list(next(iter(grid.levels.values())).blocks[0].fields)
    return list(grid.fields)


class VolumeObject:
    """Grids -> <name>/<name>_NNNN.vdb per frame (one file per AMR level with split "levels")."""
    kind = "volume"
    interpolable = True
    options = {
        "grid": None,            # a grid made by "deposit" / "bands" (default: the loaded grids)
        "fields": None,          # fields to write (default: every field of the grid)
        "log": False,            # write log10 of the values: {field: true/false}, or one value for every field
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
        problems = []
        if o["split"] not in (None, "single", "levels"):
            problems.append(f"split must be \"single\" or \"levels\", not {o['split']!r}")
        if o["emission_bands"] is not None:
            try:
                emission_bands(o["emission_bands"])
            except (KeyError, TypeError, ValueError) as e:
                problems.append(f"emission_bands: {e}")
        fields = _as_list(o["fields"]) if o["fields"] else []
        core = o["core_field"]
        log = o["log"]
        if not all(isinstance(v, bool) for v in (log.values() if isinstance(log, dict) else [log])):
            problems.append(f"log must be true, false or {{field: true/false}}, not {log!r}")
        elif isinstance(log, dict) and fields:
            problems += [f"log names {f!r}, which is not in this object's fields {fields}." for f in log if f not in fields]
        if (fields or core) and not any(s.get("op") not in _BUILTIN_OPS for s in (cfg.get("calculation") or [])):
            grid = o["grid"]
            if grid is None:
                if cfg["loading"].get("type") == "volume":
                    raw_fields = cfg["loading"].get("fields", ["density"])
                    loaded = _as_list(raw_fields) if raw_fields is not None else ["density"]
                    available = set(loaded)
                    for f in fields:
                        if f not in available:
                            problems.append(f"field {f!r} is not in loading.fields; loaded: {loaded}. Add it to loading.fields.")
                    if core and core not in available:
                        problems.append(f"core_field {core!r} is not in loading.fields; loaded: {loaded}. Add it to loading.fields.")
            else:
                grid_fields, _ = _grid_fields_from_steps(cfg, grid)
                if not grid_fields:
                    problems.append(f"grid {grid!r} has no earlier \"deposit\" step.")
                else:
                    for f in fields:
                        if f not in grid_fields:
                            problems.append(f"field {f!r} is not on grid {grid!r}; available: {sorted(grid_fields)}.")
                    if core and core not in grid_fields:
                        problems.append(f"core_field {core!r} is not on grid {grid!r}; available: {sorted(grid_fields)}.")
        return problems

    def prepare(self, data, o, cfg, context):
        return _volume_source(data, o["grid"])

    def write(self, grid, name, frame, o, cfg, context):
        from .vdb import EMPTY_LOG, log_of, write_volume, read_vdb_metadata
        from ..calculate.distribution import value_distribution
        fields, log, background = o["fields"], o["log"], o["background"]
        extra = dict(getattr(grid, "extra", None) or {})
        if getattr(grid, "band_layers", None):     # a grid made by "bands"
            log, background = False, 0.0
            layers = [dict(layer) for layer in grid.band_layers]
            for layer in layers:                   # a form that is not written cannot be switched to
                if fields and layer.get("other", {}).get("grid") not in fields:
                    layer.pop("other", None)
            extra.update(layout="glass_bands", layers=layers)
        else:
            names = fields = _field_names(grid, fields)     # in the order of "fields" or loading.fields: the page shows the first
            field = o["core_field"] or (names[0] if names else None)
            dist = value_distribution(grid, field, log_of(log, field)) if field else None
            if dist:
                extra["distribution"] = dist
        if o["emission_bands"] is not None:
            extra["emission_bands"] = emission_bands(o["emission_bands"])
        split = o["split"] or ("levels" if getattr(grid, "layout", None) == "levels" else "single")
        units = {f: str(u) for f, u in (getattr(grid, "field_units", None) or {}).items()
                 if f in (fields or grid.field_units)}
        vdb_file = blender_enabled(cfg)
        sidecars = write_volume(grid, os.path.join(output_dir(cfg), name), frame=frame, fields=fields,
                                log=log, space=cfg["export"]["space"], split=split,
                                half_float=o["half_float"], npz=bool(o["npz"]) or not vdb_file,
                                vdb_file=vdb_file, object_name=name,
                                units=units, core_field=o["core_field"], background=background,
                                extra=extra or None)
        ranges, core = {}, None
        for sc in sidecars:
            meta = read_vdb_metadata(sc[:-len(".json")])
            for g in meta["grids"]:
                lo, hi = g["range"]
                if g["log"] and hi <= EMPTY_LOG:       # a frame without one positive value says nothing about the range
                    continue
                r = ranges.setdefault(g["name"], [lo, hi])
                r[0], r[1] = min(r[0], lo), max(r[1], hi)
            core = core or (meta.get("extra") or {}).get("core")
        facts = {"ranges": ranges}
        if core:
            facts["core"] = core
        if not getattr(grid, "band_layers", None) and field:     # where a camera could look, for the automatic camera
            from .vdb import space_transform
            from ..load.volume_data import data_bounds
            from ..calculate.auto_camera import volume_ladder
            s, shift = space_transform(*data_bounds(grid), cfg["export"]["space"])
            focus = volume_ladder(grid, field, s, shift)
            if focus:
                facts["focus"] = focus
        return {"files": [sc[:-len(".json")] for sc in sidecars], "facts": facts}


register("object", "volume")(VolumeObject)


# ==================================================================
# surface
# ==================================================================

class SurfaceObject:
    """A mesh made by an "isosurface" step -> <name>/<name>_NNNN.h5 per frame (world units)."""
    kind = "surface"
    interpolable = False      # meshes differ in vertex count between snapshots
    options = {
        "surface": None,         # which "isosurface" result ("as" of the step; default: the only one)
    }

    def prepare(self, data, o, cfg, context):
        surfaces = getattr(data, "surfaces", None)
        if surfaces is None:
            raise ValueError("The surface object needs an \"isosurface\" step under calculation.")
        if o["surface"] is None and len(surfaces) > 1:
            raise ValueError(f"Several isosurfaces {sorted(surfaces)}: say which with \"surface\".")
        return surfaces[o["surface"] or next(iter(surfaces))]

    def write(self, surface, name, frame, o, cfg, context):
        if surface is None:
            logger.warning(f"  Frame {frame}: no surface for {name!r}")
            return {"files": [], "facts": {"vertices": 0}}
        from ..calculate.surface import SurfaceData
        out = SurfaceData(vertices=_to_world(surface.vertices, surface.bounds, cfg["export"]["space"]),
                          faces=surface.faces, normals=surface.normals, attributes=surface.attributes)
        path = _file_path(cfg, name, frame)
        _save_object(path, name, out)
        facts = {"vertices": int(len(out.vertices))}
        if getattr(surface, "threshold", None) is not None:
            facts["threshold"] = float(surface.threshold)
        return {"files": [path], "facts": facts}


register("object", "surface")(SurfaceObject)


# ==================================================================
# particles
# ==================================================================

class ParticlesObject:
    """Particles (positions in world units, chosen fields) -> <name>/<name>_NNNN.h5 per frame."""
    kind = "points"
    interpolable = False      # particles differ in number and order between snapshots
    options = {
        "fields": None,          # particle fields to write (default: all)
        "where": None,           # only particles where this (boolean) particle field is true
        "origin": None,          # subtract this point from the positions ([x, y, z] or "context:key")
        "box": None, "kernel_scale": 1.0,   # keep only particles inside the box (as in "deposit")
    }

    @staticmethod
    def validate(o, cfg):
        if cfg["loading"].get("type") != "particles":
            return []
        if cfg["loading"].get("derived"):
            return []
        if any(s.get("op") not in _BUILTIN_OPS for s in (cfg.get("calculation") or [])):
            return []
        loaded = _as_list(cfg["loading"].get("fields") or []) if cfg["loading"].get("fields") else []
        available = _PARTICLE_BUILTIN_FIELDS | set(loaded) | _flow_fields_from_steps(cfg)
        problems = []
        if o["fields"] is not None:
            for f in _as_list(o["fields"]):
                if f not in available:
                    problems.append(f"field {f!r} is not in loading.fields; loaded: {loaded}. Add it to loading.fields.")
        if o["where"] and o["where"] not in available:
            problems.append(f"where names {o['where']!r} which is not in loading.fields; loaded: {loaded}. Add it to loading.fields.")
        return problems

    def prepare(self, data, o, cfg, context):
        from ..load.particle_data import SPHParticleData
        from ..calculate.field_ops import crop_particles
        if not is_particles(data):
            raise ValueError("The particles object needs the particles loader.")
        p = data
        if o["where"]:
            p = p.filter(np.asarray(p.fields[o["where"]], dtype=bool))
        if o["origin"] is not None:
            c = np.asarray(from_context(o["origin"], context), dtype=np.float64)
            p = SPHParticleData(coordinates=np.asarray(p.coordinates) - c, smoothing_lengths=p.smoothing_lengths,
                                masses=p.masses, densities=p.densities, fields=p.fields, time=p.time, units=p.units,
                                left_edge=np.asarray(p.left_edge) - c, right_edge=np.asarray(p.right_edge) - c,
                                kernel_gamma=p.kernel_gamma)
        p = crop_particles(p, box_from_context(o["box"], context), o["kernel_scale"])
        if o["fields"] is not None:
            p.fields = type(p.fields)(data={f: p.fields[f] for f in o["fields"]})
        return p

    def write(self, p, name, frame, o, cfg, context):
        from ..load.particle_data import SPHParticleData
        bounds = (np.asarray(p.left_edge, dtype=np.float64), np.asarray(p.right_edge, dtype=np.float64))
        out = SPHParticleData(coordinates=_to_world(p.coordinates, bounds, cfg["export"]["space"]),
                              smoothing_lengths=p.smoothing_lengths, masses=p.masses, densities=p.densities,
                              fields=p.fields, time=p.time, units=p.units,
                              left_edge=p.left_edge, right_edge=p.right_edge, kernel_gamma=p.kernel_gamma)
        path = _file_path(cfg, name, frame)
        _save_object(path, name, out)
        return {"files": [path], "facts": {"count": int(p.N)}}


register("object", "particles")(ParticlesObject)


# ==================================================================
# lines
# ==================================================================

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
        from .lines import write_lines
        from .vdb import space_transform
        path = _file_path(cfg, name, frame)
        scale, shift = space_transform(*lines["bounds"], cfg["export"]["space"])
        lines = dict(lines, scale=scale, shift=shift)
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
