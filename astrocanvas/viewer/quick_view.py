"""astrocanvas.view(snapshot): one snapshot -> an interactive page in Jupyter or one HTML file, with no pipeline.json.
Units, log or linear, and the colours are the ones yt uses for its own plots."""

import html as _html
import os
import pathlib
import re
import tempfile

import numpy as np

from ..backend.calculate.auto_camera import sequence_auto_camera, volume_ladder
from ..backend.calculate.volume import log_floor, prepare_values, prepare_volume_data, volume_core
from ..backend.export.manifest import write_sequence_manifest
from ..backend.export.vdb import space_transform, write_volume
from ..backend.load.volume_data import data_bounds
from .build import build


DEX = 12                 # smallest value the automatic bands look at, in powers of ten below the largest


def _field_info(ds, ftype, fname):
    """yt's settings of a field (units, take_log). Particle density is a grid quantity here, so yt's "gas" field comes first."""
    known = ds.field_info
    return next((known[t, fname] for t in ("gas", ftype) if (t, fname) in known), None)


def _to_plot_units(ds, target, vol_data, fname, unit):
    """Convert `fname` in place from `unit` to the unit yt plots it in (`target`: g/cm**3, K, cm/s, ...).
    Returns the unit it ends up in."""
    if target is None or str(target) == "auto":
        return unit
    target = "" if str(target) == "dimensionless" else str(target)
    if target == unit:
        return unit
    factor = float(ds.quan(1.0, unit or "dimensionless").to(target or "dimensionless"))
    blocks = [b for lvl in vol_data.levels.values() for b in lvl.blocks] if hasattr(vol_data, "levels") else [vol_data]
    for b in blocks:
        if fname in b.fields:
            b.fields[fname] = np.asarray(b.fields[fname], dtype=np.float64) * factor
    return target


def _volume_distribution(vol_data, fname, log, yt_log=None):
    """Summary distribution (min, max, 1st percentile, log or not) of `fname`. log None: log10 when no value is
    negative and the values span between 1 and DEX powers of ten. So a velocity or a potential stays linear, also
    a speed that is numerical noise (1e-30) in the gas at rest. ``yt_log`` is how yt plots the field, when it knows it:
    False is always linear, True has no upper limit (the faint edges of SPH kernels span any number of powers of ten)."""
    if hasattr(vol_data, "levels"):
        raw = [b.fields[fname] for lvl in vol_data.levels.values() for b in lvl.blocks if fname in b.fields]
    else:
        raw = [vol_data.fields[fname]]
    if log is None and yt_log is False:
        log = False
    floor = None if log is False else log_floor(raw)
    if log is None:
        flat = np.concatenate([np.ravel(a) for a in raw])
        flat = flat[np.isfinite(flat)]
        log = bool(floor is not None and flat.min() >= 0 and
                   10 * floor < flat.max() and
                   (yt_log or flat.max() < np.percentile(flat[flat > 0], 1) * 10.0 ** DEX))
    if log and floor is None:
        raise ValueError(f"{fname!r} has no positive values, so it has no logarithm to show; use log=False.")
    arrays = [prepare_values(a, log=log, floor=floor).ravel() for a in raw]
    vals = np.concatenate(arrays) if len(arrays) > 1 else arrays[0]
    lo, hi = float(vals.min()), float(vals.max())
    return {
        "field": fname,
        "log": bool(log),
        "min": lo,
        "max": hi,
        "percentiles": {"1": max(float(np.percentile(vals, 1)), hi - DEX) if log else float(np.percentile(vals, 1))},
    }


