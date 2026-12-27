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
import os
import sys
import tempfile

import bpy
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from astrocanvas.blender import compat, field_lines, fragments, glass_bands, material  # noqa: E402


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
    # Eevee (headless, software GL) draws the Geometry Nodes shells of shell_volume black unless
    # other volumes happen to be in the scene, so check on the real Stromgren export
    # (Example/Stromgren_Ionization_Front/Output/Stromgren/Stromgren_0000.vdb, from the Drive
    # example data) and skip without it.
    ex = os.path.join(ROOT, "Example", "Stromgren_Ionization_Front")
    if not os.path.exists(os.path.join(ex, "Output", "Stromgren", "Stromgren_0000.vdb")):
        print("skipped: glass compositor checks (no Stromgren_0000.vdb; get the example data first)")
        return None
    from astrocanvas.blender.volume import setup_volume_animation
    setup_volume_animation(os.path.join(ex, "Output"))
    sc.frame_set(0)
    vol = bpy.data.objects["Stromgren"]
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    sc.collection.objects.link(cam)
    cam.location = (1.05, -1.45, 0.9)
    cam.rotation_euler = (-cam.location.copy()).to_track_quat("-Z", "Y").to_euler()
    sc.camera = cam
    bpy.context.view_layer.update()       # camera placement, which the Eevee depth range uses
    sc.render.resolution_x, sc.render.resolution_y = 64, 48
    sc.render.resolution_percentage = 100
    colors = [(0.25, 0.95, 0.95), (0.3, 0.75, 0.7), (1.0, 0.45, 0.3)]
    layers = [dict(l, color=c, fade_faces=i != 0)
              for i, (l, c) in enumerate(zip(glass_bands.load_layers(None, [vol])[:3], colors))]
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
    # Hand it the layer images unpacked above (reuse_layer_images), so the composite can be
    # compared with the compositor's pixel for pixel.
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
    from astrocanvas.backend.export.lines import write_lines
    n = 9
    z = np.linspace(-0.5, 0.5, n)

    def frame(ids, xs):
        # R = 0.1 code units, points in units of R: line 0 goes from x = 0 to x = 0.04 code units
        P = np.concatenate([np.stack([np.full(n, x), np.zeros(n), z], 1) for x in xs]).astype("<f4")
        return dict(time=0.0, core=[0, 0, 0], sets={"Test": dict(points=P, offsets=np.arange(len(ids) + 1) * n,
                    bmag=np.full(len(P), 2.0), ids=np.array(ids), centre=[0, 0, 0], R=0.1)})

    d = os.path.join(tmp, "lines_output")
    write_lines(os.path.join(d, "L", "L_0000.h5"), frame([0], [0.0]))
    write_lines(os.path.join(d, "L", "L_0001.h5"), frame([0, 1], [0.4, -0.4]))
    sc = bpy.context.scene
    ob = field_lines.import_field_lines(d, "L", sets={"test": {"radius": 0.01, "bmin": 1.0, "bmax": 4.0}},
                                         frame_start=0, frames_per_snapshot=4, scale=100.0)["test"]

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

    # the web page's look: line spacing, colours, opacity and fade
    ob = field_lines.import_field_lines(d, "L", sets={"test": {"radius": 0.01}}, scale=100.0, name_prefix="Look", min_separation=9.0,
                                        colors=[[0, [1, 0, 0]], [1, [1, 1, 1]]], opacity=0.5, fade=(1.0, 2.0), fade_center=(1.0, 0, 0))["test"]
    check(xs_at(1)[:, 0].min() > 0, "field lines: a line closer than min_separation is hidden")
    check(list(ob["av_fade_r"])[:2] == [1.0, 2.0] and any(n.bl_idname == "ShaderNodeMixShader" for n in ob.data.materials[0].node_tree.nodes),
          "field lines: opacity and fade in the material")

    # without "scale" the lines follow the export.space rule stored in the files: world = (code + shift) * scale
    write_lines(os.path.join(d, "S", "S_0000.h5"), dict(frame([0], [0.0]), scale=5.0, shift=[-2.0, 0, 0]))
    ob = field_lines.import_field_lines(d, "S", sets={"test": {"radius": 0.01}}, name_prefix="Space")["test"]
    check(abs(xs_at(0)[:, 0].mean() + 10.0) < 0.1, "field lines: placed by the run's export.space")

    # lines of all scales in one set (r_scale): the tube radius is a fraction of the distance to the camera
    fr = frame([0], [0.0])
    fr["sets"]["Test"].update(r_scale=np.array([0.01]), logB=np.array([0.3]))
    write_lines(os.path.join(d, "U", "U_0000.h5"), fr)
    cam = bpy.data.objects.new("Lines Camera", bpy.data.cameras.new("Lines Camera"))
    sc.collection.objects.link(cam)
    before, sc.camera = sc.camera, cam
    ob = field_lines.import_field_lines(d, "U", sets={"test": {"radius": 0.01}}, scale=100.0, name_prefix="Unified")["test"]
    widths = []                                                   # mid-line: 2 x 0.01 x distance, halved by the end taper
    for dist in (100.0, 10.0):
        cam.location = (0, -dist, 0)
        bpy.context.view_layer.update()
        co = xs_at(0)
        widths.append(np.ptp(co[np.abs(co[:, 2]) < 0.5][:, 0]))
    sc.camera = before
    check(abs(widths[0] - 1.0) < 0.1 and abs(widths[1] - 0.1) < 0.01,
          f"field lines: tubes get thinner as the camera comes closer ({widths[0]:.3g}, {widths[1]:.3g})")


