"""
Backend/workflow.py

The snapshot loop behind astrocanvas.run (pipeline.py), usable on its own too:

  - collect_snapshot_files(input_dir, ...)  -> discover + naturally sort snapshot files
  - resolve_slot(input_dir, ...)            -> build a gap-aware slot list from those files
  - interpolate_frame(good_data, field, ...) -> fill short gaps in a slot list by interpolation,
                                                 writing each filled frame via a caller-supplied write_fn
  - export_sequence(input_dir, output_dir, load_fn, write_fn, ...)
                                            -> the one snapshot loop: slots, missing or failed
                                               snapshots, interpolation, and the summary dict

A pipeline only says how to load one snapshot (load_fn) and how to write one frame
(write_fn). The loop, gap handling, interpolation, worker processes, resuming and
sequence.json live here. Only the snapshots next to a gap are kept in memory, so
long runs do not fill the RAM.
"""

import os
import re
import copy
import logging
import numpy as np
from collections import Counter
from dataclasses import replace as dataclass_replace
from typing import List, Dict, Optional, Union, Tuple, Callable

from .vdb_io import MANIFEST_VERSION, write_sequence_manifest, read_sequence_manifest
import datetime
import subprocess

logger = logging.getLogger("astrocanvas")


# ==================================================================
# 1. collect_snapshot_files
# ==================================================================

def _snapshot_sort_key(name: str):
    """Sort snapshot files naturally by their trailing integer, if present."""
    stem = os.path.splitext(os.path.basename(name))[0]
    match = re.search(r"(\d+)$", stem)
    if match:
        return (0, int(match.group(1)), name.lower())
    return (1, name.lower())


def collect_snapshot_files(
    input_dir: str,
    patterns: Optional[Union[str, List[str]]] = None,
    suffixes: Optional[Union[str, List[str]]] = None,
) -> List[str]:
    """
    Collect and sort snapshot files from a directory.

    Users may provide either glob patterns (e.g. "*.hdf5") or suffixes
    (e.g. [".hdf5", ".h5"]). If neither is given, the default supported set is
    used: .athdf, .hdf5, .h5.

    Returns a list of discovered snapshot file paths, sorted by their
    trailing integer (if present) or by filename otherwise.
    """
    if not os.path.isdir(input_dir):
        raise FileNotFoundError(f"Snapshot directory does not exist: {input_dir}")

    if patterns is None and suffixes is None:
        patterns = ["*.athdf", "*.hdf5", "*.h5"]

    if isinstance(patterns, str):
        patterns = [patterns]
    if isinstance(suffixes, str):
        suffixes = [suffixes]

    discovered = []
    seen = set()

    def add_match(path: str):
        if os.path.isfile(path) and path not in seen:
            discovered.append(path)
            seen.add(path)

    if patterns:
        import fnmatch
        for pattern in patterns:
            if pattern == "*":
                for name in sorted(os.listdir(input_dir)):
                    full_path = os.path.join(input_dir, name)
                    if os.path.isfile(full_path):
                        add_match(full_path)
            else:
                for name in sorted(os.listdir(input_dir)):
                    if fnmatch.fnmatch(name, pattern):
                        add_match(os.path.join(input_dir, name))

    if suffixes:
        normalized = []
        for suffix in suffixes:
            if suffix is None:
                continue
            suffix = str(suffix)
            if not suffix.startswith("."):
                suffix = "." + suffix
            normalized.append(suffix)

        for name in os.listdir(input_dir):
            full_path = os.path.join(input_dir, name)
            if not os.path.isfile(full_path):
                continue
            if any(name.endswith(suffix) for suffix in normalized):
                add_match(full_path)

    if not discovered:
        return []

    discovered = sorted(discovered, key=lambda path: _snapshot_sort_key(os.path.basename(path)))

    logger.info(f"Discovered {len(discovered)} snapshot files in '{input_dir}':")
    logger.info(f"  from {discovered[0]} to {discovered[-1]}")

    return discovered


# ==================================================================
# 2. resolve_slot
# ==================================================================

