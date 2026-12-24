# AstroCanvas, step 2 (inside Blender 4.2+): build the Blender scene from blender.json.
#
# One script for every example. The look lives in the example's blender.json (objects and their
# materials, camera, lights, render settings); edit that file, not this one.
#
#   * `astrocanvas render blender.json` starts Blender with this script and renders;
#   * or open the example's .blend (this script is in its Scripting tab) and press Run Script. It
#     reads blender.json next to the .blend. Then render (F12 for one frame, Ctrl+F12 for all).
#
# What `astrocanvas render` starts, for your own Blender options (they go BEFORE "--"):
#       blender -b --factory-startup --python <this file> -- blender.json --render
# After "--": the settings file (default: blender.json next to the open .blend, or in the current
# folder), --set key=value (change one setting for this run, repeatable), --render (render, then
# stop), --frames 20 or 0:28 (only these), --out PATH (where the pictures go, default Images/frame_),
# --describe (list every type and option).
import argparse
import importlib.util
import os
import sys

import bpy


def _package():
    """The astrocanvas/ folder this script belongs to, or None (then `import astrocanvas` must work)."""
    try:
        here = [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
    except NameError:
        here = []
    if bpy.data.filepath:           # a copy in an example's .blend: the clone is two folders up
        here.append(os.path.join(os.path.dirname(bpy.path.abspath(bpy.data.filepath)), "..", "..", "astrocanvas"))
    return next((os.path.normpath(d) for d in here if os.path.isfile(os.path.join(d, "blender", "scene.py"))), None)


def _make_importable(package):
    """`import astrocanvas` from this folder alone. Its parent stays off sys.path: after pip install that
    is site-packages, whose numpy and h5py are built for another Python than Blender's."""
    if package and "astrocanvas" not in sys.modules:
        spec = importlib.util.spec_from_file_location("astrocanvas", os.path.join(package, "__init__.py"),
                                                      submodule_search_locations=[package])
        module = sys.modules["astrocanvas"] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)


def _args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else (sys.argv[1:] if not bpy.app.binary_path else [])
    ap = argparse.ArgumentParser(prog="blender_scene.py")
    ap.add_argument("settings", nargs="?")
    ap.add_argument("--set", action="append", default=[], dest="sets")
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--frames")
    ap.add_argument("--out")
    ap.add_argument("--describe", action="store_true")
    a = ap.parse_args(argv)
    if a.settings is None:
        base = os.path.dirname(bpy.path.abspath(bpy.data.filepath)) if bpy.data.filepath else os.getcwd()
        a.settings = os.path.join(base, "blender.json")
    return a


_make_importable(_package())
try:
    from astrocanvas.blender import scene
except ModuleNotFoundError as e:
    if e.name != "astrocanvas":
        raise
    raise ImportError("AstroCanvas was not found. Keep the .blend in Example/<name>/ of a clone, "
                     "or run: astrocanvas render --open blender.json") from None

args = _args()
if args.describe:
    print(scene.describe())
else:
    ctx = scene.build_scene(scene.load_config(args.settings, args.sets))
    scene.render_frames(ctx, args.render, args.frames, args.out)