def view(ds, field=None, vtype="gas", ptype="gas", layout="auto", res=128, log=None, height=600, out=None,
         center=None, size=None):
    """
    Build an interactive 3D WebGL viewer for a snapshot in one line (no ``openvdb`` needed).

    Auto-detects grid/AMR volume datasets vs SPH/particle datasets, writes a single frame as
    ``.npz`` + ``.vdb.json`` into a temporary directory (centred and scaled to ``[-50, 50]``), and
    compiles a self-contained inline HTML viewer. Values are in the units yt plots the field in, coloured
    with yt's default colormap (arbre) from the smallest to the largest value.

    Parameters
    ----------
    ds : str, pathlib.Path or yt Dataset
        Path of a snapshot, or a loaded ``yt`` dataset (AMR/grid or SPH/particles).
    field : str, optional
        Field to render (default: ``"density"``).
    vtype : str
        Volume field type for grid/AMR datasets (default: ``"gas"``).
    ptype : str
        Particle type for SPH datasets (default: ``"gas"``).
    layout : str
        AMR loading layout passed to ``load_volume`` (default: ``"auto"``).
    res : int
        Resolution per side of the viewer cubes / SPH grid (default: ``128``).
    log : bool, optional
        Show ``log10`` of the field. Default: as yt plots the field, but linear when it has negative
        values or spans less than a factor of ten. A field yt does not know is also linear when it
        spans more than 12 powers of ten.
    height : int
        Iframe height in pixels when displaying inline in Jupyter (default: ``600``).
    out : str or pathlib.Path, optional
        If given, write a self-contained HTML file to this path and return it.
    center : array-like of 3 floats, optional
        Centre of the cropped region in simulation code units (requires ``size``). When ``size`` is
        given without ``center``, defaults to the mass-weighted particle centre (SPH) or domain
        centre (AMR/grid).
    size : float or array-like of 3 floats, optional
        Side length(s) of the cropped box in simulation code units (scalar for SPH).

    Returns
    -------
    pathlib.Path
        When ``out`` is given (the written HTML file path).
    IPython.display.HTML
        When ``out`` is None and ``IPython.display`` is available (an ``<iframe>`` with ``srcdoc``
        and ``.html`` holding the raw self-contained HTML string).
    str
        Otherwise, the raw self-contained HTML string.
    """
    if center is not None and size is None:
        raise ValueError("center requires size to be specified.")

    if isinstance(ds, (str, os.PathLike)):
        from ..backend.load.loaders import _yt_load
        ds = _yt_load(os.fspath(ds), {})
    fname = field or "density"
    is_sph = bool(getattr(ds, "_sph_ptypes", ())) or not hasattr(ds.index, "grids")
    if is_sph:
        from ..backend.load.particle_data import load_particles, resolve_ptype
        from ..backend.calculate.sph_to_grid import sph_to_grid
        from ..backend.calculate.field_ops import crop_particles, neighbour_smoothing_length
        ptype = resolve_ptype(ds, ptype)
        known = {f for t, f in ds.derived_field_list if t == ptype}
        names = ["particle_mass", *(n for n in ("smoothing_length", "density") if n in known)]
        pdata = load_particles(ds, ptype=ptype, fields=[*names, *([fname] if fname not in ("density", *names) else [])])
        if "smoothing_length" not in known:                # dark matter, often stars
            pdata.fields.data["smoothing_length"] = neighbour_smoothing_length(pdata)
        if size is not None:
            if center is None:
                masses = np.asarray(pdata["particle_mass"], dtype=np.float64)
                coords = np.asarray(pdata.coordinates, dtype=np.float64)
                if coords.size and np.any(masses > 0):
                    c = np.average(coords, axis=0, weights=masses)
                elif coords.size:
                    c = coords.mean(axis=0)
                else:
                    c = np.zeros(3, dtype=np.float64)
            else:
                c = np.asarray(center, dtype=np.float64)
            pdata = crop_particles(pdata, {"center": c, "size": float(size)}, "smoothing_length")
        if fname == "density":                             # the masses, per volume
            vol_data = sph_to_grid(pdata, "particle_mass", "smoothing_length", res=res, intensive=False)
            vol_data.fields = {"density": vol_data.fields["particle_mass"]}
        else:
            vol_data = sph_to_grid(pdata, fname, "smoothing_length", mass="particle_mass",
                                   density="density" if "density" in known else None, res=res)
        info = _field_info(ds, ptype, fname)
        # the deposited density is mass / length^3 in code units; other fields are averages of what yt returned
        unit = "code_mass/code_length**3" if fname == "density" else str(ds.field_info[ptype, fname].output_units)
    else:
        from ..backend.load.volume_data import load_volume
        region = None
        if size is not None:
            if center is None:
                c = np.asarray(ds.domain_center.v, dtype=np.float64)
            else:
                c = np.asarray(center, dtype=np.float64)
            half = np.broadcast_to(np.asarray(size, dtype=np.float64) / 2.0, (3,))
            region = ds.box(c - half, c + half)
        vol_data = load_volume(ds, vtype=vtype, fields=[fname], layout=layout, region=region)
        info = _field_info(ds, vtype, fname)
        unit = str(vol_data.field_units[fname])

    # particles without a density of their own in yt still get one from the deposit
    target = info.output_units if info is not None else ds.unit_system["density"] if fname == "density" else None
    unit = _to_plot_units(ds, target, vol_data, fname, "" if unit == "dimensionless" else unit)
    dist = _volume_distribution(vol_data, fname, log, yt_log=None if info is None else bool(info.take_log))
    lo, hi, log = dist["min"], dist["max"], dist["log"]
    if not hi > lo:
        hi = lo + 1.0
    # yt colours the full range of the values; DEX keeps numerical noise near zero from using up the colours
    colours = {"cmap": "arbre", "cmap_range": [max(lo, hi - DEX) if log else lo, hi], "cmap_start": 0}
    if log:
        # as in yt's layers, the densest band is 1000 x stronger than the faintest, however wide the range is
        # (bands cover the middle 80%; 1 is the end of the page's slider)
        colours["amplitude"] = {"slope": round(min(3 / (0.8 * max(hi - dist["percentiles"]["1"], 1e-3)), 1.0), 3)}
    obj_name = re.sub(r"[^\w-]+", "_", str(getattr(ds, "basename", None) or "volume")).strip("_") or "volume"

    with tempfile.TemporaryDirectory(prefix="astrocanvas_view_") as tmp:
        data_dir = os.path.join(tmp, "Output")
        viewer_dir = os.path.join(tmp, "Viewer")
        space = {"center": True, "fit": 100.0}
        s, shift = space_transform(*data_bounds(vol_data), space)
        core = volume_core(vol_data, fname, s, shift) if hasattr(vol_data, "levels") and getattr(vol_data, "layout", "blocks") == "levels" else None
        prepared = prepare_volume_data(vol_data, fields=[fname], log=log)
        sidecars = write_volume(
            prepared,
            stream=os.path.join(data_dir, obj_name),
            frame=0,
            fields=[fname],
            log=log,
            space=space,
            vdb_file=False,
            npz=True,
            object_name=obj_name,
            extra={"distribution": dist, "emission_bands": colours},
            units={fname: unit},
            core=core,
        )
        rel_files = [os.path.relpath(s[:-len(".json")], data_dir).replace("\\", "/") for s in sidecars]
        t_val = getattr(ds, "current_time", 0.0)
        try:
            t_val = float(t_val.to_value()) if hasattr(t_val, "to_value") else float(t_val)
        except Exception:
            t_val = 0.0
        manifest = {
            "astrocanvas_sequence": 2,
            "object_name": obj_name,
            "objects": [{"name": obj_name, "type": "volume", "kind": "volume"}],
            "field_ranges": {obj_name: {fname: [lo, hi]}},
            "frames": [{
                "frame": 0,
                "snapshot_number": 0,
                "time": t_val,
                "files": rel_files,
            }],
        }
        s, shift = space_transform(*data_bounds(vol_data), {"center": True, "fit": 100.0})
        # a signed field (velocity, potential) has no bright place to look at: the whole box is shown
        focus = volume_ladder(vol_data, fname, s, shift) if log or lo >= 0 else None
        if focus:
            manifest["frames"][0]["facts"] = {obj_name: {"focus": focus}}
            manifest["auto_camera"] = sequence_auto_camera(manifest)
        write_sequence_manifest(data_dir, manifest)
        index_path = build(data_dir, viewer_dir, res=res, inline=True)
        html_text = index_path.read_text(encoding="utf-8")

    if out is not None:
        out_path = pathlib.Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html_text, encoding="utf-8")
        return out_path

    try:
        from IPython.display import HTML
    except ImportError:
        return html_text

    iframe = (
        f'<iframe srcdoc="{_html.escape(html_text, quote=True)}" '
        f'style="width:100%;height:{int(height)}px;border:0"></iframe>'
    )
    widget = HTML(iframe)
    widget.html = html_text
    return widget