def _build_snapshot_slots(snapshot_files: List[str]) -> Dict[str, object]:
    """
    Map discovered snapshot files onto their true position in the numbered
    sequence, so a file that's simply missing from disk (e.g. snapshot 123
    was never written) shows up as a gap -- not just a failed yt.load.
    """
    numbered = []
    for path in snapshot_files:
        stem = os.path.splitext(os.path.basename(path))[0]
        match = re.search(r"(\d+)$", stem)
        num = int(match.group(1)) if match else None

        if num is None:
            return {"slots": [(i, p) for i, p in enumerate(snapshot_files)],
                    "step": None, "irregular_gaps": [], "numbered": False}
        numbered.append((num, path))

    numbered.sort(key=lambda x: x[0])
    numbers = [n for n, _ in numbered]

    diffs = [b - a for a, b in zip(numbers, numbers[1:]) if b > a]
    step = Counter(diffs).most_common(1)[0][0] if diffs else 1

    slots = []
    irregular_gaps = []

    for i, (num, path) in enumerate(numbered):
        slots.append((num, path))
        if i + 1 < len(numbered):
            next_num = numbered[i + 1][0]
            gap = next_num - num
            if gap > step:
                if gap % step == 0:
                    missing_count = gap // step - 1
                    for k in range(1, missing_count + 1):
                        slots.append((num + k * step, None))
                else:
                    irregular_gaps.append((num, next_num))
                    logger.warning(f"  Gap between snapshots {num} and {next_num} (diff={gap}) "
                          f"isn't a multiple of the inferred step ({step}) -- number of missing "
                          f"snapshots is ambiguous, not auto-filling this gap.")

    slots.sort(key=lambda x: x[0])
    return {"slots": slots, "step": step, "irregular_gaps": irregular_gaps, "numbered": True}


def resolve_slot(
    input_dir: str,
    start_frame: Optional[int] = None,
    end_frame: Optional[int] = None,
    patterns: Optional[Union[str, List[str]]] = None,
    suffixes: Optional[Union[str, List[str]]] = None,
) -> Dict[str, object]:
    """
    Discover snapshot files (via collect_snapshot_files) and check for gaps.

    Returns a dict with:
      - 'slots': ordered list of (snapshot_number, filepath or None) tuples,
                 where None indicates a missing snapshot.
      - 'step': inferred spacing between snapshot numbers.
      - 'irregular_gaps': (num_before, num_after) pairs where the gap wasn't
                 a clean multiple of `step` -- ambiguous missing count, so
                 these are reported but not auto-filled.
      - 'numbered': False if filenames couldn't be parsed numerically at all
                 (falls back to plain positional slots, no gap detection).
    """
    snapshot_files = collect_snapshot_files(input_dir, patterns=patterns, suffixes=suffixes)
    if not snapshot_files:
        raise ValueError(f"No supported snapshot files found in: {input_dir}")

    slot_info = _build_snapshot_slots(snapshot_files)
    if not slot_info["numbered"]:
        logger.warning("  Could not parse numeric snapshot IDs from filenames -- "
              "falling back to positional indexing; skipped/missing files won't be detected as gaps.")
    elif slot_info["irregular_gaps"]:
        logger.warning(f"  {len(slot_info['irregular_gaps'])} irregular-sized gap(s) found "
              f"-- see warnings above; these were not auto-filled.")

    if start_frame is not None or end_frame is not None:
        start = start_frame if start_frame is not None else 0
        end = end_frame if end_frame is not None else len(slot_info["slots"])
        slot_info["slots"] = slot_info["slots"][start:(end+1)]

    return slot_info


# ==================================================================
# 3. interpolate_frame
# ==================================================================

def _contiguous_runs(indices: List[int]) -> List[List[int]]:
    """Given a list of integers, return a list of contiguous runs."""
    indices = sorted(indices)
    runs, current = [], []
    for i in indices:
        if current and i != current[-1] + 1:
            runs.append(current)
            current = []
        current.append(i)
    if current:
        runs.append(current)
    return runs


def _interpolate_grid_block(b0, b1, field: Optional[str], t: float):
    """
    Linear interpolation between two grid-like objects that expose
    `.fields: Dict[str, np.ndarray]` (a GridBlock, e.g. from `sph_to_grid()`).
    `field=None` interpolates every field the two have in common.
    """
    names = [field] if field is not None else [f for f in b0.fields if f in b1.fields]
    new_fields = dict(b0.fields)
    for name in names:
        if name not in b0.fields or name not in b1.fields:
            logger.warning(f"  Field '{name}' missing on one side of the interpolation -- skipped.")
            return None
        if b0.fields[name].shape != b1.fields[name].shape:
            logger.warning(f"  Shape mismatch {b0.fields[name].shape} vs {b1.fields[name].shape} -- skipped.")
            return None
        new_fields[name] = (1 - t) * b0.fields[name] + t * b1.fields[name]
    try:
        return dataclass_replace(b0, fields=new_fields, field_ranges={})
    except TypeError:
        # not a dataclass / doesn't support replace -- fall back to shallow copy + mutate
        new_obj = copy.copy(b0)
        new_obj.fields = new_fields
        if hasattr(new_obj, "field_ranges"):
            new_obj.field_ranges = {}
        return new_obj


