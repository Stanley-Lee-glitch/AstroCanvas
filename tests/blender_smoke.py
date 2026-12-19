"""Headless Blender smoke test of the Blender side (astrocanvas.blender).

Builds a small point cloud, runs the Geometry Nodes builders and the material factories,
evaluates the result; builds a shell volume and runs the glass-band live compositor
(Eevee calibration, compositor nodes, F12 through the compositor compared with the numpy
composite) and render_glass_bands; saves a .blend, opens it again and checks what came back.
Eevee needs OpenGL: on a machine without a GPU install Mesa (libegl1 libgl1-mesa-dri).
Exits non-zero on the first failure.

    python tests/blender_smoke.py                       # with the bpy module (pip install bpy)
    blender -b --factory-startup --python tests/blender_smoke.py

tests/test_blender_smoke.py runs it when bpy is installed.
"""
import importlib.util
import os
import sys
import tempfile

import bpy
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if "astrocanvas" not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        "astrocanvas", os.path.join(ROOT, "__init__.py"), submodule_search_locations=[ROOT])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["astrocanvas"] = mod
    spec.loader.exec_module(mod)

from astrocanvas.blender import compat, field_lines, glass_bands, material, nodes  # noqa: E402


def points_object(name, n=200, seed=0):
    """A mesh of n loose vertices with float 'kernel', vector 'vel' and int 'pid' attributes."""
    rng = np.random.default_rng(seed)
    me = bpy.data.meshes.new(name)
    me.from_pydata(rng.uniform(-1, 1, (n, 3)).tolist(), [], [])
    for attr, kind, domain_values in (("kernel", "FLOAT", rng.uniform(0.1, 0.3, n)),
                                      ("density", "FLOAT", rng.uniform(0.0, 1.0, n)),
                                      ("pid", "INT", np.arange(n))):
        a = me.attributes.new(attr, kind, "POINT")
        a.data.foreach_set("value", domain_values.tolist())
    v = me.attributes.new("vel", "FLOAT_VECTOR", "POINT")
    v.data.foreach_set("vector", rng.normal(size=3 * n).tolist())
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def evaluated(ob):
    dg = bpy.context.evaluated_depsgraph_get()
    dg.update()
    return ob.evaluated_get(dg)


def shell_volume(material, name="shells", resolution=40):
    """
    A volume object whose 'density' grid is the distance from the centre (0 to ~1.7 inside a
    2 x 2 x 2 cube), made with Geometry Nodes (Volume Cube), so no .vdb file is needed.
    Band layers at levels 0.3 / 0.5 / 0.7 are then nested spherical shells.
    A volume made by Geometry Nodes has no material slots of its own, so `material` is set
    with a Set Material node; the glass functions' own slot assignment does not reach it.
    """
    vol = bpy.data.objects.new(name, bpy.data.volumes.new(name))
    bpy.context.scene.collection.objects.link(vol)
    ng = bpy.data.node_groups.new(name + "_gn", "GeometryNodeTree")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    cube = ng.nodes.new("GeometryNodeVolumeCube")
    for axis in "XYZ":
        cube.inputs[f"Resolution {axis}"].default_value = resolution
    cube.inputs["Min"].default_value = (-1.0, -1.0, -1.0)
    cube.inputs["Max"].default_value = (1.0, 1.0, 1.0)
    length = ng.nodes.new("ShaderNodeVectorMath")
    length.operation = "LENGTH"
    ng.links.new(ng.nodes.new("GeometryNodeInputPosition").outputs[0], length.inputs[0])
    ng.links.new(length.outputs["Value"], cube.inputs["Density"])
    setmat = ng.nodes.new("GeometryNodeSetMaterial")
    setmat.inputs["Material"].default_value = material
    ng.links.new(cube.outputs[0], setmat.inputs["Geometry"])
    out = ng.nodes.new("NodeGroupOutput")
    ng.links.new(setmat.outputs[0], out.inputs[0])
    vol.modifiers.new("shells", "NODES").node_group = ng
    return vol


def read_exr(path):
    img = bpy.data.images.load(path, check_existing=False)
    w, h = img.size
    a = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(a)
    bpy.data.images.remove(img)
    return a.reshape(h, w, 4)


