"""Athena++ files with ghost zones: only the simulation's own cells may reach the grids."""
import h5py
import numpy as np
import pytest

from astrocanvas.backend.load.loaders import _yt_load
from astrocanvas.backend.load.volume_data import FieldHierarchy, load_volume

N = 4                                                        # real cells per block side


def write_athdf(path, ghosts, ratio=1.0):
    """
    A unit box of 2x2x2 root blocks with the first one refined into 8. Every real cell has its own
    random density; the ghost cells hold -1, which no cell of the result may show.
    """
    blocks = [(0, (i, j, k)) for i in range(2) for j in range(2) for k in range(2) if (i, j, k) != (0, 0, 0)]
    blocks += [(1, (i, j, k)) for i in range(2) for j in range(2) for k in range(2)]
    blocks.reverse()                                         # coarse blocks last: the order yt got wrong
    size = N + 2 * ghosts

    def faces(level, loc):
        i = np.arange(-ghosts, N + ghosts + 1) + loc * N
        n = 2 * N * 2 ** level
        r = ratio ** (1 / 2 ** level)
        return i / n if ratio == 1.0 else (r ** i - 1.0) / (r ** n - 1.0)

    rho = np.full((1, len(blocks), size, size, size), -1.0, dtype=np.float32)
    real = {}
    rng = np.random.default_rng(0)
    inside = slice(ghosts, ghosts + N)
    for b, (level, loc) in enumerate(blocks):
        real[level, loc] = rng.uniform(1.0, 2.0, (N, N, N)).astype(np.float32)          # x, y, z
        rho[0, b, inside, inside, inside] = real[level, loc].T
    with h5py.File(path, "w") as f:
        f.attrs.update({
            "Coordinates": np.bytes_("cartesian"), "DatasetNames": np.array([b"hydro"]), "NumVariables": [1],
            "VariableNames": np.array([b"rho"]), "MaxLevel": 1, "MeshBlockSize": [size] * 3, "NumCycles": 0,
            "NumMeshBlocks": len(blocks), "RootGridSize": [2 * N] * 3, "Time": 0.0,
            **{f"RootGridX{k}": [0.0, 1.0, ratio] for k in (1, 2, 3)}})
        f["Levels"] = np.array([level for level, _ in blocks], dtype=np.int32)
        f["LogicalLocations"] = np.array([loc for _, loc in blocks], dtype=np.int64)
        f["hydro"] = rho
        for k in range(3):
            f[f"x{k + 1}f"] = np.array([faces(level, loc[k]) for level, loc in blocks])
    return real


@pytest.mark.parametrize("ghosts", [0, 2, 3])
def test_levels_hold_the_real_cells(tmp_path, ghosts):
    path = str(tmp_path / "disk.athdf")
    real = write_athdf(path, ghosts)
    ds = _yt_load(path, {})
    assert not FieldHierarchy.analyze_grid_structure(ds).has_overlap
    levels = load_volume(ds, fields=["density"], layout="levels").levels
    assert [tuple(levels[L].blocks[0].dims) for L in (0, 1)] == [(2 * N,) * 3] * 2
    for (level, loc), values in real.items():
        cells = tuple(slice(i * N, (i + 1) * N) for i in loc)
        assert np.array_equal(levels[level].blocks[0].fields["density"][cells], values)
    # under the refined block, the coarse level holds the average of the fine cells
    fine = levels[1].blocks[0].fields["density"].reshape(N, 2, N, 2, N, 2).mean(axis=(1, 3, 5))
    assert np.allclose(levels[0].blocks[0].fields["density"][:N, :N, :N], fine)


def test_blocks_hold_the_real_cells(tmp_path):
    path = str(tmp_path / "disk.athdf")
    real = write_athdf(path, 2)
    hierarchy = load_volume(_yt_load(path, {}), fields=["density"])
    assert hierarchy.layout == "blocks"
    for level in hierarchy.levels.values():
        for block in level.blocks:
            loc = tuple(np.round(block.left_edge / (N * level.cell_size)).astype(int))
            assert np.array_equal(block.fields["density"], real[level.level, loc])


def test_uneven_cells_keep_their_widths(tmp_path):
    path = str(tmp_path / "disk.athdf")
    real = write_athdf(path, 2, ratio=1.1)
    ds = _yt_load(path, {})
    assert float(ds.all_data()["index", "cell_volume"].sum()) == pytest.approx(1.0)
    assert float(ds.all_data()["gas", "density"].min()) >= 1.0
    assert ds.index.grids[0]["gas", "density"].shape == next(iter(real.values())).shape
