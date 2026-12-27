"""Volume prep: the grids of one frame become one "view grid" that a cinematic material can light.

A volume object with a "prep" block in blender.json goes through these steps, in this order (numpy only,
Blender's Python has no scipy):

  1. merge     the levels of a volume export in one cube around the camera's target, because light
               scattered through several overlapping volumes is slow
  2. texture   optional fine structure that is not in the data (threads, wisps)
  3. ionized   optional: where the gas shines, from ion fractions (hot gas, warm gas, the front)
  4. cutaway   optional: gas on one side of a plane is taken away, so the inside is seen

The cube goes from -1 to 1 and the object places and scales it, so the gas looks equally thick at every zoom.
Its main grid "thickness" is log10 density minus that of the thickest gas in view (95th percentile), so a look
does not depend on units.

The texture stays continuous in a video. Its noise is fixed in space around the camera's target, not to the
cube: each octave has cells of 2^k length units, and fades in and out as the camera zooms, so
nothing slides or jumps. The same seed is used for every frame.

Between two snapshots ("in_between" frames) the gas of both is blended, each one around its own camera target, so
that the core stays one core. The steps after that run on the blended gas, so texture and light are as sharp as
on any other frame.
"""
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor

import bpy
import numpy as np

GRID = "thickness"
EMPTY = -12.0            # thickness outside the sphere in view: no gas
VERSION = 2              # raise it when the same settings give other grids, so that kept grids are made again

DEFAULTS = {
    "field": None,       # density grid of the .vdb files (default: the first one)
    "res": 320,          # cells along the view grid
    "detail": 0.35,      # sharpening of the density (0: as in the data)
    "texture": None,     # see TEXTURE
    "ionized": None,     # {"fraction": grid, "warm": grid, "hot": grid}: ion fractions, 0 to 1
    "repeat": None,      # periodic box: > 1 shows this many half box widths, and the box repeats beyond its sides
    "cutaway": None,     # {"direction": [x, y, z], "range": [a, b]}: gas fades out from a to b (in view radii) that way
}
TEXTURE = {
    "amount": 0.2,       # strength, in log10 density
    "size": 0.02,        # the largest cells, as a fraction of the view's width
    "octaves": 3,        # each one half the size of the one before
    "stretch": 0.0,      # > 0: threads along the gas streams (length of the first step, in cells of the view grid)
    "warp": 0.0,         # > 0: bends all shapes, by about this fraction of the view's width
    "seed": 3,
}
PERIOD = 96              # cells after which the noise repeats


def _with_defaults(given, defaults, what):
    unknown = set(given) - set(defaults)
    if unknown:
        raise ValueError(f"{what}: unknown keys {sorted(unknown)}, use {sorted(defaults)}")
    return {**defaults, **given}


def options(prep: dict) -> dict:
    """DEFAULTS with the "prep" block of a volume object on top; unknown keys are an error."""
    o = _with_defaults(prep or {}, DEFAULTS, "prep")
    if o["texture"] is not None:
        o["texture"] = _with_defaults(o["texture"], TEXTURE, "prep.texture")
    if o["ionized"] is not None and set(o["ionized"]) != {"fraction", "warm", "hot"}:
        raise ValueError("prep.ionized needs the grids fraction, warm and hot")
    if o["cutaway"] is not None:
        o["cutaway"] = _with_defaults(o["cutaway"], {"direction": [1.0, 0.0, 0.0], "range": [0.0, 0.4]}, "prep.cutaway")
    return o


