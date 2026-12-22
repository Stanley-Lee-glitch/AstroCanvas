"""
Magnetic field lines in Blender: tubes that glow with |B| and move with the gas over time.

    import_field_lines("Output", "B_lines", frame_start=0, frames_per_snapshot=1)

reads the line sets the pipeline wrote (the "lines" object of pipeline.json, Output/B_lines/B_lines_NNNN.h5;
the lines are calculated and tracked there, Blender only draws them) and makes one
object per set (the field_lines step writes one, "unified"). Each object is a mesh of polylines (one per line id, a fixed number
of points) that stores, for every traced snapshot k, the point positions (attribute "P_k"), the
normalised log |B| ("B_k") and whether the line exists then ("A_k"). A Geometry Nodes modifier blends
them by the scene frame (hat weights between neighbouring snapshots, so the same line bends smoothly
from one snapshot to the next), turns the polylines into tubes whose radius follows "alive" (lines fade
in and out by growing and shrinking) and passes the blended |B| to an emission material.
No Python runs at render time: the animation is all in the node tree, so command-line renders and
render farms need nothing extra.

World units: the export.space rule of the pipeline run, stored in the files, so the lines line up with its volumes.
"""

import numpy as np
import bpy

from .material import _smooth_window_attr, set_band_object_properties

# same colour map as the WebGL viewer's line shader (deep blue -> cyan -> warm yellow -> white)
LINE_CMAP = ((0.0, (0.05, 0.15, 0.6)), (0.45, (0.2, 0.75, 0.9)), (0.8, (1.0, 0.85, 0.4)), (1.0, (1.0, 1.0, 1.0)))


def _srgb_to_linear(c):
    return tuple(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c)


def line_material(name="AstroCanvas Field Lines", strength=6.0, cmap=LINE_CMAP, alpha=1.0, fade=False):
    """Emission material coloured by the "bnorm" attribute (0..1, log |B| between the set's bmin and bmax).

    alpha: opacity of a tube, counted once (its far side is left out). fade: also multiply it by the
    object's spherical fade (av_fade_c, av_fade_r; material.set_band_object_properties)."""
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    attr = nt.nodes.new("ShaderNodeAttribute"); attr.attribute_name = "bnorm"
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    el = ramp.color_ramp.elements
    while len(el) > 2:
        el.remove(el[-1])
    for i, (pos, col) in enumerate(cmap):
        e = el[i] if i < 2 else el.new(pos)
        e.position = pos; e.color = (*_srgb_to_linear(col), 1.0)
    emit = nt.nodes.new("ShaderNodeEmission"); emit.inputs["Strength"].default_value = strength
    nt.links.new(attr.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], emit.inputs["Color"])
    if alpha < 1.0 or fade:
        tr = nt.nodes.new("ShaderNodeBsdfTransparent"); mix = nt.nodes.new("ShaderNodeMixShader")
        geo = nt.nodes.new("ShaderNodeNewGeometry")
        fac = _math(nt, "MULTIPLY", _math(nt, "SUBTRACT", 1.0, geo.outputs["Backfacing"]), float(alpha))
        if fade:
            centre, radii = (nt.nodes.new("ShaderNodeAttribute") for _ in range(2))
            for n, prop in ((centre, "av_fade_c"), (radii, "av_fade_r")):
                n.attribute_type = "OBJECT"; n.attribute_name = prop
            dist = nt.nodes.new("ShaderNodeVectorMath"); dist.operation = "DISTANCE"
            nt.links.new(geo.outputs["Position"], dist.inputs[0]); nt.links.new(centre.outputs["Vector"], dist.inputs[1])
            fac = _math(nt, "MULTIPLY", fac, _smooth_window_attr(nt, dist.outputs["Value"], radii.outputs["Vector"]))
        nt.links.new(fac, mix.inputs["Fac"])
        nt.links.new(tr.outputs[0], mix.inputs[1]); nt.links.new(emit.outputs[0], mix.inputs[2])
        nt.links.new(mix.outputs[0], out.inputs["Surface"])
    else:
        nt.links.new(emit.outputs[0], out.inputs["Surface"])
    return mat


