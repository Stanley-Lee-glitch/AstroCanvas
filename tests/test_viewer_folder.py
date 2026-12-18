"""Generic viewer page: data.json / view.json split, folder writing, and migration of old baked pages."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Viewer"))
import make_viewer as mv  # noqa: E402

AMR = dict(mode="amr", N=128, maxLevels=8, half=64.0, lo=-2.0, hi=8.0, start=0,
           frames=[dict(boxes=[[0, 0, 0, 64]], core=[1, 2, 3], label="snapshot 0", parts=["data/f000_0.png"])],
           bands=dict(centers=[0.0, 1.0], vmin=-0.3, vmax=1.3, base=0.003), views=dict(full=165, inner=2.6),
           coreViews=["inner"], camdir=[1, 0.75, 0.6],
           lines=[dict(name="Core", R=12.8, bmin=-6, bmax=-3, radius=0.004, points="AAAA", bmag="AAAA", offsets=[0, 1])])
GLASS = dict(mode="glass", N=64, half=0.5, frames=[dict(label="snapshot 0060", parts=["data/f000_0.png"])],
             layers=[dict(field="NI_fraction", label="N I", level=0.5, width=0.02, range=1.0, color=[0, 1, 1], gain=1.6, fade_faces=False)],
             tone=dict(percentile=99.95), fade=[0.42, 0.5], views=dict(default=2.0), camdir=[1, -1, 1])
IMPACT = dict(N=192, half=55.0, dmax=1.0, tlo=3.0, thi=4.4, frames=[dict(label="0 h", parts=[], mesh="data/mesh_0000.json")])


def test_split_keeps_data_and_look_apart():
    data, view = mv.split_meta(AMR, "Title", "Sub", "Note", "Search", 35)
    assert data["renderer"] == "volume" and data["frames"] == AMR["frames"]
    assert "bands" not in data and "views" not in data and "camdir" not in data
    assert view["bands"]["centers"] == [0.0, 1.0] and view["bands"]["cmap_range"] == [-0.3, 1.3]
    assert view["camera"] == dict(fov=35.0, direction=[1, 0.75, 0.6], views=dict(full=165, inner=2.6), follow_views=["inner"])
    assert data["lines"][0]["R"] == 12.8 and "bmin" not in data["lines"][0]
    assert view["lines"][0] == dict(id="core", name="Core", bmin=-6, bmax=-3, radius=0.004)

    data, view = mv.split_meta(GLASS)
    assert data["layers"] == [dict(field="NI_fraction", label="N I", level=0.5, width=0.02, range=1.0)]
    assert view["shells"] == [dict(field="NI_fraction", label="N I", color=[0, 1, 1], gain=1.6, fade_faces=False)]

    data, view = mv.split_meta(IMPACT, "Planet impact")
    assert data["renderer"] == "impact" and view["theme"] == "ember" and view["camera"]["views"]["Default"] == 90


def test_write_and_read_folder_roundtrip(tmp_path):
    data, view = mv.split_meta(AMR, "Title")
    mv.write_folder(tmp_path, data, view)
    assert (tmp_path / "index.html").read_text() == (mv.HERE / "viewer.html").read_text()
    written = json.loads((tmp_path / "data.json").read_text())
    assert written["lines"][0]["src"] == "data/lines_core.json" and "_arrays" not in written["lines"][0]
    assert json.loads((tmp_path / "data/lines_core.json").read_text())["offsets"] == [0, 1]
    assert json.loads((tmp_path / "view.json").read_text()) == view
    d2, v2 = mv.read_folder(tmp_path)
    assert v2 == view and d2["lines"][0]["_arrays"]["points"] == "AAAA"


def test_inline_folder_embeds_everything(tmp_path):
    data, view = mv.split_meta(GLASS, "Glass")
    mv.write_folder(tmp_path, data, view, inline=True)
    page = (tmp_path / "index.html").read_text()
    assert "window.ASTROVIS_INLINE" in page and '"Glass"' in page
    assert not (tmp_path / "data.json").exists()


def test_old_baked_page_is_migrated(tmp_path):
    old = ('<title>Old</title><meta name="claude:search" content="S"><div id="sub">Sub</div>'
           '<input id="fov" type="range" min="15" max="90" step="1" value="40"><p class="note">N</p>\n'
           f'const META = {json.dumps(GLASS)};\n')
    (tmp_path / "index.html").write_text(old)
    mv.update_folder(tmp_path)
    view = json.loads((tmp_path / "view.json").read_text())
    assert view["title"] == "Old" and view["camera"]["fov"] == 40.0 and view["note"] == "N"
    assert json.loads((tmp_path / "data.json").read_text())["mode"] == "glass"
    assert "const META = {" not in (tmp_path / "index.html").read_text()
