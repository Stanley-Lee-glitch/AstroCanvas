"""
The loaders pipeline.json names under "loading": "type" (see backend/pipeline.py).

    volume      yt AMR or uniform grid snapshot -> FieldHierarchy      (load/volume_data.py)
    particles   yt SPH snapshot                 -> SPHParticleData     (load/particle_data.py)

A loader only reads: every array it returns is in the snapshot (or a "derived" yt field).
"""

import json
import os
from typing import Dict

from ..registry import get_plugin, register
from ..settings import ConfigError, _options


def _yt_load(path, options):
    import yt
    from . import athena_ghosts  # noqa: F401  (yt reads Athena++ files without their ghost cells)
    yt.set_log_level(40)
    return yt.load(path, **(options.get("yt") or {}))


def _names(fields):
    return [fields] if isinstance(fields, str) else list(fields or [])


def _volume_validate(o, cfg):
    return [] if _names(o["fields"]) else ["name the fields to read, e.g. \"fields\": [\"density\"]."]


def load_volume_snapshot(path, options, cfg, context):
    """AMR or uniform grid snapshot -> FieldHierarchy (with .time in code units)."""
    from .volume_data import load_volume
    ds = _yt_load(path, options)
    if not hasattr(ds.index, "grids"):
        raise ConfigError(f"The \"volume\" loader cannot read {os.path.basename(path)}: {type(ds).__name__} "
                          "is not made of grid blocks (RAMSES writes an octree, for example).")
    vtype = options["vtype"]
    fields = _names(options["fields"])
    known = set(ds.field_list) | set(ds.derived_field_list)
    missing = [f for f in fields if (vtype, f) not in known]
    if missing:
        avail = sorted(f for t, f in ds.field_list if t == vtype)
        all_types = sorted({t for t, _ in ds.field_list})
        raise ConfigError(f"loading.fields {missing} (vtype={vtype!r}) not in {os.path.basename(path)}; "
                          f"on-disk fields for {vtype!r}: {avail} (field types in file: {all_types})")
    hierarchy = load_volume(ds, vtype=vtype, fields=fields, levels=options["levels"],
                            object_name=cfg["snapshot"]["name"], layout=options["layout"])
    hierarchy.time = float(ds.current_time.to("code_time").value)
    return hierarchy


load_volume_snapshot.options = {
    "fields": [],            # yt field names (of field type vtype); at least one
    "vtype": "gas",          # yt field type
    "layout": "auto",        # "levels": one complete grid per AMR level; "blocks": the code's blocks
    "levels": None,          # only these refinement levels (default all)
    "yt": {},                # extra arguments for yt.load, e.g. {"units_override": {...}}
}
load_volume_snapshot.validate = _volume_validate
register("loader", "volume")(load_volume_snapshot)


_derived_cache: Dict[str, dict] = {}


def _derived_getters(cfg: dict, ds) -> dict:
    """Field getters from the "derived" plugins, built once per process from the first snapshot."""
    key = json.dumps(cfg["loading"].get("derived", []), sort_keys=True, default=str)
    if key not in _derived_cache:
        getters = {}
        for d in cfg["loading"].get("derived", []) or []:
            plugin = get_plugin("derived", d["type"])
            getters.update(plugin(ds, _options(plugin, d, "derived", [])))
        _derived_cache[key] = getters
    return _derived_cache[key]


def load_particle_snapshot(path, options, cfg, context):
    """SPH particle snapshot -> SPHParticleData (fields from "fields" plus "derived")."""
    from .particle_data import load_particles, resolve_ptype
    ds = _yt_load(path, options)
    ptypes = sorted({t for t, _ in ds.field_list})
    ptype = resolve_ptype(ds, options["ptype"])
    if ptype not in ptypes:
        raise ConfigError(f"loading.ptype {options['ptype']!r} is not in {os.path.basename(path)}; "
                          f"its particle/field types are {ptypes}")
    fields = _names(options["fields"])
    known = {f for t, f in [*ds.field_list, *ds.derived_field_list] if t == ptype}
    missing = [f for f in fields if f not in known]
    if missing:
        hint = (" Without a smoothing length in the snapshot (dark matter, stars), take it out of loading.fields and "
                "calculate it with a {\"op\": \"smoothing_length\"} step." if "smoothing_length" in missing else "")
        raise ConfigError(f"loading.fields {missing} (ptype={ptype!r}) not in {os.path.basename(path)}; on-disk fields "
                          f"for {ptype!r}: {sorted(f for t, f in ds.field_list if t == ptype)}.{hint}")
    getters = _derived_getters(cfg, ds) if options.get("derived") else {}
    if getters:
        spec = {**dict.fromkeys(fields), **getters}       # None: read the field of that name
    else:
        spec = fields or None
    return load_particles(ds, ptype=ptype, fields=spec)


load_particle_snapshot.options = {
    "fields": [],            # particle fields to read, e.g. ["particle_mass", "smoothing_length", "density"]
                             # (only the positions are read without being named)
    "ptype": "gas",          # yt particle type ("gas" = the dataset's SPH type for any code)
    "derived": [],           # field getters built from the first snapshot by a "derived"
                             # plugin, e.g. [{"type": "species_fraction", "element": "N"}]
                             # (backend/plugin/swift_chimes_species.py)
    "yt": {},
}
register("loader", "particles")(load_particle_snapshot)
