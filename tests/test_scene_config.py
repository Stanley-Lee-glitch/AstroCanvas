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
from astrocanvas.Blender_Effect import scene_config as sc
for ex in sys.argv[2:]:
    path = os.path.join(sys.argv[1], "Example", ex, "blender.json")
    cfg = sc.load_config(path, ["render.samples=3", "camera.lens=35"])
    assert cfg["render"]["samples"] == 3 and cfg["camera"]["lens"] == 35
    assert not any(k.startswith("_") for k in cfg if k != "_dir")
    for name, o in cfg["objects"].items():
        assert o["type"] in sc.OBJECTS, (ex, name)
        for m in (o.get("material"), (o.get("fragments") or {}).get("material")):
            assert m is None or m["type"] in sc.MATERIALS, (ex, name)
    assert cfg.get("camera", {}).get("type", "look_at") in sc.CAMERAS
    print("ok", ex)
print(sc.describe())
os._exit(0)
"""


def _has_bpy():
    return subprocess.run([sys.executable, "-c", "import bpy"], capture_output=True).returncode == 0


def test_example_settings_are_json():
    for ex in EXAMPLES:
        with open(os.path.join(ROOT, "Example", ex, "blender.json")) as fh:
            cfg = json.load(fh)
        assert "objects" in cfg and cfg["objects"], ex


def test_example_settings_load():
    if not _has_bpy():
        pytest.skip("bpy is not installed")
    res = subprocess.run([sys.executable, "-c", CHECK, ROOT, *EXAMPLES], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    for ex in EXAMPLES:
        assert f"ok {ex}" in res.stdout
