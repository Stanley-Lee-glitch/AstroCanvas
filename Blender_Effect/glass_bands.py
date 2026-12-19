"""
Glass-like volume rendering of species shells (swiftsimio ``visualise_render`` style).

Why a separate render per layer: swiftsimio's glassy look does not come from ray
tracing. Each shell is rendered on its own, normalised on its own, and the layers are
combined with a per-pixel MAXIMUM instead of a sum. A thin shell is brightest where
you see it edge-on (the line of sight runs through more of it), so the edges glow
while the faces stay see-through, and overlapping shells never add up to white.

Usage (inside Blender, after an export whose volume layer has ``"bands"``, see
Backend/volume_export.write_volume):

    setup_volume_animation("Output")                 # one VDB per frame, as usual
    bpy.context.scene.frame_set(60)
    render_glass_bands("Render/run_0060.png")        # layers come from the VDB's .vdb.json

By default every volume object visible at the current frame is rendered.
The scene camera is used as-is. The scene is switched to Cycles with the Standard
view transform and EXR output while the layers render.

Live look in the viewport (no render needed), two ways:

    setup_volume_animation("Output")
    setup_live_composite_view()  # up to 4 layers: the composite itself, live (see below)
    setup_live_glass_view()      # any number of layers: one summed volume shader

``setup_live_composite_view`` packs the layers into the R, G, B and alpha of Eevee's image
and lets the viewport compositor run the composite's steps (normalise, face fade, MAX).
It matches render_glass_bands up to Eevee's coarser volume sampling.

``create_live_glass_material`` does the edge highlight and face fade inside the
volume shader, from the band gradient grids (``<grid>_grad``) that write_volume(bands=...)
writes. Every shell crossing gives the same brightness however thick the shell is,
times  face / sqrt(|N.I|^2 + face^2)  (N: shell normal, I: view ray): 1 edge-on, `face`
face-on. That is the limb brightening of a thin shell, capped, so edges glow and faces
stay see-through, as in the composite. The layers add up instead of taking the
per-pixel maximum, so it is close to, not the same as, render_glass_bands.
"""

import json
import os
from typing import List, Optional, Sequence, Union

import bpy
import numpy as np

from .compat import (set_volume_steps, compositor_node_tree, compositor_enabled, set_compositor_enabled,
                     compositor_math, compositor_mix, compositor_output)
from .material import create_band_material, _get_or_create_material, _gaussian, _math, _smooth_window, _add_output_node

DEFAULT_TONE = {
    "percentile": 99.95,   # each layer is normalised to this percentile of its own image
    "soft": 0.45,          # soft shoulder (1 - exp(-k a)): graded edges instead of clipped ones
    "saturation": 1.1,
    "exposure": 1.3,
    "gamma": 1.07,
    "face_keep": 0.57,     # brightness kept on face-on parts (edges above `edge_hi` stay at 100 %)
    "edge_lo": 0.25,
    "edge_hi": 0.6,
}

# Live (viewport) look, used by create_live_glass_material / setup_live_glass_view.
DEFAULT_LIVE = {
    "face": 0.1,           # brightness of a shell seen face-on (1 = edge-on); smaller = thinner, sharper edges.
                           # fade_faces layers use face x face_keep (tone)
    "brightness": 0.6,     # overall emission scale (on top of the tone exposure)
    "specular": 0.0,       # > 0: white glints from a light along `light_dir` on every shell
    "shininess": 60.0,
    "light_dir": (0.6, -0.3, 0.75),
    "volumetric_samples": 128,   # Eevee depth slices: thin shells need many
    "volumetric_tile_size": "2",
    "taa_samples": 64,     # Eevee viewport samples (the image refines while the view is still)
}


