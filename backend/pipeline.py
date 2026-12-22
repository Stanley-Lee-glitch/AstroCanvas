"""
Run a whole export from one settings file: ``pipeline.json``.

    astrocanvas run pipeline.json          # command line
    astrocanvas.run("pipeline.json")       # Python, same thing

A pipeline says what to compute; how it looks (colours, camera) lives in
blender.json, so a look change never re-runs this. It has four sections, in the order
the work happens, plus the plugin files it uses:

    plugins       Python files that register more steps (bare name = backend/plugin/<name>.py)
    snapshot      which files      {"name": "Impact", "input": {"dir": "Data", "pattern": "*.hdf5"},
                                    "frames": {"start", "end", "interpolate", "max_gap"}}
    loading       file -> data     {"type": "volume" (AMR grids) | "particles" (SPH), ...}
    calculation   data -> data     one ordered list of steps, each {"op": name, ...options}.
                                   A step with "once": true runs only on the first snapshot,
                                   at its place in the list; what it returns goes into the
                                   context, which later steps read as "context:<key>".
    export        data -> files    {"space": {...}, "workers": 1, "resume": false,
                                    "blender": {"enabled": true, "dir": "Output"},
                                    "viewer": {"enabled": true, "dir": "Viewer", "res": 128, "every": 1},
                                    "objects": [one entry per object: "volume" (VDB),
                                                "surface" (mesh .h5), "particles" (.h5),
                                                "lines" (.h5)]}
                                   Each object writes its own file per frame:
                                   <output>/<object name>/<object name>_NNNN.vdb or .h5
                                   (<output>: blender.dir, or <viewer.dir>_work without blender)

A minimal pipeline:

    {"snapshot": {"input": {"dir": "Data", "pattern": "*.athdf"}},
     "loading":  {"type": "volume", "fields": ["density"], "layout": "levels"},
     "export":   {"blender": {"dir": "Output"}, "objects": [{"type": "volume", "log": true}]}}

Everything not given has a default (``DEFAULTS`` below and each plugin's ``options``).
``check(config)`` lists every problem before anything runs.

Your own plugin is a Python file named in ``"plugins"``; it registers functions:

    from astrocanvas import register

    @register("op", "my_temperature")
    def my_temperature(data, options, context):
        return {"T": ...}                # new particle field(s); "grid/field" for a grid field

Plugin kinds: "loader", "derived" (field getters built from the first snapshot),
"op" (a calculation step) and "object" (an export object: a class with ``options``,
``prepare`` and ``write``). The built-in ones are in load/loaders.py, calculate/steps.py
and export/objects.py.
"""

import copy
import functools
import importlib.util
import json
import logging
import os
from typing import Callable, Dict, List, Optional, Union

import numpy as np

logger = logging.getLogger("astrocanvas")

# ==================================================================
# Logging (messages go to the "astrocanvas" logger)
# ==================================================================


def ensure_handler(level=None) -> None:
    """Print AstroCanvas messages to the console if the application set up no logging."""
    if not logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        if logger.level == logging.NOTSET:
            logger.setLevel(logging.INFO)
    if level is not None:
        logger.setLevel(level)


def set_log_level(level) -> None:
    """"DEBUG", "INFO", "WARNING" or "ERROR" (or a logging constant)."""
    ensure_handler()
    logger.setLevel(level.upper() if isinstance(level, str) else level)


# ==================================================================
# Registry
# ==================================================================

KINDS = ("loader", "derived", "op", "object")
_REGISTRY: Dict[str, Dict[str, object]] = {k: {} for k in KINDS}


def register(kind: str, name: Optional[str] = None):
    """Decorator: ``@register("op", "my_op")`` makes a function usable by name in pipeline.json."""
    if kind not in KINDS:
        raise ValueError(f"Unknown plugin kind {kind!r}; use one of {KINDS}.")

    def deco(obj):
        _REGISTRY[kind][name or obj.__name__] = obj
        return obj
    return deco


