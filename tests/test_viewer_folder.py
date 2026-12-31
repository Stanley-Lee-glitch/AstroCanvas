"""Viewer builder: data.json from a pipeline output folder (sidecars + .npz arrays, no openvdb needed)."""
import json
import pathlib
import sys

import numpy as np
import pytest

from astrocanvas.backend.calculate.camera_path import camera_track
from astrocanvas.viewer import build as mv

pytest.importorskip("PIL")


def _grid(path, grids, extra, bounds):
    """A .vdb's sidecar + its .npz copy (what the pipeline writes with "npz": true), without openvdb."""
    path = pathlib.Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    side = dict(astrocanvas_vdb=1, vdb=path.name, written=["npz"], object_name=path.parent.name, scale=1.0, extra=extra,
                bounds=dict(left_edge=bounds[0], right_edge=bounds[1]),
                grids=[{**dict(name=n, field=n, log=False, range=[float(a.min()), float(a.max())], background=0.0,
                               left_edge=le, right_edge=[l + d * s for l, s in zip(le, a.shape)], cell_size=[d] * 3,
                               dims=list(a.shape)), **kw} for n, (a, le, d, kw) in grids.items()])
    pathlib.Path(str(path) + ".json").write_text(json.dumps(side))
    np.savez(str(path)[:-4] + ".npz", **{n: g[0] for n, g in grids.items()})


def _amr_output(out):
    frames, rng = [], [np.inf, -np.inf]
    for f, peak in enumerate([1.0, 2.0, 7.0, 7.0]):
        core = dict(position=[1.0, 0.0, 0.0], max=peak)
        files = []
        for lvl, (le, d) in enumerate([([-50.0] * 3, 12.5), ([-12.5] * 3, 3.125)]):
            a = np.full((8, 8, 8), peak - lvl, np.float32); a[0, 0, 0] = -1.0
            name = f"Cloud_level_{lvl}/Cloud_level_{lvl}_{f:04d}.vdb"
            dist = dict(field="density", log=True, min=-1.0, max=peak, percentiles={"1": -1.0})
            _grid(out / name, {"density": (a, le, d, {})}, dict(level=lvl, core=core, distribution=dist),
                  ([-50.0] * 3, [50.0] * 3))
            files.append(name); rng = [min(rng[0], -1.0), max(rng[1], peak)]
        frames.append(dict(frame=f, snapshot_number=5 * f, time=0.1 * f, files=files,
                           facts={"Cloud": {"core": core}}))
    seq = dict(astrocanvas_sequence=2, frames=frames, objects=[dict(name="Cloud", type="volume", kind="volume")],
               object_name="Cloud", field_ranges={"Cloud": {"density": rng}})
    seq["camera_track"] = json.loads(json.dumps(camera_track({f["frame"]: f["facts"]["Cloud"]["core"] for f in frames}, 5)))
    (out / "sequence.json").write_text(json.dumps(seq))


def test_amr_levels_bands_and_camera_from_the_output(tmp_path):
    _amr_output(tmp_path / "Output")
    (tmp_path / "blender.json").write_text(json.dumps({"html": {"title": "Cloud"}, "camera": {"views": {"full": 165, "inner": 2.6}}}))
    mv.build(tmp_path / "Output", tmp_path / "viewer", res=8)
    data = json.loads((tmp_path / "viewer/data.json").read_text())
    view = json.loads((tmp_path / "viewer/blender.json").read_text())
    assert view["html"]["title"] == "Cloud"                                   # blender.json next to Output/ is used
    assert data["mode"] == "amr" and data["N"] == 8 and data["lo"] == -1 and data["hi"] == 7
    f = data["frames"][2]
    assert f["boxes"] == [[0.0, 0.0, 0.0, 50.0], [0.0, 0.0, 0.0, 12.5]] and f["peak"] == 7.0 and f["snap"] == 10
    assert [x["frame"] for x in data["frames"]] == [0, 1, 2, 3]         # what the page exports for Blender
    assert len(f["parts"]) == 1 and (tmp_path / "viewer" / f["parts"][0]).exists()
    assert data["bands"]["levels"]                                    # automatic, from the sidecars
    path = data["autocam"]["path"]
    assert path[0][3] == 0 and path[-1][3] == 1 and data["autocam"]["auto"]
    # form_value in blender.json overrides the stored track: computed again from the stored cores
    (tmp_path / "blender.json").write_text(json.dumps({"camera": {"form_value": 100}}))
    mv.build(tmp_path / "Output", tmp_path / "viewer2", res=8)
    data2 = json.loads((tmp_path / "viewer2/data.json").read_text())
    assert data2["autocam"]["form_value"] == 100 and all(p[3] == 0 for p in data2["autocam"]["path"])


