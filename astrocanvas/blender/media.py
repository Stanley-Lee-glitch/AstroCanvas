"""Media: what surfaces and gas are made of. Every "material" type of blender.json is one function here.

    glow_surface      rock and melt: coloured and glowing by a palette, with optional "relief"
    glow_gas          glowing gas coloured by a palette, with optional "wisps"
    amr_level_bands   density bands on every AMR level (for reading values)
    lit_dust          gas as dust that is lit; optional "lines" of ionized gas. Needs a volume object with "prep"

relief, wisps and dust textures are invented detail, for beauty; they are not in the data.
"""
import bpy
import numpy as np

from .material import _add_output_node, _clear_node_tree, _math, _object_attr, _smooth_window
from .volume_prep import GRID


# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------
def _attr(nt, name):
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_name = name
    return a


def _palette(nt, value, pal):
    """value -> colour ramp. Returns (value mapped to 0..1, colour)."""
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.inputs["From Min"].default_value, mr.inputs["From Max"].default_value = pal["range"]
    nt.links.new(value, mr.inputs["Value"])
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = pal.get("interpolation", "EASE")      # EASE: as on the web page
    els = ramp.color_ramp.elements
    for i, (pos, col) in enumerate(pal["stops"]):
        el = els[i] if i < len(els) else els.new(pos)
        el.position, el.color = pos, (*col[:3], 1.0)
    nt.links.new(mr.outputs[0], ramp.inputs[0])
    return mr.outputs[0], ramp.outputs[0]


def _new_material(name):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    return mat, mat.node_tree


def _value_attr(nt, m):
    """The palette input: attribute `attribute`, through log10 when "log10": true."""
    v = _attr(nt, m["attribute"]).outputs["Fac"]
    return _math(nt, "LOGARITHM", v, 10.0) if m.get("log10") else v


RELIEF = {"scale": 0.9, "height": 1.0}


def _flow_coordinates(nt, prefix):
    """[(position, weight)] of the matter at the two reference snapshots of the pipeline's "flow_coordinates" step:
    this point plus the way back, <prefix>_ax ... <prefix>_bz (in world units, so export.space must keep the
    lengths of the data). <prefix>_b is the weight of the second one."""
    here = nt.nodes.new("ShaderNodeTexCoord").outputs["Object"]
    second = _attr(nt, f"{prefix}_b").outputs["Fac"]
    out = []
    for part, weight in (("a", _math(nt, "SUBTRACT", 1.0, second)), ("b", second)):
        way = nt.nodes.new("ShaderNodeCombineXYZ")
        for i, axis in enumerate("xyz"):
            nt.links.new(_attr(nt, f"{prefix}_{part}{axis}").outputs["Fac"], way.inputs[i])
        place = nt.nodes.new("ShaderNodeVectorMath")
        nt.links.new(here, place.inputs[0])
        nt.links.new(way.outputs[0], place.inputs[1])
        out.append((place.outputs[0], weight))
    return out


def _noise(nt, position, scale, detail, roughness, distortion=0.0):
    n = nt.nodes.new("ShaderNodeTexNoise")
    for key, v in (("Scale", scale), ("Detail", detail), ("Roughness", roughness), ("Distortion", distortion)):
        n.inputs[key].default_value = v
    if position is not None:
        nt.links.new(position, n.inputs["Vector"])
    return n


def _speckle(nt, scale, follow=None):
    """Noise factor on the glow; scale 0: none. Without follow the scale counts over the whole object."""
    if not scale:
        return 1.0
    fac = None
    for place, weight in _flow_coordinates(nt, follow) if follow else [(None, 1.0)]:
        n = _math(nt, "MULTIPLY", _noise(nt, place, scale, 8, 0.5).outputs[0], weight)
        fac = n if fac is None else _math(nt, "ADD", fac, n)
    return _math(nt, "ADD", _math(nt, "MULTIPLY", _math(nt, "POWER", fac, 3.0), 4.0), 0.15)


