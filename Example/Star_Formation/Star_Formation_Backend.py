# Star Formation, step 1 (outside Blender): AMR snapshots -> one seamless VDB per AMR level.
# Render with Star_Formation_Blender.py.
#
# Data/ holds every 5th snapshot of the run (DiskForm.hydro.00000 ... 00140, density only,
# float32 + gzip as written by Tools/extract_snapshot.py). Put the full run there instead and the
# same script exports all of it. Frame numbers are positions in the sorted snapshot list,
# so with every 5th snapshot frame N is snapshot 5*N.
import runpy
runpy.run_path("../../local_import.py")  # only needed if astrocanvas is not pip-installed (pip install -e .)

from astrocanvas.backend import export_volume_vdb_sequence

# layout="levels": each AMR level becomes one complete grid (cells under a finer level are
# filled with its average), written as Output/Star_Formation_level_<L>/Star_Formation_level_<L>_NNNN.vdb
# (one numbered sequence per level, which Blender plays on one object) plus Output/sequence.json.
# Each .vdb.json sidecar stores the level box, the next finer box and the core position,
# which the Blender side uses to blend levels and follow the core.
export_volume_vdb_sequence(input_dir="Data", output_dir="Output", object_name="Star_Formation",
                           start_frame=None, end_frame=None,  # all snapshots (positions in the sorted list)
                           vtype="gas", field="density", log=True, scale=100,
                           layout="levels", preview_every=None)
