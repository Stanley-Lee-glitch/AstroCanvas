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
                                   (<output>: blender.dir, or <viewer.dir>_work without blender,
                                   deleted once the page is built)

A minimal pipeline:

    {"snapshot": {"input": {"dir": "Data", "pattern": "*.athdf"}},
     "loading":  {"type": "volume", "fields": ["density"], "layout": "levels"},
     "export":   {"blender": {"dir": "Output"}, "objects": [{"type": "volume", "log": true}]}}

Everything not given has a default (``DEFAULTS`` in settings.py and each plugin's ``options``).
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
import glob
import logging
import os
import shutil
from typing import Dict, Union

import numpy as np

# importing the loaders, calculation steps and export objects registers the built-in ones
from .calculate import steps as _steps  # noqa: F401
from .calculate.auto_camera import sequence_auto_camera
from .calculate.camera_path import camera_track, sequence_cores, snapshot_step
from .export import objects as _objects  # noqa: F401
from .export.bands import read_emission_bands
from .export.lines import frame_files, read_frame
from .export.manifest import build_manifest, export_info, finish_manifest, read_sequence_manifest
from .load import loaders as _loaders  # noqa: F401
from .registry import ensure_handler, get_plugin
from .settings import (_ensure_plugins, _options, blender_enabled, check, load_config, object_name, output_dir,
                       step_options, viewer_enabled)
from .snapshot_loop import _build_snapshot_slots, collect_snapshot_files, export_sequence

logger = logging.getLogger("astrocanvas")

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
    out = op(data, step_options(op, step), context)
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


def _load(cfg: dict, context: dict, path: str):
    loader = get_plugin("loader", cfg["loading"]["type"])
    data = loader(path, _options(loader, cfg["loading"], "loading", []), cfg, context)
    data.snapshot = path
    return data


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
    """The first snapshot of the data, also when the run starts later: a run in parts (--start, --end) must
    give the same boxes and levels as a run in one go."""
    inp = cfg["snapshot"]["input"]
    return collect_snapshot_files(inp["dir"], patterns=inp["pattern"])[0]


def _needs_auto_threshold(step: dict, context: dict) -> bool:
    op = step.get("op")
    if op == "isosurface":
        o = step_options(op, step)
        t = o["settings"]["threshold"]
        if t is not None and t != "auto" and not (isinstance(t, str) and len(t) > 1 and t[0] in ("p", "P")):
            return False
        pct = float(t[1:]) if isinstance(t, str) and t != "auto" else float(o["settings"]["percentile"])
        key = f"{o['output']['surface']}:{o['input']['grid'] or ''}:{o['input']['field']}:p{pct:g}"
        return key not in (context.get("auto_thresholds") or {})
    if op == "bands":
        o = step_options(op, step)
        grid = o["output"]["grid"] or o["input"]["grid"]
        if grid in (context.get("auto_bands") or {}):
            return False
        return any(
            b.get("level") in (None, "auto")
            or (isinstance(b.get("level"), str) and len(b["level"]) > 1 and b["level"][0] in ("p", "P"))
            or b.get("width") in (None, "auto")
            for b in (o["settings"]["bands"] or [])
            if isinstance(b, dict)
        )
    return False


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
            if needs and needs(step_options(op, step)):
                logger.info(f"Step {step['op']!r} follows the snapshots in order, so all of them are computed; "
                            f"the page shows 1 in {every}.")
                return 1
    return every


def run(config: Union[str, dict], **overrides) -> dict:
    """
    Run a pipeline (path to pipeline.json, or the same as a dict). Keyword overrides
    are merged on top, e.g. ``run("pipeline.json", snapshot={"frames": {"start": 10, "end": 12}})``.
    Returns the summary of the export (see snapshot_loop.export_sequence).

    A run without Blender files deletes its work folder once the page is built. When the run
    stops or a snapshot fails, the folder stays, so that "resume" can continue.
    """
    ensure_handler()

    cfg = load_config(config, overrides)
    check(dict(cfg, _checked=True), raise_on_error=True, check_env=False)
    if blender_enabled(cfg):
        return _run(cfg)

    work = output_dir(cfg)
    ours = _is_work_folder(work)
    try:
        result = _run(cfg)
    except BaseException:                  # also Ctrl+C
        if os.path.isdir(work):
            logger.error(f"The run stopped. Its work files are kept in {work}: run again with --resume to continue.")
        raise
    if result["failed_frames"]:
        logger.warning(f"Snapshots failed, so the work files are kept in {work}: run again with --resume to try only those.")
    elif ours:
        shutil.rmtree(work)
    else:
        logger.warning(f"{work} already held other files, so it is not deleted.")
    return result


def _is_work_folder(path: str) -> bool:
    """True when nothing but a run without Blender files uses this folder: it is new, empty, or left by
    such a run that stopped. Only then may it be deleted."""
    names = os.listdir(path) if os.path.isdir(path) else []
    return not names or ("sequence.json" in names and not glob.glob(os.path.join(glob.escape(path), "*", "*.vdb")))


def _run(cfg: dict) -> dict:
    """The run itself, for a loaded and checked pipeline."""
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

    context = {"output_dir": out, "name": name, "base_dir": cfg["_base"], "space": cfg["export"]["space"],
               "loading": cfg["loading"],
               "snapshots": collect_snapshot_files(snap["input"]["dir"], patterns=snap["input"]["pattern"])}
    if cfg["export"]["resume"]:
        prev = read_sequence_manifest(out) or {}
        if prev.get("context", {}).get("auto_thresholds"):
            context["auto_thresholds"] = dict(prev["context"]["auto_thresholds"])
        # Prepare resume state for tracked field_lines objects from their last written HDF5 frame
        snap_files = collect_snapshot_files(snap["input"]["dir"], patterns=snap["input"]["pattern"])
        slots = _build_snapshot_slots(snap_files)
        snap_map = {f_idx: path for f_idx, (_, path) in enumerate(slots["slots"]) if path}
        resume_lines = {}
        for i, obj in enumerate(cfg["export"]["objects"]):
            if obj.get("type") == "lines":
                oname = object_name(cfg, i, obj)
                h5s = frame_files(out, oname)
                if h5s:
                    last_f = max(h5s)
                    if last_f in snap_map:
                        made = [step_options("field_lines", s)["output"]["lines"]
                                for s in cfg["calculation"] if s.get("op") == "field_lines"]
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
              "context": {k: v for k, v in context.items() if k not in ("output_dir", "base_dir", "space", "loading", "snapshots")},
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
    m = build_manifest(out, result, static)
    track = camera_track(sequence_cores(m), snapshot_step(m))
    if track:
        static["camera_track"] = dict(
            _help="Where the camera looks per frame (target) and how far it has flown in from the whole view to the "
                  "core (progress 0..1). form_value: peak at which the core counts as formed; zoom_snapshots / "
                  "smooth_snapshots: length of the fly-in and of the path smoothing, in snapshots. All automatic "
                  "from the data (listed in auto); blender.json camera can override them.",
            **track)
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
        from ..viewer.build import build as build_viewer
        blender_path = os.path.join(cfg["_base"], "blender.json")
        vcfg = cfg["export"]["viewer"]
        # when only every N-th snapshot was computed, the page takes all of those
        viewer_index = build_viewer(out, vcfg["dir"],
                                    look_path=blender_path if os.path.exists(blender_path) else None,
                                    res=vcfg["res"], every=1 if result["every"] > 1 else vcfg["every"])
        result["viewer_path"] = str(viewer_index)
    result.update({"object_name": name, "field_ranges": ranges})
    logger.info(f"Done: {len(result['exports'])} frame(s) in {out if b_on else result['viewer_path']}"
                + (f"; interpolated {result['interpolated_frames']}" if result["interpolated_frames"] else "")
                + (f"; missing {result['unfilled_frames']}" if result["unfilled_frames"] else ""))
    return result