def _interpolate_field_hierarchy(h_before, h_after, field: Optional[str], t: float):
    """
    Linear interpolation between two FieldHierarchy objects (levels -> blocks),
    matched by block_id per level. Blocks/levels present on only one side, or
    whose box, field or shape differ (e.g. AMR boxes that moved), are skipped
    with a warning rather than crashing the whole interpolation.
    """
    new_levels = {}
    for lvl in sorted(set(h_before.levels) | set(h_after.levels)):
        lvl_before = h_before.levels.get(lvl)
        lvl_after = h_after.levels.get(lvl)
        if lvl_before is None or lvl_after is None:
            logger.warning(f"  Level {lvl} present in only one neighbor -- skipped.")
            continue

        blocks_before = {b.block_id: b for b in lvl_before.blocks}
        blocks_after = {b.block_id: b for b in lvl_after.blocks}
        common_ids = set(blocks_before) & set(blocks_after)
        missing = (set(blocks_before) | set(blocks_after)) - common_ids
        if missing:
            logger.warning(f"  Level {lvl}: block_ids {sorted(missing)} not present in both neighbors -- skipped.")

        new_blocks = []
        for block_id in sorted(common_ids):
            b0, b1 = blocks_before[block_id], blocks_after[block_id]
            if not (np.allclose(b0.left_edge, b1.left_edge) and np.allclose(b0.right_edge, b1.right_edge)):
                logger.warning(f"  Level {lvl} block {block_id}: the box differs between neighbors -- skipped.")
                continue
            new_block = _interpolate_grid_block(b0, b1, field, t)
            if new_block is not None:
                new_blocks.append(new_block)

        if new_blocks:
            new_levels[lvl] = type(lvl_before)(level=lvl, cell_size=lvl_before.cell_size, blocks=new_blocks)

    if not new_levels:
        return None
    return dataclass_replace(h_before, levels=new_levels, field_ranges={})


def _interpolate_snapshot_data(obj_before, obj_after, field: Optional[str], t: float):
    if isinstance(obj_before, dict):
        # a pipeline Frame: {layer name: prepared data}
        out = type(obj_before)()
        for k in obj_before:
            out[k] = _interpolate_snapshot_data(obj_before[k], obj_after[k], field, t)
        t0, t1 = getattr(obj_before, "time", None), getattr(obj_after, "time", None)
        out.time = None if t0 is None or t1 is None else (1 - t) * t0 + t * t1
        return out
    """Dispatch to hierarchy- or flat-grid-block interpolation, based on shape of the object."""
    if hasattr(obj_before, "levels"):
        return _interpolate_field_hierarchy(obj_before, obj_after, field, t)
    return _interpolate_grid_block(obj_before, obj_after, field, t)