def load_layers(layers: Union[None, str, List[dict]] = None, objects: Sequence = ()) -> List[dict]:
    """
    Layer list from (in order of preference) an explicit list, a ``.vdb.json``
    sidecar path, or the metadata that setup_volume_animation stored on the
    volume objects (``extra["layers"]`` written by write_volume(bands=...)).
    """
    if layers is None:
        for o in objects:
            raw = o.get("astrovis_meta")
            if raw:
                layers = json.loads(raw).get("extra", {}).get("layers")
                if layers:
                    break
        if not layers:
            raise ValueError("No layers given and none found in the objects' metadata "
                             "(export with a \"bands\" volume layer and import with setup_volume_animation).")
    elif isinstance(layers, str):
        with open(layers) as fh:
            meta = json.load(fh)
        layers = meta.get("extra", {}).get("layers") or meta.get("layers")
    # the grid name of each layer comes from the sidecar (write_volume(bands=...) writes it);
    # Blender code reads it instead of recomputing it
    known = []
    for o in objects:
        raw = o.get("astrovis_meta")
        if raw:
            known += json.loads(raw).get("extra", {}).get("layers", [])
    out = []
    for layer in layers:
        layer = dict(layer)
        if "grid" not in layer:
            match = [k for k in known if k.get("field") == layer.get("field")
                     and k.get("mode", "contour") == layer.get("mode", "contour")]
            if not match:
                raise ValueError(f"Layer {layer} has no 'grid' and no matching layer in the objects' "
                                 f"metadata; give 'grid' (the VDB grid name) explicitly.")
            layer["grid"] = match[0]["grid"]
        layer.setdefault("color", (1.0, 1.0, 1.0))
        layer.setdefault("gain", 1.0)
        layer.setdefault("fade_faces", True)
        out.append(layer)
    return out


def _read_exr_luminance(path: str) -> np.ndarray:
    img = bpy.data.images.load(path, check_existing=False)
    w, h = img.size
    a = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(a)
    bpy.data.images.remove(img)
    return a.reshape(h, w, 4)[..., 0]


def composite_glass_bands(
    layer_images: Sequence[np.ndarray],
    layers: Sequence[dict],
    tone: Optional[dict] = None,
) -> np.ndarray:
    """
    Combine per-layer images (bottom-up rows, as Blender stores them) into one RGB
    image in [0, 1]. Pure numpy, so you can re-tune colours, gains and tone in
    seconds without rendering again.
    """
    t = dict(DEFAULT_TONE, **(tone or {}))
    lum_w = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    out = None
    for img, layer in zip(layer_images, layers):
        a = img / max(float(np.percentile(img, t["percentile"])), 1e-12)
        k = t["soft"]
        if k > 0:
            a = (1 - np.exp(-k * a)) / (1 - np.exp(-k))
        if layer.get("fade_faces", True):
            # keep edges (a > edge_hi) as they are, dim face-on fill (a < edge_lo) to face_keep
            s = np.clip((a - t["edge_lo"]) / (t["edge_hi"] - t["edge_lo"]), 0, 1)
            s = s * s * (3 - 2 * s)
            a = a * (t["face_keep"] + (1 - t["face_keep"]) * s)
        c = np.asarray(layer["color"][:3], dtype=np.float32)
        lum = float(c @ lum_w)
        c = lum + t["saturation"] * (c - lum)
        rgb = np.clip(a, 0, None)[..., None] * c * float(layer["gain"])
        out = rgb if out is None else np.maximum(out, rgb)
    return np.clip(out * t["exposure"], 0, 1) ** t["gamma"]


def _vmath(nt, op, a=None, b=None, scale=None):
    """Vector math node; a/b are sockets or 3-tuples. Returns its main output socket."""
    n = nt.nodes.new("ShaderNodeVectorMath")
    n.operation = op
    for i, v in enumerate((a, b)):
        if v is None:
            continue
        if isinstance(v, (tuple, list)):
            n.inputs[i].default_value = tuple(v)
        else:
            nt.links.new(v, n.inputs[i])
    if scale is not None:
        if isinstance(scale, (int, float)):
            n.inputs["Scale"].default_value = scale
        else:
            nt.links.new(scale, n.inputs["Scale"])
    return n.outputs["Value"] if op in ("DOT_PRODUCT", "LENGTH", "DISTANCE") else n.outputs["Vector"]


