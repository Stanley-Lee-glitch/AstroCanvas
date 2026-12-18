# Star Formation, optional step 3 (inside Blender): magnetic field lines as glowing tubes.
# The lines come from the web viewer folder (Viewer/, built with `python Viewer/make_viewer.py bfield
# Example/Star_Formation/Viewer <athdf files with Bcc1-3 and vel1-3>`): the same lines are followed from
# snapshot to snapshot with the gas, so in Blender they bend and drift smoothly between frames.
# Run it after Star_Formation_Blender.py, in the same Blender session or on the saved scene:
#   blender -b Star_Formation.blend --python Star_Formation_BField_Blender.py -o "//Blender_Plot/bfield_" -s 0 -e 28 -a
# or in the Scripting tab: open this file and press Run Script.
# Frame N is viewer frame N (snapshot 5N), like the volume animation. FRAMES_PER_SNAPSHOT=4 makes the lines
# move four times slower (use it for a lines-only animation; the volumes still change once per snapshot).
import os
import runpy

import bpy


def _here():
    if bpy.data.filepath:
        return os.path.dirname(bpy.path.abspath(bpy.data.filepath))
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()


HERE = _here()
runpy.run_path(os.path.join(HERE, "..", "..", "local_import.py"))  # makes `import astrocanvas` work from this clone
from astrocanvas.api import import_field_lines

SETS = [s for s in os.environ.get("SETS", "cloud,core,disk").split(",") if s]   # Cloud: whole cloud; Core, Disk: zoomed views
FRAMES_PER_SNAPSHOT = float(os.environ.get("FRAMES_PER_SNAPSHOT", "1"))
lines = import_field_lines(os.path.join(HERE, "Viewer"), sets=SETS, frame_start=0,
                           frames_per_snapshot=FRAMES_PER_SNAPSHOT, scale=100.0, strength=6.0)
for k, ob in lines.items():
    print("field lines:", ob.name, ob["astrocanvas_lines"].to_dict())