def interpolate_frame(
    good_data: Dict[int, object],
    field: Optional[str],
    write_fn: Callable[[object, int], None],
    slot_info: Optional[Dict[str, object]] = None,
    missing_snapshot_numbers: Optional[Dict[int, int]] = None,
    interpolate_missing: bool = True,
    max_interp_gap: int = 3,
) -> Tuple[List[int], List[int]]:
    """
    Given the successfully-loaded data keyed by frame index (`good_data`) and
    the frames that are missing/failed (`missing_snapshot_numbers`:
    {frame: snapshot number}, or derived from `slot_info`), interpolate short
    contiguous gaps and call `write_fn(data, frame_num)` for each filled frame.
    `field=None` interpolates every field.

    If `interpolate_missing` is False, no interpolation is attempted and every
    missing frame is reported as unfilled (write_fn is never called here).

    Returns (interpolated_frames, unfilled_frames).
    """
    if missing_snapshot_numbers is None:
        if slot_info is not None:
            missing_snapshot_numbers = {i: num for i, (num, path) in enumerate(slot_info["slots"]) if path is None}
        else:
            logger.warning("  No missing_snapshot_numbers or slot_info provided -- cannot report snapshot numbers for missing frames.")
            missing_snapshot_numbers = {}

    interpolated_frames: List[int] = []
    unfilled_frames: List[int] = []
    error_frames = list(missing_snapshot_numbers.keys())

    if not interpolate_missing:
        return interpolated_frames, sorted(error_frames)

    for run in _contiguous_runs(error_frames):
        gap_len = len(run)
        before, after = run[0] - 1, run[-1] + 1

        if before not in good_data or after not in good_data:
            logger.warning(f"  Frames {run}: missing a valid neighbor on at least one side -- cannot interpolate.")
            unfilled_frames.extend(run)
            continue
        if gap_len > max_interp_gap:
            logger.warning(f"  Frames {run}: gap of {gap_len} exceeds max_interp_gap={max_interp_gap} -- skipping.")
            unfilled_frames.extend(run)
            continue

        data_before, data_after = good_data[before], good_data[after]
        for step_i, frame_num in enumerate(run, start=1):
            t = step_i / (gap_len + 1)
            interp_data = _interpolate_snapshot_data(data_before, data_after, field, t)
            if interp_data is None:
                unfilled_frames.append(frame_num)
                continue

            write_fn(interp_data, frame_num)
            interpolated_frames.append(frame_num)
            logger.info(f"  snapshot {missing_snapshot_numbers[frame_num]} (frame {frame_num}): "
                  f"interpolated (t={t:.2f} between frames {before} and {after}).")

    return interpolated_frames, unfilled_frames


# ==================================================================
# 4. export_sequence: the one snapshot loop
# ==================================================================

def _load_and_write(load_fn, write_fn, path, frame_num):
    """One frame in a worker process: load, write, return (record, time)."""
    data = load_fn(path)
    record = write_fn(data, frame_num, False) or {}
    return record, getattr(data, "time", None)


def _previous_records(output_dir: str) -> Dict[int, dict]:
    """Frames of an earlier run of this export whose files all exist (for resume)."""
    old = read_sequence_manifest(output_dir)
    done = {}
    for rec in (old or {}).get("frames", []):
        files = [os.path.join(output_dir, f) for f in rec.get("files", [])]
        if rec.get("interpolated") or not files or not all(os.path.exists(f) for f in files):
            continue
        done[int(rec["frame"])] = dict(rec, files=files)
    return done


class ConfigError(ValueError):
    """A settings mistake that fails every snapshot the same way: stop the run instead of
    marking each frame as failed."""


