"""Cinematic gas: a volume drawn as dust that is lit, instead of glowing density bands.

The levels of a volume export are merged into one grid around the camera's target (a "view
grid"), because scattered light through several overlapping volumes is slow. The view grid is a
cube from -1 to 1 that the object places and scales, so the gas looks equally thick at every
zoom. Its value is log10 density minus the density of the thickest gas in view (the 95th
percentile), so the look does not depend on units.

  - merge_view_grid: numpy, one frame
  - dust_material: scattering + absorption (blue dimmed more than red) + a warm glow of dense gas
  - setup_dust: object, star light and the frame handler that swaps the grids

The light, the glow and the star are artistic choices. Use the bands or the web page to read values.
"""
import hashlib
import json
import math
import os

import bpy
import numpy as np

from .material import _add_output_node, _clear_node_tree, _get_or_create_material, _math, _object_attr, _smooth_window

GRID = "thickness"
EMPTY = -12.0            # value outside the sphere in view: no gas

DEFAULTS = {
    "field": None,                      # grid of the .vdb files (default: the first one)
    "res": 320,                         # cells along the view grid
    "detail": 0.35,                     # sharpening of the density (0: as in the data)
    "opacity": 1.33,                    # optical depth across the view radius, at the 95th percentile density
    "contrast": 1.2,                    # opacity ~ density ** contrast
    "max_opacity": 330.0,
    "color": [0.7, 0.7, 0.7],           # share of the blocked light that is scattered on (the rest is absorbed)
    "extinction": [0.54, 0.71, 1.0],    # how strongly red, green and blue are blocked
    "anisotropy": 0.35,                 # > 0: light keeps going forward, so gas in front of a light shines
    "edge": [0.69, 1.0],                # the gas fades out between these fractions of the view radius
    "glow": 0.07, "glow_color": [1.0, 0.3, 0.07],
    "glow_contrast": 1.2,               # glow per gas ~ density ** glow_contrast ...
    "glow_max": 3.0,                    # ... up to this factor
    "glow_radius": 0.45,                # and falls off from the core over this fraction of the view radius
    "star": {"power": 30.0, "color": [1.0, 0.51, 0.21], "size": 0.012, "hole": [0.015, 0.045], "density": None},
}


def options(m: dict) -> dict:
    """DEFAULTS with the keys of a blender.json material on top; unknown keys are an error."""
    given = {k: v for k, v in m.items() if k not in ("type", "name")}
    star = given.pop("star", {})
    unknown = set(given) - set(DEFAULTS) | {f"star.{k}" for k in set(star or {}) - set(DEFAULTS["star"])}
    if unknown:
        raise ValueError(f"lit_dust material: unknown keys {sorted(unknown)}, use {sorted(DEFAULTS)}")
    return {**DEFAULTS, **given, "star": {**DEFAULTS["star"], **star} if star is not None else None}


# --------------------------------------------------------------------------------------------
# view grid (numpy only)
# --------------------------------------------------------------------------------------------
def _sample_axis(a, axis, at):
    """Linear interpolation of `a` along one axis at the (fractional) cell indices `at`."""
    n = a.shape[axis]
    at = np.clip(at, 0, n - 1)
    i = np.minimum(at.astype(int), max(n - 2, 0))
    shape = [1, 1, 1]
    shape[axis] = -1
    w = (at - i).astype(np.float32).reshape(shape)
    return np.take(a, i, axis) * (1 - w) + np.take(a, np.minimum(i + 1, n - 1), axis) * w


def _resample(a, axes_at):
    for axis, at in enumerate(axes_at):
        a = _sample_axis(a, axis, at)
    return a


def _blur(a, cells):
    """A cheap wide blur: average blocks of `cells`, then interpolate back."""
    n = a.shape[0] // cells
    if n < 2:
        return np.full_like(a, a.mean())
    small = a[:n * cells, :n * cells, :n * cells].reshape(n, cells, n, cells, n, cells).mean((1, 3, 5))
    at = (np.arange(a.shape[0]) + 0.5) / cells - 0.5
    return _resample(small, (at, at, at))


