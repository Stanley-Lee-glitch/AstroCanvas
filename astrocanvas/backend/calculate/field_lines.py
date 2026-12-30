"""
Magnetic field lines (streamlines of a vector field) for AstroCanvas.

numpy / scipy only, no Blender. Used by the pipeline's field_lines step (read by the WebGL viewer and
meant for the Blender side too (lines -> hair curves).

Sampler (anything with .vec(p), .scalar(name, p), .inside(p), .lo, .hi works)
  LevelField       a FieldHierarchy in the 'levels' layout (one complete uniform grid per AMR level).
                   Each point is sampled on the finest level that contains it with a full cell of
                   margin (trilinear, cell-centred); otherwise on the next coarser level.

Tracing and seeding
  seeds_flux_sphere   seeds on a sphere with probability |B.n| (line density follows field strength)
  seeds_hierarchical  such seeds on several spheres, from the whole box down to the finest AMR level
  trace_adaptive      RK4 along unit B in both directions, with steps that follow the local cell size
  trace_unified       one pool of lines over all scales in one snapshot
  UnifiedLineTracker  the same pool followed through a sequence of snapshots

Lines are stored as concatenated points + offsets (line i = points[offsets[i]:offsets[i+1]]).
A fixed random seed per call keeps the seeds of consecutive snapshots close, so animated lines
change gradually instead of jumping.
"""

from dataclasses import dataclass, field
from typing import Dict, Sequence

import numpy as np


@dataclass
class LineData:
    points: np.ndarray                              # (P, 3) float32
    offsets: np.ndarray                             # (L + 1,) int64
    fields: Dict[str, np.ndarray] = field(default_factory=dict)   # name -> (P,) per-point values
    seed_ids: np.ndarray = None                     # (L,) id of the seed that made each line
    seed_index: np.ndarray = None                   # (L,) index of the seed point within each line

    @property
    def n_lines(self):
        return len(self.offsets) - 1

    def line(self, i):
        return self.points[self.offsets[i]:self.offsets[i + 1]]


# ---------------------------------------------------------------------------
# Samplers
# ---------------------------------------------------------------------------

