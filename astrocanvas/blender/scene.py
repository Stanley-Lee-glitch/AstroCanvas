"""
Build a Blender scene from a blender.json settings file.

Each example has two JSON files:
    pipeline.json   backend: snapshots -> Output/ (VDB, HDF5) + Output/sequence.json
    blender.json    how Output/ looks: objects and materials, camera, lights, render. The web page reads it
                    too, plus an "html" block (titles, view buttons, ...) that Blender ignores

blender.json is read by one shared script, blender_scene.py next to this file:

    astrocanvas render blender.json [--frames 0:28] [--set key=value ...]

or open the example's .blend (blender_scene.py is in its Scripting tab) and press Run Script.

Layout of blender.json (every block optional except "objects"):

    {
      "output": "Output",                       folder with sequence.json (relative to blender.json)
      "frames": {"start": 0, "end": null},      exported frames to import
      "camera":  {"type": "look_at" | "orbit" | "views", ...},
      "objects": {"<name>": {"type": "volume" | "mesh_sequence" | "glass_bands" | "field_lines", ...}},
      "palettes": {"<name>": {"range": [lo, hi], "stops": [[pos, [r, g, b]], ...]}},
      "lights":  [{"type": "SUN", "energy": 2, "color": [1, 1, 1], "angle": 0.1, "rotation_deg": [40, 0, -40]}],
      "world":   {"color": [0, 0, 0, 1], "strength": 0, "stars": 0},
      "render":  {"engine": "CYCLES", "samples": 32, ...},
      "look":    "cinematic",                   optional: use the settings in looks.cinematic on top of the ones above
      "looks":   {"cinematic": {"objects": {...}, "lights": [...], "render": {...}}}
    }

Keys starting with "_" are comments.
`astrocanvas render --describe` (or describe() here) lists every type and its options.
"""
import copy
import json
import math
import os

import bpy
from mathutils import Vector

from .material import _math


# --------------------------------------------------------------------------------------------
# reading the file
# --------------------------------------------------------------------------------------------
def _strip_comments(node):
    if isinstance(node, dict):
        return {k: _strip_comments(v) for k, v in node.items() if not k.startswith("_")}
    if isinstance(node, list):
        return [_strip_comments(v) for v in node]
    return node


def apply_set(cfg: dict, assignment: str) -> dict:
    """key.sub=value (value read as JSON when it parses, else a string); list items by index."""
    key, eq, raw = assignment.partition("=")
    if not key or not eq:
        raise ValueError(f"--set needs key=value, got {assignment!r}")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = raw
    parts = key.split(".")
    node = cfg
    for p in parts[:-1]:
        node = node[int(p)] if isinstance(node, list) else node.setdefault(p, {})
    if isinstance(node, list):
        node[int(parts[-1])] = value
    else:
        node[parts[-1]] = value
    return cfg


def apply_look(cfg: dict) -> dict:
    """The settings with the block looks.<look> on top (dicts are merged, other values replaced; a
    material of another type replaces the whole material). No "look" or null: as they are."""
    look = cfg.get("look")
    if not look:
        return cfg
    if look not in cfg.get("looks", {}):
        raise ValueError(f"look {look!r} is not in blender.json 'looks' {sorted(cfg.get('looks', {}))}")

    def merge(base, top):
        if not (isinstance(base, dict) and isinstance(top, dict)) or top.get("type", base.get("type")) != base.get("type"):
            return copy.deepcopy(top)
        return {**base, **{k: merge(base.get(k), v) for k, v in top.items()}}
    return merge(cfg, cfg["looks"][look])


def load_config(path: str, sets=()) -> dict:
    with open(path) as fh:
        cfg = _strip_comments(json.load(fh))
    for s in sets:                              # first which look, then its settings
        if s.partition("=")[0] == "look":
            apply_set(cfg, s)
    cfg = apply_look(cfg)
    for s in sets:
        apply_set(cfg, s)
    cfg["_dir"] = os.path.dirname(os.path.abspath(path))
    return cfg


