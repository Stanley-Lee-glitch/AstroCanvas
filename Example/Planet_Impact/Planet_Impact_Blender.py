# Planet Impact, step 2 (inside Blender): gas as a volume, the condensed planet surface as a
# mesh, and the debris as fragments, from the export of Planet_Impact_Backend.py.
#
# Two ways to run it:
#   * open Planet_Impact.blend (this script is inside it, in the Scripting tab) and press
#     Run Script, then render (F12 for one frame, Ctrl+F12 for the animation);
#   * headless: blender -b --factory-startup --python Planet_Impact_Blender.py -o "//Blender_Plot/frame_" -a
#     (run.sh does this frame by frame while the backend is still exporting).
#
# What each material state looks like (states come from the ANEOS tables, see the backend):
#   solid crust   -> rough, dark, faint glow          (surface, melt = 0)
#   melt / liquid -> glossy, bright amber glow        (surface, melt = 1)
#   vapour        -> glowing gas, coloured by T       (volume grid "vapour")
#   spray         -> faint haze of expanding ejecta   (volume grid "spray")
#   debris        -> small molten fragments and tendrils (particles fused along their motion),
#                    same amber palette as the surface
# Settings (environment variables): FRAME_START, FRAME_END, CAM_TARGET, CAM_DIST, CAM_ELEV,
# CAM_AZ, SAMPLES, RES_PERCENT.
import json
import math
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
runpy.run_path(os.path.join(HERE, "..", "..", "local_import.py"))  # makes `import astrocanvas` work from this clone
from astrocanvas.api import (SceneManager, load, read_sequence_manifest, setup_mesh_animation,
                          setup_volume_animation, particle_fragments, set_volume_steps)

OUTPUT = os.path.join(HERE, "Output")
FRAME_START = int(os.environ.get("FRAME_START", "0"))
FRAME_END = int(os.environ["FRAME_END"]) if "FRAME_END" in os.environ else None

# ---- look (edit here) ----------------------------------------------------------------
T_RANGE = (3.25, 4.1)             # log10 T [K] mapped onto the amber palette (dark red -> white)
PALETTE = [(0.0, (0.05, 0.008, 0.002)), (0.2, (0.35, 0.05, 0.008)), (0.4, (0.9, 0.22, 0.03)),
           (0.6, (1.0, 0.5, 0.1)), (0.8, (1.0, 0.78, 0.4)), (1.0, (1.0, 0.95, 0.85))]
SURFACE = dict(solid_glow=1.5, melt_glow=4.0, speckle_scale=30.0, rough_solid=0.85, rough_melt=0.25, specular=0.2)
GAS = dict(vapour_density=3.0, vapour_glow=12.0, spray_density=4.0)
DEBRIS = dict(radius_scale=0.11,          # fragment size / particle smoothing length
              size_spread=1.3, max_pieces=3,   # heavy-tailed sizes; each particle splits into 1..3 pieces
              trail_time=450.0, trail_samples=24,  # s of motion each piece drags behind it (velocities: code length / s)
              solid_stretch=0.15, curl=0.35,   # cool, stiff bits stretch 15% as far as hot melt; sideways bend
              wiggle=0.4, voxel_size=0.035, glow=1.2, speckle_scale=60.0)
CAMERA = dict(target=json.loads(os.environ.get("CAM_TARGET", "[-15, -3, 0]")),
              dist=float(os.environ.get("CAM_DIST", "100")), elev=float(os.environ.get("CAM_ELEV", "35")),
              az=float(os.environ.get("CAM_AZ", "-90")), lens=50)

scene = SceneManager()
scene.clear_scene(use_empty=False)
vl = bpy.context.view_layer
vl.active_layer_collection = vl.layer_collection


# ---- small node helpers ------------------------------------------------------------------
def attr(nt, name):
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_name = name
    return a


def maths(nt, op, a, b=None):
    n = nt.nodes.new("ShaderNodeMath")
    n.operation = op
    for i, v in enumerate((a, b)):
        if v is None:
            continue
        if isinstance(v, (int, float)):
            n.inputs[i].default_value = v
        else:
            nt.links.new(v, n.inputs[i])
    return n.outputs[0]


