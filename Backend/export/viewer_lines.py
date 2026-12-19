"""
Read the field lines a built viewer folder stores (Viewer/make_viewer.py bfield: data.json +
per-frame line files) back as arrays, for Blender (Blender_Import/field_lines.py) or plots.
"""
import numpy as np


def read_tracked_lines(viewer_dir, units_per_code=None):
    """Field-line sets of a built viewer folder (make_viewer.py bfield) as dense arrays, for Blender or plots.

    Returns [dict(id, name, keys (K,) viewer frame indices, ids (U,) every line id that ever appears,
    points (K, U, N, 3) in code units, bmag (K, U, N), alive (K, U) bool, bmin, bmax, radius (units of R), R
    (code units), centre)]. A line that is not alive in a frame keeps the shape of its nearest alive frame, so it can
    fade in or out where it is. centre (K, 3): the set's centre per frame (code units). Untracked (cross-faded) sets come back with one id per line and frame."""
    import base64, json, os
    with open(os.path.join(viewer_dir, "data.json")) as fh:
        data = json.load(fh)
    view = {}
    if os.path.exists(os.path.join(viewer_dir, "view.json")):
        with open(os.path.join(viewer_dir, "view.json")) as fh:
            view = json.load(fh)
    k = units_per_code or (data.get("half", 64.0) / 0.5)          # viewer units per code unit (the box is +-0.5)

    def arr(s, dt):
        b = base64.b64decode(s)
        if dt == "i2":
            return np.frombuffer(b, "<i2").astype(np.float32) / 32767
        return np.frombuffer(b, "<f2" if dt == "f2" else "<f4").astype(np.float32)

    out = []
    vlines = {v.get("id"): v for v in view.get("lines", [])}
    for s in data.get("lines", []):
        if "files" in s:
            frames = {}
            for key, rel in s["files"].items():
                with open(os.path.join(viewer_dir, rel)) as fh:
                    frames[int(key)] = json.load(fh)
        elif "frames" in s:
            frames = {int(a): b for a, b in s["frames"].items()}
        else:
            continue
        keys = sorted(frames)
        tracked = all("ids" in frames[j] for j in keys)
        per = []
        for j in keys:
            d = frames[j]
            P = arr(d["points"], d.get("points_dtype")).reshape(-1, 3)
            B = arr(d["bmag"], d.get("bmag_dtype"))
            off = np.asarray(d["offsets"])
            ids = d["ids"] if tracked else [f"{j}:{i}" for i in range(len(off) - 1)]
            per.append((P, B, off, ids, np.asarray(d.get("centre", [0, 0, 0]), float)))
        n = max((int(np.max(np.diff(off))) for _, _, off, _, _ in per if len(off) > 1), default=2)
        all_ids = list(dict.fromkeys(i for p in per for i in p[3]))
        col = {i: c for c, i in enumerate(all_ids)}
        K, U = len(keys), len(all_ids)
        pts = np.zeros((K, U, n, 3), np.float32); bm = np.zeros((K, U, n), np.float32); alive = np.zeros((K, U), bool)
        R = s["R"] / k
        centres = np.array([c / k for *_, c in per])
        for a, (P, B, off, ids, c) in enumerate(per):
            for i, lid in enumerate(ids):
                q = P[off[i]:off[i + 1]]; b = B[off[i]:off[i + 1]]
                if len(q) != n:                                      # untracked lines: stretch to n points
                    t = np.linspace(0, len(q) - 1, n); q = np.stack([np.interp(t, np.arange(len(q)), q[:, m]) for m in range(3)], 1)
                    b = np.interp(t, np.arange(len(b)), b)
                pts[a, col[lid]] = (q * s["R"] + c) / k; bm[a, col[lid]] = b; alive[a, col[lid]] = True
        for u in range(U):                                           # hold the nearest alive shape
            on = np.where(alive[:, u])[0]
            for a in np.where(~alive[:, u])[0]:
                src = on[np.argmin(np.abs(on - a) + 0.5 * (on > a))]   # ties: the earlier frame
                pts[a, u] = pts[src, u]; bm[a, u] = bm[src, u]
        v = vlines.get(s.get("id"), {})
        out.append(dict(id=s.get("id"), name=v.get("name", s.get("id")), keys=np.array(keys), ids=all_ids, points=pts,
                        bmag=bm, alive=alive, bmin=v.get("bmin", s.get("bmin", float(np.percentile(bm, 5)))),
                        bmax=v.get("bmax", s.get("bmax", float(np.percentile(bm, 99)))),
                        radius=v.get("radius", s.get("radius", 0.003)), R=R, centre=centres))
    return out