class Context:
    """What the builders share: the config, the frame range and results."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.dir = cfg["_dir"]
        self.output = os.path.join(self.dir, cfg.get("output", "Output"))
        frames = cfg.get("frames", {})
        self.frame_start = int(frames.get("start", 0))
        self.frame_end = None if frames.get("end") is None else int(frames["end"])
        self.fade = None            # set by a "views" camera; volumes with "fade": "camera" use it
        self.frame_fade = None
        self.objects = {}           # name -> what its builder returned
        self.glass = None           # the glass_bands object, if any (rendered by render_frames)
        self._h5_cache = {}

    def path(self, rel):
        return rel if os.path.isabs(rel) else os.path.join(self.dir, rel)

    def palette(self, spec):
        if isinstance(spec, str):
            try:
                spec = self.cfg["palettes"][spec]
            except KeyError:
                raise ValueError(f"palette {spec!r} is not in blender.json 'palettes'") from None
        return spec


# --------------------------------------------------------------------------------------------
# scene basics: clear, camera, world
# --------------------------------------------------------------------------------------------
def clear_scene():
    """Remove every object, collection and unused data block, but keep the open .blend (and its
    script), so blender.json can be run again from the Scripting tab."""
    from .mesh import remove_existing_handler
    from .dust import remove_handlers
    remove_handlers()
    set_bloom(0)
    for obj in list(bpy.data.objects):
        remove_existing_handler(obj.name)
        bpy.data.objects.remove(obj, do_unlink=True)
    for col in list(bpy.data.collections):
        bpy.data.collections.remove(col)
    vl = bpy.context.view_layer
    vl.active_layer_collection = vl.layer_collection
    blocks = [bpy.data.materials, bpy.data.meshes, bpy.data.volumes, bpy.data.lights,
              bpy.data.cameras, bpy.data.curves]
    if hasattr(bpy.data, "pointclouds"):
        blocks.append(bpy.data.pointclouds)
    for ids in blocks:
        for block in list(ids):
            if block.users == 0:
                ids.remove(block)


def set_camera(location, look_at, lens=50.0):
    """The scene camera at `location`, looking at `look_at`."""
    sc = bpy.context.scene
    cam = sc.camera
    if cam is None:
        cam = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
        sc.collection.objects.link(cam)
        sc.camera = cam
    direction = Vector(look_at) - Vector(location)
    if direction.length == 0:
        raise ValueError("camera location must differ from look_at")
    cam.location = location
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    cam.data.lens = lens
    cam.data.clip_start, cam.data.clip_end = 0.1, 10000.0
    return cam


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


# --------------------------------------------------------------------------------------------
# camera
# --------------------------------------------------------------------------------------------
def _camera_look_at(ctx, c):
    """Fixed camera at `location` looking at `look_at` (or `target`). Options: location, look_at, target, lens, fov."""
    target = c.get("look_at", c.get("target", (0, 0, 0)))
    cam = set_camera(tuple(c.get("location", (0, 0, 10))), tuple(target), c.get("lens", 50))
    _camera_clip(cam, c)


def _camera_orbit(ctx, c):
    """Camera on a sphere around target: dist, elev (deg above the xy plane), az (deg from +x)."""
    target = Vector(c.get("target", (0, 0, 0)))
    el, az = math.radians(c.get("elev", 30.0)), math.radians(c.get("az", 0.0))
    eye = target + c.get("dist", 10.0) * Vector((math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)))
    cam = set_camera(tuple(eye), tuple(target), c.get("lens", 50))
    _camera_clip(cam, c)


def _camera_views(ctx, c):
    """Named views {name: [distance, [fade r0, r1]]} along `direction`; view "track" follows the
    collapsing core from view `far` to view `near`, along the track the pipeline wrote into sequence.json
    ("camera_track", automatic from the data); form_value / zoom_snapshots / smooth_snapshots here override it.
    With no views, far, near, keyframes or fly-in setting (or with track "auto") the camera follows the
    automatic one instead ("auto_camera" in sequence.json); `zoom` multiplies its distance (2 = twice as far).
    If `keyframes` is given, keyframes the camera along those explicit viewer-style keyframes instead
    (fade_ratio: fade radius / camera distance for keyframes that give a distance, default 0.3)."""
    from .camera import setup_core_tracking_camera, setup_keyframe_camera
    from ..backend.calculate.camera_path import read_camera_track, TRACK_KEYS
    raw_views = c.get("views") or {}
    views = {
        k: (float(v[0]), tuple(v[1])) if isinstance(v, (list, tuple)) else (float(v), (float(v) * 0.3 * 0.46, float(v) * 0.3))
        for k, v in raw_views.items()
    }
    direction = tuple(c.get("direction", (1.0, 0.75, 0.6)))
    auto = _auto_camera(ctx, c)
    if c.get("keyframes"):
        set_camera((10.0, 0, 0), (0, 0, 0))
        try:
            tr = read_camera_track(ctx.output, {k: c[k] for k in TRACK_KEYS if k in c})
        except FileNotFoundError:
            tr = {}
        cores = {f: t["target"] for f, t in (auto or (tr or {}).get("frames", {})).items()}
        ctx.frame_fade = setup_keyframe_camera(c["keyframes"], views=views, cores=cores, direction=direction,
                                               fade_ratio=float(c.get("fade_ratio", 0.3)))
        first_f = min(ctx.frame_fade)
        ctx.fade = ctx.frame_fade[first_f][1]
        _camera_clip(bpy.context.scene.camera, c)
        return
    view = c.get("view", "track")
    if view == "track" and auto:
        from ..backend.calculate.auto_camera import camera_distance
        set_camera((10.0, 0, 0), (0, 0, 0))
        _camera_clip(bpy.context.scene.camera, dict(c, fov=c.get("fov", 35)))
        zoom = float(c.get("zoom", 1.0))
        track = {f: {"center": t["target"], "progress": 0.0, "distance": zoom * camera_distance(t["view"], c.get("fov") or 35)}
                 for f, t in auto.items()}
        ctx.frame_fade = setup_core_tracking_camera(track, direction=direction, fade_ratio=float(c.get("fade_ratio", 0.3)))
        ctx.fade = ctx.frame_fade[min(ctx.frame_fade)][1]
        return
    if view == "track":
        if not views:
            raise ValueError("camera: no automatic camera in sequence.json (run the pipeline again), so camera.views is needed")
        far, near = views[c.get("far", "full")], views[c.get("near", "inner")]
        set_camera((far[0], 0, 0), (0, 0, 0))
        tr = read_camera_track(ctx.output, {k: c[k] for k in TRACK_KEYS if k in c})
        if not tr:
            print(f"Warning: no camera track in {ctx.output}/sequence.json (needs an AMR \"levels\" volume export)")
        track = {f: {"center": t["target"], "progress": t["progress"]} for f, t in tr.get("frames", {}).items()}
        ctx.frame_fade = setup_core_tracking_camera(track, far=far, near=near, direction=direction)
        ctx.fade = far[1]
    else:
        if view not in views:
            raise ValueError(f"camera view {view!r}: use track or one of {sorted(views)}")
        dist, ctx.fade = views[view]
        cam = Vector(direction).normalized() * dist
        set_camera(tuple(cam), (0, 0, 0))
        bpy.context.scene.camera.data.clip_start = dist * 1e-3
    _camera_clip(bpy.context.scene.camera, c)


def _auto_camera(ctx, c):
    """{frame: {"target", "view"}} of the automatic camera, or {} when blender.json sets the camera by hand."""
    from ..backend.calculate.auto_camera import camera_mode
    path = os.path.join(ctx.output, "sequence.json")
    if camera_mode(c) != "auto" or not os.path.exists(path):
        return {}
    with open(path) as fh:
        frames = (json.load(fh).get("auto_camera") or {}).get("frames") or {}
    return {int(f): t for f, t in frames.items()}


def _camera_clip(cam, c):
    if "fov" in c and c["fov"] is not None:
        from .camera import apply_vertical_fov
        apply_vertical_fov(cam, c["fov"])
    elif "lens" in c:
        cam.data.lens = c["lens"]
    if "clip_start" in c:
        cam.data.clip_start = c["clip_start"]
    if "clip_end" in c:
        cam.data.clip_end = c["clip_end"]


CAMERAS = {"look_at": _camera_look_at, "orbit": _camera_orbit, "views": _camera_views}


# --------------------------------------------------------------------------------------------
# materials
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
    ramp.color_ramp.interpolation = pal.get("interpolation", "B_SPLINE")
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


def _speckle(nt, scale):
    """Noise factor on the glow; scale 0: none."""
    if not scale:
        return 1.0
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = scale
    noise.inputs["Detail"].default_value = 8
    return _math(nt, "ADD", _math(nt, "MULTIPLY", _math(nt, "POWER", noise.outputs["Fac"], 3.0), 4.0), 0.15)


def material_glow_surface(ctx, m, name):
    """Principled surface coloured (and glowing ~ t^2) by a palette on one attribute. With `melt`:
    roughness and glow go from the solid to the melt values as that attribute goes 0 -> 1.
    Options: attribute, log10, palette, melt, solid_glow, melt_glow (or glow), rough_solid,
    rough_melt (or roughness), specular, speckle_scale."""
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
                      _math(nt, "ADD", _math(nt, "MULTIPLY", melt, m.get("melt_glow", 4.0)), m.get("solid_glow", 1.5)))
        speckle = _speckle(nt, m.get("speckle_scale", 30.0))
    else:
        bsdf.inputs["Roughness"].default_value = m.get("roughness", 0.5)
        bsdf.inputs["Specular IOR Level"].default_value = m.get("specular", 0.2)
        speckle = _speckle(nt, m.get("speckle_scale", 60.0))
        glow = _math(nt, "MULTIPLY", _math(nt, "POWER", t, 2.0), m.get("glow", 1.0))
    nt.links.new(_math(nt, "MULTIPLY", glow, speckle), bsdf.inputs["Emission Strength"])
    return mat


def material_glow_gas(ctx, m, name):
    """Principled volume: density = sum of grids x weights, emission coloured by a palette and
    ~ density x glow x t^2. Options: densities {grid: weight}, glow (per unit density), color,
    attribute, log10, palette."""
    mat, nt = _new_material(m.get("name", name))
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    pv = nt.nodes.new("ShaderNodeVolumePrincipled")
    grids = [(_attr(nt, g).outputs["Fac"], w) for g, w in m["densities"].items()]
    t, col = _palette(nt, _value_attr(nt, m), ctx.palette(m["palette"]))
    density = None
    for g, w in grids:
        term = _math(nt, "MULTIPLY", g, w)
        density = term if density is None else _math(nt, "ADD", density, term)
    nt.links.new(density, pv.inputs["Density"])
    pv.inputs["Color"].default_value = (*m.get("color", (0.25, 0.08, 0.02))[:3], 1)
    nt.links.new(col, pv.inputs["Emission Color"])
    glow = _math(nt, "MULTIPLY", _math(nt, "MULTIPLY", density, m.get("glow", 4.0)), _math(nt, "POWER", t, 2.0))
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
    fade = m.get("fade", "camera")
    frame_fade = None
    if fade == "camera":
        fade, frame_fade = ctx.fade, ctx.frame_fade
    kw = {k: m[k] for k in ("absorption", "fade_center") if k in m}
    if "blend" in m:
        kw["blend"] = tuple(m["blend"])
    return amr_level_band_material(b["bands"], fade=None if fade is None else tuple(fade),
                                   frame_fade=frame_fade, **kw)


def material_lit_dust(ctx, m, name):
    """Gas as dust, lit by a star at the core and by the lights. Only for volume objects. Options: field, res, detail,
    opacity, contrast, max_opacity, color, extinction, anisotropy, edge, glow, glow_color, glow_contrast, glow_max,
    glow_radius, star {power, color, size, hole, density} or null."""
    from .dust import dust_material, options
    return dust_material(m.get("name", f"{name}_dust"), options(m))


MATERIALS = {"glow_surface": material_glow_surface, "glow_gas": material_glow_gas,
             "amr_level_bands": material_amr_level_bands, "lit_dust": material_lit_dust}


def make_material(ctx, m, name):
    if m is None:
        return None
    if m.get("type") not in MATERIALS:
        raise ValueError(f"{name}: material type {m.get('type')!r}, use one of {sorted(MATERIALS)}")
    return MATERIALS[m["type"]](ctx, m, name)


# --------------------------------------------------------------------------------------------
# objects
# --------------------------------------------------------------------------------------------
def _frames(ctx):
    from ..backend.export.manifest import read_sequence_manifest
    manifest = read_sequence_manifest(ctx.output, required=True)
    frames = [r for r in manifest["frames"]
              if r["frame"] >= ctx.frame_start and (ctx.frame_end is None or r["frame"] <= ctx.frame_end)]
    if not frames:
        raise SystemExit(f"No exported frames in {ctx.output} (run `astrocanvas run pipeline.json` first)")
    return frames


def object_volume(ctx, o, name):
    """The VDB sequence in Output/ as one volume object (per AMR level for level exports).
    Options: material. With lit_dust: one object that shows one merged grid per frame (dust.py)."""
    from .volume import setup_volume_animation, volume_files
    m = o.get("material")
    if m and m.get("type") == "lit_dust":
        from .dust import setup_dust
        files = volume_files(ctx.output, ctx.frame_start, ctx.frame_end)
        if not files:
            raise SystemExit(f"{name}: no volume frames in {ctx.output}")
        bpy.context.scene.frame_start, bpy.context.scene.frame_end = ctx.frame_start, max(files)
        return setup_dust(ctx.output, files, m, name, make_material(ctx, m, name), fade=ctx.fade, frame_fade=ctx.frame_fade)
    mat = make_material(ctx, o.get("material"), name)
    objects = setup_volume_animation(ctx.output, material=mat, start_frame=ctx.frame_start, end_frame=ctx.frame_end)
    if objects:                              # -a renders the imported frames, not Blender's default 1..250
        bpy.context.scene.frame_start, bpy.context.scene.frame_end = ctx.frame_start, max(objects)
    return objects


def _h5_series(ctx, key):
    """Per scene frame 0..last: object `key` from that frame's <key>/<key>_NNNN.h5 (held until the next one)."""
    frames = _frames(ctx)
    out, last = [], None
    for f in range(0, frames[-1]["frame"] + 1):
        rec = next((r for r in frames if r["frame"] == f), None)
        if rec is not None:
            last = _load_h5(ctx, rec, key)
        if last is None:                     # before the first imported frame: placeholders, never rendered
            last = _load_h5(ctx, frames[0], key)
        out.append(last[key][0])
    return out, frames