class LevelField:
    """
    Field on the 'levels' layout (a FieldHierarchy from load_volume(layout="levels"): one complete
    uniform grid per refinement level). A point is sampled on the finest level that contains it
    with a full cell of margin (trilinear, cell-centred); otherwise on the next coarser level;
    the coarsest level clamps at its edge.
    """

    def __init__(self, hierarchy, magnetic_field, velocity=None, density="density", time=None, domain=None):
        self.B = tuple(magnetic_field) if magnetic_field is not None else ()
        self.V = tuple(velocity) if velocity is not None else ()
        self.rho = density
        self.time = float(getattr(hierarchy, "time", 0.0) if time is None else time)
        names = []
        for n in (*self.B, *self.V, *((self.rho,) if self.rho else ())):
            if n not in names:
                names.append(n)
        self.levels = sorted(hierarchy.levels, reverse=True)                    # finest first
        if not self.levels:
            raise ValueError("LevelField: hierarchy has no levels.")
        self.grids = []
        for L in self.levels:
            blocks = hierarchy.levels[L].blocks
            if len(blocks) != 1:
                raise ValueError(f"LevelField needs layout='levels' (one GridBlock per level); "
                                 f"level {L} has {len(blocks)} blocks.")
            b = blocks[0]
            dx = np.asarray(hierarchy.levels[L].cell_size, dtype=np.float64)
            if dx.ndim == 0:
                dx = np.full(3, float(dx), dtype=np.float64)
            le = np.asarray(b.left_edge, dtype=np.float64)
            dims = np.asarray(b.dims, dtype=np.int64)
            re = le + dx * dims
            # Keep direct references to the loaded arrays for the current frame (no extra copy).
            self.grids.append(dict(level=L, left=le, right=re, dx=dx, dims=dims,
                                   data={n: b.fields[n] for n in names}))
        dom = domain if domain is not None else getattr(hierarchy, "domain", None)
        if dom is not None:
            self.lo = np.asarray(dom[0], dtype=np.float64)
            self.hi = np.asarray(dom[1], dtype=np.float64)
        else:
            coarsest = self.grids[-1]
            self.lo, self.hi = coarsest["left"].copy(), coarsest["right"].copy()

    def _velocity_snapshot(self):
        """Lightweight float32 copy holding only velocity, for UnifiedLineTracker's previous frame."""
        snap = LevelField.__new__(LevelField)
        snap.B, snap.V, snap.rho, snap.time = (), self.V, None, self.time
        snap.levels = list(self.levels)
        snap.lo, snap.hi = self.lo.copy(), self.hi.copy()
        snap.grids = [dict(level=g["level"], left=g["left"], right=g["right"], dx=g["dx"], dims=g["dims"],
                           data={n: np.asarray(g["data"][n], dtype=np.float32) for n in self.V})
                      for g in self.grids]
        return snap

    def _assign_level(self, p):
        """Index into self.grids (0 = finest) for each point in p (N, 3)."""
        idx = np.full(len(p), len(self.grids) - 1, dtype=np.int64)
        unassigned = np.ones(len(p), dtype=bool)
        for gi, g in enumerate(self.grids[:-1]):
            if not unassigned.any():
                break
            q = p[unassigned]
            hit = np.all((q >= g["left"] + g["dx"]) & (q <= g["right"] - g["dx"]), axis=1)
            if hit.any():
                where = np.flatnonzero(unassigned)[hit]
                idx[where] = gi
                unassigned[where] = False
        return idx

    def sample(self, names: Sequence[str], p):
        p = np.asarray(p, dtype=np.float64)
        out = np.zeros((len(names), len(p)), dtype=np.float32)
        if not len(p):
            return out
        gi = self._assign_level(p)
        for level_idx, g in enumerate(self.grids):
            m = np.flatnonzero(gi == level_idx)
            if not len(m):
                continue
            q = p[m]
            dims = g["dims"]
            f = (q - g["left"]) / g["dx"] - 0.5
            i0 = np.clip(np.floor(f).astype(np.int64), 0, np.maximum(dims - 2, 0))
            i1 = np.minimum(i0 + 1, dims - 1)
            t = np.clip(f - i0, 0.0, 1.0)
            wx = (1.0 - t[:, 0], t[:, 0])
            wy = (1.0 - t[:, 1], t[:, 1])
            wz = (1.0 - t[:, 2], t[:, 2])
            ix = (i0[:, 0], i1[:, 0])
            iy = (i0[:, 1], i1[:, 1])
            iz = (i0[:, 2], i1[:, 2])
            for k, n in enumerate(names):
                A = g["data"][n]
                acc = np.zeros(len(m), dtype=np.float64)
                for dx in (0, 1):
                    for dy in (0, 1):
                        wxy = wx[dx] * wy[dy]
                        for dz in (0, 1):
                            acc += (wxy * wz[dz]) * A[ix[dx], iy[dy], iz[dz]]
                out[k, m] = acc
        return out

    def vec(self, p):
        return self.sample(self.B, p).T

    def scalar(self, name, p):
        return self.sample((name,), p)[0]

    def vel(self, p):
        """Gas velocity (needs velocity field names)."""
        if not self.V:
            raise ValueError("LevelField has no velocity fields.")
        return self.sample(self.V, p).T

    def cell_size(self, p):
        """Width of the level cell that samples each point."""
        p = np.asarray(p, dtype=np.float64)
        if not len(p):
            return np.zeros(0, dtype=np.float64)
        dxs = np.array([float(np.min(g["dx"])) for g in self.grids], dtype=np.float64)
        return dxs[self._assign_level(p)]

    def inside(self, p):
        return np.all((p >= self.lo) & (p <= self.hi), axis=1)

    def densest(self, name=None):
        """Centre of the densest cell on the finest level (code units)."""
        name = self.rho if name is None else name
        g = self.grids[0]
        a = g["data"][name]
        ijk = np.array(np.unravel_index(int(np.argmax(a)), a.shape), dtype=np.float64)
        return g["left"] + (ijk + 0.5) * g["dx"]


