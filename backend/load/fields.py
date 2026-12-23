"""
What is in a snapshot, before a pipeline.json exists for it:

    astrocanvas fields Data/snap_0000.hdf5

How the data looks (value ranges, bands, camera) is seen and set in the web page of a run.
"""

from .volume_data import FieldHierarchy


def describe_snapshot(path: str) -> str:
    """The type, time, box, AMR levels or particle types, and every field on disk of one snapshot, as text."""
    from .loaders import _yt_load
    ds = _yt_load(path, {})
    lo, hi = (e.to("code_length").value.tolist() for e in (ds.domain_left_edge, ds.domain_right_edge))
    lines = [f"Snapshot: {path}",
             f"  type:   {getattr(ds, 'dataset_type', type(ds).__name__)}, t = {float(ds.current_time.to('code_time').value):g} (code units)",
             f"  box:    {lo} .. {hi}"]
    by_type = {}
    for ftype, name in sorted(ds.field_list):
        by_type.setdefault(ftype, []).append(name)
    if hasattr(ds.index, "grids"):
        amr = FieldHierarchy.analyze_grid_structure(ds)
        lines.append(f"  AMR:    levels {amr.levels}, grids per level {amr.grids_per_level}; loading.type \"volume\"")
    else:
        lines.append("  particles: " + ", ".join(by_type) + '; loading.type "particles", loading.ptype one of these')
    lines.append("  fields on disk:")
    lines += [f"    {ftype}: {', '.join(names)}" for ftype, names in by_type.items()]
    gas = sorted(n for t, n in ds.derived_field_list if t == "gas")
    lines.append(f"  names that work in loading.fields with type \"gas\" ({len(gas)}, some made by yt): {', '.join(gas)}")
    return "\n".join(lines)