def _relief(nt, r, follow=None):
    """A bumpy rock surface (normal socket). Options: scale (bumps per length unit), height. follow: the prefix of
    the flow coordinates on the mesh, so that the bumps move with the rock (None: they stand still in space)."""
    unknown = set(r) - set(RELIEF)
    if unknown:
        raise ValueError(f"relief: unknown keys {sorted(unknown)}, use {sorted(RELIEF)}")
    r = {**RELIEF, **r}
    if follow:
        places = _flow_coordinates(nt, follow)
        # two different patterns fade into each other: keep the height the same on the way
        size = _math(nt, "SQRT", _math(nt, "ADD", *(_math(nt, "POWER", w, 2.0) for _, w in places)))
    else:
        places, size = [(nt.nodes.new("ShaderNodeTexCoord").outputs["Object"], 1.0)], 1.0
    normal = None
    for scale, detail, depth in ((r["scale"], 12, 1.2), (r["scale"] * 3, 9, 0.35)):       # boulders, then grain
        height = None
        for place, weight in places:
            h = _math(nt, "MULTIPLY", _math(nt, "SUBTRACT", _noise(nt, place, scale, detail, 0.62).outputs[0], 0.5), weight)
            height = h if height is None else _math(nt, "ADD", height, h)
        bump = nt.nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 1.0
        bump.inputs["Distance"].default_value = depth * r["height"]
        if "Filter Width" in bump.inputs:                # Blender >= 4.4; older ones always compare whole pixels
            bump.inputs["Filter Width"].default_value = 1.0
        nt.links.new(_math(nt, "DIVIDE", height, size), bump.inputs["Height"])
        if normal is not None:
            nt.links.new(normal, bump.inputs["Normal"])
        normal = bump.outputs["Normal"]
    return normal


def _over_time(ctx, nt, value):
    """A number as it is, or [[hours, value], ...] as a keyframed socket: linear in between, held outside."""
    if not isinstance(value, list):
        return value
    from ..backend.export.manifest import read_sequence_manifest
    hours, values = zip(*value)
    node = nt.nodes.new("ShaderNodeValue")
    for rec in read_sequence_manifest(ctx.output, required=True)["frames"]:
        node.outputs[0].default_value = float(np.interp((rec.get("time") or 0) / 3600, hours, values))
        node.outputs[0].keyframe_insert("default_value", frame=rec["frame"])
    return node.outputs[0]


def _wisps(nt, w):
    """Factor on a gas density that thins it into wisps. Options: scale (per length unit), range (noise values that
    go from thin to thick), density (factor there), drift (how fast the pattern changes, per frame)."""
    default = {"scale": 0.22, "range": [0.36, 0.68], "density": [0.04, 2.4], "drift": 0.01}
    unknown = set(w) - set(default)
    if unknown:
        raise ValueError(f"wisps: unknown keys {sorted(unknown)}, use {sorted(default)}")
    w = {**default, **w}
    n = _noise(nt, nt.nodes.new("ShaderNodeTexCoord").outputs["Object"], w["scale"], 9, 0.6, 1.2)
    n.noise_dimensions = "4D"                             # the 4th number is time, so the wisps change without a jump
    n.inputs["W"].driver_add("default_value").driver.expression = f"frame * {float(w['drift'])!r}"
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.interpolation_type = "SMOOTHSTEP"
    mr.inputs["From Min"].default_value, mr.inputs["From Max"].default_value = w["range"]
    mr.inputs["To Min"].default_value, mr.inputs["To Max"].default_value = w["density"]
    nt.links.new(n.outputs[0], mr.inputs["Value"])
    return mr.outputs[0]


