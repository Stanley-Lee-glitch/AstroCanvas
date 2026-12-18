"""FRAMES_DIR/<snap>/gas.vdb -> gas.npz (all grids as dense arrays). Needs pyopenvdb (e.g. apt python3-openvdb).
    python vdb_to_npz.py FRAMES_DIR/<snap> [OUT.npz]"""
import sys, numpy as np, json
try:
    import pyopenvdb as vdb
except ImportError:
    import openvdb as vdb
fd = sys.argv[1]; out = sys.argv[2] if len(sys.argv) > 2 else fd + "/gas.npz"
meta = json.load(open(fd + "/gas.vdb.json"))
res = {}
for g in meta["grids"]:
    grid = vdb.read(fd + "/gas.vdb", g["name"])
    n = g["dims"]; a = np.full(n, g["background"], np.float32)
    grid.copyToArray(a, ijk=(0, 0, 0))
    res[g["name"]] = a; print(g["name"], a.shape, float(a.min()), float(a.max()))
np.savez(out, **res)
