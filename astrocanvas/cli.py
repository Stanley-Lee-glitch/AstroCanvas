"""
Command line:

    astrocanvas view snapshot [--field F] [--out page.html] [--log | --linear] [--center X Y Z] [--size L]
                                             (look at one snapshot in the browser; no settings file)
    astrocanvas run pipeline.json [--start N] [--end M] [--workers K] [--resume]
                                  [--set export.blender.dir=Out2 --set export.objects.0.res=128 --set calculation.3.res=128 ...]
    astrocanvas check pipeline.json
    astrocanvas plugins [pipeline.json]      (with a pipeline: its plugin files too)
    astrocanvas fields snapshot              (what is in a snapshot, to write pipeline.json)
    astrocanvas render blender.json [--frames 0:28] [--set key=value ...] [--out PATH] [--blender PATH]
                                             (the pictures, with Blender)
    astrocanvas render --open blender.json   (the scene in Blender's window)
    astrocanvas viewer Output --out Viewer [--res N] [--every N] [--look blender.json] [--inline]
                                             (the web page of a finished run)
    astrocanvas viewer --update Viewer ...   (put the current page into built viewer folders)

Without a pip install:  python <clone>/cli.py run pipeline.json
"""
import argparse
import json
import sys


def _set(cfg_overrides: dict, assignment: str) -> None:
    """--set a.b.c=value: value is read as JSON when it parses (numbers, true, lists), else a string."""
    key, _, raw = assignment.partition("=")
    if not key or not _:
        raise SystemExit(f"--set needs key=value, got {assignment!r}")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = raw
    parts = key.split(".")
    node = cfg_overrides
    for p in parts[:-1]:
        node = node.setdefault(p, {})
    node[parts[-1]] = value


def _apply_list_sets(cfg_path, overrides):
    """
    Overrides that reach into a list (calculation.3.box.size=80, export.objects.0.res=64)
    edit a copy of that list from pipeline.json, since a list can't be merged by key.
    """
    from .backend.settings import _merge
    with open(cfg_path) as fh:
        given = json.load(fh)

    def resolve(node, sets):
        if isinstance(node, list) and isinstance(sets, dict) and all(str(k).isdigit() for k in sets):
            entries = list(node)
            for idx, opts in sets.items():
                entries[int(idx)] = _merge(entries[int(idx)], opts)
            return entries
        if isinstance(node, dict) and isinstance(sets, dict):
            return {k: resolve(node.get(k), v) for k, v in sets.items()}
        return sets

    return resolve(given, overrides)