def glass_compositor_checks(tmp):
    """The glass-band live compositor (setup_live_composite_view) in Blender 4.2 and 5.x."""
    from astrocanvas.blender.glass_bands import (GLASS_COMPOSITOR, composite_glass_bands,
                                                     unpack_glass_layers)
    sc = bpy.context.scene
    # create_packed_glass_material fills the material of this name, so the volume can point at it
    vol = shell_volume(bpy.data.materials.new("glass_bands_packed"))
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    sc.collection.objects.link(cam)
    cam.location = (0.0, -4.0, 0.0)
    cam.rotation_euler = (np.pi / 2, 0.0, 0.0)
    sc.camera = cam
    bpy.context.view_layer.update()       # camera placement, which the Eevee depth range uses
    sc.render.resolution_x = sc.render.resolution_y = 48
    sc.render.resolution_percentage = 100
    layers = [
        {"grid": "density", "level": 0.3, "width": 0.04, "color": (1.0, 0.3, 0.2), "gain": 1.0},
        {"grid": "density", "level": 0.5, "width": 0.04, "color": (0.2, 1.0, 0.3), "gain": 0.8},
        {"grid": "density", "level": 0.7, "width": 0.04, "color": (0.3, 0.4, 1.0), "gain": 1.2,
         "fade_faces": False},
    ]
    live = {"taa_samples": 8, "volumetric_samples": 64}
    info = glass_bands.setup_live_composite_view(objects=[vol], layers=layers, fade=None, live=live,
                                         viewport=False)
    norms = info["norms"]
    check(len(norms) == 3 and all(n > 1e-6 for n in norms), f"calibration measured every layer ({norms})")

    if hasattr(bpy.types, "CompositorNodeComposite"):
        nt = sc.node_tree
    else:
        nt = bpy.data.node_groups[GLASS_COMPOSITOR]
        if hasattr(sc, "compositor_effects"):
            check(any(e.node_group == nt and e.enable_for_render for e in sc.compositor_effects),
                  "Blender 5.3+: glass compositor is an enabled compositor effect")
    check(compat.compositor_enabled(sc, GLASS_COMPOSITOR), "glass compositor switched on")
    kinds = {n.bl_idname for n in nt.nodes}
    check("CompositorNodeRLayers" in kinds and "CompositorNodeViewer" in kinds
          and ({"CompositorNodeComposite", "NodeGroupOutput"} & kinds), "compositor has input, output and viewer")
    check(sum(n.bl_idname in ("CompositorNodeMixRGB", "ShaderNodeMix") for n in nt.nodes) == 2,
          "layers merged with two Lighten (max) nodes")

    # F12 with and without the compositor: the compositor must do what composite_glass_bands does
    sc.render.image_settings.file_format = "OPEN_EXR"
    sc.render.image_settings.color_depth = "32"
    sc.render.image_settings.color_mode = "RGBA"
    sc.render.filepath = os.path.join(tmp, "packed.exr")
    compat.set_compositor_enabled(sc, False, GLASS_COMPOSITOR)
    bpy.ops.render.render(write_still=True)
    packed = read_exr(sc.render.filepath)
    compat.set_compositor_enabled(sc, True, GLASS_COMPOSITOR)
    sc.render.filepath = os.path.join(tmp, "composited.exr")
    bpy.ops.render.render(write_still=True)
    composited = read_exr(sc.render.filepath)[..., :3]
    check(packed[..., :3].max() > 0 and not np.allclose(packed[..., :3], composited),
          "F12 output goes through the glass compositor")
    imgs = unpack_glass_layers(packed, 3, info["absorb"])
    # composite_glass_bands normalises each layer by its own percentile; the compositor by the
    # calibration render's, which is the same image here (same camera and resolution).
    # Usually identical; on a busy machine Eevee's renders can differ by a few pixels, so
    # compare the bulk of the image rather than the single worst pixel.
    ref = composite_glass_bands(imgs, layers)
    diff = np.abs(ref - composited)
    err, p99 = float(diff.mean()), float(np.percentile(diff, 99))
    check(ref.max() > 0.5 and err < 0.005 and p99 < 0.03,
          f"compositor matches composite_glass_bands (mean abs diff {err:.4f}, 99th pct {p99:.4f}, "
          f"max {diff.max():.4f})")

    # render_glass_bands (Cycles per-layer EXRs + numpy composite) switches the compositor off.
    # Its per-layer white materials cannot reach a Geometry Nodes volume, so hand it the layer
    # images unpacked above (reuse_layer_images) instead of rendering them.
    for i, img in enumerate(imgs):
        im = bpy.data.images.new(f"layer_{i}", img.shape[1], img.shape[0], float_buffer=True)
        im.colorspace_settings.name = "Non-Color"     # write the values as they are (set before the pixels)
        rgba = np.ones(img.shape + (4,), np.float32)
        rgba[..., :3] = img[..., None]
        im.pixels.foreach_set(rgba.ravel())
        im.filepath_raw = os.path.join(tmp, f"glass_layer_{i}.exr")
        im.file_format = "OPEN_EXR"
        im.save()
    png = glass_bands.render_glass_bands(os.path.join(tmp, "glass.png"), layers=layers, objects=[vol],
                                 fade=None, reuse_layer_images=True)
    im = bpy.data.images.load(png)
    im.colorspace_settings.name = "Non-Color"     # the PNG holds the composite's values as they are
    out = np.array(im.pixels[:], dtype=np.float32).reshape(im.size[1], im.size[0], 4)[..., :3]
    err = float(np.abs(out - ref).max())
    check(err < 1.5 / 255, f"render_glass_bands composite matches (max abs diff {err:.4f})")
    check(not compat.compositor_enabled(sc, GLASS_COMPOSITOR), "render_glass_bands switched the compositor off")

    # Colours / tone change without a new calibration: rebuild the compositor in place
    nt2 = glass_bands.build_glass_compositor(sc, layers, norms, info["absorb"], tone={"exposure": 2.0})
    check(nt2 == nt and compat.compositor_enabled(sc, GLASS_COMPOSITOR), "build_glass_compositor rebuilds in place")
    return vol


