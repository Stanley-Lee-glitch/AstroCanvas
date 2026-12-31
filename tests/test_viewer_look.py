"""The look of the web page and the blender.json it exports: compose() and the export functions of
astrocanvas/viewer/viewer.html, run in node on the examples' blender.json."""
import importlib.util
import json
import math
import pathlib
import shutil
import subprocess

import pytest

from astrocanvas.viewer.page import page_html

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("looks", ROOT / "astrocanvas" / "blender" / "looks.py")     # the package needs bpy
looks = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(looks)
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

FRAMES = [{"label": f"snapshot {10 * i + 100}", "frame": f, "core": [i, 0, 0], "boxes": [[0, 0, 0, 50]]}
          for i, f in enumerate((0, 2, 4))]                       # the page holds every second Blender frame
BANDS = {"levels": [0, 1, 2], "cmap": "turbo", "cmap_range": [-0.3, 2.3], "width": 0.2, "amplitude": {"base": 0.01, "slope": 0.5}}
VOLUME = {"mode": "amr", "renderer": "volume", "half": 50, "frames": FRAMES, "bands": BANDS,
          "autocam": {"path": [[0, 0, 0, 0], [1, 0, 0, 0.5], [2, 0, 0, 1]], "auto": ["form_value"], "form_value": 5},
          "lines": [{"id": "unified", "name": "unified", "unified": True, "bmin": 0.1, "bmax": 10, "radius": 0.003}]}
GLASS = {"mode": "glass", "renderer": "volume", "half": 0.5, "frames": [{"label": "snapshot 60", "frame": 0}],
         "layers": [{"field": f"{n}_fraction", "label": n, "level": 0.5, "width": 0.02} for n in ("NI", "NII", "NIII", "NIV")]}
IMPACT = {"renderer": "impact", "half": 10, "frames": [{"label": "0 h", "frame": 0, "hours": 0}, {"label": "9 h", "frame": 10, "hours": 9}]}
CAM = {"target": [1, 2, 3], "dist": 10, "dir": [0, 0, 1]}
VOLUME_STATE = {"i": 1, "cam": CAM, "fov": 40, "sliders": {"edge": 0.5}, "animation": False, "levels": [0, 1, 2],
                "on": [True, True, True], "width": 0.2, "slope": 0.5, "gain": 0, "cmap": "turbo", "fade": 0.3, "keyframes": None}