def palette(nt, logT):
    """log10 T -> amber colour ramp."""
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.inputs["From Min"].default_value, mr.inputs["From Max"].default_value = T_RANGE
    nt.links.new(logT, mr.inputs["Value"])
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = "B_SPLINE"
    els = ramp.color_ramp.elements
    for i, (pos, col) in enumerate(PALETTE):
        el = els[i] if i < len(els) else els.new(pos)
        el.position, el.color = pos, (*col, 1.0)
    nt.links.new(mr.outputs[0], ramp.inputs[0])
    return mr.outputs[0], ramp.outputs[0]


def new_material(name):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    return mat, mat.node_tree


# ---- surface: condensed material ------------------------------------------------------------
def surface_material():
    mat, nt = new_material("Impact_surface")
    bsdf = nt.nodes["Principled BSDF"]
    t, col = palette(nt, attr(nt, "logT").outputs["Fac"])
    melt = attr(nt, "melt").outputs["Fac"]
    nt.links.new(col, bsdf.inputs["Base Color"])
    nt.links.new(col, bsdf.inputs["Emission Color"])
    rough = nt.nodes.new("ShaderNodeMapRange")
    rough.inputs["To Min"].default_value, rough.inputs["To Max"].default_value = SURFACE["rough_solid"], SURFACE["rough_melt"]
    nt.links.new(melt, rough.inputs["Value"])
    nt.links.new(rough.outputs[0], bsdf.inputs["Roughness"])
    bsdf.inputs["Specular IOR Level"].default_value = SURFACE["specular"]
    # glow ~ T^2 x (solid_glow .. solid_glow + melt_glow), speckled like a glowing particle crust
    glow = maths(nt, "MULTIPLY", maths(nt, "POWER", t, 2.0),
                 maths(nt, "ADD", maths(nt, "MULTIPLY", melt, SURFACE["melt_glow"]), SURFACE["solid_glow"]))
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = SURFACE["speckle_scale"]
    noise.inputs["Detail"].default_value = 8
    speckle = maths(nt, "ADD", maths(nt, "MULTIPLY", maths(nt, "POWER", noise.outputs["Fac"], 3.0), 4.0), 0.15)
    nt.links.new(maths(nt, "MULTIPLY", glow, speckle), bsdf.inputs["Emission Strength"])
    return mat


# ---- gas: vapour + spray ---------------------------------------------------------------------
def gas_material():
    mat, nt = new_material("Impact_gas")
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    pv = nt.nodes.new("ShaderNodeVolumePrincipled")
    vap = attr(nt, "vapour").outputs["Fac"]
    spray = attr(nt, "spray").outputs["Fac"]
    t, col = palette(nt, attr(nt, "logT").outputs["Fac"])
    density = maths(nt, "ADD", maths(nt, "MULTIPLY", vap, GAS["vapour_density"]),
                    maths(nt, "MULTIPLY", spray, GAS["spray_density"]))
    nt.links.new(density, pv.inputs["Density"])
    pv.inputs["Color"].default_value = (0.25, 0.08, 0.02, 1)
    nt.links.new(col, pv.inputs["Emission Color"])
    glow = maths(nt, "MULTIPLY", maths(nt, "MULTIPLY", density, GAS["vapour_glow"] / GAS["vapour_density"]),
                 maths(nt, "POWER", t, 2.0))
    nt.links.new(glow, pv.inputs["Emission Strength"])
    nt.links.new(pv.outputs[0], out.inputs["Volume"])
    return mat


# ---- debris: molten fragments ----------------------------------------------------------------
def debris_material():
    """Same amber temperature palette as the surface (the debris is surface material that
    broke off), dimmer, with a fine grainy speckle."""
    mat, nt = new_material("Impact_debris")
    bsdf = nt.nodes["Principled BSDF"]
    logT = maths(nt, "LOGARITHM", attr(nt, "T_K").outputs["Fac"], 10.0)
    t, col = palette(nt, logT)
    nt.links.new(col, bsdf.inputs["Base Color"])
    nt.links.new(col, bsdf.inputs["Emission Color"])
    bsdf.inputs["Roughness"].default_value = 0.5
    bsdf.inputs["Specular IOR Level"].default_value = SURFACE["specular"]
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = DEBRIS["speckle_scale"]
    noise.inputs["Detail"].default_value = 8
    speckle = maths(nt, "ADD", maths(nt, "MULTIPLY", maths(nt, "POWER", noise.outputs["Fac"], 3.0), 4.0), 0.15)
    glow = maths(nt, "MULTIPLY", maths(nt, "POWER", t, 2.0), DEBRIS["glow"])
    nt.links.new(maths(nt, "MULTIPLY", glow, speckle), bsdf.inputs["Emission Strength"])
    return mat


