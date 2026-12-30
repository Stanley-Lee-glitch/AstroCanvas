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
the web viewer (viewer/build.py).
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
    """Read every frame of a lines object into {frame_number: frame_dict}."""
    files = frame_files(output_dir, name)
    if not files:
        raise FileNotFoundError(f"No field lines {name}/{name}_NNNN.h5 in {output_dir} "
                                f"(add a \"lines\" object to pipeline.json and run it)")
    return {k: read_frame(p) for k, p in files.items()}
