"""Surface and particles export objects of any data on the page: meshes and points coloured by one of their fields.

The field is the "attribute" of the object's material in blender.json, or else the first one that is not the same everywhere.
The colours run over the 1st to 99th percentile of all snapshots, unless the material's palette has a range."""
import base64
import json
import os

import numpy as np

from ..backend.export.h5 import load

MAX_POINTS = 500_000        # per object and snapshot: more are thinned out evenly, and the page says so


def _b64(a):
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode()


def _material(look, name):
    """The blender.json material of an export object (of its fragments, for particles)."""
    for key, o in (look.get("objects") or {}).items():
        if isinstance(o, dict) and o.get("type") == "mesh_sequence" and o.get("object", key) == name:
            return (o.get("fragments") or o).get("material") or {}
    return {}


def _fields(item, kind):
    """{name: one value per vertex or particle}; particles always have a density, so it comes last."""
    n = len(item.vertices if kind == "surface" else item.coordinates)
    found = dict((item.attributes if kind == "surface" else item.fields) or {})
    if kind == "particles" and item.densities is not None:
        found.setdefault("density", item.densities)
    return {k: np.asarray(v) for k, v in found.items() if np.shape(v) == (n,)}


def _read(path):
    return next(iter(load(path).values()))[0]


def _scale(sample, log):
    """(log or not, lowest, highest value of the colours). log None: log10 for positive values over more than 1 dex."""
    v = sample[np.isfinite(sample)]
    positive = v[v > 0]
    if log is None:
        log = len(v) > 0 and len(positive) == len(v) and np.percentile(v, 99) > 10 * np.percentile(v, 1)
    v = np.log10(positive) if log else v
    lo, hi = (float(x) for x in np.percentile(v, [1, 99])) if len(v) else (0.0, 1.0)
    return bool(log), lo, hi if hi > lo else lo + (abs(lo) or 1.0)


def add_surfaces(data, out_dir, recs, objects, look, out, inline):
    """Put the surface and particles ``objects`` [(name, type)] of the frames ``recs`` into the page's ``data``:
    data["surfaces"] says what they are, and each frame's "mesh" is the file with their arrays."""
    chosen = []
    for name, kind in objects:
        paths = [os.path.join(out_dir, f) for r in recs for f in r.get("files", []) if f.split("/")[0] == name]
        if not paths:
            continue
        material, field, sample = _material(look, name), None, []
        for p in paths:
            have = _fields(_read(p), kind)
            if field is None and have:
                field = material.get("attribute") if material.get("attribute") in have else \
                    next((k for k, v in have.items() if len(v) and np.nanmin(v) < np.nanmax(v)), next(iter(have)))
            if field in have:
                v = have[field].astype(np.float64)
                sample.append(v[::max(1, len(v) // 100_000)])
        entry = dict(name=name, type=kind)
        if sample:
            own = material.get("attribute") == field
            log, lo, hi = _scale(np.concatenate(sample), bool(material.get("log10")) if own else None)
            entry.update(field=field, log=log, lo=lo, hi=hi)
        chosen.append(entry)
    if not chosen:
        return
    data["surfaces"] = chosen
    for i, (rec, frame) in enumerate(zip(recs, data["frames"])):
        mesh = {}
        for s in chosen:
            path = next((f for f in rec.get("files", []) if f.split("/")[0] == s["name"]), None)
            if path is None:
                continue
            item = _read(os.path.join(out_dir, path))
            pos = np.asarray(item.vertices if s["type"] == "surface" else item.coordinates)
            pick = slice(None)
            if s["type"] == "particles" and len(pos) > MAX_POINTS:
                pick = np.linspace(0, len(pos) - 1, MAX_POINTS).astype(int)
            d = dict(v=_b64(pos[pick].astype("<f4")), count=len(pos))
            value = _fields(item, s["type"]).get(s.get("field"))
            if value is not None:
                value = value[pick].astype(np.float64)
                if s["log"]:
                    value = np.log10(np.where(value > 0, value, 10.0 ** s["lo"]))
                d["c"] = _b64(np.nan_to_num(value, nan=s["lo"]).astype("<f4"))
            if s["type"] == "surface":
                d["f"] = _b64(np.asarray(item.faces).astype("<u4"))
                if item.normals is not None:
                    d["n"] = _b64(np.clip(np.round(np.asarray(item.normals) * 127), -127, 127).astype(np.int8))
            mesh[s["name"]] = d
        text = json.dumps(mesh)
        if inline:
            frame["mesh"] = text
        else:
            frame["mesh"] = f"data/mesh_{i:04d}.json"
            (out / frame["mesh"]).write_text(text)


def data_box(out_dir, recs, objects):
    """[[x, y, z], [x, y, z]] around the surfaces and particles of all snapshots, for an output without a volume."""
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for r in recs:
        for f in r.get("files", []):
            kind = dict(objects).get(f.split("/")[0])
            if kind:
                item = _read(os.path.join(out_dir, f))
                p = np.asarray(item.vertices if kind == "surface" else item.coordinates)
                if len(p):
                    lo, hi = np.minimum(lo, p.min(axis=0)), np.maximum(hi, p.max(axis=0))
    if not np.all(np.isfinite(lo)):
        lo, hi = np.full(3, -1.0), np.full(3, 1.0)
    pad = 0.02 * float((hi - lo).max() or 1.0)
    return [[float(x) for x in lo - pad], [float(x) for x in hi + pad]]