# --------------------------------------------------------------------------------------------
# materials
# --------------------------------------------------------------------------------------------
def material_glow_surface(ctx, m, name):
    """Principled surface coloured (and glowing ~ t^2) by a palette on one attribute. With `melt`:
    roughness and glow go from the solid to the melt values as that attribute goes 0 -> 1.
    Options: attribute, log10, palette, melt, solid_glow, melt_glow (or glow), rough_solid,
    rough_melt (or roughness), specular, speckle_scale, relief {scale, height} (bumps), follow: prefix of
    a flow_coordinates step of pipeline.json, so that speckle and bumps move with the matter.
    melt_glow can be [[hours, value], ...], linear in time between."""
    mat, nt = _new_material(m.get("name", name))
    bsdf = nt.nodes["Principled BSDF"]
    t, col = _palette(nt, _value_attr(nt, m), ctx.palette(m["palette"]))
    nt.links.new(col, bsdf.inputs["Base Color"])
    nt.links.new(col, bsdf.inputs["Emission Color"])
    if m.get("melt"):
        melt = _attr(nt, m["melt"]).outputs["Fac"]
        rough = nt.nodes.new("ShaderNodeMapRange")
        rough.inputs["To Min"].default_value, rough.inputs["To Max"].default_value = m.get("rough_solid", 0.85), m.get("rough_melt", 0.25)
        nt.links.new(melt, rough.inputs["Value"])
        nt.links.new(rough.outputs[0], bsdf.inputs["Roughness"])
        bsdf.inputs["Specular IOR Level"].default_value = m.get("specular", 0.2)
        glow = _math(nt, "MULTIPLY", _math(nt, "POWER", t, 2.0),
                      _math(nt, "ADD", _math(nt, "MULTIPLY", melt, _over_time(ctx, nt, m.get("melt_glow", 4.0))), m.get("solid_glow", 1.5)))
        speckle = _speckle(nt, m.get("speckle_scale", 30.0), m.get("follow"))
    else:
        bsdf.inputs["Roughness"].default_value = m.get("roughness", 0.5)
        bsdf.inputs["Specular IOR Level"].default_value = m.get("specular", 0.2)
        speckle = _speckle(nt, m.get("speckle_scale", 60.0), m.get("follow"))
        glow = _math(nt, "MULTIPLY", _math(nt, "POWER", t, 2.0), m.get("glow", 1.0))
    nt.links.new(_math(nt, "MULTIPLY", glow, speckle), bsdf.inputs["Emission Strength"])
    if m.get("relief") is not None:
        nt.links.new(_relief(nt, m["relief"], m.get("follow")), bsdf.inputs["Normal"])
    return mat


def material_glow_gas(ctx, m, name):
    """Principled volume: density = sum of grids x weights, emission coloured by a palette and
    ~ density x glow x t^2. Options: densities {grid: weight}, glow (per unit density; a weight or glow
    can be [[hours, value], ...], linear in time between), color,
    anisotropy, attribute, log10, palette, wisps {scale, range, density, drift} (see _wisps)."""
    mat, nt = _new_material(m.get("name", name))
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    pv = nt.nodes.new("ShaderNodeVolumePrincipled")
    grids = [(_attr(nt, g).outputs["Fac"], w) for g, w in m["densities"].items()]
    t, col = _palette(nt, _value_attr(nt, m), ctx.palette(m["palette"]))
    density = None
    for g, w in grids:
        term = _math(nt, "MULTIPLY", g, _over_time(ctx, nt, w))
        density = term if density is None else _math(nt, "ADD", density, term)
    if m.get("wisps") is not None:
        density = _math(nt, "MULTIPLY", density, _wisps(nt, m["wisps"]))
    nt.links.new(density, pv.inputs["Density"])
    pv.inputs["Anisotropy"].default_value = m.get("anisotropy", 0.0)
    pv.inputs["Color"].default_value = (*m.get("color", (0.25, 0.08, 0.02))[:3], 1)
    nt.links.new(col, pv.inputs["Emission Color"])
    glow = _math(nt, "MULTIPLY", _math(nt, "MULTIPLY", density, _over_time(ctx, nt, m.get("glow", 4.0))), _math(nt, "POWER", t, 2.0))
    nt.links.new(glow, pv.inputs["Emission Strength"])
    nt.links.new(pv.outputs[0], out.inputs["Volume"])
    return mat


