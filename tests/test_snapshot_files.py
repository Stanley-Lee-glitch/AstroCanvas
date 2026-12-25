"""Which snapshot files a pipeline finds in its input folder."""
import os

import pytest

from astrocanvas.backend.settings import ConfigError
from astrocanvas.backend.snapshot_loop import collect_snapshot_files


def make(folder, *names):
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x")


def found(folder, patterns=None):
    return [os.path.relpath(f, folder).replace(os.sep, "/") for f in collect_snapshot_files(str(folder), patterns)]


def test_patterns_in_the_folder_and_in_subfolders(tmp_path):
    make(tmp_path, "DD0002/DD0002", "DD0010/DD0010", "DD0010/DD0010.cpu0000", "snap_2.hdf5", "snap_10.hdf5",
         "plt00005/Header", "notes.txt")
    assert found(tmp_path, "*.hdf5") == ["snap_2.hdf5", "snap_10.hdf5"]                 # sorted by number
    assert found(tmp_path, "DD????/DD????") == ["DD0002/DD0002", "DD0010/DD0010"]    # Enzo: one folder per snapshot
    assert found(tmp_path, "plt*") == ["plt00005"]                                     # AMReX: the folder is the snapshot


@pytest.mark.parametrize("files, snapshots", [
    (["snap_2.hdf5", "snap_10.hdf5", "notes.txt"], ["snap_2.hdf5", "snap_10.hdf5"]),
    (["disk.out1.00000.athdf"], ["disk.out1.00000.athdf"]),
    (["wind_4lev_hdf5_plt_cnt_0002", "wind_4lev_hdf5_plt_cnt_0010", "wind_4lev_hdf5_part_0002", "flash.par"],
     ["wind_4lev_hdf5_plt_cnt_0002", "wind_4lev_hdf5_plt_cnt_0010"]),
    (["WD_hdf5_chk_1000.hdf5"], ["WD_hdf5_chk_1000.hdf5"]),
    ([f"DD000{i}/data000{i}{e}" for i in (1, 2) for e in ("", ".hierarchy", ".boundary", ".cpu0000")] + ["OutputLog"],
     ["DD0001/data0001", "DD0002/data0002"]),
    (["output_00002/info_00002.txt", "output_00002/amr_00002.out00001", "output_00010/info_00010.txt"],
     ["output_00002/info_00002.txt", "output_00010/info_00010.txt"]),
    (["plt00100/Header", "plt00100/Level_0/Cell_H", "plt99999/Header", "plt100000/Header", "plt00200/job_info",
      "plt00100.old.0001/Header", "chk00100/Header"], ["plt00100", "plt99999", "plt100000"]),
    (["id0/Blast.0100.vtk", "id0/lev1/Blast-lev1.0100.vtk", "id1/Blast-id1.0100.vtk"], ["id0/Blast.0100.vtk"]),
    (["Blast.0002.vtk", "Blast.0010.vtk"], ["Blast.0002.vtk", "Blast.0010.vtk"]),
], ids=["hdf5", "athena++", "flash", "flash with extension", "enzo", "ramses", "amrex", "athena mpi", "athena"])
def test_usual_names_need_no_pattern(tmp_path, files, snapshots):
    make(tmp_path, *files)
    assert found(tmp_path) == snapshots


def test_two_series_ask_for_a_pattern(tmp_path):
    make(tmp_path, "sedov_hdf5_plt_cnt_0000", "sedov_hdf5_plt_cnt_0001", "sedov_hdf5_chk_0000")
    with pytest.raises(ConfigError, match="more than one series") as e:
        found(tmp_path)
    assert '2 FLASH ("sedov_hdf5_plt_cnt_[0-9]*")' in str(e.value)
    assert found(tmp_path, "sedov_hdf5_plt_cnt_[0-9]*") == ["sedov_hdf5_plt_cnt_0000", "sedov_hdf5_plt_cnt_0001"]


def test_nothing_found_lists_the_folder(tmp_path):
    make(tmp_path, "snapshot_200", "run/log")
    with pytest.raises(FileNotFoundError) as e:
        found(tmp_path)
    assert "run/, snapshot_200" in str(e.value) and '"pattern": "snapshot_*"' in str(e.value)
    with pytest.raises(FileNotFoundError, match=r"match \*\.hdf5"):
        found(tmp_path, "*.hdf5")