def _set_type(node, prop, value, socket=None):
    """Node enum that is a property in 4.x and may be a menu socket in 5.x."""
    if hasattr(node, prop):
        setattr(node, prop, value)
    elif socket and socket in node.inputs:
        node.inputs[socket].default_value = value


def _named(nt, name, dtype):
    n = nt.nodes.new("GeometryNodeInputNamedAttribute")
    _set_type(n, "data_type", dtype, "Data Type")
    n.inputs["Name"].default_value = name
    return n.outputs["Attribute"]


def _math(nt, op, a, b=None, clamp=False):
    n = nt.nodes.new("ShaderNodeMath"); n.operation = op; n.use_clamp = clamp
    for i, v in enumerate((a, b)):
        if v is None:
            continue
        if isinstance(v, (int, float)):
            n.inputs[i].default_value = v
        else:
            nt.links.new(v, n.inputs[i])
    return n.outputs[0]


def _vmath(nt, op, a, b):
    n = nt.nodes.new("ShaderNodeVectorMath"); n.operation = op
    nt.links.new(a, n.inputs[0])
    if op == "SCALE":
        (nt.links.new(b, n.inputs["Scale"]) if not isinstance(b, (int, float)) else
         setattr(n.inputs["Scale"], "default_value", b))
    else:
        nt.links.new(b, n.inputs[1])
    return n.outputs[0]


def _hat(nt, t, keys, j):
    """Weight of snapshot j at time t: rises from the previous key, falls to the next (1 beyond the ends)."""
    w = None
    if j > 0:
        w = _math(nt, "DIVIDE", _math(nt, "SUBTRACT", t, float(keys[j - 1])), float(keys[j] - keys[j - 1]))
        w = _math(nt, "MINIMUM", w, 1.0, clamp=True)
    if j < len(keys) - 1:
        r = _math(nt, "DIVIDE", _math(nt, "SUBTRACT", float(keys[j + 1]), t), float(keys[j + 1] - keys[j]))
        r = _math(nt, "MINIMUM", r, 1.0, clamp=True)
        w = r if w is None else _math(nt, "MINIMUM", w, r)
    return w if w is not None else _math(nt, "ADD", 1.0, 0.0)


def _set_smooth_keyframes(anim_data):
    """Set BEZIER interpolation with AUTO_CLAMPED handles on all fcurves of an animation_data block."""
    if not anim_data or not anim_data.action:
        return
    action = anim_data.action
    fcurves = []
    if hasattr(action, "fcurves") and action.fcurves:
        fcurves.extend(action.fcurves)
    elif hasattr(action, "layers"):
        for layer in action.layers:
            for strip in getattr(layer, "strips", ()):
                for cb in getattr(strip, "channelbags", ()):
                    fcurves.extend(getattr(cb, "fcurves", ()))
    for fc in fcurves:
        for kp in fc.keyframe_points:
            kp.interpolation = "BEZIER"
            kp.handle_left_type = "AUTO_CLAMPED"
            kp.handle_right_type = "AUTO_CLAMPED"


