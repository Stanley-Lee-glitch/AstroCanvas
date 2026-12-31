
import numpy as np

from astrocanvas.backend.load.volume_data import FieldHierarchy, GridBlock
from astrocanvas.backend.snapshot_loop import _interpolate_field_hierarchy, export_sequence
from astrocanvas.backend.calculate.surface import drop_faces_inside
from astrocanvas.backend.calculate.surface import SurfaceData


def _block(value, le=(0, 0, 0), block_id=0):
    return GridBlock(block_id=block_id, left_edge=np.array(le, float), right_edge=np.array(le, float) + 1,
                     dims=np.array([2, 2, 2]), fields={"density": np.full((2, 2, 2), float(value)),
                                                       "other": np.full((2, 2, 2), 2.0 * value)})


def _snapshots(tmp_path, numbers):
    for n in numbers:
        (tmp_path / f"snap_{n:04d}.hdf5").write_text(str(n))
    return str(tmp_path)


def test_export_sequence_fills_missing_and_failed(tmp_path):
    (tmp_path / "in").mkdir()
    src = _snapshots(tmp_path / "in", [0, 1, 3, 4, 5])
    loads, written = [], {}

    def load_fn(path):
        n = int(open(path).read())
        loads.append(n)
        if n == 4:
            raise RuntimeError("broken snapshot")
        return _block(n)

    def write_fn(data, frame, interpolated):
        written[frame] = (data.fields["density"][0, 0, 0], data.fields["other"][0, 0, 0], interpolated)

    r = export_sequence(src, str(tmp_path / "out"), load_fn, write_fn)
    assert r["missing_snapshot_numbers"] == {2: 2}
    assert r["failed_frames"] == [4]
    assert r["interpolated_frames"] == [2, 4] and r["unfilled_frames"] == []
    assert written[2] == (2.0, 4.0, True)            # every field is interpolated
    assert written[4] == (4.0, 8.0, True)
    assert written[5][2] is False
    assert loads.count(5) == 2                       # neighbour of a failed frame is reloaded once
    assert [e["frame"] for e in r["exports"]] == [0, 1, 2, 3, 4, 5]


def test_export_sequence_start_frame_and_long_gap(tmp_path):
    (tmp_path / "in").mkdir()
    src = _snapshots(tmp_path / "in", [10, 11, 15, 16])
    written = {}
    r = export_sequence(src, str(tmp_path / "out"), lambda p: _block(int(open(p).read())),
                        lambda d, f, i: written.setdefault(f, i), start_frame=2, max_interp_gap=2)
    # slots: 10 11 12 13 14 15 16 -> positions 0..6; start_frame=2 keeps 12.., frames numbered from 2
    assert sorted(written) == [5, 6]
    assert r["unfilled_frames"] == [2, 3, 4]


def test_hierarchy_interpolation_skips_moved_boxes():
    def h(value, le):
        fh = FieldHierarchy(unit={}, layout="levels")
        fh.add_block(0, _block(value, block_id=0), cell_size=np.ones(3))
        fh.add_block(1, _block(value, le=le, block_id=1), cell_size=np.ones(3) / 2)
        return fh
    out = _interpolate_field_hierarchy(h(0, (0, 0, 0)), h(10, (0.5, 0, 0)), None, 0.5)
    assert list(out.levels) == [0] and out.layout == "levels"
    assert out.levels[0].blocks[0].fields["density"][0, 0, 0] == 5.0


def test_drop_faces_inside_child_box():
    v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [5, 5, 5], [6, 5, 5], [5, 6, 5]], float)
    s = SurfaceData(vertices=v, faces=np.array([[0, 1, 2], [3, 4, 5]]), normals=None)
    out = drop_faces_inside(s, [4, 4, 4], [7, 7, 7])
    assert out.faces.tolist() == [[0, 1, 2]]


def test_export_sequence_writes_manifest_after_every_frame(tmp_path):
    import json
    (tmp_path / "in").mkdir()
    src = _snapshots(tmp_path / "in", [0, 1, 2, 4])
    out = tmp_path / "out"
    seen = []

    def load_fn(path):
        b = _block(int(open(path).read()))
        b.time = 0.5 * int(open(path).read())
        return b

    def write_fn(block, frame, interpolated):
        if (out / "sequence.json").exists():      # the previous frames are already listed
            m = json.loads((out / "sequence.json").read_text())
            seen.append((frame, m["complete"], [f["frame"] for f in m["frames"]]))
        files = []
        for stream in ("Cloud_level_0", "Cloud_level_1"):
            d = out / stream
            d.mkdir(parents=True, exist_ok=True)
            p = d / f"{stream}_{frame:04d}.vdb"
            p.write_text("x")
            files.append(str(p))
        return {"files": files}

    result = export_sequence(src, str(out), load_fn, write_fn, interp_field="density",
                             manifest={"object_name": "Cloud", "field": "density"})
    m = json.loads((out / "sequence.json").read_text())
    assert result["manifest_path"] == str(out / "sequence.json")
    assert m["complete"] and m["object_name"] == "Cloud" and m["snapshot_step"] == 1
    assert [f["frame"] for f in m["frames"]] == [0, 1, 2, 3, 4]
    f3 = m["frames"][3]
    assert f3["interpolated"] and f3["snapshot_number"] == 3 and f3["source"] is None
    assert m["frames"][4]["time"] == 2.0 and m["frames"][4]["source"] == "snap_0004.hdf5"
    assert m["streams"]["Cloud_level_1"] == {"dir": "Cloud_level_1", "format": "vdb", "frames": [0, 1, 2, 3, 4]}
    assert m["astrocanvas_sequence"] == 2 and m["versions"]["numpy"]
    assert m["frames"][0]["files"][0] == "Cloud_level_0/Cloud_level_0_0000.vdb"
    assert (2, False, [0, 1]) in seen
