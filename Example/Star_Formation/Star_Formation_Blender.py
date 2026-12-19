# Star Formation, step 2 (inside Blender): layered (Gaussian-band) volume render of the
# per-level export written by pipeline.json (astrocanvas run pipeline.json).
# Two ways to run it:
#   * open Star_Formation.blend (this script is inside it, in the Scripting tab) and press
#     Run Script, then render (F12 for one frame, Ctrl+F12 for the animation into Blender_Plot/);
#   * headless: blender -b --factory-startup -E CYCLES --python Star_Formation_Blender.py -o "//Blender_Plot/frame_" -s 0 -e 28 -a
# The .blend holds a copy of this file. After editing this file, run
#   python ../build_example_blends.py      (needs bpy, see that file)
# so the copy stays the same; Blender also marks the copy as changed outside Blender.
# run.sh renders each frame while the backend is still exporting; it sets
# FRAME_START/FRAME_END so only that frame's VDBs are imported.
# VIEW=track (default) follows the collapsing core automatically; full/mid/inner/core
# are fixed views centred on the box. The run spans log10(rho) = -2..7.6 over 4 decades
# in size, so the disk only shows up in the zoomed views.
import os
import runpy
import sys

import bpy
from mathutils import Vector


def _here():
    """Folder of this example: next to the .blend when run from inside it, else next to this file."""
    if bpy.data.filepath:
        return os.path.dirname(bpy.path.abspath(bpy.data.filepath))
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()


HERE = _here()
OUTPUT = os.path.join(HERE, "Output")
runpy.run_path(os.path.join(HERE, "..", "..", "local_import.py"))  # makes `import astrocanvas` work from this clone
from astrocanvas.api import *

VIEW = os.environ.get("VIEW", "track")       # track | full | mid | inner | core
# Snapshots per frame: Data/ ships every 5th snapshot (frames 0-28 = snapshots 0-140).
# Use SNAPSHOT_STEP=1 (and -e 141) after putting the full run in Data/.
SNAPSHOT_STEP = int(os.environ.get("SNAPSHOT_STEP", "5"))
# Core-tracking camera: start flying in once the peak log rho reaches FORM_VALUE (3.3 is
# snapshot ~30, as the clump starts to collapse; 5.0 waits until the core has formed at
# ~35) and take ZOOM_SNAPSHOTS snapshots to reach the inner view.
FORM_VALUE = float(os.environ.get("FORM_VALUE", "3.3"))
ZOOM_SNAPSHOTS = float(os.environ.get("ZOOM_SNAPSHOTS", "40"))
# Import only these frames (default: all exported frames)
FRAME_START = int(os.environ.get("FRAME_START", "0"))
FRAME_END = int(os.environ["FRAME_END"]) if "FRAME_END" in os.environ else None
# camera distance and soft fade radius (world units; the box is -50..50)
VIEWS = {"full": (165, (22, 48)), "mid": (22, (7, 12.5)),
         "inner": (2.6, (0.9, 1.6)), "core": (0.45, (0.15, 0.25))}

scene = SceneManager()
scene.clear_scene(use_empty=False)
vl = bpy.context.view_layer
vl.active_layer_collection = vl.layer_collection

if VIEW == "track":
    # Start on the whole cloud; once the clump collapses (peak log rho >= FORM_VALUE) fly in
    # slowly to the inner view and follow the core (it collapses off-centre).
    scene.set_camera(location=(165, 0, 0), look_at=(0, 0, 0))
    track = compute_core_track(OUTPUT, form_value=FORM_VALUE,
                               zoom_frames=max(1, round(ZOOM_SNAPSHOTS / SNAPSHOT_STEP)),
                               smooth=2.0 / SNAPSHOT_STEP)
    frame_fade = setup_core_tracking_camera(track, far=VIEWS["full"], near=VIEWS["inner"])
    fade = VIEWS["full"][1]
else:
    dist, fade = VIEWS[VIEW]
    cam = Vector((1.0, 0.75, 0.6)).normalized() * dist
    scene.set_camera(location=tuple(cam), look_at=(0, 0, 0))
    bpy.context.scene.camera.data.clip_start = dist * 1e-3
    frame_fade = None

# Bands every ~0.75 dex in log density. Amplitudes grow 10**(0.55 * log rho):
# small dense layers need more emission per length than the big diffuse ones.
# The core reaches log rho ~7.6, so the top bands go up to 7.0.
centers = [-1.0, -0.3, 0.4, 1.2, 2.0, 3.0, 4.2, 5.4, 6.2, 7.0]
# The usual volume import; the material builder reads each level's box from its .vdb.json
# and blends neighbouring levels so the hand-over between them has no seam.
setup_volume_animation(OUTPUT, start_frame=FRAME_START, end_frame=FRAME_END,
                       material=amr_level_band_material(
    centers=centers, widths=0.09,
    amplitudes=log_band_amplitudes(centers, base=0.003, slope=0.55),
    cmap_name="turbo", vmin=-1.3, vmax=7.3, fade=fade, frame_fade=frame_fade))

scene.set_world_background(color=(0.0, 0.0, 0.0, 1.0), strength=0.0)
sc = bpy.context.scene
sc.render.engine = 'CYCLES'
sc.cycles.device = 'GPU'               # falls back to CPU if no GPU is enabled in preferences
sc.cycles.samples = 32
sc.cycles.use_denoising = True
sc.cycles.volume_bounces = 0           # emission only: no scattering needed
sc.cycles.max_bounces = 4
sc.cycles.transparent_max_bounces = 64
set_volume_steps(sc, step_rate=1.0, max_steps=1024)   # also switches on Biased ray marching in Blender 5
sc.view_settings.view_transform = 'AgX'
sc.render.resolution_percentage = 50
sc.render.filepath = os.path.join(HERE, "Blender_Plot", "frame_")   # Ctrl+F12 in the .blend; -o overrides it