def _load_h5(ctx, rec, key):
    """The frame's .h5 file of object `key` (each export object writes its own file)."""
    from ..backend.export.h5 import load
    stem = f"{key}_{rec['frame']:04d}.h5"
    h5 = next((p for p in rec["files"] if os.path.basename(p) == stem), None)
    if h5 is None:
        raise SystemExit(f"Frame {rec['frame']}: no {stem} in {ctx.output}. blender.json \"object\" must be "
                         f"the name of an export object in pipeline.json; this frame has {rec['files']}")
    if h5 not in ctx._h5_cache:
        ctx._h5_cache[h5] = load(os.path.join(ctx.output, h5))
    return ctx._h5_cache[h5]


def object_mesh_sequence(ctx, o, name):
    """Per-frame meshes from Output/<object>/<object>_NNNN.h5, where `object` is the name of a
    surface or particles object in pipeline.json's export.objects (default: this blender.json
    object's own name). Options: object, material, fragments (particle_fragments options + material)."""
    from .mesh import setup_mesh_animation
    from .fragments import particle_fragments
    key = o.get("object", name)
    data, frames = _h5_series(ctx, key)
    frag = o.get("fragments")
    mat = None if frag else make_material(ctx, o.get("material"), name)
    kw = {} if mat is None else {"material": mat}
    obj = setup_mesh_animation(data, key, scale=o.get("scale", 1.0), **kw)
    if frag:
        frag = dict(frag)
        fmat = make_material(ctx, frag.pop("material", None), name)
        particle_fragments(obj, material=fmat, transfer=tuple(frag.pop("transfer", ())), **frag)
    sc = bpy.context.scene
    sc.frame_start = ctx.frame_start
    sc.frame_end = frames[-1]["frame"]
    return obj