def merge_view_grid(levels: list, center, radius: float, res: int = 320, detail: float = 0.0,
                    blend: tuple = (0.80, 0.95)) -> tuple:
    """
    One cube of res^3 cells, `radius` to each side of `center`, from the levels of one frame.

    levels : [(array of log10 density, left_edge, right_edge)], coarsest first; each finer level
             replaces the coarser ones inside its box, blended as amr_level_bands does.
             Levels with cells under half a view cell are left out: the coarser level already
             holds their average.
    Returns (log10 density relative to the 95th percentile in view, that percentile, the highest value).
    """
    center = np.asarray(center, dtype=float)
    x = ((np.arange(res) + 0.5) / res * 2 - 1) * radius
    cell = 2 * radius / res
    out = None
    for a, left, right in levels:
        left, right = np.asarray(left, dtype=float), np.asarray(right, dtype=float)
        dx = (right - left) / a.shape
        if out is not None and dx.max() < 0.5 * cell:
            break
        at = [(center[i] + x - left[i]) / dx[i] - 0.5 for i in range(3)]
        if out is None:
            out = _resample(a, at).astype(np.float32)
            continue
        q = [np.abs(center[i] + x - (left[i] + right[i]) / 2) / ((right[i] - left[i]) / 2) for i in range(3)]
        inside = [np.flatnonzero(v < blend[1]) for v in q]
        if min(len(i) for i in inside) == 0:
            continue
        box = tuple(slice(i[0], i[-1] + 1) for i in inside)
        fine = _resample(a, [at[i][box[i]] for i in range(3)])
        qx, qy, qz = (q[i][box[i]] for i in range(3))
        far = np.maximum(np.maximum(qx[:, None, None], qy[None, :, None]), qz[None, None, :])
        t = np.clip((far - blend[0]) / (blend[1] - blend[0]), 0, 1).astype(np.float32)
        w = 1 - t * t * (3 - 2 * t)
        out[box] = out[box] * (1 - w) + fine * w
    peak = float(out.max())
    if detail:
        out += detail * (out - _blur(out, 8))
    r2 = (x / radius) ** 2
    in_view = r2[:, None, None] + r2[None, :, None] + r2[None, None, :] < 1.0
    some = (slice(None, None, 4),) * 3
    ref = float(np.percentile(out[some][in_view[some]], 95))
    return np.where(in_view, out - ref, EMPTY).astype(np.float32), ref, peak


# --------------------------------------------------------------------------------------------
# reading and writing .vdb inside Blender
# --------------------------------------------------------------------------------------------
def _openvdb():
    """Blender's own openvdb module."""
    if hasattr(bpy.utils, "expose_bundled_modules"):      # Blender >= 4.4
        bpy.utils.expose_bundled_modules()
    try:
        import openvdb
    except ImportError:
        try:
            import pyopenvdb as openvdb                   # its name in older versions
        except ImportError:
            raise RuntimeError("lit_dust needs the openvdb module, which this Blender does not have. "
                               "Use the full Blender from blender.org.") from None
    return openvdb


def _read_level(path, meta, field):
    vdb = _openvdb()
    entry = next((g for g in meta["grids"] if field in (None, g["name"], g.get("field"))), None)
    if entry is None:
        raise ValueError(f"no grid {field!r} in {path}; it has {[g['name'] for g in meta['grids']]}")
    grid = vdb.read(path, entry["name"])
    a = np.empty(entry["dims"], dtype=np.float32)
    grid.copyToArray(a)
    if not entry["log"]:
        floor = a[a > 0].min() if (a > 0).any() else 1e-30
        a = np.log10(np.maximum(a, floor))
    return a, entry["left_edge"], entry["right_edge"]


def _write_view_grid(path, a):
    vdb = _openvdb()
    grid = vdb.FloatGrid(EMPTY)
    grid.name = GRID
    grid.gridClass = vdb.GridClass.FOG_VOLUME
    dx = 2.0 / a.shape[0]
    m = np.diag([dx, dx, dx, 1.0])
    m[3, :3] = -1.0
    grid.transform = vdb.createLinearTransform(m)
    grid.copyFromArray(a, tolerance=0)
    grid.saveFloatAsHalf = True
    os.makedirs(os.path.dirname(path), exist_ok=True)
    vdb.write(path + ".part", grids=[grid])
    os.replace(path + ".part", path)


# --------------------------------------------------------------------------------------------
# material
# --------------------------------------------------------------------------------------------
def dust_material(name: str, o: dict) -> bpy.types.Material:
    """Lit dust in the -1..1 cube of a view grid. Reads the core's place from the object property
    "ac_core" and whether the star shines from "ac_star" (0..1)."""
    mat = _get_or_create_material(name)
    nt = mat.node_tree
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
    if o["star"]:                                 # the star has cleared the gas right around it
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(_object_attr(nt, "ac_star"), sep.inputs[0])
        hole = _math(nt, "MULTIPLY", _smooth_window(nt, core, *o["star"]["hole"]), sep.outputs[0])
        dens = _math(nt, "MULTIPLY", dens, _math(nt, "SUBTRACT", 1.0, hole))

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
    for other in (absorb, emit):
        add = nt.nodes.new("ShaderNodeAddShader")
        nt.links.new(shader, add.inputs[0])
        nt.links.new(other.outputs[0], add.inputs[1])
        shader = add.outputs[0]
    nt.links.new(shader, _add_output_node(nt, (600, 0)).inputs["Volume"])
    return mat