def test_viewer_command_builds_and_updates(tmp_path):
    from astrocanvas.cli import main
    _amr_output(tmp_path / "Output")
    folder = tmp_path / "viewer"
    assert main(["viewer", str(tmp_path / "Output"), "--out", str(folder), "--res", "8", "--every", "2"]) == 0
    assert [f["frame"] for f in json.loads((folder / "data.json").read_text())["frames"]] == [0, 2]
    page = (folder / "index.html").read_text()
    (folder / "index.html").write_text("old page")
    assert main(["viewer", "--update", str(folder)]) == 0
    assert (folder / "index.html").read_text() == page
    for bad in (["viewer"], ["viewer", str(tmp_path / "Output")], ["viewer", "x", "--update", str(folder)]):
        with pytest.raises(SystemExit):
            main(bad)


def test_a_snapshot_without_a_core_uses_the_nearest_camera(tmp_path):
    _amr_output(tmp_path / "Output")
    seq = json.loads((tmp_path / "Output/sequence.json").read_text())
    del seq["camera_track"]["frames"]["0"]                      # e.g. still uniform gas: no density peak
    (tmp_path / "Output/sequence.json").write_text(json.dumps(seq))
    mv.build(tmp_path / "Output", tmp_path / "viewer", res=8)
    path = json.loads((tmp_path / "viewer/data.json").read_text())["autocam"]["path"]
    assert len(path) == 4 and path[0] == path[1]


def test_glass_shells_from_the_band_sidecar(tmp_path):
    out = tmp_path / "Output"
    a = np.linspace(0, 1, 16 ** 3, dtype=np.float32).reshape(16, 16, 16)
    layers = [dict(field="NI_fraction", mode="contour", level=0.5, width=0.02, grid="NI_fraction"),
              dict(field="NII_fraction", mode="ridge", level=0.9, width=0.04, grid="NII_fraction_ridge")]
    _grid(out / "Ions/Ions_0000.vdb", {"NI_fraction": (a, [-0.5] * 3, 1 / 16, {}),
                                       "NII_fraction_ridge": (a * 3, [-0.5] * 3, 1 / 16, {})},
          dict(layout="glass_bands", layers=layers), ([-0.5] * 3, [0.5] * 3))
    (out / "sequence.json").write_text(json.dumps(dict(
        astrocanvas_sequence=2, objects=[dict(name="Ions", type="volume", kind="volume")],
        frames=[dict(frame=0, snapshot_number=60, files=["Ions/Ions_0000.vdb"])])))
    mv.build(out, tmp_path / "viewer")
    data = json.loads((tmp_path / "viewer/data.json").read_text())
    assert data["mode"] == "glass" and data["N"] == 16 and data["half"] == 0.5
    assert [l["label"] for l in data["layers"]] == ["N I", "N II"]
    assert data["layers"][0]["range"] == 1.0 and data["layers"][1]["range"] == 1.35
    assert data["frames"][0]["planes"] == 2 * 16


def test_glass_shells_with_both_modes(tmp_path):
    out = tmp_path / "Output"
    a = np.linspace(0, 0.8, 16 ** 3, dtype=np.float32).reshape(16, 16, 16)
    layers = [dict(field="NII_fraction", mode="ridge", level=0.9, width=0.04, grid="NII_fraction_ridge",
                   other=dict(mode="contour", level=0.4, width=0.04, grid="NII_fraction"))]
    _grid(out / "Ions/Ions_0000.vdb", {"NII_fraction": (a, [-0.5] * 3, 1 / 16, {}),
                                       "NII_fraction_ridge": (a * 3, [-0.5] * 3, 1 / 16, {})},
          dict(layout="glass_bands", layers=layers), ([-0.5] * 3, [0.5] * 3))
    (out / "sequence.json").write_text(json.dumps(dict(
        astrocanvas_sequence=2, objects=[dict(name="Ions", type="volume", kind="volume")],
        frames=[dict(frame=0, snapshot_number=60, files=["Ions/Ions_0000.vdb"])])))
    mv.build(out, tmp_path / "viewer")
    data = json.loads((tmp_path / "viewer/data.json").read_text())
    l = data["layers"][0]
    assert (l["mode"], l["range"]) == ("ridge", 1.35) and data["frames"][0]["planes"] == 2 * 16
    assert l["other"] == dict(mode="contour", level=0.4, width=0.04, range=0.8, channel=1)


