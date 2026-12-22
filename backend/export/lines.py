"""
Field lines on disk: one HDF5 file per frame, <output>/<name>/<name>_NNNN.h5, written by the
pipeline's "lines" export object (lines made by the "field_lines" calculation step).

File layout
  attrs   time, core (densest cell, code units), units = "code",
          scale, shift: world = (code + shift) * scale, the export.space rule of the run
  /<set>  one group per line set (the field_lines step writes one, "unified"):
          points (P, 3) float32  every line's points one after another, in units of R about the centre
          offsets (L + 1,) int64 line i = points[offsets[i]:offsets[i + 1]]
          bmag (P,) float32      |B| at each point (code units)
          ids (L,) int64         tracked lines: the same id is the same line in other frames
          new (L,) bool          tracked lines: the line first appears in this frame
          r_scale (L,) float32   closest approach to the core (code units)
          logB (L,) float32      log10 of the median |B| along the line
          attrs name, R (code units), centre (code units), and for tracked lines "gap" as JSON: how many
          lines were carried over from the previous frame, survived, and jumped (were replaced)

read_lines() turns a whole sequence back into dense arrays for Blender (blender/field_lines.py) and
the web viewer (Viewer/make_viewer.py).
"""
import glob
import json
import os
import re

import numpy as np


def write_lines(path, lines):
    """lines = dict(time, core, sets={name: dict(points, offsets, bmag, centre, R[, ids, new, gap])})."""
    import h5py
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with h5py.File(path, "w") as f:
        f.attrs["time"] = float(lines["time"])
        f.attrs["core"] = np.asarray(lines["core"], float)
        f.attrs["units"] = "code"
        f.attrs["scale"] = float(lines.get("scale", 1.0))
        f.attrs["shift"] = np.asarray(lines.get("shift", (0.0, 0.0, 0.0)), float)
        for name, d in lines["sets"].items():
            g = f.create_group(name)
            g.attrs["name"] = name
            g.attrs["R"] = float(d["R"])
            g.attrs["centre"] = np.asarray(d["centre"], float)
            g.create_dataset("points", data=np.asarray(d["points"], np.float32).reshape(-1, 3))
            g.create_dataset("offsets", data=np.asarray(d["offsets"], np.int64))
            g.create_dataset("bmag", data=np.asarray(d["bmag"], np.float32).reshape(-1))
            for k in ("ids", "new", "r_scale", "logB"):
                if d.get(k) is not None:
                    g.create_dataset(k, data=np.asarray(d[k]))
            if d.get("gap") is not None:
                g.attrs["gap"] = json.dumps(d["gap"])


def read_frame(path):
    """One file back as dict(time, core, sets={name: dict(points, offsets, bmag, centre, R[, ids, new, gap])})."""
    import h5py
    with h5py.File(path, "r") as f:
        out = dict(time=float(f.attrs["time"]), core=np.asarray(f.attrs["core"]), sets={},
                   scale=float(f.attrs.get("scale", 1.0)), shift=np.asarray(f.attrs.get("shift", np.zeros(3))))
        for name, g in f.items():
            d = {k: g[k][()] for k in g}
            d.update(centre=np.asarray(g.attrs["centre"]), R=float(g.attrs["R"]))
            if "gap" in g.attrs:
                d["gap"] = json.loads(g.attrs["gap"])
            out["sets"][name] = d
    return out


def frame_files(output_dir, name):
    """{frame number: path} of a lines object in a pipeline output folder."""
    out = {}
    for p in glob.glob(os.path.join(output_dir, name, f"{name}_*.h5")):
        m = re.search(r"_(\d+)\.h5$", p)
        if m:
            out[int(m.group(1))] = p
    return dict(sorted(out.items()))