def material_amr_level_bands(ctx, m, name):
    """Gaussian density bands for AMR level exports (amr_level_band_material). The bands (levels,
    width, cmap, cmap_range, cmap_start, amplitude {base, slope}) are read from the sidecars: automatic from the
    data, or as pipeline.json's "emission_bands" fixed them (read_emission_bands). Any of those keys
    given here overrides it for Blender. Other options: fade ([r0, r1], or "camera": from a
    "views" camera), absorption, blend, fade_center, object (export object to read the bands of)."""
    from .material import amr_level_band_material
    from ..backend.export.bands import read_emission_bands
    override = {k: m[k] for k in ("levels", "count", "width", "cmap", "cmap_range", "cmap_start", "amplitude") if k in m}
    b = read_emission_bands(ctx.output, m.get("object"), override)
    print(f"{name}: emission bands {b['levels']} (width {b['width']}; automatic: {b['auto'] or 'none'})")
    # the colour map gives screen colours; as light they need the inverse of the screen's curve, as on the web page
    bands = [dict(band, color=[c ** 2.2 for c in band["color"]]) for band in b["bands"]]
    fade = m.get("fade", "camera")
    frame_fade = None
    if fade == "camera":
        fade, frame_fade = ctx.fade, ctx.frame_fade
    kw = {k: m[k] for k in ("absorption", "fade_center") if k in m}
    if "blend" in m:
        kw["blend"] = tuple(m["blend"])
    return amr_level_band_material(bands, fade=None if fade is None else tuple(fade),
                                   frame_fade=frame_fade, **kw)


DUST = {
    "opacity": 0.7,                     # optical depth across the view radius, at the 95th percentile density
    "contrast": 1.5,                    # opacity ~ density ** contrast
    "max_opacity": 330.0,
    "color": [0.7, 0.7, 0.7],           # share of the blocked light that is scattered on (the rest is absorbed)
    "extinction": [0.54, 0.71, 1.0],    # how strongly red, green and blue are blocked
    "anisotropy": 0.35,                 # > 0: light keeps going forward, so gas in front of a light shines
    "edge": [0.69, 1.0],                # the gas fades out between these fractions of the view radius
    "glow": 0.045, "glow_color": [1.0, 0.3, 0.07],
    "glow_contrast": 1.2,               # glow per gas ~ density ** glow_contrast ...
    "glow_max": 3.0,                    # ... up to this factor
    "glow_radius": 0.45,                # and falls off from the core over this fraction of the view radius
    "ionized_dust": 0.03,               # share of the dust that is left in ionized gas ("prep": {"ionized"})
    "lines": {},                        # light of ionized gas: {"hot" | "warm" | "front" | "edges": {"color", "strength"}}
}