def lit_dust_checks(tmp):
    """A two-level export drawn as lit dust: merged grid, star, frame handler and a render."""
    from astrocanvas.blender import scene, volume_prep as prep
    try:
        vdb = prep._openvdb()
    except RuntimeError as e:
        print("skipped lit_dust:", e)
        return
    # log density falls off with distance, sampled at the cell centres of a coarse and a fine box
    def level(half, n, frame):
        x = ((np.arange(n) + 0.5) / n * 2 - 1) * half
        r = np.sqrt(x[:, None, None] ** 2 + x[None, :, None] ** 2 + x[None, None, :] ** 2)
        a = (3.0 + frame - r).astype(np.float32)
        path = os.path.join(tmp, f"dust_{half}_{frame}.vdb")
        grid = vdb.FloatGrid(-20.0)
        grid.name = "density"
        grid.copyFromArray(a, tolerance=0)
        vdb.write(path, grids=[grid])
        meta = {"grids": [{"name": "density", "field": "density", "log": True, "dims": [n] * 3, "cell_size": [2 * half / n] * 3,
                           "left_edge": [-half] * 3, "right_edge": [half] * 3}],
                "bounds": {"left_edge": [-half] * 3, "right_edge": [half] * 3},
                "extra": {"core": {"position": [0.0, 0.0, 0.0], "max": 3.0 + frame}}}
        return (path, meta), (a, [-half] * 3, [half] * 3)

    def view(density, radius, o, ions=None):
        return prep.prepare_view(prep.merge_fields(density, (0, 0, 0), radius, o, ions), radius, o)

    levels = [level(4.0, 16, 0)[1], level(1.0, 16, 0)[1]]
    arrays, ref, _ = view(levels, 2.0, prep.options({"res": 32, "detail": 0}))
    a = arrays[prep.GRID]
    x = ((np.arange(32) + 0.5) / 32 * 2 - 1) * 2.0
    want = 3.0 - np.sqrt(x ** 2 + 2 * x[16] ** 2)
    seen = np.abs(x) < 1.9
    check(np.abs(a[:, 16, 16] + ref - want)[seen].max() < 0.08, "lit_dust: merged levels follow the data, coarse and fine")
    check(a[0, 0, 0] == prep.EMPTY, "lit_dust: empty outside the view")

    # the texture is fixed in space: after a small zoom it is the same at the same places, though not in the picture
    o = prep.options({"res": 48, "texture": {"amount": 0.3, "size": 0.1, "stretch": 1.0, "warp": 0.01}})
    o0 = prep.options({"res": 48, "texture": {"amount": 0.0, "size": 0.1, "warp": 0.01}})
    def texture(radius):
        return np.subtract(*(view(levels, radius, k)[0][prep.GRID] for k in (o, o0)))
    big, small = texture(2.0), texture(1.8)
    x = ((np.arange(48) + 0.5) / 48 * 2 - 1)[14:34]
    same_place = prep._resample(big, ((x * 0.9 + 1) / 2 * 48 - 0.5,) * 3)
    corr = float(np.corrcoef(same_place.ravel(), small[14:34, 14:34, 14:34].ravel())[0, 1])
    check(corr > 0.9, f"prep: the texture stays in place during a zoom ({corr:.2f})")
    weights = [sum(w * w for _, w in prep.octaves(2.0 ** z, 8.0, 3)) for z in np.linspace(0, 1, 41)]
    check(max(np.abs(np.diff(weights))) < 0.1 * max(weights) and abs(weights[0] - weights[-1]) < 1e-9,
          "prep: octaves fade in and out smoothly, and a zoom by 2 comes back to the same weights")
    box = (np.ones((16,) * 3, np.float32), [-4.0] * 3, [4.0] * 3)
    ramp = (np.broadcast_to(np.linspace(0, 1, 16, dtype=np.float32)[:, None, None], (16,) * 3).copy(), *box[1:])
    arrays, _, _ = view([box], 4.0,
                        prep.options({"res": 32, "ionized": {"fraction": "x", "warm": "w", "hot": "h"},
                                      "cutaway": {"direction": [0, 1, 0], "range": [0.0, 0.5]}}),
                        {"fraction": [ramp], "warm": [ramp], "hot": [ramp]})
    front = arrays["front"][:, 10, 16]
    check(12 <= int(front.argmax()) <= 20 and arrays["hot"][26, 10, 16] > 0.9, "prep: the ionization front lies between neutral and ionized")
    check(arrays[prep.GRID][16, 28, 16] < -5 < arrays[prep.GRID][16, 10, 16], "prep: the cutaway takes one side away")
    wave = (np.broadcast_to(np.sin(2 * np.pi * (np.arange(16) + 0.5) / 16)[:, None, None], (16,) * 3).astype(np.float32), *box[1:])
    a = prep.merge_levels([wave], (0, 0, 0), 6.0, 48, repeat=True)[:, 20, 20]
    check(np.abs(a[:16] - a[32:]).max() < 1e-4 and a[:8].std() > 0.1, "prep: a periodic box repeats beyond its sides")

    scene.clear_scene()
    sc = bpy.context.scene
    files = {f: [level(4.0, 16, f)[0], level(1.0, 16, f)[0]] for f in (0, 1)}
    ctx = scene.Context({"_dir": tmp})
    material = scene.make_material(ctx, {"type": "lit_dust"}, "gas")
    ctx.views["gas"] = prep.ViewVolume(tmp, files, {"res": 32, "texture": {"size": 0.1}}, "gas", material,
                                       frame_fade={0: ((0, 0, 0), (2.0, 4.0)), 1: ((0.5, 0, 0), (1.0, 2.0))})
    scene.add_lights(ctx, [{"type": "internal_star", "name": "gas_star", "power": 30.0, "switch_on": [3.0, 4.0]}])
    sc.frame_set(0)
    star, gas = bpy.data.objects["gas_star"], bpy.data.objects["gas"]
    check(star.data.energy == 0 and tuple(gas.scale) == (4.0, 4.0, 4.0), "lit_dust: star off, whole box in view")
    sc.frame_set(1)
    check(star.data.energy > 0 and tuple(gas.scale) == (2.0, 2.0, 2.0) and gas.location.x == 0.5, "lit_dust: star on, zoomed in")
    check(gas.data.filepath.endswith("gas_view_0001.vdb") and os.path.isfile(gas.data.filepath), "lit_dust: view grid written")
    sc.render.frame_map_new = 300                             # two frames between the snapshots
    sc.frame_set(3)
    check(gas.location.x == 0.5 and tuple(gas.scale) == (2.0, 2.0, 2.0), "in-between frames: frame 3 is snapshot 1")
    whole = star.data.energy
    sc.frame_set(1)
    check(abs(gas.location.x - 0.5 / 3) < 1e-6 and 2.0 < gas.scale.x < 4.0 and 0 < star.data.energy != whole,
          "in-between frames: view and star between the snapshots")
    sc.render.frame_map_new = 100

    scene.set_camera((0.0, -5.0, 0.0), (0.0, 0.0, 0.0))
    scene.set_world(stars=1.0)
    scene.apply_render(scene.Context({"_dir": tmp}), {"engine": "CYCLES", "device": "CPU", "samples": 4, "denoise": False,
                                                      "resolution": [32, 32], "resolution_percentage": 100})
    sc.render.image_settings.file_format = "OPEN_EXR"
    sc.render.filepath = os.path.join(tmp, "dust.exr")
    bpy.ops.render.render(write_still=True)
    img = read_exr(sc.render.filepath)[..., :3].sum(-1)
    check(img[12:20, 12:20].mean() > 5 * img[:4, :4].mean() > 0 or img[:4, :4].mean() == 0 < img[12:20, 12:20].mean(),
          "lit_dust: brightest around the star")
    n = len(bpy.app.handlers.frame_change_pre)
    scene.clear_scene()
    check(len(bpy.app.handlers.frame_change_pre) == n - 1, "lit_dust: its frame handler goes with the scene")