def _node_group(name, keys, frame_start, frames_per_snapshot, radius, resolution, taper_points, material,
                camera_radius=False):
    ng = bpy.data.node_groups.get(name)
    if ng:
        bpy.data.node_groups.remove(ng)
    ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    gin = ng.nodes.new("NodeGroupInput"); gout = ng.nodes.new("NodeGroupOutput")
    # t = snapshot-index time: keyframed with AUTO_CLAMPED Bezier handles for smooth temporal interpolation
    if len(keys) > 1:
        t_node = ng.nodes.new("ShaderNodeValue")
        t_node.label = "Snapshot Time"
        for k in keys:
            fr = float(frame_start) + float(k) * float(frames_per_snapshot)
            t_node.outputs[0].default_value = float(k)
            t_node.outputs[0].keyframe_insert(data_path="default_value", frame=fr)
        _set_smooth_keyframes(ng.animation_data)
        t = t_node.outputs[0]
    else:
        st = ng.nodes.new("GeometryNodeInputSceneTime")
        t = _math(ng, "DIVIDE", _math(ng, "SUBTRACT", st.outputs["Frame"], float(frame_start)), float(frames_per_snapshot))
    pos = bn = al = None
    for j, k in enumerate(keys):
        w = _hat(ng, t, keys, j)
        p = _vmath(ng, "SCALE", _named(ng, f"P_{j:03d}", "FLOAT_VECTOR"), w)
        b = _math(ng, "MULTIPLY", _named(ng, f"B_{j:03d}", "FLOAT"), w)
        a = _math(ng, "MULTIPLY", _named(ng, f"A_{j:03d}", "FLOAT"), w)
        pos = p if pos is None else _vmath(ng, "ADD", pos, p)
        bn = b if bn is None else _math(ng, "ADD", bn, b)
        al = a if al is None else _math(ng, "ADD", al, a)
    setp = ng.nodes.new("GeometryNodeSetPosition")
    ng.links.new(gin.outputs[0], setp.inputs["Geometry"]); ng.links.new(pos, setp.inputs["Position"])
    store = ng.nodes.new("GeometryNodeStoreNamedAttribute")
    _set_type(store, "data_type", "FLOAT", "Data Type"); _set_type(store, "domain", "POINT", "Domain")
    store.inputs["Name"].default_value = "bnorm"
    ng.links.new(setp.outputs[0], store.inputs["Geometry"]); ng.links.new(bn, store.inputs["Value"])
    dele = ng.nodes.new("GeometryNodeDeleteGeometry")             # lines that do not exist at this time
    _set_type(dele, "domain", "POINT", "Domain")
    ng.links.new(store.outputs[0], dele.inputs["Geometry"]); ng.links.new(_math(ng, "LESS_THAN", al, 0.001), dele.inputs["Selection"])
    m2c = ng.nodes.new("GeometryNodeMeshToCurve")
    ng.links.new(dele.outputs[0], m2c.inputs["Mesh"])
    # radius: alive x taper over the last few points at each end
    sp = ng.nodes.new("GeometryNodeSplineParameter")
    ln = ng.nodes.new("GeometryNodeSplineLength")
    last = _math(ng, "SUBTRACT", ln.outputs["Point Count"], 1.0)
    e = _math(ng, "MINIMUM", sp.outputs["Index"], _math(ng, "SUBTRACT", last, sp.outputs["Index"]))
    taper = _math(ng, "MAXIMUM", _math(ng, "DIVIDE", e, float(taper_points)), 0.2)
    taper = _math(ng, "MINIMUM", taper, 1.0)
    rad = _math(ng, "MULTIPLY", _math(ng, "MULTIPLY", taper, _math(ng, "MINIMUM", al, 1.0, clamp=True)), float(radius))
    if camera_radius:                                             # x distance to the camera: same thickness at any zoom
        cam = ng.nodes.new("GeometryNodeInputActiveCamera")
        info = ng.nodes.new("GeometryNodeObjectInfo"); info.transform_space = "RELATIVE"
        ng.links.new(cam.outputs[0], info.inputs["Object"])
        here = ng.nodes.new("GeometryNodeInputPosition")
        dist = ng.nodes.new("ShaderNodeVectorMath"); dist.operation = "DISTANCE"
        ng.links.new(here.outputs[0], dist.inputs[0]); ng.links.new(info.outputs["Location"], dist.inputs[1])
        rad = _math(ng, "MULTIPLY", rad, dist.outputs["Value"])
    setr = ng.nodes.new("GeometryNodeSetCurveRadius")
    ng.links.new(m2c.outputs[0], setr.inputs["Curve"]); ng.links.new(rad, setr.inputs["Radius"])
    circ = ng.nodes.new("GeometryNodeCurvePrimitiveCircle")
    circ.inputs["Resolution"].default_value = resolution; circ.inputs["Radius"].default_value = 1.0
    c2m = ng.nodes.new("GeometryNodeCurveToMesh")
    ng.links.new(setr.outputs[0], c2m.inputs["Curve"]); ng.links.new(circ.outputs["Curve"], c2m.inputs["Profile Curve"])
    if "Scale" in c2m.inputs:
        # 4.2+ has a Scale input; profile radius = curve radius
        rn = ng.nodes.new("GeometryNodeInputRadius")
        ng.links.new(rn.outputs[0], c2m.inputs["Scale"])
    setm = ng.nodes.new("GeometryNodeSetMaterial")
    setm.inputs["Material"].default_value = material
    ng.links.new(c2m.outputs[0], setm.inputs["Geometry"]); ng.links.new(setm.outputs[0], gout.inputs[0])
    return ng