# --------------------------------------------------------------------------------------------
# the object and its frames
# --------------------------------------------------------------------------------------------
_HANDLERS = []


def remove_handlers():
    """Take the frame handlers of earlier scenes out (build_scene starts with this)."""
    for h in _HANDLERS:
        if h in bpy.app.handlers.frame_change_pre:
            bpy.app.handlers.frame_change_pre.remove(h)
    _HANDLERS.clear()


def star_strength(peak: float, density) -> float:
    """0..1: the star switches on while log10 of the highest density goes from density[0] to density[1]."""
    if not density:
        return 1.0
    t = min(max((peak - density[0]) / (density[1] - density[0]), 0.0), 1.0)
    return t * t * (3 - 2 * t)


def setup_dust(folder: str, frame_files: dict, m: dict, name: str, material: bpy.types.Material,
               fade: tuple = None, frame_fade: dict = None):
    """
    The volume object and star light of a lit_dust material (m: its settings, material: from dust_material).

    frame_files : {frame: [(vdb path, sidecar)]}
    fade        : (r0, r1), the camera's fade sphere: r1 is the radius in view. frame_fade {frame:
                  (center, (r0, r1))} gives it per frame. Without either, the whole box is in view.

    Each frame's view grid is made when the frame is first shown, and kept in <folder>/<name>_view/.
    """
    o = options(m)
    frames = sorted(frame_files)
    vol = bpy.data.volumes.new(name)
    obj = bpy.data.objects.new(name, vol)
    bpy.context.scene.collection.objects.link(obj)
    vol.materials.append(material)
    vol.render.space = "OBJECT"           # the same optical depth at every object scale
    lamp = None
    if o["star"]:
        lamp = bpy.data.objects.new(f"{name}_star", bpy.data.lights.new(f"{name}_star", "POINT"))
        lamp.data.color = o["star"]["color"]
        bpy.context.scene.collection.objects.link(lamp)

    def view(frame):
        """(center, radius) of the sphere in view."""
        if frame_fade:
            f = min(frame_fade, key=lambda k: abs(k - frame))
            return tuple(frame_fade[f][0]), float(frame_fade[f][1][1])
        lo, hi = (np.asarray(frame_files[frame][0][1]["bounds"][k], dtype=float) for k in ("left_edge", "right_edge"))
        return (0.0, 0.0, 0.0) if fade else tuple((lo + hi) / 2), float(fade[1]) if fade else float((hi - lo).min() / 2)

    def grid_file(frame):
        """The frame's view grid (made now if needed) and its facts."""
        center, radius = view(frame)
        files = sorted(frame_files[frame], key=lambda f: -f[1]["grids"][0]["cell_size"][0])      # coarsest first
        key = json.dumps([[os.path.basename(p), os.path.getmtime(p)] for p, _ in files]
                         + [list(center), radius, o["field"], o["res"], o["detail"]])
        path = os.path.join(folder, f"{name}_view", f"{name}_view_{frame:04d}.vdb")
        try:
            with open(path + ".json") as fh:
                facts = json.load(fh)
            if facts["key"] == key and os.path.isfile(path):
                return path, facts
        except (OSError, ValueError, KeyError):
            pass
        a, ref, peak = merge_view_grid([_read_level(p, s, o["field"]) for p, s in files], center, radius, o["res"], o["detail"])
        _write_view_grid(path, a)
        densest = next((s["extra"]["core"] for _, s in files if (s.get("extra") or {}).get("core")), None)
        core, peak = (densest["position"], densest["max"]) if densest else (center, peak)
        facts = {"key": key, "center": list(center), "radius": radius, "ref": ref, "peak": peak, "core": list(core)}
        with open(path + ".json", "w") as fh:
            json.dump(facts, fh)
        return path, facts

    def show(scene, *args):
        frame = min(frames, key=lambda f: abs(f - scene.frame_current))
        path, facts = grid_file(frame)
        center, radius = facts["center"], facts["radius"]
        # Blender keeps a file it has read, so a grid that was made again needs a reload
        if vol.filepath == path and vol.get("ac_key") != facts["key"]:
            vol.grids.unload()
        vol.filepath, vol["ac_key"] = path, facts["key"]
        obj.location, obj.scale = center, (radius,) * 3
        on = star_strength(facts["peak"], o["star"]["density"]) if o["star"] else 0.0
        obj["ac_core"] = [(c - t) / radius for c, t in zip(facts["core"], center)]
        obj["ac_star"] = [on, 0.0, 0.0]
        obj.update_tag()
        if lamp:
            lamp.location = facts["core"]
            lamp.data.energy = o["star"]["power"] * radius ** 2 * on       # as bright in the picture at every zoom
            lamp.data.shadow_soft_size = o["star"]["size"] * radius

    bpy.app.handlers.frame_change_pre.append(show)
    _HANDLERS.append(show)
    return obj