# ---------------------------------------------------------------------------
# Tracing
# ---------------------------------------------------------------------------

def seeds_flux_sphere(F, n, radius, rng, oversample=40, centre=(0, 0, 0)):
    """Seeds on a sphere with probability |B.n|: the number of lines crossing it follows the flux."""
    u = rng.normal(size=(n * oversample, 3)); u /= np.linalg.norm(u, axis=1, keepdims=True)
    c = np.asarray(centre) + radius * u
    w = np.abs(np.sum(F.vec(c) * u, axis=1)) + 1e-30; w /= w.sum()
    return c[rng.choice(len(c), n, replace=False, p=w)]


def subset(lines: LineData, idx) -> LineData:
    pts, offs, f = [], [0], {k: [] for k in lines.fields}
    for i in idx:
        a, b = lines.offsets[i], lines.offsets[i + 1]
        pts.append(lines.points[a:b]); offs.append(offs[-1] + b - a)
        for k in f:
            f[k].append(lines.fields[k][a:b])
    if not pts:
        return LineData(lines.points[:0], np.zeros(1, np.int64), {k: v[:0] for k, v in lines.fields.items()},
                        np.zeros(0, int), np.zeros(0, int))
    si = lines.seed_index[list(idx)] if lines.seed_index is not None else None
    return LineData(np.concatenate(pts), np.array(offs, np.int64), {k: np.concatenate(v) for k, v in f.items()},
                    lines.seed_ids[list(idx)], si)


# ---------------------------------------------------------------------------
# Tracked lines: the same field lines followed from snapshot to snapshot
# ---------------------------------------------------------------------------
#
# In ideal MHD the field is frozen into the gas, so a field line moves with the gas. Each line keeps an id
# and its seed point; between two snapshots the seed is carried along the gas velocity (RK4, velocity
# linear in time between the snapshots) and the line is traced again from where the seed arrived.
# Every line is resampled to a fixed number of points with the seed in the middle, so point j of a line
# in one snapshot matches point j in the next and the viewer / Blender can move the line smoothly
# instead of cross-fading two unrelated sets.

def advect(F0, F1, p, dt, nsub=None, courant=0.5, max_sub=400):
    """Carry points p (absolute coordinates) with the gas from F0's time to F0's time + dt.
    Velocity at (x, s) = (1 - s) F0.vel(x) + s F1.vel(x), s in [0, 1]. nsub=None picks the number of
    substeps so that no point moves more than `courant` of its local cell per substep."""
    p = np.asarray(p, np.float64).copy()
    if not len(p):
        return p
    if nsub is None:
        d = np.linalg.norm(F0.vel(p), axis=1) * abs(dt) / F0.cell_size(p)
        nsub = int(np.clip(np.ceil(np.max(d) / courant), 2, max_sub))
    h = dt / nsub

    def v(x, s):
        return (1 - s) * F0.vel(x) + s * F1.vel(x)

    for i in range(nsub):
        s0, sm, s1 = i / nsub, (i + 0.5) / nsub, (i + 1) / nsub
        k1 = v(p, s0); k2 = v(p + 0.5 * h * k1, sm); k3 = v(p + 0.5 * h * k2, sm); k4 = v(p + h * k3, s1)
        p += h / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
    return p