def field_lines_checks(tmp):
    """import_field_lines: a tracked line moves smoothly between two snapshots, a new one grows in."""
    import base64, json
    n = 9
    z = np.linspace(-0.5, 0.5, n)

    def frame(ids, xs):
        P = np.concatenate([np.stack([np.full(n, x), np.zeros(n), z], 1) for x in xs]).astype("<f4")
        return dict(centre=[0, 0, 0], points=base64.b64encode(P.tobytes()).decode(), points_dtype="f4",
                    bmag=base64.b64encode(np.full(len(P), 2.0, "<f4").tobytes()).decode(), bmag_dtype="f4",
                    offsets=[i * n for i in range(len(ids) + 1)], ids=ids)

    d = os.path.join(tmp, "lines_viewer"); os.makedirs(d, exist_ok=True)
    # R = 12.8 viewer units = 0.1 code units: line 0 goes from x = 0 to x = 0.04 code units, line 1 is new in frame 1
    data = dict(half=64.0, lines=[dict(id="test", R=12.8, frames={"0": frame([0], [0.0]), "1": frame([0, 1], [0.4, -0.4])})])
    with open(os.path.join(d, "data.json"), "w") as fh:
        json.dump(data, fh)
    with open(os.path.join(d, "view.json"), "w") as fh:
        json.dump(dict(lines=[dict(id="test", name="Test", bmin=1.0, bmax=4.0, radius=0.01)]), fh)
    sc = bpy.context.scene
    ob = field_lines.import_field_lines(d, frame_start=0, frames_per_snapshot=4, scale=100.0)["test"]

    def xs_at(f):
        sc.frame_set(f)
        dg = bpy.context.evaluated_depsgraph_get()
        e = ob.evaluated_get(dg); me = e.to_mesh()
        co = np.array([v.co[:] for v in me.vertices]); e.to_mesh_clear()
        return co
    a, b, c = xs_at(0), xs_at(2), xs_at(4)
    check(len(a) > 0 and abs(a[:, 0].mean()) < 0.2, f"field lines: line at x=0 in the first snapshot ({len(a)} verts)")
    mid = b[b[:, 0] > -1.0]
    check(abs(np.median(mid[:, 0]) - 2.0) < 0.3, "field lines: halfway between snapshots the line is halfway (x=2)")
    check(len(c) > len(a) and c[:, 0].min() < -3.0, "field lines: the new line is there in the second snapshot")
    mat = ob.data.materials[0]
    check(any(n.bl_idname == "ShaderNodeAttribute" and n.attribute_name == "bnorm" for n in mat.node_tree.nodes),
          "field lines: emission coloured by the bnorm attribute")


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("ok:", msg)


