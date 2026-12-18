import json
import os

import numpy as np
import pytest

openvdb = pytest.importorskip("openvdb")

from astrocanvas.Backend.grid_to_vdb import add_band_gradients, grid_to_band_vdb, grid_to_vdb, hierarchy_to_multiple_vdbs
from astrocanvas.Backend.vdb_io import read_vdb_metadata
from astrocanvas.Backend.volume_data import FieldHierarchy, GridBlock


def _read(path, name, dims):
    a = np.zeros(dims, np.float32)
    openvdb.read(path, name).copyToArray(a)
    return a


def test_grid_to_vdb_sidecar_and_placement(tmp_path):
    data = np.random.default_rng(1).random((4, 6, 8)) + 1
    block = GridBlock(block_id=3, left_edge=np.array([-1.0, 0, 2]), right_edge=np.array([1.0, 3, 6]),
                      dims=np.array(data.shape), fields={"density": data})
    grid_to_vdb(block, field="density", scale=10, file_path=str(tmp_path / "b"), log=True, background=-7.0)
    meta = read_vdb_metadata(str(tmp_path / "b.vdb"))
    g = meta["grids"][0]
    assert g["dims"] == [4, 6, 8] and g["background"] == -7.0 and g["log"]
    np.testing.assert_allclose(g["left_edge"], [-10, 0, 20])
    np.testing.assert_allclose(g["cell_size"], [5, 5, 5])
    np.testing.assert_allclose(_read(str(tmp_path / "b.vdb"), "density", data.shape), np.log10(data), rtol=1e-6)
    # Blender draws voxel i over [i, i+1], so index (0,0,0) maps to the left edge
    grid = openvdb.read(str(tmp_path / "b.vdb"), "density")
    np.testing.assert_allclose(grid.transform.indexToWorld((0, 0, 0)), [-10.0, 0.0, 20.0])


def test_band_vdb_goes_through_grid_to_vdb(tmp_path):
    n = 24
    z, y, x = np.mgrid[:n, :n, :n] - (n - 1) / 2
    frac = np.clip(1 - np.sqrt(x * x + y * y + z * z) / 10, 0, 1)
    block = GridBlock(block_id=0, left_edge=np.zeros(3), right_edge=np.full(3, 2.0),
                      dims=np.array([n, n, n]), fields={"NI_fraction": frac})
    layers = [dict(field="NI_fraction", mode="contour", level=0.5, width=0.02, color=(0, 1, 1))]
    grid_to_band_vdb(block, layers, str(tmp_path / "bands.vdb"))
    meta = read_vdb_metadata(str(tmp_path / "bands.vdb"))
    assert meta["extra"]["layout"] == "glass_bands" and meta["extra"]["normalized"]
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
    grid_to_band_vdb(_sphere_block(), layers, str(tmp_path / "bands.vdb"))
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
    grid_to_band_vdb(_sphere_block(), layers, path, gradients=False)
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
    paths = hierarchy_to_multiple_vdbs(fh, field="density", file_name_prefix=str(tmp_path / "Cloud_frame_0"), scale=2)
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
    paths = hierarchy_to_multiple_vdbs(fh, field="density", file_name_prefix=str(tmp_path / "Cloud"), frame=7)
    rel = sorted(os.path.relpath(p, tmp_path) for p in paths)
    assert rel == [os.path.join("Cloud_level_0", "Cloud_level_0_0007.vdb.json"),
                   os.path.join("Cloud_level_1", "Cloud_level_1_0007.vdb.json")]
    assert all(os.path.exists(p[:-len(".json")]) for p in paths)