def test_inline_folder_embeds_everything(tmp_path):
    mv.write_folder(tmp_path, dict(renderer="volume", mode="glass", frames=[]), {"title": "Glass"}, inline=True)
    page = (tmp_path / "index.html").read_text()
    assert "window.ASTROCANVAS_INLINE" in page and '"Glass"' in page
    assert not (tmp_path / "data.json").exists()


def _extract_inline_payload(html_text):
    marker = "window.ASTROCANVAS_INLINE = "
    start = html_text.index(marker) + len(marker)
    end = html_text.index(";</script>", start)
    return json.loads(html_text[start:end].replace("<\\/", "</"))


def test_view_amr_dataset_without_openvdb(tmp_path, monkeypatch):
    yt = pytest.importorskip("yt")
    import astrocanvas

    monkeypatch.setitem(sys.modules, "openvdb", None)
    grid_data = [
        {
            "left_edge": [0.0, 0.0, 0.0],
            "right_edge": [1.0, 1.0, 1.0],
            "level": 0,
            "dimensions": [8, 8, 8],
            "density": np.linspace(1.0, 10.0, 8 ** 3, dtype=np.float64).reshape(8, 8, 8),
        },
        {
            "left_edge": [0.25, 0.25, 0.25],
            "right_edge": [0.75, 0.75, 0.75],
            "level": 1,
            "dimensions": [8, 8, 8],
            "density": np.linspace(10.0, 100.0, 8 ** 3, dtype=np.float64).reshape(8, 8, 8),
        },
    ]
    ds = yt.load_amr_grids(grid_data, [8, 8, 8], bbox=np.array([[0.0, 1.0], [0.0, 1.0], [0.0, 1.0]]))

    out_html = tmp_path / "amr_view.html"
    res_path = astrocanvas.view(ds, field="density", layout="levels", res=8, out=out_html)
    assert res_path == out_html and out_html.exists()
    page = out_html.read_text(encoding="utf-8")
    assert "window.ASTROCANVAS_INLINE" in page
    assert "data:image/png;base64," in page

    # Verify space={"center": True, "fit": 100.0} centres and scales box to [-50, 50]
    payload = _extract_inline_payload(page)
    assert payload["data"]["half"] == pytest.approx(50.0)
    assert payload["data"]["frames"][0]["boxes"][0] == pytest.approx([0.0, 0.0, 0.0, 50.0])

    # Verify center/size region cropping on AMR
    crop_html = tmp_path / "amr_crop.html"
    astrocanvas.view(ds, field="density", layout="levels", res=4, center=[0.5, 0.5, 0.5], size=0.5, out=crop_html)
    crop_payload = _extract_inline_payload(crop_html.read_text(encoding="utf-8"))
    assert crop_payload["data"]["half"] == pytest.approx(50.0)
    assert crop_payload["data"]["frames"][0]["boxes"][0] == pytest.approx([0.0, 0.0, 0.0, 50.0])

    with pytest.raises(ValueError, match="size"):
        astrocanvas.view(ds, field="density", center=[0.5, 0.5, 0.5])

    # Also test interactive return (IPython.display.HTML when available, else str)
    widget = astrocanvas.view(ds, field="density", layout="levels", res=8, height=500)
    raw = widget.html if hasattr(widget, "html") else widget
    assert "window.ASTROCANVAS_INLINE" in raw
    if hasattr(widget, "data"):
        assert "<iframe" in widget.data and "height:500px" in widget.data


