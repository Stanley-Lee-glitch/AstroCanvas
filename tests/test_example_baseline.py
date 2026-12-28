import importlib.util
import json
import pathlib

import h5py
import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_example_baseline", ROOT / "Tools" / "check_example_baseline.py")
ceb = importlib.util.module_from_spec(spec); spec.loader.exec_module(ceb)


def result(folder, value=1.0, res=128, page="page"):
    (folder / "Output").mkdir(parents=True); (folder / "Viewer").mkdir()
    with h5py.File(folder / "Output" / "a.h5", "w") as f:
        f["g/x"] = np.array([value, np.nan]); f["g"].attrs["n"] = 2
    np.savez(folder / "Output" / "a.npz", density=np.full(3, value, np.float32))
    (folder / "Output" / "a.vdb").write_bytes(str(id(folder)).encode())        # never compared
    (folder / "Output" / "sequence.json").write_text(json.dumps(
        {"frames": [{"time": value}], "export": {"arguments": {"res": res}}, "versions": {"commit": str(folder)}}))
    (folder / "Viewer" / "index.html").write_text(page)
    return str(folder)


def test_only_settings_dates_and_versions_may_differ(tmp_path):
    a = result(tmp_path / "a")
    assert ceb.differences(a, result(tmp_path / "b", res=64)) == {}
    found = ceb.differences(a, result(tmp_path / "c", value=1.5, page="other"))
    assert set(found) == {"Output/a.h5", "Output/a.npz", "Output/sequence.json", "Viewer/index.html"}
    assert found["Output/a.npz"] == ["density: values differ by up to 0.5"]
    assert found["Output/sequence.json"] == ["/frames[0]/time: 1.0 -> 1.5"]
    (tmp_path / "b" / "Output" / "a.npz").unlink()
    assert ceb.differences(a, str(tmp_path / "b")) == {"Output/a.npz": ["the file is only in the baseline"]}


def test_baseline_never_replaces_other_folders(tmp_path):
    new = result(tmp_path / "new")
    other = tmp_path / "other"; other.mkdir(); (other / "notes.txt").write_text("mine")
    with pytest.raises(SystemExit, match="not made by this script"):
        ceb.save_baseline(new, str(other), {})
    assert (other / "notes.txt").read_text() == "mine"
    for _ in range(2):                                                          # its own folder is replaced
        ceb.save_baseline(new, str(tmp_path / "base"), {"commit": "x", "full": False})
    assert not (tmp_path / "base" / "Output" / "a.vdb").exists()
    with pytest.raises(SystemExit):
        ceb.main(["--compare", "--baseline", str(ROOT / "Example")])            # inside the clone


def test_grids_are_lowered_in_any_layout():
    steps = [{"op": "deposit", "res": 384}, {"op": "deposit", "settings": {"res": 64, "box": {"size": 200}}}]
    assert ceb.smaller_grids(steps) == [{"op": "deposit", "res": 128}, {"op": "deposit", "settings": {"res": 64, "box": {"size": 200}}}]
