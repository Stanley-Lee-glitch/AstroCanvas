"""Tools/pack_viewer.py: a viewer folder -> a few large files + where each snapshot is in them."""
import gzip
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Tools"))
import pack_viewer  # noqa: E402


def _viewer(folder, n):
    (folder / "data").mkdir(parents=True)
    frames = []
    for i in range(n):
        parts = [f"data/p{i:04d}_{k}.png" for k in range(2)]
        for k, p in enumerate(parts):
            (folder / p).write_bytes(bytes([i % 256, k]) * (i % 7 + 1))
        (folder / f"data/mesh_{i:04d}.json").write_text(json.dumps({"np": i}))
        frames.append({"frame": i, "parts": parts, "mesh": f"data/mesh_{i:04d}.json"})
    (folder / "data.json").write_text(json.dumps({"renderer": "impact", "frames": frames}))
    (folder / "blender.json").write_text("{}")


def test_every_snapshot_is_found_again_in_under_100_files(tmp_path):
    _viewer(tmp_path / "Viewer", 1001)
    pack_viewer.main([str(tmp_path / "Viewer"), str(tmp_path / "out")])
    out = tmp_path / "out"
    assert len(list(out.iterdir())) < 100
    data = json.loads((out / "data.json").read_text())
    for i, f in enumerate(data["frames"]):
        no, pos, sizes = f["pack"]
        blob = (out / data["packs"]["files"][no]).read_bytes()
        got = []
        for n in sizes:
            got.append(blob[pos:pos + n])
            pos += n
        assert got[:2] == [(tmp_path / "Viewer" / p).read_bytes() for p in f["parts"]]
        assert json.loads(gzip.decompress(got[2])) == {"np": i}


def test_page_reads_the_snapshots_from_the_record(tmp_path):
    _viewer(tmp_path / "Viewer", 3)
    pack_viewer.main([str(tmp_path / "Viewer"), str(tmp_path / "out")])
    pack_viewer.main(["--record", "1234567", str(tmp_path / "out"), str(tmp_path / "web")])
    assert sorted(p.name for p in (tmp_path / "web").iterdir()) == ["blender.json", "data.json", "index.html"]
    url = json.loads((tmp_path / "web/data.json").read_text())["packs"]["url"]
    assert url.format(name="a.bin") == "https://zenodo.org/api/records/1234567/files/a.bin/content"


def test_missing_files_stop_it_before_anything_is_written(tmp_path):
    _viewer(tmp_path / "Viewer", 3)
    (tmp_path / "Viewer/data/p0002_1.png").unlink()
    with pytest.raises(SystemExit, match="missing"):
        pack_viewer.main([str(tmp_path / "Viewer"), str(tmp_path / "out")])
    assert not (tmp_path / "out").exists()
