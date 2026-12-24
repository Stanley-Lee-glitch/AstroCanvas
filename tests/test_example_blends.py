"""The example .blend files must hold the same blender_scene.py as astrocanvas/blender/.

Needs Blender's Python module (pip install bpy==4.2.0 on Python 3.11); skipped without it, and
skipped when Example/ (which lives in Google Drive) has not been downloaded. Fix a failure with
    python Tools/build_example_blends.py
"""
import glob
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "Tools", "build_example_blends.py")


def _has_bpy():
    return subprocess.run([sys.executable, "-c", "import bpy"], capture_output=True).returncode == 0


def test_example_blends_match_scripts():
    if not _has_bpy():
        pytest.skip("bpy is not installed")
    blends = glob.glob(os.path.join(ROOT, "Example", "*", "*.blend"))
    if not blends:
        pytest.skip("no example .blend files (python Tools/get_example_data.py all --settings-only)")
    # separate process: bpy keeps global state and can crash on exit
    res = subprocess.run([sys.executable, TOOL, "--check"], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