def _smooth(a, b, v):
    t = np.clip((v - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


# --------------------------------------------------------------------------------------------
# sampling
# --------------------------------------------------------------------------------------------
def _sample_axis(a, axis, at, repeat=False):
    """Linear interpolation of `a` along one axis at the (fractional) cell indices `at`. repeat: `a` is periodic."""
    n = a.shape[axis]
    if repeat:
        i = np.floor(at).astype(int)
        shape = [1, 1, 1]
        shape[axis] = -1
        w = (at - i).astype(np.float32).reshape(shape)
        return np.take(a, i % n, axis) * (1 - w) + np.take(a, (i + 1) % n, axis) * w
    at = np.clip(at, 0, n - 1)
    i = np.minimum(at.astype(int), max(n - 2, 0))
    shape = [1, 1, 1]
    shape[axis] = -1
    w = (at - i).astype(np.float32).reshape(shape)
    return np.take(a, i, axis) * (1 - w) + np.take(a, np.minimum(i + 1, n - 1), axis) * w


def _resample(a, axes_at, repeat=False):
    for axis, at in enumerate(axes_at):
        a = _sample_axis(a, axis, at, repeat)
    return a


def _blur(a, cells):
    """A cheap wide blur: average blocks of `cells`, then interpolate back."""
    n = a.shape[0] // cells
    if n < 2:
        return np.full_like(a, a.mean())
    small = a[:n * cells, :n * cells, :n * cells].reshape(n, cells, n, cells, n, cells).mean((1, 3, 5))
    at = (np.arange(a.shape[0]) + 0.5) / cells - 0.5
    return _resample(small, (at, at, at))


def _soften(a, times=2):
    """A narrow blur: [1, 2, 1] / 4 along each axis, `times` times."""
    for _ in range(times):
        for axis in range(3):
            b = np.moveaxis(a, axis, 0)
            c = b.copy()
            c[1:-1] = 0.5 * b[1:-1] + 0.25 * (b[:-2] + b[2:])
            a = np.moveaxis(c, 0, axis)
    return a


def _shifted(arrays, shift):
    """Each array of `arrays` (n^3), read at every cell's place plus `shift` (3 arrays, in cells), linearly."""
    n = arrays[0].shape[0]
    flat = [a.ravel() for a in arrays]
    out = [np.empty((n,) * 3, dtype=np.float32) for _ in arrays]
    jj, kk = np.meshgrid(np.arange(n, dtype=np.float32), np.arange(n, dtype=np.float32), indexing="ij")

    def slab(i):
        at = [np.clip(g + s[i], 0, n - 1.001) for g, s in zip((np.float32(i), jj, kk), shift)]
        low = [v.astype(np.int32) for v in at]
        x, y, z = (v - l for v, l in zip(at, low))
        base = (low[0] * n + low[1]) * n + low[2]
        for a, o in zip(flat, out):
            planes = []
            for dx in (0, n * n):
                rows = [np.take(a, base + dx + dy) * (1 - z) + np.take(a, base + dx + dy + 1) * z for dy in (0, n)]
                planes.append(rows[0] * (1 - y) + rows[1] * y)
            o[i] = planes[0] * (1 - x) + planes[1] * x

    with ThreadPoolExecutor(min(os.cpu_count() or 1, 16)) as pool:
        list(pool.map(slab, range(n)))
    return out


# --------------------------------------------------------------------------------------------
# 1. merge
# --------------------------------------------------------------------------------------------
def merge_levels(levels: list, center, radius: float, res: int = 320, blend: tuple = (0.80, 0.95),
                 repeat: bool = False) -> np.ndarray:
    """
    One cube of res^3 cells, `radius` to each side of `center`, from the levels of one frame.

    levels : [(array, left_edge, right_edge)], coarsest first; each finer level replaces the coarser
             ones inside its box, blended as amr_level_bands does. Levels with cells under half a view
             cell are left out: the coarser level already holds their average.
    repeat : the coarsest level is a periodic box, so it goes on beyond its sides.
    """
    center = np.asarray(center, dtype=float)
    x = ((np.arange(res) + 0.5) / res * 2 - 1) * radius
    cell = 2 * radius / res
    out = None
    for a, left, right in levels:
        left, right = np.asarray(left, dtype=float), np.asarray(right, dtype=float)
        dx = (right - left) / a.shape
        if out is not None and dx.max() < 0.5 * cell:
            break
        at = [(center[i] + x - left[i]) / dx[i] - 0.5 for i in range(3)]
        if out is None:
            out = _resample(a, at, repeat).astype(np.float32)
            continue
        q = [np.abs(center[i] + x - (left[i] + right[i]) / 2) / ((right[i] - left[i]) / 2) for i in range(3)]
        inside = [np.flatnonzero(v < blend[1]) for v in q]
        if min(len(i) for i in inside) == 0:
            continue
        box = tuple(slice(i[0], i[-1] + 1) for i in inside)
        fine = _resample(a, [at[i][box[i]] for i in range(3)])
        qx, qy, qz = (q[i][box[i]] for i in range(3))
        far = np.maximum(np.maximum(qx[:, None, None], qy[None, :, None]), qz[None, None, :])
        w = 1 - _smooth(blend[0], blend[1], far).astype(np.float32)
        out[box] = out[box] * (1 - w) + fine * w
    return out


# --------------------------------------------------------------------------------------------
# 2. texture
# --------------------------------------------------------------------------------------------
def _lattice(seed, k):
    """Random numbers on a periodic grid; the same ones for octave k in every frame."""
    return np.random.default_rng([seed, k + 1000]).normal(size=(PERIOD,) * 3).astype(np.float32)


def _sample_periodic(a, axes_at):
    """Smooth (cubic B-spline) interpolation of a periodic lattice at the cell coordinates of three axes."""
    for axis, at in enumerate(axes_at):
        i = np.floor(at).astype(int)
        t = (at - i).astype(np.float32)
        weights = ((1 - t) ** 3 / 6, (3 * t ** 3 - 6 * t ** 2 + 4) / 6, (-3 * t ** 3 + 3 * t ** 2 + 3 * t + 1) / 6, t ** 3 / 6)
        shape = [1, 1, 1]
        shape[axis] = -1
        a = sum(np.take(a, (i + d) % PERIOD, axis) * w.reshape(shape) for d, w in zip((-1, 0, 1, 2), weights))
    return a / 0.33                  # the interpolation lowers the scatter of the random numbers to about this


def octaves(voxel: float, size: float, count: int, gain: float = 0.58) -> list:
    """
    [(k, weight)]: the octaves (cells of 2^k length units) that a view with cells of `voxel` length units needs.
    size: the largest cells, in view cells. The weights change smoothly with the zoom: the largest octave fades out
    while a new one fades in at the small end, and cells under 2 view cells never show (they would flicker).
    """
    top = math.log2(size * voxel)
    out = []
    for k in range(math.floor(top - count), math.ceil(top) + 1):
        below = top - k                                           # 0: the largest size, 1: half of it, ...
        w = _smooth(-1, 0, below) * (1 - _smooth(count - 1, count, below)) * _smooth(1.0, 1.6, k - math.log2(voxel))
        if w > 1e-4:
            out.append((k, float(w * gain ** below)))
    return out


def noise(center, radius: float, res: int, size: float, count: int, seed: int, ridged: bool = False) -> np.ndarray:
    """Noise with a scatter of about 1 on a view grid, fixed in space; `center` is relative to the point it is
    fixed to. ridged: thin threads instead of soft clouds. See `octaves` for size and count."""
    voxel = 2 * radius / res
    x = ((np.arange(res) + 0.5) / res * 2 - 1) * radius
    out = np.zeros((res,) * 3, dtype=np.float32)
    total = 0.0
    for k, w in octaves(voxel, size, count):
        u = _sample_periodic(_lattice(seed, k), [(c + x) / 2.0 ** k for c in center])
        if ridged:
            u = (0.8 - np.abs(u)) / 0.6
        out += w * u
        total += w * w
    return out / math.sqrt(total) if total else out


def _streams(g):
    """A direction along the gas structures at every cell: across the density gradient."""
    low = _soften(np.maximum(g, -3.0), 4)
    gx, gy, gz = np.gradient(low)
    length = np.sqrt(gx * gx + gy * gy + gz * gz) + 0.02
    gx, gy, gz = gx / length, gy / length, gz / length
    a = (0.25, 0.35, 0.9)
    return [gy * a[2] - gz * a[1], gz * a[0] - gx * a[2], gx * a[1] - gy * a[0]]


def add_texture(g, t: dict, center, radius: float):
    """The thickness `g` with the texture `t` (see TEXTURE) on it. The thickest gas keeps most of its own shape."""
    res = g.shape[0]
    n = noise(center, radius, res, t["size"] * res, t["octaves"], t["seed"], ridged=True)
    if t["stretch"]:
        flow = _streams(g)
        c = n
        for i in range(3):
            step = [f * np.float32(t["stretch"] * 2 ** i) for f in flow]
            c = (_shifted([c], step)[0] + c + _shifted([c], [-s for s in step])[0]) / 3
        n = 0.75 * c / c[::4, ::4, ::4].std() + 0.35 * n - 0.6
    where = np.clip((g + 2.2) / 1.2, 0, 1) * np.clip((1.6 - g) / 0.6, 0.6, 1)
    return g + np.float32(t["amount"]) * where * np.clip(n, -3, 2)


# --------------------------------------------------------------------------------------------
# 3. ionized gas, 4. cutaway
# --------------------------------------------------------------------------------------------
def ionized_grids(g, fraction, warm, hot) -> dict:
    """
    Where ionized gas shines, each about 0 to 1 per density: {"hot", "warm", "front", "edges"}, and
    "ionized", the smoothed ionized fraction. front: the shell where the gas goes from neutral to ionized;
    edges: the border of the hot gas.
    """
    x = _smooth(0.05, 0.9, fraction)
    gas = 10.0 ** (1.05 * np.minimum(g, 0.23))          # the densest lumps do not outshine the rest
    hot, warm = np.clip(hot / 0.6, 0, 1), np.clip(warm / 0.7, 0, 1) * x + 0.25 * x
    slope = np.sqrt(sum(d * d for d in np.gradient(_soften(hot, 2))))
    top = np.quantile(slope[::2, ::2, ::2], 0.995) or 1.0
    return {"ionized": x, "hot": gas * hot, "warm": gas * warm, "front": gas * (4 * x * (1 - x)) ** 1.5,
            "edges": gas * np.clip(slope / top, 0, 1) ** 1.5}


def merge_fields(density: list, center, radius: float, o: dict, ions: dict = None) -> dict:
    """The merged cubes of one snapshot: {"g": log10 density, and "fraction", "warm", "hot" if there are ions}.
    density: levels for merge_levels; ions: {"fraction", "warm", "hot": levels}; o: from `options`."""
    return {k: merge_levels(v, center, radius, o["res"], repeat=bool(o["repeat"]))
            for k, v in {"g": density, **(ions or {})}.items()}


def prepare_view(fields: dict, radius: float, o: dict, where=(0.0, 0.0, 0.0)) -> tuple:
    """
    The steps after the merge for one frame. fields: from `merge_fields`; o: from `options`; where: the center of
    the view, relative to the point the texture is fixed to.
    Returns ({grid name: array}, the 95th percentile of log10 density in view, its highest value).
    """
    res = o["res"]
    fields = dict(fields)
    peak = float(fields["g"].max())
    t = o["texture"]
    if t and t["warp"]:
        shift = [noise(where, radius, res, 0.11 * res, 3, t["seed"] + 1 + i) * np.float32(t["warp"] * res) for i in range(3)]
        fields = dict(zip(fields, _shifted(list(fields.values()), shift)))
    g = fields.pop("g")
    if o["detail"]:
        g = g + o["detail"] * (g - _blur(g, 8))
    x = (np.arange(res) + 0.5) / res * 2 - 1
    r2 = x[:, None, None] ** 2 + x[None, :, None] ** 2 + x[None, None, :] ** 2
    in_view = r2 < 1.0
    some = (slice(None, None, 4),) * 3
    ref = float(np.percentile(g[some][in_view[some]], 95))
    g = g - ref
    if t and t["amount"]:
        g = add_texture(g, t, where, radius)
    out = ionized_grids(g, fields["fraction"], fields["warm"], fields["hot"]) if "fraction" in fields else {}
    if o["cutaway"]:
        d = np.asarray(o["cutaway"]["direction"], dtype=float)
        d /= np.linalg.norm(d)
        along = (x * d[0])[:, None, None] + (x * d[1])[None, :, None] + (x * d[2])[None, None, :]
        keep = 1 - _smooth(*o["cutaway"]["range"], along).astype(np.float32)
        g = np.where(keep > 1e-6, g + np.log10(np.maximum(keep, 1e-6)), EMPTY)
        out = {k: v if k == "ionized" else v * keep for k, v in out.items()}
    out = {k: np.where(in_view, v, 0).astype(np.float32) for k, v in out.items()}
    return {GRID: np.where(in_view, g, EMPTY).astype(np.float32), **out}, ref, peak


# --------------------------------------------------------------------------------------------
# reading and writing .vdb inside Blender
# --------------------------------------------------------------------------------------------
def _openvdb():
    """Blender's own openvdb module."""
    if hasattr(bpy.utils, "expose_bundled_modules"):      # Blender >= 4.4
        bpy.utils.expose_bundled_modules()
    try:
        import openvdb
    except ImportError:
        try:
            import pyopenvdb as openvdb                   # its name in older versions
        except ImportError:
            raise RuntimeError("A volume with \"prep\" needs the openvdb module, which this Blender does not have. "
                               "Use the full Blender from blender.org.") from None
    return openvdb


def _read_level(path, meta, field, log=True):
    """(array, left_edge, right_edge) of one grid of a .vdb file, as log10 values unless log is False."""
    entry = next((g for g in meta["grids"] if field in (None, g["name"], g.get("field"))), None)
    if entry is None:
        raise ValueError(f"no grid {field!r} in {path}; it has {[g['name'] for g in meta['grids']]}")
    grid = _openvdb().read(path, entry["name"])
    a = np.empty(entry["dims"], dtype=np.float32)
    grid.copyToArray(a)
    if log and not entry["log"]:
        floor = a[a > 0].min() if (a > 0).any() else 1e-30
        a = np.log10(np.maximum(a, floor))
    elif entry["log"] and not log:
        a = 10.0 ** a
    return a, entry["left_edge"], entry["right_edge"]


def _write_view(path, arrays):
    vdb = _openvdb()
    grids = []
    for name, a in arrays.items():
        grid = vdb.FloatGrid(EMPTY if name == GRID else 0.0)
        grid.name = name
        grid.gridClass = vdb.GridClass.FOG_VOLUME
        dx = 2.0 / a.shape[0]
        m = np.diag([dx, dx, dx, 1.0])
        m[3, :3] = -1.0                                   # like backend/export/vdb.py
        grid.transform = vdb.createLinearTransform(m)
        grid.copyFromArray(a, tolerance=0 if name == GRID else 1e-4)
        grid.saveFloatAsHalf = True
        grids.append(grid)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    vdb.write(path + ".part", grids=grids)
    os.replace(path + ".part", path)


# --------------------------------------------------------------------------------------------
# the object and its frames
# --------------------------------------------------------------------------------------------
_HANDLERS = []


def remove_handlers():
    """Take the frame handlers of earlier scenes out (build_scene starts with this)."""
    for h in _HANDLERS:
        if h in bpy.app.handlers.frame_change_pre:
            bpy.app.handlers.frame_change_pre.remove(h)
    _HANDLERS.clear()


def neighbours(frames, time) -> tuple:
    """The frame at or before `time` and the one after it (the same one twice at a frame, or outside the range)."""
    before, after = max((f for f in frames if f <= time), default=None), min((f for f in frames if f >= time), default=None)
    return (after if before is None else before), (before if after is None else after)


class ViewVolume:
    """
    A volume object that shows one view grid per scene frame, also between snapshots.

    frame_files : {frame: [(vdb path, sidecar)]}
    fade        : (r0, r1), the camera's fade sphere: r1 is the radius in view. frame_fade {frame:
                  (center, (r0, r1))} gives it per frame. Without either, the whole box is in view.

    Each view grid is made when its frame is first shown, and kept in <folder>/<name>_view/. The material finds
    the place of the core (the densest gas) in the object property "ac_core". `followers` are functions
    f(object, facts) called on every frame with {"center", "radius", "core", "peak"}: a star light uses this.
    """

    def __init__(self, folder: str, frame_files: dict, prep: dict, name: str, material, fade: tuple = None,
                 frame_fade: dict = None):
        self.folder, self.files, self.o, self.name = folder, frame_files, options(prep), name
        self.fade, self.frame_fade = fade, frame_fade
        self.followers = []
        self._read = {}
        self.volume = bpy.data.volumes.new(name)
        self.object = bpy.data.objects.new(name, self.volume)
        bpy.context.scene.collection.objects.link(self.object)
        if material is not None:
            self.volume.materials.append(material)
        self.volume.render.space = "OBJECT"           # the same optical depth at every object scale
        self.object["ac_star"] = [0.0, 0.0, 0.0]
        show = self.show                              # one bound method, so that it can be found and removed
        bpy.app.handlers.frame_change_pre.append(show)
        _HANDLERS.append(show)

    def view(self, time):
        """(center, radius) of the sphere in view at a time counted in snapshots."""
        if self.frame_fade:
            (a, b), w = neighbours(self.frame_fade, time), 0.0
            if b != a:
                w = (time - a) / (b - a)
            (ca, (_, ra)), (cb, (_, rb)) = self.frame_fade[a], self.frame_fade[b]
            return tuple(p + (q - p) * w for p, q in zip(ca, cb)), float(ra * (rb / ra) ** w)
        box = self.files[neighbours(self.files, time)[0]][0][1]["bounds"]
        lo, hi = (np.asarray(box[k], dtype=float) for k in ("left_edge", "right_edge"))
        if self.fade:
            return (0.0, 0.0, 0.0), float(self.fade[1])
        return tuple((lo + hi) / 2), float((hi - lo).min() / 2) * (self.o["repeat"] or 1.0)

    def _levels(self, frame):
        """(density levels, ion levels) of a snapshot, coarsest first. The last two are kept: the frames between them need both."""
        if frame not in self._read:
            while len(self._read) > 1:
                self._read.pop(next(iter(self._read)))
            o, files = self.o, self._sorted(frame)
            self._read[frame] = ([_read_level(p, s, o["field"]) for p, s in files],
                                 {k: [_read_level(p, s, f, log=False) for p, s in files] for k, f in (o["ionized"] or {}).items()})
        return self._read[frame]

    def _sorted(self, frame):
        return sorted(self.files[frame], key=lambda f: -f[1]["grids"][0]["cell_size"][0])

    def grid_file(self, frame, step=1):
        """The view grid of scene frame `frame` (made now if needed) and its facts. step: scene frames per snapshot."""
        time = frame / step
        a, b = neighbours(self.files, time)
        w = (time - a) / (b - a) if b != a else 0.0
        parts = [(f, v) for f, v in ((a, 1 - w), (b, w)) if v > 0]
        time = a + w * (b - a)                            # before the first snapshot: the first one
        center, radius = self.view(time)
        o = self.o
        key = json.dumps([VERSION, [[[os.path.basename(p), os.path.getmtime(p)] for p, _ in self._sorted(f)] + [v] for f, v in parts],
                          list(center), radius, o], sort_keys=True)
        path = os.path.join(self.folder, f"{self.name}_view", f"{self.name}_view_{frame:04d}.vdb")
        try:
            with open(path + ".json") as fh:
                facts = json.load(fh)
            if facts["key"] == key and os.path.isfile(path):
                return path, facts
        except (OSError, ValueError, KeyError):
            pass
        fields, core, peak = {}, np.zeros(3), 0.0
        for f, v in parts:
            own = np.asarray(self.view(f)[0], dtype=float)
            density, ions = self._levels(f)
            merged = merge_fields(density, own, radius, o, ions)
            densest = next((s["extra"]["core"] for _, s in self._sorted(f) if (s.get("extra") or {}).get("core")), None)
            place, top = (densest["position"], densest["max"]) if densest else (own, float(merged["g"].max()))
            core, peak = core + v * (np.asarray(place, dtype=float) - own), peak + v * top
            for k, x in merged.items():
                fields[k] = fields[k] + np.float32(v) * x if k in fields else np.float32(v) * x
        arrays, ref, _ = prepare_view(fields, radius, o)
        _write_view(path, arrays)
        facts = {"key": key, "center": list(center), "radius": radius, "ref": ref, "peak": peak, "core": (core + center).tolist()}
        with open(path + ".json", "w") as fh:
            json.dump(facts, fh)
        return path, facts

    def show(self, scene, *args):
        step = round(scene.render.frame_map_new / scene.render.frame_map_old)
        path, facts = self.grid_file(scene.frame_current, step)
        vol, obj = self.volume, self.object
        # Blender keeps a file it has read, so a grid that was made again needs a reload
        if vol.filepath == path and vol.get("ac_key") != facts["key"]:
            vol.grids.unload()
        vol.filepath, vol["ac_key"] = path, facts["key"]
        obj.location, obj.scale = facts["center"], (facts["radius"],) * 3
        obj["ac_core"] = [(c - t) / facts["radius"] for c, t in zip(facts["core"], facts["center"])]
        for follow in self.followers:
            follow(obj, facts)
        obj.update_tag()
