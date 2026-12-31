"""astrocanvas.run / check / plugins on small in-memory yt datasets (yt.load is patched)."""
import json
import multiprocessing
import os

import numpy as np
import pytest

yt = pytest.importorskip("yt")

from astrocanvas.backend import pipeline, registry
from astrocanvas.backend.export.h5 import load as load_h5


def _particles(i, n=3000):
    rng = np.random.default_rng(10 + i)
    pos = (rng.normal(0, 0.25, (n, 3)) + 0.02 * i).clip(-0.95, 0.95)
    # yt's standard particle names: load_particles reads these for every code
    data = {("io", "particle_position_x"): pos[:, 0], ("io", "particle_position_y"): pos[:, 1],
            ("io", "particle_position_z"): pos[:, 2],
            ("io", "particle_mass"): np.full(n, 1.0 / n),
            ("io", "smoothing_length"): np.full(n, 0.15),
            ("io", "density"): np.exp(-np.sum(pos ** 2, 1) / 0.1) + 0.1,
            ("io", "frac"): np.clip(1 - np.linalg.norm(pos, axis=1) / 0.5, 0, 1)}
    return yt.load_particles(data, length_unit="kpc", mass_unit="Msun", bbox=np.array([[-1, 1]] * 3),
                             sim_time=float(i))


def _amr(i, mhd=False):
    def _grid(half, n):
        dx = 2 * half / n
        c = -half + (np.arange(n) + 0.5) * dx
        X, Y, Z = np.meshgrid(c, c, c, indexing="ij")
        d = {"density": np.exp(-(X ** 2 + Y ** 2 + Z ** 2) / 0.2) * (1 + i) + 0.01}
        if mhd:
            z = np.zeros_like(X)
            d.update(magnetic_field_x=z, magnetic_field_y=z, magnetic_field_z=z + 2.0,
                     velocity_x=-0.5 * Y, velocity_y=0.5 * X, velocity_z=z)
        return d

    grids = [dict(left_edge=[-1] * 3, right_edge=[1] * 3, level=0, dimensions=[16] * 3, **_grid(1.0, 16)),
             dict(left_edge=[-0.5] * 3, right_edge=[0.5] * 3, level=1, dimensions=[16] * 3, **_grid(0.5, 16))]
    return yt.load_amr_grids(grids, [16] * 3, bbox=np.array([[-1, 1]] * 3), sim_time=float(i))


@pytest.fixture
def snapshots(tmp_path, monkeypatch):
    """Data/snap_0000.hdf5 ... with snapshot 2 missing; yt.load builds the dataset from the file's text."""
    def make(kind, numbers=(0, 1, 3, 4)):
        d = tmp_path / "Data"
        d.mkdir(exist_ok=True)
        for n in numbers:
            (d / f"snap_{n:04d}.hdf5").write_text(f"{kind} {n}")
        return str(d)

    def fake_load(path, *a, **k):
        kind, n = open(path).read().split()
        if kind == "amr":
            return _amr(int(n))
        if kind == "amr_mhd":
            return _amr(int(n), mhd=True)
        return _particles(int(n))
    monkeypatch.setattr(yt, "load", fake_load)
    return make


FIELDS = ["particle_mass", "smoothing_length", "density", "frac"]
RHO = {"op": "deposit",
       "input": {"field": "particle_mass", "smoothing_length": "smoothing_length"},
       "settings": {"intensive": False},
       "output": {"field": "density"}}
MEAN = {"op": "deposit",
        "input": {"smoothing_length": "smoothing_length", "mass": "particle_mass", "density": "density"}}
ISO = {"op": "isosurface", "input": {"grid": "grid", "field": "density"}, "settings": {"threshold": 0.5}}


def _step(base, **groups):
    """Copy a step dict and merge group dicts (input, settings, output) or top-level keys."""
    import copy
    out = copy.deepcopy(base)
    for k, v in groups.items():
        if k in ("input", "settings", "output") and isinstance(v, dict):
            out.setdefault(k, {}).update(v)
        else:
            out[k] = v
    return out


def _cfg(tmp_path, loading=None, calculation=None, objects=(), space=None, export_extra=None, frames=None,
         plugins=None, **extra):
    """A pipeline in the four-section layout, reading tmp_path/Data and writing tmp_path/Output."""
    exp = {"blender": {"dir": str(tmp_path / "Output")}, "objects": list(objects)}
    if export_extra:
        exp.update(export_extra)
    cfg = {"snapshot": {"name": "Obj", "input": {"dir": str(tmp_path / "Data"), "pattern": "*.hdf5"}},
           "loading": loading or {"type": "particles", "ptype": "io", "fields": FIELDS},
           "calculation": calculation or [],
           "export": exp}
    if frames:
        cfg["snapshot"]["frames"] = frames
    if space:
        cfg["export"]["space"] = space
    if plugins:
        cfg["plugins"] = plugins
    cfg.update(extra)
    return cfg


def test_check_lists_every_problem(tmp_path):
    (tmp_path / "Data").mkdir()
    problems = pipeline.check(_cfg(tmp_path, colour={}, frames={"start": -1},
                                   loading={"type": "particles", "ptypee": "io"},
                                   calculation=[{"op": "isosurface", "input": {"grid": "grid", "field": "density"}, "settings": {"percentile": 150}}],
                                   objects=[{"type": "surface"}, {"type": "nope"}],
                                   space={"scale": 2, "fit": 1}))
    text = "\n".join(problems)
    assert "pipeline.json: unknown option(s) ['colour']" in text
    assert "snapshot.frames.start" in text
    assert "unknown option(s) ['ptypee']" in text
    assert "percentile must be between 0 and 100" in text
    assert "No object plugin named 'nope'" in text
    assert "fit or scale" in text
    ok = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
              calculation=[RHO, {"op": "isosurface", "input": {"grid": "grid", "field": "density"}, "settings": {"threshold": 1.0}}],
              objects=[{"type": "surface", "_comment": "ignored"}])
    assert pipeline.check(ok) == []


def test_check_asks_for_the_loading_type(tmp_path):
    (tmp_path / "Data").mkdir()
    cfg = _cfg(tmp_path, objects=[{"type": "volume"}])
    cfg["loading"] = {"ptype": "PartType1", "data_dir": "Data"}
    problem, = [p for p in pipeline.check(cfg) if p.startswith("loading")]
    assert "\"type\" is missing" in problem
    assert "'particles': ['derived', 'fields', 'ptype', 'yt']" in problem
    assert "'volume': ['fields', 'layout', 'levels', 'vtype', 'yt']" in problem
    del cfg["loading"]
    assert problem in pipeline.check(cfg)
    with pytest.raises(ValueError, match="\"type\" is missing"):
        pipeline.run(cfg)


def test_unknown_option_lists_every_key(tmp_path):
    (tmp_path / "Data").mkdir()
    text = "\n".join(pipeline.check(_cfg(tmp_path, loading={"type": "volume", "ptype": "PartType1"},
                                         calculation=[{"op": "deposit", "settings": {"resolution": 256}}],
                                         objects=[{"type": "volume", "colour": 1}])))
    known = lambda bad: text.split(f"['{bad}']")[1].split("known: ")[1].split("\n")[0]
    assert known("ptype") == "['fields', 'layout', 'levels', 'type', 'vtype', 'yt']"
    assert "'res'" in known("resolution")
    assert all(f"'{k}'" in known("colour") for k in ("type", "name", "fields"))


