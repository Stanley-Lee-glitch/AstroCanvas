"""
Small helpers that hide differences between Blender 4.2 LTS and Blender 5.x.

Use these instead of numeric socket indexes: socket order changes between versions
(Blender 5 turned several node properties into input sockets, which shifted the numbers),
while socket names stay the same.
"""
import bpy

# Blender 4.x enum value -> Blender 5.x menu socket item
_RESOLUTION_MODES = {"GRID": "Grid", "VOXEL_AMOUNT": "Amount", "VOXEL_SIZE": "Size"}


def set_resolution_mode(node: bpy.types.Node, mode: str) -> None:
    """
    Resolution mode of a Points to Volume / Volume to Mesh node.

    mode : 'GRID', 'VOXEL_AMOUNT' or 'VOXEL_SIZE' (the Blender 4.x names). Blender 4.x
           keeps it as a node property, Blender 5.x as the "Resolution Mode" input socket.
    """
    mode = mode.upper()
    if mode not in _RESOLUTION_MODES:
        raise ValueError(f"mode must be one of {sorted(_RESOLUTION_MODES)}, got {mode!r}")
    if hasattr(node, "resolution_mode"):
        node.resolution_mode = mode
    else:
        node.inputs["Resolution Mode"].default_value = _RESOLUTION_MODES[mode]


def enabled_socket(sockets, name: str):
    """
    The socket called `name` that is in use. Some nodes (Random Value in Blender 4.x) keep a
    hidden socket of the same name for each data type; only the one for the current type is
    enabled. Blender 5.x has one socket per name.
    """
    for s in sockets:
        if s.name == name and s.enabled:
            return s
    raise KeyError(f"node has no enabled socket called {name!r}")


def random_value_sockets(node: bpy.types.Node):
    """(Min, Max, Value) sockets of a Random Value node for its current data_type."""
    return (enabled_socket(node.inputs, "Min"),
            enabled_socket(node.inputs, "Max"),
            enabled_socket(node.outputs, "Value"))


def set_volume_steps(scene=None, step_rate: float = None, max_steps: int = None) -> None:
    """
    Cycles volume step settings that work in Blender 4.2 and 5.x.

    Blender 4.x always ray-marches volumes, so step_rate and max_steps take effect.
    Blender 5.x renders volumes with unbiased null scattering by default and ignores both
    unless "Biased" ray marching (scene.cycles.volume_biased) is on, so this switches it on
    whenever step settings are given. That keeps renders the same as in Blender 4.x.
    """
    sc = scene or bpy.context.scene
    cy = sc.cycles
    if hasattr(cy, "volume_biased"):
        cy.volume_biased = True
    if step_rate is not None:
        cy.volume_step_rate = float(step_rate)
    if max_steps is not None:
        cy.volume_max_steps = int(max_steps)


# ---------------------------------------------------------------------------------------------
# Compositor. Three APIs to cover:
#   4.x      scene.use_nodes + scene.node_tree, Composite output node, CompositorNodeMath / MixRGB
#   5.0-5.2  scene.compositing_node_group (a CompositorNodeTree data-block), Group Output node,
#            ShaderNodeMath / ShaderNodeMix in the compositor; scene.use_nodes does nothing
#   5.3+     as 5.0, but the scene holds a stack of compositor effects (scene.compositor_effects);
#            scene.compositing_node_group / use_nodes still work but are deprecated
# ---------------------------------------------------------------------------------------------

def _new_compositor_api(scene) -> bool:
    return not hasattr(scene, "node_tree") or "compositing_node_group" in scene.bl_rna.properties


def _quiet(fn):
    """Call fn() without Blender's DeprecationWarning for the 5.x compositor properties."""
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return fn()


def _effect(scene, name: str, create: bool):
    effects = getattr(scene, "compositor_effects", None)
    if effects is None:
        return None
    for e in effects:
        if e.name == name:
            return e
    return effects.new(name=name) if create else None


def compositor_node_tree(scene=None, name: str = "AstroCanvas Compositor") -> bpy.types.NodeTree:
    """
    An empty compositor node tree that the scene uses for F12 renders and the viewport
    compositor, in Blender 4.2 and 5.x. Any nodes already in it are removed.

    Blender 4.x: the scene's own tree (scene.node_tree), compositing switched on.
    Blender 5.x: a CompositorNodeTree called `name`, set as the scene's compositor
    (in 5.3+, as a compositor effect called `name`).
    """
    sc = scene or bpy.context.scene
    if not _new_compositor_api(sc):
        sc.use_nodes = True
        nt = sc.node_tree
    else:
        nt = bpy.data.node_groups.get(name)
        if nt is None or nt.bl_idname != "CompositorNodeTree":
            nt = bpy.data.node_groups.new(name, "CompositorNodeTree")
        eff = _effect(sc, name, create=True)
        if eff is not None:
            eff.node_group = nt
            eff.enable_for_render = eff.enable_for_preview = True
        else:
            _quiet(lambda: setattr(sc, "compositing_node_group", nt))
    for node in list(nt.nodes):
        nt.nodes.remove(node)
    return nt


