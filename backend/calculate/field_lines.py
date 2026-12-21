"""
Magnetic field lines (streamlines of a vector field) for AstroCanvas.

numpy / scipy only, no Blender. Used by the pipeline's field_lines step (read by the WebGL viewer and
meant for the Blender side too (lines -> hair curves).

Samplers (anything with .vec(p), .scalar(name, p), .inside(p), .lo, .hi works)
  UniformField     a vector field on one uniform grid
  LevelField       a FieldHierarchy in the 'levels' layout (one complete uniform grid per AMR level).
                   Each point is sampled on the finest level that contains it with a full cell of
                   margin (trilinear, cell-centred); otherwise on the next coarser level.
  SphereView       a sampler re-centred on a point and limited to a sphere (one "line set")

Tracing and seeding
  trace            RK4 along unit B in both directions, stops at the view edge / weak field / max length
  seeds_flux_sphere  seeds on a sphere with probability |B.n| (line density follows field strength)
  seeds_density    seeds with probability rho^power (lines where the gas is)
  dedupe           drop lines that run along an already kept one
  trace_line_sets  several sets of lines (each a sphere of radius R about a centre) in one snapshot
  track_line_sets  the same sets followed through a sequence of snapshots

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

class UniformField:
    """Vector field on a uniform cell-centred grid; x = 1D cell centres (same on all axes),
    comps = three arrays indexed [x, y, z]."""

    def __init__(self, x, comps, scalars=None, vel=None):
        self.x0, self.dx = float(x[0]), float(x[1] - x[0])
        self.comps, self.scalars, self.vcomps = comps, scalars or {}, vel
        self.lo, self.hi = float(x[0]), float(x[-1])

    def _idx(self, p):
        return ((p - self.x0) / self.dx).T

    def vec(self, p):
        from scipy.ndimage import map_coordinates
        i = self._idx(p)
        return np.stack([map_coordinates(c, i, order=1, mode="nearest") for c in self.comps], -1)

    def scalar(self, name, p):
        from scipy.ndimage import map_coordinates
        return map_coordinates(self.scalars[name], self._idx(p), order=1, mode="nearest")

    def vel(self, p):
        from scipy.ndimage import map_coordinates
        i = self._idx(p)
        return np.stack([map_coordinates(c, i, order=1, mode="nearest") for c in self.vcomps], -1)

    def cell_size(self, p):
        return np.full(len(p), self.dx)

    def inside(self, p):
        return np.all((p >= self.lo) & (p <= self.hi), axis=1)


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
        """Lightweight float32 copy holding only velocity, for LineTracker's previous frame."""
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


class SphereView:
    """Field re-centred on `centre`, limited to a sphere of radius R (coordinates relative to centre)."""

    def __init__(self, F, centre, R):
        self.F, self.c, self.R = F, np.asarray(centre, float), float(R)
        self.lo, self.hi = -self.R, self.R

    def vec(self, p):
        return self.F.vec(p + self.c)

    def scalar(self, name, p):
        return self.F.scalar(name, p + self.c)

    def inside(self, p):
        return np.linalg.norm(p, axis=1) < self.R


# ---------------------------------------------------------------------------
# Tracing
# ---------------------------------------------------------------------------

def _integrate(F, seeds, ds, nmax, bmin):
    P = [seeds.copy()]; alive = np.ones(len(seeds), bool); p = seeds.copy()

    def f(q):
        v = F.vec(q); m = np.linalg.norm(v, axis=1, keepdims=True)
        return v / np.maximum(m, 1e-30), m[:, 0]

    for _ in range(nmax):
        k1, m = f(p); k2, _ = f(p + 0.5 * ds * k1); k3, _ = f(p + 0.5 * ds * k2); k4, _ = f(p + ds * k3)
        q = p + ds / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
        alive &= F.inside(q) & (m > bmin)
        p = np.where(alive[:, None], q, p)
        P.append(p.copy())
        if not alive.any():
            break
    P = np.stack(P, 1)
    n = 1 + np.any(np.diff(P, axis=1) != 0, axis=2).sum(1)
    return P, n