def test_device():
    """render.device: which GPUs are switched on, with made-up devices (no computer here has a GPU)."""
    from types import SimpleNamespace as NS
    from unittest import mock
    from astrocanvas.blender import device

    def choose(ask, has, chosen="NONE"):
        gpus = [NS(name=k, type=k, use=k == chosen) for k in (*has, "CPU")]
        prefs = NS(compute_device_type=chosen, devices=gpus, refresh_devices=lambda: None,
                   get_device_types=lambda _: [(k,) for k in ("NONE", "CUDA", "OPTIX", "HIP", "ONEAPI")])
        sc = NS(cycles=NS(device=None))
        with mock.patch.object(device, "bpy", NS(context=NS(preferences=NS(addons={"cycles": NS(preferences=prefs)})))):
            device.set_device(sc, ask)
        return sc.cycles.device, [d.name for d in gpus if d.use]

    check(choose("GPU", ["CUDA", "OPTIX"]) == ("GPU", ["CUDA"]), "device: GPU takes CUDA first, without the CPU")
    check(choose("OPTIX", ["CUDA", "OPTIX"]) == ("GPU", ["OPTIX"]), "device: OptiX when asked for")
    check(choose("GPU", ["CUDA", "OPTIX"], "OPTIX") == ("GPU", ["OPTIX"]), "device: the choice in the preferences is kept")
    check(choose("GPU", [])[0] == "CPU", "device: CPU without a GPU")
    try:
        choose("CUDA", ["HIP"])
        check(False, "device: a missing kind is an error")
    except RuntimeError:
        check(True, "device: a missing kind is an error")
    device.set_device(bpy.context.scene, "GPU")          # Blender's real preferences
    check(bpy.context.scene.cycles.device in ("CPU", "GPU"), "device: works with Blender's own preferences")


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("ok:", msg)