def object_field_lines(ctx, o, name):
    """Magnetic field lines the pipeline wrote (a "lines" object; import_field_lines). Options: object (its name
    in pipeline.json, default B_lines), sets (list, or {set: {radius, bmin, bmax}}), frames_per_snapshot, scale,
    strength, radius_scale, resolution, and the web page's look: r_bands, min_separation, density, colors, opacity,
    fade ([r0, r1] or "camera") and fade_center."""
    from .field_lines import import_field_lines
    kw = {k: o[k] for k in ("sets", "frames_per_snapshot", "scale", "strength", "radius_scale", "resolution", "r_bands",
                            "min_separation", "density", "colors", "opacity", "fade", "fade_center") if k in o}
    if kw.get("fade") == "camera":
        kw.update(fade=ctx.fade, frame_fade=ctx.frame_fade)
    lines = import_field_lines(ctx.output, o.get("object", "B_lines"), frame_start=o.get("frame_start", 0), **kw)
    for ob in lines.values():
        print("field lines:", ob.name, ob["astrocanvas_lines"].to_dict())
    return lines


def _glass_layer(layer, style):
    """A layer of the sidecar with its look. "mode" can pick the other form ("contour" or "ridge") that a
    "bands" step with both_modes stored; its level and width then start from that form's."""
    mode, other = style.get("mode", layer.get("mode", "contour")), layer.get("other")
    if mode != layer.get("mode", "contour"):
        if not other or other["mode"] != mode:
            raise SystemExit(f"{layer['field']}: this output has no {mode!r} form; run the pipeline with "
                             f"\"both_modes\": true in the \"bands\" step (ridge also needs a \"ridges\" step)")
        layer = dict(layer, **other)
    return dict(layer, **style)