def test_surface_from_particles_with_gap_and_manifest_v2(tmp_path, snapshots):
    """A mesh can't be interpolated, so the missing snapshot stays missing."""
    snapshots("par")
    r = pipeline.run(_cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                          calculation=[_step(RHO, settings={"res": 20}), ISO],
                          objects=[{"type": "surface"}],
                          space={"center": True, "scale": 10}))
    assert r["interpolated_frames"] == [] and r["unfilled_frames"] == [2]
    assert [e["frame"] for e in r["exports"]] == [0, 1, 3, 4]
    m = json.load(open(tmp_path / "Output" / "sequence.json"))
    assert m["astrocanvas_sequence"] == 2 and m["complete"] and m["objects"] == [{"name": "Obj", "type": "surface", "kind": "surface"}]
    assert m["streams"]["Obj"] == {"dir": "Obj", "format": "h5", "frames": [0, 1, 3, 4]}
    assert m["frames"][0]["facts"]["Obj"]["vertices"] > 0
    assert m["export"]["function"] == "astrocanvas.run" and m["export"]["arguments"]["calculation"][1]["settings"]["threshold"] == 0.5
    v = np.asarray(load_h5(str(tmp_path / "Output" / "Obj" / "Obj_0000.h5"))["Obj"][0].vertices)
    assert np.abs(v).max() <= 10.0 + 1e-6      # world units: centred box of side 2, times 10


def test_only_blender_is_left_out_of_a_viewer_only_run(tmp_path):
    (tmp_path / "Data").mkdir()
    for blender in (True, False):
        cfg = _cfg(tmp_path, calculation=[RHO, _step(RHO, output={"grid": "b"}, only="blender")],
                   objects=[{"type": "volume", "grid": "grid", "name": "a"}, {"type": "volume", "grid": "b", "name": "b", "only": "blender"}],
                   export_extra={"blender": {"enabled": blender, "dir": str(tmp_path / "Output")}, "viewer": {"dir": str(tmp_path / "V")}})
        assert pipeline.check(cfg, check_env=False) == []      # must pass without openvdb
        full = pipeline.load_config(cfg)
        assert len(full["calculation"]) == len(full["export"]["objects"]) == (2 if blender else 1)


def test_flow_references_never_jump():
    """A reference only moves on while its weight is 0, and both weights change evenly."""
    from astrocanvas.backend.calculate.steps import flow_references
    last = None
    for i in range(100):
        a, b, w = flow_references(i, 20)
        assert 0 <= a <= i and 0 <= b <= i and 0 <= w <= 1
        if last:
            assert abs(w - last[2]) <= 0.1 + 1e-9
            assert a == last[0] or 1 - w == 0
            assert b == last[1] or w == 0
        last = (a, b, w)


def test_flow_coordinates_follow_particles_by_id(tmp_path, monkeypatch):
    """Particles written in another order each time: the way back is still the same particle's."""
    (tmp_path / "Data").mkdir()
    for n in range(6):
        (tmp_path / "Data" / f"snap_{n:04d}.hdf5").write_text(str(n))
    start = np.random.default_rng(0).uniform(-0.5, 0.5, (500, 3))

    def fake_load(path, *a, **k):
        i = int(open(path).read())
        order = np.random.default_rng(i).permutation(500)
        pos = start[order] + [0.01 * i, 0, 0]
        return yt.load_particles({**{("io", f"particle_position_{x}"): pos[:, k] for k, x in enumerate("xyz")},
                                  ("io", "particle_mass"): np.ones(500), ("io", "smoothing_length"): np.full(500, 0.1),
                                  ("io", "density"): np.ones(500), ("io", "ids"): order.astype(float)},
                                 bbox=np.array([[-1, 1]] * 3))
    monkeypatch.setattr(yt, "load", fake_load)
    cfg = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": ["ids"]},
               calculation=[{"op": "flow_coordinates", "input": {"id_field": "ids"}, "settings": {"period": 4}}],
               objects=[{"type": "particles", "fields": ["ids", "flow_ax", "flow_ay", "flow_bx", "flow_b"]}])
    r = pipeline.run(cfg)
    assert len(r["exports"]) == 6
    assert "snapshots" not in json.load(open(tmp_path / "Output" / "sequence.json"))["context"]
    p = load_h5(str(tmp_path / "Output" / "Obj" / "Obj_0005.h5"))["Obj"][0]
    at = {k: np.asarray(v) for k, v in p.fields.items()}
    assert np.allclose(at["flow_ax"], -0.01, atol=1e-5)       # snapshot 4
    assert np.allclose(at["flow_ay"], 0, atol=1e-5)
    assert np.allclose(at["flow_bx"], -0.03, atol=1e-5)       # snapshot 2
    assert np.allclose(at["flow_b"], 0.5)
    bad = pipeline.check(_cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                              calculation=[{"op": "flow_coordinates", "settings": {"period": 3}}]))
    assert any("even number" in p for p in bad) and any("ParticleIDs" in p for p in bad)


def test_particles_layer_is_not_interpolated(tmp_path, snapshots):
    snapshots("par")
    r = pipeline.run(_cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                          objects=[{"type": "particles", "fields": ["frac"]}]))
    assert r["interpolated_frames"] == [] and r["unfilled_frames"] == [2]
    assert os.path.exists(tmp_path / "Output" / "Obj" / "Obj_0004.h5")


def test_custom_plugin_file(tmp_path, snapshots):
    snapshots("par", numbers=(0, 1))
    plugin = tmp_path / "my_plugin.py"
    plugin.write_text('''
import os, json
from astrocanvas import register

@register("op", "double_frac")
def double_frac(data, options, context):
    data.fields.data[options["output"]["field"]] = data.fields[options["input"]["field"]] * options["settings"]["factor"]
    return data
double_frac.options = {"input": {"field": "frac"}, "settings": {"factor": 2.0}, "output": {"field": "frac2"}}

@register("object", "stats")
class Stats:
    kind = "table"
    options = {"field": "frac2"}
    def prepare(self, data, o, cfg, context):
        return data
    def write(self, data, name, frame, o, cfg, context):
        path = os.path.join(cfg["export"]["blender"]["dir"], name, f"{name}_{frame:04d}.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump({"max": float(data.fields[o["field"]].max())}, open(path, "w"))
        return {"files": [path], "facts": {"max": float(data.fields[o["field"]].max())}}
''')
    cfg = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
               calculation=[{"op": "double_frac", "settings": {"factor": 3.0}}], objects=[{"type": "stats"}],
               plugins=[str(plugin)])
    with open(tmp_path / "pipeline.json", "w") as fh:
        json.dump(cfg, fh)
    assert pipeline.check(str(tmp_path / "pipeline.json")) == []
    r = pipeline.run(str(tmp_path / "pipeline.json"))
    assert r["exports"][0]["facts"]["Obj"]["max"] == pytest.approx(3.0, rel=0.05)
    assert "stats" in registry.available("object")


def test_resume_skips_finished_frames(tmp_path, snapshots):
    snapshots("par", numbers=(0, 1, 2))
    cfg = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
               calculation=[_step(RHO, settings={"res": 16}), ISO],
               objects=[{"type": "surface"}])
    pipeline.run(cfg)
    os.remove(tmp_path / "Output" / "Obj" / "Obj_0001.h5")
    r = pipeline.run(cfg, export={"resume": True})
    assert r["resumed_frames"] == [0, 2] and [e["frame"] for e in r["exports"]] == [0, 1, 2]
    assert os.path.exists(tmp_path / "Output" / "Obj" / "Obj_0001.h5")