def read_lines(output_dir, name):
    """The line sets of a whole sequence as dense arrays, for Blender or plots.

    Returns [dict(id (lower-case name), name, keys (K,) frame numbers, ids (U,) every line id that ever appears,
    points (K, U, N, 3) in code units, bmag (K, U, N), alive (K, U) bool, R (code units), centre (K, 3),
    scale, shift (K, 3): world = (points + shift) * scale)].
    A line that is not alive in a frame keeps the shape of its nearest alive frame, so it can fade in or out
    where it is. Untracked lines come back with one id per line and frame, stretched to the longest line."""
    files = frame_files(output_dir, name)
    if not files:
        raise FileNotFoundError(f"No field lines {name}/{name}_NNNN.h5 in {output_dir} "
                                f"(add a \"lines\" object to pipeline.json and run it)")
    frames = {k: read_frame(p) for k, p in files.items()}
    keys = sorted(frames)
    out = []
    for sname in frames[keys[0]]["sets"]:
        per = []
        for j in keys:
            d = frames[j]["sets"][sname]
            off = np.asarray(d["offsets"])
            ids = [int(i) for i in d["ids"]] if "ids" in d else [f"{j}:{i}" for i in range(len(off) - 1)]
            per.append((d["points"], d["bmag"], off, ids, np.asarray(d["centre"], float), d["R"]))
        n = max((int(np.max(np.diff(p[2]))) for p in per if len(p[2]) > 1), default=2)
        all_ids = list(dict.fromkeys(i for p in per for i in p[3]))
        col = {i: c for c, i in enumerate(all_ids)}
        K, U = len(keys), len(all_ids)
        pts = np.zeros((K, U, n, 3), np.float32); bm = np.zeros((K, U, n), np.float32); alive = np.zeros((K, U), bool)
        has_meta = all("r_scale" in frames[j]["sets"][sname] and "logB" in frames[j]["sets"][sname] for j in keys)
        r_scale = np.zeros((K, U), np.float32) if has_meta else None
        logB = np.zeros((K, U), np.float32) if has_meta else None
        for a, (P, B, off, ids, c, R) in enumerate(per):
            d_raw = frames[keys[a]]["sets"][sname]
            for i, lid in enumerate(ids):
                q = P[off[i]:off[i + 1]]; b = B[off[i]:off[i + 1]]
                if len(q) != n:                                      # untracked lines: stretch to n points
                    t = np.linspace(0, len(q) - 1, n)
                    q = np.stack([np.interp(t, np.arange(len(q)), q[:, m]) for m in range(3)], 1)
                    b = np.interp(t, np.arange(len(b)), b)
                pts[a, col[lid]] = q * R + c; bm[a, col[lid]] = b; alive[a, col[lid]] = True
                if has_meta:
                    r_scale[a, col[lid]] = float(d_raw["r_scale"][i])
                    logB[a, col[lid]] = float(d_raw["logB"][i])
        for u in range(U):                                           # hold the nearest alive shape
            on = np.where(alive[:, u])[0]
            for a in np.where(~alive[:, u])[0]:
                src = on[np.argmin(np.abs(on - a) + 0.5 * (on > a))]   # ties: the earlier frame
                pts[a, u] = pts[src, u]; bm[a, u] = bm[src, u]
                if has_meta:
                    r_scale[a, u] = r_scale[src, u]; logB[a, u] = logB[src, u]
        entry = dict(id=sname.lower(), name=sname, keys=np.array(keys), ids=all_ids, points=pts, bmag=bm,
                     alive=alive, R=per[0][5], centre=np.array([p[4] for p in per]),
                     scale=frames[keys[0]]["scale"], shift=np.array([frames[k]["shift"] for k in keys]))
        if has_meta:
            entry["r_scale"] = r_scale
            entry["logB"] = logB
        out.append(entry)
    return out


def colour_range(bmag_all, lo_pct=5, hi_pct=99):
    """Default |B| colour range of a set: [5th, 99th] percentile of all its values (hi at least 1.5 lo)."""
    b = np.asarray(bmag_all).ravel()
    lo, hi = np.percentile(b, [lo_pct, hi_pct]) if len(b) else (1.0, 10.0)
    return float(lo), float(max(hi, lo * 1.5))
