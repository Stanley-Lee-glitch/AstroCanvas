"""
Quick snapshot inspection before writing or tuning pipeline.json:

    astrocanvas inspect Data/DiskForm.hydro.00003.athdf
    astrocanvas inspect Data/snap_0000.hdf5 --fields density,InternalEnergies --plot dist.png

Opens a single snapshot through yt, prints its structure (AMR levels or SPH particle types),
available fields, and per-field value distributions (min, percentiles, max, suggested
isosurface threshold), and optionally saves a histogram preview PNG.
"""

import os
from typing import List, Optional

import numpy as np

from .calculate.distribution import PERCENTILES


def _field_stats(values: np.ndarray, name: str, units: str = "") -> dict:
    v = np.asarray(values, dtype=np.float64).ravel()
    v = v[np.isfinite(v)]
    if v.size == 0:
        return {"field": name, "units": units, "count": 0}
    r = lambda x: float(f"{float(x):.6g}")
    pos = v[v > 0]
    out = {
        "field": name,
        "units": units,
        "count": int(v.size),
        "min": r(v.min()),
        "max": r(v.max()),
        "percentiles": {str(k): r(x) for k, x in zip(PERCENTILES, np.percentile(v, PERCENTILES))},
    }
    if pos.size > 0:
        lv = np.log10(pos)
        out["log10"] = {
            "min": r(lv.min()),
            "max": r(lv.max()),
            "percentiles": {str(k): r(x) for k, x in zip(PERCENTILES, np.percentile(lv, PERCENTILES))},
        }
        out["suggested_isosurface_threshold"] = r(np.percentile(pos, 95))
    else:
        out["suggested_isosurface_threshold"] = r(np.percentile(v, 95))
    return out


def inspect_snapshot(
    path: str,
    fields: Optional[List[str]] = None,
    vtype: str = "gas",
    ptype: str = "gas",
    plot_path: Optional[str] = None,
    yt_options: Optional[dict] = None,
) -> dict:
    """Inspect one snapshot via yt and return a structured summary dict."""
    import yt
    yt.set_log_level(40)
    ds = yt.load(path, **(yt_options or {}))

    is_sph = bool(getattr(ds, "_sph_ptypes", ())) or (hasattr(ds, "particle_types") and not hasattr(ds.index, "grids"))
    dle = ds.domain_left_edge.to("code_length").value.tolist()
    dre = ds.domain_right_edge.to("code_length").value.tolist()
    info = {
        "path": os.path.abspath(path),
        "dataset_type": str(getattr(ds, "dataset_type", type(ds).__name__)),
        "kind": "particles" if is_sph else "volume",
        "time": float(ds.current_time.to("code_time").value),
        "domain": {"left_edge": dle, "right_edge": dre},
        "on_disk_fields": sorted(f"{t}.{f}" for t, f in ds.field_list),
    }

    ad = ds.all_data()
    if is_sph:
        from .load.particle_data import resolve_ptype
        resolved = resolve_ptype(ds, ptype)
        ptypes = sorted({t for t, _ in ds.field_list})
        if resolved not in ptypes and ptypes:
            resolved = ptypes[0]
        info["ptype"] = resolved
        info["particle_types"] = ptypes
        field_type = resolved
    else:
        from .load.volume_data import FieldHierarchy
        rep = FieldHierarchy.analyze_grid_structure(ds)
        info["amr"] = {
            "levels": rep.levels,
            "grids_per_level": rep.grids_per_level,
            "has_overlap": rep.has_overlap,
            "refine_by": rep.refine_by,
        }
        field_type = vtype

    known = set(ds.field_list) | set(ds.derived_field_list)
    if not fields:
        if (field_type, "density") in known:
            fields = ["density"]
        else:
            candidates = [f for t, f in ds.field_list if t == field_type]
            fields = candidates[:1]

    stats = []
    raw_arrays = {}
    sph_particles = None
    if is_sph and fields:
        try:
            from .load.particle_data import load_particles
            extra_f = [f for f in fields if f != "density" and (field_type, f) in known]
            sph_particles = load_particles(ds, ptype=field_type, fields=extra_f or None)
        except Exception:
            sph_particles = None

    for f in fields:
        key = (field_type, f)
        if key not in known:
            stats.append({"field": f, "error": f"not found under field type {field_type!r}"})
            continue
        arr = ad[key]
        try:
            vals = arr.in_base("code").v
            units = str(arr.in_base("code").units)
        except Exception:
            vals = np.asarray(arr.to_value())
            units = str(getattr(arr, "units", ""))
        st = _field_stats(vals, f, units=units)
        if is_sph and sph_particles is not None:
            try:
                from .calculate.sph_to_grid import sph_to_grid
                g = sph_to_grid(sph_particles, fields=[f], res=64, intensive=(f != "density"), center=False)
                gv = np.asarray(g.fields[f], dtype=np.float64).ravel()
                gv = gv[np.isfinite(gv)]
                gpos = gv[gv > 0]
                if gpos.size > 0:
                    st["suggested_isosurface_threshold"] = float(f"{float(np.percentile(gpos, 95)):.6g}")
                    st["threshold_basis"] = "deposited_grid_64"
            except Exception:
                st["threshold_basis"] = "particles"
        else:
            st["threshold_basis"] = "grid"
        stats.append(st)
        raw_arrays[f] = (np.asarray(vals, dtype=np.float64).ravel(), st)

    info["fields"] = stats
    if plot_path and raw_arrays:
        _save_distribution_plot(raw_arrays, plot_path, os.path.basename(path))
        info["plot"] = os.path.abspath(plot_path)
    return info