def create_live_glass_material(
    layers: Sequence[dict],
    name: str = "glass_bands_live",
    fade: Optional[Sequence[float]] = (0.42, 0.5),
    tone: Optional[dict] = None,
    live: Optional[dict] = None,
    object_scale: float = 1.0,
) -> bpy.types.Material:
    """
    One emission volume material that shows the glass-band look directly (Eevee
    viewport, Eevee or Cycles F12), without the per-layer renders and composite.

    layers : from ``load_layers`` (grid, gradient, crossings, level, width, color, gain,
             fade_faces). Optional per layer: live_gain (extra brightness in the live look
             only) and live_face (its own `face`; thick shells look fuller face-on).
             A layer without a ``gradient`` grid (VDB exported before gradients
             existed) falls back to a plain band; add the grids with
             ``backend.add_band_gradients``.
    tone   : DEFAULT_TONE overrides; saturation, exposure and face_keep are used here.
    live   : DEFAULT_LIVE overrides (face, brightness, specular, ...).
    object_scale : world size of one object unit (the shell normalisation is per world unit).
    """
    t = dict(DEFAULT_TONE, **(tone or {}))
    lv = dict(DEFAULT_LIVE, **(live or {}))
    mat = _get_or_create_material(name)
    mat.cycles.volume_interpolation = "CUBIC"
    nt = mat.node_tree
    for node in list(nt.nodes):
        nt.nodes.remove(node)
    lum_w = np.array([0.2126, 0.7152, 0.0722])

    incoming = nt.nodes.new("ShaderNodeNewGeometry").outputs["Incoming"]
    light = np.asarray(lv["light_dir"], dtype=np.float64)
    light = tuple(light / np.linalg.norm(light))
    half = _vmath(nt, "NORMALIZE", _vmath(nt, "ADD", incoming, light)) if lv["specular"] else None
    attrs, grads, total = {}, {}, None
    for layer in layers:
        b = _gaussian(nt, attrs, layer)
        c = np.asarray(layer.get("color", (1, 1, 1))[:3], dtype=np.float64)
        lum = float(c @ lum_w)
        c = lum + t["saturation"] * (c - lum)
        # a layer of many stacked sheets (ridge mode) is crossed more often: divide by its typical count
        amp = (float(layer.get("gain", 1.0)) * t["exposure"] * float(lv["brightness"])
               * float(layer.get("live_gain", 1.0)) / max(float(layer.get("crossings", 1.0)), 1e-3))
        grad = layer.get("gradient")
        if grad:
            if grad not in grads:
                a = nt.nodes.new("ShaderNodeAttribute")
                a.attribute_name = grad
                g = a.outputs["Vector"]
                glen = _vmath(nt, "LENGTH", g)
                n = _vmath(nt, "NORMALIZE", g)
                facing = _math(nt, "ABSOLUTE", _vmath(nt, "DOT_PRODUCT", n, incoming))
                grads[grad] = (glen, n, facing)
            glen, n, facing = grads[grad]
            # b x |grad| / (sqrt(2 pi) width) integrates to 1 across the shell; x |N.I| makes
            # that true at any viewing angle, so the brightness of a crossing is set by `profile`
            per_world = 1.0 / (np.sqrt(2 * np.pi) * float(layer["width"]) * float(object_scale))
            flat = _math(nt, "MULTIPLY", _math(nt, "MULTIPLY", b, glen), _math(nt, "MULTIPLY", facing, per_world))
            # brightness of one crossing: 1 edge-on, `face` face-on, falling like face / |N.I| in
            # between (a thin shell's natural limb brightening, capped), as in the composite
            face = float(layer.get("live_face", lv["face"])) * (t["face_keep"] if layer.get("fade_faces", True) else 1.0)
            profile = _math(nt, "DIVIDE", face, _math(nt, "SQRT", _math(
                nt, "ADD", _math(nt, "MULTIPLY", facing, facing), face * face)))
            strength = _math(nt, "MULTIPLY", flat, _math(nt, "MULTIPLY", profile, amp))
            if half is not None:
                spec = _math(nt, "POWER", _math(nt, "ABSOLUTE", _vmath(nt, "DOT_PRODUCT", n, half)),
                             float(lv["shininess"]))
                glint = _vmath(nt, "SCALE", (1.0, 1.0, 1.0),
                               scale=_math(nt, "MULTIPLY", flat, _math(nt, "MULTIPLY", spec, float(lv["specular"]))))
        else:
            # no gradient: plain band (thickness not normalised), dimmed to a typical shell
            strength = _math(nt, "MULTIPLY", b, amp * 20.0 / float(object_scale))
            glint = None
        col = _vmath(nt, "SCALE", tuple(c), scale=strength)
        if grad and half is not None:
            col = _vmath(nt, "ADD", col, glint)
        total = col if total is None else _vmath(nt, "ADD", total, col)

    if fade is not None:
        pos = nt.nodes.new("ShaderNodeTexCoord").outputs["Object"]
        dist = _vmath(nt, "DISTANCE", pos, (0.0, 0.0, 0.0))
        total = _vmath(nt, "SCALE", total, scale=_smooth_window(nt, dist, fade[0], fade[1], "SMOOTHERSTEP"))
    em = nt.nodes.new("ShaderNodeEmission")
    nt.links.new(total, em.inputs["Color"])
    em.inputs["Strength"].default_value = 1.0
    out = _add_output_node(nt, location=(600, 0))
    nt.links.new(em.outputs[0], out.inputs["Volume"])
    return mat