def _view(parser, a):
    """`astrocanvas view`: write the page of one snapshot and open it in the browser."""
    import pathlib
    import webbrowser
    from .viewer.quick_view import view
    if not pathlib.Path(a.snapshot).exists():
        parser.error(f"{a.snapshot} does not exist")
    if a.center and a.size is None:
        parser.error("--center needs --size")
    out = a.out or f"{pathlib.Path(a.snapshot).name}_{a.field}.html"
    from yt.utilities.exceptions import YTFieldNotFound
    try:
        page = view(a.snapshot, field=a.field, res=a.res, log=a.log, center=a.center, size=a.size, out=out)
    except YTFieldNotFound:
        parser.error(f"{a.snapshot} has no field {a.field!r}; list its fields with: astrocanvas fields {a.snapshot}")
    print("wrote", page)
    if not a.no_open:
        webbrowser.open(page.resolve().as_uri())
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="astrocanvas", description="AstroCanvas: simulation data to Blender and the web.")
    sub = ap.add_subparsers(dest="command", required=True)
    w = sub.add_parser("view", help="look at one snapshot in the browser, with no settings file")
    w.add_argument("snapshot", help="path to one simulation snapshot")
    w.add_argument("--field", default="density", help="yt field to show (default: density; `astrocanvas fields` lists them)")
    w.add_argument("--out", help="page to write (default: <snapshot>_<field>.html in this folder)")
    w.add_argument("--res", type=int, default=128, help="cells per side of the page's cubes (default 128)")
    scale = w.add_mutually_exclusive_group()
    scale.add_argument("--log", action="store_true", default=None, help="show log10 of the field (default: chosen from the values)")
    scale.add_argument("--linear", action="store_false", dest="log", help="show the field itself")
    w.add_argument("--center", type=float, nargs=3, metavar=("X", "Y", "Z"), help="centre of the part to show, in code units (with --size)")
    w.add_argument("--size", type=float, help="side of the part to show, in code units (default: the whole box)")
    w.add_argument("--no-open", action="store_true", help="only write the page")
    r = sub.add_parser("run", help="export every snapshot as pipeline.json says")
    r.add_argument("pipeline")
    r.add_argument("--start", type=int, help="first frame (position in the sorted snapshot list)")
    r.add_argument("--end", type=int, help="last frame (inclusive)")
    r.add_argument("--workers", type=int, help="frames exported in parallel")
    r.add_argument("--resume", action="store_true", help="skip frames already written")
    r.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="override one setting")
    r.add_argument("--quiet", action="store_true", help="only warnings and errors")
    c = sub.add_parser("check", help="list problems in a pipeline.json without running it")
    c.add_argument("pipeline")
    pl = sub.add_parser("plugins", help="list the available plugins and their options")
    pl.add_argument("pipeline", nargs="?", help="also load this pipeline's plugin files")
    fl = sub.add_parser("fields", help="list what is in a snapshot: its fields, AMR levels or particle types")
    fl.add_argument("snapshot", help="path to one simulation snapshot")
    v = sub.add_parser("viewer", help="build the web page of a pipeline output, or update built ones")
    v.add_argument("output", nargs="?", help="the folder `astrocanvas run` wrote (with sequence.json)")
    v.add_argument("--out", help="viewer folder to write")
    v.add_argument("--look", help="blender.json with the look (default: blender.json next to the output folder)")
    v.add_argument("--res", type=int, help="cells per side of the viewer's cubes")
    v.add_argument("--every", type=int, default=1, help="only every N-th snapshot (default 1: all)")
    v.add_argument("--inline", action="store_true", help="one self-contained index.html")
    v.add_argument("--update", nargs="+", metavar="DIR", help="put the current page into these built folders; data untouched")
    b = sub.add_parser("render", help="render a pipeline output with Blender, from its blender.json")
    b.add_argument("settings", nargs="?", default="blender.json", help="blender.json (default: the one in this folder)")
    b.add_argument("--frames", help="one frame (20) or a range (0:28); default: all")
    b.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", dest="sets",
                   help="change one setting for this run, e.g. --set camera.view=mid (repeatable)")
    b.add_argument("--out", help="start of the picture names (default: Images/frame_ next to blender.json)")
    b.add_argument("--open", action="store_true", help="open the scene in Blender's window instead of rendering")
    b.add_argument("--blender", metavar="PATH", help="the Blender program (default: the BLENDER variable, the PATH, the usual install folder)")
    b.add_argument("--describe", action="store_true", help="list every camera, object and material type of blender.json")
    a = ap.parse_args(argv)

    if a.command == "view":
        return _view(w, a)

    if a.command == "render":
        from .blender.launch import render
        try:
            return render(a.settings, a.blender, sets=a.sets, frames=a.frames, out=a.out, open_window=a.open, describe=a.describe)
        except FileNotFoundError as e:
            b.error(str(e))

    if a.command == "viewer":
        from .viewer.build import build, update_folder
        if a.every < 1:
            v.error("--every must be 1 or more")
        if a.update:
            if a.output or a.out:
                v.error("--update takes only viewer folders")
            for folder in a.update:
                print("updated", update_folder(folder))
            return 0
        if not (a.output and a.out):
            v.error("give the output folder and --out DIR (or --update DIR ...)")
        page = build(a.output, a.out, a.look, a.res, a.inline, a.every)
        print("wrote", page)
        return 0

    if a.command == "fields":
        from .backend.load.fields import describe_snapshot
        print(describe_snapshot(a.snapshot))
        return 0

    from .backend import pipeline, registry
    from .backend.registry import ensure_handler
    if a.command == "plugins":
        if a.pipeline:
            pipeline.load_config(a.pipeline)
        for kind, names in registry.available().items():
            for name in names:
                plugin = registry.get_plugin(kind, name)
                doc = (plugin.__doc__ or "").strip().splitlines()
                print(f"{kind} {name}: {doc[0] if doc else ''}")
                options = getattr(plugin, "options", {}) or {}
                for key, value in options.items():
                    print(f"    {key} = {json.dumps(value, default=str)}")
        return 0
    if a.command == "check":
        problems = pipeline.check(a.pipeline)
        if problems:
            print("Problems:\n  - " + "\n  - ".join(problems))
            return 1
        print(f"{a.pipeline}: OK")
        return 0
    overrides = {}
    for s in a.set:
        _set(overrides, s)
    overrides = _apply_list_sets(a.pipeline, overrides)
    frames = {k: v for k, v in (("start", a.start), ("end", a.end)) if v is not None}
    if frames:
        overrides.setdefault("snapshot", {}).setdefault("frames", {}).update(frames)
    if a.workers:
        overrides.setdefault("export", {})["workers"] = a.workers
    if a.resume:
        overrides.setdefault("export", {})["resume"] = True
    ensure_handler("WARNING" if a.quiet else None)
    try:
        pipeline.run(a.pipeline, **overrides)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    return 0
