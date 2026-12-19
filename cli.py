"""
Command line:

    astrocanvas run pipeline.json [--start N] [--end M] [--workers K] [--resume]
                                  [--set export.output.dir=Out2 --set export.objects.0.res=128 --set calculation.3.res=128 ...]
    astrocanvas check pipeline.json
    astrocanvas plugins [pipeline.json]      (with a pipeline: its plugin files too)

Without a pip install:  python <clone>/cli.py run pipeline.json
"""
import argparse
import copy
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


def _deep_update(target: dict, changes: dict) -> None:
    for k, v in changes.items():
        if isinstance(v, dict) and isinstance(target.get(k), dict):
            _deep_update(target[k], v)
        else:
            target[k] = v


def _apply_list_sets(cfg_path, overrides):
    """
    Overrides that reach into a list (calculation.3.box.size=80, export.objects.0.res=64)
    edit a copy of that list from pipeline.json, since a list can't be merged by key.
    """
    with open(cfg_path) as fh:
        given = json.load(fh)

    def resolve(node, sets):
        if isinstance(node, list) and isinstance(sets, dict) and all(str(k).isdigit() for k in sets):
            entries = copy.deepcopy(node)
            for idx, opts in sets.items():
                _deep_update(entries[int(idx)], opts)
            return entries
        if isinstance(node, dict) and isinstance(sets, dict):
            return {k: resolve(node.get(k), v) for k, v in sets.items()}
        return sets

    return resolve(given, overrides)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="astrocanvas", description="AstroCanvas: simulation data to Blender and the web.")
    sub = ap.add_subparsers(dest="command", required=True)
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
    a = ap.parse_args(argv)

    from .Backend import pipeline
    from .Backend.pipeline import ensure_handler
    if a.command == "plugins":
        if a.pipeline:
            pipeline.load_config(a.pipeline)
        for kind, names in pipeline.available().items():
            for name in names:
                plugin = pipeline.get_plugin(kind, name)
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
        overrides.setdefault("export", {}).setdefault("output", {})["workers"] = a.workers
    if a.resume:
        overrides.setdefault("export", {}).setdefault("output", {})["resume"] = True
    ensure_handler("WARNING" if a.quiet else None)
    try:
        pipeline.run(a.pipeline, **overrides)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if not __package__:
        # run as a file (python path/to/cli.py ...) from a clone that is not pip-installed
        import os
        import runpy
        runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "local_import.py"))
        from astrocanvas.cli import main
    sys.exit(main())
