"""
The plugins that ship with AstroCanvas (see pipeline.py for how plugins work).

loader   volume      yt AMR or uniform grid data -> FieldHierarchy
         particles   yt SPH particles            -> SPHParticleData
derived  species_fraction   SWIFT/CHIMES ion fractions, e.g. "NII_fraction"
op       phase_fields       ANEOS temperature, phase, melt and vapour fractions
layer    volume      -> VDB sequence(s)          (grids as they are, or particles deposited on a grid)
         surface     -> mesh sequence (.h5)      (isosurface or ridge surface)
         particles   -> particle sequence (.h5)
"""

import logging
import os

import numpy as np

from .pipeline import register

logger = logging.getLogger("astrocanvas")


def _yt_load(path, options):
    import yt
    yt.set_log_level(40)
    return yt.load(path, **(options.get("yt") or {}))


def _base_dir(cfg):
    return os.path.dirname(cfg["output"]["dir"].rstrip(os.sep))


# ==================================================================
# Loaders
# ==================================================================

def load_volume_snapshot(path, options, cfg, context):
    """AMR or uniform grid snapshot -> FieldHierarchy (with .time in code units)."""
    from .volume_data import load_volume
    ds = _yt_load(path, options)
    hierarchy = load_volume(ds, vtype=options["vtype"], fields=options["fields"], levels=options["levels"],
                            object_name=cfg["name"], layout=options["layout"])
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
    from .particle_data import load_particles, resolve_ptype
    from .pipeline import _derived_getters
    ds = _yt_load(path, options)
    ptypes = sorted({t for t, _ in ds.field_list})
    ptype = resolve_ptype(ds, options["ptype"])
    if ptype not in ptypes:
        from .workflow import ConfigError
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
    "derived": [],           # field getters built from the first snapshot, e.g.
                             # [{"type": "species_fraction", "element": "N"}]
    "yt": {},
}
register("loader", "particles")(load_particle_snapshot)


# ==================================================================
# Derived fields
# ==================================================================

def species_fraction(ds, options):
    """{"NI_fraction": getter, "NII_fraction": ...} for one CHIMES element (SWIFT)."""
    from .swift_species_map import generate_species_fraction_fields
    return generate_species_fraction_fields(ds, options["element"])


species_fraction.options = {"element": "N"}
register("derived", "species_fraction")(species_fraction)


# ==================================================================
# Ops
# ==================================================================

def phase_fields(data, options, context):
    """ANEOS phase fields on particles (planetary_eos.add_phase_fields)."""
    from .planetary_eos import add_phase_fields
    eos_dir = options["eos_dir"]
    if eos_dir is not None and not os.path.isabs(eos_dir):
        eos_dir = os.path.join(context.get("base_dir", ""), eos_dir)
    materials = {int(k): v for k, v in options["materials"].items()} if options["materials"] else None
    return add_phase_fields(data, material_field=options["material_field"], energy_field=options["energy_field"],
                            materials=materials, eos_dir=eos_dir, vapour_threshold=options["vapour_threshold"])


phase_fields.options = {"material_field": "MaterialIDs", "energy_field": "InternalEnergies",
                        "materials": None, "eos_dir": None, "vapour_threshold": 0.9}
register("op", "phase_fields")(phase_fields)


# ==================================================================
# Layers
# ==================================================================

def _is_particles(data):
    return hasattr(data, "smoothing_lengths")


def crop_particles(p, box, kernel_scale=1.0, context=None, mask=None):
    """
    Particles (optionally only those inside ``box`` = {"center": [x, y, z], "size": L},
    and only where ``mask`` is True), with smoothing lengths times ``kernel_scale``.
    Inside a box, positions are shifted so the box is centred on the origin and the
    domain becomes the box; a particle is kept only if its whole kernel is inside.
    ``center`` may name a context entry ("context:impact_center"), set by a setup plugin.
    """
    from .particle_data import SPHParticleData
    h = np.asarray(p.smoothing_lengths) * kernel_scale
    if not box and mask is not None:
        p = p.filter(np.asarray(mask, dtype=bool))
        h = np.asarray(p.smoothing_lengths) * kernel_scale
    if not box:
        if kernel_scale == 1.0:
            return p
        return SPHParticleData(coordinates=p.coordinates, smoothing_lengths=h, masses=p.masses,
                               densities=p.densities, fields=p.fields, time=p.time, units=p.units,
                               left_edge=p.left_edge, right_edge=p.right_edge)
    center = box.get("center", [0.0, 0.0, 0.0])
    if isinstance(center, str) and center.startswith("context:"):
        center = (context or {})[center.split(":", 1)[1]]
    center = np.asarray(center, dtype=np.float64)
    half = float(box["size"]) / 2.0
    x = np.asarray(p.coordinates) - center
    keep = np.all(np.abs(x) < half - h[:, None], axis=1)
    if mask is not None:
        keep &= np.asarray(mask, dtype=bool)
    return SPHParticleData(coordinates=x[keep], smoothing_lengths=h[keep], masses=np.asarray(p.masses)[keep],
                           densities=np.asarray(p.densities)[keep], time=p.time, units=p.units,
                           fields=p.fields.filter(keep), left_edge=np.full(3, -half), right_edge=np.full(3, half))