def object_glass_bands(ctx, o, name):
    """Glass-like shells (glass_bands.py) on the VDB sequence: per-layer look by field, tone and
    live viewport look. Options: layers {field: {color, gain, fade_faces, mode, level, width, enabled}},
    tone, live, fade [r0, r1], absorption, samples, render ("none" | "live" | "composite"),
    reuse_layers, render_dir, prefix."""
    from .volume import setup_volume_animation
    from .glass_bands import load_layers, _visible_volume_objects
    frames = setup_volume_animation(os.path.abspath(ctx.output), start_frame=ctx.frame_start, end_frame=ctx.frame_end)
    first = min(frames)
    bpy.context.scene.frame_set(first)
    style = o.get("layers", {})
    layers = [_glass_layer(layer, style.get(layer["field"], {})) for layer in load_layers(None, _visible_volume_objects())]
    layers = [layer for layer in layers if layer.get("enabled", True)]
    if not layers:
        raise SystemExit(f"{name}: every layer has \"enabled\": false, so there is nothing to draw")
    ctx.glass = dict(o, frames=frames, first=first, layer_list=layers, name=name)
    if _glass_mode(ctx) != "composite":
        _glass_live(ctx)
    return frames


def _glass_mode(ctx):
    g = ctx.glass
    return g.get("render") or ("composite" if bpy.app.background else "none")