def compositor_enabled(scene=None, name: str = "AstroCanvas Compositor") -> bool:
    """Whether the compositor made by compositor_node_tree(scene, name) is in use."""
    sc = scene or bpy.context.scene
    if not _new_compositor_api(sc):
        return bool(sc.use_nodes)
    eff = _effect(sc, name, create=False)
    if eff is not None:
        return bool(eff.enable_for_render)
    group = _quiet(lambda: sc.compositing_node_group)
    return group is not None and group.name == name


def set_compositor_enabled(scene=None, enabled: bool = True, name: str = "AstroCanvas Compositor") -> None:
    """Switch the compositor made by compositor_node_tree(scene, name) on or off; its nodes stay."""
    sc = scene or bpy.context.scene
    if not _new_compositor_api(sc):
        sc.use_nodes = bool(enabled)
        return
    eff = _effect(sc, name, create=False)
    if eff is not None:
        eff.enable_for_render = eff.enable_for_preview = bool(enabled)
        return
    # 5.0-5.2: scene.use_nodes does nothing any more; the scene's compositor is on when it
    # has a compositing node group, so unset the group to switch it off and set it back to switch on
    group = bpy.data.node_groups.get(name)
    if enabled and group is not None:
        _quiet(lambda: setattr(sc, "compositing_node_group", group))
    elif not enabled and compositor_enabled(sc, name):
        _quiet(lambda: setattr(sc, "compositing_node_group", None))


def compositor_math(nt: bpy.types.NodeTree) -> bpy.types.Node:
    """A Math node in a compositor tree (CompositorNodeMath in 4.x, ShaderNodeMath in 5.x)."""
    return nt.nodes.new("CompositorNodeMath" if hasattr(bpy.types, "CompositorNodeMath") else "ShaderNodeMath")


def compositor_mix(nt: bpy.types.NodeTree, blend_type: str = "MIX", factor: float = 1.0):
    """
    A colour Mix node in a compositor tree (MixRGB in 4.x, Mix in 5.x).
    Returns (node, input_a, input_b, output).
    """
    if hasattr(bpy.types, "CompositorNodeMixRGB"):
        n = nt.nodes.new("CompositorNodeMixRGB")
        n.blend_type = blend_type
        n.inputs[0].default_value = factor
        return n, n.inputs[1], n.inputs[2], n.outputs[0]
    n = nt.nodes.new("ShaderNodeMix")
    n.data_type = "RGBA"
    n.blend_type = blend_type
    by_id = {s.identifier: s for s in n.inputs}
    by_id["Factor_Float"].default_value = factor
    out = next(s for s in n.outputs if s.identifier == "Result_Color")
    return n, by_id["A_Color"], by_id["B_Color"], out


def compositor_glare(nt: bpy.types.NodeTree, image_socket, strength: float, threshold: float = 0.8,
                     kind: str = "Bloom"):
    """A Glare node ("Bloom" or "Streaks") after image_socket; returns its image output. Its settings are node
    properties in Blender 4.2 and input sockets in newer versions."""
    n = nt.nodes.new("CompositorNodeGlare")
    nt.links.new(image_socket, n.inputs["Image"])
    if "Strength" in n.inputs:
        if "Type" in n.inputs:
            n.inputs["Type"].default_value, n.inputs["Quality"].default_value = kind, "High"
        else:
            n.glare_type, n.quality = kind.upper(), "HIGH"
        n.inputs["Threshold"].default_value = threshold
        n.inputs["Strength"].default_value = strength
        n.inputs["Size"].default_value = 0.75
        if kind == "Streaks":
            n.inputs["Fade"].default_value, n.inputs["Color Modulation"].default_value = 0.88, 0.0
    else:
        n.glare_type, n.quality, n.threshold, n.size = kind.upper(), "HIGH", threshold, 8
        if kind == "Bloom":
            strength *= 0.127             # this version's bloom is 7.9 times as bright as in newer ones
        n.mix = strength - 1.0            # -1: only the image, 0: image and glow added
    return n.outputs[0]


def compositor_output(nt: bpy.types.NodeTree, image_socket) -> bpy.types.Node:
    """
    Send image_socket to the final image (and the viewer): a Composite node in 4.x, the
    node group's "Image" output in 5.x.
    """
    if hasattr(bpy.types, "CompositorNodeComposite"):
        out = nt.nodes.new("CompositorNodeComposite")
        nt.links.new(image_socket, out.inputs[0])
    else:
        if not any(s.in_out == "OUTPUT" and s.name == "Image" for s in nt.interface.items_tree
                   if s.item_type == "SOCKET"):
            nt.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
        out = nt.nodes.new("NodeGroupOutput")
        nt.links.new(image_socket, out.inputs["Image"])
    viewer = nt.nodes.new("CompositorNodeViewer")
    nt.links.new(image_socket, viewer.inputs[0])
    return out
