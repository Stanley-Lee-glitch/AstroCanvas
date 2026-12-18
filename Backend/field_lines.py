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

    def __init__(self, x, comps, scalars=None):
        self.x0, self.dx = float(x[0]), float(x[1] - x[0])
        self.comps, self.scalars = comps, scalars or {}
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

    def inside(self, p):
        return np.all((p >= self.lo) & (p <= self.hi), axis=1)


class AthdfField:
    """Athena++ .athdf sampled on its own meshblocks (the file stores leaf blocks only, with ghosts)."""

    def __init__(self, path, names=("rho", "Bcc1", "Bcc2", "Bcc3")):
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
    pts, offs, ids = [], [0], []
    for i in range(len(seeds)):
        L = np.concatenate([Pb[i, :nb[i]][::-1], Pf[i, 1:nf[i]]])
        if len(L) < min_points:
            continue
        pts.append(L); offs.append(offs[-1] + len(L)); ids.append(i)
    if not pts:
        return LineData(np.zeros((0, 3), np.float32), np.zeros(1, np.int64), {n: np.zeros(0, np.float32) for n in fields},
                        np.zeros(0, int))
    pts = np.concatenate(pts).astype(np.float32)
    out = {n: (np.linalg.norm(F.vec(pts), axis=1) if n == "Bmag" else F.scalar(n, pts)).astype(np.float32) for n in fields}
    return LineData(pts, np.array(offs, np.int64), out, np.array(ids))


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
        return LineData(lines.points[:0], np.zeros(1, np.int64), {k: v[:0] for k, v in lines.fields.items()}, np.zeros(0, int))
    return LineData(np.concatenate(pts), np.array(offs, np.int64), {k: np.concatenate(v) for k, v in f.items()},
                    lines.seed_ids[list(idx)])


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