def test_view_particles_dataset_without_openvdb(tmp_path, monkeypatch):
    yt = pytest.importorskip("yt")
    import astrocanvas

    monkeypatch.setitem(sys.modules, "openvdb", None)
    rng = np.random.default_rng(42)
    n = 64
    pdata = {
        "particle_position_x": rng.uniform(0.1, 0.9, n),
        "particle_position_y": rng.uniform(0.1, 0.9, n),
        "particle_position_z": rng.uniform(0.1, 0.9, n),
        "particle_mass": np.full(n, 1.0 / n),
        "smoothing_length": np.full(n, 0.05),
    }
    ds = yt.load_particles(pdata, bbox=np.array([[0.0, 1.0], [0.0, 1.0], [0.0, 1.0]]))

    out_html = tmp_path / "sph_view.html"
    res_path = astrocanvas.view(ds, field="density", ptype="io", res=16, out=out_html)
    assert res_path == out_html and out_html.exists()
    page = out_html.read_text(encoding="utf-8")
    assert "window.ASTROCANVAS_INLINE" in page
    assert "data:image/png;base64," in page
    payload = _extract_inline_payload(page)
    assert payload["data"]["half"] == pytest.approx(50.0)
    assert payload["data"]["frames"][0]["boxes"][0] == pytest.approx([0.0, 0.0, 0.0, 50.0])

    # Verify center/size region cropping on SPH (both explicit center and default mass-weighted center)
    crop_html = tmp_path / "sph_crop.html"
    astrocanvas.view(ds, field="density", ptype="io", res=16, center=[0.5, 0.5, 0.5], size=0.6, out=crop_html)
    crop_payload = _extract_inline_payload(crop_html.read_text(encoding="utf-8"))
    assert crop_payload["data"]["half"] == pytest.approx(50.0)
    assert crop_payload["data"]["frames"][0]["boxes"][0] == pytest.approx([0.0, 0.0, 0.0, 50.0])

    crop_default_html = tmp_path / "sph_crop_default.html"
    astrocanvas.view(ds, field="density", ptype="io", res=16, size=0.6, out=crop_default_html)
    crop_default_payload = _extract_inline_payload(crop_default_html.read_text(encoding="utf-8"))
    assert crop_default_payload["data"]["half"] == pytest.approx(50.0)


def test_volume_data_json_carries_units_and_log(tmp_path):
    out = tmp_path / "Output"
    a = np.linspace(-1.0, 5.0, 8 ** 3, dtype=np.float32).reshape(8, 8, 8)
    dist = dict(field="density", log=True, min=-1.0, max=5.0, percentiles={"1": -1.0})
    _grid(out / "Cloud_level_0/Cloud_level_0_0000.vdb",
          {"density": (a, [-10.0] * 3, 2.5, {"log": True, "units": "code_mass/code_length**3"})},
          dict(level=0, distribution=dist), ([-10.0] * 3, [10.0] * 3))
    seq = dict(astrocanvas_sequence=2, objects=[dict(name="Cloud", type="volume", kind="volume")],
               object_name="Cloud", field_ranges={"Cloud": {"density": [-1.0, 5.0]}},
               frames=[dict(frame=0, snapshot_number=0, time=0.0, files=["Cloud_level_0/Cloud_level_0_0000.vdb"])])
    (out / "sequence.json").write_text(json.dumps(seq))
    mv.build(out, tmp_path / "viewer", res=8)
    data = json.loads((tmp_path / "viewer/data.json").read_text())
    assert data["units"] == "code_mass/code_length**3"
    assert data["log"] is True
    assert data["field"] == "density"
    # 8-bit quantisation round-trip accuracy used by the browser probe
    from astrocanvas.viewer.build import quantise
    q = quantise(a, data["lo"], data["hi"])
    inv = data["lo"] + (q / 255.0) * (data["hi"] - data["lo"])
    assert np.max(np.abs(inv - a)) <= (data["hi"] - data["lo"]) / 255.0 + 1e-6


def test_viewer_html_has_slice_and_probe():
    html = (pathlib.Path(__file__).resolve().parents[1] / "astrocanvas" / "viewer" / "viewer.html").read_text()
    for token in ("Slice &amp; Probe", 'id="sl_on"', 'id="sl_axes"', 'id="sl_pos"', 'id="sl_only"', 'id="probe"',
                  "sampleVal(", "cmapLut", "slAxis", "function probeAt(", "META.units", "META.log"):
        assert token in html, f"missing {token!r} in viewer.html"