def setup_live_glass_view(
    objects: Union[None, str, bpy.types.Object, Sequence] = None,
    layers: Union[None, str, List[dict]] = None,
    fade: Optional[Sequence[float]] = (0.42, 0.5),
    tone: Optional[dict] = None,
    live: Optional[dict] = None,
    viewport: bool = True,
) -> bpy.types.Material:
    """
    Make the glass-band look visible live: put ``create_live_glass_material`` on the
    band volumes, switch the scene to Eevee (black world, Raw view transform as in the composite,
    fine volumetrics) and, when Blender has a window, set every 3D viewport to
    Rendered shading through the scene camera. F12 then renders the same look.

    objects / layers : as in render_glass_bands (default: visible volumes, layers
                       from their sidecar). Colours / gains in the layer dicts.
    """
    if objects is None:
        objs = _visible_volume_objects()
    else:
        objs = objects if isinstance(objects, (list, tuple)) else [objects]
        objs = [bpy.data.objects[o] if isinstance(o, str) else o for o in objs]
    if not objs:
        raise RuntimeError("setup_live_glass_view: no volume object found.")
    layers = load_layers(layers, objs)
    if not any(l.get("gradient") for l in layers):
        print("  Note: the band VDB has no gradient grids, so edges are not highlighted live. "
              "Add them with backend.add_band_gradients(<vdb>) or export again.")
    lv = dict(DEFAULT_LIVE, **(live or {}))
    scale = max(objs[0].matrix_world.to_scale())
    mat = create_live_glass_material(layers, fade=fade, tone=tone, live=lv, object_scale=scale)
    for o in objs:
        o.data.render.space = "OBJECT"
        o.data.render.step_size = 0.0
        o.data.materials.clear()
        o.data.materials.append(mat)

    sc = bpy.context.scene
    _setup_eevee(sc, objs, lv, gamma=dict(DEFAULT_TONE, **(tone or {}))["gamma"])
    cam = sc.camera

    # the summed look needs no compositor; switch off the one setup_live_composite_view adds
    sc.render.film_transparent = False
    if sc.get("astrovis_glass_compositor"):
        set_compositor_enabled(sc, False, GLASS_COMPOSITOR)
    if viewport:
        _set_viewports_rendered(cam, compositor="DISABLED")
    return mat


def _setup_eevee(sc, objs, lv: dict, gamma: float = 1.0) -> None:
    """Eevee with fine volumetrics around the volume, black world, Raw view transform."""
    for engine in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
        try:
            sc.render.engine = engine
            break
        except TypeError:
            continue
    ee = sc.eevee
    ee.volumetric_tile_size = str(lv["volumetric_tile_size"])
    ee.volumetric_samples = int(lv["volumetric_samples"])
    ee.volumetric_sample_distribution = 0.0
    ee.use_volumetric_shadows = False
    ee.taa_samples = int(lv["taa_samples"])
    ee.taa_render_samples = max(ee.taa_render_samples, int(lv["taa_samples"]))
    cam = sc.camera
    scale = max(objs[0].matrix_world.to_scale())
    if cam is not None:
        # depth slices only where the volume is: from just in front of it to just behind it
        d = (cam.matrix_world.translation - objs[0].matrix_world.translation).length
        ee.volumetric_start = max(0.01, d - 0.9 * scale)
        ee.volumetric_end = d + 0.9 * scale
    # The composite writes its values straight to the PNG (no sRGB curve), so show the live
    # shader values the same way: Raw view transform, the composite's gamma
    sc.view_settings.view_transform = "Raw"
    sc.view_settings.look = "None"
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0 / float(gamma)
    if sc.world is None:
        sc.world = bpy.data.worlds.new("World")
    sc.world.use_nodes = True
    if "Background" in sc.world.node_tree.nodes:
        sc.world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.0


def _set_viewports_rendered(cam, compositor: Optional[str] = None) -> None:
    """Every 3D viewport to Rendered shading through the camera (only when Blender has a window)."""
    if bpy.app.background or bpy.context.window_manager is None:
        return
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type != "VIEW_3D":
                continue
            for space in area.spaces:
                if space.type == "VIEW_3D":
                    space.shading.type = "RENDERED"
                    if compositor is not None:
                        space.shading.use_compositor = compositor
                    if cam is not None:
                        space.region_3d.view_perspective = "CAMERA"


def _visible_volume_objects() -> List[bpy.types.Object]:
    return [o for o in bpy.context.scene.objects if o.type == "VOLUME" and not o.hide_render]


