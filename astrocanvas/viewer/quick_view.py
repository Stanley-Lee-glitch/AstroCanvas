"""astrocanvas.view(ds): one yt dataset -> an interactive page in Jupyter or one HTML file, with no pipeline.json."""

import html as _html
import os
import pathlib
import re
import tempfile

import numpy as np

from ..backend.calculate.auto_camera import sequence_auto_camera, volume_ladder
from ..backend.export.manifest import write_sequence_manifest
from ..backend.export.vdb import log_floor, prepare_values, space_transform, write_volume
from ..backend.load.volume_data import data_bounds
from .build import build


def _volume_distribution(vol_data, fname, log):
    """Summary distribution (min, max, 1st percentile) of `fname` after optional log10."""
    if hasattr(vol_data, "levels"):
        raw = [b.fields[fname] for lvl in vol_data.levels.values() for b in lvl.blocks if fname in b.fields]
    else:
        raw = [vol_data.fields[fname]]
    floor = log_floor(raw) if log else None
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
        "percentiles": {"1": float(np.percentile(vals, 1))},
    }


def view(ds, field=None, vtype="gas", ptype="gas", layout="auto", res=128, log=True, height=600, out=None,
         center=None, size=None):
    """
    Build an interactive 3D WebGL viewer for a ``yt`` dataset in one line (no ``openvdb`` needed).

    Auto-detects grid/AMR volume datasets vs SPH/particle datasets, writes a single frame as
    ``.npz`` + ``.vdb.json`` into a temporary directory (centred and scaled to ``[-50, 50]``), and
    compiles a self-contained inline HTML viewer.

    Parameters
    ----------
    ds : yt Dataset
        Loaded ``yt`` dataset (AMR/grid or SPH/particles).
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
    log : bool
        Apply ``log10`` scaling to field values (default: ``True``).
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

    fname = field or "density"
    is_sph = bool(getattr(ds, "_sph_ptypes", ())) or not hasattr(ds.index, "grids")
    if is_sph:
        from ..backend.load.particle_data import load_particles
        from ..backend.calculate.sph_to_grid import sph_to_grid
        pfields = None if fname == "density" else [fname]
        pdata = load_particles(ds, ptype=ptype, fields=pfields)
        if size is not None:
            from ..backend.calculate.field_ops import crop_particles
            if center is None:
                masses = np.asarray(pdata.masses, dtype=np.float64)
                coords = np.asarray(pdata.coordinates, dtype=np.float64)
                if coords.size and np.any(masses > 0):
                    c = np.average(coords, axis=0, weights=masses)
                elif coords.size:
                    c = coords.mean(axis=0)
                else:
                    c = np.zeros(3, dtype=np.float64)
            else:
                c = np.asarray(center, dtype=np.float64)
            pdata = crop_particles(pdata, {"center": c, "size": float(size)})
        vol_data = sph_to_grid(pdata, fields=[fname], res=res)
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

    dist = _volume_distribution(vol_data, fname, log)
    lo, hi = dist["min"], dist["max"]
    if not hi > lo:
        hi = lo + 1.0
    obj_name = re.sub(r"[^\w-]+", "_", str(getattr(ds, "basename", None) or "volume")).strip("_") or "volume"

    with tempfile.TemporaryDirectory(prefix="astrocanvas_view_") as tmp:
        data_dir = os.path.join(tmp, "Output")
        viewer_dir = os.path.join(tmp, "Viewer")
        sidecars = write_volume(
            vol_data,
            stream=os.path.join(data_dir, obj_name),
            frame=0,
            fields=[fname],
            log=log,
            space={"center": True, "fit": 100.0},
            vdb_file=False,
            npz=True,
            object_name=obj_name,
            extra={"distribution": dist},
        )
        rel_files = [os.path.relpath(s[:-len(".json")], data_dir).replace("\\", "/") for s in sidecars]
        t_val = getattr(ds, "current_time", 0.0)
        try:
            t_val = float(t_val.to_value()) if hasattr(t_val, "to_value") else float(t_val)
        except Exception:
            t_val = 0.0
        manifest = {
            "astrovis_sequence": 2,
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
        focus = volume_ladder(vol_data, fname, s, shift)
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