@pytest.mark.skipif(multiprocessing.get_start_method(allow_none=False) != "fork",
                    reason="the patched yt.load only reaches worker processes with fork")
def test_workers_give_the_same_files(tmp_path, snapshots):
    snapshots("par")
    kw = dict(calculation=[_step(RHO, settings={"res": 16}), ISO], objects=[{"type": "surface"}])
    pipeline.run(_cfg(tmp_path, **kw))
    b = pipeline.run(_cfg(tmp_path, **kw,
                          export_extra={"blender": {"dir": str(tmp_path / "Par")}, "workers": 2}))
    assert [e["frame"] for e in b["exports"]] == [0, 1, 3, 4] and b["unfilled_frames"] == [2]
    for f in (0, 1, 3, 4):
        x = load_h5(str(tmp_path / "Output" / "Obj" / f"Obj_{f:04d}.h5"))["Obj"][0]
        y = load_h5(str(tmp_path / "Par" / "Obj" / f"Obj_{f:04d}.h5"))["Obj"][0]
        np.testing.assert_array_equal(x.vertices, y.vertices)



@pytest.mark.skipif(multiprocessing.get_start_method(allow_none=False) != "fork",
                    reason="the patched yt.load only reaches worker processes with fork")
def test_workers_give_the_same_page(tmp_path, snapshots):
    """A page-only run of particle data: the page is the same with 1 and with 2 processes."""
    pytest.importorskip("PIL")
    snapshots("par", numbers=(0, 1, 2))
    pages = []
    for workers in (1, 2):
        out = tmp_path / f"V{workers}"
        r = pipeline.run(_cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                              calculation=[RHO, ISO], objects=[{"type": "surface"}],
                              export_extra={"blender": {"enabled": False}, "viewer": {"dir": str(out)}, "workers": workers}))
        assert r["failed_frames"] == [] and not (tmp_path / f"V{workers}_work").exists()
        pages.append({str(f.relative_to(out)): f.read_bytes() for f in out.rglob("*") if f.is_file() and f.name != "blender.json"})
    assert pages[0] == pages[1] and len(pages[0]) > 2


def test_volume_levels_end_to_end(tmp_path, snapshots):
    pytest.importorskip("openvdb")
    snapshots("amr")
    r = pipeline.run(_cfg(tmp_path, loading={"type": "volume", "layout": "levels", "fields": ["density"]},
                          objects=[{"type": "volume", "log": True}], space={"scale": 100}))
    m = json.load(open(tmp_path / "Output" / "sequence.json"))
    assert sorted(m["streams"]) == ["Obj_level_0", "Obj_level_1"]
    assert m["field"] == "density" and m["field_range"][1] == pytest.approx(np.log10(5.01), abs=0.01)
    assert "core" in m["frames"][0]["facts"]["Obj"] and r["interpolated_frames"] == [2]
    side = json.load(open(tmp_path / "Output" / "Obj_level_0" / "Obj_level_0_0000.vdb.json"))
    assert side["grids"][0]["log"] and side["bounds"]["right_edge"] == [100.0] * 3


def test_cli_check_and_set(tmp_path, capsys):
    from astrocanvas.cli import main, _set
    (tmp_path / "Data").mkdir()
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"snapshot": {"input": {"dir": "Data"}}, "loading": {"type": "particles"},
                                "export": {"blender": {"dir": "Output"}, "objects": [{"type": "particles"}]}}))
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"snapshot": {"input": {"dir": "Data"}},
                               "export": {"objects": [{"type": "volume", "colour": 1}]}}))
    assert main(["check", str(good)]) == 0
    assert main(["check", str(bad)]) == 1 and "colour" in capsys.readouterr().out
    o = {}
    _set(o, "output.workers=4"); _set(o, "name=Run2"); _set(o, "space.center=true")
    assert o == {"output": {"workers": 4}, "name": "Run2", "space": {"center": True}}


def test_several_objects_per_frame_from_plugin_fields(tmp_path, snapshots):
    """A plugin op only returns arrays; a "once" step puts a centre in the context; deposit
    builds a named grid; a surface (with sampled attributes) and selected particles are
    written, each object to its own file."""
    snapshots("par", numbers=(0, 1))
    plugin = tmp_path / "calc.py"
    plugin.write_text('''
import numpy as np
from astrocanvas import register

@register("op", "middle")
def middle(data, options, context):
    assert "hot" in data.fields.keys()          # runs after "split", in its place in the list
    return {"middle": [0.0, 0.0, 0.0]}
middle.options = {}

@register("op", "split")
def split(p, o, context):
    return {"inner": p["particle_mass"] * p.fields["frac"], "hot": p.fields["frac"] > o["settings"]["cut"]}
split.options = {"input": {}, "settings": {"cut": 0.5}, "output": {}}

@register("op", "double_grid")
def double_grid(p, o, context):
    return {"g/twice": 2 * p.grids["g"].fields["frac"]}
double_grid.options = {}
''')
    cfg = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
               calculation=[{"op": "split", "settings": {"cut": 0.3}},
                            {"op": "middle", "once": True},
                            _step(RHO, settings={"res": 20, "box": {"center": "context:middle", "size": 1.6}, "blur": 0.5},
                                  output={"grid": "g"}),
                            _step(MEAN, input={"field": "frac"}, output={"grid": "g"}),
                            {"op": "double_grid"},
                            {"op": "isosurface",
                             "input": {"grid": "g", "field": "density",
                                       "attributes": {"twice": "twice", "frac_in": {"field": "frac", "inward": 1.0}}},
                             "settings": {"threshold": 0.5}},
                            {"op": "filter_particles", "input": {"where": "hot"},
                             "settings": {"origin": "context:middle"}, "output": {"particles": "hot"}}],
               objects=[{"type": "surface", "name": "Surf"},
                        {"type": "particles", "name": "Hot", "particles": "hot", "fields": ["frac", "inner"]}],
               plugins=[str(plugin)])
    assert pipeline.check(cfg) == []
    r = pipeline.run(cfg)
    rec = r["exports"][0]
    assert [os.path.basename(f) for f in rec["files"]] == ["Surf_0000.h5", "Hot_0000.h5"]
    surf = load_h5(str(tmp_path / "Output" / "Surf" / "Surf_0000.h5"))["Surf"][0]
    hot = load_h5(str(tmp_path / "Output" / "Hot" / "Hot_0000.h5"))["Hot"][0]
    assert set(surf.attributes) >= {"twice", "frac_in"} and len(surf.attributes["twice"]) == len(surf.vertices)
    assert hot.N > 0 and np.all(np.asarray(hot.fields["frac"]) > 0.3) and set(hot.fields.keys()) == {"frac", "inner"}
    m = json.load(open(tmp_path / "Output" / "sequence.json"))
    assert m["context"]["middle"] == [0.0, 0.0, 0.0]


def test_unknown_sections_are_reported(tmp_path):
    (tmp_path / "Data").mkdir()
    problems = pipeline.check({"input": {"dir": "Data"}, "load": {"type": "particles"}})
    assert any("unknown option(s) ['input', 'load']" in p for p in problems)


