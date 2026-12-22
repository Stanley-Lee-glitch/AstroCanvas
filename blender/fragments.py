"""Debris fragments for particle meshes (blender.json mesh_sequence "fragments"): a Geometry
Nodes modifier that turns each particle into a few small, trailing pieces. Only the look: the
particle data (size, velocity, melt, ids) all come from the exported .h5."""
import bpy

from .compat import set_resolution_mode, random_value_sockets
from .objects import resolve_object, add_gn_modifier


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
                       rock_detail: float = 0.0,
                       rock_scale: float = 8.0,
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
    * rock: `rock_detail` > 0 dents and raises the surface of solid pieces by up to about half
      that length (Voronoi cells, `rock_scale` per unit length); melt (`melt_attr` = 1) stays smooth.
    * all random numbers are seeded by `id_attr` (particle ID), so a fragment keeps its
      shape from frame to frame even if the particle order changes.

    Points to Volume + Volume to Mesh then fuse the points into one mesh.
    Missing attributes read as 0 (no melt attribute: every fragment is treated as solid).
    transfer : point attributes (e.g. temperature) copied from the nearest piece onto the
               fragment mesh for the material.
    Returns the node group.
    """
    obj = resolve_object(obj)
    gn_mod, ng = add_gn_modifier(obj, obj.name + "_fragments")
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
    # position + piece_shift = place on the piece + a random offset per piece: the noise below is looked up
    # there, so it moves with the piece (at the plain position the shape would change as the piece flies)
    source = store(setr.outputs[0], "piece_shift",
                   vm('SUBTRACT', rnd('FLOAT_VECTOR', (-100, -100, -100), (100, 100, 100), fid, 7),
                      N.new("GeometryNodeInputPosition").outputs[0]), 'FLOAT_VECTOR')
    # source: the pieces, kept for the attribute transfer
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
        where = vm('ADD', N.new("GeometryNodeInputPosition").outputs[0], named("piece_shift", 'FLOAT_VECTOR'))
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

    if rock_detail > 0:
        # Voronoi displacement along the normal, scaled by (1 - melt): solid chunks get a rocky surface, melt
        # stays smooth. Melt and piece_shift come from the nearest point of the piece or its trail.
        near_piece = N.new("GeometryNodeSampleNearest")
        near_piece.domain = 'POINT'
        L.new(pts, near_piece.inputs["Geometry"])

        def of_piece(name, dtype):
            n = N.new("GeometryNodeSampleIndex")
            n.data_type = dtype
            n.domain = 'POINT'
            L.new(pts, n.inputs["Geometry"])
            L.new(named(name, dtype), n.inputs["Value"])
            L.new(near_piece.outputs["Index"], n.inputs["Index"])
            return n.outputs[0]

        vor = N.new("ShaderNodeTexVoronoi")
        vor.voronoi_dimensions = '3D'
        vor.feature = 'F1'
        vor.inputs["Scale"].default_value = rock_scale
        L.new(vm('ADD', N.new("GeometryNodeInputPosition").outputs[0], of_piece("piece_shift", 'FLOAT_VECTOR')),
              vor.inputs["Vector"])
        melt = m('MINIMUM', m('MAXIMUM', of_piece(melt_attr, 'FLOAT'), 0.0), 1.0)
        disp = m('MULTIPLY', m('MULTIPLY', m('SUBTRACT', vor.outputs["Distance"], 0.5), rock_detail),
                 m('SUBTRACT', 1.0, melt))
        offset = vm('SCALE', N.new("GeometryNodeInputNormal").outputs[0], scale=disp)
        rock_mv = N.new("GeometryNodeSetPosition")
        L.new(geo, rock_mv.inputs["Geometry"])
        L.new(offset, rock_mv.inputs["Offset"])
        geo = rock_mv.outputs[0]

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