def _at_frame(value, frame):
    """value, or the entry nearest to `frame` of {frame: value}."""
    if not isinstance(value, dict):
        return value
    return value[min(value, key=lambda k: abs(float(k) - frame))]


def _line_weights(s, world, k_world, r_bands=None, min_separation=0.0, density=1.0):
    """How much of each line is shown in each snapshot (K, U), 0..1: the web page's scale window (soft
    edges, in dex), spacing and density. Lines are taken in file order, as on the page."""
    w = s["alive"].astype(np.float32)
    ramp = lambda x, a, b: (lambda t: t * t * (3 - 2 * t))(np.clip((x - a) / (b - a), 0, 1))
    for j, key in enumerate(s["keys"]):
        on = np.where(s["alive"][j])[0]
        w[j, on[int(np.floor(len(on) * density + 1e-6)):]] = 0
        if r_bands and "r_scale" in s:
            x = np.log10(np.maximum(s["r_scale"][j] * k_world, 1e-30))
            w[j] *= np.max([ramp(x, lo - 0.15, lo + 0.10) * (1 - ramp(x, hi - 0.10, hi + 0.15))
                            for lo, hi in np.log10(np.maximum(_at_frame(r_bands, key), 1e-30))], axis=0)
        gap = float(_at_frame(min_separation, key) or 0)
        if gap > 0:
            mid = world[j, on, world.shape[2] // 2]
            for i in range(1, len(on)):
                if np.min(np.sum((mid[:i] - mid[i]) ** 2, axis=1)) < gap ** 2:
                    w[j, on[i]] = 0
    return w


def import_field_lines(output_dir, object_name="B_lines", sets=None, frame_start=0, frames_per_snapshot=1.0,
                       scale=None, radius_scale=1.0, resolution=6, strength=6.0, collection=None, name_prefix="BField",
                       r_bands=None, min_separation=0.0, density=1.0, colors=None, opacity=1.0, fade=None,
                       fade_center=(0.0, 0.0, 0.0), frame_fade=None):
    """
    One animated tube object per line set of a pipeline output.

    output_dir          the pipeline's output folder (with <object_name>/<object_name>_NNNN.h5)
    object_name         name of the "lines" object in pipeline.json
    sets                sets to import (default all): a list of set ids or names, e.g. ["unified"], or
                        {id: look} where look may set radius (tube radius as a fraction of the distance to the
                        camera, so lines of every scale look equally thick at any zoom; default 0.0006)
                        and bmin / bmax (|B| colour range; default the 5th / 99th percentile over all frames)
    frame_start         Blender frame of pipeline frame 0
    frames_per_snapshot Blender frames between pipeline frames (2 = twice as slow, lines still move smoothly)
    scale               Blender units per code unit (default: the run's export.space, stored in the files)
    radius_scale        tube radius x
    r_bands             optional list of [r_lo, r_hi] scale intervals in world units; only lines whose
                        r_scale in world units falls inside at least one interval are shown (soft edges)
    min_separation      hide lines whose middle is closer than this (world units) to an earlier line's
                        (r_bands and min_separation may also be {frame: value}, for a moving camera)
    density             fraction of the lines to show
    colors              colour map over log |B|: [[position 0-1, [r, g, b]], ...] (sRGB)
    strength, opacity   emission strength and opacity of the tubes
    fade, fade_center   (r0, r1): lines fade out between these distances from fade_center
    frame_fade          {frame: (centre, (r0, r1))}: a fade that follows the camera, as for the volumes
    The web page's "Export blender.json" writes these so the lines look as on the page.
    Returns {set id: object}.
    """
    from ..backend.export.lines import read_lines, colour_range
    look = sets if isinstance(sets, dict) else {}
    coll = collection or bpy.context.scene.collection
    out = {}
    for s in read_lines(output_dir, object_name):
        if sets and s["id"] not in sets and s["name"] not in sets:
            continue
        lk = look.get(s["id"], look.get(s["name"], {})) or {}
        k_world = s["scale"] if scale is None else float(scale)
        world = (s["points"] + s["shift"][:, None, None, :]) * k_world
        shown = _line_weights(s, world, k_world, r_bands, min_separation, density)
        by_camera = "r_scale" in s                     # lines of every scale in one set; else radius is in units of R
        lo_d, hi_d = colour_range(s["bmag"][s["alive"]])
        s.update(bmin=lk.get("bmin", lo_d), bmax=lk.get("bmax", hi_d), radius=lk.get("radius", 0.0006 if by_camera else 0.003))
        K, U, N, _ = s["points"].shape
        name = f"{name_prefix}_{s['name']}"
        old = bpy.data.objects.get(name)
        if old:
            bpy.data.objects.remove(old, do_unlink=True)
        me = bpy.data.meshes.new(name)
        first = np.argmax(s["alive"], axis=0)                                  # first frame each line exists
        base = world[first, np.arange(U)].reshape(-1, 3)
        me.vertices.add(U * N); me.vertices.foreach_set("co", base.ravel())
        e = (np.arange(U)[:, None] * N + np.arange(N - 1)[None, :]).ravel()
        me.edges.add(len(e)); me.edges.foreach_set("vertices", np.stack([e, e + 1], 1).ravel().astype(np.int32))
        lo, hi = np.log(max(s["bmin"], 1e-30)), np.log(max(s["bmax"], s["bmin"] * 1.0001))
        bnorm = np.clip((np.log(np.maximum(s["bmag"], 1e-30)) - lo) / (hi - lo), 0, 1)
        for j in range(K):
            a = me.attributes.new(f"P_{j:03d}", "FLOAT_VECTOR", "POINT")
            a.data.foreach_set("vector", world[j].astype(np.float32).ravel())
            a = me.attributes.new(f"B_{j:03d}", "FLOAT", "POINT"); a.data.foreach_set("value", bnorm[j].ravel())
            a = me.attributes.new(f"A_{j:03d}", "FLOAT", "POINT")
            a.data.foreach_set("value", np.repeat(shown[j], N))
        me.update()
        ob = bpy.data.objects.new(name, me); coll.objects.link(ob)
        mat = line_material(f"{name} material", strength=strength, cmap=colors or LINE_CMAP, alpha=opacity,
                            fade=bool(fade or frame_fade))
        for frame, (centre, radii) in (frame_fade or ({None: (fade_center, fade)} if fade else {})).items():
            set_band_object_properties(ob, frame=frame, fade=radii, fade_center=tuple(centre))
        ob.data.materials.append(mat)
        ng = _node_group(f"{name} nodes", [float(k) for k in s["keys"]], frame_start, frames_per_snapshot,
                         s["radius"] * radius_scale * (1.0 if by_camera else s["R"] * k_world), resolution, 8, mat,
                         camera_radius=by_camera)
        mod = ob.modifiers.new("Field lines", "NODES"); mod.node_group = ng
        ob["astrocanvas_lines"] = dict(output_dir=str(output_dir), object=object_name, set=s["id"], snapshots=K, lines=U, points_per_line=N)
        out[s["id"]] = ob
    return out
