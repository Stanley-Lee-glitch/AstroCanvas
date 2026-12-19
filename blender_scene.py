# AstroCanvas, step 2 (inside Blender 4.2+): build the Blender scene from blender.json.
#
# One script for every example. The look lives in the example's blender.json (objects and their
# materials, camera, lights, render settings); edit that file, not this one.
#
# Two ways to run it:
#   * open the example's .blend (this script is in its Scripting tab) and press Run Script. It
#     reads blender.json next to the .blend. Then render (F12 for one frame, Ctrl+F12 for all);
#   * headless, from the example folder:
#       blender -b --factory-startup --python ../../blender_scene.py -o "//Blender_Plot/frame_" -a -- blender.json
#     Blender's own options (-o, -f, -s, -e, -a) go BEFORE "--": Blender ignores everything after it.
#     Everything after "--" is for this script: the settings file (default: blender.json in the
#     current folder) and any number of --set key=value to change one setting for this run, e.g.
#       --set camera.view=mid   --set render.samples=16   --set objects.field_lines.enabled=true
#     FRAME_START / FRAME_END (environment) import only those frames (run.sh renders each frame
#     while the backend is still exporting).
#   * `python blender_scene.py --describe` (with bpy installed) lists every type and option.
#
# The .blend files hold a copy of this file; after editing it run
#   python Example/build_example_blends.py      (needs bpy, see that file)
import os
import runpy
import sys

import bpy


def _clone():
    """The AstroCanvas clone: this file's folder, or two up from the open example .blend."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if os.path.isfile(os.path.join(here, "local_import.py")):
            return here
    except NameError:
        pass
    if bpy.data.filepath:
        return os.path.join(os.path.dirname(bpy.path.abspath(bpy.data.filepath)), "..", "..")
    return os.getcwd()


def _args():
    """(settings file, [--set assignments], describe?) from the arguments after "--"."""
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else (sys.argv[1:] if not bpy.app.binary_path else [])
    path, sets, describe = None, [], False
    it = iter(argv)
    for a in it:
        if a == "--set":
            sets.append(next(it))
        elif a.startswith("--set="):
            sets.append(a[6:])
        elif a == "--describe":
            describe = True
        elif not a.startswith("-") and path is None:
            path = a
    if path is None:
        base = os.path.dirname(bpy.path.abspath(bpy.data.filepath)) if bpy.data.filepath else os.getcwd()
        path = os.path.join(base, "blender.json")
    for env, key in (("FRAME_START", "frames.start"), ("FRAME_END", "frames.end")):
        if env in os.environ:
            sets.append(f"{key}={os.environ[env]}")
    return path, sets, describe


runpy.run_path(os.path.join(_clone(), "local_import.py"))   # makes `import astrocanvas` work from this clone
from astrocanvas.Blender_Effect import scene_config

settings, sets, describe = _args()
if describe:
    print(scene_config.describe())
else:
    ctx = scene_config.build_scene(scene_config.load_config(settings, sets))
    scene_config.render_frames(ctx)