def test_particles_reach_a_grid_only_through_deposit(tmp_path, snapshots):
    snapshots("par", numbers=(0,))
    with pytest.raises(ValueError, match="deposit"):
        pipeline.run(_cfg(tmp_path, calculation=[{"op": "isosurface", "input": {"field": "density"}, "settings": {"threshold": 0.5}}], objects=[{"type": "surface"}]))
    assert pipeline.check(_cfg(tmp_path, objects=[{"type": "particles"}])) == []   # particles objects need no grid
    problems = pipeline.check(_cfg(tmp_path, objects=[{"type": "volume", "res": 64, "split": "blocks"}]))
    assert any("['res']" in p for p in problems) and any("split" in p for p in problems)


def test_surface_normals_point_outward(tmp_path, snapshots):
    """Face winding agrees with the vertex normals, which point from high density to low."""
    snapshots("par", numbers=(0,))
    pipeline.run(_cfg(tmp_path, calculation=[_step(RHO, settings={"res": 24}), ISO],
                      objects=[{"type": "surface"}]))
    s = load_h5(str(tmp_path / "Output" / "Obj" / "Obj_0000.h5"))["Obj"][0]
    v, f = np.asarray(s.vertices), np.asarray(s.faces)
    n = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    centre = v[f].mean(axis=1) - v.mean(axis=0)            # the blob is centred: outward = away from the middle
    assert np.mean(np.sum(n * centre, axis=1) > 0) > 0.9


def test_bands_step_gives_the_glass_band_volume(tmp_path, snapshots):
    pytest.importorskip("openvdb")
    snapshots("par", numbers=(0,))
    pipeline.run(_cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                      calculation=[_step(MEAN, input={"field": "frac"}, settings={"res": 16}),
                                   {"op": "bands", "settings": {"bands": [{"field": "frac", "mode": "contour", "level": 0.5, "width": 0.1}]}}],
                      objects=[{"type": "volume", "grid": "grid"}]))
    side = json.load(open(tmp_path / "Output" / "Obj" / "Obj_0000.vdb.json"))
    assert side["extra"]["layout"] == "glass_bands" and side["extra"]["layers"][0]["grid"] == "frac"


def test_page_builds_when_a_glass_shell_snapshot_is_interpolated(tmp_path, snapshots, keep_work_folder):
    """Snapshot 2 is missing: its interpolated frame keeps the band list, the units and its own time."""
    pytest.importorskip("PIL")
    snapshots("par", numbers=(0, 1, 3))
    r = pipeline.run(_cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                          calculation=[_step(MEAN, input={"field": "frac"}, settings={"res": 16}),
                                       {"op": "bands", "settings": {"bands": [{"field": "frac", "mode": "contour", "level": 0.5, "width": 0.1}]}}],
                          objects=[{"type": "volume", "grid": "grid"}],
                          export_extra={"blender": {"enabled": False}, "viewer": {"dir": str(tmp_path / "Viewer")}}))
    assert r["interpolated_frames"] == [2]
    side = [json.load(open(tmp_path / "Viewer_work" / "Obj" / f"Obj_{n:04d}.vdb.json")) for n in (1, 2, 3)]
    extra = [s["extra"] for s in side]
    assert extra[1]["layout"] == "glass_bands" and extra[1]["layers"] == extra[0]["layers"]
    assert side[1]["grids"][0].get("units") == side[0]["grids"][0].get("units")
    assert extra[1]["time"] == pytest.approx((extra[0]["time"] + extra[2]["time"]) / 2)
    data = json.loads((tmp_path / "Viewer" / "data.json").read_text())
    assert data["mode"] == "glass" and [f["frame"] for f in data["frames"]] == [0, 1, 2, 3]


def test_bands_step_keeps_both_modes(tmp_path, snapshots):
    pytest.importorskip("openvdb")
    snapshots("par", numbers=(0,))
    calc = [_step(MEAN, input={"field": ["frac"]}, settings={"res": 16}),
            {"op": "ridges", "input": {"field": "frac"}, "settings": {"min_cluster_size": 5}},
            {"op": "bands", "settings": {"both_modes": True, "bands": [{"field": "frac", "mode": "ridge", "level": 0.8, "width": 0.1}]}}]
    cfg = lambda **o: _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS}, calculation=calc,
                           objects=[dict({"type": "volume", "grid": "grid"}, **o)])
    side = tmp_path / "Output" / "Obj" / "Obj_0000.vdb.json"
    assert pipeline.check(cfg(fields=["frac_ridge", "frac"])) == []
    pipeline.run(cfg())
    meta = json.load(open(side)); layer = meta["extra"]["layers"][0]
    assert {g["name"] for g in meta["grids"]} == {"frac", "frac_ridge"} and layer["grid"] == "frac_ridge"
    top = next(g["range"][1] for g in meta["grids"] if g["name"] == "frac")
    assert layer["other"] == dict(mode="contour", grid="frac", width=0.1, level=pytest.approx(top / 2, rel=0.05))
    pipeline.run(cfg(fields=["frac_ridge"]))                   # the other form is not written: no switch
    assert "other" not in json.load(open(side))["extra"]["layers"][0]


def test_shared_file_option_is_gone(tmp_path):
    (tmp_path / "Data").mkdir()
    problems = pipeline.check(_cfg(tmp_path, objects=[{"type": "particles", "file": "Both"}]))
    assert any("unknown option(s) ['file']" in p for p in problems)


def test_cli_sets_list_entries(tmp_path):
    from astrocanvas.cli import _apply_list_sets, _set
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"calculation": [{"op": "a"}, {"op": "deposit", "settings": {"box": {"center": [0, 0, 0], "size": 2}}}],
                             "export": {"objects": [{"type": "volume"}], "blender": {"dir": "Output"}}}))
    o = {}
    _set(o, "calculation.1.settings.box.size=5"); _set(o, "export.objects.0.res=64"); _set(o, "export.blender.dir=X")
    o = _apply_list_sets(str(p), o)
    assert o["calculation"][1]["settings"]["box"] == {"center": [0, 0, 0], "size": 5}
    assert o["export"]["objects"] == [{"type": "volume", "res": 64}] and o["export"]["blender"] == {"dir": "X"}


def test_ridges_step_feeds_bands_and_a_ridge_surface(tmp_path, snapshots):
    """One "ridges" step; its fields serve a "ridge" band and an isosurface at 0 (the ridge surface)."""
    snapshots("par", numbers=(0,))
    pipeline.run(_cfg(tmp_path, calculation=[
        _step(RHO, settings={"res": 24}),
        {"op": "ridges", "input": {"field": "density"}, "settings": {"surface": True, "min_cluster_size": 5, "normal_k": 8}},
        {"op": "bands", "settings": {"bands": [{"field": "density", "mode": "ridge", "level": 0.9, "width": 0.05}]}, "output": {"grid": "shells"}},
        {"op": "isosurface", "input": {"grid": "grid", "field": "density_ridge_surface"}, "settings": {"threshold": 0.0}}],
        objects=[{"type": "surface", "name": "Ridge"}]))
    s = load_h5(str(tmp_path / "Output" / "Ridge" / "Ridge_0000.h5"))["Ridge"][0]
    assert len(s.vertices) > 0
    problems = pipeline.check(_cfg(tmp_path, calculation=[{"op": "bands", "settings": {"ridge": {}}}],
                                   objects=[{"type": "particles"}]))
    assert any("['ridge']" in p for p in problems)


