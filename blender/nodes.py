import bpy
import typing

from .compat import set_resolution_mode, random_value_sockets
from .objects import (
    resolve_object,
    duplicate_object,
    add_gn_modifer
)

def sph_point_to_volume(obj: typing.Union[str, bpy.types.Object],
                        attribute_name: str | None = None,
                        material_name: str | None = None,
                        voxel_size: float = 0.02,
                        density: float = 0.2,
                        math_multiplier: float = 0.03):

    obj = resolve_object(obj)
    species_name = obj.name
    group_name = species_name + "_volnode"
      
    if material_name is None:   
        material_name = species_name + "_volshader"  
        
    gn_mod, sph_group = add_gn_modifer(obj, group_name) 

    # Interface
    geometry_socket = sph_group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    geometry_socket.attribute_domain = 'POINT'

    geometry_socket_1 = sph_group.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    geometry_socket_1.attribute_domain = 'POINT'

    # Nodes
    group_input = sph_group.nodes.new("NodeGroupInput")
    group_input.name = "Group Input"

    group_output = sph_group.nodes.new("NodeGroupOutput")
    group_output.name = "Group Output"
    group_output.is_active_output = True

    points_to_volume = sph_group.nodes.new("GeometryNodePointsToVolume")
    set_resolution_mode(points_to_volume, 'VOXEL_SIZE')
    points_to_volume.inputs["Density"].default_value = density
    points_to_volume.inputs["Voxel Size"].default_value = voxel_size

    set_material = sph_group.nodes.new("GeometryNodeSetMaterial")
    set_material.name = "Set Material"
    set_material.inputs["Selection"].default_value = True
    
    if material_name in bpy.data.materials:
        set_material.inputs["Material"].default_value = bpy.data.materials[material_name]
    else:
        raise ValueError(f"Material '{material_name}' not found in bpy.data.materials.")


    # Set locations
    sph_group.nodes["Group Input"].location = (-350.0, 50.0)
    sph_group.nodes["Group Output"].location = (450.0, 100.0)
    sph_group.nodes["Points to Volume"].location = (-100.0, 100.0)
    sph_group.nodes["Set Material"].location = (200.0, 100.0)

    # Links
    sph_group.links.new(group_input.outputs[0], points_to_volume.inputs["Points"])
    sph_group.links.new(set_material.outputs[0], group_output.inputs[0])
    sph_group.links.new(points_to_volume.outputs[0], set_material.inputs["Geometry"])

    if attribute_name is not None:
        named_attr_radius = sph_group.nodes.new("GeometryNodeInputNamedAttribute")
        named_attr_radius.name = "Radius Attribute"
        named_attr_radius.data_type = 'FLOAT'
        named_attr_radius.inputs["Name"].default_value = attribute_name

        math_radius = sph_group.nodes.new("ShaderNodeMath")
        math_radius.name = "Math Radius"
        math_radius.operation = 'MULTIPLY'
        math_radius.use_clamp = False
        math_radius.inputs[1].default_value = math_multiplier

        sph_group.links.new(named_attr_radius.outputs["Attribute"], math_radius.inputs[0])
        sph_group.links.new(math_radius.outputs[0], points_to_volume.inputs["Radius"])

        named_attr_radius.location = (-500.0, -100.0)
        math_radius.location = (-300.0, -50.0)
    
    
    
    return sph_group