def _glass_live(ctx):
    """The live viewport look: the composite done by the viewport compositor (up to 4 layers)."""
    from .glass_bands import setup_live_composite_view, _visible_volume_objects
    g = ctx.glass
    if len(g["layer_list"]) > 4:
        print(f"glass_bands: the live look packs at most 4 layers into one image, this has "
              f"{len(g['layer_list'])}; render the composite instead (render: composite).")
        return
    setup_live_composite_view(objects=_visible_volume_objects(), layers=g["layer_list"],
                              fade=tuple(g.get("fade", (0.42, 0.5))), tone=g.get("tone", {}),
                              live=g.get("live", {}))


OBJECTS = {"volume": object_volume, "mesh_sequence": object_mesh_sequence,
           "field_lines": object_field_lines, "glass_bands": object_glass_bands}


# --------------------------------------------------------------------------------------------
# lights, world, render
# --------------------------------------------------------------------------------------------
def add_lights(lights):
    for i, l in enumerate(lights):
        name = l.get("name", f"Light{i}")
        light = bpy.data.lights.new(name, l.get("type", "SUN"))
        light.energy = l.get("energy", 1.0)
        light.color = tuple(l.get("color", (1, 1, 1)))
        if "angle" in l:
            light.angle = l["angle"]
        ob = bpy.data.objects.new(name, light)
        bpy.context.scene.collection.objects.link(ob)
        ob.rotation_euler = tuple(math.radians(a) for a in l.get("rotation_deg", (0, 0, 0)))
        if "location" in l:
            ob.location = tuple(l["location"])


