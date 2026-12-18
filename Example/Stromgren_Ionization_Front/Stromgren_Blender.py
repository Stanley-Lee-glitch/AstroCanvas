# Step 2 (inside Blender 4.2+): glass-like look of the ion shells written by Stromgren_Backend.py.
# Two ways to run it:
#   * open Stromgren_Ionization_Front.blend (this script is inside it, in the Scripting tab) and
#     press Run Script. It loads the shells and sets up the live look: the 3D viewport switches
#     to Rendered (Eevee) through the camera and shows the glass bands in a few seconds. Orbit,
#     zoom and play the timeline as usual; F12 renders the same look. No render starts unless
#     you set RENDER below;
#   * headless: blender -b --factory-startup --python Stromgren_Blender.py
#     (run.sh does this frame by frame while the backend is still exporting). Headless runs
#     render the composite to Render/Stromgren_XXXX.png.
# The .blend holds a copy of this file. After editing this file, run
#   python ../build_example_blends.py      (needs bpy, see that file)
# so the copy stays the same; Blender also marks the copy as changed outside Blender.
#
# Two looks, both from look.json:
#   live      : Eevee, in the viewport. look.json "live.mode" picks how:
#               "composite" (default): the 4 layers go into the R, G, B and alpha of one Eevee
#               image and the viewport compositor does the composite's steps (normalise each
#               layer, fade faces, MAX merge). Same look as the composite, a little softer.
#               "sum": one volume shader, edges glow from the shell normal (the band gradient
#               grids in the VDB), layers add up. Works for any number of layers.
#   composite : renders every layer once (Cycles, linear EXR), then combines them
#               swiftsimio-style: each layer normalised on its own, edges kept bright, face-on
#               parts dimmed, layers merged with a per-pixel MAX. The reference final image.
#
# Tuning the composite: change look.json and run again with REUSE_LAYERS=1. The layer EXRs from
# the last render are reused, so only the composite is redone (a few seconds):
#   REUSE_LAYERS=1 blender -b --factory-startup --python Stromgren_Blender.py
# Tuning the live look: change look.json ("layers" and "live") and press Run Script again.
import json
import os
import runpy
import sys

import bpy


def _here():
    """Folder of this example: next to the .blend when run from inside it, else next to this file."""
    if bpy.data.filepath:
        return os.path.dirname(bpy.path.abspath(bpy.data.filepath))
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()


HERE = _here()
runpy.run_path(os.path.join(HERE, "..", "..", "local_import.py"))  # makes `import astrocanvas` work from this clone
from astrocanvas.api import (SceneManager, setup_volume_animation, render_glass_bands, setup_live_glass_view,
                          setup_live_composite_view)
from astrocanvas.Blender_Effect.glass_bands import load_layers, _visible_volume_objects

# What to do after loading. "none": only set up the live viewport look (default in the .blend);
# "live": also render the live look (Eevee) to Render/Stromgren_XXXX_live.png;
# "composite": render the final composite to Render/Stromgren_XXXX.png (default headless).
RENDER = os.environ.get("RENDER", "composite" if bpy.app.background else "none")

output_dir = os.path.join(HERE, "Output")
render_dir = os.path.join(HERE, "Render")
resolution = tuple(int(v) for v in os.environ.get("RES", "800,600").split(","))   # e.g. RES=400,300 for a quick test
samples = 8                  # emission-only volumes denoise well; 8-16 is enough
REUSE_LAYERS = os.environ.get("REUSE_LAYERS", "0") == "1"
# Import only these frames (run.sh sets them to render each frame as soon as it is exported)
FRAME_START = int(os.environ.get("FRAME_START", "0"))
FRAME_END = int(os.environ["FRAME_END"]) if "FRAME_END" in os.environ else None

# ---- Look: read from look.json next to this script ----
# Per-layer colour / gain / fade_faces by field, and the tone settings. Edit look.json and
# run again with REUSE_LAYERS=1: no new render is needed. LOOK=other.json uses another file.
with open(os.path.join(HERE, os.environ.get("LOOK", "look.json"))) as fh:
    look = json.load(fh)
LAYER_STYLE = look.get("layers", {})   # fields not listed keep the defaults (white, gain 1)
TONE = look.get("tone", {})            # keys not listed keep DEFAULT_TONE in glass_bands.py
LIVE = look.get("live", {})            # live viewport look, keys not listed keep DEFAULT_LIVE
LIVE_MODE = LIVE.get("mode", "composite")   # "composite" (viewport compositor) or "sum" (one shader)

# ---- Render (needs a new render, REUSE_LAYERS=0) ----
absorption = 0.0             # > 0: shells absorb light, so shells behind others come out dimmer
fade = (0.42, 0.5)           # soft spherical fade (inner, outer radius; the box is [-0.5, 0.5])

scene = SceneManager()
scene.clear_scene(use_empty=False)   # keeps the open .blend (and this script) when run from it
vl = bpy.context.view_layer
vl.active_layer_collection = vl.layer_collection
scene.set_camera(location=(1.05, -1.45, 0.9), look_at=(0, 0, 0), lens=50)   # box is [-0.5, 0.5]
sc = bpy.context.scene
sc.render.resolution_x, sc.render.resolution_y = resolution
sc.cycles.device = "GPU"     # composite only; falls back to CPU if no GPU is enabled in preferences
sc.cycles.use_denoising = True

# Output/sequence.json lists the frames; the VDBs play as one Blender volume sequence.
# Returns {frame: [objects]}
frames = setup_volume_animation(os.path.abspath(output_dir), start_frame=FRAME_START, end_frame=FRAME_END)

# the layers (field, mode, level, width, grid) come from the volume's .vdb.json sidecar
first = min(frames)
sc.frame_set(first)
objs = _visible_volume_objects()
layers = [dict(layer, **LAYER_STYLE.get(layer["field"], {})) for layer in load_layers(None, objs)]



def setup_live(objs):
    """Live look on the volume sequence: Eevee, viewport in Rendered mode (see LIVE_MODE)."""
    if LIVE_MODE == "composite" and len(layers) <= 4:
        # one quick Eevee render measures each layer's brightness for the normalisation
        setup_live_composite_view(objects=objs, layers=layers, fade=fade, tone=TONE, live=LIVE)
    else:
        setup_live_glass_view(objects=objs, layers=layers, fade=fade, tone=TONE, live=LIVE)


if RENDER != "composite":
    setup_live(objs)

if RENDER == "live":
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_depth = "8"
    for frame in sorted(frames):
        sc.frame_set(frame)
        sc.render.filepath = os.path.abspath(os.path.join(render_dir, f"Stromgren_{frame:04d}_live.png"))
        bpy.ops.render.render(write_still=True)
elif RENDER == "composite":
    for frame in sorted(frames):
        sc.frame_set(frame)
        objs = _visible_volume_objects()
        render_glass_bands(
            os.path.abspath(os.path.join(render_dir, f"Stromgren_{frame:04d}.png")),
            layers=layers, objects=objs, samples=samples, absorption=absorption, fade=fade,
            tone=TONE, reuse_layer_images=REUSE_LAYERS,
        )
    # the composite swaps in its own materials, Cycles and EXR output; put the live look back
    # (inside Blender only: headless runs end here)
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_depth = "8"
    sc.frame_set(first)
    if not bpy.app.background:
        setup_live(_visible_volume_objects())
elif RENDER != "none":
    raise ValueError(f"RENDER must be none, live or composite, not {RENDER!r}")