def sph_point_to_mesh(obj, 
                      radius_attr: str = None, 
                      material_name: str = None, 
                      voxel_size: float = 0.3, 
                      density: float = 1.0, 
                      radius_multiplier: float = 1.1):
    """ 
    Create a modifer with GN node group that converts point to mesh with material. 

    Args: 
        group_name: Name of node group
        radius_attr: Named attribute used for radius scaling
        material_name: Name of material to assign
        voxel_size: Voxel size for Points to Volume and Volume to Mesh
        density: Density input for Points to Volume
        radius_multiplier: Multiply radius by this factor

    Returns: 
        bpy.types.NodeTree: The created node group
    """ 
    obj = resolve_object(obj) 
    species_name = obj.name 
    group_name = species_name + '_meshnode' 


    if material_name is None: 
        material_name = species_name + '_meshshader' 

    gn_mod, gn_group = add_gn_modifer(obj, group_name) 

    # Interface 
    geometry_socket = gn_group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry') 
    geometry_socket.attribute_domain = 'POINT' 
    geometry_socket_1 = gn_group.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry') 
    geometry_socket_1.attribute_domain = 'POINT' 

    # Nodes 
    group_input = gn_group.nodes.new("NodeGroupInput") 
    group_input.name = "Group Input" 
    group_output = gn_group.nodes.new("NodeGroupOutput") 
    group_output.name = "Group Output" 
    group_output.is_active_output = True 

    points_to_volume = gn_group.nodes.new("GeometryNodePointsToVolume") 
    points_to_volume.name = "Points to Volume" 
    set_resolution_mode(points_to_volume, 'VOXEL_SIZE')
    points_to_volume.inputs["Density"].default_value = density
    points_to_volume.inputs["Voxel Size"].default_value = voxel_size

    volume_to_mesh = gn_group.nodes.new("GeometryNodeVolumeToMesh") 
    volume_to_mesh.name = "Volume to Mesh" 
    set_resolution_mode(volume_to_mesh, 'VOXEL_SIZE')
    volume_to_mesh.inputs["Voxel Size"].default_value = voxel_size
    volume_to_mesh.inputs["Threshold"].default_value = 0.01
    volume_to_mesh.inputs["Adaptivity"].default_value = 0.0267

    set_shade = gn_group.nodes.new("GeometryNodeSetShadeSmooth") 
    set_shade.name = "Set Shade Smooth" 
    set_shade.domain = 'FACE' 
    set_shade.inputs["Selection"].default_value = True
    set_shade.inputs["Shade Smooth"].default_value = True

    set_material = gn_group.nodes.new("GeometryNodeSetMaterial") 
    set_material.name = "Set Material" 
    set_material.inputs["Selection"].default_value = True
    if material_name and material_name in bpy.data.materials: 
        set_material.inputs["Material"].default_value = bpy.data.materials[material_name] 

    # Links 
    gn_group.links.new(group_input.outputs[0], points_to_volume.inputs["Points"])
    gn_group.links.new(points_to_volume.outputs[0], volume_to_mesh.inputs["Volume"])
    gn_group.links.new(volume_to_mesh.outputs[0], set_shade.inputs[0])          # "Geometry" (4.x) / "Mesh" (5.x)
    gn_group.links.new(set_shade.outputs[0], set_material.inputs["Geometry"])
    gn_group.links.new(set_material.outputs[0], group_output.inputs[0]) 

    # Locations 
    group_input.location = (-600, 0) 
    group_output.location = (600, 0) 
    points_to_volume.location = (-300, 0) 
    volume_to_mesh.location = (0, 0) 
    set_shade.location = (300, 0) 
    set_material.location = (450, 0) 

    if radius_attr is not None: 
        named_attr = gn_group.nodes.new("GeometryNodeInputNamedAttribute") 
        named_attr.name = "Radius Attribute" 
        named_attr.data_type = 'FLOAT' 
        named_attr.inputs["Name"].default_value = radius_attr

        math_node = gn_group.nodes.new("ShaderNodeMath") 
        math_node.name = "Math Multiply" 
        math_node.operation = 'MULTIPLY' 
        math_node.inputs[1].default_value = radius_multiplier 

        gn_group.links.new(named_attr.outputs["Attribute"], math_node.inputs[0])
        gn_group.links.new(math_node.outputs[0], points_to_volume.inputs["Radius"])

        named_attr.location = (-450, -100) 
        math_node.location = (-150, -100)