def test_viewer_html_has_ux_amendments():
    html = (pathlib.Path(__file__).resolve().parents[1] / "astrocanvas" / "viewer" / "viewer.html").read_text()
    for token in (
        "function effectiveLevels()",
        "'spacing'",
        'id="custom_levels"',
        'id="apply_levels"',
        'id="reset_levels"',
        "def-tick",
        "function bScaleWindow(",
        "function syncBScaleUI(",
        'id="bscale_lo"',
        'id="bscale_hi"',
        'id="lcmap"',
        'id="kf_details"',
        'id="kf_add_preset"',
        'id="kf_add_cur"',
        'id="kf_reset"',
    ):
        assert token in html, f"missing {token!r} in viewer.html"


def _volume_output(out, files):
    """An output folder with one snapshot of a volume: {file name: (grids, level or None)}."""
    lo, hi = np.inf, -np.inf
    for name, (grids, level) in files.items():
        lo = min([lo] + [float(g[0].min()) for g in grids.values()]); hi = max([hi] + [float(g[0].max()) for g in grids.values()])
        dist = dict(field="density", log=True, min=lo, max=hi, percentiles={"1": lo})
        _grid(out / name, grids, dict(distribution=dist, **({} if level is None else {"level": level})), ([-50.0] * 3, [50.0] * 3))
    (out / "sequence.json").write_text(json.dumps(dict(
        astrocanvas_sequence=2, frames=[dict(frame=0, files=list(files))], object_name="Box",
        objects=[dict(name="Box", type="volume", kind="volume")], field_ranges={"Box": {"density": [lo, hi]}})))


def test_the_data_box_is_not_the_drawn_cube(tmp_path):
    """A grid coarser than the page's cube, or not a cube, is drawn in a wider cube: the page gets the real box."""
    a = np.random.default_rng(1).uniform(0, 3, (8, 4, 4)).astype(np.float32)
    _volume_output(tmp_path / "Output", {"Box/Box_0000.vdb": ({"density": (a, [-50.0, -25.0, -25.0], 12.5, {})}, 0)})
    mv.build(tmp_path / "Output", tmp_path / "viewer", res=16)
    data = json.loads((tmp_path / "viewer/data.json").read_text())
    assert data["frames"][0]["boxes"][0][3] == 100                    # 16 cells of the grid's size
    assert data["frames"][0]["box"] == [[-50.0, -25.0, -25.0], [50.0, 25.0, 25.0]] and data["half"] == 50


def _block(lo, n, d):
    x, y, z = np.meshgrid(*[l + (np.arange(n) + 0.5) * d for l in lo], indexing="ij")
    return (x + 2 * y - z).astype(np.float32), np.array(lo, float), d


def test_every_block_of_a_snapshot_is_shown(tmp_path):
    """layout "blocks" writes many blocks in one file; the page used to show only the first one."""
    from astrocanvas.viewer.build import join_blocks
    corners = [(x, y, z) for x in (-8, 0) for y in (-8, 0) for z in (-8, 0)]
    coarse = [_block(c, 4, 2.0) for c in corners if c != (0, 0, 0)]   # the last eighth is refined
    fine = [_block((x, y, z), 4, 1.0) for x in (0, 4) for y in (0, 4) for z in (0, 4)]
    levels = join_blocks(fine + coarse)
    assert [d for _, _, d in levels] == [2.0, 1.0]
    for A, le, d in levels:
        assert A.shape == (8, 8, 8)
        np.testing.assert_allclose(A, _block(le, 8, d)[0], atol=1e-5)
    # two refined corners: the cells between them come from the coarser level
    part = join_blocks([_block(c, 4, 2.0) for c in corners] + [_block((-8, -8, -8), 4, 1.0), _block((4, 4, 4), 4, 1.0)])[1]
    assert part[0].shape == (16, 16, 16)
    np.testing.assert_allclose(part[0][1:-1, 1:-1, 1:-1], _block((-8, -8, -8), 16, 1.0)[0][1:-1, 1:-1, 1:-1], atol=1e-4)

    grids = {f"Box_l0_b{i}": (*_block(c, 4, 2.0)[:2], 2.0, dict(field="density")) for i, c in enumerate(corners)}
    grids = {k: (a, le.tolist(), d, kw) for k, (a, le, d, kw) in grids.items()}
    _volume_output(tmp_path / "Output", {"Box/Box_0000.vdb": (grids, None)})
    mv.build(tmp_path / "Output", tmp_path / "viewer", res=8)
    f = json.loads((tmp_path / "viewer/data.json").read_text())["frames"][0]
    assert f["boxes"] == [[0.0, 0.0, 0.0, 8.0]] and f["box"] == [[-8.0] * 3, [8.0] * 3]


