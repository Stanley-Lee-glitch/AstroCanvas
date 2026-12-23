"""
Read Athena++ .athdf files that were written with ghost zones (<output> ghost_zones = true).

Every meshblock of such a file also stores copies of its neighbours' cells. yt's own reader takes
them for real cells, so blocks overlap: where the refinement changes, the coarse block's copies
overwrite the fine block's real cells. The reader here gives yt the real cells only. Importing this
module registers it, and yt.load then picks it for files with ghost zones (and yt's own reader for
all others).
"""

import h5py
import numpy as np
from yt.frontends.athena_pp.data_structures import AthenaPPDataset, AthenaPPHierarchy
from yt.frontends.athena_pp.io import IOHandlerAthenaPP


def ghost_zones(f) -> np.ndarray:
    """
    Number of ghost cells on each side of a block, per axis, in an open .athdf file.

    The blocks at the low side of the domain (logical location 0) have their first real cell at
    the domain edge, so the cells before it are ghosts.
    """
    n = np.zeros(3, dtype=int)
    for k in range(3):
        first = np.flatnonzero(f["LogicalLocations"][:, k] == 0)
        if f.attrs["RootGridSize"][k] > 1 and len(first):
            faces = f[f"x{k + 1}f"][first[0]].astype(np.float64)
            n[k] = np.argmin(np.abs(faces - f.attrs[f"RootGridX{k + 1}"][0]))
    return n


class _RealCells:
    """A (variable, block, z, y, x) dataset of the file without its ghost cells."""

    def __init__(self, dataset, ghosts):
        self.dataset = dataset
        self.cells = tuple(slice(g, n - g) for g, n in zip(ghosts[::-1], dataset.shape[2:]))

    def __getitem__(self, key):
        return self.dataset[(*key[:2], *self.cells)]


class AthenaPPGhostIOHandler(IOHandlerAthenaPP):
    _dataset_type = "athena_pp_ghosts"

    def __init__(self, ds):
        super().__init__(ds)
        self._handle = {f"/{name}": _RealCells(ds._handle[f"/{name}"], ds.ghosts)
                        for name, _ in ds._field_map.values()}


class AthenaPPGhostHierarchy(AthenaPPHierarchy):
    def _parse_index(self):
        super()._parse_index()
        ghosts = self.dataset.ghosts
        for k, g in enumerate(ghosts):
            if g:
                faces = self._handle[f"x{k + 1}f"][:].astype(np.float64)
                self.grid_left_edge[:, k] = self.ds.arr(faces[:, g], "code_length")
                self.grid_right_edge[:, k] = self.ds.arr(faces[:, -1 - g], "code_length")
                self.grid_dimensions[:, k] -= 2 * g
        if self.dataset._nonuniform:
            for grid in self.grids:
                grid.cell_widths = [w[g:len(w) - g] for w, g in zip(grid.cell_widths, ghosts)]


class AthenaPPGhostDataset(AthenaPPDataset):
    """An .athdf file with ghost zones, without the ghost cells."""
    _index_class = AthenaPPGhostHierarchy

    def __init__(self, filename, dataset_type="athena_pp_ghosts", **kwargs):
        super().__init__(filename, dataset_type, **kwargs)

    def _parse_parameter_file(self):
        super()._parse_parameter_file()
        self.ghosts = ghost_zones(self._handle)

    @classmethod
    def _is_valid(cls, filename, *args, **kwargs):
        if not super()._is_valid(filename, *args, **kwargs):
            return False
        with h5py.File(filename, "r") as f:
            return bool(ghost_zones(f).any())