def run(body, **values):
    html = (ROOT / "astrocanvas" / "viewer" / "viewer.html").read_text(encoding="utf-8")
    js = html[html.index("const TURBO"):html.index("function saveJson")]
    head = "const Q = new URLSearchParams('');\n" + "".join(f"const {k} = {json.dumps(v)};\n" for k, v in values.items())
    res = subprocess.run([NODE, "-"], input=f"{head}{js}\nconsole.log(JSON.stringify((() => {{ {body} }})()));",
                         capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def look(name):
    return json.loads((ROOT / "tests" / "examples" / name / "blender.json").read_text(encoding="utf-8"))


def compose(D, V):
    return run("return compose(D, V);", D=D, V=V)


def export(kind, D, V, S):
    return run(f"return export{kind}(V, compose(D, V), S);", D=D, V=V, S=S)


def test_star_formation_page_look():
    M = compose(VOLUME, look("Star_Formation"))
    assert M["title"] == "Star formation" and M["linesVisible"] is True
    assert M["views"] == {"full": 165, "mid": 22, "inner": 2.6} and M["coreViews"] == ["inner"]
    assert M["bands"]["centers"] == [-1.0, -0.3, 0.4, 1.2, 2.0, 3.0, 4.2, 5.4, 6.2, 7.0]      # hand-tuned, not the automatic ones
    assert (M["bands"]["vmin"], M["bands"]["vmax"], M["bands"]["width"]) == (-1.3, 7.3, 0.09)
    assert M["fov"] == 35 and M["camdir"] == [1.0, 0.75, 0.6]
    assert M["autocam"]["path"][0][3] == pytest.approx(165) and M["autocam"]["path"][2][3] == pytest.approx(2.6)


AUTO_VOLUME = dict(VOLUME, autoview=[[0, 0, 0, 50], [5, 0, 0, 10], [6, 0, 0, 1]])
TAN = 0.31529878887898                                               # tan(35 deg / 2)


def test_automatic_camera_without_hand_settings():
    M = compose(AUTO_VOLUME, {})
    assert M["auto"] is True and M["autocam"]["path"][2] == pytest.approx([6, 0, 0, 1 / TAN])
    assert list(M["views"]) == ["full", "mid", "close"] and M["coreViews"] == ["mid", "close"]
    assert M["frames"][1]["core"] == [5, 0, 0]
    padded = compose(dict(AUTO_VOLUME, half=800, autobox=50, autoview=[[0, 0, 0, 52.5]] * 3), {})
    assert padded["views"] == {"full": 129}                          # the whole box is all there is to show
    assert padded["half"] == 50 and padded["frames"][0]["box"] == [[-50] * 3, [50] * 3]   # not the wider drawn cube
    one = compose(dict(AUTO_VOLUME, frames=FRAMES[:1], autoview=[[1, 2, 3, 10]]), {})
    assert one["pose"]["target"] == [1, 2, 3] and one["pose"]["distance"] == pytest.approx(10 / TAN)


def test_mid_and_inner_come_from_the_gas():
    centres = [[0, 0, 0], [5, 0, 0], [6, 1, 0]]
    D = dict(AUTO_VOLUME, close_views={"mid": {"radius": 10, "centres": centres}, "inner": {"radius": 1, "centres": centres}})
    M = compose(D, {})
    assert list(M["views"]) == ["full", "mid", "inner"] and M["viewCentres"]["inner"][2] == [6, 1, 0]
    assert M["views"]["mid"] == pytest.approx(10 * M["views"]["inner"], rel=0.01)
    assert M["views"]["inner"] * math.sin(math.radians(17.5)) == pytest.approx(1.08, rel=0.01)      # the ball and some room
    zoomed = compose(D, {"html": {"camera": {"zoom": 2}}})
    assert zoomed["views"]["mid"] == pytest.approx(2 * M["views"]["mid"], rel=0.01) and zoomed["views"]["full"] == M["views"]["full"]
    assert compose(D, look("Star_Formation"))["views"] == {"full": 165, "mid": 22, "inner": 2.6}     # set by hand


def test_hand_settings_win_over_the_automatic_camera():
    M = compose(AUTO_VOLUME, look("Star_Formation"))
    assert M["auto"] is False and M["views"] == {"full": 165, "mid": 22, "inner": 2.6}
    assert M["autocam"]["path"][0][3] == pytest.approx(165) and M["frames"][1]["core"] == [1, 0, 0]
    V = look("Star_Formation"); V["camera"]["track"] = "auto"
    M = compose(AUTO_VOLUME, V)                                       # asked for: own buttons, automatic path
    assert M["auto"] is True and M["views"]["inner"] == 2.6 and M["autocam"]["path"][2][3] == pytest.approx(1 / TAN)


def test_the_page_can_open_on_a_named_view():
    V = {"html": {"camera": {"view": "full"}}}
    assert compose(VOLUME, V)["startView"] == "full" and compose(VOLUME, {})["startView"] is None
    assert compose(VOLUME, {"html": {"camera": {"view": "nowhere"}}})["startView"] is None
    V["html"]["camera"]["start"] = {"target": [0, 0, 0], "distance": 5, "direction": [1, 0, 0]}   # a saved view wins
    assert compose(VOLUME, V)["startView"] is None


def test_automatic_camera_survives_the_export():
    path = compose(AUTO_VOLUME, {})["autocam"]["path"]
    out = export("Volume", AUTO_VOLUME, {}, dict(VOLUME_STATE, animation=True))      # at fov 40
    c = out["camera"]
    assert c["type"] == "views" and c["track"] == "auto" and "views" not in c and "far" not in c
    again = compose(AUTO_VOLUME, out)
    assert again["auto"] is True and again["fov"] == 40
    assert [p[3] for p in again["autocam"]["path"]] == pytest.approx([p[3] for p in path], rel=1e-4)   # same distances
    kf = [{"frame": 0, "view": "full"}, {"frame": 2, "view": "close"}]
    c = export("Volume", AUTO_VOLUME, {}, dict(VOLUME_STATE, animation=True, keyframes=kf))["camera"]
    assert c["track"] == "auto" and c["keyframes"][-1]["follow"] == "core" and "close" in c["views"]


def test_stromgren_page_look():
    M = compose(GLASS, look("Stromgren_Ionization_Front"))
    assert M["title"] == "Strömgren ionisation front"
    assert [l["color"] for l in M["layers"]] == [[0.25, 0.95, 0.95], [0.3, 0.75, 0.7], [0.5, 0.55, 1.0], [1.0, 0.2, 0.75]]
    assert [l["gain"] for l in M["layers"]] == [1.6, 0.6, 1.3, 1.4]
    assert M["tone"]["exposure"] == 1.3 and M["fade"] == [0.42, 0.5]


def test_planet_impact_page_look():
    """The page draws the Blender look: palette, glow, gas and lights of the same blender.json."""
    V = look("Planet_Impact")
    late = compose(IMPACT, V)["frames"][-1]           # the example fades the vapour with time, on the page only
    V["objects"]["gas"]["material"].update(densities={"vapour": 1.2, "spray": 2.0}, glow=2.0)
    M = compose(IMPACT, V)
    assert late["vap_d"] < M["frames"][-1]["vap_d"] and late["vap_e"] < M["frames"][-1]["vap_e"]
    L = M["look"]
    surf, gas = V["objects"]["surface"]["material"], V["objects"]["gas"]["material"]
    assert M["title"] == V["html"]["title"] and M["theme"] == "ember"
    assert L["t_range"] == V["palettes"]["amber"]["range"] and L["stops"] == V["palettes"]["amber"]["stops"]
    assert (L["solid_glow"], L["melt_glow"]) == (surf["solid_glow"], surf["melt_glow"])
    assert M["frames"][0]["vap_d"] == gas["densities"]["vapour"] and M["sprayD"] == gas["densities"]["spray"]
    assert M["frames"][0]["vap_e"] == pytest.approx(gas["densities"]["vapour"] * gas["glow"])
    assert len(L["suns"]) == len(V["lights"])
    assert L["suns"][0]["dir"] == pytest.approx([-0.413, -0.492, 0.766], abs=1e-3)      # the key light's direction in Blender
    # html.impact still overrides the look for the page only
    V["html"]["impact"] = {"t_range": [3, 4], "vapour_density": [[0, 2], [10, 1]]}
    M = compose(IMPACT, V)
    assert M["look"]["t_range"] == [3, 4] and M["frames"][0]["vap_d"] <= 2


def test_html_wins_and_everything_is_optional():
    M = compose(VOLUME, {})
    assert M["bands"]["centers"] == [0, 1, 2] and M["bands"]["base"] == 0.01 and "full" in M["views"]
    M = compose(VOLUME, {"camera": {"fov": 20, "location": [9, 9, 9]}, "html": {"camera": {"fov": 50}}})
    assert M["fov"] == 50


def test_export_this_view():
    out = export("Volume", VOLUME, look("Star_Formation"), VOLUME_STATE)
    assert out["frames"] == {"start": 2, "end": 2}                 # the Blender frame, not the page's index
    assert out["camera"]["look_at"] == [1, 2, 3] and out["camera"]["location"] == [1, 2, 13] and out["camera"]["fov"] == 40
    mat = out["objects"]["density"]["material"]                    # the example's own object, no second one
    assert [o["type"] for o in out["objects"].values()] == ["volume", "field_lines"]
    assert mat["fade"] == [1.38, 3] and mat["fade_center"] == [1, 2, 3] and mat["cmap_start"] == 0
    assert out["render"]["view_transform"] == "Standard" and out["render"]["resolution_percentage"] == 50
    assert out["html"]["title"] == "Star formation" and out["html"]["sliders"] == {"edge": 0.5}
    assert "look" not in out and "cinematic" in out["looks"]       # Blender draws this view, not its cinematic look


def test_export_brightness_and_hidden_bands():
    V = {"objects": {"gas": {"type": "volume", "material": {}}}}
    mat = export("Volume", VOLUME, V, dict(VOLUME_STATE, gain=1, on=[False, True, True]))["objects"]["gas"]["material"]
    assert mat["levels"] == [1, 2]
    assert mat["amplitude"]["base"] == pytest.approx(0.01 * 10 * 10 ** 0.5, rel=1e-5)    # Blender counts from the lowest band left
    assert export("Volume", VOLUME, V, dict(VOLUME_STATE, on=[False] * 3))["objects"]["gas"]["enabled"] is False


def test_export_opens_the_same_page_again():
    got = run("""const E = exportVolume(V, compose(D, V), S), M = compose(D, E);
                 return {M, again: exportVolume(E, M, S), E};""", D=VOLUME, V=look("Star_Formation"), S=VOLUME_STATE)
    assert got["again"] == got["E"]
    assert got["M"]["start"] == 1 and got["M"]["pose"]["target"] == [1, 2, 3] and got["M"]["pose"]["distance"] == 10
    assert got["M"]["sliders"] == {"edge": 0.5}


def test_export_animation():
    S = dict(VOLUME_STATE, animation=True)
    out = export("Volume", VOLUME, look("Star_Formation"), S)
    assert out["frames"] == {"start": 0, "end": 4} and out["camera"]["view"] == "track"
    assert "keyframes" not in out["camera"] and out["objects"]["density"]["material"]["fade"] == "camera"
    S["keyframes"] = [{"frame": 1, "view": "full"}, {"frame": 2, "view": "inner"}]
    cam = export("Volume", VOLUME, look("Star_Formation"), S)["camera"]
    assert [(k["frame"], k["view"], k["follow"]) for k in cam["keyframes"]] == [(0, "full", "origin"), (2, "full", "origin"), (4, "inner", "core")]


def test_export_field_lines_look():
    lines = {"visible": True, "radius": [0.0006], "cmap": 0, "opacity": 0.55, "look": {"density": 1, "r_bands": [[1, 2]], "min_separation": 0.1}}
    fl = export("Volume", VOLUME, look("Star_Formation"), dict(VOLUME_STATE, lines=lines))["objects"]["field_lines"]
    assert fl["enabled"] and fl["object"] == "B_lines" and fl["sets"]["unified"]["radius"] == 0.0006
    assert fl["colors"][0] == [0, [0.72, 0.28, 0.88]] and fl["opacity"] == pytest.approx(0.4785)     # the page's magenta, see-through
    assert fl["fade"] == [1.38, 3] and fl["fade_center"] == [1, 2, 3] and fl["r_bands"] == [[1, 2]]
    fl = export("Volume", VOLUME, look("Star_Formation"), dict(VOLUME_STATE, lines=lines, animation=True))["objects"]["field_lines"]
    assert fl["fade"] == "camera" and "fade_center" not in fl


def test_export_glass_keeps_hidden_shells_hidden():
    S = {"i": 0, "cam": CAM, "fov": 30, "sliders": {}, "animation": False, "on": [True, True, False, True],
         "thickness": 1.5, "gain": 0, "soft": 0.45, "face": 0.57}
    out = export("Glass", GLASS, look("Stromgren_Ionization_Front"), S)
    layers = out["objects"]["shells"]["layers"]
    assert [l["enabled"] for l in layers.values()] == [True, True, False, True]
    assert layers["NI_fraction"]["width"] == pytest.approx(0.03) and layers["NI_fraction"]["color"] == [0.25, 0.95, 0.95]
    assert out["frames"] == {"start": 0, "end": 0}


def test_glass_shell_mode_level_and_width():
    D = json.loads(json.dumps(GLASS))
    D["layers"][1].update(mode="ridge", level=0.9, width=0.04, range=1.35,
                          other={"mode": "contour", "level": 0.45, "width": 0.04, "range": 0.9, "channel": 4})
    S = {"i": 0, "cam": CAM, "fov": 30, "sliders": {}, "animation": False, "on": [True] * 4,
         "thickness": 1, "gain": 0, "soft": 0.45, "face": 0.57}
    V = look("Stromgren_Ionization_Front")
    body = "const M = compose(D, V); %s return exportGlass(V, M, S).objects.shells.layers.NII_fraction;"
    same = run(body % "", D=D, V=V, S=S)                                      # untouched: nothing new in the file
    assert not {"mode", "level", "width"} & set(same)
    new = run(body % "const l = M.layers[1]; l.mode = 'contour'; l.forms.contour.level = 0.6;", D=D, V=V, S=S)
    assert (new["mode"], new["level"]) == ("contour", 0.6) and "width" not in new
    V["objects"]["shells"]["layers"]["NII_fraction"] = new                    # the page opens the exported file as it was
    l = compose(D, V)["layers"][1]
    assert l["mode"] == "contour" and l["forms"]["contour"]["level"] == 0.6 and l["forms"]["ridge"]["level"] == 0.9
    del D["layers"][1]["other"]                                               # data without that form: the shell it has
    l = compose(D, V)["layers"][1]
    assert l["mode"] == "ridge" and l["forms"]["ridge"]["level"] == 0.9


def test_glass_shell_colour_is_exported():
    S = {"i": 0, "cam": CAM, "fov": 30, "sliders": {}, "animation": False, "on": [True] * 4,
         "thickness": 1, "gain": 0, "soft": 0.45, "face": 0.57}
    V = look("Stromgren_Ionization_Front")
    V["objects"]["shells"] = run("const M = compose(D, V); M.layers[1].color = [1, 0.5, 0]; return exportGlass(V, M, S).objects.shells;", D=GLASS, V=V, S=S)
    l = compose(GLASS, V)["layers"]
    assert l[1]["color"] == [1, 0.5, 0] and l[0]["color"] == [0.25, 0.95, 0.95]


def test_export_impact():
    S = {"i": 1, "cam": CAM, "fov": 25, "sliders": {}, "animation": False, "expo": 0, "vd": 1, "ve": 1, "se": 1,
         "speckle": True, "gas": True, "surface": True, "debris": False}
    V = look("Planet_Impact")
    # the vapour fades with time on the page, and the export is what the page shows
    page, gas = compose(IMPACT, V)["frames"][1], export("Impact", IMPACT, V, S)["objects"]["gas"]["material"]
    assert gas["densities"]["vapour"] == pytest.approx(page["vap_d"], rel=1e-3)
    assert gas["densities"]["vapour"] * gas["glow"] == pytest.approx(page["vap_e"], rel=1e-3)
    V["objects"]["gas"]["material"].update(densities={"vapour": 1.2, "spray": 2.0}, glow=2.0)
    out = export("Impact", IMPACT, V, S)
    assert out["frames"] == {"start": 10, "end": 10} and set(out["objects"]) == set(V["objects"])
    assert [o["enabled"] for o in out["objects"].values() if o.get("fragments")] == [False]
    gas = next(o for o in out["objects"].values() if o["type"] == "volume")["material"]
    # an untouched page exports the look it was given
    was = V["objects"]["gas"]["material"]
    assert gas["densities"] == was["densities"] and gas["glow"] == pytest.approx(was["glow"])
    surf, was = out["objects"]["surface"]["material"], V["objects"]["surface"]["material"]
    assert (surf["solid_glow"], surf["melt_glow"]) == (was["solid_glow"], was["melt_glow"])
    assert out["palettes"]["amber"]["range"] == V["palettes"]["amber"]["range"] and len(out["lights"]) == len(V["lights"])


def test_export_has_the_pages_colour_tone():
    """The page draws Standard, so an export does too, also from a file that says AgX."""
    for V in ({}, {"render": {"view_transform": "AgX", "look": "AgX - Punchy"}}):
        render = export("Volume", VOLUME, V, VOLUME_STATE)["render"]
        assert (render["view_transform"], render["look"]) == ("Standard", "None")
    S = {"i": 1, "cam": CAM, "fov": 25, "sliders": {"expo": 0}, "animation": False, "expo": 0, "vd": 1, "ve": 1, "se": 1,
         "speckle": True, "gas": True, "surface": True, "debris": True}
    V = look("Planet_Impact")
    render = export("Impact", IMPACT, V, S)["render"]
    assert (render["view_transform"], render["look"], render["exposure"]) == ("Standard", "None", 0)
    # the exposure slider adds to the file's exposure, once: exporting the opened export again changes nothing
    V["render"]["exposure"] = 0.5
    S.update(expo=1, sliders={"expo": 1})
    once = export("Impact", IMPACT, V, S)
    assert once["render"]["exposure"] == 1.5 and export("Impact", IMPACT, once, S)["render"]["exposure"] == 1.5


@pytest.mark.parametrize("cmap", ["turbo", "grey"])
def test_exported_band_colours_match_the_page(cmap):
    """With the exported cmap_start, Blender's band colours are the page's."""
    from astrocanvas.backend.calculate.bands import band_list
    S = dict(VOLUME_STATE, cmap=cmap)
    mat = export("Volume", VOLUME, {}, S)["objects"]["volume"]["material"]
    bands = band_list(mat["levels"], mat["width"], mat["amplitude"], mat["cmap"], mat["cmap_range"], mat["cmap_start"])
    lo, hi = mat["cmap_range"]
    x = [(c - lo) / (hi - lo) for c in mat["levels"]]
    page = run("return X.map(TURBO);", X=x) if cmap == "turbo" else [[0.25 + 0.75 * v] * 3 for v in x]
    for b, p in zip(bands, page):
        assert b["color"] == pytest.approx(p, abs=0.13)       # the page draws turbo as a polynomial: 0.03 off on average, 0.13 at most


def test_scale_window_rises_until_enough_lines_show():
    """The automatic window of the field lines keeps its width where it holds a fifth of the lines, and otherwise
    reaches further out, at most to the edge of the view. Lines too close to an earlier one do not count."""
    html = (ROOT / "astrocanvas" / "viewer" / "viewer.html").read_text(encoding="utf-8")
    js = html[html.index("const B_FILL"):html.index("function bScaleWindow(")]
    logs = [-1] * 4 + [-0.5] * 2 + [0.1] * 2 + [0.4] * 2 + [2] * 10          # 20 lines: a fifth is 4
    head = 'const val = () => 0.06, bLineRef = {frames: {0: "all free", 1: "four crowded", 2: "ten crowded"}};'
    body = f"""{head}
    {js}
    const logR = {json.dumps(logs)}, far = logR.map(() => 9);
    lineStats = d => ({{logR, sep: d === "all free" ? far : d === "four crowded" ? far.map((s, i) => i < 4 ? 0 : s) : far.map((s, i) => i < 10 ? 0 : s)}});
    console.log(JSON.stringify([0, 1, 2, 0.5].map(t => fillWindow(-1.2, -0.7, 5, t))));"""
    res = subprocess.run([NODE, "-"], input=body, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    # enough already; four crowded, so up to the fourth free one; nothing free inside the view: its edge; halfway in time
    assert json.loads(res.stdout) == pytest.approx([-0.7, 0.1, math.log10(5), -0.3])


def test_full_view_fits_the_content():
    # a thin rod off centre in a big box, and faint gas far away: 0.005 % of the light may be left out
    pts = [[10 + 0.01 * i, -20, 5, 1] for i in range(1000)] + [[-49, 49, 49, 0.5]]
    flat = [x for p in pts for x in p]
    c, R = run("return ballOf(Float32Array.from(P), 0.999, [-50, -50, -50], [50, 50, 50]);", P=flat)
    assert c == pytest.approx([15, -20, 5], abs=0.2) and R == pytest.approx(5, abs=0.2)
    c, R = run("return ballOf(Float32Array.from(P), 0.9999, [-50, -50, -50], [50, 50, 50]);", P=flat)
    assert R > 50                                                      # now the far one counts too
    assert run("return ballOf(Float32Array.from([1, 2, 3, 0]), 0.9999, [-50, -50, -50], [50, 50, 50]);") is None
    assert run("return [joinBalls([[0, 0, 0], 1], [[4, 0, 0], 1]), joinBalls([[0, 0, 0], 5], [[1, 0, 0], 1])];") == [[[2, 0, 0], 3], [[0, 0, 0], 5]]


def test_hand_set_views_keep_their_full():
    assert compose(AUTO_VOLUME, {})["fitFull"] is True
    assert compose(AUTO_VOLUME, look("Star_Formation"))["fitFull"] is False
    assert compose(GLASS, {})["fitFull"] is False
    out = export("Volume", AUTO_VOLUME, {}, dict(VOLUME_STATE, fadeRadii=[30, 37.5]))
    assert next(iter(out["objects"].values()))["material"]["fade"] == [30, 37.5]     # Blender fades like the page


def test_failed_downloads_are_tried_again():
    """A 503 or a dropped connection is tried again; a file that is not there, or never comes, is not waited for forever."""
    page = (ROOT / "astrocanvas" / "viewer" / "viewer.html").read_text(encoding="utf-8")
    io = page[page.index("const IO = {"):page.index("// Snapshots packed into a few large files")]
    body = """let FILES = null, PACKS = null, BASE = '', calls = 0, replies;
const location = {protocol: 'https:'}, setTimeout = f => queueMicrotask(f);
const fetch = async () => { const r = replies[Math.min(calls++, replies.length - 1)]; if (r === 'drop') throw new TypeError('dropped');
  return new Response(r === 200 ? '{"a": 1}' : r === 'bad' ? '<' : '', {status: r === 'bad' ? 200 : r}); };
""" + io + """
(async () => { const out = [];
  for (replies of [[503, 'drop', 200], [404], [503], ['bad']]){ calls = 0;
    out.push([await IO.json('x').then(d => d.a, e => e.message.startsWith('x HTTP') ? e.message : 'error'), calls]); }
  console.log(JSON.stringify(out)); })();"""
    res = subprocess.run([NODE, "-"], input=body, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == [[1, 3], ["x HTTP 404", 1], ["x HTTP 503", 5], ["error", 1]]


def test_export_keeps_surfaces_of_any_data():
    """A surface blender.json does not have yet is added with the page's colours; one it has keeps its own."""
    D = {**VOLUME, "surfaces": [{"name": "Skin", "type": "surface", "field": "speed", "log": False, "lo": -5, "hi": 5}]}
    out = export("Volume", D, {}, {**VOLUME_STATE, "surfaces": [True]})
    o = out["objects"]["Skin"]
    assert o["type"] == "mesh_sequence" and o["enabled"] and o["material"]["attribute"] == "speed"
    assert out["palettes"]["Skin"]["range"] == [-5, 5] and out["lights"]
    V = {"palettes": {"own": {"range": [-1, 1], "stops": [[0, [0, 0, 0]], [1, [1, 1, 1]]]}},
         "objects": {"s": {"type": "mesh_sequence", "object": "Skin", "material": {"type": "glow_surface", "attribute": "speed", "palette": "own"}}}}
    s = compose(D, V)["surfaces"][0]
    assert (s["lo"], s["hi"]) == (-1, 1) and s["stops"] == V["palettes"]["own"]["stops"]
    out = export("Volume", D, V, {**VOLUME_STATE, "surfaces": [False]})
    assert "Skin" not in out["objects"] and out["objects"]["s"]["enabled"] is False
    # no volume in the output: the file does not ask Blender for one
    out = export("Volume", {**D, "empty": True}, {}, {**VOLUME_STATE, "surfaces": [True]})
    assert [o["type"] for o in out["objects"].values() if o["enabled"]] == ["mesh_sequence"]


# ---------------------------------------------------------------- the cinematic mode
PRESETS = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (ROOT / "astrocanvas" / "blender" / "presets").glob("*.json")}


def cinematic(D, V):
    return run("Object.assign(PRESETS, FILES); return cinematicLook(V, compose(D, V));", D=D, V=V, FILES=PRESETS)


@pytest.mark.parametrize("name", ["Star_Formation", "Planet_Impact", "Stromgren_Ionization_Front"])
def test_page_and_blender_put_a_look_on_top_the_same_way(name):
    V = look(name)
    page = run("Object.assign(PRESETS, FILES); return applyLook(V);", V=V, FILES=PRESETS)
    blender = looks.apply_look(looks.strip_comments(V))
    assert page == looks.strip_comments(blender)


def test_cinematic_star_formation():
    C = cinematic(VOLUME, look("Star_Formation"))
    assert C["material"]["opacity"] == 0.7 and C["material"]["edge"] == [0.69, 1]          # the preset, and Blender's defaults
    assert C["star"]["power"] == 17 and C["star"]["switch_on"] == [4.4, 5.0]
    assert C["texture"]["stretch"] == 2.5 and C["finish"]["bloom"] == 0.2
    assert C["in_between"] == 2                                                          # Play blends in the same steps as the video
    assert C["sun"]["color"] == pytest.approx([1.35, 2.9, 5.0]) and math.hypot(*C["sun"]["dir"]) == pytest.approx(1)
    assert C["fov"] == pytest.approx(22.9, abs=0.1)                                        # Blender's 50 mm lens


def test_cinematic_planet_impact():
    C = cinematic(IMPACT, look("Planet_Impact"))
    assert C["gas"]["densities"]["vapour"][0] == [2.9, 4] and C["gas"]["densities"]["spray"] == 4 and C["surface"]["melt_glow"][-1] == [20, 0.225] and C["gas"]["wisps"]["density"] == [0.04, 2.4]
    assert C["surface"]["relief"] == {"scale": 0.9, "height": 0.35} and C["surface"]["speckle_scale"] == 0
    assert C["palette"][0] == [0, [0.055, 0.04, 0.034]] and C["camera"]["dist"] == 62 and C["camera"]["az"] == -90


def test_no_cinematic_mode_without_a_look_the_page_can_draw():
    V = look("Star_Formation")
    assert cinematic(VOLUME, {}) is None and cinematic(VOLUME, dict(V, look=None)) is None
    assert cinematic(VOLUME, dict(V, looks={"cinematic": {"extends": "my_own.json"}})) is None    # the page has no such file
    assert cinematic(dict(VOLUME, log=False), V) is None
    assert cinematic(GLASS, look("Stromgren_Ionization_Front")) is None         # its density and ions are not on the page


def test_page_holds_the_presets():
    line = next(x for x in page_html().splitlines() if x.startswith("const PRESETS = "))
    assert json.loads(line[len("const PRESETS = "):-1]) == PRESETS