def trace(F, seeds, ds=0.01, max_len=4.0, bmin=0.0, fields=("Bmag",), min_points=5) -> LineData:
    """Trace from each seed forwards and backwards (RK4 on the unit field, step ds)."""
    nmax = int(max_len / ds / 2)
    Pf, nf = _integrate(F, seeds, +ds, nmax, bmin)
    Pb, nb = _integrate(F, seeds, -ds, nmax, bmin)
    pts, offs, ids, si = [], [0], [], []
    for i in range(len(seeds)):
        L = np.concatenate([Pb[i, :nb[i]][::-1], Pf[i, 1:nf[i]]])
        if len(L) < min_points:
            continue
        pts.append(L); offs.append(offs[-1] + len(L)); ids.append(i); si.append(nb[i] - 1)
    if not pts:
        return LineData(np.zeros((0, 3), np.float32), np.zeros(1, np.int64), {n: np.zeros(0, np.float32) for n in fields},
                        np.zeros(0, int), np.zeros(0, int))
    pts = np.concatenate(pts).astype(np.float32)
    out = {n: (np.linalg.norm(F.vec(pts), axis=1) if n == "Bmag" else F.scalar(n, pts)).astype(np.float32) for n in fields}
    return LineData(pts, np.array(offs, np.int64), out, np.array(ids), np.array(si))


def seeds_flux_sphere(F, n, radius, rng, oversample=40, centre=(0, 0, 0)):
    """Seeds on a sphere with probability |B.n|: the number of lines crossing it follows the flux."""
    u = rng.normal(size=(n * oversample, 3)); u /= np.linalg.norm(u, axis=1, keepdims=True)
    c = np.asarray(centre) + radius * u
    w = np.abs(np.sum(F.vec(c) * u, axis=1)) + 1e-30; w /= w.sum()
    return c[rng.choice(len(c), n, replace=False, p=w)]


def seeds_density(F, n, rng, extent, name="rho", power=0.5, oversample=60):
    """Seeds in the cube [-extent, extent]^3 with probability rho^power."""
    c = rng.uniform(-extent, extent, (n * oversample, 3))
    w = np.maximum(F.scalar(name, c), 0) ** power + 1e-30; w /= w.sum()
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


def dedupe(lines: LineData, min_sep) -> LineData:
    """Keep long lines first; drop a line when most of it lies within min_sep of kept ones."""
    from scipy.spatial import cKDTree
    keep, acc = [], np.empty((0, 3))
    for i in np.argsort(-np.diff(lines.offsets)):
        L = lines.line(i)
        if len(acc) and np.mean(cKDTree(acc).query(L[::3])[0] < min_sep) > 0.5:
            continue
        keep.append(i); acc = np.vstack([acc, L[::2]])
    return subset(lines, sorted(keep))


def trace_line_sets(F, sets, steps_per_radius=150, seed=1):
    """Trace each set of `sets` on sampler `F` (e.g. a LevelField). A set is (name, radius R (code units),
    centre "origin" or "core" (densest cell), flux seeds, extra seeds in dense gas (fraction of the flux seeds),
    minimum line separation (x R)). Returns dict(time, core, sets={name: dict(points (units of R,
    about centre), offsets, bmag, centre, R)})."""
    density_name = getattr(F, "rho", "rho")
    core = F.densest()
    out = dict(time=F.time, core=core, sets={})
    for name, R, where, ns, dfrac, sep in sets:
        c = np.zeros(3) if where == "origin" else core
        V = SphereView(F, c, R); rng = np.random.default_rng(seed)
        s = np.vstack([seeds_flux_sphere(V, ns, 0.55 * R, rng),
                       seeds_density(V, int(ns * dfrac), rng, 0.4 * R, name=density_name)])
        L = dedupe(trace(V, s, ds=R / steps_per_radius, max_len=4 * R), sep * R)
        out["sets"][name] = dict(points=(L.points / R).astype(np.float32), offsets=L.offsets,
                                 bmag=L.fields["Bmag"], centre=c, R=R)
    return out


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


def _resample(pts, n):
    """n points evenly spaced in arc length along the polyline pts (m, 3)."""
    if len(pts) == 1:
        return np.repeat(pts, n, 0)
    s = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    if s[-1] <= 0:
        return np.repeat(pts[:1], n, 0)
    t = np.linspace(0, s[-1], n)
    return np.stack([np.interp(t, s, pts[:, k]) for k in range(3)], 1)


def resample_lines(lines: LineData, n=96):
    """(L, n, 3): each line resampled to n points, the seed at index n // 2 (back half and front half
    each spread evenly along their own length), so the same index is the same part of a line over time."""
    out = np.zeros((lines.n_lines, n, 3))
    h = n // 2
    for i in range(lines.n_lines):
        L = lines.line(i); si = int(lines.seed_index[i])
        out[i, :h + 1] = _resample(L[:si + 1], h + 1)
        out[i, h:] = _resample(L[si:], n - h)
    return out