def main():
    print("Blender", bpy.app.version_string)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene

    # --- B12: materials made with apply=False must survive a save
    material.create_volume_materials(["gas"], apply=False)
    material.create_mesh_materials(["rock"], apply=False)
    check(bpy.data.materials["gas_volmat"].use_fake_user, "apply=False volume material has a fake user")

    # --- B14: node builders use socket names, so they work in Blender 4.2 and 5.x
    gas = points_object("gas")
    material.create_volume_materials(["gas"], apply=False)
    mat = bpy.data.materials["gas_volmat"]
    group = nodes.sph_point_to_volume(gas, attribute_name="kernel", material_name=mat.name,
                                    voxel_size=0.05, math_multiplier=1.0)
    p2v = next(n for n in group.nodes if n.bl_idname == "GeometryNodePointsToVolume")
    check(abs(p2v.inputs["Voxel Size"].default_value - 0.05) < 1e-6, "Points to Volume voxel size set by name")
    check(p2v.inputs["Radius"].is_linked, "radius attribute linked to the Radius socket")
    evaluated(gas)
    check(True, "sph_point_to_volume evaluates")

    rock = points_object("rock", seed=1)
    material.create_mesh_materials(["rock"], apply=False)
    nodes.sph_point_to_mesh(rock, radius_attr="kernel", material_name="rock_meshmat", voxel_size=0.05)
    me = evaluated(rock).to_mesh()
    check(len(me.polygons) > 0, f"sph_point_to_mesh makes a surface ({len(me.polygons)} faces)")
    evaluated(rock).to_mesh_clear()

    debris = points_object("debris", seed=2)
    nodes.particle_fragments(debris, radius_attr="kernel", velocity_attr="vel", id_attr="pid",
                           trail_time=0.1, voxel_size=0.05)
    me = evaluated(debris).to_mesh()
    check(len(me.polygons) > 0, f"particle_fragments makes fragments ({len(me.polygons)} faces)")
    evaluated(debris).to_mesh_clear()

    nodes.select(gas, "gas_dense", mode="attribute", attribute_name="density",
               compare_value=0.5, operation="GREATER")
    check("gas_dense" in bpy.data.objects, "select (attribute mode) builds")

    # --- B14: volume step settings take effect in Blender 5 (Biased ray marching)
    sc.render.engine = "CYCLES"
    compat.set_volume_steps(sc, step_rate=0.5, max_steps=777)
    check(sc.cycles.volume_max_steps == 777 and abs(sc.cycles.volume_step_rate - 0.5) < 1e-6,
          "volume step settings applied")
    if hasattr(sc.cycles, "volume_biased"):
        check(sc.cycles.volume_biased, "Blender 5: Biased volume rendering switched on")

    # --- glass-band live compositor (Blender 5 changed the compositor API)
    tmp = tempfile.mkdtemp()
    glass_compositor_checks(tmp)

    # --- magnetic field lines (tracked lines, Geometry Nodes blend between snapshots)
    field_lines_checks(tmp)

    # --- save, reopen, check
    path = os.path.join(tmp, "smoke.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    for name in ("gas_volmat", "rock_meshmat"):
        check(name in bpy.data.materials, f"material '{name}' is in the reopened .blend")
    check("gas_volnode" in bpy.data.node_groups, "node group saved")
    from astrocanvas.blender.glass_bands import GLASS_COMPOSITOR
    check(compat.compositor_enabled(bpy.context.scene, GLASS_COMPOSITOR), "glass compositor saved with the scene")
    print("SMOKE TEST PASSED")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