def _save_distribution_plot(raw_arrays: dict, plot_path: str, title: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    n = len(raw_arrays)
    fig, axes = plt.subplots(n, 1, figsize=(8, 3.2 * n), squeeze=False)
    for ax, (name, (vals, st)) in zip(axes[:, 0], raw_arrays.items()):
        v = vals[np.isfinite(vals)]
        pos = v[v > 0]
        if pos.size > 0 and pos.max() / max(pos.min(), 1e-300) > 100:
            data = np.log10(pos)
            xlabel = f"log10({name})" + (f" [{st['units']}]" if st.get("units") else "")
            pcts = st.get("log10", {}).get("percentiles", {})
        else:
            data = v
            xlabel = f"{name}" + (f" [{st['units']}]" if st.get("units") else "")
            pcts = st.get("percentiles", {})
        ax.hist(data, bins=64, color="#3b82f6", alpha=0.8)
        for p, col in (("50", "#10b981"), ("95", "#f59e0b"), ("99", "#ef4444")):
            if p in pcts:
                ax.axvline(pcts[p], color=col, linestyle="--", linewidth=1.3, label=f"p{p}={pcts[p]:g}")
        ax.set_xlabel(xlabel)
        ax.set_ylabel("count")
        ax.set_yscale("log")
        ax.legend(loc="upper right", fontsize=8)
        ax.grid(alpha=0.2)
    fig.suptitle(f"AstroCanvas inspect: {title}")
    fig.tight_layout()
    os.makedirs(os.path.dirname(os.path.abspath(plot_path)), exist_ok=True)
    fig.savefig(plot_path, dpi=150)
    plt.close(fig)


def format_report(info: dict) -> str:
    """Human-readable console summary of inspect_snapshot()."""
    lines = [
        f"Snapshot: {info['path']}",
        f"  type:   {info['dataset_type']} ({info['kind']}), t = {info['time']:g}",
        f"  domain: {info['domain']['left_edge']} .. {info['domain']['right_edge']}",
    ]
    if "amr" in info:
        amr = info["amr"]
        lines.append(f"  AMR:    levels {amr['levels']}, grids/level {amr['grids_per_level']}, overlap={amr['has_overlap']}")
    if "ptype" in info:
        lines.append(f"  SPH:    ptype={info['ptype']} (available: {info['particle_types']})")
    lines.append(f"  fields ({len(info['on_disk_fields'])} on disk): {', '.join(info['on_disk_fields'][:12])}"
                 + (" ..." if len(info["on_disk_fields"]) > 12 else ""))
    for st in info.get("fields", []):
        if "error" in st:
            lines.append(f"  [{st['field']}] ERROR: {st['error']}")
            continue
        p = st["percentiles"]
        lines.append(f"  [{st['field']}] ({st['units']}) n={st['count']:,}  "
                     f"min={st['min']}  p1={p['1']}  p50={p['50']}  p95={p['95']}  p99={p['99']}  max={st['max']}")
        if "log10" in st:
            lp = st["log10"]["percentiles"]
            lines.append(f"    log10: min={st['log10']['min']}  p1={lp['1']}  p50={lp['50']}  p95={lp['95']}  max={st['log10']['max']}")
        lines.append(f"    suggested isosurface threshold (p95): {st['suggested_isosurface_threshold']}")
    if "plot" in info:
        lines.append(f"  plot:   {info['plot']}")
    return "\n".join(lines)
