"""Runs tests/blender_smoke.py (Geometry Nodes builders, materials, save and reopen) in a
separate process when Blender's Python module is installed (pip install bpy); skipped otherwise."""
import os
import subprocess
import sys

import pytest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blender_smoke.py")


def _has_bpy():
    return subprocess.run([sys.executable, "-c", "import bpy"], capture_output=True).returncode == 0


def test_blender_smoke():
    if not _has_bpy():
        pytest.skip("bpy is not installed")
    # separate process: bpy keeps global state and can crash on exit
    res = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True, timeout=600)
    assert res.returncode == 0 and "SMOKE TEST PASSED" in res.stdout, res.stdout[-4000:] + res.stderr[-4000:]