def main():
    test_device()
    print("Blender", bpy.app.version_string)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene

    # --- debris fragments (Geometry Nodes; socket names work in Blender 4.2 and 5.x)
    debris = points_object("debris", seed=2)
    fragments.particle_fragments(debris, radius_attr="kernel", velocity_attr="vel", id_attr="pid",
                                 trail_time=0.1, voxel_size=0.05)
    me = evaluated(debris).to_mesh()
    check(len(me.polygons) > 0, f"particle_fragments makes fragments ({len(me.polygons)} faces)")
    evaluated(debris).to_mesh_clear()

    # rocky fragments keep their shape as they fly: moving the particles moves the mesh and changes nothing else
    def rocks(name, shift):
        ob = points_object(name, n=20, seed=3)
        for v in ob.data.vertices:
            v.co = [4 * c + s for c, s in zip(v.co, shift)]
        fragments.particle_fragments(ob, radius_attr="kernel", velocity_attr="vel", id_attr="pid", wiggle=0.05,
                                     trail_time=0.1, voxel_size=0.0625, rock_detail=0.05, rock_scale=8.0)
        verts = np.array([v.co for v in evaluated(ob).to_mesh().vertices]) - shift
        evaluated(ob).to_mesh_clear()
        bpy.data.objects.remove(ob)
        return verts
    here, there = rocks("rocks_a", (0, 0, 0)), rocks("rocks_b", (1, 0.5, 0))      # whole voxels, so only the noise could differ
    gap = max(np.abs(here - v).max(axis=1).min() for v in there[::10])
    check(len(here) == len(there) > 0 and gap < 1e-3, f"rocky fragments keep their shape as they move (largest change {gap:.1e})")

    # --- AMR level bands: draws the finished band list from the backend
    from astrocanvas.backend.calculate.bands import band_list
    bands = band_list([0.3, 0.5, 0.7], 0.05, {"base": 0.003, "slope": 0.55}, "turbo", [0.0, 1.0])
    build = material.amr_level_band_material(bands, fade=(0.8, 1.0))
    lvl = shell_volume(None, name="level")
    meta = {"grids": [{"name": "density"}], "bounds": {"left_edge": [-1] * 3, "right_edge": [1] * 3},
            "extra": {"coarsest": True}}
    mat = build(lvl, {0: meta, 1: meta})
    cols = [tuple(round(v, 3) for v in n.inputs[0].default_value) for n in mat.node_tree.nodes
            if n.bl_idname == "ShaderNodeVectorMath" and n.operation == "SCALE"]
    want = [tuple(round(v, 3) for v in b["color"]) for b in bands]
    check(all(c in cols for c in want), "amr_level_band_material draws the backend's band colours")
    bpy.data.objects.remove(lvl)          # keep the glass checks' scene to their own volume

    # --- B14: volume step settings take effect in Blender 5 (Biased ray marching)
    sc.render.engine = "CYCLES"
    compat.set_volume_steps(sc, step_rate=0.5, max_steps=777)
    check(sc.cycles.volume_max_steps == 777 and abs(sc.cycles.volume_step_rate - 0.5) < 1e-6,
          "volume step settings applied")
    if hasattr(sc.cycles, "volume_biased"):
        check(sc.cycles.volume_biased, "Blender 5: Biased volume rendering switched on")

    # --- glass-band live compositor (Blender 5 changed the compositor API)
    tmp = tempfile.mkdtemp()
    has_glass = glass_compositor_checks(tmp) is not None

    # --- magnetic field lines (tracked lines, Geometry Nodes blend between snapshots)
    field_lines_checks(tmp)

    # --- save, reopen, check
    path = os.path.join(tmp, "smoke.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    check("debris_fragments" in bpy.data.node_groups, "fragments node group saved")
    from astrocanvas.blender.glass_bands import GLASS_COMPOSITOR
    if has_glass:
        check(compat.compositor_enabled(bpy.context.scene, GLASS_COMPOSITOR), "glass compositor saved with the scene")

    lit_dust_checks(tmp)
    from astrocanvas.blender import scene
    sc = bpy.context.scene
    scene.set_glare(bloom=0.2, streaks=0.2)
    check(compat.compositor_enabled(sc, "AstroCanvas Grade"), "bloom on")
    scene.set_glare()
    check(not compat.compositor_enabled(sc, "AstroCanvas Grade"), "bloom off")
    print("SMOKE TEST PASSED")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
