"""blender.json: every example's file is valid, and blender_scene.py builds a scene from it.

Needs Blender's Python module (pip install bpy); skipped without it. Runs in a separate process
because bpy keeps global state.
"""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES = ["Star_Formation", "Stromgren_Ionization_Front", "Planet_Impact"]

CHECK = r"""
import json, os, runpy, sys
runpy.run_path(os.path.join(sys.argv[1], "local_import.py"))
from astrocanvas.blender import scene as sc
for ex in sys.argv[2:]:
    path = os.path.join(sys.argv[1], "tests", "examples", ex, "blender.json")
    cfg = sc.load_config(path, ["render.samples=3", "camera.lens=35"])
    assert cfg["render"]["samples"] == 3 and cfg["camera"]["lens"] == 35
    assert not any(k.startswith("_") for k in cfg if k != "_dir")
    for name, o in cfg["objects"].items():
        assert o["type"] in sc.OBJECTS, (ex, name)
        for m in (o.get("material"), (o.get("fragments") or {}).get("material")):
            assert m is None or m["type"] in sc.MATERIALS, (ex, name)
    assert cfg.get("camera", {}).get("type", "look_at") in sc.CAMERAS
    print("ok", ex)
path = os.path.join(sys.argv[1], "tests", "examples", "Star_Formation", "blender.json")
kind = lambda c: c["objects"]["density"]["material"]["type"]
look = sc.load_config(path, ["objects.density.material.opacity=2"])
assert kind(look) == "lit_dust" and look["objects"]["density"]["material"]["opacity"] == 2
assert "levels" not in look["objects"]["density"]["material"]        # another type: nothing left of the bands
assert look["objects"]["density"]["prep"]["texture"]["amount"] > 0    # from the preset, through by_type
assert look["lights"][0]["type"] == "internal_star" and look["lights"][0]["switch_on"] == [5.6, 6.3]
assert look["camera"]["view"] == "track" and look["render"]["view_transform"] == "AgX" and look["world"]["stars"] == 1
plain = sc.load_config(path, ["look=null"])
assert kind(plain) == "amr_level_bands" and "stars" not in plain["world"] and "lights" not in plain

path = path.replace("Star_Formation", "Stromgren_Ionization_Front")
look, plain = sc.load_config(path), sc.load_config(path, ["look=null"])
assert look["objects"]["gas"]["enabled"] and not look["objects"]["shells"]["enabled"] and kind(dict(objects={"density": look["objects"]["gas"]})) == "lit_dust"
assert plain["objects"]["gas"] == {"type": "volume", "object": "Stromgren_gas", "enabled": False}
path = path.replace("Stromgren_Ionization_Front", "Planet_Impact")
look, plain = sc.load_config(path), sc.load_config(path, ["look=null"])
gas = look["objects"]["gas"]["material"]
assert gas["palette"] == "amber" and gas["wisps"] and gas["densities"] == {"vapour": 4.0, "spray": 4.0}
assert look["palettes"]["amber"]["range"] == plain["palettes"]["amber"]["range"]
assert plain["render"]["view_transform"] == "Standard" and look["render"]["view_transform"] == "AgX"
assert plain["render"]["filepath"] != look["render"]["filepath"]     # one look does not overwrite the other
assert plain["objects"]["debris"]["fragments"]["max_pieces"] == 1 and look["objects"]["debris"]["fragments"]["max_pieces"] == 4
assert "wisps" not in plain["objects"]["gas"]["material"] and "relief" not in plain["objects"]["surface"]["material"]

import tempfile
from astrocanvas.blender import looks
folder = tempfile.mkdtemp()
def preset(name, **d):
    with open(os.path.join(folder, name), "w") as fh:
        json.dump(d, fh)
preset("mine.json", extends="cinematic_impact", world={"stars": 3}, _note="a comment")
preset("a.json", extends="b.json")
preset("b.json", extends="a.json")
cfg = {"look": "x", "looks": {"x": {"extends": "mine.json", "render": {"bloom": 0}}}, "objects": {"g": {"type": "volume"}}}
c = looks.apply_look(cfg, folder)
assert c["world"]["stars"] == 3 and c["render"]["bloom"] == 0 and c["render"]["volume_bounces"] == 1 and len(c["lights"]) == 2
assert c["objects"]["g"]["material"]["type"] == "glow_gas" and cfg["objects"] == {"g": {"type": "volume"}}
for bad in ("a.json", "nope"):
    try:
        looks.resolve({"extends": bad}, folder)
    except ValueError as e:
        assert "circle" in str(e) or "cinematic_nebula" in str(e), e
    else:
        raise AssertionError(bad)
for name in looks.preset_names():
    looks.resolve({"extends": name}, folder)
print("ok looks")
print(sc.describe())
os._exit(0)
"""


def _has_bpy():
    return subprocess.run([sys.executable, "-c", "import bpy"], capture_output=True).returncode == 0


def test_example_settings_are_json():
    for ex in EXAMPLES:
        with open(os.path.join(ROOT, "tests", "examples", ex, "blender.json")) as fh:
            cfg = json.load(fh)
        assert "objects" in cfg and cfg["objects"], ex


