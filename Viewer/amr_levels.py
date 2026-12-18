"""Athena++ .athdf (trimmed DiskForm) -> per-level N^3 log10(rho) cubes with their boxes.
Handles nested centred levels, off-centre/non-cubic refined regions and a single uniform level.
Output per snapshot: uint8 array (n_levels, N, N, N) + boxes [(cx,cy,cz,half)] in level-0 voxel units."""
import h5py, numpy as np
from scipy import ndimage

SCALE = 128.0       # domain [-0.5,0.5] -> level-0 voxel units (Blender object coords), box half = 64
LO, HI = -2.0, 8.0  # log10 rho quantisation range

def native_levels(path):
    f = h5py.File(path); L = f['Levels'][:]; rho = f['hydro'][0]; g = 2
    x1f, x2f, x3f = f['x1f'][:], f['x2f'][:], f['x3f'][:]
    out = []
    for l in np.unique(L):
        ids = np.where(L == l)[0]
        dx = x1f[ids[0], 1] - x1f[ids[0], 0]
        lo = np.array([x1f[ids, g].min(), x2f[ids, g].min(), x3f[ids, g].min()])
        hi = np.array([x1f[ids, -g-1].max(), x2f[ids, -g-1].max(), x3f[ids, -g-1].max()])
        n = np.round((hi - lo) / dx).astype(int)
        A = np.full(n[::-1], np.nan, np.float32)               # [z, y, x]
        for b in ids:
            i0 = np.round((np.array([x1f[b, g], x2f[b, g], x3f[b, g]]) - lo) / dx).astype(int)
            blk = rho[b, g:-g, g:-g, g:-g]; s = blk.shape[0]
            A[i0[2]:i0[2]+s, i0[1]:i0[1]+s, i0[0]:i0[0]+s] = np.log10(blk)
        out.append(dict(level=int(l), lo=lo, dx=dx, A=A))
    return out

def sample(A, lo, dx, pts):
    """trilinear sample of grid A ([z,y,x], cell-centred from lo) at pts (...,3) xyz."""
    idx = (pts - lo) / dx - 0.5
    return ndimage.map_coordinates(A, [idx[..., 2], idx[..., 1], idx[..., 0]], order=1, mode='nearest')

def build(path, N=128):
    lv = native_levels(path)
    cubes = []
    for d in lv:
        A, lo, dx = d['A'], d['lo'], d['dx']
        ext = np.array(A.shape[::-1]) * dx
        c = lo + ext / 2; h = max(ext.max() / 2, N / 2 * dx)
        dxc = 2 * h / N
        t = (np.arange(N) + 0.5) * dxc - h
        Z, Y, X = np.meshgrid(t + c[2], t + c[1], t + c[0], indexing='ij')
        pts = np.stack([X, Y, Z], -1)
        # native data, pre-smoothed when the cube is coarser than the level
        fac = dxc / dx
        valid = ~np.isnan(A)
        Af = np.where(valid, A, np.nanmean(A))
        if fac > 1.01:
            Af = ndimage.uniform_filter(Af, size=int(round(fac)))
        G = sample(Af, lo, dx, pts)
        inside = sample(valid.astype(np.float32), lo, dx, pts) > 0.5
        inside &= np.all((pts >= lo) & (pts <= lo + ext), axis=-1)
        cubes.append(dict(c=c, h=h, dx=dxc, G=G, inside=inside, pts=pts))
    # missing cells: from the coarser cube first (coarse -> fine), then from the finer one
    for k in range(1, len(cubes)):
        cu, co = cubes[k], cubes[k-1]
        cu['G'] = np.where(cu['inside'], cu['G'], sample(co['G'], co['c'] - co['h'], co['dx'], cu['pts']))
    for k in range(len(cubes) - 2, -1, -1):
        co, fi = cubes[k], cubes[k+1]
        hole = ~co['inside'] & np.all(np.abs(co['pts'] - fi['c']) < fi['h'], axis=-1)
        if hole.any():
            co['G'][hole] = sample(ndimage.uniform_filter(fi['G'], 2), fi['c'] - fi['h'], fi['dx'], co['pts'][hole])
    q = np.stack([np.clip(np.round((cu['G'] - LO) / (HI - LO) * 255), 0, 255).astype(np.uint8) for cu in cubes])
    boxes = [[*(cu['c'] * SCALE), cu['h'] * SCALE] for cu in cubes]
    return q, boxes

if __name__ == "__main__":
    import sys, time
    t = time.time(); q, b = build(sys.argv[1]); print(q.shape, np.round(b, 2).tolist(), time.time() - t)
    np.save(sys.argv[2], q)