def _deposit(p, fields, options, context):
    from .sph_particle_to_grid import sph_to_grid
    q = crop_particles(p, options.get("box"), options.get("kernel_scale", 1.0), context)
    grid = sph_to_grid(q, fields=fields, res=options["res"], intensive=options["intensive"], center=False)
    grid.time = p.time
    return grid


def _units_of(data, fields):
    """Unit strings of the written fields, where the loader knows them."""
    if hasattr(data, "field_units"):
        return {f: str(u) for f, u in (data.field_units or {}).items() if f in fields}
    return {}


class VolumeLayer:
    """Grids (or particles deposited on a grid) -> one VDB sequence per stream."""
    kind = "volume"
    interpolable = True
    options = {
        "fields": None,          # fields to write (default: every loaded field; particles: ["density"])
        "log": False,            # write log10 of the values
        "split": "auto",         # AMR: "levels", "blocks" or "single" (all blocks in one file)
        "res": 256,              # particles: grid cells per side
        "intensive": True,       # particles: kernel-weighted average (True) or per-volume deposit
        "kernel_scale": 1.0,     # particles: widen every kernel by this factor
        "box": None,             # particles: {"center": [x, y, z] or "context:key", "size": L}
        "bands": None,           # glass-shell layers instead of fields (see write_volume)
        "band_options": {},      # smooth_sigma, ridge_kwargs, gradients
        "half_float": False,     # 16-bit floats, about 1/3 of the file size
        "core_field": None,      # AMR levels: field whose peak is the "core" (default: first field)
    }

    @staticmethod
    def validate(o, cfg):
        problems = []
        if o["bands"]:
            for i, b in enumerate(o["bands"]):
                missing = {"field", "mode", "level", "width"} - set(b)
                if missing:
                    problems.append(f"bands[{i}] needs {sorted(missing)}")
            if o["fields"]:
                problems.append("give fields or bands, not both")
        return problems

    def prepare(self, data, o, cfg, context):
        if _is_particles(data):
            fields = sorted({b["field"] for b in o["bands"]}) if o["bands"] else (o["fields"] or ["density"])
            return _deposit(data, fields, o, context)
        return data

    def write(self, grid, name, frame, o, cfg, context):
        from .volume_export import write_volume
        from .vdb_io import read_vdb_metadata
        fields = None if o["bands"] else o["fields"]
        units = _units_of(grid, fields or getattr(grid, "field_units", {}) or [])
        sidecars = write_volume(grid, os.path.join(cfg["output"]["dir"], name), frame=frame, fields=fields,
                                log=o["log"], space=cfg["space"], split=o["split"], bands=o["bands"],
                                band_options=o["band_options"], half_float=o["half_float"], object_name=name,
                                units=units, core_field=o["core_field"])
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


register("layer", "volume")(VolumeLayer)


def merge_surfaces(surfaces):
    """Concatenate SurfaceData objects into one."""
    surfaces = [s for s in surfaces if s is not None and np.asarray(s.vertices).size and np.asarray(s.faces).size]
    if not surfaces:
        raise ValueError("No valid surfaces to merge.")
    if len(surfaces) == 1:
        return surfaces[0]
    vertices, faces, normals, offset = [], [], [], 0
    for s in surfaces:
        v = np.asarray(s.vertices, dtype=float)
        vertices.append(v)
        faces.append(np.asarray(s.faces, dtype=int) + offset)
        if s.normals is not None:
            normals.append(np.asarray(s.normals, dtype=float))
        offset += v.shape[0]
    return type(surfaces[0])(vertices=np.concatenate(vertices), faces=np.concatenate(faces),
                             normals=np.concatenate(normals) if len(normals) == len(vertices) else None)