def test_example_settings_load():
    if not _has_bpy():
        pytest.skip("bpy is not installed")
    res = subprocess.run([sys.executable, "-c", CHECK, ROOT, *EXAMPLES], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    for ex in EXAMPLES:
        assert f"ok {ex}" in res.stdout
    assert "ok looks" in res.stdout


CHECK_FOV = r"""
import math, os, sys
sys.path.insert(0, sys.argv[1])
import bpy
from astrocanvas.blender import scene as sc

cfg = {
    "_dir": sys.argv[1],
    "camera": {
        "type": "look_at",
        "location": [10.0, 5.0, 3.0],
        "target": [1.0, 2.0, 0.5],
        "fov": 35.0,
    },
    "objects": {},
}
sc.build_scene(cfg)
cam = bpy.context.scene.camera
assert cam is not None
assert cam.data.sensor_fit == "VERTICAL", cam.data.sensor_fit
expected_lens = cam.data.sensor_height / (2.0 * math.tan(math.radians(35.0) / 2.0))
assert math.isclose(cam.data.lens, expected_lens, rel_tol=1e-5), (cam.data.lens, expected_lens)
assert math.isclose(cam.data.angle_y, math.radians(35.0), rel_tol=1e-4), (cam.data.angle_y, math.radians(35.0))
print("ok fov")
os._exit(0)
"""


def test_look_at_camera_fov_matches_vertical_webgl():
    if not _has_bpy():
        pytest.skip("bpy is not installed")
    res = subprocess.run([sys.executable, "-c", CHECK_FOV, ROOT], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "ok fov" in res.stdout


def test_viewer_html_has_blender_export():      # what it writes: test_viewer_look.py
    with open(os.path.join(ROOT, "astrocanvas", "viewer", "viewer.html"), encoding="utf-8") as fh:
        html = fh.read()
    for token in ('id="export_blender"', 'id="export_anim"', 'id="copy_blender"', 'id="export_note"', "Export blender.json"):
        assert token in html, token


CHECK_KEYFRAMES = r"""
import math, os, sys
sys.path.insert(0, sys.argv[1])
import bpy
from astrocanvas.blender import scene as sc

cfg = {
    "_dir": sys.argv[1],
    "camera": {
        "type": "views",
        "views": {"full": [165.0, [22.0, 48.0]], "mid": [22.0, [3.0, 6.6]], "inner": [2.6, [0.9, 1.6]]},
        "direction": [1.0, 0.75, 0.6],
        "fov": 35.0,
        "keyframes": [
            {"frame": 0, "view": "full"},
            {"frame": 10, "view": "mid"},
            {"frame": 20, "distance": 2.0, "direction": [0.0, 1.0, 0.0], "follow": "origin"},
        ],
    },
    "objects": {},
}
ctx = sc.build_scene(cfg)
cam = bpy.context.scene.camera
assert cam is not None
assert ctx.frame_fade is not None
assert 0 in ctx.frame_fade and 10 in ctx.frame_fade and 20 in ctx.frame_fade
bpy.context.scene.frame_set(0)
assert math.isclose(cam.location.length, 165.0, rel_tol=1e-4), cam.location.length
bpy.context.scene.frame_set(5)
# Smoothstep at u=0.5 is e=0.5 -> geometric midpoint sqrt(165 * 22)
assert math.isclose(cam.location.length, math.sqrt(165.0 * 22.0), rel_tol=1e-3), cam.location.length
bpy.context.scene.frame_set(10)
assert math.isclose(cam.location.length, 22.0, rel_tol=1e-4), cam.location.length
bpy.context.scene.frame_set(20)
assert math.isclose(cam.location.length, 2.0, rel_tol=1e-4), cam.location.length
assert math.isclose(cam.location.y, 2.0, abs_tol=1e-4), tuple(cam.location)
print("ok keyframes")
os._exit(0)
"""


def test_views_camera_keyframes_in_blender():
    if not _has_bpy():
        pytest.skip("bpy is not installed")
    res = subprocess.run([sys.executable, "-c", CHECK_KEYFRAMES, ROOT], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "ok keyframes" in res.stdout


CHECK_AUTO_CAMERA = CHECK_KEYFRAMES[:CHECK_KEYFRAMES.index("cfg = {")] + r"""
import json, tempfile
out = tempfile.mkdtemp()
frames = {"0": {"target": [0, 0, 0], "view": 50.0}, "3": {"target": [5, 1, 2], "view": 1.0}}
json.dump({"frames": [], "auto_camera": {"frames": frames}}, open(os.path.join(out, "sequence.json"), "w"))

def pose(camera, frame):
    cfg = {"_dir": out, "output": ".", "objects": {}}
    if camera is not None:
        cfg["camera"] = camera
    ctx = sc.build_scene(cfg)
    bpy.context.scene.frame_set(frame)
    cam, t = bpy.context.scene.camera, bpy.data.objects.get("CoreTarget")
    return cam, t, ctx

tan = math.tan(math.radians(17.5))
for camera in (None, {"type": "views"}, {"type": "views", "views": {"full": 165}, "track": "auto"}):
    cam, t, ctx = pose(camera, 3)
    assert tuple(round(v, 4) for v in t.location) == (5, 1, 2), tuple(t.location)
    assert math.isclose((cam.location - t.location).length, 1 / tan, rel_tol=1e-4)
    assert math.isclose(cam.data.lens, cam.data.sensor_height / (2 * tan), rel_tol=1e-4)
    assert math.isclose(ctx.frame_fade[3][1][1], 0.3 / tan, rel_tol=1e-4)
cam, t, _ = pose({"type": "views", "zoom": 2, "fov": 50}, 0)
assert math.isclose(cam.location.length, 100 / math.tan(math.radians(25)), rel_tol=1e-4)
cam, _, _ = pose({"type": "views", "view": "full", "views": {"full": 165}}, 3)       # by hand
assert math.isclose(cam.location.length, 165, rel_tol=1e-4)
print("ok auto camera")
os._exit(0)
"""


def test_automatic_camera_in_blender():
    if not _has_bpy():
        pytest.skip("bpy is not installed")
    res = subprocess.run([sys.executable, "-c", CHECK_AUTO_CAMERA, ROOT], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "ok auto camera" in res.stdout