def get_plugin(kind: str, name: str):
    try:
        return _REGISTRY[kind][name]
    except KeyError:
        raise KeyError(f"No {kind} plugin named {name!r}. Available: {sorted(_REGISTRY[kind])}. "
                       f"A plugin file listed under \"plugins\" can register more.") from None


def available(kind: Optional[str] = None):
    """Names of the registered plugins ({kind: [names]}, or a list for one kind)."""
    if kind is not None:
        return sorted(_REGISTRY[kind])
    return {k: sorted(v) for k, v in _REGISTRY.items()}


def load_plugin_file(path: str) -> None:
    """Import a plugin file (it registers its functions when imported)."""
    name = "astrocanvas_plugin_" + os.path.splitext(os.path.basename(path))[0]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


# ==================================================================
# Settings
# ==================================================================

BLENDER_DEFAULTS = {"enabled": True, "dir": "Output"}
VIEWER_DEFAULTS = {"enabled": True, "dir": "Viewer", "res": None, "every": 1}

DEFAULTS = {
    "plugins": [],
    "snapshot": {
        "name": None,             # default: the folder that holds pipeline.json's output folder
        "input": {"dir": "Data", "pattern": None},
        "frames": {"start": None, "end": None, "interpolate": True, "max_gap": 3},
    },
    "loading": {"type": "volume"},
    "calculation": [],
    "export": {
        "space": {},
        "workers": 1,
        "resume": False,
        "blender": None,
        "viewer": None,
        "objects": [],
    },
}
SECTION_KEYS = {"snapshot": ("name", "input", "frames"),
                "export": ("space", "workers", "resume", "blender", "viewer", "objects")}