def material_lit_dust(ctx, m, name):
    """Gas as dust, lit by the lights. Only for volume objects with a "prep" block. Options: opacity, contrast,
    max_opacity, color, extinction, anisotropy, edge, glow, glow_color, glow_contrast, glow_max, glow_radius, and for
    ionized gas (prep.ionized) ionized_dust and lines {hot, warm, front, edges: {color, strength}}."""
    unknown = set(m) - set(DUST) - {"type", "name"}
    if unknown:
        raise ValueError(f"{name}: lit_dust has unknown keys {sorted(unknown)}, use {sorted(DUST)}")
    o = {**DUST, **m}
    if set(o["lines"]) - {"hot", "warm", "front", "edges"}:
        raise ValueError(f"{name}: lit_dust lines are hot, warm, front and edges, not {sorted(o['lines'])}")
    mat, nt = _new_material(m.get("name", f"{name}_dust"))
    _clear_node_tree(nt)
    attr = nt.nodes.new("ShaderNodeAttribute")
    attr.attribute_name = GRID
    rel = attr.outputs["Fac"]
    pos = nt.nodes.new("ShaderNodeTexCoord").outputs["Object"]

    def distance(to):
        d = nt.nodes.new("ShaderNodeVectorMath")
        d.operation = "DISTANCE"
        nt.links.new(pos, d.inputs[0])
        if isinstance(to, tuple):
            d.inputs[1].default_value = to
        else:
            nt.links.new(to, d.inputs[1])
        return d.outputs["Value"]

    core = distance(_object_attr(nt, "ac_core"))
    dens = _math(nt, "MULTIPLY", _math(nt, "POWER", 10.0, _math(nt, "MULTIPLY", rel, o["contrast"])), o["opacity"])
    dens = _math(nt, "MINIMUM", dens, o["max_opacity"])
    dens = _math(nt, "MULTIPLY", dens, _smooth_window(nt, distance((0.0, 0.0, 0.0)), *o["edge"]))
    star = nt.nodes.new("ShaderNodeSeparateXYZ")      # an internal_star light has cleared the gas right around it
    nt.links.new(_object_attr(nt, "ac_star"), star.inputs[0])
    hole = nt.nodes.new("ShaderNodeMapRange")
    hole.interpolation_type = "SMOOTHSTEP"
    nt.links.new(core, hole.inputs["Value"])
    nt.links.new(star.outputs[1], hole.inputs["From Min"])
    nt.links.new(star.outputs[2], hole.inputs["From Max"])
    empty = _math(nt, "MULTIPLY", _math(nt, "SUBTRACT", 1.0, hole.outputs[0]), star.outputs[0])
    dens = _math(nt, "MULTIPLY", dens, _math(nt, "SUBTRACT", 1.0, empty))
    if o["lines"]:                                    # little dust survives in ionized gas
        ionized = _attr(nt, "ionized").outputs["Fac"]
        dens = _math(nt, "MULTIPLY", dens, _math(nt, "SUBTRACT", 1.0, _math(nt, "MULTIPLY", ionized, 1.0 - o["ionized_dust"])))

    k = max(o["extinction"])
    ext = [e / k for e in o["extinction"]]
    amount = _math(nt, "MULTIPLY", dens, k)
    scatter = nt.nodes.new("ShaderNodeVolumeScatter")
    scatter.inputs["Color"].default_value = (*(c * e for c, e in zip(o["color"], ext)), 1.0)
    scatter.inputs["Anisotropy"].default_value = o["anisotropy"]
    nt.links.new(amount, scatter.inputs["Density"])
    absorb = nt.nodes.new("ShaderNodeVolumeAbsorption")      # absorbs (1 - Color) x Density
    absorb.inputs["Color"].default_value = (*(1 - (1 - c) * e for c, e in zip(o["color"], ext)), 1.0)
    nt.links.new(amount, absorb.inputs["Density"])

    hot = _math(nt, "POWER", 10.0, _math(nt, "MULTIPLY", _math(nt, "SUBTRACT", rel, 0.66), o["glow_contrast"]))
    hot = _math(nt, "MINIMUM", hot, o["glow_max"])
    near = _math(nt, "EXPONENT", _math(nt, "DIVIDE", core, -o["glow_radius"]))
    glow = _math(nt, "MULTIPLY", _math(nt, "MULTIPLY", dens, o["glow"]), _math(nt, "MULTIPLY", hot, near))
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = (*o["glow_color"], 1.0)
    nt.links.new(glow, emit.inputs["Strength"])

    shader = scatter.outputs[0]
    shine = [emit]
    for line, look in o["lines"].items():
        e = nt.nodes.new("ShaderNodeEmission")
        e.inputs["Color"].default_value = (*look["color"], 1.0)
        nt.links.new(_math(nt, "MULTIPLY", _attr(nt, line).outputs["Fac"], look["strength"]), e.inputs["Strength"])
        shine.append(e)
    for other in (absorb, *shine):
        add = nt.nodes.new("ShaderNodeAddShader")
        nt.links.new(shader, add.inputs[0])
        nt.links.new(other.outputs[0], add.inputs[1])
        shader = add.outputs[0]
    nt.links.new(shader, _add_output_node(nt, (600, 0)).inputs["Volume"])
    return mat


MATERIALS = {"glow_surface": material_glow_surface, "glow_gas": material_glow_gas,
             "amr_level_bands": material_amr_level_bands, "lit_dust": material_lit_dust}


def make_material(ctx, m, name):
    if m is None:
        return None
    if m.get("type") not in MATERIALS:
        raise ValueError(f"{name}: material type {m.get('type')!r}, use one of {sorted(MATERIALS)}")
    return MATERIALS[m["type"]](ctx, m, name)