@pytest.mark.parametrize("scale", [1e-26, 1.0, 1e7])
def test_view_signed_field_is_linear_in_its_own_units(tmp_path, scale):
    yt = pytest.importorskip("yt")
    import astrocanvas

    v = np.linspace(-2.0, 3.0, 8 ** 3).reshape(8, 8, 8) * scale
    ds = yt.load_uniform_grid({"density": np.ones((8, 8, 8)), "wind": v}, [8, 8, 8])
    page = astrocanvas.view(ds, field="wind", vtype="stream", res=8, out=tmp_path / "wind.html")
    data = _extract_inline_payload(page.read_text(encoding="utf-8"))["data"]
    assert data["log"] is False
    assert (data["lo"], data["hi"]) == pytest.approx((-2 * scale, 3 * scale), abs=0, rel=1e-5)
    bands = data["bands"]
    assert len(set(bands["levels"])) == 10 and data["lo"] < min(bands["levels"]) and max(bands["levels"]) < data["hi"]
    assert bands["amplitude"]["slope"] == 0 and 0 < bands["width"] < 0.05 * 5 * scale


def test_view_uses_yt_plot_settings(tmp_path):
    """Units, log and colours of astrocanvas.view are the ones yt plots the field with."""
    yt = pytest.importorskip("yt")
    import astrocanvas

    a = np.logspace(0, 3, 8 ** 3).reshape(8, 8, 8)
    ds = yt.load_uniform_grid({"density": (a, "code_mass/code_length**3"), "velocity_x": (a, "pc/Myr")}, [8, 8, 8],
                              length_unit=(1.0, "pc"), mass_unit=(1.0, "Msun"), time_unit=(1.0, "Myr"))
    page = lambda f: _extract_inline_payload(astrocanvas.view(ds, field=f, res=8, out=tmp_path / f"{f}.html").read_text(encoding="utf-8"))["data"]

    d = page("density")
    top = np.log10(float(ds.quan(1e3, "Msun/pc**3").to("g/cm**3")))
    assert d["units"] == "g/cm**3" and d["log"] is True
    assert d["bands"]["cmap"] == "arbre" and d["bands"]["cmap_range"] == pytest.approx([top - 3, top], abs=1e-4)

    levels, slope = d["bands"]["levels"], d["bands"]["amplitude"]["slope"]
    assert slope == pytest.approx(min(1, 3 / (levels[-1] - levels[0])), abs=0.01)

    v = page("velocity_x")                             # yt plots velocity components linearly, positive or not
    assert v["units"] == "cm/s" and v["log"] is False
    assert v["hi"] == pytest.approx(float(ds.quan(1e3, "pc/Myr").to("cm/s")), rel=1e-5)


def test_view_particle_density_in_yt_units(tmp_path):
    yt = pytest.importorskip("yt")
    import astrocanvas

    rng = np.random.default_rng(1)
    n = 200
    p = {f"particle_position_{x}": rng.uniform(0.2, 0.8, n) for x in "xyz"}
    p.update(particle_mass=np.full(n, 1.0 / n), smoothing_length=np.full(n, 0.1))
    tops = []
    for mass in (1.0, 1e3):
        ds = yt.load_particles(p, bbox=np.array([[0.0, 1.0]] * 3), length_unit=(1.0, "pc"), mass_unit=(mass, "Msun"))
        d = _extract_inline_payload(astrocanvas.view(ds, ptype="io", res=16, out=tmp_path / "p.html").read_text(encoding="utf-8"))["data"]
        assert d["units"] == "g/cm**3"
        tops.append(d["bands"]["cmap_range"][1])
    assert tops[1] - tops[0] == pytest.approx(3, abs=1e-3) and -23 < tops[0] < -20


def test_yt_log_field_stays_log_over_many_powers_of_ten():
    from types import SimpleNamespace
    from astrocanvas.viewer.quick_view import _volume_distribution
    vol = SimpleNamespace(fields={"f": np.logspace(-40, 0, 1000).reshape(10, 10, 10)})
    assert _volume_distribution(vol, "f", None, yt_log=True)["log"] is True         # faint SPH kernel edges
    assert _volume_distribution(vol, "f", None, yt_log=False)["log"] is False
    assert _volume_distribution(vol, "f", None)["log"] is False
    vol.fields["f"][0, 0, 0] = -1.0
    assert _volume_distribution(vol, "f", None, yt_log=True)["log"] is False        # a signed field, e.g. radial_velocity


