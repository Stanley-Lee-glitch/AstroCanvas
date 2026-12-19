import json
import os

import numpy as np
import pytest

openvdb = pytest.importorskip("openvdb")

from astrocanvas.backend.export.vdb import add_band_gradients, write_volume
from astrocanvas.backend.export.vdb import read_vdb_metadata
from astrocanvas.backend.load.volume_data import FieldHierarchy, GridBlock


def _read(path, name, dims):
    a = np.zeros(dims, np.float32)
    openvdb.read(path, name).copyToArray(a)
    return a


def test_write_volume_sidecar_and_placement(tmp_path):
    data = np.random.default_rng(1).random((4, 6, 8)) + 1
    block = GridBlock(block_id=3, left_edge=np.array([-1.0, 0, 2]), right_edge=np.array([1.0, 3, 6]),
                      dims=np.array(data.shape), fields={"density": data})
    write_volume(block, str(tmp_path / "b"), fields="density", space={"scale": 10}, log=True, background=-7.0,
                 units={"density": "g/cm**3"})
    meta = read_vdb_metadata(str(tmp_path / "b.vdb"))
    g = meta["grids"][0]
    assert g["dims"] == [4, 6, 8] and g["background"] == -7.0 and g["log"] and g["units"] == "g/cm**3"
    np.testing.assert_allclose(g["left_edge"], [-10, 0, 20])
    np.testing.assert_allclose(g["cell_size"], [5, 5, 5])
    np.testing.assert_allclose(_read(str(tmp_path / "b.vdb"), "density", data.shape), np.log10(data), rtol=1e-6)
    # Blender draws voxel i over [i, i+1], so index (0,0,0) maps to the left edge
    grid = openvdb.read(str(tmp_path / "b.vdb"), "density")
    np.testing.assert_allclose(grid.transform.indexToWorld((0, 0, 0)), [-10.0, 0.0, 20.0])


def test_band_vdb(tmp_path):
    n = 24
    z, y, x = np.mgrid[:n, :n, :n] - (n - 1) / 2
    frac = np.clip(1 - np.sqrt(x * x + y * y + z * z) / 10, 0, 1)
    block = GridBlock(block_id=0, left_edge=np.zeros(3), right_edge=np.full(3, 2.0),
                      dims=np.array([n, n, n]), fields={"NI_fraction": frac})
    layers = [dict(field="NI_fraction", mode="contour", level=0.5, width=0.02, color=(0, 1, 1))]
    write_volume(block, str(tmp_path / "bands"), bands=layers, space={"center": True, "fit": 1})
    meta = read_vdb_metadata(str(tmp_path / "bands.vdb"))
    assert meta["extra"]["layout"] == "glass_bands"
    assert meta["extra"]["layers"][0]["grid"] == "NI_fraction"
    g = meta["grids"][0]
    assert g["background"] == 0.0 and not g["log"]
    np.testing.assert_allclose(g["left_edge"], [-0.5] * 3)
    np.testing.assert_allclose(meta["bounds"]["right_edge"], [0.5] * 3)



def _sphere_block(n=24):
    z, y, x = np.mgrid[:n, :n, :n] - (n - 1) / 2
    frac = np.clip(1 - np.sqrt(x * x + y * y + z * z) / 10, 0, 1)
    return GridBlock(block_id=0, left_edge=np.zeros(3), right_edge=np.full(3, 2.0),
                     dims=np.array([n, n, n]), fields={"NI_fraction": frac})


def test_band_vdb_writes_sparse_gradient_grid(tmp_path):
    layers = [dict(field="NI_fraction", mode="contour", level=0.5, width=0.05)]
    write_volume(_sphere_block(), str(tmp_path / "bands"), bands=layers, space={"center": True, "fit": 1})
    meta = read_vdb_metadata(str(tmp_path / "bands.vdb"))
    layer = meta["extra"]["layers"][0]
    assert layer["gradient"] == "NI_fraction_grad" and 1.5 < layer["crossings"] < 2.5
    g = {e["name"]: e for e in meta["grids"]}["NI_fraction_grad"]
    assert g["type"] == "vec3" and g["dims"] == [24, 24, 24]
    grid = openvdb.read(str(tmp_path / "bands.vdb"), "NI_fraction_grad")
    assert 0 < grid.activeVoxelCount() < 24 ** 3 / 2          # only near the shell
    a = np.zeros((24, 24, 24, 3), np.float32)
    grid.copyToArray(a)
    # |d frac / dr| = 1 / 10 per voxel = 2.4 per (normalised) world unit
    lens = np.linalg.norm(a, axis=-1)
    np.testing.assert_allclose(np.median(lens[lens > 0]), 2.4, rtol=0.15)


