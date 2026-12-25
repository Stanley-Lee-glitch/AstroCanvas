"""Grade: what happens to the finished image. Colour tone (view transform, look, exposure) and glare (bloom, streaks)."""
import bpy

from .compat import compositor_glare, compositor_node_tree, compositor_output, set_compositor_enabled

NAME = "AstroCanvas Grade"


def set_glare(bloom=0.0, streaks=0.0):
    """bloom: a soft glow around the bright parts; streaks: a cross on the brightest points. 0 for both takes them away."""
    sc = bpy.context.scene
    if not (bloom or streaks):
        if sc.get("ac_grade"):          # in Blender 4 the compositor may be another one, e.g. the glass look's
            set_compositor_enabled(sc, False, name=NAME)
            sc["ac_grade"] = False
        return
    sc["ac_grade"] = True
    nt = compositor_node_tree(sc, name=NAME)
    image = nt.nodes.new("CompositorNodeRLayers").outputs["Image"]
    if streaks:
        image = compositor_glare(nt, image, streaks, threshold=4.0, kind="Streaks")
    if bloom:
        image = compositor_glare(nt, image, bloom)
    compositor_output(nt, image)


def apply_grade(r):
    """The keys view_transform, look, exposure (stops), bloom and streaks of "render"."""
    view = bpy.context.scene.view_settings
    if "view_transform" in r:
        view.view_transform = r["view_transform"]
    if "exposure" in r:
        view.exposure = float(r["exposure"])
    if "look" in r:
        view.look = r["look"]
    set_glare(float(r.get("bloom") or 0), float(r.get("streaks") or 0))