def _surface_output(out, volume=True, fields=None):
    """Two snapshots of a ball: a surface with a "speed" attribute and 300 particles; the volume holds plain density."""
    from skimage.measure import marching_cubes
    from astrocanvas.backend.calculate.surface import SurfaceData
    from astrocanvas.backend.export.h5 import save
    from astrocanvas.backend.load.particle_data import SPHFields, SPHParticleData
    c = np.linspace(-9.375, 9.375, 16)
    r = np.sqrt(sum(x ** 2 for x in np.meshgrid(c, c, c, indexing="ij")))
    frames, rng = [], np.random.default_rng(0)
    for k in range(2):
        files = []
        if volume:
            a = (-r / 5 + k).astype(np.float32)
            _grid(out / f"Box/Box_{k:04d}.vdb", {"density": (a, [-10.0] * 3, 1.25, {})},
                  dict(distribution=dict(field="density", log=True, min=-3.3, max=1.0, percentiles={"1": -3.0})), ([-10.0] * 3, [10.0] * 3))
            files.append(f"Box/Box_{k:04d}.vdb")
        v, f, n, _ = marching_cubes(-r, -(5.0 + k), spacing=(1.25,) * 3)
        v = v - 9.375
        surface = SurfaceData(vertices=v, faces=f, normals=n, attributes={"speed": v[:, 0], "zmetal": 10 ** (v[:, 2] / 3)})
        p = rng.uniform(-9, 9, (300, 3))
        points = SPHParticleData(coordinates=p, fields=SPHFields(data=fields or {"density": 10 ** (p[:, 1] / 3)}),
                                 time=0.0, units={}, left_edge=np.full(3, -10.0), right_edge=np.full(3, 10.0))
        for name, item in (("Skin", surface), ("Dust", points)):
            path = out / name / f"{name}_{k:04d}.h5"; path.parent.mkdir(parents=True, exist_ok=True)
            save(str(path), {name: item}); files.append(f"{name}/{name}_{k:04d}.h5")
        frames.append(dict(frame=k, snapshot_number=k, time=float(k), files=files))
    objects = ([dict(name="Box", type="volume")] if volume else []) + [dict(name="Skin", type="surface"), dict(name="Dust", type="particles")]
    (out / "sequence.json").write_text(json.dumps(dict(astrocanvas_sequence=2, frames=frames, objects=objects, object_name="Ball",
                                                       field_ranges={"Box": {"density": [-3.3, 1.0]}} if volume else {})))


@pytest.mark.parametrize("volume", [True, False])
def test_surfaces_and_particles_of_any_data(tmp_path, volume):
    """Not only Planet Impact: any fields, with a volume of any field or none."""
    pytest.importorskip("skimage"); pytest.importorskip("h5py")
    _surface_output(tmp_path / "Output", volume)
    mv.build(tmp_path / "Output", tmp_path / "viewer", res=16)
    data = json.loads((tmp_path / "viewer/data.json").read_text())
    assert data["renderer"] == "volume" and data.get("empty", False) is not volume and len(data["frames"]) == 2
    skin, dust = data["surfaces"]
    assert (skin["field"], skin["log"]) == ("speed", False) and skin["lo"] < -4 and skin["hi"] > 4      # signed: linear
    assert (dust["field"], dust["log"]) == ("density", True) and -3 < dust["lo"] < dust["hi"] < 3
    mesh = json.loads((tmp_path / "viewer" / data["frames"][1]["mesh"]).read_text())
    assert mesh["Dust"]["count"] == 300 and set(mesh["Skin"]) == {"v", "f", "n", "c", "count"}
    lo, hi = data["frames"][0]["box"]
    assert lo[0] < -8 and hi[0] > 8

    # the material in blender.json picks the field
    look = {"objects": {"skin": {"type": "mesh_sequence", "object": "Skin", "material": {"attribute": "zmetal", "log10": True}}}}
    (tmp_path / "blender.json").write_text(json.dumps(look))
    mv.build(tmp_path / "Output", tmp_path / "inline", res=16, inline=True)
    text = (tmp_path / "inline/index.html").read_text()
    start = text.index("window.ASTROCANVAS_INLINE = ") + len("window.ASTROCANVAS_INLINE = ")
    page = json.JSONDecoder().raw_decode(text[start:])[0]["data"]
    assert (page["surfaces"][0]["field"], page["surfaces"][0]["log"]) == ("zmetal", True)
    assert json.loads(page["frames"][0]["mesh"])["Skin"]["count"] > 100