def set_bloom(strength):
    """A soft glow around the bright parts of the rendered image (compositor); 0 takes it away."""
    from .compat import compositor_glare, compositor_node_tree, compositor_output, set_compositor_enabled
    sc = bpy.context.scene
    if not strength:
        if sc.get("ac_bloom"):          # in Blender 4 the compositor may be another one, e.g. the glass look's
            set_compositor_enabled(sc, False, name="AstroCanvas Bloom")
            sc["ac_bloom"] = False
        return
    sc["ac_bloom"] = True
    nt = compositor_node_tree(sc, name="AstroCanvas Bloom")
    image = nt.nodes.new("CompositorNodeRLayers").outputs["Image"]
    compositor_output(nt, compositor_glare(nt, image, strength))


def apply_render(ctx, r):
    """Render settings. Keys: engine, device, samples, denoise, volume_bounces, max_bounces,
    transparent_max_bounces, volume_step_rate, volume_max_steps, view_transform, look, exposure (stops), bloom (soft glow around bright parts, 0..1),
    resolution [x, y], resolution_percentage, filepath (relative to blender.json, default "Images/frame_")."""
    from .compat import set_volume_steps
    sc = bpy.context.scene
    if "engine" in r:
        sc.render.engine = r["engine"]
    sc.cycles.device = r.get("device", "GPU")       # falls back to CPU without a GPU in preferences
    if "samples" in r:
        sc.cycles.samples = int(r["samples"])
    sc.cycles.use_denoising = r.get("denoise", True)
    for key in ("volume_bounces", "max_bounces", "transparent_max_bounces"):
        if key in r:
            setattr(sc.cycles, key, int(r[key]))
    if "volume_step_rate" in r or "volume_max_steps" in r:
        kw = {"max_steps": int(r["volume_max_steps"])} if "volume_max_steps" in r else {}
        set_volume_steps(sc, step_rate=r.get("volume_step_rate", 1.0), **kw)   # Biased ray marching in Blender 5
    if "view_transform" in r:
        sc.view_settings.view_transform = r["view_transform"]
    if "exposure" in r:
        sc.view_settings.exposure = float(r["exposure"])
    if "look" in r:
        sc.view_settings.look = r["look"]
    if r.get("bloom"):
        set_bloom(float(r["bloom"]))
    if "resolution" in r:
        sc.render.resolution_x, sc.render.resolution_y = (int(v) for v in r["resolution"])
    if "resolution_percentage" in r:
        sc.render.resolution_percentage = int(r["resolution_percentage"])
    if "filepath" in r:
        sc.render.filepath = ctx.path(r["filepath"])
    elif sc.render.filepath.rstrip("/\\") in ("", "/tmp"):      # Blender's own default: nobody chose a place
        sc.render.filepath = ctx.path("Images/frame_")


# --------------------------------------------------------------------------------------------
# entry points
# --------------------------------------------------------------------------------------------
def build_scene(cfg) -> Context:
    """Clear the scene and build it from a loaded blender.json (see load_config)."""
    if isinstance(cfg, str):
        cfg = load_config(cfg)
    clear_scene()
    ctx = Context(cfg)

    cam = cfg.get("camera") or ({"type": "views"} if _auto_camera(ctx, {}) else None)
    if cam:
        kind = cam.get("type", "look_at")
        if kind not in CAMERAS:
            raise ValueError(f"camera type {kind!r}, use one of {sorted(CAMERAS)}")
        CAMERAS[kind](ctx, cam)
    if "resolution" in cfg.get("render", {}):   # the glass live look measures an image at this size
        r = cfg["render"]["resolution"]
        bpy.context.scene.render.resolution_x, bpy.context.scene.render.resolution_y = (int(v) for v in r)

    for name, o in cfg.get("objects", {}).items():
        if not o.get("enabled", True):
            continue
        kind = o.get("type")
        if kind not in OBJECTS:
            raise ValueError(f"object {name}: type {kind!r}, use one of {sorted(OBJECTS)}")
        ctx.objects[name] = OBJECTS[kind](ctx, o, name)

    add_lights(cfg.get("lights", []))
    if "world" in cfg:
        w = cfg["world"]
        set_world(tuple(w.get("color", (0, 0, 0, 1))), w.get("strength", 0.0), w.get("stars", 0.0))
    apply_render(ctx, cfg.get("render", {}))
    if ctx.glass is None:
        bpy.context.scene.frame_set(ctx.frame_start)
    print(f"Scene ready from blender.json: frames {ctx.frame_start}..{bpy.context.scene.frame_end}")
    return ctx


