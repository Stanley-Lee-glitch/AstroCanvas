"""
Automatic camera focus and zoom for any volume (numpy/scipy only, no Blender).

Two steps, so snapshots can be processed one by one (or in parallel):

1. ``focus_ladder`` (per snapshot): from the whole box inwards, a sphere shrinks by a quarter at a
   time and re-centres on the mass inside it (the shrinking-sphere method of Power et al. 2003,
   MNRAS 338, 14). At every radius the field inside the sphere is projected along x, y and z and
   its ``detail`` is measured: how much log-brightness variation there is at fine, medium and
   coarse scale together. A dot in an empty frame and a featureless blob both score low. A second
   set of spheres grows outwards from the densest point, for a small core in a massive cloud.
2. ``focus_path`` (whole run): picks one radius per snapshot with dynamic programming (as Ji & Shen
   2006 do for view directions): as much detail as possible, the wider view when two are nearly as
   good, and a price for every zoom, so the camera moves only when it pays off over the run. The
   result is smoothed in time.

The pipeline stores each snapshot's ladder in sequence.json (facts, "focus") and the finished path
as "auto_camera"; the web page and Blender follow it unless blender.json sets the camera by hand
(camera_mode). Nothing here knows about a simulation code, a unit or an object type.
"""

import math

import numpy as np

N = 64                 # samples across a view
SHRINK = 0.75          # radius ratio of neighbouring rungs
MIN_CELLS = 16         # a view radius is never less than this many of the finest cells in it
DECADES = 4.0          # brightness range of a view that counts as visible
FLOOR = 0.02           # log-brightness variation (dex) below which there is nothing to see
KEEP = 0.8             # a wider view is as good if it keeps this share of the detail
WIDER = 0.02           # preference for the wider of two equally good views (per e-fold)
MOVE_COST = 0.02       # price of zooming, per e-fold, averaged over the run
FASTEST = 0.5          # zooming through all depths takes at least this share of the run
MARGIN = 1.3           # room around the content: half height of the view / radius

_u = (np.arange(N) + 0.5) / N * 2 - 1
_rr = np.hypot(*np.meshgrid(_u, _u, indexing="ij"))
_ball = (_u[:, None, None] ** 2 + _u[None, :, None] ** 2 + _u[None, None, :] ** 2) <= 1.0


def _shrunk(a, f):
    """Mean over f^3 cells (a trailing partial cell is averaged over what it has)."""
    if f == 1:
        return a
    for ax in range(3):
        idx = np.arange(0, a.shape[ax], f)
        n = np.minimum(idx + f, a.shape[ax]) - idx
        a = np.add.reduceat(a, idx, axis=ax) / n.reshape([-1 if k == ax else 1 for k in range(3)])
    return a