def _dedupe_ordered(lines: LineData, order, min_sep, keep_acc=None):
    """Like dedupe but in a given order (older tracks first); keep_acc = points already claimed."""
    from scipy.spatial import cKDTree
    keep, acc = [], (np.empty((0, 3)) if keep_acc is None else keep_acc)
    for i in order:
        L = lines.line(i)
        if len(acc) and np.mean(cKDTree(acc).query(L[::3])[0] < min_sep) > 0.5:
            continue
        keep.append(i); acc = np.vstack([acc, L[::2]])
    return keep, acc


class LineTracker:
    """Follows line sets from snapshot to snapshot: call step(F) once per snapshot sampler, in time order.
    step returns (frame, gap): frame as in track_line_sets, gap = accuracy of the step from the previous
    snapshot (None for the first). The state kept between calls is the seeds and ids of the lines and a
    lightweight float32 velocity copy of the previous frame."""

    def __init__(self, sets, steps_per_radius=150, seed=1, npts=96, old_sep=0.3, log=print):
        self.sets = [tuple(x) for x in sets]
        self.steps_per_radius, self.seed, self.npts, self.old_sep, self.log = steps_per_radius, seed, npts, old_sep, log
        self.state = {name: dict(seeds=np.zeros((0, 3)), ids=np.zeros(0, int), resampled=np.zeros((0, npts, 3)))
                      for name, *_ in self.sets}
        self.next_id = {name: 0 for name, *_ in self.sets}
        self.prev, self.k = None, 0

    def step(self, F, label=None):
        from scipy.spatial import cKDTree
        k = self.k
        density_name = getattr(F, "rho", "rho")
        core = F.densest()
        fr = dict(time=F.time, core=core, sets={}); gap = {}
        if self.prev is not None:
            dt = F.time - self.prev.time
        for si, (name, R, where, ns, dfrac, sep) in enumerate(self.sets):
            st = self.state[name]
            c = np.zeros(3) if where == "origin" else core
            V = SphereView(F, c, R)
            ds, max_len = R / self.steps_per_radius, 4 * R
            old_ids, old_seeds = st["ids"], st["seeds"]
            g = None
            if self.prev is not None and len(old_ids):
                # carry the seeds and (a few points of) the old lines with the gas
                probe = st["resampled"][:, ::6]                                        # (L, m, 3) absolute
                moved = advect(self.prev, F, np.vstack([old_seeds, probe.reshape(-1, 3)]), dt)
                new_seeds = moved[:len(old_ids)]; probe1 = moved[len(old_ids):].reshape(probe.shape)
                mid = 0.5 * (old_seeds + new_seeds)              # how much the velocity field itself changed over the gap
                u0, u1 = self.prev.vel(mid), F.vel(mid)
                disp = np.linalg.norm(new_seeds - old_seeds, axis=1)
                g = dict(n=len(old_ids), disp_R=disp / R, disp_cells=disp / self.prev.cell_size(old_seeds),
                         dv=np.linalg.norm(u1 - u0, axis=1) / np.maximum(0.5 * (np.linalg.norm(u0, axis=1)
                                                                               + np.linalg.norm(u1, axis=1)), 1e-30),
                         probe=probe1)
            else:
                new_seeds = old_seeds
            inside = np.linalg.norm(new_seeds - c, axis=1) < 0.9 * R
            if g is not None:
                c0 = st.get("centre", c)
                g["rel_R"] = np.linalg.norm((new_seeds - c) - (old_seeds - c0), axis=1) / R   # motion seen from the set's centre
                g["left"] = int((~inside).sum())
            ids, s_rel = old_ids[inside], new_seeds[inside] - c
            Lold = trace(V, s_rel, ds=ds, max_len=max_len) if len(s_rel) else None
            kept_ids, kept_pts, acc = [], [], None
            if Lold is not None and Lold.n_lines:
                lid = ids[Lold.seed_ids]
                order = np.argsort(lid, kind="stable")                                  # oldest id first
                keep, acc = _dedupe_ordered(Lold, order, self.old_sep * sep * R)
                sub = subset(Lold, sorted(keep))
                kept_ids += list(lid[sorted(keep)]); kept_pts.append(resample_lines(sub, self.npts))
            survived = len(kept_ids)
            # top up with fresh seeds where lines are missing
            target = ns + int(ns * dfrac)
            if len(kept_ids) < target:
                rng = np.random.default_rng(self.seed + 7919 * k + 31 * si)
                s = np.vstack([seeds_flux_sphere(V, ns, 0.55 * R, rng),
                               seeds_density(V, int(ns * dfrac), rng, 0.4 * R, name=density_name)])
                Lnew = trace(V, s, ds=ds, max_len=max_len)
                if Lnew.n_lines:
                    order = np.argsort(-np.diff(Lnew.offsets))
                    keep, _ = _dedupe_ordered(Lnew, order, sep * R, acc)
                    keep = keep[:target - len(kept_ids)]
                    if keep:
                        sub = subset(Lnew, sorted(keep))
                        n_new = len(keep)
                        kept_ids += list(range(self.next_id[name], self.next_id[name] + n_new)); self.next_id[name] += n_new
                        kept_pts.append(resample_lines(sub, self.npts))
            P = np.concatenate(kept_pts) if kept_pts else np.zeros((0, self.npts, 3))
            ids = np.array(kept_ids, int)
            bmag = np.linalg.norm(V.vec(P.reshape(-1, 3)), axis=1).reshape(len(ids), self.npts) if len(ids) else np.zeros((0, self.npts))
            if g is not None:
                # flux-freezing check: advected old line points vs the line retraced from the advected seed
                fe, idx_old = [], {int(i): j for j, i in enumerate(old_ids)}
                for j, i in enumerate(ids[:survived]):
                    tree = cKDTree(P[j] + c)
                    fe.append(np.median(tree.query(g["probe"][idx_old[int(i)]])[0]) / R)
                g.update(freeze_R=np.array(fe), survived=survived,
                         short=int(inside.sum()) - (Lold.n_lines if Lold is not None else 0))
                g.pop("probe")
                gap[name] = g
            st.update(seeds=P[:, self.npts // 2] + c, ids=ids, resampled=P + c, centre=c)
            fr["sets"][name] = dict(ids=ids, points=(P / R).astype(np.float32), bmag=bmag.astype(np.float32),
                                    centre=c, R=R, new=np.arange(len(ids)) >= survived)
        gap = dict(t0=self.prev.time, t1=F.time, sets=gap) if self.prev is not None else None
        tag = label if label is not None else f"t={F.time:.5g}"
        self.log(f"tracked {tag}: " + ", ".join(f"{n} {len(d['ids'])} ({int(d['new'].sum())} new)" for n, d in fr["sets"].items()))
        self.prev = F._velocity_snapshot() if hasattr(F, "_velocity_snapshot") else F
        self.k += 1
        return fr, gap


def track_line_sets(samplers, sets, steps_per_radius=150, seed=1, npts=96, old_sep=0.3,
                    log=print):
    """Follow the line sets `sets` (as in trace_line_sets) through the snapshot `samplers` (in time order).

    Returns (frames, gaps):
      frames[k] = dict(time, core, sets={name: dict(ids (L,), points (L, npts, 3) in units of R about centre,
                       bmag (L, npts), centre, R, new (L,) bool = line first appears here)})
      gaps[k]   = per set accuracy of the step samplers[k] -> samplers[k+1] (see gap_report)

    A line keeps its id while its advected seed stays inside 0.9 R of its set's centre, its retraced line is
    long enough and it does not run along an older line (old lines win; separation old_sep x the set's
    minimum separation). Lines that end are replaced by new seeds (same seeding as trace_line_sets)."""
    tracker = LineTracker(sets, steps_per_radius, seed, npts, old_sep, log)
    frames, gaps = [], []
    for F in samplers:
        fr, gap = tracker.step(F)
        frames.append(fr)
        if gap is not None:
            gaps.append(gap)
    return frames, gaps


def gap_report(gaps, names=None):
    """Rows (t0, t1, set, lines carried, survived, left the set's sphere, too short, merged into an older line,
    median seed displacement in R (absolute and seen from the set's centre) and in cells, median relative
    change of the velocity field over the gap at the path's midpoint, median flux-freezing mismatch in R)."""
    rows = []
    for g in gaps:
        for name, d in g["sets"].items():
            if names and name not in names:
                continue
            med = lambda a: float(np.median(a)) if len(a) else float("nan")
            rows.append(dict(t0=g["t0"], t1=g["t1"], set=name, carried=d["n"], survived=d["survived"],
                             left=d["left"], short=d["short"], merged=d["n"] - d["left"] - d["short"] - d["survived"],
                             disp_R=med(d["disp_R"]), rel_R=med(d["rel_R"]), disp_cells=med(d["disp_cells"]), dv=med(d["dv"]),
                             freeze_R=med(d["freeze_R"])))
    return rows