def test_emission_bands_are_automatic_and_can_be_overridden(tmp_path, snapshots):
    pytest.importorskip("openvdb")
    from astrocanvas.backend.export.bands import read_emission_bands
    snapshots("amr", numbers=(0, 1))
    pipeline.run(_cfg(tmp_path, loading={"type": "volume", "layout": "levels", "fields": ["density"]},
                      objects=[{"type": "volume", "log": True, "emission_bands": {"width": 0.2}}]))
    side = json.load(open(tmp_path / "Output" / "Obj_level_1" / "Obj_level_1_0000.vdb.json"))
    d = side["extra"]["distribution"]
    assert d["log"] and d["min"] <= d["percentiles"]["50"] <= d["max"] and sum(d["histogram"]["counts"]) > 0
    assert side["extra"]["emission_bands"] == {"width": 0.2}
    b = read_emission_bands(str(tmp_path / "Output"))
    assert len(b["levels"]) == 10 and b["width"] == 0.2 and "levels" in b["auto"] and "width" not in b["auto"]
    lo, hi = b["data_range"]
    assert lo < b["levels"][0] < b["levels"][-1] < hi and hi == pytest.approx(np.log10(2.01), abs=0.01)
    o = read_emission_bands(str(tmp_path / "Output"), override={"levels": [-1.0, 0.0], "amplitude": {"slope": 0.3}})
    assert o["levels"] == [-1.0, 0.0] and o["cmap_range"] == [-1.3, 0.3] and o["amplitude"] == {"base": 0.003, "slope": 0.3}
    # the finished list Blender and the viewer draw: amplitude rises by 10^slope per unit level
    assert [x["level"] for x in o["bands"]] == [-1.0, 0.0] and all(x["width"] == 0.2 for x in o["bands"])
    assert o["bands"][1]["amplitude"] / o["bands"][0]["amplitude"] == pytest.approx(10 ** 0.3)
    assert all(len(x["color"]) == 3 and 0 <= min(x["color"]) <= max(x["color"]) <= 1 for x in o["bands"])
    # the pipeline wrote the suggestion into sequence.json
    seq = json.load(open(tmp_path / "Output" / "sequence.json"))
    assert seq["emission_bands"]["Obj"]["levels"] == b["levels"] and len(seq["emission_bands"]["Obj"]["bands"]) == 10


def test_check_environment_missing_openvdb_with_blender_volume(tmp_path, monkeypatch):
    import importlib.util
    (tmp_path / "Data").mkdir()
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == "openvdb" else real_find_spec(name, *a, **k))

    # Blender enabled + volume object -> requires openvdb
    cfg_blender = _cfg(tmp_path, loading={"type": "volume", "fields": ["density"]},
                       objects=[{"type": "volume"}])
    problems = pipeline.check(cfg_blender)
    assert any("openvdb" in p for p in problems)

    # Blender disabled (viewer-only) + volume object -> does NOT require openvdb
    cfg_viewer = _cfg(tmp_path, loading={"type": "volume", "fields": ["density"]},
                      objects=[{"type": "volume"}],
                      export_extra={"blender": {"enabled": False, "dir": str(tmp_path / "Output")},
                                    "viewer": {"enabled": True, "dir": str(tmp_path / "Viewer")}})
    assert pipeline.check(cfg_viewer) == []

    # Blender enabled + surface object (no volume) -> does NOT require openvdb
    cfg_surface = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                       calculation=[RHO, ISO], objects=[{"type": "surface"}])
    assert pipeline.check(cfg_surface) == []


def test_check_environment_missing_core_and_numba(tmp_path, monkeypatch):
    import importlib.util
    (tmp_path / "Data").mkdir()
    real_find_spec = importlib.util.find_spec

    # Missing core package (scipy) -> reported
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == "scipy" else real_find_spec(name, *a, **k))
    cfg_vol = _cfg(tmp_path, loading={"type": "volume", "fields": ["density"]},
                   objects=[{"type": "volume"}],
                   export_extra={"blender": {"enabled": False}, "viewer": {"enabled": True, "dir": str(tmp_path / "Viewer")}})
    problems = pipeline.check(cfg_vol)
    assert any("scipy" in p for p in problems)

    # Missing numba -> fails when calculation has a deposit step, passes otherwise
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == "numba" else real_find_spec(name, *a, **k))
    cfg_deposit = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                       calculation=[RHO, ISO], objects=[{"type": "surface"}])
    assert any("numba" in p for p in pipeline.check(cfg_deposit))
    assert pipeline.check(cfg_vol) == []

    # Missing scikit-image -> the isosurface step; missing Pillow -> the page
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name in ("skimage", "PIL") else real_find_spec(name, *a, **k))
    problems = pipeline.check(cfg_deposit)
    assert any("scikit-image" in p for p in problems) and not any("pillow" in p for p in problems)
    problems = pipeline.check(cfg_vol)
    assert any("pillow" in p for p in problems) and not any("scikit-image" in p for p in problems)


def test_emission_bands_are_checked(tmp_path):
    (tmp_path / "Data").mkdir()
    bad = _cfg(tmp_path, loading={"type": "volume", "fields": ["density"]},
               objects=[{"type": "volume", "emission_bands": {"levels": [1.0], "colour": "x"}}])
    assert any("emission_bands: " in p and "colour" in p for p in pipeline.check(bad))
    ok = _cfg(tmp_path, loading={"type": "volume", "fields": ["density"]}, objects=[{"type": "volume", "emission_bands": {"count": 6}}])
    assert pipeline.check(ok, check_env=False) == []           # must pass without openvdb


def test_isosurface_step_on_amr_levels_and_export_only_writes(tmp_path, snapshots):
    """The isosurface is a calculation step (AMR levels merged); the surface object only writes it."""
    snapshots("amr", numbers=(0,))
    pipeline.run(_cfg(tmp_path, loading={"type": "volume", "layout": "levels", "fields": ["density"]},
                      calculation=[{"op": "isosurface", "input": {"field": "density"}, "settings": {"threshold": 0.5}, "output": {"surface": "shell"}}],
                      objects=[{"type": "surface", "surface": "shell"}], space={"scale": 10}))
    s = load_h5(str(tmp_path / "Output" / "Obj" / "Obj_0000.h5"))["Obj"][0]
    r = np.linalg.norm(np.asarray(s.vertices), axis=1)
    assert len(r) > 0 and r.max() <= 10 * np.sqrt(3) + 1e-6
    problems = pipeline.check(_cfg(tmp_path, objects=[{"type": "surface", "threshold": 0.5}]))
    assert any("unknown option(s) ['threshold']" in p for p in problems)