class _Sampler:
    """Values on an axis-aligned N^3 lattice, from the finest cells that are not finer than the lattice."""

    def __init__(self, levels, complete):
        self.levels, self.complete, self.cache = levels, complete, {}

    def __call__(self, center, radius):
        out = np.full((N, N, N), np.nan)
        step, fine = 2 * radius / N, np.inf
        pts = [center[k] + radius * _u for k in range(3)]
        for li, (dx, blocks) in enumerate(self.levels):
            if li and self.complete and self.levels[li - 1][0].max() <= step:
                break                                      # the coarser level already resolves the lattice
            f = max(1, int(2 ** np.floor(np.log2(max(step / dx.max(), 1.0)))))
            for bi, (le, a) in enumerate(blocks):
                idx, sl = [], []
                for k in range(3):
                    i = np.floor((pts[k] - le[k]) / dx[k]).astype(int)
                    ok = np.flatnonzero((i >= 0) & (i < a.shape[k]))
                    idx.append(i[ok]); sl.append(ok)
                if min(map(len, sl)) == 0:
                    continue
                if f > 1:
                    if (li, bi, f) not in self.cache:
                        self.cache[li, bi, f] = _shrunk(a, f)
                    a, idx = self.cache[li, bi, f], [i // f for i in idx]
                out[np.ix_(*sl)] = a[np.ix_(*idx)]
                fine = min(fine, dx.max())
        return out, fine


def view_detail(rho):
    """Detail of a sphere of values (N^3, nan outside the data): see the module docstring."""
    from scipy.ndimage import gaussian_filter      # here, not at the top: Blender reads the camera from this file and has no scipy
    ok = _ball & np.isfinite(rho)
    v = np.where(ok, np.maximum(np.nan_to_num(rho), 0.0), 0.0)
    scores = []
    for ax in range(3):
        n = ok.sum(ax)
        img = gaussian_filter(v.sum(ax), 0.8) / np.maximum(gaussian_filter(n.astype(float), 0.8), 1e-9)
        see = (_rr < 0.88) & (n > N / 8)                   # not the thin rim of the sphere or the box
        if see.sum() < 50 or img[see].max() <= 0:
            scores.append(np.log(FLOOR)); continue
        x = np.log10(np.maximum(img, img[see].max() * 10 ** -DECADES))
        w = see.astype(float)
        x = np.where(see, x, 0.0)
        bands = []
        for s in (1.33, 2.67, 5.33, 10.67):
            y = gaussian_filter(x * w, s) / np.maximum(gaussian_filter(w, s), 1e-6)
            bands.append((x - y)[see].std()); x = np.where(see, y, 0.0)
        scores.append(np.mean(np.log(np.array(bands) + FLOOR)))
    return float(np.mean(scores))


def _recentre(sample, c, R, lo, hi):
    """Mass centre of a sphere, moving the sphere onto it until it settles."""
    for _ in range(8):
        rho, fine = sample(c, R)
        w = np.where(_ball & np.isfinite(rho), np.maximum(np.nan_to_num(rho), 0), 0)
        if w.sum() <= 0:
            break
        move = np.array([(w.sum(axis=tuple(a for a in range(3) if a != k)) * _u).sum() for k in range(3)]) / w.sum() * R
        if np.linalg.norm(move) < 0.02 * R:
            break
        c = np.clip(c + move, lo, hi)
    return c, rho, fine


def _densest(levels):
    best = (-np.inf, None)
    for dx, blocks in levels:
        for le, a in blocks:
            i = np.unravel_index(np.argmax(np.nan_to_num(a, nan=-np.inf)), a.shape)
            if a[i] > best[0]:
                best = (a[i], le + (np.array(i) + 0.5) * dx)
    return best[1]


def focus_ladder(levels, domain, complete=True):
    """
    levels:  [(cell size (3,), [(left_edge (3,), 3D array)])], coarse to fine, of a non-negative field.
    domain:  (left_edge, right_edge) of the box.
    complete: coarse levels also hold data where a finer level covers them (layout "levels").
    Returns {"half": half box size, "chains": [{"radius": [...], "center": [[x, y, z], ...], "detail": [...]}]}.
    Each chain lists the same radii, wide first. The first shrinks onto the mass, the second grows
    outwards from the densest point (a small core in a massive cloud is missed by the first).
    """
    lo, hi = (np.asarray(v, float) for v in domain)
    half, sample = float((hi - lo).max() / 2), _Sampler(levels, complete)
    radii = [half * np.sqrt(3)]
    while radii[-1] * SHRINK >= MIN_CELLS * min(dx.max() for dx, _ in levels):
        radii.append(radii[-1] * SHRINK)

    def rung(c, R):
        if R > 0.95 * half:                                 # a view of the whole box is centred on the box
            c = (lo + hi) / 2; rho, fine = sample(c, R)
        else:
            c, rho, fine = _recentre(sample, c, R, lo, hi)
        return dict(radius=float(R), center=c.tolist(), detail=view_detail(rho), ok=bool(R >= MIN_CELLS * fine))

    mass, c = [], (lo + hi) / 2
    for R in radii:
        mass.append(rung(c, R)); c = np.array(mass[-1]["center"])
    dense, c = [], _densest(levels)
    for R in radii[::-1]:
        dense.append(rung(c, R)); c = np.array(dense[-1]["center"])
    chains = []
    for ch in (mass, dense[::-1]):
        n = next((i for i, r in enumerate(ch) if not r["ok"]), len(ch))
        n = max(n, 1)
        chains.append({k: [r[k] for r in ch[:n]] for k in ("radius", "center", "detail")})
    return {"half": half, "chains": chains}


def _reach(v):
    """Detail each rung stands for: the best deeper view reachable without falling below KEEP of it on the way."""
    out = v.copy()
    for j in range(len(v)):
        low = np.minimum.accumulate(v[j:])
        out[j] = v[j:][low - v[j:] >= np.log(KEEP)].max()
    return out


def _smooth(a, sigma):
    if sigma <= 0 or len(a) < 2:
        return a
    t = np.arange(len(a)); w = np.exp(-0.5 * ((t[:, None] - t[None]) / sigma) ** 2)
    return (w / w.sum(1, keepdims=True)) @ a


def focus_path(ladders, smooth=0.03):
    """
    {frame: {"target": [x, y, z], "radius": R, "view": half height of the view}} from {frame: ladder}.
    smooth: Gaussian smoothing of the path, as a share of the number of snapshots.
    """
    frames = sorted(ladders)
    L = [ladders[f] for f in frames]
    T, nc = len(L), len(L[0]["chains"])
    logR = np.log(max((c["radius"] for l in L for c in l["chains"]), key=len))
    n = len(logR)
    u, C = np.zeros((T, nc * n)), np.zeros((T, nc * n, 3))    # one state = (chain, rung)
    for t, l in enumerate(L):
        for k, ch in enumerate(l["chains"]):
            v = np.asarray(ch["detail"]); m = len(v)
            # deeper than this snapshot resolves: nothing to see, and worse the deeper (but one coarse snapshot
            # in a run must not throw the camera out)
            u[t, k * n:k * n + n] = np.log(FLOOR) - (logR[m - 1] - logR)
            u[t, k * n:k * n + m] = _reach(v) + WIDER * logR[:m]
            C[t, k * n:k * n + n] = np.asarray(ch["center"])[np.minimum(np.arange(n), m - 1)]
    lr = np.tile(logR, nc); zoom = np.abs(lr[:, None] - lr[None]); wide = np.exp(np.maximum(lr[:, None], lr[None]))
    most = max(1, int(np.ceil(n / max(1.0, FASTEST * T)))) * -np.log(SHRINK) * 1.001
    best, back = u[0], []
    for t in range(1, T):
        pan = np.linalg.norm(C[t - 1][:, None] - C[t][None], axis=2) / wide
        q = best[:, None] - np.where(zoom <= most, MOVE_COST * T * (zoom + pan), 1e9)
        back.append(q.argmax(0)); best = q.max(0) + u[t]
    j = [int(best.argmax())]
    for b in back[::-1]:
        j.append(int(b[j[-1]]))
    j = j[::-1]
    sigma = smooth * T
    r = _smooth(lr[j], sigma)
    tgt = []
    for t in range(T):                                      # centre at that radius, between the rungs
        k = j[t] // n * n
        tgt.append([np.interp(-r[t], -logR, C[t, k:k + n, a]) for a in range(3)])
    tgt = _smooth(np.asarray(tgt), sigma)
    return {f: {"target": [float(v) for v in c], "radius": float(np.exp(x)),
                "view": float(min(MARGIN * np.exp(x), 1.05 * l["half"]))} for f, c, x, l in zip(frames, tgt, r, L)}


def volume_ladder(data, field, scale=1.0, shift=0.0):
    """
    focus_ladder of loaded data (a FieldHierarchy of any layout, or one GridBlock) in exported
    coordinates, (x + shift) * scale. None when the field has nothing positive to look at.
    """
    if hasattr(data, "levels"):
        levels = [(np.asarray(lv.cell_size, float) * np.ones(3),
                   [(np.asarray(b.left_edge, float), b.fields[field]) for b in lv.blocks if field in b.fields])
                  for _, lv in sorted(data.levels.items())]
        complete = getattr(data, "layout", "blocks") == "levels"
    else:
        a, le = data.fields[field], np.asarray(data.left_edge, float)
        levels, complete = [((np.asarray(data.right_edge, float) - le) / np.asarray(a.shape), [(le, a)])], True
    levels = [lv for lv in levels if lv[1]]
    if not levels or any(np.ndim(a) != 3 for _, b in levels for _, a in b):
        return None
    # the box of the data that is exported (a region, or the whole domain)
    lo = np.min([le for _, b in levels for le, _ in b], axis=0)
    hi = np.max([le + dx * a.shape for dx, b in levels for le, a in b], axis=0)
    if getattr(data, "domain", None) is not None:           # blocks can stick out with ghost cells
        lo, hi = np.maximum(lo, data.domain[0]), np.minimum(hi, data.domain[1])
    if not max(np.nanmax(a) for _, b in levels for _, a in b) > 0:
        return None
    out = focus_ladder(levels, (lo, hi), complete)
    num = lambda v: float(f"{v:.6g}")
    return {"half": num(out["half"] * scale),
            "chains": [{"radius": [num(r * scale) for r in c["radius"]],
                        "center": [[num(v) for v in (np.asarray(p) + shift) * scale] for p in c["center"]],
                        "detail": [round(v, 4) for v in c["detail"]]} for c in out["chains"]]}


# ------------------------------------------------------------------
# the camera of a whole run, in sequence.json
# ------------------------------------------------------------------

# blender.json camera keys that set the distances or the fly-in by hand
HAND_KEYS = ("views", "far", "near", "keyframes", "form_value", "zoom_snapshots", "smooth_snapshots")


def camera_mode(camera):
    """"auto" or "core": blender.json camera "track", else "core" when a distance or fly-in is set by hand."""
    camera = camera or {}
    mode = camera.get("track") or ("core" if any(camera.get(k) for k in HAND_KEYS) else "auto")
    if mode not in ("auto", "core"):
        raise ValueError(f'camera track must be "auto" or "core", not {mode!r}')
    return mode


def sequence_auto_camera(manifest):
    """The "auto_camera" entry of sequence.json, from the "focus" facts of its first volume. {} if a frame has none."""
    ladders = {}
    for rec in manifest.get("frames", []):
        focus = next((f["focus"] for f in (rec.get("facts") or {}).values() if isinstance(f, dict) and f.get("focus")), None)
        if focus is None:
            return {}
        ladders[int(rec["frame"])] = focus
    if not ladders:
        return {}
    return {"frames": {f: {"target": [round(v, 6) for v in p["target"]], "view": float(f"{p['view']:.6g}")}
                       for f, p in focus_path(ladders).items()}}


def camera_distance(view, fov_deg):
    """Distance at which half the picture's height shows `view`, for a vertical field of view."""
    return view / math.tan(math.radians(fov_deg) / 2)
