"""Tests for cli.py subcommands and argument handling."""
import json
import pytest

from astrocanvas import cli


def test_cli_plugins_lists_registered_plugins(capsys):
    rc = cli.main(["plugins"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "loader volume:" in out
    assert "loader particles:" in out


def test_cli_set_parses_json_and_strings_and_rejects_invalid():
    overrides = {}
    cli._set(overrides, "a.b=42")
    cli._set(overrides, "a.flag=true")
    cli._set(overrides, "a.items=[1, 2]")
    cli._set(overrides, "a.name=hello")
    assert overrides == {"a": {"b": 42, "flag": True, "items": [1, 2], "name": "hello"}}

    with pytest.raises(SystemExit):
        cli._set({}, "missing_equals")


def test_cli_run_forwards_flags_and_handles_value_error(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "pipeline.json"
    cfg.write_text(json.dumps({"snapshot": {"name": "test"}, "export": {"blender": {"dir": "Out"}}}))

    seen = {}

    def fake_run(path, **overrides):
        seen["path"] = path
        seen["overrides"] = overrides

    import astrocanvas.backend.pipeline as pipeline
    monkeypatch.setattr(pipeline, "run", fake_run)

    rc = cli.main([
        "run", str(cfg),
        "--start", "2",
        "--end", "5",
        "--workers", "3",
        "--resume",
        "--quiet",
        "--set", "export.blender.dir=Out2",
    ])
    assert rc == 0
    assert seen["path"] == str(cfg)
    assert seen["overrides"]["snapshot"]["frames"] == {"start": 2, "end": 5}
    assert seen["overrides"]["export"]["workers"] == 3
    assert seen["overrides"]["export"]["resume"] is True
    assert seen["overrides"]["export"]["blender"]["dir"] == "Out2"

    def fail_run(path, **overrides):
        raise ValueError("bad pipeline setting")

    monkeypatch.setattr(pipeline, "run", fail_run)
    rc = cli.main(["run", str(cfg)])
    assert rc == 1
    assert "bad pipeline setting" in capsys.readouterr().err


def test_cli_view_needs_no_settings(tmp_path, monkeypatch):
    import webbrowser
    import astrocanvas.viewer.quick_view as quick_view

    snap = tmp_path / "snap_0001"
    snap.write_text("")
    seen, opened = {}, []

    def fake_view(path, out, **options):
        seen.update(options, path=path)
        page = tmp_path / out
        page.write_text("")
        return page

    monkeypatch.setattr(quick_view, "view", fake_view)
    monkeypatch.setattr(webbrowser, "open", opened.append)
    assert cli.main(["view", str(snap)]) == 0
    assert seen["path"] == str(snap) and seen["field"] == "density" and seen["log"] is None
    assert opened == [(tmp_path / "snap_0001_density.html").as_uri()]
    assert cli.main(["view", str(snap), "--linear", "--no-open"]) == 0
    assert seen["log"] is False and len(opened) == 1
    with pytest.raises(SystemExit):
        cli.main(["view", str(tmp_path / "missing")])