def test_field_lines_end_to_end_exports_density_only_vdb_and_tracked_lines(tmp_path, snapshots):
    """Load density + B + velocity once in layout='levels', trace tracked lines from the level grids,
    and write only density into the per-level VDBs plus B_lines_NNNN.h5."""
    pytest.importorskip("openvdb")
    snapshots("amr_mhd", numbers=(0, 1))
    cfg = _cfg(
        tmp_path,
        loading={"type": "volume", "layout": "levels",
                 "fields": ["density", "magnetic_field_x", "magnetic_field_y", "magnetic_field_z",
                            "velocity_x", "velocity_y", "velocity_z"]},
        calculation=[{"op": "field_lines",
                      "input": {"magnetic_field": ["magnetic_field_x", "magnetic_field_y", "magnetic_field_z"],
                                "velocity": ["velocity_x", "velocity_y", "velocity_z"],
                                "density": "density"},
                      "settings": {"n_lines": 16, "points_per_line": 24, "track": True}}],
        objects=[{"type": "volume", "name": "Star_Formation", "fields": ["density"], "log": True},
                 {"type": "lines", "name": "B_lines"}],
        space={"scale": 100},
    )
    assert pipeline.check(cfg) == []
    pipeline.run(cfg)
    for level in (0, 1):
        side = json.load(open(tmp_path / "Output" / f"Star_Formation_level_{level}" / f"Star_Formation_level_{level}_0000.vdb.json"))
        assert [g["name"] for g in side["grids"]] == ["density"]
    assert os.path.exists(tmp_path / "Output" / "B_lines" / "B_lines_0000.h5")
    assert os.path.exists(tmp_path / "Output" / "B_lines" / "B_lines_0001.h5")
    seq = json.load(open(tmp_path / "Output" / "sequence.json"))
    assert seq["frames"][1]["facts"]["B_lines"]["sets"]["unified"]["gap"]["survived"] > 0
    assert list(seq["field_ranges"]["Star_Formation"]) == ["density"]


def test_once_steps_do_not_depend_on_where_the_run_starts(tmp_path, snapshots):
    """A run in parts must use the same box as a run in one go, or the picture jumps between the parts."""
    snapshots("par", numbers=(0, 1, 2, 3))
    plugin = tmp_path / "which.py"
    plugin.write_text('''
import os
from astrocanvas import register

@register("op", "which_snapshot")
def which_snapshot(data, options, context):
    return {"seen": os.path.basename(data.snapshot)}
which_snapshot.options = {}
''')
    seen = []
    for start, end in ((0, 1), (2, 3)):
        pipeline.run(_cfg(tmp_path, calculation=[{"op": "which_snapshot", "once": True}, RHO, ISO],
                          objects=[{"type": "surface"}], frames={"start": start, "end": end},
                          plugins=[str(plugin)]))
        seen.append(json.loads((tmp_path / "Output" / "sequence.json").read_text())["context"]["seen"])
    assert seen == ["snap_0000.hdf5"] * 2


def test_auto_threshold_does_not_track_the_first_snapshot_twice(tmp_path, snapshots):
    snapshots("amr_mhd", numbers=(0, 1))
    B, V = [[f"{f}_{a}" for a in "xyz"] for f in ("magnetic_field", "velocity")]
    lines = {"op": "field_lines",
             "input": {"magnetic_field": B, "velocity": V, "density": "density"},
             "settings": {"n_lines": 16, "points_per_line": 24}}

    def run(folder, *more, objects=()):
        cfg = _cfg(tmp_path, loading={"type": "volume", "layout": "levels", "fields": ["density", *B, *V]},
                   calculation=[lines, *more], objects=[{"type": "lines", "name": "L"}, *objects],
                   export_extra={"blender": {"dir": str(tmp_path / folder)}})
        pipeline.run(cfg)
        seq = json.load(open(tmp_path / folder / "sequence.json"))
        assert "_line_trackers" not in seq["context"]
        return [f["facts"]["L"] for f in seq["frames"]]

    alone = run("Alone")
    both = run("Both", {"op": "isosurface", "input": {"field": "density"}, "output": {"surface": "s"}},
               objects=[{"type": "surface", "surface": "s"}])
    assert both == alone


def test_deposit_and_ridges_check_reject_missing_fields(tmp_path):
    (tmp_path / "Data").mkdir()
    bad_dep = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": []},
                   calculation=[_step(MEAN, input={"field": "Temperature"})],
                   objects=[{"type": "volume", "grid": "grid"}])
    assert any("Temperature" in p and "loading.fields" in p for p in pipeline.check(bad_dep))

    bad_ridge = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                     calculation=[_step(RHO, output={"grid": "g"}),
                                  {"op": "ridges", "input": {"grid": "g", "field": "temperature"}}],
                     objects=[{"type": "volume", "grid": "g"}])
    assert any("temperature" in p and "deposited" in p for p in pipeline.check(bad_ridge))


def test_missing_volume_field_fails_fast_with_config_error(tmp_path, snapshots):
    from astrocanvas.backend.settings import ConfigError
    snapshots("amr", numbers=(0,))
    cfg = _cfg(tmp_path, export_extra={"blender": None, "viewer": {"dir": str(tmp_path / "Viewer")}},
               loading={"type": "volume", "layout": "levels", "fields": ["density", "no_such_field"]},
               objects=[{"type": "volume", "fields": ["density"]}])
    with pytest.raises(ConfigError, match="no_such_field"):
        pipeline.run(cfg)


def test_bands_isosurface_volume_particles_check_validations(tmp_path):
    (tmp_path / "Data").mkdir()

    # bands: missing deposit grid, missing field, and ridge band without ridges step
    no_grid = _cfg(tmp_path, calculation=[{"op": "bands", "input": {"grid": "g"},
                                           "settings": {"bands": [{"field": "density", "mode": "contour", "level": 0.5, "width": 0.1}]}}],
                   objects=[{"type": "volume", "grid": "g"}])
    assert any("no earlier \"deposit\"" in p for p in pipeline.check(no_grid))

    bad_band = _cfg(tmp_path, calculation=[
        _step(RHO, output={"grid": "g"}),
        {"op": "bands", "input": {"grid": "g"}, "settings": {"bands": [
            {"field": "missing", "mode": "contour", "level": 0.5, "width": 0.1},
            {"field": "density", "mode": "ridge", "level": 0.9, "width": 0.05},
        ]}}], objects=[{"type": "volume", "grid": "g"}])
    probs = pipeline.check(bad_band)
    assert any("missing" in p and "deposited" in p for p in probs)
    assert any("ridges" in p and "density" in p for p in probs)

    # isosurface: volume loader missing field, deposited grid missing field/attr, and ridge_surface allowed
    bad_vol_iso = _cfg(tmp_path, loading={"type": "volume", "fields": ["density"]},
                       calculation=[{"op": "isosurface", "input": {"field": "temperature"}, "settings": {"threshold": 1.0}}],
                       objects=[{"type": "surface"}])
    assert any("temperature" in p and "loading.fields" in p for p in pipeline.check(bad_vol_iso))

    bad_grid_iso = _cfg(tmp_path, calculation=[
        _step(RHO, output={"grid": "g"}),
        {"op": "isosurface", "input": {"grid": "g", "field": "nope",
                                       "attributes": {"t": {"field": "temp", "inward": 1.0}}},
         "settings": {"threshold": 1.0}}],
        objects=[{"type": "surface"}])
    probs = pipeline.check(bad_grid_iso)
    assert any("nope" in p for p in probs) and any("temp" in p for p in probs)

    ok_ridge_surf = _cfg(tmp_path, calculation=[
        _step(RHO, output={"grid": "g"}),
        {"op": "ridges", "input": {"grid": "g", "field": "density"}, "settings": {"surface": True}},
        {"op": "isosurface", "input": {"grid": "g", "field": "density_ridge_surface"}, "settings": {"threshold": 0.0}}],
        objects=[{"type": "surface"}])
    assert pipeline.check(ok_ridge_surf) == []

    # VolumeObject: missing fields / core_field on volume loader and on deposited grid
    bad_vol_obj = _cfg(tmp_path, loading={"type": "volume", "fields": ["density"]},
                       objects=[{"type": "volume", "fields": ["pressure"], "core_field": "temp"}])
    probs = pipeline.check(bad_vol_obj)
    assert any("pressure" in p for p in probs) and any("core_field" in p and "temp" in p for p in probs)

    bad_grid_vol = _cfg(tmp_path, calculation=[_step(RHO, output={"grid": "g"})],
                        objects=[{"type": "volume", "grid": "g", "fields": ["temperature"]}])
    assert any("temperature" in p and "available" in p for p in pipeline.check(bad_grid_vol))

    # filter_particles & ParticlesObject: missing fields / where / particle set
    bad_filter = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                      calculation=[{"op": "filter_particles", "input": {"where": "hot"}, "output": {"particles": "hot"}}],
                      objects=[{"type": "particles", "particles": "missing"}])
    probs = pipeline.check(bad_filter)
    assert any("hot" in p and "loading.fields" in p for p in probs)
    assert any("missing" in p and "filter_particles" in p for p in probs)

    # Bad thresholds rejected by check()
    for bad in ("p200", "banana"):
        bad_iso = _cfg(tmp_path, loading={"type": "volume", "layout": "levels", "fields": ["density"]},
                       calculation=[{"op": "isosurface", "input": {"field": "density"}, "settings": {"threshold": bad}}],
                       objects=[{"type": "surface"}])
        assert any("threshold" in p for p in pipeline.check(bad_iso))


