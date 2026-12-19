"""
Run a whole export from one settings file: ``pipeline.json``.

    astrocanvas run pipeline.json          # command line
    astrocanvas.run("pipeline.json")       # Python, same thing

A pipeline says what to compute; how it looks (colours, camera) lives in Blender or
view.json, so a look change never re-runs this. Every snapshot goes through the same
stages, and every stage is a plugin picked by name:

    input   which files           {"dir": "Data", "pattern": "*.athdf"}
    load    file -> data          loader plugin: "volume" (AMR grids) or "particles" (SPH)
    ops     data -> data          op plugins, in order: "phase_fields", or your own
    setup   once                  setup plugins on the first snapshot (after the ops)
    compute data -> named results ops run every frame after setup: your plugin's calculations
                                  ({name: array} per particle) and "deposit" onto named grids
    layers  data -> files         layer plugins, one entry per output object:
                                  "volume" (VDB), "surface" (mesh), "particles";
                                  several per frame, each naming the grid or fields it uses
    space   data -> world units   {"scale": s} | {"center": true} | {"fit": L}
    output  where and how         {"dir": "Output", "workers": 4, "resume": true}

A minimal pipeline:

    {"input":  {"dir": "Data", "pattern": "*.athdf"},
     "load":   {"type": "volume", "fields": ["density"], "layout": "levels"},
     "layers": [{"type": "volume", "log": true}]}

Everything not given has a default (``DEFAULTS`` below and each plugin's ``options``).
``check(config)`` lists every problem before anything runs.

Your own plugin is a Python file named in ``"plugins"``; it registers functions:

    from astrocanvas.backend import register

    @register("op", "my_temperature")
    def my_temperature(data, options, context):
        return {"T": ...}                # new particle field(s); "grid/field" for a grid field

Plugin kinds: "loader", "derived" (field getters built from the first snapshot),
"op", "setup" (run once on the first snapshot, results go into the context),
"layer" (a class with ``options``, ``prepare`` and ``write``).
Ops listed under "compute" run after setup, so they can use its results; a layer
names what it writes ({"type": "volume", "grid": "gas"}, {"type": "particles",
"where": "debris"}), so one frame can hold several objects.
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

KINDS = ("loader", "derived", "op", "setup", "layer")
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

DEFAULTS = {
    "name": None,                 # object name; default: the output folder's parent folder name
    "input": {"dir": "Data", "pattern": None},
    "frames": {"start": None, "end": None, "interpolate": True, "max_gap": 3},
    "load": {"type": "volume"},
    "ops": [],
    "setup": [],
    "compute": [],
    "layers": [],
    "space": {},
    "output": {"dir": "Output", "workers": 1, "resume": False},
    "plugins": [],
}
_SECTIONS_DICT = ("input", "frames", "load", "space", "output")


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
    cfg["input"]["dir"] = absolute(cfg["input"]["dir"])
    cfg["output"]["dir"] = absolute(cfg["output"]["dir"])
    cfg["plugins"] = [_plugin_path(p, absolute) for p in cfg["plugins"]]
    cfg["_base"] = base
    if cfg["name"] is None:
        cfg["name"] = os.path.basename(os.path.dirname(cfg["output"]["dir"].rstrip(os.sep))) or "Object"
    _ensure_plugins(cfg)
    return cfg


PLUGIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugin")


def _plugin_path(p: str, absolute) -> str:
    """A plugin file path (relative to pipeline.json), or the bare name of a file in Backend/plugin/."""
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


def _layer_name(cfg: dict, i: int, layer: dict) -> str:
    if layer.get("name"):
        return layer["name"]
    return cfg["name"] if len(cfg["layers"]) == 1 else f"{cfg['name']}_{layer.get('type')}{i}"


def _options(plugin, given: dict, where: str, problems: List[str]) -> dict:
    """Plugin defaults + given options; unknown keys are reported."""
    defaults = getattr(plugin, "options", {}) or {}
    given = {k: v for k, v in given.items() if not str(k).startswith("_")}   # "_comment" etc.
    unknown = set(given) - set(defaults) - {"type", "name", "op"}
    if unknown:
        problems.append(f"{where}: unknown option(s) {sorted(unknown)}; known: {sorted(defaults)}")
    out = copy.deepcopy(defaults)
    out.update({k: v for k, v in given.items() if k not in ("type", "name", "op")})
    return out


def check(config: Union[str, dict], raise_on_error: bool = False) -> List[str]:
    """
    Every problem in a pipeline, as plain sentences (empty list = fine to run).
    Checks section names, plugin names, plugin options, frame numbers, the space rule,
    layer names and whether the input folder has snapshots.
    """
    problems: List[str] = []
    try:
        cfg = config if isinstance(config, dict) and "_checked" in config else load_config(config)
    except Exception as e:     # unreadable json, missing plugin file
        problems.append(f"Could not read the pipeline: {e}")
        cfg = None
    if cfg is not None:
        unknown = {k for k in cfg if not k.startswith("_")} - set(DEFAULTS)
        if unknown:
            problems.append(f"Unknown section(s) {sorted(unknown)}; known: {sorted(DEFAULTS)}")
        for sec in _SECTIONS_DICT:
            if not isinstance(cfg[sec], dict):
                problems.append(f"\"{sec}\" must be an object {{...}}.")
        for k in {k for k in cfg["frames"] if not k.startswith("_")} - set(DEFAULTS["frames"]):
            problems.append(f"frames: unknown option {k!r}; known: {sorted(DEFAULTS['frames'])}")
        for k in ("start", "end"):
            v = cfg["frames"].get(k)
            if v is not None and (not isinstance(v, int) or v < 0):
                problems.append(f"frames.{k} must be a frame number >= 0 or null, not {v!r}.")
        for k in {k for k in cfg["output"] if not k.startswith("_")} - set(DEFAULTS["output"]):
            problems.append(f"output: unknown option {k!r}; known: {sorted(DEFAULTS['output'])}")
        if not isinstance(cfg["output"].get("workers", 1), int) or cfg["output"].get("workers", 1) < 1:
            problems.append("output.workers must be a whole number >= 1.")
        bad_space = {k for k in cfg["space"] if not k.startswith("_")} - {"scale", "center", "fit"}
        if bad_space:
            problems.append(f"space: unknown option(s) {sorted(bad_space)}; use scale, center, fit.")
        if cfg["space"].get("fit") is not None and "scale" in cfg["space"]:
            problems.append("space: give fit or scale, not both.")

        try:
            loader = get_plugin("loader", cfg["load"].get("type"))
            _options(loader, cfg["load"], "load", problems)
            for d in cfg["load"].get("derived", []) or []:
                try:
                    _options(get_plugin("derived", d.get("type")), d, f"load.derived {d.get('type')}", problems)
                except KeyError as e:
                    problems.append(str(e.args[0]))
        except KeyError as e:
            problems.append(str(e.args[0]))
        for section, kind, key in (("ops", "op", "op"), ("setup", "setup", "type"), ("compute", "op", "op")):
            for i, entry in enumerate(cfg[section]):
                try:
                    _options(get_plugin(kind, entry.get(key)), entry, f"{section}[{i}] {entry.get(key)}", problems)
                except KeyError as e:
                    problems.append(str(e.args[0]))
        if not cfg["layers"]:
            problems.append("\"layers\" is empty: say what to write, e.g. [{\"type\": \"volume\"}].")
        names = set()
        for i, layer in enumerate(cfg["layers"]):
            try:
                plugin = get_plugin("layer", layer.get("type"))
            except KeyError as e:
                problems.append(str(e.args[0]))
                continue
            name = _layer_name(cfg, i, layer)
            if name in names:
                problems.append(f"layers: two layers are named {name!r}; give each a \"name\".")
            names.add(name)
            opts = _options(plugin, layer, f"layers[{i}] {layer.get('type')} {name!r}", problems)
            validate = getattr(plugin, "validate", None)
            if validate:
                problems += [f"layers[{i}] {name!r}: {p}" for p in validate(opts, cfg)]
        if cfg["input"]["dir"] and not os.path.isdir(cfg["input"]["dir"]):
            problems.append(f"input.dir {cfg['input']['dir']} does not exist.")
    if problems and raise_on_error:
        raise ValueError("The pipeline has problems:\n  - " + "\n  - ".join(problems))
    return problems


# ==================================================================
# One frame: load (+ ops + prepare each layer), then write each layer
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


def run_ops(data, entries: list, context: dict):
    """Run op entries in order. An op returns the data, or a dict of new fields (add_results)."""
    for entry in entries:
        op = get_plugin("op", entry["op"])
        out = op(data, _options(op, entry, "op", []), context)
        data = add_results(data, out) if isinstance(out, dict) else out
    return data


class Frame(dict):
    """{layer name: prepared data} for one snapshot, with its time."""
    time = None


_derived_cache: Dict[str, dict] = {}


def _derived_getters(cfg: dict, ds) -> dict:
    """Field getters from the "derived" plugins, built once per process from the first snapshot."""
    key = json.dumps(cfg["load"].get("derived", []), sort_keys=True, default=str)
    if key not in _derived_cache:
        getters = {}
        for d in cfg["load"].get("derived", []) or []:
            plugin = get_plugin("derived", d["type"])
            getters.update(plugin(ds, _options(plugin, d, "derived", [])))
        _derived_cache[key] = getters
    return _derived_cache[key]


def load_frame(cfg: dict, context: dict, path: str) -> Frame:
    """Load one snapshot, run the ops, and let every layer prepare its data."""
    _ensure_plugins(cfg)
    loader = get_plugin("loader", cfg["load"]["type"])
    data = loader(path, _options(loader, cfg["load"], "load", []), cfg, context)
    data = run_ops(data, cfg["ops"] + cfg["compute"], context)
    frame = Frame()
    frame.time = getattr(data, "time", None)
    for i, layer in enumerate(cfg["layers"]):
        plugin = get_plugin("layer", layer["type"])
        opts = _options(plugin, layer, "layer", [])
        frame[_layer_name(cfg, i, layer)] = plugin().prepare(data, opts, cfg, context)
    return frame


def write_frame(cfg: dict, context: dict, frame: Frame, frame_num: int, interpolated: bool) -> dict:
    """Write every layer of one frame; returns the frame's record for sequence.json."""
    _ensure_plugins(cfg)
    files, facts = [], {}
    for i, layer in enumerate(cfg["layers"]):
        plugin = get_plugin("layer", layer["type"])
        name = _layer_name(cfg, i, layer)
        opts = _options(plugin, layer, "layer", [])
        out = plugin().write(frame[name], name, frame_num, opts, cfg, context) or {}
        files += [f for f in out.get("files", []) if f not in files]   # layers may share a file
        if out.get("facts"):
            facts[name] = out["facts"]
    logger.info(f"Frame {frame_num}: wrote {len(files)} file(s)" + (" (interpolated)" if interpolated else ""))
    return {"files": files, "facts": facts}


