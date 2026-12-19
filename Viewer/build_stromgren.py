"""Stromgren SWIFT snapshot -> the 4 glass-band fields of the Strömgren pipeline.json (saved as OUT.npz + OUT.json),
for `make_viewer.py strom OUT.npz`.
    python build_stromgren.py SNAPSHOT.hdf5 OUT RES      (RES 256 ~ 1-2 min)"""
import runpy, sys, time, json, pathlib, numpy as np
runpy.run_path(str(pathlib.Path(__file__).resolve().parents[1] / "local_import.py"))   # import astrocanvas from this clone
import yt
from astrocanvas.backend.plugin.swift_chimes_species import generate_species_fraction_fields
from astrocanvas.backend.calculate.sph_to_grid import sph_to_grid
from astrocanvas.backend.load.particle_data import load_particles
from astrocanvas.backend.calculate.field_ops import band_fields

path, out, res = sys.argv[1], sys.argv[2], int(sys.argv[3])
LAYERS = [
    dict(field="NI_fraction",   mode="contour", level=0.5, width=0.02),
    dict(field="NII_fraction",  mode="ridge",   level=0.9, width=0.04),
    dict(field="NIII_fraction", mode="ridge",   level=0.9, width=0.04),
    dict(field="NIV_fraction",  mode="contour", level=0.6, width=0.03),
]
t = time.time()
ds = yt.load(path)
fields = generate_species_fraction_fields(ds, "N")
p = load_particles(ds, ptype="PartType0", fields=fields)
vol = sph_to_grid(p, fields=sorted({l["field"] for l in LAYERS}), res=res, intensive=True, center=True)
arr = band_fields(vol.fields, LAYERS, smooth_sigma=0.8)
print("grid", time.time() - t, vol.dims, vol.left_edge, vol.right_edge)
names = list(arr)
for n in names: print(n, arr[n].shape, np.percentile(arr[n], [0, 50, 99, 100]).round(3))
np.savez(out, **arr)
json.dump(dict(names=names, layers=LAYERS, le=list(map(float, vol.left_edge)), re=list(map(float, vol.right_edge))), open(out + ".json", "w"))