def render_glass_bands(
    output_path: str,
    layers: Union[None, str, List[dict]] = None,
    objects: Union[None, str, bpy.types.Object, Sequence] = None,
    samples: int = 8,
    absorption: float = 0.0,
    fade: Optional[Sequence[float]] = (0.42, 0.5),
    tone: Optional[dict] = None,
    keep_layer_images: bool = True,
    reuse_layer_images: bool = False,
) -> str:
    """
    Render every layer once (white emission, linear 32-bit EXR), then combine them
    with ``composite_glass_bands`` and save a PNG to ``output_path``.

    layers     : optional. Default: read from the objects' metadata (the sidecar of
                 ``write_volume(bands=...)``). Or a ``.vdb.json`` path, or a list of layer
                 dicts (field, mode, level, width, color, gain, fade_faces).
    objects    : volume object(s) or name(s) holding the band VDB. Default: every
                 volume object visible for rendering at the current frame (so it
                 works directly after ``setup_volume_animation``).
    tone       : overrides for DEFAULT_TONE (percentile, soft, saturation, exposure,
                 gamma, face_keep, edge_lo, edge_hi).
    Layer EXRs are kept next to the PNG (``<name>_layer_<i>.exr``).
    reuse_layer_images : if a layer's EXR is already there, read it instead of
                 rendering again. Colours, gains, fade_faces and tone only act in the
                 composite, so changing them this way takes seconds. Level, width,
                 absorption, camera and resolution need a new render.
    """
    if objects is None:
        objs = _visible_volume_objects()
    else:
        objs = objects if isinstance(objects, (list, tuple)) else [objects]
        objs = [bpy.data.objects[o] if isinstance(o, str) else o for o in objs]
    if not objs:
        raise RuntimeError("render_glass_bands: no volume object to render at this frame.")
    for o in objs:
        o.data.render.space = "OBJECT"
        o.data.render.step_size = 0.0
    layers = load_layers(layers, objs)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.samples = samples
    sc.cycles.volume_bounces = 0
    set_volume_steps(sc, max_steps=4096)    # Biased ray marching, as in Blender 4.x
    sc.view_settings.view_transform = "Standard"
    sc.render.image_settings.file_format = "OPEN_EXR"
    sc.render.image_settings.color_depth = "32"
    if sc.get("astrovis_glass_compositor"):
        set_compositor_enabled(sc, False, GLASS_COMPOSITOR)   # the live composite's compositor works on packed layers, not these
    if sc.world is not None and sc.world.use_nodes and "Background" in sc.world.node_tree.nodes:
        sc.world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.0

    stem = os.path.splitext(os.path.abspath(output_path))[0]
    os.makedirs(os.path.dirname(stem), exist_ok=True)
    images = []
    for i, layer in enumerate(layers):
        # one white band per pass (colour is applied in the composite); all layers absorb
        white = [{"grid": l["grid"], "level": l["level"], "width": l["width"]} for l in layers]
        mat = create_band_material(f"glass_band_{i}", [white[i]], fade=fade, fade_interpolation="SMOOTHERSTEP",
                                   absorption=absorption, absorb_bands=white)
        for o in objs:
            o.data.materials.clear()
            o.data.materials.append(mat)
        exr = f"{stem}_layer_{i}.exr"
        if reuse_layer_images and os.path.exists(exr):
            images.append(_read_exr_luminance(exr))
            print(f"  layer {i} ({layer['grid']} @ {layer['level']}) reused from {os.path.basename(exr)}", flush=True)
            continue
        sc.render.filepath = exr
        bpy.ops.render.render(write_still=True)
        images.append(_read_exr_luminance(exr))
        print(f"  layer {i} ({layer['grid']} @ {layer['level']}) rendered", flush=True)
        if not keep_layer_images:
            os.remove(exr)

    rgb = composite_glass_bands(images, layers, tone)
    h, w = rgb.shape[:2]
    im = bpy.data.images.new("glass_bands", w, h, alpha=True)
    im.pixels.foreach_set(np.concatenate([rgb, np.ones((h, w, 1), np.float32)], -1).astype(np.float32).ravel())
    im.filepath_raw = output_path
    im.file_format = "PNG"
    im.save()
    bpy.data.images.remove(im)
    print(f"  Saved {output_path}")
    return output_path


# ---------------------------------------------------------------------------------------------
# Live composite: the render_glass_bands look in the Eevee viewport
# ---------------------------------------------------------------------------------------------
# Eevee (and Cycles) ignore AOV Output nodes in volume shaders, and Eevee has no light groups,
# so a volume cannot write one pass per layer. What it can write is colour: every layer's white
# band goes into its own channel of the Combined pass (layer 0 -> red emission, 1 -> green,
# 2 -> blue) and a 4th layer goes into the alpha, as a weak absorption (alpha = 1 - transmittance,
# so the layer's line integral is -ln(1 - alpha) / absorb). The compositor (the viewport
# compositor in the 3D view, the normal one on F12) splits the channels again and runs the
# composite_glass_bands steps on them: normalise each layer, soft shoulder, face fade, colour,
# per-pixel MAX, exposure, gamma. Blender 4.2's viewport compositor reads only the Combined pass,
# which is why the layers are packed into it.

