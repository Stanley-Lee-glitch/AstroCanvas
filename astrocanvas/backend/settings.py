"""
pipeline.json -> complete settings: the defaults, reading the file, and ``check`` (every problem
before anything runs). backend/pipeline.py describes the sections of the file and runs them.
"""

import copy
import importlib.util
import json
import os
from typing import List, Optional, Union

from .registry import available, get_plugin


class ConfigError(ValueError):
    """A settings mistake that fails every snapshot the same way: stop the run instead of
    marking each frame as failed."""


BLENDER_DEFAULTS = {"enabled": True, "dir": "Output"}
VIEWER_DEFAULTS = {"enabled": True, "dir": "Viewer", "res": None, "every": 1}
DEFAULTS = {
    "plugins": [],
    "snapshot": {
        "name": None,             # default: the folder that holds pipeline.json's output folder
        "input": {"dir": "Data", "pattern": None},
        "frames": {"start": None, "end": None, "interpolate": True, "max_gap": 3},
    },
    "loading": {},                # "type" must be given: it picks the loader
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
    if not blender_enabled(cfg):          # a viewer-only run leaves out what only Blender draws
        for section, key in ((cfg, "calculation"), (exp, "objects")):
            section[key] = [e for e in section[key] or [] if not (isinstance(e, dict) and e.get("only") == "blender")]
    _ensure_plugins(cfg)
    return cfg


PLUGIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugin")


def _plugin_path(p: str, absolute) -> str:
    """A plugin file path (relative to pipeline.json), or the bare name of a file in backend/plugin/."""
    bundled = os.path.join(PLUGIN_DIR, p if p.endswith(".py") else p + ".py")
    if os.sep not in p and "/" not in p and not os.path.exists(absolute(p)) and os.path.exists(bundled):
        return bundled
    return absolute(p)


def load_plugin_file(path: str) -> None:
    """Import a plugin file (it registers its functions when imported)."""
    name = "astrocanvas_plugin_" + os.path.splitext(os.path.basename(path))[0]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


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
    export is left alone. The pipeline deletes that folder once the page is built."""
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


STEP_KEYS = ("type", "name", "op", "once", "only")
STEP_GROUPS = ("input", "settings", "output")
STEP_META_KEYS = ("op", "once", "only")
_OLD_AS_NAME = {
    "flow_coordinates": "prefix",
    "smoothing_length": "field",
    "deposit": "field",
    "filter_particles": "particles",
    "bands": "grid",
    "isosurface": "surface",
    "field_lines": "lines",
}


def step_options(op, step: dict, where: str = "", problems: Optional[List[str]] = None) -> dict:
    """Complete options of a calculation step: defaults per group (input, settings, output)
    plus the keys given in ``step``. When ``problems`` is given, reports misplaced or unknown keys."""
    if isinstance(op, str):
        op = get_plugin("op", op)
    raw_defaults = getattr(op, "options", None) or {}
    op_name = step.get("op")
    # a key that is in "input" and in "output" (deposit "field", bands "grid"): the old flat key was the input
    key_to_group = {k: g for g in reversed(STEP_GROUPS) for k in (raw_defaults.get(g) or {})}
    if problems is not None:
        for k in sorted(step):
            if str(k).startswith("_") or k in STEP_META_KEYS or k in STEP_GROUPS:
                continue
            if k in key_to_group:
                problems.append(f"{where}: \"{k}\" belongs in \"{key_to_group[k]}\".")
            elif k == "as" and op_name in _OLD_AS_NAME:
                problems.append(f"{where}: \"as\" is now \"{_OLD_AS_NAME[op_name]}\" in \"output\".")
            else:
                problems.append(f"{where}: unknown option(s) {[k]}; known: {sorted({*STEP_META_KEYS, *STEP_GROUPS})}")
    out = {}
    for g in STEP_GROUPS:
        defaults_g = copy.deepcopy(raw_defaults.get(g) or {})
        if g in step:
            given_g = step[g]
            if not isinstance(given_g, dict):
                if problems is not None:
                    problems.append(f"{where}: \"{g}\" must be an object {{...}}.")
            else:
                for k, v in given_g.items():
                    if str(k).startswith("_"):
                        continue
                    if k in defaults_g:
                        defaults_g[k] = copy.deepcopy(v)
                    elif problems is not None:
                        if k in key_to_group:
                            problems.append(f"{where}: \"{k}\" is in \"{g}\", but belongs in \"{key_to_group[k]}\".")
                        elif k == "as" and op_name in _OLD_AS_NAME:
                            problems.append(f"{where}: \"as\" is now \"{_OLD_AS_NAME[op_name]}\" in \"output\".")
                        else:
                            problems.append(f"{where}: unknown option(s) {[k]} in \"{g}\"; known: {sorted(defaults_g)}")
        out[g] = defaults_g
    return out


def _options(plugin, given: dict, where: str, problems: List[str], keys=("type",)) -> dict:
    """Plugin defaults + given options; unknown keys are reported with every key that can be
    given there: the plugin's options and ``keys``, the ones that go next to them."""
    defaults = getattr(plugin, "options", {}) or {}
    given = {k: v for k, v in given.items() if not str(k).startswith("_")}   # "_comment" etc.
    unknown = set(given) - set(defaults) - set(STEP_KEYS)
    if unknown:
        problems.append(f"{where}: unknown option(s) {sorted(unknown)}; known: {sorted({*keys, *defaults})}")
    out = copy.deepcopy(defaults)
    out.update({k: v for k, v in given.items() if k not in STEP_KEYS})
    return out


def _unknown_keys(node: dict, known, where: str, problems: List[str]) -> None:
    bad = {k for k in node if not str(k).startswith("_")} - set(known)
    if bad:
        problems.append(f"{where}: unknown option(s) {sorted(bad)}; known: {sorted(known)}")


def _loading_type_missing() -> str:
    """The loaders to choose from, each with its options."""
    lines = [f"\n      {name!r}: {sorted(getattr(get_plugin('loader', name), 'options', None) or {})}"
             for name in available("loader")]
    return "loading: \"type\" is missing. Choose a loader (listed with its options):" + "".join(lines)


GRID_RULE = ("particles reach a grid only through a \"deposit\" step under calculation; "
             "give this the \"grid\" that step makes.")


CORE_PACKAGES = ("yt", "h5py", "scipy", "numpy")


def _has_package(name: str) -> bool:
    """Return True if *name* is importable without importing it."""
    try:
        return importlib.util.find_spec(name) is not None
    except ValueError:
        return False


def check_environment(cfg: dict) -> List[str]:
    """Check that Python packages required by *cfg* are installed."""
    problems: List[str] = []
    missing_core = [pkg for pkg in CORE_PACKAGES if not _has_package(pkg)]
    if missing_core:
        problems.append(
            f"environment: missing required Python package(s): {', '.join(missing_core)}."
        )

    exp = cfg.get("export") or {}
    if blender_enabled(cfg):
        needs_vdb = False
        for obj in exp.get("objects") or []:
            if not isinstance(obj, dict):
                continue
            t = obj.get("type")
            if t == "volume":
                needs_vdb = True
                break
            try:
                if getattr(get_plugin("object", t), "kind", t) == "volume":
                    needs_vdb = True
                    break
            except KeyError:
                pass
        if needs_vdb and not _has_package("openvdb"):
            problems.append(
                "environment: export.blender is enabled with a volume object, which requires openvdb "
                "(conda install -c conda-forge openvdb). For the web viewer only, configure "
                "\"viewer\" without \"blender\" (or set \"blender\": {\"enabled\": false}) under export in pipeline.json."
            )

    ops = {step.get("op") for step in cfg.get("calculation") or [] if isinstance(step, dict)}
    if "deposit" in ops and not _has_package("numba"):
        problems.append("environment: calculation includes a \"deposit\" step (SPH deposition), which requires numba.")
    if "isosurface" in ops and not _has_package("skimage"):
        problems.append("environment: calculation includes an \"isosurface\" step, which requires scikit-image.")
    if viewer_enabled(cfg) and not _has_package("PIL"):
        problems.append("environment: export.viewer is enabled, which requires pillow.")

    return problems


def _grid_missing(cfg: dict, opts: dict) -> bool:
    """A step or object that works on a grid, with no "grid", on particle data."""
    if cfg["loading"].get("type") != "particles":
        return False
    if "input" in opts and isinstance(opts["input"], dict):
        return "grid" in opts["input"] and not opts["input"]["grid"]
    return "grid" in opts and not opts["grid"]


def check(config: Union[str, dict], raise_on_error: bool = False, check_env: bool = True) -> List[str]:
    """
    Every problem in a pipeline, as plain sentences (empty list = fine to run).
    Checks section names, plugin names, plugin options, frame numbers, the space rule,
    object names, whether the input folder has snapshots, and required Python packages.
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
            if cfg["loading"].get("type") is None:
                problems.append(_loading_type_missing())
            else:
                loader = get_plugin("loader", cfg["loading"]["type"])
                opts = _options(loader, cfg["loading"], "loading", problems)
                if getattr(loader, "validate", None):
                    problems += [f"loading: {p}" for p in loader.validate(opts, cfg)]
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
                opts = step_options(op, step, f"calculation[{i}] {step.get('op')}", problems)
                if getattr(op, "validate", None):
                    problems += [f"calculation[{i}] {step.get('op')}: {p}" for p in op.validate(opts, cfg)]
                if _grid_missing(cfg, opts):
                    problems.append(f"calculation[{i}] {step.get('op')}: {GRID_RULE}")
            except KeyError as e:
                problems.append(str(e.args[0]))
            if step.get("only") not in (None, "blender"):
                problems.append(f"calculation[{i}] {step.get('op')}: \"only\" can be \"blender\", not {step['only']!r}.")
            if not isinstance(step.get("once", False), bool):
                problems.append(f"calculation[{i}] {step.get('op')}: \"once\" must be true or false.")
        if not exp["objects"]:
            problems.append("\"export.objects\" is empty: say what to write, e.g. [{\"type\": \"volume\"}].")
        elif v_on and not any(o.get("type") in ("volume", "surface", "particles") for o in exp["objects"]):
            problems.append("export.viewer is enabled, but the web viewer needs a \"volume\", \"surface\" or \"particles\" "
                            "object in export.objects.")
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
            opts = _options(plugin, obj, f"export.objects[{i}] {obj.get('type')} {name!r}", problems,
                            keys=("type", "name"))
            validate = getattr(plugin, "validate", None)
            if validate:
                problems += [f"export.objects[{i}] {name!r}: {p}" for p in validate(opts, cfg)]
            if _grid_missing(cfg, opts):
                problems.append(f"export.objects[{i}] {name!r}: {GRID_RULE}")
        if snap["input"]["dir"] and not os.path.isdir(snap["input"]["dir"]):
            problems.append(f"snapshot.input.dir {snap['input']['dir']} does not exist.")
        if check_env:
            problems.extend(check_environment(cfg))
    if problems and raise_on_error:
        raise ValueError("The pipeline has problems:\n  - " + "\n  - ".join(problems))
    return problems