def _resample(pts, n, core=None, r0=0.0):
    """n points along the polyline pts (m, 3), evenly spaced in arc length; with `core`, spaced in proportion to the
    distance to it (plus r0), so a long line still bends smoothly where it passes close by."""
    if len(pts) == 1:
        return np.repeat(pts, n, 0)
    ds = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    if core is not None:
        ds = ds / (np.linalg.norm(0.5 * (pts[1:] + pts[:-1]) - core, axis=1) + r0)
    s = np.concatenate([[0], np.cumsum(ds)])
    if s[-1] <= 0:
        return np.repeat(pts[:1], n, 0)
    t = np.linspace(0, s[-1], n)
    return np.stack([np.interp(t, s, pts[:, k]) for k in range(3)], 1)


def resample_lines(lines: LineData, n=96, core=None, r0=0.0):
    """(L, n, 3): each line resampled to n points, the seed at index n // 2 (back half and front half
    each spread along their own length, see _resample), so the same index is the same part of a line over time."""
    out = np.zeros((lines.n_lines, n, 3))
    h = n // 2
    for i in range(lines.n_lines):
        L = lines.line(i); si = int(lines.seed_index[i])
        out[i, :h + 1] = _resample(L[:si + 1], h + 1, core, r0)
        out[i, h:] = _resample(L[si:], n - h, core, r0)
    return out


# ---------------------------------------------------------------------------
# Unified global field lines: one pool across all scales
# ---------------------------------------------------------------------------

def _domain_scales(F):
    """(R_max, R_min) in code units: half the box's shortest side, and the smallest scale to seed lines at:
    8 cells of the finest level (what a close view of the core resolves), but no more than a quarter of that
    level's side."""
    R_max = 0.5 * float(np.min(F.hi - F.lo))
    if not hasattr(F, "grids"):
        return R_max, min(8.0 * F.dx, 0.25 * R_max)
    g = F.grids[0]
    return R_max, min(8.0 * float(np.min(g["dx"])), 0.25 * float(np.min(g["right"] - g["left"])), 0.25 * R_max)


def _box(F):
    """Centre of the box and half its longest side: what the stored points are relative to, so |x| <= 1."""
    return 0.5 * (F.lo + F.hi), 0.5 * float(np.max(F.hi - F.lo))


def _integrate_adaptive(F, seeds, sign, max_len, R_min, R_max, bmin=0.0, max_steps=1000):
    """Adaptive-step RK4 streamline integration across the domain using local cell_size.
    `max_len` may be a scalar or a per-seed 1D array."""
    p = np.asarray(seeds, dtype=np.float64).copy()
    n_seeds = len(p)
    if not n_seeds:
        return np.zeros((0, 1, 3), dtype=np.float64), np.zeros(0, dtype=np.int64)
    max_len_arr = np.broadcast_to(np.asarray(max_len, dtype=np.float64), (n_seeds,))
    P = [p.copy()]
    alive = F.inside(p)
    arc = np.zeros(n_seeds, dtype=np.float64)
    ds_min = R_min / 60.0
    ds_max = R_max / 60.0

    def f(q):
        v = F.vec(q)
        m = np.linalg.norm(v, axis=1, keepdims=True)
        return v / np.maximum(m, 1e-30), m[:, 0]

    for _ in range(max_steps):
        if not alive.any():
            break
        idx = np.flatnonzero(alive)
        pa = p[idx]
        ds = np.clip(0.5 * F.cell_size(pa), ds_min, ds_max)[:, None] * sign
        k1, m = f(pa)
        k2, _ = f(pa + 0.5 * ds * k1)
        k3, _ = f(pa + 0.5 * ds * k2)
        k4, _ = f(pa + ds * k3)
        qa = pa + (ds / 6.0) * (k1 + 2.0 * k2 + 2.0 * k3 + k4)
        step_len = np.linalg.norm(qa - pa, axis=1)
        ok = F.inside(qa) & (m > bmin) & ((arc[idx] + step_len) <= max_len_arr[idx])
        alive[idx] = ok
        upd = idx[ok]
        if len(upd):
            p[upd] = qa[ok]
            arc[upd] += step_len[ok]
        P.append(p.copy())
    P = np.stack(P, 1)
    n = 1 + np.any(np.diff(P, axis=1) != 0, axis=2).sum(1)
    return P, n