PACKED_CHANNELS = ("R", "G", "B", "A")
GLASS_COMPOSITOR = "AstroCanvas Glass Bands"   # compositor node group (Blender 5.x) / effect (5.3+)


def create_packed_glass_material(
    layers: Sequence[dict],
    name: str = "glass_bands_packed",
    fade: Optional[Sequence[float]] = (0.42, 0.5),
    absorb: float = 1.0,
    absorb_channels: Sequence[int] = (0, 1, 2),
) -> bpy.types.Material:
    """
    Volume material that writes up to 4 layers (white Gaussian bands, as rendered by
    render_glass_bands) into the R, G, B emission and the alpha (absorption) of the
    Combined pass. absorb scales the 4th layer's absorption (setup_live_composite_view
    calibrates it); absorb_channels are the colour channels it dims (the layers behind it
    there come out slightly darker, so keep the absorbing layer innermost).
    """
    if len(layers) > 4:
        raise ValueError(f"The live composite packs at most 4 layers into R, G, B, A; got {len(layers)}. "
                         "Use setup_live_glass_view or render_glass_bands for more.")
    mat = _get_or_create_material(name)
    mat.cycles.volume_interpolation = "CUBIC"
    nt = mat.node_tree
    for node in list(nt.nodes):
        nt.nodes.remove(node)
    attrs = {}
    bands = [_gaussian(nt, attrs, layer) for layer in layers]
    w = None
    if fade is not None:
        pos = nt.nodes.new("ShaderNodeTexCoord").outputs["Object"]
        dist = _vmath(nt, "DISTANCE", pos, (0.0, 0.0, 0.0))
        w = _smooth_window(nt, dist, fade[0], fade[1], "SMOOTHERSTEP")
        bands = [_math(nt, "MULTIPLY", b, w) for b in bands]
    comb = nt.nodes.new("ShaderNodeCombineColor")
    for i in range(3):
        comb.inputs[i].default_value = 0.0
        if i < len(bands):
            nt.links.new(bands[i], comb.inputs[i])
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Strength"].default_value = 1.0
    nt.links.new(comb.outputs[0], em.inputs["Color"])
    shader = em.outputs[0]
    if len(bands) == 4:
        ab = nt.nodes.new("ShaderNodeVolumeAbsorption")
        # absorption coefficient = density x (1 - colour): only absorb_channels are dimmed
        ab.inputs["Color"].default_value = tuple(0.0 if i in absorb_channels else 1.0 for i in range(3)) + (1.0,)
        dens = _math(nt, "MULTIPLY", bands[3], float(absorb))
        dens.node.name = "absorb"         # setup_live_composite_view retunes this value in place
        nt.links.new(dens, ab.inputs["Density"])
        add = nt.nodes.new("ShaderNodeAddShader")
        nt.links.new(shader, add.inputs[0])
        nt.links.new(ab.outputs[0], add.inputs[1])
        shader = add.outputs[0]
    out = _add_output_node(nt, location=(600, 0))
    nt.links.new(shader, out.inputs["Volume"])
    mat["astrovis_absorb_channels"] = list(absorb_channels)
    return mat


def _read_render_rgba(path: str) -> np.ndarray:
    img = bpy.data.images.load(path, check_existing=False)
    w, h = img.size
    a = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(a)
    bpy.data.images.remove(img)
    return a.reshape(h, w, 4)


def unpack_glass_layers(rgba: np.ndarray, n_layers: int, absorb: float, absorb_channels=(0, 1, 2)) -> List[np.ndarray]:
    """Per-layer images from a packed Combined pass (inverse of create_packed_glass_material)."""
    out = [rgba[..., i] for i in range(min(n_layers, 3))]
    if n_layers == 4:
        # alpha = 1 - mean(T_rgb), T = exp(-tau) in absorb_channels, 1 elsewhere
        k = len(absorb_channels)
        t = np.clip(1.0 - 3.0 * rgba[..., 3] / k, 1e-4, 1.0)
        out.append(-np.log(t) / absorb)
    return out