def frame_range(spec):
    """(first, last) of "20" or "0:28"."""
    first, _, last = str(spec).partition(":")
    try:
        first, last = int(first), int(last or first)
    except ValueError:
        raise ValueError(f"frames {spec!r}: write one frame (20) or a range (0:28)") from None
    if last < first:
        raise ValueError(f"frames {spec!r}: the last frame is before the first")
    return first, last


def render_frames(ctx, render=False, frames=None, out=None):
    """Render the frames to files. With ``render``: every frame, or those in ``frames`` ("20" or "0:28").
    Without it: only what blender.json asks for itself (glass_bands "render": "live" / "composite").
    ``out``: start of the file names, instead of the settings' own place."""
    g = ctx.glass
    if g is None or (render and _glass_mode(ctx) == "none"):
        if render:
            sc = bpy.context.scene
            first, last = frame_range(frames) if frames else (sc.frame_start, sc.frame_end)
            if first < sc.frame_start or last > sc.frame_end:
                raise ValueError(f"frames {first}..{last}: the scene has {sc.frame_start}..{sc.frame_end}")
            sc.frame_start, sc.frame_end = first, last
            if out:
                sc.render.filepath = out
            bpy.ops.render.render(animation=True)
        return
    from .glass_bands import render_glass_bands, _visible_volume_objects
    mode = _glass_mode(ctx)
    sc = bpy.context.scene
    render_dir = ctx.path(g.get("render_dir", "Images"))
    prefix = g.get("prefix", g["name"])
    todo = sorted(g["frames"])
    if frames:
        first, last = frame_range(frames)
        todo = [f for f in todo if first <= f <= last]
        if not todo:
            raise ValueError(f"frames {first}..{last}: the scene has {sorted(g['frames'])}")

    def file_name(frame, end=""):
        return f"{out}{frame:04d}.png" if out else os.path.abspath(os.path.join(render_dir, f"{prefix}_{frame:04d}{end}.png"))
    if mode == "live":
        sc.render.image_settings.file_format = "PNG"
        sc.render.image_settings.color_depth = "8"
        for frame in todo:
            sc.frame_set(frame)
            sc.render.filepath = file_name(frame, "_live")
            bpy.ops.render.render(write_still=True)
    elif mode == "composite":
        for frame in todo:
            sc.frame_set(frame)
            render_glass_bands(
                file_name(frame),
                layers=g["layer_list"], objects=_visible_volume_objects(), samples=g.get("samples", 8),
                absorption=g.get("absorption", 0.0), fade=tuple(g.get("fade", (0.42, 0.5))),
                tone=g.get("tone", {}), reuse_layer_images=bool(g.get("reuse_layers", False)))
        # the composite swaps in its own materials, Cycles and EXR output; put the live look back
        sc.render.image_settings.file_format = "PNG"
        sc.render.image_settings.color_depth = "8"
        sc.frame_set(g["first"])
        if not bpy.app.background:
            _glass_live(ctx)
    elif mode != "none":
        raise ValueError(f"glass_bands render must be none, live or composite, not {mode!r}")


def describe() -> str:
    """Every camera, object and material type with its options (from the docstrings)."""
    lines = []
    for title, reg in (("camera", CAMERAS), ("objects", OBJECTS), ("materials", MATERIALS)):
        for k, f in reg.items():
            doc = " ".join((f.__doc__ or "").split())
            lines.append(f"{title} {k}: {doc}")
    return "\n".join(lines)