def export_sequence(
    input_dir: str,
    output_dir: str,
    load_fn: Callable[[str], object],
    write_fn: Callable[[object, int, bool], Optional[dict]],
    start_frame: Optional[int] = None,
    end_frame: Optional[int] = None,
    interpolate_missing: bool = True,
    max_interp_gap: int = 3,
    interp_field: Optional[str] = None,
    patterns: Optional[Union[str, List[str]]] = None,
    manifest: Optional[dict] = None,
    workers: int = 1,
    resume: bool = False,
) -> Dict[str, object]:
    """
    Snapshot directory -> one written frame per snapshot.

    load_fn(path)                           -> data for one snapshot
    write_fn(data, frame_num, interpolated) -> optional dict describing what was written:
                                               ``files`` (paths) and ``facts`` (per-frame values)
                                               go into sequence.json

    manifest : static entries for ``output_dir/sequence.json``. It is rewritten after
               every frame, with ``complete: false`` until the loop ends, so a renderer
               running next to the export knows which frames are finished.
    workers  : frames exported in parallel by this many processes (load_fn and write_fn
               must then be picklable: top-level functions or functools.partial of them)
    resume   : skip frames an earlier run already wrote (listed in sequence.json and
               every file still there)

    Frame numbers are positions in the sorted snapshot list (plus `start_frame`),
    so a missing snapshot keeps its frame. Missing snapshots and snapshots that fail
    to load are filled by linear interpolation of their neighbours (`interp_field`,
    None = every field) when the gap is at most `max_interp_gap` long.

    Returns a summary dict: exports, interpolated_frames, unfilled_frames,
    failed_frames, missing_snapshot_numbers ({frame: snapshot number}),
    snapshot_count, irregular_gaps, output_dir, resumed_frames.
    """
    os.makedirs(output_dir, exist_ok=True)
    slot_info = resolve_slot(input_dir, start_frame=start_frame, end_frame=end_frame, patterns=patterns)
    offset = start_frame or 0
    frames = {offset + i: slot for i, slot in enumerate(slot_info["slots"])}
    missing = {f: num for f, (num, path) in frames.items() if path is None}
    if missing:
        logger.warning(f"Missing snapshot numbers: {sorted(missing.values())}")

    def _neighbours(gaps):
        need = set()
        for run in _contiguous_runs(list(gaps)):
            if len(run) <= max_interp_gap:
                need |= {run[0] - 1, run[-1] + 1}
        return need

    previous = _previous_records(output_dir) if resume else {}
    previous = {f: r for f, r in previous.items() if f in frames and frames[f][1] is not None}
    if previous:
        logger.info(f"Resuming: {len(previous)} frame(s) already written, skipped: {sorted(previous)}")
    parallel = workers is not None and workers > 1
    keep = _neighbours(missing) if interpolate_missing and not parallel else set()
    kept: Dict[int, object] = {}
    exports: List[dict] = list(previous.values())
    failed: Dict[int, int] = {}
    static = dict(manifest or {})

    def _record(record, frame_num, interpolated, time):
        record = dict(record or {})
        record.setdefault("frame", frame_num)
        if interpolated:
            record["interpolated"] = True
        num, path = frames.get(frame_num, (None, None))
        record.setdefault("snapshot_number", num)
        record.setdefault("source", os.path.basename(path) if path else None)
        try:
            record.setdefault("time", None if time is None else float(time))
        except (TypeError, ValueError):
            record.setdefault("time", None)
        exports.append(record)
        write_sequence_manifest(output_dir, build_manifest(
            output_dir, {"exports": exports, "missing_snapshot_numbers": missing,
                         "failed_frames": sorted(failed), "irregular_gaps": slot_info["irregular_gaps"],
                         "snapshot_step": slot_info.get("step")}, static, complete=False))

    def _write(data, frame_num, interpolated):
        _record(write_fn(data, frame_num, interpolated), frame_num, interpolated, getattr(data, "time", None))

    todo = [(f, num, path) for f, (num, path) in sorted(frames.items()) if f not in previous]
    for f, num, path in todo:
        if path is None:
            logger.error(f"  Snapshot number {num} is missing from '{input_dir}'.")
    todo = [t for t in todo if t[2] is not None]

    if parallel:
        from concurrent.futures import ProcessPoolExecutor, as_completed
        logger.info(f"Exporting {len(todo)} frame(s) with {workers} worker processes")
        with ProcessPoolExecutor(max_workers=workers) as pool:
            jobs = {pool.submit(_load_and_write, load_fn, write_fn, path, f): (f, num, path) for f, num, path in todo}
            for job in as_completed(jobs):
                f, num, path = jobs[job]
                try:
                    record, time = job.result()
                except ConfigError:
                    raise
                except Exception as e:
                    logger.error(f"  Failed to process snapshot '{os.path.basename(path)}': {e}")
                    failed[f] = num
                    continue
                _record(record, f, False, time)
    else:
        for frame_num, snapshot_number, path in todo:
            try:
                data = load_fn(path)
            except ConfigError:
                raise
            except Exception as e:
                logger.error(f"  Failed to process snapshot '{os.path.basename(path)}': {e}")
                failed[frame_num] = snapshot_number
                continue
            _write(data, frame_num, False)
            if frame_num in keep:
                kept[frame_num] = data
            del data

    gaps = {**missing, **failed}
    interpolated_frames, unfilled_frames = [], sorted(gaps)
    if interpolate_missing and gaps:
        # neighbours not kept in memory (failed snapshots, workers, resume): load them now
        for frame_num in sorted(_neighbours(gaps) - set(kept) - set(gaps)):
            if frame_num in frames and frames[frame_num][1] is not None:
                try:
                    kept[frame_num] = load_fn(frames[frame_num][1])
                except Exception as e:
                    logger.warning(f"  Could not reload frame {frame_num} for interpolation: {e}")
        interpolated_frames, unfilled_frames = interpolate_frame(
            kept, interp_field, lambda d, f: _write(d, f, True),
            missing_snapshot_numbers=gaps, interpolate_missing=True, max_interp_gap=max_interp_gap)
    kept.clear()

    exports.sort(key=lambda r: r["frame"])
    result = {
        "output_dir": output_dir,
        "snapshot_count": len(frames),
        "snapshot_step": slot_info.get("step"),
        "exports": exports,
        "interpolated_frames": sorted(interpolated_frames),
        "unfilled_frames": sorted(unfilled_frames),
        "failed_frames": sorted(failed),
        "missing_snapshot_numbers": missing,
        "irregular_gaps": slot_info["irregular_gaps"],
        "resumed_frames": sorted(previous),
    }
    result["manifest_path"] = write_sequence_manifest(output_dir, build_manifest(output_dir, result, static))
    return result


