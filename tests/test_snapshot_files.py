"""Which snapshot files a pipeline finds in its input folder."""
import os

from astrocanvas.backend.snapshot_loop import collect_snapshot_files


def test_patterns_in_the_folder_and_in_subfolders(tmp_path):
    for name in ("DD0002/DD0002", "DD0010/DD0010", "DD0010/DD0010.cpu0000", "snap_2.hdf5", "snap_10.hdf5", "notes.txt"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x")

    def found(patterns=None):
        return [os.path.relpath(f, tmp_path).replace(os.sep, "/") for f in collect_snapshot_files(str(tmp_path), patterns)]
    assert found() == ["snap_2.hdf5", "snap_10.hdf5"]                                    # sorted by number
    assert found("DD????/DD????") == ["DD0002/DD0002", "DD0010/DD0010"]              # Enzo: one folder per snapshot
