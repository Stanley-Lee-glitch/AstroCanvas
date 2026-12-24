"""The page's Mid and Inner buttons: the balls that hold 25 % and 10 % of the gas.

For each share, every snapshot has a smallest ball around its densest region that holds that share of all the mass
in the box (found with a shrinking sphere, Power et al. 2003, the way half-mass radii are measured). The snapshot
where the gas is most concentrated sets the size, one size for the whole run, so a button always means the same
distance. From that snapshot the ball is followed forwards and backwards, to where the gas around it went.

It works on the page's own 8-bit cubes, so a viewer built earlier can get the two buttons without its simulation
data (add_close_views). Needs only numpy and Pillow."""
import json
import os

import numpy as np

SHARES = {"mid": 0.25, "inner": 0.10}
CELLS = 32                    # cells used along each side of a level: the balls are far larger than a cell


def gas(q, boxes, data_box, lo, hi, log):
    """One snapshot of the page, uint8 [levels, z, y, x] -> (positions [n, 3], mass [n], density [n]) of the cells
    with data, each place once (from its finest level). A field that is not a density counts by its value."""
    N = q.shape[-1]
    side = max(b - a for a, b in zip(*data_box))
    value = lo + np.arange(256) / 255 * (hi - lo)
    value = 10.0 ** (value - hi) if log else np.maximum(value, 0) / (max(abs(lo), abs(hi)) or 1)
    where, mass, density = [], [], []
    for level, (*centre, half) in enumerate(boxes):
        need = CELLS * max(1, 2 * half / side)                # a cube can be drawn wider than the data
        f = max((k for k in range(1, N + 1) if N % k == 0 and N // k >= need), default=1)
        n = N // f
        cell = 2 * half / n
        at = [c - half + (np.arange(n) + 0.5) * cell for c in centre]
        keep = grid_and([(a > data_box[0][k]) & (a < data_box[1][k]) for k, a in enumerate(at)])
        if level + 1 < len(boxes):
            *c2, h2 = boxes[level + 1]
            keep &= ~grid_and([np.abs(a - c2[k]) < h2 for k, a in enumerate(at)])
        z, y, x = np.nonzero(keep)
        where.append(np.stack([at[0][x], at[1][y], at[2][z]], 1))
        density.append(value[q[level]].reshape(n, f, n, f, n, f).mean((1, 3, 5))[keep])
        mass.append(density[-1] * cell ** 3)
    return tuple(np.concatenate(a).astype(np.float32) for a in (where, mass, density))


def grid_and(axes):
    """Three boolean arrays along x, y, z -> their product as [z, y, x]."""
    x, y, z = axes
    return z[:, None, None] & y[None, :, None] & x[None, None, :]


def centre_of(where, mass):
    return (where * mass[:, None]).sum(0, dtype=float) / mass.sum(dtype=float)


def smallest_ball(where, mass, density, share, within=None):
    """(centre, radius) of the ball that holds `share` of the mass, around the densest region of that size, looked
    for inside the ball `within`. The shrinking sphere can end between two equal clouds, so a ball around the
    densest cell is tried too."""
    here = slice(None) if within is None else ((where - within[0]) ** 2).sum(1) < within[1] ** 2
    ball = with_share(where, mass, shrink(where[here], mass[here], share * mass.sum(dtype=float)), share)
    other = with_share(where, mass, follow(where, mass, where[here][np.argmax(density[here])], ball[1]), share)
    return other if other[1] < 0.95 * ball[1] else ball


def with_share(where, mass, c, share):
    """(c, radius of the ball around c that holds `share` of the mass)."""
    d = np.linalg.norm(where - c, axis=1)
    order = np.argsort(d)
    k = np.searchsorted(np.cumsum(mass[order], dtype=float), share * mass.sum(dtype=float))
    return c, float(d[order[min(k, len(order) - 1)]])


def shrink(where, mass, least):
    """The centre a sphere shrinks to around the mass, down to where it holds `least`."""
    if not mass.sum() > 0:
        return where.mean(0)
    c = centre_of(where, mass)
    r = np.linalg.norm(where - c, axis=1).max()
    p, m = where, mass
    while True:
        r *= 0.92
        d = np.linalg.norm(p - c, axis=1)
        inside = d < r
        if m[inside].sum(dtype=float) < least or inside.sum() < 8:
            break
        c = centre_of(p[inside], m[inside])
        near = d < 2 * r                       # what lies farther out can't matter any more
        p, m = p[near], m[near]
    return c


def follow(where, mass, c, radius):
    """The centre of the ball of this radius near c, pulled to the mass around it."""
    for _ in range(100):
        near = 1 - ((where - c) ** 2).sum(1) / radius ** 2      # weight 1 at the centre, 0 at the edge: no jumps
        inside = near > 0
        weight = mass[inside] * near[inside]
        if not weight.sum() > 0:
            break
        before, c = c, centre_of(where[inside], weight)
        if np.linalg.norm(c - before) < 1e-3 * radius:
            break
    return c


def close_views(snapshots):
    """[(positions, mass, density)] of every snapshot -> {"mid": {"radius", "centres": one per snapshot}, "inner": ...},
    or None when there is nothing to zoom in on."""
    if any(not m.sum() > 0 for _, m, _ in snapshots):
        return None
    out, outer = {}, None
    for name, share in SHARES.items():
        balls = [smallest_ball(*s, share, outer and (outer[0][i], outer[1])) for i, s in enumerate(snapshots)]
        best = min(range(len(balls)), key=lambda i: balls[i][1])
        radius = balls[best][1]
        centres = {best: balls[best][0]}
        for steps in (range(best + 1, len(balls)), range(best - 1, -1, -1)):
            c = balls[best][0]
            for i in steps:
                c = centres[i] = follow(*snapshots[i][:2], c, radius)
        outer = centres, radius                # Inner lies inside Mid
        out[name] = {"radius": float(f"{radius:.4g}"),
                     "centres": [[round(float(x), 5) for x in centres[i]] for i in range(len(balls))]}
    return out


def add_close_views(folder):
    """Write "close_views" into a built viewer's data.json when it has none. True when it was added."""
    path = os.path.join(folder, "data.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    frames = data.get("frames") or []
    files = [os.path.join(folder, p) for f in frames for p in f.get("parts", [])]
    if data.get("mode") != "amr" or not data.get("autoview") or "close_views" in data or not all(map(os.path.isfile, files)):
        return False
    half = data.get("autobox") or data["half"]
    snapshots = [gas(read_cubes(folder, f, data["N"]), f["boxes"], f.get("box") or [[-half] * 3, [half] * 3],
                     data["lo"], data["hi"], data.get("log")) for f in frames]
    views = close_views(snapshots)
    if views:
        data["close_views"] = views
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, separators=(",", ":"))
    return bool(views)


def read_cubes(folder, frame, N):
    """The PNG mosaics of one snapshot -> uint8 [levels, z, y, x]."""
    from PIL import Image
    planes = []
    for part in frame["parts"]:
        with Image.open(os.path.join(folder, part)) as im:
            a = np.asarray(im)
        planes.append(a.reshape(a.shape[0] // N, N, a.shape[1] // N, N).swapaxes(1, 2).reshape(-1, N, N))
    return np.concatenate(planes)[:frame["planes"]].reshape(-1, N, N, N)
