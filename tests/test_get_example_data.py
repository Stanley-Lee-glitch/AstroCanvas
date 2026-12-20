import importlib.util, json, pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("get_example_data", ROOT / "Tools" / "get_example_data.py")
ged = importlib.util.module_from_spec(spec); spec.loader.exec_module(ged)


def test_refresh_viewer_uses_repo_page_and_look(tmp_path):
    viewer = dict(path="Example/Star_Formation/Viewer", unzip_to="Example/Star_Formation")
    folder = tmp_path / viewer["path"]; folder.mkdir(parents=True)
    (folder / "index.html").write_text("old page"); (folder / "data.json").write_text("{}")
    (folder / "view.json").write_text('{"note": "old"}')
    assert ged.refresh_viewer(viewer, str(tmp_path)) == ["index.html", "view.json"]
    assert (folder / "index.html").read_text() == (ROOT / "Viewer" / "viewer.html").read_text()
    view = json.loads((folder / "view.json").read_text())
    assert "note" not in view and "core" not in view["camera"]["views"]


def test_refresh_viewer_keeps_inline_page(tmp_path):
    viewer = dict(path="Example/Inline_Only/Viewer", unzip_to="Example/Inline_Only")   # no view.json in the repo
    folder = tmp_path / viewer["path"]; folder.mkdir(parents=True)
    (folder / "index.html").write_text("self-contained page")
    assert ged.refresh_viewer(viewer, str(tmp_path)) == []
    assert (folder / "index.html").read_text() == "self-contained page"