def drop_faces_inside(surface, left_edge, right_edge):
    """Remove triangles whose centroid lies inside the box (covered by a finer AMR level)."""
    if surface is None:
        return None
    v = np.asarray(surface.vertices, dtype=float)
    f = np.asarray(surface.faces, dtype=int)
    c = v[f].mean(axis=1)
    keep = ~np.all((c > np.asarray(left_edge)) & (c < np.asarray(right_edge)), axis=1)
    return type(surface)(vertices=v, faces=f[keep], normals=surface.normals)


def _to_world(points, data, space):
    from .volume_export import space_transform, data_bounds
    s, shift = space_transform(*data_bounds(data), space)
    return (np.asarray(points, dtype=np.float64) + shift) * s


class SurfaceLayer:
    """Isosurface (or ridge surface) of one field -> <name>/<name>_NNNN.h5 per frame."""
    kind = "surface"
    interpolable = True
    options = {
        "field": "density",
        "threshold": None,       # isosurface value, in the field's own (linear) units
        "ridge": False,          # surface along ridges instead (grid_to_ridge_surface)
        "ridge_options": {},
        "res": 256, "intensive": True, "kernel_scale": 1.0, "box": None,   # particles, as in "volume"
    }

    @staticmethod
    def validate(o, cfg):
        if not o["ridge"] and o["threshold"] is None:
            return ["an isosurface needs a \"threshold\" (one value for every frame)"]
        return []

    def prepare(self, data, o, cfg, context):
        if _is_particles(data):
            return _deposit(data, [o["field"]], o, context)
        return data

    def _extract(self, block, o):
        from .grid_to_surface import grid_to_surface, grid_to_ridge_surface
        if o["field"] not in block.fields:
            return None
        if o["ridge"]:
            try:
                s = grid_to_ridge_surface(block, field=o["field"], plot_check=False, **o["ridge_options"])
            except Exception as e:
                logger.warning(f"  Ridge extraction failed for block {block.block_id}: {e}")
                return None
            return s
        return grid_to_surface(block, threshold=o["threshold"], field=o["field"], center=False, scale=1.0,
                               plot_surface=False)

    def write(self, data, name, frame, o, cfg, context):
        from .save_load_hdf5 import save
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
        path = os.path.join(cfg["output"]["dir"], name, f"{name}_{frame:04d}.h5")
        if surface is None:
            logger.warning(f"  Frame {frame}: no surface for {name!r} at threshold {o['threshold']}")
            return {"files": [], "facts": {"vertices": 0}}
        surface.vertices = _to_world(surface.vertices, data, cfg["space"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        save(path, {name: surface})
        return {"files": [path], "facts": {"vertices": int(len(surface.vertices)), "threshold": o["threshold"]}}


register("layer", "surface")(SurfaceLayer)


class ParticlesLayer:
    """Particles (positions in world units, chosen fields) -> <name>/<name>_NNNN.h5 per frame."""
    kind = "points"
    interpolable = False      # particles differ in number and order between snapshots
    options = {"fields": None, "box": None, "kernel_scale": 1.0}

    def prepare(self, data, o, cfg, context):
        if not _is_particles(data):
            raise ValueError("The particles layer needs the particles loader.")
        p = crop_particles(data, o["box"], o["kernel_scale"], context)
        if o["fields"] is not None:
            p.fields = type(p.fields)(data={f: p.fields[f] for f in o["fields"]})
        return p

    def write(self, p, name, frame, o, cfg, context):
        from .save_load_hdf5 import save
        from .particle_data import SPHParticleData
        out = SPHParticleData(coordinates=_to_world(p.coordinates, p, cfg["space"]),
                              smoothing_lengths=p.smoothing_lengths, masses=p.masses, densities=p.densities,
                              fields=p.fields, time=p.time, units=p.units,
                              left_edge=p.left_edge, right_edge=p.right_edge)
        path = os.path.join(cfg["output"]["dir"], name, f"{name}_{frame:04d}.h5")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        save(path, {name: out})
        return {"files": [path], "facts": {"count": int(p.N)}}


register("layer", "particles")(ParticlesLayer)