def particle_fragments(obj,
                       material=None,
                       radius_attr: str = "kernel",
                       velocity_attr: str = "vel",
                       id_attr: str = "pid",
                       melt_attr: str = "melt",
                       radius_scale: float = 0.35,
                       size_spread: float = 1.3,
                       max_pieces: int = 3,
                       trail_time: float = 0.0,
                       trail_samples: int = 4,
                       solid_stretch: float = 0.2,
                       curl: float = 0.35,
                       voxel_size: float = 0.08,
                       wiggle: float = 0.3,
                       seed: int = 0,
                       transfer: tuple = ()):
    """
    Geometry Nodes modifier that turns scattered particles (vertices of `obj`) into small
    fragments, the look of the debris in SPH impact renders. An SPH particle is a parcel of
    material, not a rock, so the shape is made up, but every part of it follows the particle:

    * size: the parcel's volume, radius_scale x `radius_attr` (smoothing length). It breaks
      into 1..max_pieces pieces that share that volume (radius / n^(1/3)), with heavy-tailed
      sizes radius x (0.5 + size_spread x u^3): mostly small bits, a few big ones.
    * elongation: each piece drags a tapered trail back along -`velocity_attr` x trail_time,
      so faster debris is longer. Molten material (`melt_attr` = 1) stretches into filaments;
      solid material (0) only to solid_stretch of that, so it stays a chunk. Per piece the
      length varies 25-100%.
    * curl: each trail bends sideways by up to `curl` x its length, in its own random
      direction; `wiggle` adds a small noise roughness that differs per piece.
    * all random numbers are seeded by `id_attr` (particle ID), so a fragment keeps its
      shape from frame to frame even if the particle order changes.

    Points to Volume + Volume to Mesh then fuse the points into one mesh.
    Missing attributes read as 0 (no melt attribute: every fragment is treated as solid).
    transfer : point attributes (e.g. temperature) copied from the nearest piece onto the
               fragment mesh for the material.
    Returns the node group.
    """
    obj = resolve_object(obj)
    gn_mod, ng = add_gn_modifer(obj, obj.name + "_fragments")
    ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    N, L = ng.nodes, ng.links
    gi, go = N.new("NodeGroupInput"), N.new("NodeGroupOutput")

    def link(value, socket):
        if hasattr(value, "is_linked") or hasattr(value, "node"):
            L.new(value, socket)
        else:
            socket.default_value = value

    def named(name, dtype='FLOAT'):
        n = N.new("GeometryNodeInputNamedAttribute")
        n.data_type = dtype
        n.inputs["Name"].default_value = name
        return n.outputs["Attribute"]

    def m(op, a, b=0.0, c=0.0):
        n = N.new("ShaderNodeMath")
        n.operation = op
        for s, v in zip(n.inputs, (a, b, c)):
            link(v, s)
        return n.outputs[0]

    def vm(op, a, b=None, scale=None):
        n = N.new("ShaderNodeVectorMath")
        n.operation = op
        link(a, n.inputs[0])
        if b is not None:
            link(b, n.inputs[1])
        if scale is not None:
            link(scale, n.inputs["Scale"])
        return n.outputs["Value" if op in ('LENGTH', 'DOT_PRODUCT') else "Vector"]

    def rnd(kind, lo, hi, ident, s):
        n = N.new("FunctionNodeRandomValue")
        n.data_type = kind
        lo_in, hi_in, out = random_value_sockets(n)     # socket layout differs in 4.x and 5.x
        lo_in.default_value, hi_in.default_value = lo, hi
        L.new(ident, n.inputs["ID"])
        n.inputs["Seed"].default_value = seed + s
        return out

    def store(geo, name, value, dtype='FLOAT'):
        n = N.new("GeometryNodeStoreNamedAttribute")
        n.data_type = dtype
        n.inputs["Name"].default_value = name
        L.new(geo, n.inputs["Geometry"])
        L.new(value, n.inputs["Value"])
        return n.outputs[0]

    # --- pieces: each particle splits into 1..max_pieces bits sharing its volume
    points = N.new("GeometryNodeMeshToPoints")
    L.new(gi.outputs[0], points.inputs["Mesh"])
    count = rnd('INT', 1, max(1, int(max_pieces)), named(id_attr, 'INT'), 1)
    split = N.new("GeometryNodeDuplicateElements")
    split.domain = 'POINT'
    L.new(points.outputs[0], split.inputs["Geometry"])
    L.new(count, split.inputs["Amount"])
    frag_id = m('MULTIPLY_ADD', named(id_attr), 8.0, split.outputs["Duplicate Index"])
    geo = store(split.outputs["Geometry"], "frag_id", frag_id, 'INT')
    fid = named("frag_id", 'INT')
    n_pieces = rnd('INT', 1, max(1, int(max_pieces)), named(id_attr, 'INT'), 1)    # same draw as count
    base = m('MULTIPLY', named(radius_attr), radius_scale)
    u = rnd('FLOAT', 0.0, 1.0, fid, 2)
    size = m('MULTIPLY', base, m('MULTIPLY_ADD', m('POWER', u, 3.0), size_spread, 0.5))
    size = m('DIVIDE', size, m('POWER', n_pieces, 1.0 / 3.0))
    spread = m('MULTIPLY', base, m('MINIMUM', m('SUBTRACT', n_pieces, 1.0), 1.0))  # no offset for a single piece
    move = N.new("GeometryNodeSetPosition")
    L.new(geo, move.inputs["Geometry"])
    L.new(vm('SCALE', rnd('FLOAT_VECTOR', (-1, -1, -1), (1, 1, 1), fid, 3), scale=spread), move.inputs["Offset"])
    setr = N.new("GeometryNodeSetPointRadius")
    L.new(move.outputs[0], setr.inputs["Points"])
    L.new(size, setr.inputs["Radius"])
    source = setr.outputs[0]                 # the pieces, kept for the attribute transfer
    pts = source

    if trail_time > 0 and trail_samples > 0:
        # copy k = 1..n of a piece sits at -v t f (k/n) + bend (k/n)^2, radius x (1 - 0.75 k/n)
        dup = N.new("GeometryNodeDuplicateElements")
        dup.domain = 'POINT'
        dup.inputs["Amount"].default_value = int(trail_samples)
        L.new(source, dup.inputs["Geometry"])
        frac = m('MULTIPLY_ADD', dup.outputs["Duplicate Index"], 1.0 / trail_samples, 1.0 / trail_samples)
        stretch = m('MULTIPLY_ADD', m('MINIMUM', m('MAXIMUM', named(melt_attr), 0.0), 1.0),
                    1.0 - solid_stretch, solid_stretch)
        t = m('MULTIPLY', m('MULTIPLY', rnd('FLOAT', 0.25, 1.0, fid, 4), stretch), trail_time)   # seconds of motion
        vel = named(velocity_attr, 'FLOAT_VECTOR')
        back = vm('SCALE', vel, scale=m('MULTIPLY', m('MULTIPLY', t, frac), -1.0))
        side = vm('NORMALIZE', vm('CROSS_PRODUCT', vel, rnd('FLOAT_VECTOR', (-1, -1, -1), (1, 1, 1), fid, 5)))
        bend_len = m('MULTIPLY', m('MULTIPLY', vm('LENGTH', vel), t), rnd('FLOAT', -curl, curl, fid, 6))
        bend = vm('SCALE', side, scale=m('MULTIPLY', bend_len, m('MULTIPLY', frac, frac)))
        mv = N.new("GeometryNodeSetPosition")
        L.new(dup.outputs["Geometry"], mv.inputs["Geometry"])
        L.new(vm('ADD', back, bend), mv.inputs["Offset"])
        setr2 = N.new("GeometryNodeSetPointRadius")
        L.new(mv.outputs[0], setr2.inputs["Points"])
        L.new(m('MULTIPLY', named("radius"), m('MULTIPLY_ADD', frac, -0.75, 1.0)), setr2.inputs["Radius"])
        join = N.new("GeometryNodeJoinGeometry")
        L.new(setr2.outputs[0], join.inputs[0])
        L.new(source, join.inputs[0])
        pts = join.outputs[0]

    if wiggle > 0:
        # noise roughness; the noise is looked up at a random place per piece, so pieces differ
        noise = N.new("ShaderNodeTexNoise")
        noise.noise_dimensions = '3D'
        noise.inputs["Scale"].default_value = 1.5
        noise.inputs["Detail"].default_value = 2.0
        where = vm('ADD', N.new("GeometryNodeInputPosition").outputs[0],
                   rnd('FLOAT_VECTOR', (-100, -100, -100), (100, 100, 100), named("frag_id", 'INT'), 7))
        L.new(where, noise.inputs["Vector"])
        amp = vm('SCALE', vm('SUBTRACT', noise.outputs["Color"], (0.5, 0.5, 0.5)), scale=2.0 * wiggle)
        bend2 = N.new("GeometryNodeSetPosition")
        L.new(pts, bend2.inputs["Geometry"])
        L.new(amp, bend2.inputs["Offset"])
        pts = bend2.outputs[0]

    p2v = N.new("GeometryNodePointsToVolume")
    set_resolution_mode(p2v, 'VOXEL_SIZE')
    p2v.inputs["Density"].default_value = 1.0
    p2v.inputs["Voxel Size"].default_value = voxel_size
    L.new(pts, p2v.inputs["Points"])
    L.new(named("radius", 'FLOAT'), p2v.inputs["Radius"])
    v2m = N.new("GeometryNodeVolumeToMesh")
    set_resolution_mode(v2m, 'GRID')
    v2m.inputs["Threshold"].default_value = 0.3
    v2m.inputs["Adaptivity"].default_value = 0.0
    L.new(p2v.outputs[0], v2m.inputs["Volume"])
    geo = v2m.outputs[0]

    for name in transfer:
        near = N.new("GeometryNodeSampleNearest")
        near.domain = 'POINT'
        L.new(source, near.inputs["Geometry"])
        val = N.new("GeometryNodeSampleIndex")
        val.data_type = 'FLOAT'
        val.domain = 'POINT'
        L.new(source, val.inputs["Geometry"])
        L.new(named(name, 'FLOAT'), val.inputs["Value"])
        L.new(near.outputs["Index"], val.inputs["Index"])
        store = N.new("GeometryNodeStoreNamedAttribute")
        store.data_type = 'FLOAT'
        store.inputs["Name"].default_value = name
        L.new(geo, store.inputs["Geometry"])
        L.new(val.outputs[0], store.inputs["Value"])
        geo = store.outputs[0]

    smooth = N.new("GeometryNodeSetShadeSmooth")
    L.new(geo, smooth.inputs[0])
    setmat = N.new("GeometryNodeSetMaterial")
    L.new(smooth.outputs[0], setmat.inputs["Geometry"])
    if material is not None:
        setmat.inputs["Material"].default_value = material if isinstance(material, bpy.types.Material) \
            else bpy.data.materials[material]
    L.new(setmat.outputs[0], go.inputs[0])
    return ng

