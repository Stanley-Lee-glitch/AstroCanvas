"""
Magnetic field lines (streamlines of a vector field) for AstroCanvas.

numpy / scipy only, no Blender. Used by the WebGL viewer (Viewer/make_viewer.py --bfield) and
meant for the Blender side too (lines -> hair curves).

Samplers (anything with .vec(p), .scalar(name, p), .inside(p), .lo, .hi works)
  UniformField     a vector field on one uniform grid
  AthdfField       an Athena++ .athdf read directly on its meshblocks: any AMR layout (nested,
                   off-centre, single level). Each point uses the finest block containing it,
                   trilinear inside the block using its ghost cells, so there are no level seams.
  SphereView       a sampler re-centred on a point and limited to a sphere (one "line set")

Tracing and seeding
  trace            RK4 along unit B in both directions, stops at the view edge / weak field / max length
  seeds_flux_sphere  seeds on a sphere with probability |B.n| (line density follows field strength)
  seeds_density    seeds with probability rho^power (lines where the gas is)
  dedupe           drop lines that run along an already kept one
  athdf_line_sets  the cloud / core / disk sets used by the Star Formation viewer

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


class AthdfField:
    """Athena++ .athdf sampled on its own meshblocks (the file stores leaf blocks only, with ghosts)."""

    def __init__(self, path, names=("rho", "Bcc1", "Bcc2", "Bcc3"), velocity=False):
        names = tuple(names) + (("vel1", "vel2", "vel3") if velocity else ())
        import h5py
        with h5py.File(path, "r") as f:
            var = [n.decode() for n in f.attrs["VariableNames"]]
            missing = [n for n in names if n not in var]
            if missing:
                raise KeyError(f"{path} has no {missing} (variables: {var})")
            H = f["hydro"]
            self.data = {n: H[var.index(n)].astype(np.float32) for n in names}     # (block, z, y, x)
            self.level = f["Levels"][:].astype(int)
            self.loc = f["LogicalLocations"][:].astype(np.int64)
            self.xv = [f["x1v"][:], f["x2v"][:], f["x3v"][:]]
            x1f = f["x1f"][:]
            self.time = float(f.attrs["Time"])
            self.lo = np.array([f.attrs[f"RootGridX{k}"][0] for k in (1, 2, 3)], float)
            self.hi = np.array([f.attrs[f"RootGridX{k}"][1] for k in (1, 2, 3)], float)
        self.dx = x1f[:, 1] - x1f[:, 0]
        self.nc = x1f.shape[1] - 1                                              # cells per block incl. ghosts
        b0 = int(np.where(self.loc[:, 0] == 0)[0][0])
        self.ng = int(np.argmin(np.abs(x1f[b0] - self.lo[0])))                  # ghost cells per side
        self.ni = self.nc - 2 * self.ng
        self.levels = sorted(np.unique(self.level))[::-1]                       # finest first
        self._keys = {}
        for L in self.levels:
            ids = np.where(self.level == L)[0]
            k = self._key(self.loc[ids]); o = np.argsort(k)
            self._keys[L] = (k[o], ids[o], self.dx[ids[0]] * self.ni)

    @staticmethod
    def _key(ll):
        return (ll[:, 0] << 42) | (ll[:, 1] << 21) | ll[:, 2]

    def locate(self, p):
        """Index of the (leaf) block containing each point, -1 outside the domain."""
        blk = np.full(len(p), -1)
        for L in self.levels:
            m = np.where(blk < 0)[0]
            if not len(m):
                break
            keys, ids, width = self._keys[L]
            ll = np.clip(np.floor((p[m] - self.lo) / width).astype(np.int64), 0, (1 << 21) - 1)
            k = self._key(ll)
            j = np.clip(np.searchsorted(keys, k), 0, len(keys) - 1)
            hit = keys[j] == k
            blk[m[hit]] = ids[j[hit]]
        return blk

    def sample(self, names: Sequence[str], p):
        p = np.clip(np.asarray(p, np.float64), self.lo + 1e-12, self.hi - 1e-12)
        b = self.locate(p)
        out = np.zeros((len(names), len(p)), np.float32)
        ok = b >= 0; b = b[ok]; q = p[ok]
        f = np.stack([(q[:, a] - self.xv[a][b, 0]) / self.dx[b] for a in range(3)], 1)
        i0 = np.clip(np.floor(f).astype(int), 0, self.nc - 2); t = f - i0
        for k, n in enumerate(names):
            A, acc = self.data[n], 0.0
            for dz in (0, 1):
                for dy in (0, 1):
                    for dx in (0, 1):
                        w = ((t[:, 0] if dx else 1 - t[:, 0]) * (t[:, 1] if dy else 1 - t[:, 1])
                             * (t[:, 2] if dz else 1 - t[:, 2]))
                        acc = acc + w * A[b, i0[:, 2] + dz, i0[:, 1] + dy, i0[:, 0] + dx]
            out[k, ok] = acc
        return out

    def vec(self, p):
        return self.sample(("Bcc1", "Bcc2", "Bcc3"), p).T

    def scalar(self, name, p):
        return self.sample((name,), p)[0]

    def vel(self, p):
        """Gas velocity (needs velocity=True)."""
        return self.sample(("vel1", "vel2", "vel3"), p).T

    def cell_size(self, p):
        """Width of the (finest) cell containing each point."""
        p = np.clip(np.asarray(p, np.float64), self.lo + 1e-12, self.hi - 1e-12)
        return self.dx[np.maximum(self.locate(p), 0)]

    def inside(self, p):
        return np.all((p >= self.lo) & (p <= self.hi), axis=1)

    def densest(self):
        """Centre of the densest interior cell (code units)."""
        g = self.ng
        r = self.data["rho"][:, g:-g, g:-g, g:-g]
        b, k, j, i = np.unravel_index(int(np.argmax(r)), r.shape)
        return np.array([self.xv[0][b, i + g], self.xv[1][b, j + g], self.xv[2][b, k + g]])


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


# Line sets of the Star Formation viewer: name, radius R (code units), centre, flux seeds,
# extra seeds in dense gas (fraction), minimum line separation (x R). Matches the snapshot-100 v2 look.
STAR_FORMATION_SETS = (
    ("Cloud", 0.25, "origin", 35, 0.3, 0.10),
    ("Core", 0.03, "core", 35, 0.3, 0.10),
    ("Disk", 0.006, "core", 30, 0.5, 0.10),
)


def athdf_line_sets(path, sets=STAR_FORMATION_SETS, steps_per_radius=150, seed=1):
    """Trace each set of `sets` in one .athdf. Returns dict(time, core, sets={name: dict(points (units of R,
    about centre), offsets, bmag, centre, R)})."""
    F = AthdfField(path)
    core = F.densest()
    out = dict(time=F.time, core=core, sets={})
    for name, R, where, ns, dfrac, sep in sets:
        c = np.zeros(3) if where == "origin" else core
        V = SphereView(F, c, R); rng = np.random.default_rng(seed)
        s = np.vstack([seeds_flux_sphere(V, ns, 0.55 * R, rng),
                       seeds_density(V, int(ns * dfrac), rng, 0.4 * R)])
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


def track_line_sets(paths, sets=STAR_FORMATION_SETS, steps_per_radius=150, seed=1, npts=96, old_sep=0.3,
                    log=print):
    """Follow the Cloud / Core / Disk line sets through the snapshots `paths` (in time order).

    Returns (frames, gaps):
      frames[k] = dict(time, core, sets={name: dict(ids (L,), points (L, npts, 3) in units of R about centre,
                       bmag (L, npts), centre, R, new (L,) bool = line first appears here)})
      gaps[k]   = per set accuracy of the step paths[k] -> paths[k+1] (see gap_report)

    A line keeps its id while its advected seed stays inside 0.9 R of its set's centre, its retraced line is
    long enough and it does not run along an older line (old lines win; separation old_sep x the set's
    minimum separation). Lines that end are replaced by new seeds (same seeding as athdf_line_sets)."""
    from scipy.spatial import cKDTree
    state = {name: dict(seeds=np.zeros((0, 3)), ids=np.zeros(0, int), resampled=np.zeros((0, npts, 3)))
             for name, *_ in sets}
    next_id = {name: 0 for name, *_ in sets}
    frames, gaps, Fprev = [], [], None
    for k, path in enumerate(paths):
        F = AthdfField(path, velocity=True)
        core = F.densest()
        fr = dict(time=F.time, core=core, sets={}); gap = {}
        if Fprev is not None:
            dt = F.time - Fprev.time
        for si, (name, R, where, ns, dfrac, sep) in enumerate(sets):
            st = state[name]
            c = np.zeros(3) if where == "origin" else core
            V = SphereView(F, c, R)
            ds, max_len = R / steps_per_radius, 4 * R
            old_ids, old_seeds = st["ids"], st["seeds"]
            g = None
            if Fprev is not None and len(old_ids):
                # carry the seeds and (a few points of) the old lines with the gas
                probe = st["resampled"][:, ::6]                                        # (L, m, 3) absolute
                moved = advect(Fprev, F, np.vstack([old_seeds, probe.reshape(-1, 3)]), dt)
                new_seeds = moved[:len(old_ids)]; probe1 = moved[len(old_ids):].reshape(probe.shape)
                mid = 0.5 * (old_seeds + new_seeds)              # how much the velocity field itself changed over the gap
                u0, u1 = Fprev.vel(mid), F.vel(mid)
                disp = np.linalg.norm(new_seeds - old_seeds, axis=1)
                g = dict(n=len(old_ids), disp_R=disp / R, disp_cells=disp / Fprev.cell_size(old_seeds),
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
                keep, acc = _dedupe_ordered(Lold, order, old_sep * sep * R)
                sub = subset(Lold, sorted(keep))
                kept_ids += list(lid[sorted(keep)]); kept_pts.append(resample_lines(sub, npts))
            survived = len(kept_ids)
            # top up with fresh seeds where lines are missing
            target = ns + int(ns * dfrac)
            if len(kept_ids) < target:
                rng = np.random.default_rng(seed + 7919 * k + 31 * si)
                s = np.vstack([seeds_flux_sphere(V, ns, 0.55 * R, rng), seeds_density(V, int(ns * dfrac), rng, 0.4 * R)])
                Lnew = trace(V, s, ds=ds, max_len=max_len)
                if Lnew.n_lines:
                    order = np.argsort(-np.diff(Lnew.offsets))
                    keep, _ = _dedupe_ordered(Lnew, order, sep * R, acc)
                    keep = keep[:target - len(kept_ids)]
                    if keep:
                        sub = subset(Lnew, sorted(keep))
                        n_new = len(keep)
                        kept_ids += list(range(next_id[name], next_id[name] + n_new)); next_id[name] += n_new
                        kept_pts.append(resample_lines(sub, npts))
            P = np.concatenate(kept_pts) if kept_pts else np.zeros((0, npts, 3))
            ids = np.array(kept_ids, int)
            bmag = np.linalg.norm(V.vec(P.reshape(-1, 3)), axis=1).reshape(len(ids), npts) if len(ids) else np.zeros((0, npts))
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
            st.update(seeds=P[:, npts // 2] + c, ids=ids, resampled=P + c, centre=c)
            fr["sets"][name] = dict(ids=ids, points=(P / R).astype(np.float32), bmag=bmag.astype(np.float32),
                                    centre=c, R=R, new=np.arange(len(ids)) >= survived)
        if Fprev is not None:
            gaps.append(dict(t0=Fprev.time, t1=F.time, sets=gap))
        frames.append(fr)
        log(f"tracked {path}: " + ", ".join(f"{n} {len(d['ids'])} ({int(d['new'].sum())} new)" for n, d in fr["sets"].items()))
        Fprev = F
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
