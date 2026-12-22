import importlib.util, json, pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("get_example_data", ROOT / "Tools" / "get_example_data.py")
ged = importlib.util.module_from_spec(spec); spec.loader.exec_module(ged)


def test_refresh_viewer_uses_repo_page_and_look(tmp_path):
    viewer = dict(path="Example/Star_Formation/Viewer", unzip_to="Example/Star_Formation")
    folder = tmp_path / viewer["path"]; folder.mkdir(parents=True)
    (folder / "index.html").write_text("old page")
    (folder / "data.json").write_text(json.dumps({"frames": [{"label": "snapshot 105 · 2 levels"}], "lines": [{"id": "core", "R": 1}]}))
    (folder / "view.json").write_text('{"note": "old", "lines": [{"id": "core", "bmax": 7}]}')      # an older zip
    snapshots = [f"Example/Star_Formation/Data/x.{n:05d}.athdf" for n in (100, 105, 110)] + ["Example/Star_Formation/Output/x_0000.vdb"]
    assert ged.refresh_viewer(viewer, str(tmp_path), snapshots) == ["index.html", "blender.json", "data.json"]
    assert (folder / "blender.json").read_text() == (ROOT / "Example/Star_Formation/blender.json").read_text()
    data = json.loads((folder / "data.json").read_text())
    assert data["lines"] == [{"id": "core", "R": 1, "bmax": 7}] and data["frames"][0]["frame"] == 1      # as Blender counts
    assert not (folder / "view.json").exists()
    assert ged.refresh_viewer(viewer, str(tmp_path), snapshots) == ["index.html", "blender.json"]
    assert (folder / "index.html").read_text() == (ROOT / "Viewer" / "viewer.html").read_text()


def test_refresh_viewer_keeps_inline_page(tmp_path):
    viewer = dict(path="Example/Inline_Only/Viewer", unzip_to="Example/Inline_Only")   # no blender.json in the repo
    folder = tmp_path / viewer["path"]; folder.mkdir(parents=True)
    (folder / "index.html").write_text("self-contained page")
    assert ged.refresh_viewer(viewer, str(tmp_path)) == []
    assert (folder / "index.html").read_text() == "self-contained page"