def select(
    obj,
    new_object_name: str,
    mode: str = "attribute",  # "attribute" or "proximity"
    attribute_name: str = None,
    compare_value: float = None,
    operation: str = "GREATER",  # GREATER, LESS, EQUAL, NOT_EQUAL
    target_obj = None,
    target_element: str = 'POINTS',  # 'POINTS', 'EDGES', 'FACES' for mesh
    distance: float = 1.0,
):
    """ 
    Add a Geometry Nodes modifier that selects points based on attribute or proximity. 
    """
    obj = resolve_object(obj)
    new_obj = duplicate_object(obj, new_object_name)
    mod_name = new_object_name

    gn_mod, gn_group = add_gn_modifer(new_obj, mod_name)

    # Group Input / Output
    group_input = gn_group.nodes.new("NodeGroupInput")
    group_input.name = "Group Input"
    group_output = gn_group.nodes.new("NodeGroupOutput")
    group_output.name = "Group Output"

    # Add input/output sockets
    geo_in = gn_group.interface.new_socket(
        name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    geo_out = gn_group.interface.new_socket(
        name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')

    # Seperate Geometry node (selection gate)
    separate_geo = gn_group.nodes.new("GeometryNodeSeparateGeometry")
    separate_geo.domain = 'POINT'

    # Link
    gn_group.links.new(group_input.outputs[0], separate_geo.inputs["Geometry"])
    gn_group.links.new(separate_geo.outputs["Selection"], group_output.inputs[0])

    # --- Simple attribute selection ---
    if mode == "attribute":
        if attribute_name is None or compare_value is None:
            raise ValueError("attribute_name and compare_value required for 'attribute' mode")

        attr_node = gn_group.nodes.new("GeometryNodeInputNamedAttribute")
        attr_node.name = "Attribute Input"
        attr_node.data_type = 'FLOAT'
        attr_node.inputs["Name"].default_value = attribute_name

        compare_node = gn_group.nodes.new("ShaderNodeMath")
        compare_node.name = "Compare"
        compare_node.inputs[1].default_value = compare_value
        op_map = {
            "GREATER": 'GREATER_THAN',
            "LESS": 'LESS_THAN',
            "EQUAL": 'EQUAL',
            "NOT_EQUAL": 'NOT_EQUAL'
        }
        compare_node.operation = op_map.get(operation.upper(), 'GREATER_THAN')

        # Link attribute → compare → selection
        gn_group.links.new(attr_node.outputs["Attribute"], compare_node.inputs[0])
        gn_group.links.new(compare_node.outputs[0], separate_geo.inputs["Selection"])

        # Layout
        group_input.location = (-400, 0)
        attr_node.location = (-200, 0)
        compare_node.location = (0, 0)
        separate_geo.location = (200, 0)
        group_output.location = (400, 0)

    # --- Advanced proximity selection ---
    elif mode == "proximity":
        if target_obj is None:
            raise ValueError("target_obj required for 'proximity' mode")
        target_obj = resolve_object(target_obj)

        # Object info node
        object_info_node = gn_group.nodes.new("GeometryNodeObjectInfo")
        object_info_node.name = "Object Info"
        object_info_node.transform_space = 'RELATIVE'
        object_info_node.inputs["Object"].default_value = target_obj

        # Proximity node
        proximity_node = gn_group.nodes.new("GeometryNodeProximity")
        proximity_node.name = "Proximity"

        if target_element not in ('POINTS', 'EDGES', 'FACES'):
            raise ValueError("target_element must be 'POINTS', 'EDGES', 'FACES'")

        proximity_node.target_element = target_element

        compare_node = gn_group.nodes.new("ShaderNodeMath")
        compare_node.name = "Distance Compare"
        compare_node.operation = 'LESS_THAN'
        compare_node.inputs[1].default_value = distance

        # Link proximity → compare → delete
        gn_group.links.new(object_info_node.outputs["Geometry"], proximity_node.inputs[0])   # "Target" (4.x) / "Geometry" (5.x)
        gn_group.links.new(proximity_node.outputs["Distance"], compare_node.inputs[0])
        gn_group.links.new(compare_node.outputs[0], separate_geo.inputs["Selection"])

        # Layout
        group_input.location = (-400, 0)
        object_info_node.location = (-400, -200)
        proximity_node.location = (-200, -100)
        compare_node.location = (0, -100)
        separate_geo.location = (200, 0)
        group_output.location = (400, 0)

    else:
        raise ValueError("mode must be 'attribute' or 'proximity'")

    return new_obj



