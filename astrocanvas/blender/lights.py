"""Lighting rig: the "lights" list of blender.json.

Blender's own light types (SUN, POINT, AREA, ...) stand still. "internal_star" is a point light that follows the
core of a volume with "prep" (volume_prep.py) and is as bright in the picture at every zoom.
"""
import math

import bmesh
import bpy

STAR = {"power": 17.0, "color": [1.0, 0.51, 0.21], "size": 0.012, "hole": [0.015, 0.045], "switch_on": None,
        "disc": 0.0}


def star_strength(peak: float, switch_on) -> float:
    """0..1: the star switches on while log10 of the highest density goes from switch_on[0] to switch_on[1]."""
    if not switch_on:
        return 1.0
    t = min(max((peak - switch_on[0]) / (switch_on[1] - switch_on[0]), 0.0), 1.0)
    return t * t * (3 - 2 * t)


def _link(name, kind):
    ob = bpy.data.objects.new(name, bpy.data.lights.new(name, kind))
    bpy.context.scene.collection.objects.link(ob)
    return ob


def _plain_light(ctx, l, name):
    ob = _link(name, l.get("type", "SUN"))
    ob.data.energy = l.get("energy", 1.0)
    ob.data.color = tuple(l.get("color", (1, 1, 1)))
    if "angle" in l:
        ob.data.angle = l["angle"]
    ob.rotation_euler = tuple(math.radians(a) for a in l.get("rotation_deg", (0, 0, 0)))
    if "location" in l:
        ob.location = tuple(l["location"])


def _star_disc(name, o):
    """A glowing ball that only the camera sees (a point light itself is invisible)."""
    mesh = bpy.data.meshes.new(f"{name}_disc")
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=3, radius=1.0)
    bm.to_mesh(mesh)
    bm.free()
    mat = bpy.data.materials.new(f"{name}_disc")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    glow = nt.nodes.new("ShaderNodeEmission")
    glow.inputs["Color"].default_value = (*o["color"], 1.0)
    glow.inputs["Strength"].default_value = o["disc"]
    nt.links.new(glow.outputs[0], nt.nodes.new("ShaderNodeOutputMaterial").inputs["Surface"])
    mesh.materials.append(mat)
    ob = bpy.data.objects.new(f"{name}_disc", mesh)
    bpy.context.scene.collection.objects.link(ob)
    ob.visible_diffuse = ob.visible_glossy = ob.visible_transmission = ob.visible_volume_scatter = ob.visible_shadow = False
    return ob


def _internal_star(ctx, l, name):
    """A star at the core of a volume. power: at a view radius of 1, scaled with radius^2; size and hole (the gas
    it has cleared around it: empty to full): fractions of the view radius; switch_on: see star_strength; disc: brightness of the star itself in the
    picture (0: only its light is seen)."""
    unknown = set(l) - set(STAR) - {"type", "name", "object"}
    if unknown:
        raise ValueError(f"light {name}: unknown keys {sorted(unknown)}, use {sorted(STAR)}")
    o = {**STAR, **l}
    if not ctx.views:
        raise ValueError(f"light {name}: internal_star needs a volume object with a \"prep\" block")
    if "object" in l and l["object"] not in ctx.views:
        raise ValueError(f"light {name}: no volume {l['object']!r} with a \"prep\" block; there are {sorted(ctx.views)}")
    view = ctx.views[l["object"]] if "object" in l else next(iter(ctx.views.values()))
    ob = _link(name, "POINT")
    ob.data.color = o["color"]
    disc = _star_disc(name, o) if o["disc"] else None

    def follow(volume, facts):
        on = star_strength(facts["peak"], o["switch_on"])
        ob.location = facts["core"]
        ob.data.energy = o["power"] * facts["radius"] ** 2 * on
        ob.data.shadow_soft_size = o["size"] * facts["radius"]
        if disc:
            disc.location, disc.scale = facts["core"], (o["size"] * facts["radius"] * on,) * 3
        volume["ac_star"] = [on, *o["hole"]]              # the material clears the hole
    view.followers.append(follow)


def add_lights(ctx, lights):
    for i, l in enumerate(lights):
        build = _internal_star if l.get("type") == "internal_star" else _plain_light
        build(ctx, l, l.get("name", f"Light{i}"))