def test_isosurface_quantile_threshold(tmp_path, snapshots):
    snapshots("amr", numbers=(0, 1))
    cfg = _cfg(tmp_path, loading={"type": "volume", "layout": "levels", "fields": ["density"]},
               calculation=[{"op": "isosurface", "input": {"field": "density"}, "settings": {"threshold": "p90"}, "output": {"surface": "q_shell"}}],
               objects=[{"type": "surface", "surface": "q_shell"}])
    assert pipeline.check(cfg) == []
    r = pipeline.run(cfg)
    t0 = r["exports"][0]["facts"]["Obj"]["threshold"]
    t1 = r["exports"][1]["facts"]["Obj"]["threshold"]
    assert t0 > 0 and t0 == t1


def test_isosurface_context_threshold(tmp_path, snapshots):
    import h5py
    snapshots("amr", numbers=(0,))
    plugin = tmp_path / "ctx_thresh.py"
    plugin.write_text(
        "from astrocanvas import register\n"
        "@register('op', 'set_ctx_threshold')\n"
        "def set_ctx_threshold(data, options, context):\n"
        "    return {'iso_val': float(options['settings']['value'])}\n"
        "set_ctx_threshold.options = {'input': {}, 'settings': {'value': 0.5}, 'output': {}}\n"
    )
    cfg_num = _cfg(tmp_path, loading={"type": "volume", "layout": "levels", "fields": ["density"]},
                   calculation=[{"op": "isosurface", "input": {"field": "density"}, "settings": {"threshold": 0.5}, "output": {"surface": "shell"}}],
                   objects=[{"type": "surface", "surface": "shell"}])
    cfg_num["export"]["blender"]["dir"] = str(tmp_path / "OutNum")
    cfg_ctx = _cfg(tmp_path, plugins=[str(plugin)], loading={"type": "volume", "layout": "levels", "fields": ["density"]},
                   calculation=[{"op": "set_ctx_threshold", "once": True, "settings": {"value": 0.5}},
                                {"op": "isosurface", "input": {"field": "density"}, "settings": {"threshold": "context:iso_val"}, "output": {"surface": "shell"}}],
                   objects=[{"type": "surface", "surface": "shell"}])
    cfg_ctx["export"]["blender"]["dir"] = str(tmp_path / "OutCtx")
    assert pipeline.check(cfg_ctx) == []
    r_num = pipeline.run(cfg_num)
    r_ctx = pipeline.run(cfg_ctx)
    assert r_ctx["exports"][0]["facts"]["Obj"]["threshold"] == r_num["exports"][0]["facts"]["Obj"]["threshold"]
    with h5py.File(r_num["exports"][0]["files"][0], "r") as f_num, h5py.File(r_ctx["exports"][0]["files"][0], "r") as f_ctx:
        d_num, d_ctx = {}, {}
        f_num.visititems(lambda n, o: d_num.__setitem__(n, o[:]) if isinstance(o, h5py.Dataset) else None)
        f_ctx.visititems(lambda n, o: d_ctx.__setitem__(n, o[:]) if isinstance(o, h5py.Dataset) else None)
        assert set(d_num) == set(d_ctx) and len(d_num) > 0
        for k in d_num:
            np.testing.assert_array_equal(d_num[k], d_ctx[k])


def test_bands_auto_levels(tmp_path, snapshots, keep_work_folder):
    snapshots("sph", numbers=(0, 1))
    cfg = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
               calculation=[_step(MEAN, input={"field": "frac"}, settings={"res": 12}, output={"grid": "g"}),
                            {"op": "bands", "input": {"grid": "g"}, "settings": {"bands": [{"field": "frac", "mode": "contour"}]}}],
               objects=[{"type": "volume", "grid": "g"}])
    cfg["export"]["blender"] = {"enabled": False}
    cfg["export"]["viewer"] = {"enabled": True, "dir": str(tmp_path / "Viewer")}
    assert pipeline.check(cfg) == []
    r = pipeline.run(cfg)
    m0 = json.load(open(r["exports"][0]["files"][0] + ".json"))
    m1 = json.load(open(r["exports"][1]["files"][0] + ".json"))
    l0, l1 = m0["extra"]["layers"][0], m1["extra"]["layers"][0]
    assert l0["level"] > 0 and l0["width"] > 0
    assert l0["level"] == l1["level"] and l0["width"] == l1["width"]

    cfg_bad = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
                   calculation=[_step(MEAN, input={"field": "frac"}, settings={"res": 12}, output={"grid": "g"}),
                                {"op": "bands", "input": {"grid": "g"}, "settings": {"bands": [{"field": "frac", "mode": "contour", "level": "context:foo"}]}}],
                   objects=[{"type": "volume", "grid": "g"}])
    assert any("band level" in e for e in pipeline.check(cfg_bad))


def test_isosurface_auto_threshold(tmp_path, snapshots):
    snapshots("amr", numbers=(0, 1))
    cfg = _cfg(tmp_path, loading={"type": "volume", "layout": "levels", "fields": ["density"]},
               calculation=[{"op": "isosurface", "input": {"field": "density"}, "output": {"surface": "auto_shell"}}],
               objects=[{"type": "surface", "surface": "auto_shell"}])
    assert pipeline.check(cfg) == []
    r = pipeline.run(cfg)
    f0 = r["exports"][0]["facts"]["Obj"]
    f1 = r["exports"][1]["facts"]["Obj"]
    assert f0["vertices"] > 0 and f0["threshold"] > 0
    assert f1["threshold"] == f0["threshold"]

    # Resuming after removing frame 1 must reuse the exact same threshold from sequence.json
    os.remove(tmp_path / "Output" / "Obj" / "Obj_0001.h5")
    r_res = pipeline.run(cfg, export={"resume": True})
    assert r_res["exports"][1]["facts"]["Obj"]["threshold"] == f0["threshold"]

    # Parallel workers must also share the first snapshot's threshold
    if multiprocessing.get_start_method(allow_none=False) == "fork":
        r_par = pipeline.run(cfg, export={"blender": {"dir": str(tmp_path / "OutPar")}, "workers": 2})
        assert r_par["exports"][0]["facts"]["Obj"]["threshold"] == f0["threshold"]
        assert r_par["exports"][1]["facts"]["Obj"]["threshold"] == f0["threshold"]