def trace_adaptive(F, seeds, R_min, R_max, max_len=None, bmin=0.0, fields=("Bmag",), min_points=5) -> LineData:
    """Trace from each seed forwards and backwards across the domain with adaptive RK4 steps.
    `max_len` may be a scalar or a per-seed 1D array."""
    max_len = float(4.0 * R_max) if max_len is None else np.asarray(max_len, dtype=np.float64)
    Pf, nf = _integrate_adaptive(F, seeds, +1.0, 0.5 * max_len, R_min, R_max, bmin)
    Pb, nb = _integrate_adaptive(F, seeds, -1.0, 0.5 * max_len, R_min, R_max, bmin)
    pts, offs, ids, si = [], [0], [], []
    for i in range(len(seeds)):
        L = np.concatenate([Pb[i, :nb[i]][::-1], Pf[i, 1:nf[i]]])
        if len(L) < min_points:
            continue
        pts.append(L); offs.append(offs[-1] + len(L)); ids.append(i); si.append(nb[i] - 1)
    if not pts:
        return LineData(np.zeros((0, 3), np.float32), np.zeros(1, np.int64),
                        {n: np.zeros(0, np.float32) for n in fields},
                        np.zeros(0, int), np.zeros(0, int))
    pts = np.concatenate(pts).astype(np.float32)
    out = {n: (np.linalg.norm(F.vec(pts), axis=1) if n == "Bmag" else F.scalar(n, pts)).astype(np.float32)
           for n in fields}
    return LineData(pts, np.array(offs, np.int64), out, np.array(ids), np.array(si))


def seeds_hierarchical(F, n_total, rng, core, R_min, R_max):
    """Seeds spread evenly over spheres of logarithmically spaced radii, from R_max (about the box centre)
    down to R_min (about the core): five, or more when the range is over a factor 128. On each sphere the seeds follow the
    magnetic flux |B.n|, so line density follows field strength at every scale."""
    n_shells = max(5, 1 + int(round(np.log2(R_max / R_min) / 1.75)))
    radii = np.geomspace(0.75 * R_max, 0.6 * R_min, n_shells)
    per_shell = max(8, int(np.ceil(n_total / n_shells)))
    parts = [seeds_flux_sphere(F, per_shell, float(r), rng, centre=_box(F)[0] if i == 0 else core)
             for i, r in enumerate(radii)]
    seeds = np.vstack(parts)
    return seeds[F.inside(seeds)]


def _line_metadata(P_abs, bmag, core, R_min, R_max):
    """Per-line characteristic scale r_scale (closest approach to core, code units) and median log10(|B|)."""
    if not len(P_abs):
        return np.zeros(0, np.float32), np.zeros(0, np.float32)
    d_core = np.linalg.norm(P_abs - core[None, None, :], axis=2)
    r_scale = np.clip(np.min(d_core, axis=1), R_min * 0.25, R_max).astype(np.float32)
    logB = np.log10(np.maximum(np.median(bmag, axis=1), 1e-30)).astype(np.float32)
    return r_scale, logB


def _seed_max_len(seeds, core, R_min, R_max):
    """Per-seed integration length proportional to distance from core so small lines
    keep all their points at small scales while large ones span the whole box."""
    if not len(seeds):
        return np.zeros(0, dtype=np.float64)
    d = np.linalg.norm(seeds - core[None, :], axis=1)
    return np.clip(10.0 * d, 48.0 * R_min, 4.0 * R_max)