def test_many_particles_are_thinned_out(tmp_path, monkeypatch):
    pytest.importorskip("skimage"); pytest.importorskip("h5py")
    from astrocanvas.viewer import surfaces
    monkeypatch.setattr(surfaces, "MAX_POINTS", 100)
    _surface_output(tmp_path / "Output", fields={"flat": np.ones(300), "heat": np.arange(300.0), "vel": np.zeros((300, 3))})
    mv.build(tmp_path / "Output", tmp_path / "viewer", res=16)
    dust = json.loads((tmp_path / "viewer/data/mesh_0000.json").read_text())["Dust"]
    import base64
    data = json.loads((tmp_path / "viewer/data.json").read_text())
    assert data["surfaces"][1]["field"] == "heat"
    assert dust["count"] == 300 and len(base64.b64decode(dust["v"])) == 100 * 12


def test_glowing_gas_page_is_for_its_three_grids(tmp_path):
    """vapour, spray and logT with a surface: the Planet Impact page, as before."""
    pytest.importorskip("skimage"); pytest.importorskip("h5py")
    out = tmp_path / "Output"
    _surface_output(out)
    seq = json.loads((out / "sequence.json").read_text())
    a = np.ones((16,) * 3, np.float32)
    for f in seq["frames"]:
        _grid(out / f["files"][0], {k: (a, [-10.0] * 3, 1.25, {}) for k in ("vapour", "spray", "logT")}, {}, ([-10.0] * 3, [10.0] * 3))
    seq["field_ranges"] = {"Box": {k: [0, 1] for k in ("vapour", "spray", "logT")}}
    (out / "sequence.json").write_text(json.dumps(seq))
    mv.build(out, tmp_path / "viewer")
    assert json.loads((tmp_path / "viewer/data.json").read_text())["renderer"] == "impact"


@pytest.mark.parametrize("extras", [False, True])
def test_impact_page_cut_and_colour_data_are_optional(tmp_path, monkeypatch, extras):
    """The cut face (rock grid) and the colour choice (body, iron shares) appear only when the output carries them."""
    from types import SimpleNamespace as NS
    shares = {"body": np.array([0.0, 1.0, 0.5]), "iron": np.array([0.0, 0.0, 1.0])} if extras else {}
    mesh = NS(vertices=np.zeros((3, 3)), normals=np.zeros((3, 3)), faces=np.array([[0, 1, 2]]), attributes=shares)
    points = NS(coordinates=np.zeros((3, 3)), fields=shares)
    names = ["vapour", "spray", "logT"] + ["rock", "impactor_iron"] * extras
    monkeypatch.setattr(mv, "read_volume_arrays", lambda path, wanted: {k: np.ones((8, 8, 8), np.float32) for k in wanted})
    monkeypatch.setattr(mv, "load", lambda path: {"x": [mesh if path.endswith("surface") else points]})
    monkeypatch.setattr(mv, "object_files", lambda rec, name: [name])
    monkeypatch.setattr(mv, "read_vdb_metadata", lambda path: {"bounds": {"left_edge": [-1] * 3, "right_edge": [1] * 3}})
    (tmp_path / "data").mkdir()
    manifest = {"frames": [{"frame": 0}], "field_ranges": {"gas": {k: [0, 1] for k in names}}}
    meta = mv.build_impact(str(tmp_path), manifest, "gas", "surface", "points", tmp_path, None, False)
    saved = json.loads((tmp_path / meta["frames"][0]["mesh"]).read_text())
    assert meta["bodies"] == meta["iron"] == extras
    assert ("rock" in meta["dmax"]) == extras
    assert meta["theia"] == extras and meta["frames"][0]["planes"] == meta["N"] * (5 if extras else 3)
    assert all((k in saved) == extras for k in ("bd", "pb", "fe", "pfe"))
