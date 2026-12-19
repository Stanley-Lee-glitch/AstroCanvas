"""The example .blend files must hold the same blender_scene.py as the top of the clone.

Needs Blender's Python module (pip install bpy==4.2.0 on Python 3.11); skipped without it, and
skipped when the .blend files are only git-lfs pointers (old clones). Fix a failure with
    python Example/build_example_blends.py
"""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "Example", "build_example_blends.py")


def _has_bpy():
    return subprocess.run([sys.executable, "-c", "import bpy"], capture_output=True).returncode == 0


def _lfs_pointer(path):
    with open(path, "rb") as fh:
        return fh.read(40).startswith(b"version https://git-lfs")


def test_example_blends_match_scripts():
    if not _has_bpy():
        pytest.skip("bpy is not installed")
    blends = [os.path.join(ROOT, "Example", d, f) for d in os.listdir(os.path.join(ROOT, "Example"))
              if os.path.isdir(os.path.join(ROOT, "Example", d))
              for f in os.listdir(os.path.join(ROOT, "Example", d)) if f.endswith(".blend")]
    if any(_lfs_pointer(b) for b in blends):
        pytest.skip("the .blend files are git-lfs pointers (old clone: download them again)")
    # separate process: bpy keeps global state and can crash on exit
    res = subprocess.run([sys.executable, TOOL, "--check"], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
