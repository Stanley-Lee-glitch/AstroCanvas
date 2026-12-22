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

    def __init__(self, sets, steps_per_radius=150, seed=1, npts=96, old_sep=0.3, max_jump=0.25,
                 core_smooth=0.35, log=print):
        self.sets = [tuple(x) for x in sets]
        self.steps_per_radius, self.seed, self.npts, self.old_sep, self.log = steps_per_radius, seed, npts, old_sep, log
        self.max_jump = max_jump
        self.core_smooth = core_smooth
        self.state = {name: dict(seeds=np.zeros((0, 3)), ids=np.zeros(0, int), resampled=np.zeros((0, npts, 3)))
                      for name, *_ in self.sets}
        self.next_id = {name: 0 for name, *_ in self.sets}
        self.prev, self.k, self._core = None, 0, None

    def restore_from_frame(self, frame_dict, prev_field, k=1):
        """Restore tracker state from a previously exported HDF5 frame + its velocity sampler (for --resume)."""
        self._core = np.asarray(frame_dict["core"], dtype=np.float64).copy()
        self.prev = prev_field._velocity_snapshot() if hasattr(prev_field, "_velocity_snapshot") else prev_field
        self.k = int(k)
        for name, *_ in self.sets:
            d = (frame_dict.get("sets") or {}).get(name)
            if not d:
                continue
            ids = np.asarray(d.get("ids", []), dtype=int)
            if not len(ids):
                continue
            pts = np.asarray(d["points"], dtype=np.float64).reshape(len(ids), self.npts, 3)
            c = np.asarray(d["centre"], dtype=np.float64)
            R = float(d["R"])
            P_abs = pts * R + c
            self.state[name] = dict(seeds=P_abs[:, self.npts // 2].copy(), ids=ids, resampled=P_abs, centre=c)
            self.next_id[name] = int(ids.max()) + 1

    def step(self, F, label=None):
        from scipy.spatial import cKDTree
        k = self.k
        density_name = getattr(F, "rho", "rho")
        raw_core = F.densest()
        if self._core is None:
            self._core = raw_core.copy()
        else:
            a = float(self.core_smooth)
            self._core = (1.0 - a) * self._core + a * raw_core
        core = self._core.copy()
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
            fe, jumped = [], 0
            if Lold is not None and Lold.n_lines:
                lid = ids[Lold.seed_ids]
                order = np.argsort(lid, kind="stable")                                  # oldest id first
                keep, acc = _dedupe_ordered(Lold, order, self.old_sep * sep * R)
                sub = subset(Lold, sorted(keep))
                cand_ids = list(lid[sorted(keep)])
                cand_pts = resample_lines(sub, self.npts)
                if g is not None:
                    # flux-freezing check & topological-jump rejection: drop lines that jumped > max_jump * R
                    idx_old = {int(i): j for j, i in enumerate(old_ids)}
                    ok = []
                    for j, i in enumerate(cand_ids):
                        tree = cKDTree(cand_pts[j] + c)
                        dist_R = float(np.median(tree.query(g["probe"][idx_old[int(i)]])[0]) / R)
                        if self.max_jump is not None and dist_R > self.max_jump:
                            jumped += 1
                            continue
                        ok.append(j)
                        fe.append(dist_R)
                    if jumped:
                        cand_ids = [cand_ids[j] for j in ok]
                        cand_pts = cand_pts[ok] if ok else np.zeros((0, self.npts, 3))
                        acc = np.vstack([cand_pts[j, ::2] for j in range(len(cand_ids))]) if cand_ids else None
                if cand_ids:
                    kept_ids += cand_ids
                    kept_pts.append(cand_pts)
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
                g.update(freeze_R=np.array(fe), survived=survived, jumped=jumped,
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


def auto_line_sets(F, step_ratio=6.0, max_sets=5):
    """Derive logarithmically spaced field-line sets automatically from a LevelField.
    Outer radius R_max = 0.5 * domain_half_width (centred on 'origin'), stepping down by ~step_ratio
    to R_min from the finest AMR level's half-width (centred on 'core')."""
    domain_half = 0.5 * float(np.min(F.hi - F.lo))
    R_max = 0.5 * domain_half
    if not hasattr(F, "grids") or len(F.grids) <= 1:
        radii = [R_max]
    else:
        g_fine = F.grids[0]
        fine_half = 0.5 * float(np.min(g_fine["right"] - g_fine["left"]))
        R_min = max(0.5 * fine_half, R_max / 1000.0)
        if R_min >= R_max * 0.5:
            radii = [R_max]
        else:
            n_scales = max(2, min(int(max_sets), int(round(np.log(R_max / R_min) / np.log(step_ratio))) + 1))
            radii = [float(r) for r in np.geomspace(R_max, R_min, n_scales)]
    return [
        dict(name=f"scale_{i}", radius=float(R), centre=("origin" if i == 0 else "core"),
             seeds=35, dense_seeds=0.3, min_separation=0.1)
        for i, R in enumerate(radii)
    ]


# ---------------------------------------------------------------------------
# Unified global field lines: one pool across all scales, no sphere clipping
# ---------------------------------------------------------------------------

def _domain_scales(F):
    """Return (R_max, R_min) in code units for a LevelField or UniformField."""
    R_max = 0.5 * float(np.min(F.hi - F.lo))
    if hasattr(F, "grids") and len(F.grids) > 1:
        g_fine = F.grids[0]
        fine_half = 0.5 * float(np.min(g_fine["right"] - g_fine["left"]))
        R_min = max(0.5 * fine_half, R_max / 1000.0)
    else:
        R_min = R_max / 16.0
    return float(R_max), float(min(R_min, R_max))


def _integrate_adaptive(F, seeds, sign, max_len, R_min, R_max, bmin=0.0, max_steps=600):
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
    ds_min = max(R_min / 60.0, R_max / 5000.0)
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
    """Place seeds evenly across logarithmically spaced radial shells from R_max down to R_min,
    weighted by magnetic flux |B.n| on each shell so line density follows field strength at
    every scale (large cloud, mid core, and small inner disk)."""
    n_shells = 5 if R_min < 0.25 * R_max else 2
    radii = np.geomspace(0.75 * R_max, max(R_min * 0.6, R_max / 1000.0), n_shells)
    per_shell = max(8, int(np.ceil(n_total / n_shells)))
    parts = []
    for i, r in enumerate(radii):
        c = np.zeros(3) if i == 0 else core
        s_flux = seeds_flux_sphere(F, per_shell, float(r), rng, centre=c)
        parts.append(s_flux)
    seeds = np.vstack(parts)
    inside = F.inside(seeds)
    return seeds[inside]


def _line_metadata(P_abs, bmag, core, R_min, R_max):
    """Per-line characteristic scale r_scale (closest approach to core, code units) and median log10(|B|)."""
    if not len(P_abs):
        return np.zeros(0, np.float32), np.zeros(0, np.float32)
    d_core = np.linalg.norm(P_abs - core[None, None, :], axis=2)
    r_scale = np.clip(np.min(d_core, axis=1), R_min * 0.25, R_max).astype(np.float32)
    logB = np.log10(np.maximum(np.median(bmag, axis=1), 1e-30)).astype(np.float32)
    return r_scale, logB


def _seed_max_len(seeds, core, R_min, R_max):
    """Per-seed integration length proportional to distance from core so inner disk/core lines
    concentrate their 96 vertices at small scales while outer lines span the full domain."""
    if not len(seeds):
        return np.zeros(0, dtype=np.float64)
    d = np.linalg.norm(seeds - core[None, :], axis=1)
    return np.clip(10.0 * d, 12.0 * R_min, 4.0 * R_max)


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


def trace_unified(F, n_lines=200, seed=1, npts=96, sep_frac=0.08):
    """Trace one unified global pool of field lines for a single snapshot (untracked)."""
    R_max, R_min = _domain_scales(F)
    core = F.densest()
    rng = np.random.default_rng(seed)
    seeds = seeds_hierarchical(F, int(n_lines * 1.8), rng, core, R_min, R_max)
    L = trace_adaptive(F, seeds, R_min, R_max, max_len=_seed_max_len(seeds, core, R_min, R_max))
    if L.n_lines:
        keep, _ = _dedupe_scale_aware(L, core, R_min, sep_frac=sep_frac)
        if len(keep) > n_lines:
            keep = [keep[j] for j in np.linspace(0, len(keep) - 1, n_lines).astype(int)]
        L = subset(L, keep)
    P = resample_lines(L, npts) if L.n_lines else np.zeros((0, npts, 3))
    bmag = np.linalg.norm(F.vec(P.reshape(-1, 3)), axis=1).reshape(len(P), npts) if len(P) else np.zeros((0, npts))
    r_scale, logB = _line_metadata(P, bmag, core, R_min, R_max)
    return dict(
        time=F.time, core=core,
        sets=dict(unified=dict(
            points=(P / R_max).astype(np.float32).reshape(-1, 3),
            offsets=np.arange(len(P) + 1, dtype=np.int64) * npts,
            bmag=bmag.astype(np.float32).reshape(-1),
            r_scale=r_scale, logB=logB,
            centre=np.zeros(3, dtype=np.float64), R=R_max,
        )),
    )


class UnifiedLineTracker:
    """Follows one unified global pool of field lines across snapshots (no sphere clipping).
    Each line carries per-line r_scale (closest approach to core) and logB (median log10|B|)
    so the viewer and Blender can filter by FOV and B-field bands interactively."""

    def __init__(self, n_lines=140, seed=1, npts=96, max_jump=0.25, core_smooth=0.35, log=print):
        self.n_lines, self.seed, self.npts = int(n_lines), seed, npts
        self.max_jump, self.core_smooth, self.log = max_jump, core_smooth, log
        self.seeds = np.zeros((0, 3), dtype=np.float64)
        self.ids = np.zeros(0, dtype=int)
        self.resampled = np.zeros((0, npts, 3), dtype=np.float64)
        self.next_id = 0
        self.prev, self.k, self._core = None, 0, None

    def restore_from_frame(self, frame_dict, prev_field, k=1):
        """Restore unified tracker state from a previously exported HDF5 frame + its velocity sampler (for --resume)."""
        self._core = np.asarray(frame_dict["core"], dtype=np.float64).copy()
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
        raw_core = F.densest()
        if self._core is None:
            self._core = raw_core.copy()
        else:
            a = float(self.core_smooth)
            self._core = (1.0 - a) * self._core + a * raw_core
        core = self._core.copy()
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
        Lold = trace_adaptive(F, seeds_in, R_min, R_max, max_len=_seed_max_len(seeds_in, core, R_min, R_max)) if len(seeds_in) else None
        kept_ids, kept_pts = [], []
        acc = None
        jumped = 0
        if Lold is not None and Lold.n_lines:
            lid = ids_in[Lold.seed_ids]
            cand_pts = resample_lines(Lold, self.npts)
            cand_ids = list(lid)
            if probe1 is not None and self.max_jump is not None:
                idx_old = {int(i): j for j, i in enumerate(old_ids)}
                ok = []
                for j, i in enumerate(cand_ids):
                    tree = cKDTree(cand_pts[j])
                    dist_r = float(np.median(tree.query(probe1[idx_old[int(i)]])[0]) / R_max)
                    if dist_r > self.max_jump:
                        jumped += 1
                        continue
                    ok.append(j)
                if jumped:
                    cand_ids = [cand_ids[j] for j in ok]
                    cand_pts = cand_pts[ok] if ok else np.zeros((0, self.npts, 3))
            if cand_ids:
                kept_ids += cand_ids
                kept_pts.append(cand_pts)
                acc = np.vstack([cand_pts[j, ::2] for j in range(len(cand_ids))])
        survived = len(kept_ids)
        if len(kept_ids) < self.n_lines:
            rng = np.random.default_rng(self.seed + 7919 * k)
            need = self.n_lines - len(kept_ids)
            s = seeds_hierarchical(F, max(int(need * 1.8), 30), rng, core, R_min, R_max)
            Lnew = trace_adaptive(F, s, R_min, R_max, max_len=_seed_max_len(s, core, R_min, R_max))
            if Lnew.n_lines:
                keep, _ = _dedupe_scale_aware(Lnew, core, R_min, sep_frac=0.08, keep_acc=acc)
                if keep:
                    if len(keep) > need:
                        keep = [keep[j] for j in np.linspace(0, len(keep) - 1, need).astype(int)]
                    sub = subset(Lnew, keep)
                    kept_ids += list(range(self.next_id, self.next_id + sub.n_lines))
                    self.next_id += sub.n_lines
                    kept_pts.append(resample_lines(sub, self.npts))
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
                ids=ids, points=(P / R_max).astype(np.float32), bmag=bmag.astype(np.float32),
                r_scale=r_scale, logB=logB,
                centre=np.zeros(3, dtype=np.float64), R=R_max,
                new=np.arange(len(ids)) >= survived,
            )),
        )
        tag = label if label is not None else f"t={F.time:.5g}"
        self.log(f"tracked {tag}: unified {len(ids)} ({int(fr['sets']['unified']['new'].sum())} new, {jumped} jumped)")
        self.prev = F._velocity_snapshot() if hasattr(F, "_velocity_snapshot") else F
        self.k += 1
        return fr, None


def track_line_sets(samplers, sets, steps_per_radius=150, seed=1, npts=96, old_sep=0.3,
                    max_jump=0.25, core_smooth=0.35, log=print):
    """Follow the line sets `sets` (as in trace_line_sets) through the snapshot `samplers` (in time order).

    Returns (frames, gaps):
      frames[k] = dict(time, core, sets={name: dict(ids (L,), points (L, npts, 3) in units of R about centre,
                       bmag (L, npts), centre, R, new (L,) bool = line first appears here)})
      gaps[k]   = per set accuracy of the step samplers[k] -> samplers[k+1] (see gap_report)

    A line keeps its id while its advected seed stays inside 0.9 R of its set's centre, its retraced line is
    long enough, its flux-freezing jump does not exceed max_jump * R, and it does not run along an older line
    (old lines win; separation old_sep x the set's minimum separation). Lines that end are replaced by new seeds."""
    tracker = LineTracker(sets, steps_per_radius, seed, npts, old_sep, max_jump=max_jump,
                          core_smooth=core_smooth, log=log)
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