# ==================================================================
# run
# ==================================================================

def _first_snapshot(cfg):
    from .snapshot_loop import collect_snapshot_files
    files = collect_snapshot_files(cfg["input"]["dir"], patterns=cfg["input"]["pattern"])
    if not files:
        raise FileNotFoundError(f"No snapshots in {cfg['input']['dir']} (pattern {cfg['input']['pattern']}).")
    start = cfg["frames"]["start"] or 0
    return files[min(start, len(files) - 1)]


def run(config: Union[str, dict], **overrides) -> dict:
    """
    Run a pipeline (path to pipeline.json, or the same as a dict). Keyword overrides
    are merged on top, e.g. ``run("pipeline.json", frames={"start": 10, "end": 12})``.
    Returns the summary of the export (see snapshot_loop.export_sequence).
    """
    from .snapshot_loop import export_sequence, export_info, finish_manifest
    ensure_handler()

    cfg = load_config(config, overrides)
    check(dict(cfg, _checked=True), raise_on_error=True)
    out = cfg["output"]["dir"]

    # setup plugins run once, on the first snapshot (after the ops); their results are shared
    context = {"output_dir": out, "name": cfg["name"], "base_dir": cfg["_base"]}
    if cfg["setup"]:
        loader = get_plugin("loader", cfg["load"]["type"])
        data = loader(_first_snapshot(cfg), _options(loader, cfg["load"], "load", []), cfg, context)
        data = run_ops(data, cfg["ops"], context)
        for entry in cfg["setup"]:
            plugin = get_plugin("setup", entry["type"])
            context.update(plugin(data, _options(plugin, entry, "setup", []), cfg) or {})
        del data

    layers = []
    interpolate = cfg["frames"]["interpolate"]
    for i, layer in enumerate(cfg["layers"]):
        plugin = get_plugin("layer", layer["type"])
        layers.append({"name": _layer_name(cfg, i, layer), "type": layer["type"],
                       "kind": getattr(plugin, "kind", layer["type"])})
        if interpolate and not getattr(plugin, "interpolable", True):
            logger.info(f"Layer {layers[-1]['name']!r} ({layer['type']}) can't be interpolated, "
                        f"so missing snapshots stay missing.")
            interpolate = False

    # the whole pipeline goes into sequence.json, with its paths relative to the output
    # folder (where sequence.json is), so the record holds no machine-specific paths
    public = copy.deepcopy({k: v for k, v in cfg.items() if not k.startswith("_")})
    rel = lambda p: p if p is None else os.path.relpath(p, out).replace(os.sep, "/")
    public["input"]["dir"] = rel(public["input"]["dir"])
    public["output"]["dir"] = "."
    public["plugins"] = [rel(p) for p in public["plugins"]]
    static = {"kind": "pipeline", "object_name": cfg["name"], "layers": layers,
              "context": {k: v for k, v in context.items() if k not in ("output_dir", "base_dir")},
              "export": export_info("astrocanvas.run", public)}
    result = export_sequence(
        cfg["input"]["dir"], out,
        functools.partial(load_frame, cfg, context), functools.partial(write_frame, cfg, context),
        start_frame=cfg["frames"]["start"], end_frame=cfg["frames"]["end"],
        interpolate_missing=interpolate, max_interp_gap=cfg["frames"]["max_gap"],
        patterns=cfg["input"]["pattern"], manifest=static,
        workers=cfg["output"]["workers"], resume=cfg["output"]["resume"])

    # global value range of every written field, over all frames
    ranges: Dict[str, Dict[str, list]] = {}
    for rec in result["exports"]:
        for lname, f in (rec.get("facts") or {}).items():
            for field, (lo, hi) in (f.get("ranges") or {}).items():
                r = ranges.setdefault(lname, {}).setdefault(field, [lo, hi])
                r[0], r[1] = min(r[0], lo), max(r[1], hi)
    static["field_ranges"] = ranges
    if len(ranges) == 1:
        only = next(iter(ranges.values()))
        if len(only) == 1:
            static["field"], static["field_range"] = next(iter(only.items()))
    finish_manifest(out, result, static)
    result.update({"object_name": cfg["name"], "field_ranges": ranges})
    logger.info(f"Done: {len(result['exports'])} frame(s) in {out}"
                + (f"; interpolated {result['interpolated_frames']}" if result["interpolated_frames"] else "")
                + (f"; missing {result['unfilled_frames']}" if result["unfilled_frames"] else ""))
    return result


# Built-in plugins register themselves on import.
from . import steps  # noqa: E402,F401