def _dedupe_scale_aware(lines: LineData, core, R_min, sep_frac=0.08, keep_acc=None):
    """Scale-aware Jobard-Lefer deduplication: drop a line when >50% of it lies within
    `sep_frac * max(r_line, R_min)` of already-kept lines, preventing flux-peak pileups."""
    from scipy.spatial import cKDTree
    keep, acc = [], (np.empty((0, 3)) if keep_acc is None else keep_acc)
    for i in range(lines.n_lines):
        L = lines.line(i)
        r_line = max(float(np.min(np.linalg.norm(L - core[None, :], axis=1))), R_min)
        min_sep = sep_frac * r_line
        if len(acc) and np.mean(cKDTree(acc).query(L[::3])[0] < min_sep) > 0.5:
            continue
        keep.append(i)
        acc = np.vstack([acc, L[::2]])
    return keep, acc


def _scale_bins(P, core, R_min, R_max):
    """(bin of each line, number of bins): lines binned by the log of their closest approach to the core."""
    n = max(5, int(round(np.log2(R_max / R_min) / 1.75)))
    r = np.array([np.linalg.norm(p - core, axis=1).min() for p in P]).reshape(-1)
    b = np.log(np.maximum(r, 1e-30) / R_min) / np.log(R_max / R_min) * n
    return np.clip(b, 0, n - 1).astype(int), n


def _pick_scarce(lines, keep, n, core, R_min, R_max, have=()):
    """n of the lines `keep`, each time one at the scale that has the fewest lines so far, counting the
    lines `have` (arrays of points) too."""
    bins, n_bins = _scale_bins([lines.line(i) for i in keep], core, R_min, R_max)
    count = np.bincount(_scale_bins(have, core, R_min, R_max)[0], minlength=n_bins)
    waiting = [[i for i, b in zip(keep, bins) if b == k] for k in range(n_bins)]
    picked = []
    while len(picked) < n and any(waiting):
        b = min((b for b in range(n_bins) if waiting[b]), key=lambda b: count[b])
        picked.append(waiting[b].pop(0))
        count[b] += 1
    return sorted(picked)


def _retire(P, n_lines, core, R_min, R_max, share=0.1):
    """Indices of tracked lines to replace, newest first, at the scales that hold more than 1.25 x their even
    part of the pool; at most `share` of the pool per snapshot. Without this a run that zooms in (collapse,
    new AMR levels) would keep the lines, and the scales, it started with."""
    bins, n_bins = _scale_bins(P, core, R_min, R_max)
    count = np.bincount(bins, minlength=n_bins)
    out = []
    while len(out) < int(share * n_lines) and count.max() > 1.25 * n_lines / n_bins:
        b = int(np.argmax(count))
        out.append(max(i for i in np.flatnonzero(bins == b) if i not in out))
        count[b] -= 1
    return out


def trace_unified(F, n_lines=200, seed=1, npts=96, sep_frac=0.08):
    """Trace one unified global pool of field lines for a single snapshot (untracked)."""
    R_max, R_min = _domain_scales(F)
    box_c, box_R = _box(F)
    core = F.densest()
    rng = np.random.default_rng(seed)
    seeds = seeds_hierarchical(F, int(n_lines * 1.8), rng, core, R_min, R_max)
    L = trace_adaptive(F, seeds, R_min, R_max, max_len=_seed_max_len(seeds, core, R_min, R_max))
    if L.n_lines:
        keep, _ = _dedupe_scale_aware(L, core, R_min, sep_frac=sep_frac)
        if len(keep) > n_lines:
            keep = _pick_scarce(L, keep, n_lines, core, R_min, R_max)
        L = subset(L, keep)
    P = resample_lines(L, npts, core, R_min) if L.n_lines else np.zeros((0, npts, 3))
    bmag = np.linalg.norm(F.vec(P.reshape(-1, 3)), axis=1).reshape(len(P), npts) if len(P) else np.zeros((0, npts))
    r_scale, logB = _line_metadata(P, bmag, core, R_min, R_max)
    return dict(
        time=F.time, core=core,
        sets=dict(unified=dict(
            points=((P - box_c) / box_R).astype(np.float32).reshape(-1, 3),
            offsets=np.arange(len(P) + 1, dtype=np.int64) * npts,
            bmag=bmag.astype(np.float32).reshape(-1),
            r_scale=r_scale, logB=logB,
            centre=box_c, R=box_R,
        )),
    )