def _calibrate_packed(sc, objs, layers, fade, absorb, absorb_channels, resolution, tone):
    """Small Eevee render of the packed pass: per-layer percentile (the composite's normaliser)."""
    import tempfile
    t = dict(DEFAULT_TONE, **(tone or {}))
    r = sc.render
    use_comp = compositor_enabled(sc, GLASS_COMPOSITOR)
    keep = (r.resolution_x, r.resolution_y, r.resolution_percentage, r.filepath,
            r.image_settings.file_format, r.image_settings.color_depth, r.image_settings.color_mode)
    r.resolution_x, r.resolution_y = resolution
    r.resolution_percentage = 100
    r.image_settings.file_format = "OPEN_EXR"
    r.image_settings.color_depth = "32"
    r.image_settings.color_mode = "RGBA"
    set_compositor_enabled(sc, False, GLASS_COMPOSITOR)
    path = os.path.join(tempfile.mkdtemp(prefix="astrovis_live_"), "packed.exr")
    r.filepath = path
    bpy.ops.render.render(write_still=True)
    rgba = _read_render_rgba(path)
    os.remove(path)
    os.rmdir(os.path.dirname(path))
    (r.resolution_x, r.resolution_y, r.resolution_percentage, r.filepath,
     r.image_settings.file_format, r.image_settings.color_depth, r.image_settings.color_mode) = keep
    set_compositor_enabled(sc, use_comp, GLASS_COMPOSITOR)
    imgs = unpack_glass_layers(rgba, len(layers), absorb, absorb_channels)
    return [max(float(np.percentile(img, t["percentile"])), 1e-12) for img in imgs]


def build_glass_compositor(
    sc,
    layers: Sequence[dict],
    norms: Sequence[float],
    absorb: float,
    absorb_channels: Sequence[int] = (0, 1, 2),
    tone: Optional[dict] = None,
) -> bpy.types.NodeTree:
    """
    Compositor nodes doing composite_glass_bands on the packed Combined pass. Works in the
    viewport compositor and on F12, in Blender 4.2 and 5.x. Blender 4.x: replaces the scene's
    compositor nodes. Blender 5.x: fills the "AstroCanvas Glass Bands" compositor node group and
    makes it the scene's compositor. Returns the node tree.
    norms : each layer's normaliser (its percentile), from the calibration render.
    """
    t = dict(DEFAULT_TONE, **(tone or {}))
    nt = compositor_node_tree(sc, GLASS_COMPOSITOR)
    sc["astrovis_glass_compositor"] = True

    def math(op, a, b=None, clamp=False):
        n = compositor_math(nt)
        n.operation = op
        n.use_clamp = clamp
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = float(v)
            else:
                nt.links.new(v, n.inputs[i])
        return n.outputs[0]

    rl = nt.nodes.new("CompositorNodeRLayers")
    sep = nt.nodes.new("CompositorNodeSeparateColor")
    nt.links.new(rl.outputs["Image"], sep.inputs[0])
    lum_w = np.array([0.2126, 0.7152, 0.0722])
    merged = None
    for i, (layer, norm) in enumerate(zip(layers, norms)):
        ch = sep.outputs[i]
        if i == 3:
            # alpha = (k/3)(1 - exp(-tau))  ->  tau = -ln(1 - 3 alpha / k)
            k = len(absorb_channels)
            trans = math("MAXIMUM", math("SUBTRACT", 1.0, math("MULTIPLY", ch, 3.0 / k)), 1e-4)
            ch = math("MULTIPLY", math("LOGARITHM", trans, float(np.e)), -1.0 / absorb)
        a = math("MULTIPLY", ch, 1.0 / norm)
        kk = t["soft"]
        if kk > 0:
            a = math("MULTIPLY", math("SUBTRACT", 1.0, math("EXPONENT", math("MULTIPLY", a, -kk))),
                     1.0 / (1.0 - np.exp(-kk)))
        if layer.get("fade_faces", True):
            s = math("MULTIPLY", math("SUBTRACT", a, t["edge_lo"]), 1.0 / (t["edge_hi"] - t["edge_lo"]), clamp=True)
            s = math("MULTIPLY", math("MULTIPLY", s, s), math("SUBTRACT", 3.0, math("MULTIPLY", s, 2.0)))
            a = math("MULTIPLY", a, math("ADD", math("MULTIPLY", s, 1.0 - t["face_keep"]), t["face_keep"]))
        a = math("MAXIMUM", a, 0.0)
        c = np.asarray(layer.get("color", (1, 1, 1))[:3], dtype=np.float64)
        lum = float(c @ lum_w)
        c = (lum + t["saturation"] * (c - lum)) * float(layer.get("gain", 1.0)) * t["exposure"]
        comb = nt.nodes.new("CompositorNodeCombineColor")
        for j in range(3):
            nt.links.new(math("MULTIPLY", a, float(c[j])), comb.inputs[j])
        comb.inputs[3].default_value = 1.0
        if merged is None:
            merged = comb.outputs[0]
        else:
            # LIGHTEN = per-channel max, as np.maximum in the composite
            _, in_a, in_b, mixed = compositor_mix(nt, "LIGHTEN", 1.0)
            nt.links.new(merged, in_a)
            nt.links.new(comb.outputs[0], in_b)
            merged = mixed
    # clip to [0, 1] and the composite's gamma (the view transform is Raw, gamma 1)
    sep2 = nt.nodes.new("CompositorNodeSeparateColor")
    nt.links.new(merged, sep2.inputs[0])
    final = nt.nodes.new("CompositorNodeCombineColor")
    for j in range(3):
        nt.links.new(math("POWER", math("MINIMUM", sep2.outputs[j], 1.0, clamp=True), float(t["gamma"])), final.inputs[j])
    final.inputs[3].default_value = 1.0
    compositor_output(nt, final.outputs[0])
    return nt


