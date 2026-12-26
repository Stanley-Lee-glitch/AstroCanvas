import hashlib, importlib.util, io, json, os, pathlib, tarfile

import pytest

from astrocanvas.viewer.page import page_html

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("get_example_data", ROOT / "Tools" / "get_example_data.py")
ged = importlib.util.module_from_spec(spec); spec.loader.exec_module(ged)
VIEWER = dict(path="Example/Sedov_Blast/Viewer", unzip_to="Example/Sedov_Blast")


def viewer_folder(root):
    folder = root / VIEWER["path"]; folder.mkdir(parents=True)
    (folder / "index.html").write_text("old page"); (folder / "data.json").write_text("{}")
    (folder / "blender.json").write_text('{"from": "zip"}')
    return folder


def test_refresh_viewer_uses_repo_page_and_example_look(tmp_path):
    folder = viewer_folder(tmp_path)
    assert ged.refresh_viewer(VIEWER, str(tmp_path)) == ["index.html"]            # only the viewer downloaded: look from the zip
    assert (folder / "index.html").read_text(encoding="utf-8") == page_html()
    assert json.loads((folder / "blender.json").read_text()) == {"from": "zip"}
    (folder.parent / "blender.json").write_text('{"from": "example"}')
    assert ged.refresh_viewer(VIEWER, str(tmp_path)) == ["index.html", "blender.json"]
    assert json.loads((folder / "blender.json").read_text()) == {"from": "example"}


def test_refresh_viewer_keeps_inline_page(tmp_path):
    folder = tmp_path / VIEWER["path"]; folder.mkdir(parents=True)
    (folder / "index.html").write_text("self-contained page")
    assert ged.refresh_viewer(VIEWER, str(tmp_path)) == []
    assert (folder / "index.html").read_text() == "self-contained page"


def test_edited_settings_are_kept_but_wrong_size_data_is_not(tmp_path):
    (tmp_path / "f").write_text("edited")
    assert ged.have({"path": "f", "size": 1, "settings": True}, str(tmp_path))
    assert not ged.have({"path": "f", "size": 1}, str(tmp_path))
    assert not ged.have({"path": "missing", "size": 1, "settings": True}, str(tmp_path))


def test_archive_unpacks_only_the_wanted_files(tmp_path, monkeypatch):
    tar = tmp_path / "x.tar.gz"
    with tarfile.open(tar, "w:gz") as tf:
        for name in ("Set/run/snap_0", "Set/run/snap_1", "Set/run/._snap_1", "Set/run/log.txt", "Set/other/snap_9", "Set/run/../../../evil_snap"):
            info = tarfile.TarInfo(name); info.size = 3
            tf.addfile(info, io.BytesIO(b"abc"))
    arc = dict(url="https://example.org/x.tar.gz", size=tar.stat().st_size, sha256=hashlib.sha256(tar.read_bytes()).hexdigest(),
               folder="Set/run", members=["snap_*"], unzip_to="Example/X/Data")
    monkeypatch.setattr(ged, "download", lambda entry, dest, retries=4: pathlib.Path(dest).write_bytes(tar.read_bytes()))
    assert not ged.have_archive(arc, str(tmp_path))
    ged.download_archive(arc, str(tmp_path))
    assert ged.have_archive(arc, str(tmp_path))
    assert sorted(os.listdir(tmp_path / "Example/X/Data")) == [".download.json", "snap_0", "snap_1"]
    with pytest.raises(RuntimeError, match="unsafe path"):
        ged.download_archive(dict(arc, members=["*evil*"]), str(tmp_path))
    with pytest.raises(RuntimeError, match="checksum"):
        ged.download_archive(dict(arc, sha256="0"), str(tmp_path))


def test_site_lists_the_new_examples(tmp_path):
    (viewer_folder(tmp_path) / "preview.jpg").write_bytes(b"jpg")
    docs = tmp_path / "docs"; docs.mkdir()
    (docs / "Viewers.md").write_text(f"# Viewers\n\n{ged.MARK}\n\nend\n")
    ex = {"sedov_blast": dict(viewer=VIEWER, title="Sedov blast wave", description="An explosion.", credit="yt sample data"),
          "no_viewer": dict(description="-")}
    assert ged.build_site(str(docs), ex, str(tmp_path)) == 1
    page = (docs / "Viewers.md").read_text()
    assert "[Sedov blast wave](viewer/sedov-blast/index.html)" in page and "yt sample data" in page and ged.MARK not in page
    assert (docs / "viewer/sedov-blast/data.json").is_file()


def test_docs_have_the_marker_and_the_list_is_complete():
    assert ged.MARK in (ROOT / "Documentation" / "Viewers.md").read_text(encoding="utf-8")
    examples = json.loads((ROOT / "Tools" / "example_data.json").read_text(encoding="utf-8"))["examples"]
    for name, ex in examples.items():
        folder = ex["viewer"]["unzip_to"] + "/"
        paths = [f["path"] for f in ex["files"]]
        assert len(set(paths)) == len(paths) and all(p.startswith(folder) for p in paths), name
        settings = {f["path"][len(folder):] for f in ex["files"] if f.get("settings")}
        assert {"pipeline.json", "blender.json"} <= settings, name
        assert bool(ex.get("archive")) == bool(ex.get("credit")), name      # other people's data: say whose
        # the same four folders in Drive, after a download and after a run
        assert any(p.startswith("Data/") for p in settings) or ex.get("archive") or any("/Data/" in p for p in paths), name
        assert ex["viewer"]["path"] == folder + "Viewer", name
        assert (ex.get("output") or {}).get("path") == folder + "Output" or any(p.startswith(folder + "Output/") for p in paths), name
        assert any(p.startswith("Images/") for p in settings), name


def test_example_renders_go_to_images():
    for name, key in (("Star_Formation", "filepath"), ("Planet_Impact", "filepath"), ("Stromgren_Ionization_Front", "render_dir")):
        cfg = json.loads((ROOT / "tests" / "examples" / name / "blender.json").read_text(encoding="utf-8"))
        where = cfg["render"].get(key) if key == "filepath" else cfg["objects"]["shells"][key]
        assert where in ("Images", "Images/frame_"), name
