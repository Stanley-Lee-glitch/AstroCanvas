"""`astrocanvas render`: the Blender command line, and a real render through blender_scene.py when bpy is installed."""
import json
import os
import subprocess
import sys

import numpy as np
import pytest

from astrocanvas.blender import launch
from astrocanvas.cli import main

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def started(monkeypatch):
    """The command lines `astrocanvas render` would start."""
    calls = []
    monkeypatch.setattr(launch.subprocess, "run", lambda cmd: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    return calls


def test_the_blender_command_line(tmp_path, monkeypatch, started):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "blender.json").write_text("{}")
    assert main(["render", "--blender", sys.executable, "--frames", "0:28", "--set", "camera.view=mid", "--out", "Images/mid_"]) == 0
    options, script = started[0][:started[0].index("--")], started[0][started[0].index("--") + 1:]
    assert options[:2] == [sys.executable, "-b"] and options[-1] == launch.SCRIPT and os.path.isfile(launch.SCRIPT)
    assert script == [str(tmp_path / "blender.json"), "--set", "camera.view=mid", "--render",
                      "--frames", "0:28", "--out", str(tmp_path / "Images/mid_")]
    assert main(["render", "--blender", sys.executable, "--open"]) == 0
    assert "-b" not in started[1] and "--render" not in started[1]


def test_clear_errors(tmp_path, monkeypatch, capsys, started):
    monkeypatch.chdir(tmp_path)
    for name in ("BLENDER", "PATH", "ProgramFiles"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(launch.glob, "glob", lambda pattern: [])
    for args, message in ((["render"], "blender.json not found"), (["render", "--describe"], "--blender PATH"),
                          (["render", "--describe", "--blender", "nowhere"], "nowhere is not a program")):
        with pytest.raises(SystemExit):
            main(args)
        assert message in capsys.readouterr().err
    assert not started


def test_the_newest_installed_blender_is_used(monkeypatch):
    for name in ("BLENDER", "PATH"):
        monkeypatch.setenv(name, "")
    folder = r"C:\Program Files\Blender Foundation\Blender {}\blender.exe"
    monkeypatch.setattr(launch.glob, "glob", lambda p: [folder.format(v) for v in ("4.2", "5.10", "5.3")] if "Foundation" in p else [])
    assert launch.find_blender() == folder.format("5.10")


def test_a_render_writes_the_chosen_frames(tmp_path):
    if subprocess.run([sys.executable, "-c", "import bpy"], capture_output=True).returncode:
        pytest.skip("bpy is not installed")
    from astrocanvas.backend.calculate.surface import SurfaceData
    from astrocanvas.backend.export.h5 import save
    corners = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=np.float32)
    (tmp_path / "Output" / "Rock").mkdir(parents=True)
    frames = []
    for i in range(3):
        save(str(tmp_path / f"Output/Rock/Rock_{i:04d}.h5"),
             {"Rock": [SurfaceData(vertices=corners * (i + 1), faces=np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]]), normals=None)]})
        frames.append({"frame": i, "snapshot": i, "time": float(i), "files": [f"Rock/Rock_{i:04d}.h5"]})
    (tmp_path / "Output/sequence.json").write_text(json.dumps(
        {"astrocanvas_sequence": 2, "frames": frames, "objects": [{"name": "Rock", "type": "surface"}]}))
    (tmp_path / "blender.json").write_text(json.dumps({
        "camera": {"type": "look_at", "target": [0, 0, 0], "dist": 8},
        "objects": {"Rock": {"type": "mesh_sequence", "object": "Rock"}},
        "render": {"engine": "CYCLES", "device": "CPU", "samples": 1, "denoise": False, "resolution": [16, 16]}}))
    run = [sys.executable, launch.SCRIPT, str(tmp_path / "blender.json"), "--render"]     # with bpy, Python runs the script itself
    res = subprocess.run(run + ["--frames", "1:2"], capture_output=True, text=True, cwd=tmp_path)
    assert sorted(os.listdir(tmp_path / "Images")) == ["frame_0001.png", "frame_0002.png"], res.stdout + res.stderr
    res = subprocess.run(run + ["--frames", "7"], capture_output=True, text=True, cwd=tmp_path)
    assert "the scene has 0..2" in res.stderr