def _merge(defaults: dict, given: dict) -> dict:
    out = copy.deepcopy(defaults)
    for k, v in (given or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config(config: Union[str, dict], overrides: Optional[dict] = None) -> dict:
    """
    pipeline.json (path) or a dict -> complete settings: defaults filled in, relative
    paths made absolute (relative to the json file's folder, or the current folder for
    a dict), plugin files imported. ``overrides`` is merged on top (same shape).
    """
    if isinstance(config, (str, os.PathLike)):
        path = os.path.abspath(config)
        with open(path) as fh:
            given = json.load(fh)
        base = os.path.dirname(path)
    else:
        given, base = dict(config), os.getcwd()
    cfg = _merge(DEFAULTS, given)
    if overrides:
        cfg = _merge(cfg, overrides)
    absolute = lambda p: p if p is None or os.path.isabs(p) else os.path.normpath(os.path.join(base, p))
    snap, exp = cfg["snapshot"], cfg["export"]
    snap["input"]["dir"] = absolute(snap["input"]["dir"])
    if isinstance(exp.get("blender"), dict):
        exp["blender"] = _merge(BLENDER_DEFAULTS, exp["blender"])
        exp["blender"]["dir"] = absolute(exp["blender"]["dir"])
    if isinstance(exp.get("viewer"), dict):
        exp["viewer"] = _merge(VIEWER_DEFAULTS, exp["viewer"])
        exp["viewer"]["dir"] = absolute(exp["viewer"]["dir"])
    cfg["plugins"] = [_plugin_path(p, absolute) for p in cfg["plugins"]]
    cfg["_base"] = base
    if snap["name"] is None:
        snap["name"] = os.path.basename(os.path.dirname(output_dir(cfg).rstrip(os.sep))) or "Object"
    _ensure_plugins(cfg)
    return cfg


PLUGIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugin")


def _plugin_path(p: str, absolute) -> str:
    """A plugin file path (relative to pipeline.json), or the bare name of a file in backend/plugin/."""
    bundled = os.path.join(PLUGIN_DIR, p if p.endswith(".py") else p + ".py")
    if os.sep not in p and "/" not in p and not os.path.exists(absolute(p)) and os.path.exists(bundled):
        return bundled
    return absolute(p)


_loaded_plugin_files = set()


def _ensure_plugins(cfg: dict) -> None:
    """Import the pipeline's plugin files once per process (worker processes too)."""
    for p in cfg.get("plugins", []):
        if p not in _loaded_plugin_files:
            load_plugin_file(p)
            _loaded_plugin_files.add(p)


def blender_enabled(cfg: dict) -> bool:
    b = cfg["export"].get("blender")
    return isinstance(b, dict) and bool(b.get("enabled", True))


def viewer_enabled(cfg: dict) -> bool:
    v = cfg["export"].get("viewer")
    return isinstance(v, dict) and bool(v.get("enabled", True))


def output_dir(cfg: dict) -> str:
    """Where the objects and sequence.json are written: ``blender.dir``, or for a viewer-only run
    ``<viewer.dir>_work``, so the viewer folder holds nothing but the page and an earlier Blender
    export is left alone."""
    if blender_enabled(cfg):
        return cfg["export"]["blender"]["dir"]
    if viewer_enabled(cfg):
        return cfg["export"]["viewer"]["dir"].rstrip("/" + os.sep) + "_work"
    return os.path.join(cfg.get("_base", os.getcwd()), "Output")


def object_name(cfg: dict, i: int, obj: dict) -> str:
    """The object's "name", or the pipeline's name (one object), or <name>_<type><i>."""
    if obj.get("name"):
        return obj["name"]
    name = cfg["snapshot"]["name"]
    return name if len(cfg["export"]["objects"]) == 1 else f"{name}_{obj.get('type')}{i}"


STEP_KEYS = ("type", "name", "op", "once")


def _options(plugin, given: dict, where: str, problems: List[str]) -> dict:
    """Plugin defaults + given options; unknown keys are reported."""
    defaults = getattr(plugin, "options", {}) or {}
    given = {k: v for k, v in given.items() if not str(k).startswith("_")}   # "_comment" etc.
    unknown = set(given) - set(defaults) - set(STEP_KEYS)
    if unknown:
        problems.append(f"{where}: unknown option(s) {sorted(unknown)}; known: {sorted(defaults)}")
    out = copy.deepcopy(defaults)
    out.update({k: v for k, v in given.items() if k not in STEP_KEYS})
    return out


def _unknown_keys(node: dict, known, where: str, problems: List[str]) -> None:
    bad = {k for k in node if not str(k).startswith("_")} - set(known)
    if bad:
        problems.append(f"{where}: unknown option(s) {sorted(bad)}; known: {sorted(known)}")


GRID_RULE = ("particles reach a grid only through a \"deposit\" step under calculation; "
             "give this the \"grid\" that step makes.")


def _grid_missing(cfg: dict, opts: dict) -> bool:
    """A step or object that works on a grid, with no "grid", on particle data."""
    return cfg["loading"].get("type") == "particles" and "grid" in opts and not opts["grid"]


def check(config: Union[str, dict], raise_on_error: bool = False) -> List[str]:
    """
    Every problem in a pipeline, as plain sentences (empty list = fine to run).
    Checks section names, plugin names, plugin options, frame numbers, the space rule,
    object names and whether the input folder has snapshots.
    """
    problems: List[str] = []
    try:
        cfg = config if isinstance(config, dict) and "_checked" in config else load_config(config)
    except Exception as e:     # unreadable json, missing plugin file
        problems.append(f"Could not read the pipeline: {e}")
        cfg = None
    if cfg is not None:
        _unknown_keys(cfg, DEFAULTS, "pipeline.json", problems)
        for sec in ("snapshot", "loading", "export"):
            if not isinstance(cfg[sec], dict):
                problems.append(f"\"{sec}\" must be an object {{...}}.")
        if not isinstance(cfg["calculation"], list):
            problems.append("\"calculation\" must be a list of steps [{\"op\": ...}, ...].")
            cfg["calculation"] = []
        snap, exp = cfg["snapshot"], cfg["export"]
        _unknown_keys(snap, SECTION_KEYS["snapshot"], "snapshot", problems)
        _unknown_keys(exp, SECTION_KEYS["export"], "export", problems)
        _unknown_keys(snap["frames"], DEFAULTS["snapshot"]["frames"], "snapshot.frames", problems)
        for k in ("start", "end"):
            v = snap["frames"].get(k)
            if v is not None and (not isinstance(v, int) or v < 0):
                problems.append(f"snapshot.frames.{k} must be a frame number >= 0 or null, not {v!r}.")
        workers = exp.get("workers", 1)
        if not isinstance(workers, int) or isinstance(workers, bool) or workers < 1:
            problems.append("export.workers must be a whole number >= 1.")
        if not isinstance(exp.get("resume", False), bool):
            problems.append("export.resume must be true or false.")
        bcfg = exp.get("blender")
        if bcfg is not None:
            if not isinstance(bcfg, dict):
                problems.append("export.blender must be an object {\"enabled\": ..., \"dir\": ...}.")
            else:
                _unknown_keys(bcfg, BLENDER_DEFAULTS, "export.blender", problems)
                if not isinstance(bcfg.get("enabled", True), bool):
                    problems.append("export.blender.enabled must be true or false.")
        vcfg = exp.get("viewer")
        if vcfg is not None:
            if not isinstance(vcfg, dict):
                problems.append("export.viewer must be an object {\"enabled\": ..., \"dir\": ..., \"res\": ..., \"every\": ...}.")
            else:
                _unknown_keys(vcfg, VIEWER_DEFAULTS, "export.viewer", problems)
                if not isinstance(vcfg.get("enabled", True), bool):
                    problems.append("export.viewer.enabled must be true or false.")
                vr = vcfg.get("res")
                if vr is not None and (not isinstance(vr, int) or isinstance(vr, bool) or vr < 8):
                    problems.append(f"export.viewer.res must be a whole number >= 8 or null, not {vr!r}.")
                ve = vcfg.get("every", 1)
                if not isinstance(ve, int) or isinstance(ve, bool) or ve < 1:
                    problems.append(f"export.viewer.every must be a whole number >= 1, not {ve!r}.")
        b_on, v_on = blender_enabled(cfg), viewer_enabled(cfg)
        if not b_on and not v_on:
            problems.append("export: enable at least one of \"blender\" or \"viewer\", e.g. "
                            "\"blender\": {\"enabled\": true, \"dir\": \"Output\"}.")
        _unknown_keys(exp["space"], ("scale", "center", "fit"), "export.space", problems)
        if exp["space"].get("fit") is not None and "scale" in exp["space"]:
            problems.append("export.space: give fit or scale, not both.")

        try:
            loader = get_plugin("loader", cfg["loading"].get("type"))
            _options(loader, cfg["loading"], "loading", problems)
            for d in cfg["loading"].get("derived", []) or []:
                try:
                    _options(get_plugin("derived", d.get("type")), d, f"loading.derived {d.get('type')}", problems)
                except KeyError as e:
                    problems.append(str(e.args[0]))
        except KeyError as e:
            problems.append(str(e.args[0]))
        for i, step in enumerate(cfg["calculation"]):
            try:
                op = get_plugin("op", step.get("op"))
                opts = _options(op, step, f"calculation[{i}] {step.get('op')}", problems)
                if getattr(op, "validate", None):
                    problems += [f"calculation[{i}] {step.get('op')}: {p}" for p in op.validate(opts, cfg)]
                if _grid_missing(cfg, opts):
                    problems.append(f"calculation[{i}] {step.get('op')}: {GRID_RULE}")
            except KeyError as e:
                problems.append(str(e.args[0]))
            if not isinstance(step.get("once", False), bool):
                problems.append(f"calculation[{i}] {step.get('op')}: \"once\" must be true or false.")
        if not exp["objects"]:
            problems.append("\"export.objects\" is empty: say what to write, e.g. [{\"type\": \"volume\"}].")
        elif v_on and not any(o.get("type") == "volume" for o in exp["objects"]):
            problems.append("export.viewer is enabled, but the web viewer needs a \"volume\" object in export.objects.")
        names = set()
        for i, obj in enumerate(exp["objects"]):
            try:
                plugin = get_plugin("object", obj.get("type"))
            except KeyError as e:
                problems.append(str(e.args[0]))
                continue
            name = object_name(cfg, i, obj)
            if name in names:
                problems.append(f"export.objects: two objects are named {name!r}; give each a \"name\".")
            names.add(name)
            opts = _options(plugin, obj, f"export.objects[{i}] {obj.get('type')} {name!r}", problems)
            validate = getattr(plugin, "validate", None)
            if validate:
                problems += [f"export.objects[{i}] {name!r}: {p}" for p in validate(opts, cfg)]
            if _grid_missing(cfg, opts):
                problems.append(f"export.objects[{i}] {name!r}: {GRID_RULE}")
        if snap["input"]["dir"] and not os.path.isdir(snap["input"]["dir"]):
            problems.append(f"snapshot.input.dir {snap['input']['dir']} does not exist.")
    if problems and raise_on_error:
        raise ValueError("The pipeline has problems:\n  - " + "\n  - ".join(problems))
    return problems


# ==================================================================
# One frame: load, calculate, prepare each object; then write each object
# ==================================================================

def add_results(data, results: dict):
    """
    Store what an op returned: ``{name: array}`` adds particle fields, and
    ``{"grid/field": array}`` sets a field of a named grid (``data.grids``, see "deposit").
    """
    for key, value in results.items():
        if "/" in key:
            g, f = key.split("/", 1)
            grids = getattr(data, "grids", {})
            if g not in grids:
                raise KeyError(f"No grid {g!r} for {key!r}; grids so far: {sorted(grids)} (make one with \"deposit\").")
            grids[g].fields[f] = np.asarray(value)
        else:
            data.fields.data[key] = np.asarray(value)
    return data


def run_step(data, step: dict, context: dict):
    """One calculation step. An op returns the data, or a dict of results: new fields
    (add_results), or for a "once" step, values that go into the context."""
    op = get_plugin("op", step["op"])
    out = op(data, _options(op, step, "op", []), context)
    if step.get("once"):
        if isinstance(out, dict):
            context.update(out)
        return data
    return add_results(data, out) if isinstance(out, dict) else out


def run_steps(data, steps: list, context: dict):
    """Run steps in order (for every snapshot: "once" steps are left out, their results are in the context)."""
    for step in steps:
        if not step.get("once"):
            data = run_step(data, step, context)
    return data


class Frame(dict):
    """{object name: prepared data} for one snapshot, with its time."""
    time = None


_derived_cache: Dict[str, dict] = {}


def _derived_getters(cfg: dict, ds) -> dict:
    """Field getters from the "derived" plugins, built once per process from the first snapshot."""
    key = json.dumps(cfg["loading"].get("derived", []), sort_keys=True, default=str)
    if key not in _derived_cache:
        getters = {}
        for d in cfg["loading"].get("derived", []) or []:
            plugin = get_plugin("derived", d["type"])
            getters.update(plugin(ds, _options(plugin, d, "derived", [])))
        _derived_cache[key] = getters
    return _derived_cache[key]


def _load(cfg: dict, context: dict, path: str):
    loader = get_plugin("loader", cfg["loading"]["type"])
    return loader(path, _options(loader, cfg["loading"], "loading", []), cfg, context)


def load_frame(cfg: dict, context: dict, path: str) -> Frame:
    """Load one snapshot, run the calculation, and let every object prepare its data."""
    _ensure_plugins(cfg)
    data = run_steps(_load(cfg, context, path), cfg["calculation"], context)
    frame = Frame()
    frame.time = getattr(data, "time", None)
    for i, obj in enumerate(cfg["export"]["objects"]):
        plugin = get_plugin("object", obj["type"])
        opts = _options(plugin, obj, "object", [])
        frame[object_name(cfg, i, obj)] = plugin().prepare(data, opts, cfg, context)
    return frame


def write_frame(cfg: dict, context: dict, frame: Frame, frame_num: int, interpolated: bool) -> dict:
    """Write every object of one frame (one file each); returns the frame's record for sequence.json."""
    _ensure_plugins(cfg)
    files, facts = [], {}
    for i, obj in enumerate(cfg["export"]["objects"]):
        plugin = get_plugin("object", obj["type"])
        name = object_name(cfg, i, obj)
        opts = _options(plugin, obj, "object", [])
        out = plugin().write(frame[name], name, frame_num, opts, cfg, context) or {}
        files += out.get("files", [])
        if out.get("facts"):
            facts[name] = out["facts"]
    logger.info(f"Frame {frame_num}: wrote {len(files)} file(s)" + (" (interpolated)" if interpolated else ""))
    return {"files": files, "facts": facts}


# ==================================================================
# run
# ==================================================================

def _first_snapshot(cfg):
    from .snapshot_loop import collect_snapshot_files
    inp = cfg["snapshot"]["input"]
    files = collect_snapshot_files(inp["dir"], patterns=inp["pattern"])
    if not files:
        raise FileNotFoundError(f"No snapshots in {inp['dir']} (pattern {inp['pattern']}).")
    start = cfg["snapshot"]["frames"]["start"] or 0
    return files[min(start, len(files) - 1)]


def _needs_auto_threshold(step: dict, context: dict) -> bool:
    if step.get("op") != "isosurface" or step.get("threshold") is not None:
        return False
    key = f"{step.get('as', 'surface')}:{step.get('grid') or ''}:{step.get('field', 'density')}"
    return key not in (context.get("auto_thresholds") or {})


def run_once_steps(cfg: dict, context: dict) -> None:
    """The "once" steps (and any automatic isosurface thresholds), on the first snapshot:
    the calculation runs in order up to the last such step, and its results go into context
    so all frames, worker processes, and resumed runs share the same values."""
    steps = cfg["calculation"]
    last = max((i for i, s in enumerate(steps) if s.get("once") or _needs_auto_threshold(s, context)), default=None)
    if last is None:
        return
    data = _load(cfg, context, _first_snapshot(cfg))
    for step in steps[:last + 1]:
        data = run_step(data, step, context)
    # this pass must not count as a tracked snapshot: the export starts its line trackers afresh
    context.pop("_line_trackers", None)


def _snapshots_every(cfg: dict) -> int:
    """Compute only every N-th snapshot: ``viewer.every`` when nothing but the page needs them.
    Blender gets every snapshot, and so does a step that follows the snapshots in order (its
    ``needs_every_snapshot(options)`` is true, e.g. tracked field lines)."""
    if blender_enabled(cfg) or not viewer_enabled(cfg):
        return 1
    every = cfg["export"]["viewer"]["every"]
    if every > 1:
        for step in cfg["calculation"]:
            op = get_plugin("op", step["op"])
            needs = getattr(op, "needs_every_snapshot", None)
            if needs and needs(_options(op, step, "op", [])):
                logger.info(f"Step {step['op']!r} follows the snapshots in order, so all of them are computed; "
                            f"the page shows 1 in {every}.")
                return 1
    return every


def run(config: Union[str, dict], **overrides) -> dict:
    """
    Run a pipeline (path to pipeline.json, or the same as a dict). Keyword overrides
    are merged on top, e.g. ``run("pipeline.json", snapshot={"frames": {"start": 10, "end": 12}})``.
    Returns the summary of the export (see snapshot_loop.export_sequence).
    """
    from .snapshot_loop import export_sequence, export_info, finish_manifest
    from .export.vdb import read_sequence_manifest
    ensure_handler()

    cfg = load_config(config, overrides)
    check(dict(cfg, _checked=True), raise_on_error=True)
    snap, out = cfg["snapshot"], output_dir(cfg)
    name = snap["name"]
    b_on, v_on = blender_enabled(cfg), viewer_enabled(cfg)

    if b_on and any(
        getattr(get_plugin("object", obj["type"]), "kind", obj["type"]) == "volume"
        for obj in cfg["export"]["objects"]
    ):
        try:
            import openvdb  # noqa: F401
        except ImportError:
            raise ImportError(
                "export.blender is enabled with a volume object, which requires openvdb "
                "(conda install -c conda-forge openvdb). For the web viewer only, configure "
                "\"viewer\" without \"blender\" (or set \"blender\": {\"enabled\": false}) under export in pipeline.json."
            ) from None

    context = {"output_dir": out, "name": name, "base_dir": cfg["_base"], "space": cfg["export"]["space"]}
    if cfg["export"]["resume"]:
        prev = read_sequence_manifest(out) or {}
        if prev.get("context", {}).get("auto_thresholds"):
            context["auto_thresholds"] = dict(prev["context"]["auto_thresholds"])
        # Prepare resume state for tracked field_lines objects from their last written HDF5 frame
        from .export.lines import frame_files, read_frame
        from .snapshot_loop import collect_snapshot_files, _build_snapshot_slots
        snap_files = collect_snapshot_files(snap["input"]["dir"], patterns=snap["input"]["pattern"])
        slots = _build_snapshot_slots(snap_files) if snap_files else {"slots": []}
        snap_map = {f_idx: path for f_idx, (_, path) in enumerate(slots["slots"]) if path}
        resume_lines = {}
        for i, obj in enumerate(cfg["export"]["objects"]):
            if obj.get("type") == "lines":
                oname = object_name(cfg, i, obj)
                h5s = frame_files(out, oname)
                if h5s:
                    last_f = max(h5s)
                    if last_f in snap_map:
                        made = [s.get("as", "field_lines") for s in cfg["calculation"] if s.get("op") == "field_lines"]
                        as_name = obj.get("lines") or (made[0] if made else "field_lines")
                        resume_lines[as_name] = dict(
                            frame_num=last_f, k=len(h5s),
                            frame_dict=read_frame(h5s[last_f]),
                            load_prev=functools.partial(_load, cfg, context, snap_map[last_f]),
                        )
        if resume_lines:
            context["_resume_lines"] = resume_lines
    run_once_steps(cfg, context)

    objects = []
    interpolate = snap["frames"]["interpolate"]
    for i, obj in enumerate(cfg["export"]["objects"]):
        plugin = get_plugin("object", obj["type"])
        objects.append({"name": object_name(cfg, i, obj), "type": obj["type"],
                        "kind": getattr(plugin, "kind", obj["type"])})
        if interpolate and not getattr(plugin, "interpolable", True):
            logger.info(f"Object {objects[-1]['name']!r} ({obj['type']}) can't be interpolated, "
                        f"so missing snapshots stay missing.")
            interpolate = False

    # the whole pipeline goes into sequence.json, with its paths relative to the output
    # folder (where sequence.json is), so the record holds no machine-specific paths
    public = copy.deepcopy({k: v for k, v in cfg.items() if not k.startswith("_")})
    rel = lambda p: p if p is None else os.path.relpath(p, out).replace(os.sep, "/")
    public["snapshot"]["input"]["dir"] = rel(public["snapshot"]["input"]["dir"])
    if isinstance(public["export"].get("blender"), dict):
        public["export"]["blender"]["dir"] = rel(public["export"]["blender"]["dir"])
    if isinstance(public["export"].get("viewer"), dict):
        public["export"]["viewer"]["dir"] = rel(public["export"]["viewer"]["dir"])
    public["plugins"] = [rel(p) for p in public["plugins"]]
    static = {"kind": "pipeline", "object_name": name, "objects": objects,
              "context": {k: v for k, v in context.items() if k not in ("output_dir", "base_dir", "space")},
              "export": export_info("astrocanvas.run", public)}
    result = export_sequence(
        snap["input"]["dir"], out,
        functools.partial(load_frame, cfg, context), functools.partial(write_frame, cfg, context),
        start_frame=snap["frames"]["start"], end_frame=snap["frames"]["end"],
        interpolate_missing=interpolate, max_interp_gap=snap["frames"]["max_gap"],
        patterns=snap["input"]["pattern"], manifest=static,
        workers=cfg["export"]["workers"], resume=cfg["export"]["resume"],
        volume_format="vdb" if b_on else "npz", every=_snapshots_every(cfg))

    if not result["exports"]:
        raise RuntimeError(
            f"No frames were written to {out} "
            f"(failed: {result['failed_frames']}, unfilled: {result['unfilled_frames']})."
        )

    # global value range of every written field, over all frames
    ranges: Dict[str, Dict[str, list]] = {}
    for rec in result["exports"]:
        for oname, f in (rec.get("facts") or {}).items():
            for field, (lo, hi) in (f.get("ranges") or {}).items():
                r = ranges.setdefault(oname, {}).setdefault(field, [lo, hi])
                r[0], r[1] = min(r[0], lo), max(r[1], hi)
    static["field_ranges"] = ranges
    # camera track over the whole run, from the per-frame core positions (AMR "levels" volumes);
    # its settings are automatic from the data, blender.json can override them
    from .snapshot_loop import build_manifest
    from .calculate.camera_path import camera_track, sequence_cores, snapshot_step
    m = build_manifest(out, result, static)
    track = camera_track(sequence_cores(m), snapshot_step(m))
    if track:
        static["camera_track"] = dict(
            _help="Where the camera looks per frame (target) and how far it has flown in from the whole view to the "
                  "core (progress 0..1). form_value: peak at which the core counts as formed; zoom_snapshots / "
                  "smooth_snapshots: length of the fly-in and of the path smoothing, in snapshots. All automatic "
                  "from the data (listed in auto); blender.json camera can override them.",
            **track)
    from .calculate.auto_camera import sequence_auto_camera
    auto = sequence_auto_camera(m)
    if auto:
        static["auto_camera"] = dict(
            _help="Automatic camera: where to look per frame (target) and half the height of the view (view), chosen from "
                  "the detail in the data. The web page and Blender use it unless blender.json camera sets views, far, near, "
                  "keyframes or a fly-in (or track: \"core\").", **auto)
    if len(ranges) == 1:
        only = next(iter(ranges.values()))
        if len(only) == 1:
            static["field"], static["field_range"] = next(iter(only.items()))
    # suggested emission bands of every volume object (automatic from the data, or as
    # emission_bands fixed them); blender.json overrides them key by key
    from .export.vdb import read_emission_bands
    bands = {}
    for o in objects:
        if o["kind"] == "volume":
            try:
                b = read_emission_bands(out, o["name"])
            except KeyError:           # no value distribution (e.g. glass band layers)
                continue
            bands[o["name"]] = {k: b[k] for k in ("levels", "width", "cmap", "cmap_range", "amplitude", "auto", "bands")}
    if bands:
        static["emission_bands"] = bands
    finish_manifest(out, result, static)
    if v_on:
        from .export.viewer import build as build_viewer
        blender_path = os.path.join(cfg["_base"], "blender.json")
        vcfg = cfg["export"]["viewer"]
        # when only every N-th snapshot was computed, the page takes all of those
        viewer_index = build_viewer(out, vcfg["dir"],
                                    look_path=blender_path if os.path.exists(blender_path) else None,
                                    res=vcfg["res"], every=1 if result["every"] > 1 else vcfg["every"])
        result["viewer_path"] = str(viewer_index)
    result.update({"object_name": name, "field_ranges": ranges})
    logger.info(f"Done: {len(result['exports'])} frame(s) in {out}"
                + (f"; interpolated {result['interpolated_frames']}" if result["interpolated_frames"] else "")
                + (f"; missing {result['unfilled_frames']}" if result["unfilled_frames"] else ""))
    return result


# Built-in plugins register themselves on import: loaders, calculation steps, export objects.
from .load import loaders  # noqa: E402,F401
from .calculate import steps  # noqa: E402,F401
from .export import objects  # noqa: E402,F401