# ---- load the export ---------------------------------------------------------------------------
manifest = read_sequence_manifest(OUTPUT, required=True)
frames = [r for r in manifest["frames"]
          if r["frame"] >= FRAME_START and (FRAME_END is None or r["frame"] <= FRAME_END)]
if not frames:
    raise SystemExit(f"No exported frames in {OUTPUT} (run Planet_Impact_Backend.py first)")

# gas: one volume object playing Impact_gas_NNNN.vdb as a sequence
setup_volume_animation(OUTPUT, material=gas_material(), start_frame=FRAME_START, end_frame=FRAME_END)

# surface + debris: per-frame meshes (scene frame N shows export frame N)
surfaces, debris = [], []
last = None
for f in range(0, frames[-1]["frame"] + 1):
    rec = next((r for r in frames if r["frame"] == f), None)
    if rec is not None:
        h5 = next(p for p in rec["files"] if p.endswith(".h5"))
        last = load(os.path.join(OUTPUT, h5))
    if last is None:                         # before FRAME_START: placeholders, never rendered
        last = load(os.path.join(OUTPUT, next(p for p in frames[0]["files"] if p.endswith(".h5"))))
    surfaces.append(last["Impact_surface"][0])
    debris.append(last["Impact_debris"][0])
setup_mesh_animation(surfaces, "Impact_surface", scale=1.0, material=surface_material())
deb_obj = setup_mesh_animation(debris, "Impact_debris", scale=1.0)
particle_fragments(deb_obj, material=debris_material(), radius_attr="kernel", velocity_attr="vel",
                   id_attr="pid", melt_attr="fluidity", transfer=("T_K",),
                   **{k: DEBRIS[k] for k in ("radius_scale", "size_spread", "max_pieces", "trail_time", "trail_samples",
                                             "solid_stretch", "curl", "wiggle", "voxel_size")})
bpy.context.scene.frame_start = FRAME_START
bpy.context.scene.frame_end = frames[-1]["frame"]

# ---- light, camera, render --------------------------------------------------------------
sun = bpy.data.lights.new("Key", "SUN")
sun.energy, sun.color, sun.angle = 2.0, (1.0, 0.75, 0.5), 0.1
sun_obj = bpy.data.objects.new("Key", sun)
bpy.context.scene.collection.objects.link(sun_obj)
sun_obj.rotation_euler = (math.radians(40), 0, math.radians(-40))

target = Vector(CAMERA["target"])
el, az = math.radians(CAMERA["elev"]), math.radians(CAMERA["az"])
eye = target + CAMERA["dist"] * Vector((math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)))
scene.set_camera(location=tuple(eye), look_at=tuple(target))
cam = bpy.context.scene.camera
cam.data.lens, cam.data.clip_end = CAMERA["lens"], 1e4

scene.set_world_background(color=(0.0, 0.0, 0.0, 1.0), strength=0.0)
sc = bpy.context.scene
sc.render.engine = "CYCLES"
sc.cycles.device = "GPU"                 # falls back to CPU if no GPU is enabled in preferences
sc.cycles.samples = int(os.environ.get("SAMPLES", "64"))
sc.cycles.use_denoising = True
sc.cycles.max_bounces = 4
set_volume_steps(sc, step_rate=1.0)    # also switches on Biased ray marching in Blender 5
sc.view_settings.view_transform = "AgX"
sc.view_settings.look = "AgX - Punchy"
sc.render.resolution_x, sc.render.resolution_y = 1920, 1080
sc.render.resolution_percentage = int(os.environ.get("RES_PERCENT", "50"))
sc.frame_set(FRAME_START)
print(f"Planet Impact scene ready: frames {FRAME_START}..{sc.frame_end}")