def setup_live_composite_view(
    objects: Union[None, str, bpy.types.Object, Sequence] = None,
    layers: Union[None, str, List[dict]] = None,
    fade: Optional[Sequence[float]] = (0.42, 0.5),
    tone: Optional[dict] = None,
    live: Optional[dict] = None,
    calibrate_resolution: Optional[Sequence[int]] = None,
    tau_peak: float = 1.0,
    absorb_channels: Sequence[int] = (0, 1, 2),
    viewport: bool = True,
) -> dict:
    """
    The render_glass_bands look live in the Eevee viewport (and on F12, in Eevee):
    the layers are packed into the Combined pass (create_packed_glass_material) and the
    viewport compositor does the per-layer normalise, face fade and MAX merge.

    At most 4 layers. A calibration render (calibrate_resolution, default: the scene's render
    resolution; smaller is faster but resolves fewer thin edges, so the image comes out
    brighter) measures each layer's percentile once, so the normalisation stays fixed while you orbit; call again after
    large camera or frame changes. tau_peak: the 4th layer's absorption at its percentile
    (bigger = more precise alpha, but the layers behind it are dimmed more: exp(-tau)).
    Colours, gains, fade_faces and tone act in the compositor only: change them with
    build_glass_compositor(scene, layers, info["norms"], info["absorb"]) without a new calibration.
    Returns {"material", "norms", "absorb", "layers"}.
    """
    if objects is None:
        objs = _visible_volume_objects()
    else:
        objs = objects if isinstance(objects, (list, tuple)) else [objects]
        objs = [bpy.data.objects[o] if isinstance(o, str) else o for o in objs]
    if not objs:
        raise RuntimeError("setup_live_composite_view: no volume object found.")
    layers = load_layers(layers, objs)
    lv = dict(DEFAULT_LIVE, **(live or {}))
    sc = bpy.context.scene
    absorb = 1.0
    mat = create_packed_glass_material(layers, fade=fade, absorb=absorb, absorb_channels=absorb_channels)
    for o in objs:
        o.data.render.space = "OBJECT"
        o.data.render.step_size = 0.0
        o.data.materials.clear()
        o.data.materials.append(mat)
    _setup_eevee(sc, objs, lv, gamma=1.0)     # gamma is applied in the compositor
    sc.render.film_transparent = True         # the 4th layer is in the alpha

    if calibrate_resolution is None:
        calibrate_resolution = (sc.render.resolution_x * sc.render.resolution_percentage // 100,
                                sc.render.resolution_y * sc.render.resolution_percentage // 100)
    norms = _calibrate_packed(sc, objs, layers, fade, absorb, absorb_channels, calibrate_resolution, tone)
    if len(layers) == 4:
        # rescale the absorption so the 4th layer peaks at tau_peak, then measure again
        # (set the value in place: Eevee can keep a stale shader when a material's nodes are rebuilt)
        absorb = tau_peak / norms[3]
        mat.node_tree.nodes["absorb"].inputs[1].default_value = absorb
        mat.node_tree.update_tag()
        mat.update_tag()
        bpy.context.view_layer.update()
        norms = _calibrate_packed(sc, objs, layers, fade, absorb, absorb_channels, calibrate_resolution, tone)
    build_glass_compositor(sc, layers, norms, absorb, absorb_channels, tone)
    if viewport:
        _set_viewports_rendered(sc.camera, compositor="ALWAYS")
    return {"material": mat, "norms": norms, "absorb": absorb, "layers": layers}