def test_fields_command_lists_a_snapshot(tmp_path, snapshots, capsys):
    from astrocanvas import cli
    snapshots("amr", numbers=(0,))
    assert cli.main(["fields", str(tmp_path / "Data" / "snap_0000.hdf5")]) == 0
    out = capsys.readouterr().out
    assert "AMR:" in out and "density" in out


def test_dark_matter_run_names_every_input(tmp_path, snapshots):
    """Particles without a smoothing length: the step that makes it and the deposit that uses it are both in the pipeline."""
    snapshots("par", numbers=(0,))
    make = {"op": "smoothing_length", "settings": {"neighbours": 32}, "output": {"field": "h"}}
    dep = {"op": "deposit",
           "input": {"field": "particle_mass", "smoothing_length": "h"},
           "settings": {"intensive": False, "res": 24},
           "output": {"grid": "dm", "field": "density"}}
    cfg = lambda *steps, fields=("particle_mass",): _cfg(
        tmp_path, loading={"type": "particles", "ptype": "io", "fields": list(fields)}, calculation=list(steps),
        objects=[{"type": "surface"}])
    iso = _step(ISO, input={"grid": "dm"})
    assert pipeline.check(cfg(make, dep, iso)) == []
    assert pipeline.run(cfg(make, dep, iso))["exports"][0]["facts"]["Obj"]["vertices"] > 0
    assert any("input.smoothing_length names 'h'" in p and "\"op\": \"smoothing_length\"" in p for p in pipeline.check(cfg(dep, iso)))
    assert any("already in loading.fields" in p for p in pipeline.check(cfg(make, dep, iso, fields=("particle_mass", "h"))))


def test_check_wants_every_input_named(tmp_path):
    (tmp_path / "Data").mkdir()
    text = lambda **k: "\n".join(pipeline.check(_cfg(tmp_path, **k)))
    dep = text(calculation=[{"op": "deposit"}])
    assert all(f"\"input.{k}\" is missing" in dep for k in ("field", "smoothing_length", "mass"))
    assert "\"input.mass\"" not in text(calculation=[{"op": "deposit", "settings": {"intensive": False}}])
    assert "input.density names 'rho'" in text(calculation=[_step(MEAN, input={"field": "frac", "density": "rho"})])
    assert "name the fields to read" in text(loading={"type": "volume"})
    assert "\"input.field\" is missing" in text(calculation=[RHO, {"op": "isosurface", "input": {"grid": "grid"}}])


def test_as_taken_for_the_grid_name_is_explained(tmp_path):
    (tmp_path / "Data").mkdir()
    problems = pipeline.check(_cfg(tmp_path, calculation=[RHO], objects=[{"type": "volume", "grid": "density"}]))
    assert any("'density' is a field (\"output.field\")" in p and "['grid']" in p for p in problems)


def test_step_group_check_messages(tmp_path):
    """Every error message for misplaced, renamed, unknown, or non-object step groups."""
    (tmp_path / "Data").mkdir()
    # Key directly in step + old "as" name
    p1 = pipeline.check(_cfg(tmp_path, calculation=[{"op": "deposit", "res": 128, "as": "rho"}]))
    assert any('calculation[0] deposit: "res" belongs in "settings".' in p for p in p1), p1
    assert any('calculation[0] deposit: "as" is now "field" in "output".' in p for p in p1), p1
    # A key that input and output both have: the old flat one named the input
    p1 = pipeline.check(_cfg(tmp_path, calculation=[{"op": "deposit", "field": "density"}, {"op": "bands", "grid": "g"}]))
    assert any('calculation[0] deposit: "field" belongs in "input".' in p for p in p1), p1
    assert any('calculation[1] bands: "grid" belongs in "input".' in p for p in p1), p1
    # Key in wrong group
    p2 = pipeline.check(_cfg(tmp_path, calculation=[{"op": "deposit", "input": {"res": 128}}]))
    assert any('calculation[0] deposit: "res" is in "input", but belongs in "settings".' in p for p in p2), p2
    # Unknown key in a group
    p3 = pipeline.check(_cfg(tmp_path, calculation=[{"op": "deposit", "settings": {"bogus": 1}}]))
    assert any('in "settings"' in p and "'bogus'" in p and "'res'" in p for p in p3), p3
    # Non-object group must not crash
    p4 = pipeline.check(_cfg(tmp_path, calculation=[{"op": "deposit", "settings": 42}]))
    assert any('"settings" must be an object' in p for p in p4), p4


def test_deposit_renamed_output_field_and_cli_set(tmp_path, snapshots):
    """A deposit whose input and output fields have different names, plus --set calculation.0.settings.res=..."""
    from astrocanvas.cli import main
    snapshots("par", numbers=(0,))
    cfg = _cfg(tmp_path, loading={"type": "particles", "ptype": "io", "fields": FIELDS},
               calculation=[{"op": "deposit",
                             "input": {"field": "particle_mass", "smoothing_length": "smoothing_length"},
                             "settings": {"intensive": False, "res": 32},
                             "output": {"grid": "g", "field": "rho_out"}},
                            {"op": "isosurface",
                             "input": {"grid": "g", "field": "rho_out"},
                             "settings": {"threshold": 0.5}}],
               objects=[{"type": "surface"}])
    p = tmp_path / "pipeline.json"
    p.write_text(json.dumps(cfg))
    assert main(["check", str(p)]) == 0
    assert main(["run", str(p), "--set", "calculation.0.settings.res=16"]) == 0
    seq = json.load(open(tmp_path / "Output" / "sequence.json"))
    assert seq["export"]["arguments"]["calculation"][0]["settings"]["res"] == 16
    assert seq["frames"][0]["facts"]["Obj"]["vertices"] > 0


def test_dark_matter_bands_are_inferno(tmp_path):
    from astrocanvas.backend.export.bands import read_emission_bands
    from astrocanvas.backend.calculate.bands import is_dark_matter
    assert all(is_dark_matter(p) for p in ("PartType1", "DarkMatter", "dm"))
    assert not any(is_dark_matter(p) for p in ("gas", "PartType0", "io", "nbody", None))
    out = tmp_path / "Output"
    (out / "Obj").mkdir(parents=True)
    extra = {"cmap": "inferno", "distribution": {"min": 0, "max": 4, "percentiles": {"1": 0}, "log": True}}
    (out / "Obj" / "Obj_0000.vdb.json").write_text(json.dumps({"extra": extra}))
    (out / "sequence.json").write_text(json.dumps({"astrocanvas_sequence": 2, "frames": [{"frame": 0, "files": ["Obj/Obj_0000.vdb"]}]}))
    b = read_emission_bands(str(out))
    assert b["cmap"] == "inferno" and b["cmap_start"] == 0.15
    o = read_emission_bands(str(out), override={"cmap": "turbo"})          # blender.json wins
    assert o["cmap"] == "turbo" and "cmap_start" not in o