# ==================================================================
# 5. sequence.json
# ==================================================================

def _astrovis_commit() -> Optional[str]:
    """git commit of this AstroCanvas checkout, if it is one."""
    try:
        out = subprocess.run(["git", "-C", os.path.dirname(os.path.abspath(__file__)), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except Exception:
        return None


_VERSIONS = None


def software_versions() -> dict:
    """Versions of everything that changes what an export writes (stored in sequence.json)."""
    global _VERSIONS
    if _VERSIONS is None:
        import platform
        from importlib import metadata
        from .. import __version__       # the code that runs, installed or a clone
        v = {"astrocanvas": __version__, "astrocanvas_commit": _astrovis_commit(),
             "python": platform.python_version()}
        for pkg in ("numpy", "scipy", "yt", "h5py", "scikit-image", "numba"):
            try:
                v[pkg] = metadata.version(pkg)
            except metadata.PackageNotFoundError:
                v[pkg] = None
        try:
            import openvdb
            v["openvdb"] = getattr(openvdb, "__version__", None) or ".".join(
                str(x) for x in getattr(openvdb, "LIBRARY_VERSION", ())) or "installed"
        except ImportError:
            v["openvdb"] = None
        _VERSIONS = v
    return dict(_VERSIONS)


def _json_safe(value):
    """Export arguments as JSON: numbers, strings, lists, dicts; anything else as its repr."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (np.integer, np.floating)):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return repr(value)


def export_info(function: str, arguments: dict) -> dict:
    """The ``export`` entry of a manifest: which call made it, with which arguments."""
    return {"function": function, "arguments": _json_safe(arguments),
            "astrovis_commit": _astrovis_commit()}


def build_manifest(output_dir: str, result: dict, static: Optional[dict] = None, complete: bool = True) -> dict:
    """
    The sequence.json content for an export_sequence result (see vdb_io.read_sequence_manifest).
    `static` adds or overrides top-level entries (object_name, layers, field_ranges, export, ...).
    """
    def rel(p):
        return os.path.relpath(os.path.abspath(p), os.path.abspath(output_dir)).replace(os.sep, "/")

    frames, streams = [], {}
    for rec in sorted(result.get("exports", []), key=lambda r: r["frame"]):
        files = [rel(f) for f in rec.get("files", [])]
        entry = {"frame": rec["frame"], "snapshot_number": rec.get("snapshot_number"),
                 "source": rec.get("source"), "time": rec.get("time"),
                 "interpolated": bool(rec.get("interpolated", False)), "files": files}
        if rec.get("facts"):
            entry["facts"] = _json_safe(rec["facts"])
        frames.append(entry)
        for f in files:
            d, name = os.path.split(f)
            stream = os.path.basename(d) if d else None
            # a stream is a numbered sequence <dir>/<dir>_NNNN.<ext>
            m = re.fullmatch(re.escape(stream) + r"_\d+\.(vdb|h5)", name) if stream else None
            if m:
                info = streams.setdefault(stream, {"dir": d, "format": m.group(1), "frames": []})
                if rec["frame"] not in info["frames"]:
                    info["frames"].append(rec["frame"])
    manifest = {
        "astrovis_sequence": MANIFEST_VERSION,
        "complete": bool(complete),
        "snapshot_step": result.get("snapshot_step"),
        "frames": frames,
        "streams": streams,
        "missing_snapshot_numbers": {str(k): v for k, v in (result.get("missing_snapshot_numbers") or {}).items()},
        "failed_frames": result.get("failed_frames", []),
        "unfilled_frames": result.get("unfilled_frames", []),
        "irregular_gaps": [list(g) for g in result.get("irregular_gaps", [])],
        "versions": software_versions(),
    }
    manifest.update(_json_safe(static or {}))
    manifest.setdefault("export", {})
    manifest["export"]["written"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    return manifest


def finish_manifest(output_dir: str, result: dict, static: dict) -> None:
    """Rewrite the manifest once the run knows the global ranges etc."""
    result["manifest_path"] = write_sequence_manifest(output_dir, build_manifest(output_dir, result, static))