def test_add_band_gradients_to_old_export(tmp_path):
    layers = [dict(field="NI_fraction", mode="contour", level=0.5, width=0.05)]
    path = str(tmp_path / "bands.vdb")
    write_volume(_sphere_block(), path[:-4], bands=layers, band_options={"gradients": False},
                 space={"center": True, "fit": 1})
    assert "gradient" not in read_vdb_metadata(path)["extra"]["layers"][0]
    add_band_gradients(path)
    meta = read_vdb_metadata(path)
    assert meta["extra"]["layers"][0]["gradient"] == "NI_fraction_grad"
    assert [e["name"] for e in meta["grids"]] == ["NI_fraction", "NI_fraction_grad"]
    assert meta["extra"]["layout"] == "glass_bands"

def test_levels_hierarchy_sidecars(tmp_path):
    fh = FieldHierarchy(unit={}, object_name="Cloud", layout="levels")
    coarse = np.ones((8, 8, 8))
    fine = np.ones((8, 8, 8)); fine[5, 1, 2] = 1e4
    fh.add_block(0, GridBlock(0, np.zeros(3), np.full(3, 8.0), np.array([8] * 3), {"density": coarse}), np.ones(3))
    fh.add_block(1, GridBlock(1, np.full(3, 2.0), np.full(3, 6.0), np.array([8] * 3), {"density": fine}), np.full(3, 0.5))
    paths = write_volume(fh, str(tmp_path / "Cloud_frame_0"), fields="density", space={"scale": 2})
    assert [os.path.basename(p) for p in paths] == ["Cloud_frame_0_level_0.vdb.json", "Cloud_frame_0_level_1.vdb.json"]
    m0, m1 = (json.load(open(p)) for p in paths)
    assert m0["extra"]["coarsest"] and not m1["extra"]["coarsest"]
    assert m0["extra"]["child_bounds"] == {"left_edge": [4.0] * 3, "right_edge": [12.0] * 3}
    assert m1["extra"]["child_bounds"] is None
    np.testing.assert_allclose(m1["extra"]["core"]["peak"], 2 * (2 + np.array([5.5, 1.5, 2.5]) * 0.5))
    assert m1["extra"]["core"]["max"] == pytest.approx(4.0)


def test_levels_as_stream_sequences(tmp_path):
    fh = FieldHierarchy(unit={}, object_name="Cloud", layout="levels")
    fh.add_block(0, GridBlock(0, np.zeros(3), np.full(3, 8.0), np.array([8] * 3), {"density": np.ones((8, 8, 8))}), np.ones(3))
    fh.add_block(1, GridBlock(1, np.full(3, 2.0), np.full(3, 6.0), np.array([8] * 3), {"density": np.ones((8, 8, 8))}),
                 np.full(3, 0.5))
    paths = write_volume(fh, str(tmp_path / "Cloud"), fields="density", frame=7)
    rel = sorted(os.path.relpath(p, tmp_path) for p in paths)
    assert rel == [os.path.join("Cloud_level_0", "Cloud_level_0_0007.vdb.json"),
                   os.path.join("Cloud_level_1", "Cloud_level_1_0007.vdb.json")]
    assert all(os.path.exists(p[:-len(".json")]) for p in paths)


def test_blocks_and_single_file_splits(tmp_path):
    fh = FieldHierarchy(unit={}, object_name="Cloud", layout="blocks")
    fh.add_block(0, GridBlock(0, np.zeros(3), np.full(3, 4.0), np.array([4] * 3), {"density": np.ones((4, 4, 4))}), np.ones(3))
    fh.add_block(0, GridBlock(1, np.array([4.0, 0, 0]), np.array([8.0, 4, 4]), np.array([4] * 3),
                              {"density": 2 * np.ones((4, 4, 4))}), np.ones(3))
    blocks = write_volume(fh, str(tmp_path / "B" / "Cloud"), frame=0)
    assert sorted(os.path.basename(p) for p in blocks) == ["Cloud_l0_b0_0000.vdb.json", "Cloud_l0_b1_0000.vdb.json"]
    single = write_volume(fh, str(tmp_path / "S" / "Cloud"), frame=0, split="single")
    meta = json.load(open(single[0]))
    assert [g["name"] for g in meta["grids"]] == ["Cloud_l0_b0", "Cloud_l0_b1"]
    # center: the middle of the whole hierarchy (x 0..8) goes to the origin
    centred = write_volume(fh, str(tmp_path / "C" / "Cloud"), frame=0, split="single", space={"center": True})
    np.testing.assert_allclose(json.load(open(centred[0]))["bounds"]["left_edge"], [-4, -2, -2])
