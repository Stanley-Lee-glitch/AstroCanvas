"""Shader-drawn Gaussian bands for volumes.

  - create_band_material: Emission-only volume material made of Gaussian bands, with optional
    fade sphere, AMR level blending and absorption. Used for glass bands and AMR levels.
  - amr_level_band_material: per-object builder for setup_volume_animation on AMR level exports.

The band list itself (levels, widths, amplitudes, colours) comes from the backend
(backend/export/vdb.py read_emission_bands); this module only draws it.
"""

import bpy
import colorsys
from typing import Union
import numpy as np

## Node creation helpers

def _add_output_node(
    nt: bpy.types.NodeTree,
    location: tuple = (400, 0),
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeOutputMaterial")
    node.location = location
    return node


##  Utility helpers

def _clear_node_tree(nt: bpy.types.NodeTree) -> None:
    """Remove all nodes from a node tree."""
    for node in nt.nodes:
        nt.nodes.remove(node)


def _get_or_create_material(mat_name: str) -> bpy.types.Material:
    """Remove any existing material with this name, then create a fresh one."""
    existing = bpy.data.materials.get(mat_name)
    if existing is not None:
        bpy.data.materials.remove(existing)
    mat = bpy.data.materials.new(mat_name)
    mat.use_nodes = True
    return mat


## Colour helpers


#  Public shader factories


# ==================================================================
# Band transfer function ("layers", as in yt / swiftsimio)
# ==================================================================
#
# One builder, create_band_material, serves both band uses:
#   - Star Formation: many coloured bands on log density, blended across AMR levels
#   - glass bands:    one white band per render pass (blender/glass_bands.py)
# It combines three parts: the bands (emission colour), a spatial weight (fade
# sphere, AMR level box) and the output (emission, optional black absorption).
# Positions are object coordinates, i.e. the coordinates the VDB was exported in.

def _math(nt, op, a=None, b=None):
    """Math node; a/b are sockets or numbers. Returns its output socket."""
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


def _smooth_window(nt, q, lo, hi, interpolation="SMOOTHSTEP"):
    """1 below lo, smooth fall-off to 0 at hi."""
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.interpolation_type = interpolation
    mr.clamp = True
    mr.inputs["From Min"].default_value = lo
    mr.inputs["From Max"].default_value = hi
    mr.inputs["To Min"].default_value = 1.0
    mr.inputs["To Max"].default_value = 0.0
    nt.links.new(q, mr.inputs["Value"])
    return mr.outputs["Result"]


def _box_q(nt, position, center, half_size):
    """q = max_i |p_i - c_i| / h_i  (1 on the box surface)."""
    sub = nt.nodes.new("ShaderNodeVectorMath"); sub.operation = "SUBTRACT"
    nt.links.new(position, sub.inputs[0]); sub.inputs[1].default_value = tuple(center)
    div = nt.nodes.new("ShaderNodeVectorMath"); div.operation = "DIVIDE"
    nt.links.new(sub.outputs[0], div.inputs[0]); div.inputs[1].default_value = tuple(half_size)
    ab = nt.nodes.new("ShaderNodeVectorMath"); ab.operation = "ABSOLUTE"
    nt.links.new(div.outputs[0], ab.inputs[0])
    sep = nt.nodes.new("ShaderNodeSeparateXYZ"); nt.links.new(ab.outputs[0], sep.inputs[0])
    return _math(nt, "MAXIMUM", _math(nt, "MAXIMUM", sep.outputs[0], sep.outputs[1]), sep.outputs[2])


def _object_attr(nt, name):
    """Vector output of an Attribute node reading the object's custom property `name`."""
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_type = "OBJECT"
    a.attribute_name = name
    return a.outputs["Vector"]


def _box_q_attr(nt, position, center, half_size):
    """_box_q with the box centre and half size as sockets (object properties)."""
    sub = nt.nodes.new("ShaderNodeVectorMath"); sub.operation = "SUBTRACT"
    nt.links.new(position, sub.inputs[0]); nt.links.new(center, sub.inputs[1])
    div = nt.nodes.new("ShaderNodeVectorMath"); div.operation = "DIVIDE"
    nt.links.new(sub.outputs[0], div.inputs[0]); nt.links.new(half_size, div.inputs[1])
    ab = nt.nodes.new("ShaderNodeVectorMath"); ab.operation = "ABSOLUTE"
    nt.links.new(div.outputs[0], ab.inputs[0])
    sep = nt.nodes.new("ShaderNodeSeparateXYZ"); nt.links.new(ab.outputs[0], sep.inputs[0])
    return _math(nt, "MAXIMUM", _math(nt, "MAXIMUM", sep.outputs[0], sep.outputs[1]), sep.outputs[2])


def _smooth_window_attr(nt, q, radii, interpolation="SMOOTHSTEP"):
    """_smooth_window with (lo, hi) from the x, y of a vector socket."""
    sep = nt.nodes.new("ShaderNodeSeparateXYZ"); nt.links.new(radii, sep.inputs[0])
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.interpolation_type = interpolation
    mr.clamp = True
    nt.links.new(sep.outputs[0], mr.inputs["From Min"])
    nt.links.new(sep.outputs[1], mr.inputs["From Max"])
    mr.inputs["To Min"].default_value = 1.0
    mr.inputs["To Max"].default_value = 0.0
    nt.links.new(q, mr.inputs["Value"])
    return mr.outputs["Result"]


# Object properties read by create_band_material(per_object=True). Every one is a
# 3-vector; set_band_object_properties writes (and keyframes) them.
BAND_OBJECT_PROPS = ("av_level_c", "av_level_h", "av_child_c", "av_child_h", "av_fade_c", "av_fade_r")
_FAR = 1e30


def _action_fcurves(obj) -> list:
    """F-curves of the object's action, in Blender 4.x and in 5.x (slotted actions, no Action.fcurves)."""
    ad = obj.animation_data
    act = ad.action if ad else None
    if act is None:
        return []
    if hasattr(act, "fcurves"):                 # Blender < 5.0
        return list(act.fcurves)
    from bpy_extras import anim_utils            # Blender >= 4.4
    bag = anim_utils.action_get_channelbag_for_slot(act, ad.action_slot)
    return list(bag.fcurves) if bag else []


def set_band_object_properties(obj, frame=None, level_box=None, child_box=None, fade=None,
                               fade_center=(0.0, 0.0, 0.0)):
    """
    Store the spatial weights of create_band_material(per_object=True) on `obj`, and
    keyframe them (constant) at `frame` if given. Boxes as in create_band_material;
    None for the level box = no outer window, None for the child box = no hole,
    None for fade = no fade.
    """
    if level_box is None:
        lc, lh = (0.0, 0.0, 0.0), (_FAR, _FAR, _FAR)
    else:
        lc, lh = _box_center_half(level_box)
    if child_box is None:
        cc, ch = (_FAR, _FAR, _FAR), (1e-12, 1e-12, 1e-12)
    else:
        cc, ch = _box_center_half(child_box)
    fr = (_FAR, 2 * _FAR, 0.0) if fade is None else (float(fade[0]), float(fade[1]), 0.0)
    values = {"av_level_c": lc, "av_level_h": lh, "av_child_c": cc, "av_child_h": ch,
              "av_fade_c": tuple(fade_center), "av_fade_r": fr}
    for key, v in values.items():
        obj[key] = [float(x) for x in v]
        if frame is not None:
            obj.keyframe_insert(data_path=f'["{key}"]', frame=frame)
    if frame is not None:
        for fc in _action_fcurves(obj):
            if fc.data_path.startswith('["av_'):
                for kp in fc.keyframe_points:
                    kp.interpolation = "CONSTANT"


def _gaussian(nt, attrs, band):
    """exp(-(f - level)^2 / 2 width^2) of the band's grid (attribute nodes shared per grid)."""
    grid = band["grid"]
    if grid not in attrs:
        a = nt.nodes.new("ShaderNodeAttribute")
        a.attribute_name = grid
        attrs[grid] = a.outputs["Fac"]
    d = _math(nt, "DIVIDE", _math(nt, "SUBTRACT", attrs[grid], band["level"]), band["width"])
    return _math(nt, "EXPONENT", _math(nt, "MULTIPLY", _math(nt, "MULTIPLY", d, d), -0.5))


def _box_center_half(box):
    """Accept ((center), (half_size)) or {"left_edge", "right_edge"} (sidecar bounds)."""
    if isinstance(box, dict):
        le, re = box["left_edge"], box["right_edge"]
        return [(a + b) / 2 for a, b in zip(le, re)], [(b - a) / 2 for a, b in zip(le, re)]
    return box


def create_band_material(
    name: str,
    bands: list,
    fade: tuple = None,
    fade_center: tuple = (0.0, 0.0, 0.0),
    fade_interpolation: str = "SMOOTHSTEP",
    level_box=None,
    child_box=None,
    blend: tuple = (0.80, 0.95),
    absorption: float = 0.0,
    absorb_bands: list = None,
    volume_interpolation: str = "CUBIC",
    per_object: bool = False,
) -> bpy.types.Material:
    """
    Emission-only volume material made of Gaussian bands ("layers"), the transfer
    function used by yt and swiftsimio volume renders.

    Each band adds  amplitude * color * exp(-(f - level)^2 / (2 width^2))  of its VDB
    grid, so gas glows only near the chosen values. Narrow bands look like
    translucent isosurfaces; several bands show nested structures at once.

    bands       : dicts with "grid", "level", "width" and optional "amplitude" (1)
                  and "color" (white). Take them from read_emission_bands(...)["bands"] (plus "grid"), or use the
                  glass-band layers from a write_volume(bands=...) sidecar.
    fade        : (r0, r1): emission fades smoothly to 0 between these distances from
                  `fade_center` (object coordinates). Hides the box edge.
    level_box / child_box : box of this AMR level and of the next finer one, as
                  ((center), (half_size)) or sidecar bounds {"left_edge", "right_edge"}.
                  The weight m(level) - m(child), m = 1 - smoothstep(blend, q), makes
                  the weights of all levels add up to 1, so levels blend with no seam.
                  None for the coarsest level / for the finest level.
    absorption  : black absorption, density = absorption x sum of the Gaussians of
                  `absorb_bands` (default: `bands`) x spatial weight. Shells behind
                  others come out dimmer. Off (0) by default.
    per_object  : read the level box, child box and fade from the object's properties
                  (set_band_object_properties) instead of fixed values. One material then
                  serves a whole VDB sequence, with the boxes and fade keyframed per frame.
    """
    mat = _get_or_create_material(name)
    mat.use_nodes = True
    mat.cycles.volume_interpolation = volume_interpolation   # thin bands: avoid the voxel staircase
    nt = mat.node_tree
    _clear_node_tree(nt)

    attrs = {}
    color = None
    for band in bands:
        g = _gaussian(nt, attrs, band)
        ga = _math(nt, "MULTIPLY", g, float(band.get("amplitude", 1.0)))
        sc = nt.nodes.new("ShaderNodeVectorMath"); sc.operation = "SCALE"
        sc.inputs[0].default_value = tuple(band.get("color", (1.0, 1.0, 1.0))[:3])
        nt.links.new(ga, sc.inputs["Scale"])
        if color is None:
            color = sc.outputs[0]
        else:
            add = nt.nodes.new("ShaderNodeVectorMath"); add.operation = "ADD"
            nt.links.new(color, add.inputs[0]); nt.links.new(sc.outputs[0], add.inputs[1])
            color = add.outputs[0]

    # spatial weight: fade sphere x AMR level window
    weight = None
    if per_object:
        pos = nt.nodes.new("ShaderNodeTexCoord").outputs["Object"]
        dist = nt.nodes.new("ShaderNodeVectorMath"); dist.operation = "DISTANCE"
        nt.links.new(pos, dist.inputs[0]); nt.links.new(_object_attr(nt, "av_fade_c"), dist.inputs[1])
        weight = _smooth_window_attr(nt, dist.outputs["Value"], _object_attr(nt, "av_fade_r"), fade_interpolation)
        level_w = _smooth_window(nt, _box_q_attr(nt, pos, _object_attr(nt, "av_level_c"),
                                                 _object_attr(nt, "av_level_h")), *blend)
        child_w = _smooth_window(nt, _box_q_attr(nt, pos, _object_attr(nt, "av_child_c"),
                                                 _object_attr(nt, "av_child_h")), *blend)
        weight = _math(nt, "MULTIPLY", weight, _math(nt, "SUBTRACT", level_w, child_w))
    elif fade is not None or level_box is not None or child_box is not None:
        pos = nt.nodes.new("ShaderNodeTexCoord").outputs["Object"]
        if fade is not None:
            dist = nt.nodes.new("ShaderNodeVectorMath"); dist.operation = "DISTANCE"
            nt.links.new(pos, dist.inputs[0]); dist.inputs[1].default_value = tuple(fade_center)
            weight = _smooth_window(nt, dist.outputs["Value"], fade[0], fade[1], fade_interpolation)
        level_w = None
        if level_box is not None:
            level_w = _smooth_window(nt, _box_q(nt, pos, *_box_center_half(level_box)), *blend)
        if child_box is not None:
            child_w = _smooth_window(nt, _box_q(nt, pos, *_box_center_half(child_box)), *blend)
            level_w = _math(nt, "SUBTRACT", level_w if level_w is not None else 1.0, child_w)
        if level_w is not None:
            weight = level_w if weight is None else _math(nt, "MULTIPLY", weight, level_w)
    if weight is not None:
        sc = nt.nodes.new("ShaderNodeVectorMath"); sc.operation = "SCALE"
        nt.links.new(color, sc.inputs[0]); nt.links.new(weight, sc.inputs["Scale"])
        color = sc.outputs[0]

    em = nt.nodes.new("ShaderNodeEmission")
    nt.links.new(color, em.inputs["Color"])
    em.inputs["Strength"].default_value = 1.0
    shader = em.outputs[0]
    if absorption:
        tot = None
        for band in (absorb_bands or bands):
            g = _gaussian(nt, attrs, band)
            tot = g if tot is None else _math(nt, "ADD", tot, g)
        dens = _math(nt, "MULTIPLY", tot, float(absorption))
        if weight is not None:
            dens = _math(nt, "MULTIPLY", dens, weight)
        ab = nt.nodes.new("ShaderNodeVolumeAbsorption")
        ab.inputs["Color"].default_value = (0, 0, 0, 1)
        nt.links.new(dens, ab.inputs["Density"])
        add = nt.nodes.new("ShaderNodeAddShader")
        nt.links.new(shader, add.inputs[0]); nt.links.new(ab.outputs[0], add.inputs[1])
        shader = add.outputs[0]
    out = _add_output_node(nt, location=(600, 0))
    nt.links.new(shader, out.inputs["Volume"])
    return mat


def amr_level_band_material(
    bands,
    fade: tuple = None,
    fade_center: tuple = (0.0, 0.0, 0.0),
    frame_fade: dict = None,
    blend: tuple = (0.80, 0.95),
    absorption: float = 0.0,
):
    """
    Material builder for AMR level exports (a volume layer loaded with layout "levels"),
    to pass as `setup_volume_animation(..., material=amr_level_band_material(...))`.

    bands: the finished band list from the backend, read_emission_bands(...)["bands"]
    ({level, width, amplitude, color} each); this only draws it. For each level object it
    reads the sidecars (grid name, level box, next finer box per frame) and builds one
    create_band_material that blends the level into its neighbours.

    fade / fade_center: soft spherical fade (r0, r1), the same for every frame.
    frame_fade: {frame: (center, (r0, r1))} overrides it per frame, e.g. the output of
    `setup_core_tracking_camera`, so the fade follows the camera.
    """
    def for_sequence(obj, metas):
        """One material for a VDB sequence object; boxes and fade keyframed per frame."""
        first = min(metas)
        if not metas[first]:
            raise ValueError(f"{obj.name}: no AstroCanvas metadata; export with a volume layer loaded with layout \"levels\".")
        grid = metas[first]["grids"][0]["name"]
        obj.data.render.space = "OBJECT"     # march each level at its own voxel size
        obj.data.render.step_size = 0.0
        for frame, meta in sorted(metas.items()):
            extra = meta.get("extra", {})
            f_center, f_fade = fade_center, fade
            if frame_fade is not None and frame in frame_fade:
                f_center, f_fade = frame_fade[frame]
            set_band_object_properties(obj, frame=frame,
                                       level_box=None if extra.get("coarsest") else meta["bounds"],
                                       child_box=extra.get("child_bounds"), fade=f_fade,
                                       fade_center=tuple(f_center))
        return create_band_material(f"{obj.name}_mat", [dict(b, grid=grid) for b in bands],
                                    blend=blend, absorption=absorption, per_object=True)

    return for_sequence
