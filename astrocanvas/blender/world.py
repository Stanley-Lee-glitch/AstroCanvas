"""World: the background behind the scene."""
import bpy

from .material import _math


def set_world(color=(0.0, 0.0, 0.0, 1.0), strength=0.0, stars=0.0):
    """A plain background colour, with small random stars of brightness `stars` (only the camera sees them)."""
    sc = bpy.context.scene
    world = sc.world or bpy.data.worlds.new("World")
    sc.world = world
    world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()
    bg = nt.nodes.new("ShaderNodeBackground")
    bg.inputs["Color"].default_value = color
    bg.inputs["Strength"].default_value = strength
    shader = bg.outputs["Background"]
    if stars:
        direction = nt.nodes.new("ShaderNodeTexCoord").outputs["Generated"]
        light = None
        for scale, size, bright in ((60.0, 0.07, 5.0), (140.0, 0.12, 1.2)):      # a few large ones, many small ones
            cells = nt.nodes.new("ShaderNodeTexVoronoi")
            cells.inputs["Scale"].default_value = scale
            nt.links.new(direction, cells.inputs["Vector"])
            random = nt.nodes.new("ShaderNodeSeparateColor")
            nt.links.new(cells.outputs["Color"], random.inputs[0])
            dot = _math(nt, "MAXIMUM", _math(nt, "SUBTRACT", 1.0, _math(nt, "DIVIDE", cells.outputs["Distance"], size)), 0.0)
            dot = _math(nt, "MULTIPLY", _math(nt, "POWER", dot, 2.0),
                         _math(nt, "MULTIPLY", _math(nt, "POWER", random.outputs[0], 6.0), bright * stars))
            light = dot if light is None else _math(nt, "ADD", light, dot)
        sky = nt.nodes.new("ShaderNodeBackground")
        sky.inputs["Color"].default_value = (0.85, 0.9, 1.0, 1.0)
        nt.links.new(_math(nt, "MULTIPLY", light, nt.nodes.new("ShaderNodeLightPath").outputs["Is Camera Ray"]),
                     sky.inputs["Strength"])
        add = nt.nodes.new("ShaderNodeAddShader")
        nt.links.new(shader, add.inputs[0])
        nt.links.new(sky.outputs[0], add.inputs[1])
        shader = add.outputs[0]
    nt.links.new(shader, nt.nodes.new("ShaderNodeOutputWorld").inputs["Surface"])
