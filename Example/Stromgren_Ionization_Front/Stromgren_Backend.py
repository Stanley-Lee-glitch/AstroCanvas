# Step 1 (normal Python 3.11 env with yt): SWIFT snapshots -> ion-fraction grids -> one band VDB per snapshot.
#   python Stromgren_Backend.py
# Each "layer" lights one thin shell of one ion. Pick per layer:
#   mode  = "contour" : shell where the fraction == level
#           "ridge"   : shell at `level` x the height of the nearest ridge (ridges found with the
#                       same Hessian + NMS method as grid_to_ridge_surface), so it follows ridges
#                       whose height changes along the shell
#   width = thickness of the shell (fraction units for contour, units of local peak for ridge)
import os
import runpy
runpy.run_path("../../local_import.py")  # only needed if astrocanvas is not pip-installed (pip install -e .)

import yt
from astrocanvas.backend import (
    collect_snapshot_files,
    export_particle_vdb_sequence,
    generate_species_fraction_fields,
)

input_dir = "Data"
output_dir = "Output"   # -> Output/Stromgren/Stromgren_0000.vdb (+ .vdb.json) per snapshot, and Output/sequence.json
element = "N"        # CHIMES element whose ions are shown ("N", "O", "C", ...)
res = 256            # grid resolution (256 takes ~1 min per snapshot)

# Outside -> in: NI rim (the front), NII shell, NIII body, NIV core.
# Colours, gains and face fading are set in Stromgren_Blender.py (LAYER_STYLE).
LAYERS = [
    dict(field="NI_fraction",   mode="contour", level=0.5, width=0.02),
    dict(field="NII_fraction",  mode="ridge",   level=0.9, width=0.04),
    dict(field="NIII_fraction", mode="ridge",   level=0.9, width=0.04),
    dict(field="NIV_fraction",  mode="contour", level=0.6, width=0.03),
]

# The getters for NI_fraction, NII_fraction, ... (each / total N) only depend on the CHIMES
# column layout, so they are built once from the first snapshot; the export passes each
# snapshot's data to them.
first = collect_snapshot_files(input_dir)[0]
ion_fields = generate_species_fraction_fields(yt.load(first), element)

# The usual particle -> VDB sequence export; `bands=` writes the band fields and stores the
# layers in each .vdb.json. normalize=True scales the box to [-0.5, 0.5] for the Blender camera.
# Missing snapshots (gaps in the numbering) are interpolated as in every other export.
# half_float=True stores 16-bit floats: ~1/3 of the file size (126 -> 47 MB at res 256),
# and the render is the same.
export_particle_vdb_sequence(
    input_dir, output_dir, object_name="Stromgren",
    ptype="PartType0", fields=ion_fields, res=res,
    intensive=True, center=True, normalize=True,
    bands=LAYERS, band_kwargs=dict(half_float=True),
)