class UnifiedLineTracker:
    """Follows one unified global pool of field lines across snapshots.
    step(F) returns (frame, gap): gap = lines carried over from the previous snapshot, survived, and jumped
    (replaced because they ended up too far from where the gas carried them); None for the first snapshot.
    Each line carries per-line r_scale (closest approach to core) and logB (median log10|B|)
    so the viewer and Blender can filter by FOV and B-field bands interactively."""

    def __init__(self, n_lines=140, seed=1, npts=96, max_jump=0.25, log=print):
        self.n_lines, self.seed, self.npts = int(n_lines), seed, npts
        self.max_jump, self.log = max_jump, log
        self.seeds = np.zeros((0, 3), dtype=np.float64)
        self.ids = np.zeros(0, dtype=int)
        self.resampled = np.zeros((0, npts, 3), dtype=np.float64)
        self.next_id = 0
        self.prev, self.k = None, 0

    def restore_from_frame(self, frame_dict, prev_field, k=1):
        """Restore unified tracker state from a previously exported HDF5 frame + its velocity sampler (for --resume)."""
        self.prev = prev_field._velocity_snapshot() if hasattr(prev_field, "_velocity_snapshot") else prev_field
        self.k = int(k)
        d = (frame_dict.get("sets") or {}).get("unified")
        if not d:
            return
        ids = np.asarray(d.get("ids", []), dtype=int)
        if not len(ids):
            return
        pts = np.asarray(d["points"], dtype=np.float64).reshape(len(ids), self.npts, 3)
        c = np.asarray(d["centre"], dtype=np.float64)
        R = float(d["R"])
        P_abs = pts * R + c
        self.seeds = P_abs[:, self.npts // 2].copy()
        self.ids = ids
        self.resampled = P_abs
        self.next_id = int(ids.max()) + 1

    def step(self, F, label=None):
        from scipy.spatial import cKDTree
        k = self.k
        R_max, R_min = _domain_scales(F)
        box_c, box_R = _box(F)
        core = F.densest()          # not smoothed in time: a lag would be larger than the smallest lines
        old_ids, old_seeds = self.ids, self.seeds
        probe1 = None
        if self.prev is not None and len(old_ids):
            dt = F.time - self.prev.time
            probe = self.resampled[:, ::6]
            moved = advect(self.prev, F, np.vstack([old_seeds, probe.reshape(-1, 3)]), dt)
            new_seeds = moved[:len(old_ids)]
            probe1 = moved[len(old_ids):].reshape(probe.shape)
        else:
            new_seeds = old_seeds
        inside = F.inside(new_seeds) if len(new_seeds) else np.zeros(0, bool)
        ids_in, seeds_in = old_ids[inside], new_seeds[inside]
        len_in = _seed_max_len(seeds_in, core, R_min, R_max)
        Lold = trace_adaptive(F, seeds_in, R_min, R_max, max_len=len_in) if len(seeds_in) else None
        kept_ids, kept_pts = [], []
        acc = None
        jumped = 0
        if Lold is not None and Lold.n_lines:
            lid = ids_in[Lold.seed_ids]
            cand_pts = resample_lines(Lold, self.npts, core, R_min)
            cand_ids = list(lid)
            if probe1 is not None and self.max_jump is not None:
                idx_old = {int(i): j for j, i in enumerate(old_ids)}
                ok = []
                for j, i in enumerate(cand_ids):
                    tree = cKDTree(cand_pts[j])
                    # relative to the line's own size (its length is 4 of these), so small lines are checked too
                    size = len_in[Lold.seed_ids[j]] / 4.0
                    dist_r = float(np.median(tree.query(probe1[idx_old[int(i)]])[0]) / size)
                    if dist_r > self.max_jump:
                        jumped += 1
                        continue
                    ok.append(j)
                if jumped:
                    cand_ids = [cand_ids[j] for j in ok]
                    cand_pts = cand_pts[ok] if ok else np.zeros((0, self.npts, 3))
            drop = set(_retire(cand_pts, self.n_lines, core, R_min, R_max))
            if drop:
                ok = [j for j in range(len(cand_ids)) if j not in drop]
                cand_ids, cand_pts = [cand_ids[j] for j in ok], cand_pts[ok]
            if cand_ids:
                kept_ids += cand_ids
                kept_pts.append(cand_pts)
                acc = np.vstack([cand_pts[j, ::2] for j in range(len(cand_ids))])
        survived = len(kept_ids)
        if len(kept_ids) < self.n_lines:
            rng = np.random.default_rng(self.seed + 7919 * k)
            need = self.n_lines - len(kept_ids)
            s = seeds_hierarchical(F, max(int(need * 3), 60), rng, core, R_min, R_max)
            Lnew = trace_adaptive(F, s, R_min, R_max, max_len=_seed_max_len(s, core, R_min, R_max))
            if Lnew.n_lines:
                keep, _ = _dedupe_scale_aware(Lnew, core, R_min, sep_frac=0.08, keep_acc=acc)
                if keep:
                    if len(keep) > need:
                        keep = _pick_scarce(Lnew, keep, need, core, R_min, R_max,
                                            have=kept_pts[0] if kept_pts else ())
                    sub = subset(Lnew, keep)
                    kept_ids += list(range(self.next_id, self.next_id + sub.n_lines))
                    self.next_id += sub.n_lines
                    kept_pts.append(resample_lines(sub, self.npts, core, R_min))
        P = np.concatenate(kept_pts) if kept_pts else np.zeros((0, self.npts, 3))
        ids = np.array(kept_ids, int)
        bmag = np.linalg.norm(F.vec(P.reshape(-1, 3)), axis=1).reshape(len(ids), self.npts) if len(ids) else np.zeros((0, self.npts))
        r_scale, logB = _line_metadata(P, bmag, core, R_min, R_max)
        self.seeds = P[:, self.npts // 2] if len(P) else np.zeros((0, 3))
        self.ids = ids
        self.resampled = P
        fr = dict(
            time=F.time, core=core,
            sets=dict(unified=dict(
                ids=ids, points=((P - box_c) / box_R).astype(np.float32), bmag=bmag.astype(np.float32),
                r_scale=r_scale, logB=logB,
                centre=box_c, R=box_R,
                new=np.arange(len(ids)) >= survived,
            )),
        )
        tag = label if label is not None else f"t={F.time:.5g}"
        self.log(f"tracked {tag}: unified {len(ids)} ({int(fr['sets']['unified']['new'].sum())} new, {jumped} jumped)")
        gap = None if self.prev is None else dict(carried=len(old_ids), survived=survived, jumped=jumped)
        self.prev = F._velocity_snapshot() if hasattr(F, "_velocity_snapshot") else F
        self.k += 1
        return fr, gap


def dense_lines(frames):
    """Turn a sequence of raw frames ({frame_num: frame_dict} from export/lines.read_lines)
    into dense arrays for Blender or plots.

    Returns [dict(id (lower-case name), name, keys (K,) frame numbers, ids (U,) every line id that ever appears,
    points (K, U, N, 3) in code units, bmag (K, U, N), alive (K, U) bool, R (code units), centre (K, 3),
    scale, shift (K, 3): world = (points + shift) * scale)].
    A line that is not alive in a frame keeps the shape of its nearest alive frame, so it can fade in or out
    where it is. Untracked lines come back with one id per line and frame, stretched to the longest line."""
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
