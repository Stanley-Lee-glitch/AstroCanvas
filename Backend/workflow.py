"""
Backend/workflow.py

One-call export functions: snapshot directory -> Blender-ready files
(VDB / surface HDF5 / particle HDF5), for both grid/AMR and SPH-particle
simulation data.

Shared building blocks, usable standalone or from any export_* below:

  - collect_snapshot_files(input_dir, ...)  -> discover + naturally sort snapshot files
  - resolve_slot(input_dir, ...)            -> build a gap-aware slot list from those files
  - interpolate_frame(good_data, field, ...) -> fill short gaps in a slot list by interpolation,
                                                 writing each filled frame via a caller-supplied write_fn
  - export_sequence(input_dir, output_dir, load_fn, write_fn, ...)
                                            -> the one snapshot loop: slots, missing or failed
                                               snapshots, interpolation, and the summary dict

Every export_* function below is a preset of export_sequence: it only says how
to load one snapshot (load_fn) and how to write one frame (write_fn). The loop,
gap handling and interpolation live in one place. Only the snapshots next to a
gap are kept in memory, so long runs do not fill the RAM.
"""

import os
import re
import copy
import numpy as np
from collections import Counter
from dataclasses import replace as dataclass_replace
from typing import List, Dict, Optional, Union, Tuple, Callable

from .vdb_io import MANIFEST_VERSION, write_sequence_manifest
import zipfile
import datetime
import subprocess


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

    print(f"Discovered {len(discovered)} snapshot files in '{input_dir}':")
    print(f"  from {discovered[0]} to {discovered[-1]}")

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
                    print(f"  [WARN] Gap between snapshots {num} and {next_num} (diff={gap}) "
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
        print("  [WARN] Could not parse numeric snapshot IDs from filenames -- "
              "falling back to positional indexing; skipped/missing files won't be detected as gaps.")
    elif slot_info["irregular_gaps"]:
        print(f"  [WARN] {len(slot_info['irregular_gaps'])} irregular-sized gap(s) found "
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
            print(f"  [WARN] Field '{name}' missing on one side of the interpolation -- skipped.")
            return None
        if b0.fields[name].shape != b1.fields[name].shape:
            print(f"  [WARN] Shape mismatch {b0.fields[name].shape} vs {b1.fields[name].shape} -- skipped.")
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
            print(f"  [WARN] Level {lvl} present in only one neighbor -- skipped.")
            continue

        blocks_before = {b.block_id: b for b in lvl_before.blocks}
        blocks_after = {b.block_id: b for b in lvl_after.blocks}
        common_ids = set(blocks_before) & set(blocks_after)
        missing = (set(blocks_before) | set(blocks_after)) - common_ids
        if missing:
            print(f"  [WARN] Level {lvl}: block_ids {sorted(missing)} not present in both neighbors -- skipped.")

        new_blocks = []
        for block_id in sorted(common_ids):
            b0, b1 = blocks_before[block_id], blocks_after[block_id]
            if not (np.allclose(b0.left_edge, b1.left_edge) and np.allclose(b0.right_edge, b1.right_edge)):
                print(f"  [WARN] Level {lvl} block {block_id}: the box differs between neighbors -- skipped.")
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
            print("  [WARN] No missing_snapshot_numbers or slot_info provided -- cannot report snapshot numbers for missing frames.")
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
            print(f"  [WARN] Frames {run}: missing a valid neighbor on at least one side -- cannot interpolate.")
            unfilled_frames.extend(run)
            continue
        if gap_len > max_interp_gap:
            print(f"  [WARN] Frames {run}: gap of {gap_len} exceeds max_interp_gap={max_interp_gap} -- skipping.")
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
            print(f"  [INFO] snapshot {missing_snapshot_numbers[frame_num]} (frame {frame_num}): "
                  f"interpolated (t={t:.2f} between frames {before} and {after}).")

    return interpolated_frames, unfilled_frames


# ==================================================================
# 4. export_sequence: the one snapshot loop
# ==================================================================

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
) -> Dict[str, object]:
    """
    Snapshot directory -> one written frame per snapshot.

    manifest : static entries for ``output_dir/sequence.json`` (object_name, field,
               export arguments, ...). The manifest is rewritten after every frame,
               with ``complete: false`` until the loop ends, so a renderer running next
               to the export knows which frames are finished. write_fn may return
               ``files`` (paths it wrote) to have them listed per frame.

    load_fn(path)                         -> data for one snapshot (FieldHierarchy, GridBlock, particles)
    write_fn(data, frame_num, interpolated) -> optional dict describing what was written

    Frame numbers are positions in the sorted snapshot list (plus `start_frame`),
    so a missing snapshot keeps its frame. Missing snapshots and snapshots that fail
    to load are filled by linear interpolation of their neighbours (`interp_field`,
    None = every field) when the gap is at most `max_interp_gap` long. Only the
    neighbours of gaps stay in memory.

    Returns a summary dict: exports, interpolated_frames, unfilled_frames,
    failed_frames, missing_snapshot_numbers ({frame: snapshot number}),
    snapshot_count, irregular_gaps, output_dir.
    """
    os.makedirs(output_dir, exist_ok=True)
    slot_info = resolve_slot(input_dir, start_frame=start_frame, end_frame=end_frame, patterns=patterns)
    offset = start_frame or 0
    frames = {offset + i: slot for i, slot in enumerate(slot_info["slots"])}
    missing = {f: num for f, (num, path) in frames.items() if path is None}
    if missing:
        print(f"Missing snapshot numbers: {sorted(missing.values())}")

    def _neighbours(gaps):
        need = set()
        for run in _contiguous_runs(list(gaps)):
            if len(run) <= max_interp_gap:
                need |= {run[0] - 1, run[-1] + 1}
        return need

    keep = _neighbours(missing) if interpolate_missing else set()
    kept: Dict[int, object] = {}
    exports: List[dict] = []
    failed: Dict[int, int] = {}

    gaps_so_far: Dict[int, int] = {}
    static = dict(manifest or {})

    def _write(data, frame_num, interpolated):
        record = write_fn(data, frame_num, interpolated) or {}
        record.setdefault("frame", frame_num)
        if interpolated:
            record["interpolated"] = True
        num, path = frames.get(frame_num, (None, None))
        record.setdefault("snapshot_number", num)
        record.setdefault("source", os.path.basename(path) if path else None)
        t = getattr(data, "time", None)
        try:
            record.setdefault("time", None if t is None else float(t))
        except (TypeError, ValueError):
            record.setdefault("time", None)
        exports.append(record)
        write_sequence_manifest(output_dir, build_manifest(
            output_dir, {"exports": exports, "missing_snapshot_numbers": missing,
                         "failed_frames": sorted(gaps_so_far), "irregular_gaps": slot_info["irregular_gaps"],
                         "snapshot_step": slot_info.get("step")}, static, complete=False))

    for frame_num, (snapshot_number, path) in sorted(frames.items()):
        if path is None:
            print(f"  [ERROR] Snapshot number {snapshot_number} is missing from '{input_dir}'.")
            continue
        try:
            data = load_fn(path)
        except Exception as e:
            print(f"  [ERROR] Failed to process snapshot '{os.path.basename(path)}': {e}")
            failed[frame_num] = snapshot_number
            gaps_so_far[frame_num] = snapshot_number
            continue
        _write(data, frame_num, False)
        if frame_num in keep:
            kept[frame_num] = data
        del data

    gaps = {**missing, **failed}
    interpolated_frames, unfilled_frames = [], sorted(gaps)
    if interpolate_missing and gaps:
        # neighbours of failed snapshots were not known in advance: load them now
        for frame_num in sorted(_neighbours(gaps) - set(kept) - set(gaps)):
            if frame_num in frames:
                try:
                    kept[frame_num] = load_fn(frames[frame_num][1])
                except Exception as e:
                    print(f"  [WARN] Could not reload frame {frame_num} for interpolation: {e}")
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
    `static` adds or overrides top-level entries (object_name, field, field_range, export, ...).
    """
    def rel(p):
        return os.path.relpath(os.path.abspath(p), os.path.abspath(output_dir)).replace(os.sep, "/")

    frames, streams = [], {}
    for rec in sorted(result.get("exports", []), key=lambda r: r["frame"]):
        files = [rel(f) for f in rec.get("files", [])]
        frames.append({"frame": rec["frame"], "snapshot_number": rec.get("snapshot_number"),
                       "source": rec.get("source"), "time": rec.get("time"),
                       "interpolated": bool(rec.get("interpolated", False)), "files": files})
        for f in files:
            d, name = os.path.split(f)
            stream = os.path.basename(d) if d else None
            # a stream is a numbered sequence <dir>/<dir>_NNNN.vdb
            if stream and name.lower().endswith(".vdb") and re.fullmatch(re.escape(stream) + r"_\d+\.vdb", name):
                streams.setdefault(stream, {"dir": d, "frames": []})["frames"].append(rec["frame"])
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
    }
    manifest.update(_json_safe(static or {}))
    manifest.setdefault("export", {})
    manifest["export"]["written"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    return manifest


def _finish_manifest(output_dir: str, result: dict, static: dict) -> None:
    """Rewrite the manifest once a preset knows the global range etc."""
    result["manifest_path"] = write_sequence_manifest(output_dir, build_manifest(output_dir, result, static))


# ==================================================================
# Small shared helpers used by the export_* functions below
# ==================================================================

def zip_vdb(output_dir: str) -> str:
    """Zip output_dir (preserving its frame_NNNN/ structure) into output_dir + '.zip'."""
    zip_path = output_dir.rstrip(os.sep) + ".zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(output_dir):
            for fname in files:
                full_path = os.path.join(root, fname)
                arcname = os.path.relpath(full_path, start=os.path.dirname(output_dir))
                zf.write(full_path, arcname)
    print(f"Zipped '{output_dir}' -> '{zip_path}' ({os.path.getsize(zip_path) / 1e6:.1f} MB)")
    return zip_path


def _object_name_from_output_dir(output_dir: str) -> str:
    """Derive a stable object name from the output folder name."""
    name = output_dir.rstrip(os.sep).split(os.sep)[-1]
    if not name:
        raise ValueError(f"Could not derive an object name from output_dir: '{output_dir}'")
    return name


def _field_names(fields_spec: Union[str, List[str], Dict[str, Callable], None]) -> Optional[List[str]]:
    """
    Normalize a load_particles-style `fields` argument down to the list of
    resulting field NAMES, regardless of whether it was given as a string,
    a list, or a {name: callable} dict of derived fields.
    """
    if fields_spec is None:
        return None
    if isinstance(fields_spec, str):
        return [fields_spec]
    if isinstance(fields_spec, dict):
        return list(fields_spec.keys())
    return list(fields_spec)


def _frame_dir(output_dir: str, frame_num: int) -> str:
    d = os.path.join(output_dir, f"frame_{frame_num:04d}")
    os.makedirs(d, exist_ok=True)
    return d


def _preview_slab(hierarchy, field: str, axis: int = 0):
    """
    The one-cell-thick slab of every block at the mid-plane along `axis`: all that
    analyze_field_data's preview needs. Kept instead of the whole hierarchy, so
    previews do not hold full snapshots in memory until the end of the export.
    Returns (slab hierarchy, slice position).
    """
    blocks = [b for lvl in hierarchy.levels.values() for b in lvl.blocks]
    lo = min(float(b.left_edge[axis]) for b in blocks)
    hi = max(float(b.right_edge[axis]) for b in blocks)
    pos = lo + 0.5 * (hi - lo)
    levels = {}
    for lvl_id, level in hierarchy.levels.items():
        kept = []
        for b in level.blocks:
            if field not in b.fields or not (b.left_edge[axis] <= pos < b.right_edge[axis]):
                continue
            cell = np.asarray(level.cell_size, dtype=np.float64)
            idx = int((pos - b.left_edge[axis]) / cell[axis])
            idx = min(max(idx, 0), int(b.dims[axis]) - 1)
            le = np.array(b.left_edge, dtype=np.float64)
            re = np.array(b.right_edge, dtype=np.float64)
            le[axis] = b.left_edge[axis] + idx * cell[axis]
            re[axis] = le[axis] + cell[axis]
            dims = np.array(b.dims).copy()
            dims[axis] = 1
            data = np.take(b.fields[field], [idx], axis=axis).copy()
            kept.append(dataclass_replace(b, left_edge=le, right_edge=re, dims=dims,
                                          fields={field: data}, field_ranges={}))
        if kept:
            levels[lvl_id] = dataclass_replace(level, blocks=kept)
    return dataclass_replace(hierarchy, levels=levels, field_ranges={}), pos


def _frame_range(start_frame, end_frame, num_snapshot):
    """
    (start_frame, end_frame) for export_sequence. end_frame is inclusive.
    num_snapshot (older argument) is a COUNT: num_snapshot=10 exports 10 snapshots
    from start_frame on.
    """
    if num_snapshot is not None:
        if end_frame is not None:
            raise ValueError("Give end_frame or num_snapshot, not both.")
        end_frame = (start_frame or 0) + int(num_snapshot) - 1
    return start_frame, end_frame


def _print_summary(title: str, result: Dict[str, object]) -> None:
    print(f"{'-'*50}")
    print(f"Summary of {title}:")
    for key in ("output_dir", "field", "object_name", "layout", "field_range", "snapshot_count",
                "interpolated_frames", "unfilled_frames", "failed_frames", "missing_snapshot_numbers",
                "irregular_gaps", "zip_path"):
        if key in result and result[key] is not None:
            print(f"  {key}: {result[key]}")
    print(f"{'='*50}")


# ==================================================================
# Volume (grid/AMR) exports
# ==================================================================

def export_volume_vdb_sequence(
    ## Folder configuration
    input_dir: str,
    output_dir: str,
    start_frame: Optional[int] = None,
    end_frame: Optional[int] = None,
    object_name: Optional[str] = None,
    ## Loading
    vtype: str = "gas",
    field: str = "density",
    log: bool = True,
    verbose: bool = False,
    multi_vdb: bool = True,
    layout: str = "auto",
    ## Interpolation
    interpolate_missing: bool = True,
    max_interp_gap: int = 3,
    ## Plotting and output
    scale: Optional[float] = 1.0,
    preview_every: Optional[int] = 10,
    preview_dir: Optional[str] = None,
    zip_output: bool = False,
    delete_unzipped: bool = False,
) -> Dict[str, object]:
    """
    Volume snapshot directory -> VDB sequence (each .vdb with its .vdb.json) + previews.

    layout : passed to load_volume. "levels" writes one seamless grid per AMR level,
             "blocks" one VDB per simulation block, "auto" picks "levels" when blocks overlap.
    multi_vdb : one file per block/level (True) or all grids in one file per frame.

    Output: one folder per stream, each a numbered file sequence that Blender plays on
    one object, plus output_dir/sequence.json (frames, snapshot numbers, global range):
        Output/<object>_level_<L>/<object>_level_<L>_NNNN.vdb (+ .vdb.json)   layout "levels"
        Output/<object>_l<L>_b<B>/<object>_l<L>_b<B>_NNNN.vdb                 layout "blocks"
        Output/<object>/<object>_NNNN.vdb                                     multi_vdb=False
    start_frame/end_frame are positions in the sorted snapshot list; the frame number
    is that position.
    """
    import yt
    from .volume_data import load_volume
    from .grid_to_vdb import hierarchy_to_multiple_vdbs, hierarchy_to_vdb, stream_file_path

    object_name = _object_name_from_output_dir(output_dir) if object_name is None else object_name
    static = {"kind": "vdb", "object_name": object_name, "field": field, "log": log, "scale": scale,
              "export": export_info("export_volume_vdb_sequence", dict(
                  input_dir=input_dir, output_dir=output_dir, start_frame=start_frame, end_frame=end_frame,
                  object_name=object_name, vtype=vtype, field=field, log=log, multi_vdb=multi_vdb,
                  layout=layout, interpolate_missing=interpolate_missing, max_interp_gap=max_interp_gap,
                  scale=scale))}
    preview_samples = []
    global_min, global_max = float("inf"), float("-inf")
    used_layouts = set()

    def load_fn(path):
        ds = yt.load(path)
        hierarchy = load_volume(ds, vtype=vtype, fields=[field], object_name=object_name,
                                verbose=verbose, layout=layout)
        hierarchy.time = float(ds.current_time.to("code_time").value)
        return hierarchy

    def write_fn(hierarchy, frame_num, interpolated):
        nonlocal global_min, global_max
        used_layouts.add(hierarchy.layout)
        rng = hierarchy.get_field_value_ranges(fields=field, log=log).get(field)
        if rng is not None:
            global_min, global_max = min(global_min, rng[0]), max(global_max, rng[1])
        if multi_vdb:
            sidecars = hierarchy_to_multiple_vdbs(hierarchy, field=field, scale=scale, log=log, frame=frame_num,
                                                  file_name_prefix=os.path.join(output_dir, object_name))
            files = [p[:-len(".json")] for p in sidecars]
        else:
            files = [stream_file_path(os.path.join(output_dir, object_name), frame_num)]
            hierarchy_to_vdb(hierarchy, field=field, file_path=files[0], log=log, scale=scale)
        path = output_dir
        if preview_every is not None and preview_every > 0 and frame_num % preview_every == 0:
            preview_samples.append((frame_num, _preview_slab(hierarchy, field)))
        return {"path": path, "files": files, "field_range": rng}

    result = export_sequence(input_dir, output_dir, load_fn, write_fn, start_frame=start_frame,
                             end_frame=end_frame, interpolate_missing=interpolate_missing,
                             max_interp_gap=max_interp_gap, interp_field=field, manifest=static)
    field_range = (global_min, global_max)
    static.update({"field_range": list(field_range), "layout": sorted(used_layouts)})
    _finish_manifest(output_dir, result, static)

    # Previews (interpolated frames included) on the global field range
    preview_samples.sort(key=lambda item: item[0])
    if preview_samples:
        print(f"\nGenerating preview for frames: {[f for f, _ in preview_samples]}")
    for frame_num, (slab, slice_pos) in preview_samples:
        folder = output_dir if preview_dir is None else preview_dir
        os.makedirs(folder, exist_ok=True)
        slab.analyze_field_data(fields=field, output_path=os.path.join(folder, f"preview_{frame_num:04d}.png"),
                                log=log, value_ranges={field: field_range}, slice_pos=slice_pos)
    preview_samples.clear()

    zip_path = None
    if zip_output:
        zip_path = zip_vdb(output_dir)
        if delete_unzipped:
            import shutil
            shutil.rmtree(output_dir)
            print(f"Removed raw folder '{output_dir}' -- '{zip_path}' is now the only artifact.")

    result.update({"field": field, "object_name": object_name, "field_range": field_range,
                   "layout": sorted(used_layouts), "zip_path": zip_path})
    _print_summary("export_volume_vdb_sequence", result)
    return result


def _merge_surfaces(surfaces):
    """Concatenate SurfaceData objects into one."""
    surfaces = [s for s in surfaces if s is not None and np.asarray(s.vertices).size and np.asarray(s.faces).size]
    if not surfaces:
        raise ValueError("No valid surfaces to merge.")
    if len(surfaces) == 1:
        return surfaces[0]
    vertices, faces, normals, offset = [], [], [], 0
    for s in surfaces:
        v = np.asarray(s.vertices, dtype=float)
        vertices.append(v)
        faces.append(np.asarray(s.faces, dtype=int) + offset)
        if s.normals is not None:
            normals.append(np.asarray(s.normals, dtype=float))
        offset += v.shape[0]
    return type(surfaces[0])(vertices=np.concatenate(vertices), faces=np.concatenate(faces),
                             normals=np.concatenate(normals) if len(normals) == len(vertices) else None)


def _drop_faces_inside(surface, left_edge, right_edge):
    """Remove triangles whose centroid lies inside the box (covered by a finer AMR level)."""
    if surface is None:
        return None
    v = np.asarray(surface.vertices, dtype=float)
    f = np.asarray(surface.faces, dtype=int)
    c = v[f].mean(axis=1)
    keep = ~np.all((c > np.asarray(left_edge)) & (c < np.asarray(right_edge)), axis=1)
    return type(surface)(vertices=v, faces=f[keep], normals=surface.normals)


def export_volume_surface_sequence(
    input_dir: str,
    output_dir: str,
    num_snapshot: Optional[int] = None,
    field: Union[str, Dict[str, Callable[["GridBlock"], np.ndarray]]] = "density",
    vtype: str = "gas",
    ridge_surface: bool = False,
    threshold: Optional[float] = None,      # isosurface mode only; ignored when ridge_surface=True
    ridge_kwargs: Optional[dict] = None,     # e.g. {"sigma": 1.2, "lambda_pct": 10, "min_cluster_size": 250, ...}
    interpolate_missing: bool = True,
    max_interp_gap: int = 3,
    layout: str = "auto",
    start_frame: Optional[int] = None,
    end_frame: Optional[int] = None,
    **kwargs,
):
    """
    Volume snapshot directory -> surface HDF5 sequence.

    Experimental AMR merge: one surface per block (layout "blocks") or per level
    (layout "levels"; triangles inside the next finer level are dropped), merged
    into one surface per frame.
    """
    import yt
    from .volume_data import load_volume
    from .grid_to_surface import grid_to_surface, grid_to_ridge_surface
    from .save_load_hdf5 import save

    object_name = _object_name_from_output_dir(output_dir)
    ridge_kwargs = ridge_kwargs or {}
    if isinstance(field, dict):
        if len(field) != 1:
            raise ValueError("field as a dict must have exactly one {name: callable} entry.")
        field_name = next(iter(field))
    else:
        field_name = field
    fixed_threshold = None if ridge_surface else threshold

    def _extract_one_block(block):
        if field_name not in block.fields:
            return None
        if ridge_surface:
            try:
                return grid_to_ridge_surface(block, field=field_name, plot_check=False, **ridge_kwargs)
            except Exception as e:
                print(f"  [WARNING] Ridge extraction failed for a block: {e}")
                return None
        return grid_to_surface(block, threshold=fixed_threshold, field=field_name,
                               center=False, scale=1.0, plot_surface=False)

    def _surface_for_hierarchy(hierarchy):
        level_ids = sorted(hierarchy.levels)
        parts = []
        for k, level in enumerate(level_ids):
            for block in hierarchy.levels[level].blocks:
                s = _extract_one_block(block)
                if s is None:
                    continue
                s.vertices = np.asarray(s.vertices, dtype=float) + np.asarray(block.left_edge, dtype=float)
                if hierarchy.layout == "levels" and k + 1 < len(level_ids):
                    child = hierarchy.levels[level_ids[k + 1]].blocks[0]
                    s = _drop_faces_inside(s, child.left_edge, child.right_edge)
                parts.append(s)
        if not parts:
            raise ValueError(f"No block surface could be extracted for field '{field_name}' from the volume hierarchy.")
        return _merge_surfaces(parts)

    def load_fn(path):
        return load_volume(yt.load(path), vtype=vtype, fields=field, layout=layout)

    def write_fn(hierarchy, frame_num, interpolated):
        nonlocal fixed_threshold
        if not ridge_surface and fixed_threshold is None:
            lo, hi = hierarchy.get_field_value_ranges(fields=field_name, log=False).get(field_name, (0.0, 1.0))
            fixed_threshold = float((lo + hi) / 2.0)
        surface_path = os.path.join(_frame_dir(output_dir, frame_num), "surface.h5")
        save(surface_path, {object_name: _surface_for_hierarchy(hierarchy)})
        return {"path": os.path.dirname(surface_path), "surface_path": surface_path, "files": [surface_path],
                "threshold": fixed_threshold, "mode": "ridge" if ridge_surface else "isosurface",
                "status": "immature_amr_merge_prototype"}

    start_frame, end_frame = _frame_range(start_frame, end_frame, num_snapshot)
    result = export_sequence(input_dir, output_dir, load_fn, write_fn, start_frame=start_frame, end_frame=end_frame,
                             interpolate_missing=interpolate_missing, max_interp_gap=max_interp_gap,
                             interp_field=field_name,
                             manifest={"kind": "surface", "object_name": object_name, "field": field_name,
                                       "export": export_info("export_volume_surface_sequence", dict(
                                           input_dir=input_dir, output_dir=output_dir, field=field_name,
                                           vtype=vtype, ridge_surface=ridge_surface, threshold=threshold,
                                           ridge_kwargs=ridge_kwargs, layout=layout))})
    result.update({"field": field_name, "object_name": object_name, "status": "immature_amr_merge_prototype"})
    return result


def export_volume_particle_sequence(
    input_dir: str,
    output_dir: str,
    num_snapshot: Optional[int] = None,
    field: str = "density",
    vtype: str = "gas",
    start_frame: Optional[int] = None,
    end_frame: Optional[int] = None,
    **kwargs,
):
    """Volume snapshot directory -> particle HDF5 export sequence. To do."""
    raise NotImplementedError(
        "Volume-to-particle HDF5 sequence export is not implemented yet."
    )


# ==================================================================
# Particle (SPH) exports
# ==================================================================

def export_particle_vdb_sequence(
    input_dir: str,
    output_dir: str,
    num_snapshot: Optional[int] = None,
    ptype: str = "stars",
    fields: Optional[Union[str, List[str], Dict[str, Callable]]] = None,
    res: int = 256,
    field: str = "density",
    log: bool = True,
    intensive: bool = True,
    center: bool = True,
    scale: float = 1.0,
    multi_vdb: bool = True,
    interpolate_missing: bool = True,
    max_interp_gap: int = 3,
    object_name: Optional[str] = None,
    normalize: bool = False,
    bands: Optional[List[dict]] = None,
    band_kwargs: Optional[dict] = None,
    start_frame: Optional[int] = None,
    end_frame: Optional[int] = None,
) -> Dict[str, object]:
    """
    Particle snapshot directory -> VDB sequence: output_dir/<object>/<object>_NNNN.vdb
    (+ .vdb.json), a numbered file sequence Blender plays on one object, plus
    output_dir/sequence.json.

    fields    : particle fields to load (names, or {name: getter} such as
                generate_species_fraction_fields(ds, "N")); `field` is exported.
    normalize : centre the box and scale its longest side to 1 (ignores `scale`).
    bands     : glass-band layers (see grid_to_band_vdb). When given, every frame is
                written with grid_to_band_vdb instead of grid_to_vdb: only the layer
                fields are rasterised, and the layers go into the sidecar.
    band_kwargs : extra arguments for grid_to_band_vdb (smooth_sigma, ridge_kwargs, half_float).

    Interpolation note: `sph_to_grid` is called with a fixed `res`, so the
    resulting grid shape is the same every frame -- that's what makes linear
    interpolation of a missing frame well-defined here. Interpolation is done on
    the rasterised fields, before the band fields are computed.
    """
    import yt
    from .particle_data import load_particles
    from .sph_particle_to_grid import sph_to_grid
    from .grid_to_vdb import grid_to_vdb, grid_to_band_vdb, stream_file_path

    object_name = _object_name_from_output_dir(output_dir) if object_name is None else object_name
    static = {"kind": "vdb", "object_name": object_name, "field": None if bands else field,
              "log": False if bands else log,
              "export": export_info("export_particle_vdb_sequence", dict(
                  input_dir=input_dir, output_dir=output_dir, start_frame=start_frame, end_frame=end_frame,
                  num_snapshot=num_snapshot, ptype=ptype, fields=fields, res=res, field=field, log=log,
                  intensive=intensive, center=center, scale=scale, normalize=normalize, bands=bands,
                  band_kwargs=band_kwargs, object_name=object_name, interpolate_missing=interpolate_missing,
                  max_interp_gap=max_interp_gap))}
    global_min, global_max = float("inf"), float("-inf")
    if bands:
        rasterize = sorted({layer["field"] for layer in bands})
    else:
        rasterize = _field_names(fields) if fields is not None else [field]

    def load_fn(path):
        particles = load_particles(yt.load(path), ptype=ptype, fields=fields)
        grid = sph_to_grid(particles, fields=rasterize, res=res, intensive=intensive, center=center)
        grid.time = particles.time
        return grid

    def write_fn(volume, frame_num, interpolated):
        nonlocal global_min, global_max
        file_path = stream_file_path(os.path.join(output_dir, object_name), frame_num)
        if bands:
            grid_to_band_vdb(volume, bands, file_path, normalize=normalize, object_name=object_name,
                             **(band_kwargs or {}))
            rng = None
        else:
            grid_to_vdb(volume, field=field, scale=scale, file_path=file_path, log=log,
                        normalize=normalize, object_name=object_name)
            rng = volume.get_field_value_ranges(fields=field, log=log).get(field)
            if rng is not None:
                global_min, global_max = min(global_min, rng[0]), max(global_max, rng[1])
        return {"path": os.path.dirname(file_path), "files": [file_path], "field_range": rng}

    start_frame, end_frame = _frame_range(start_frame, end_frame, num_snapshot)
    result = export_sequence(input_dir, output_dir, load_fn, write_fn, start_frame=start_frame,
                             end_frame=end_frame, interpolate_missing=interpolate_missing,
                             max_interp_gap=max_interp_gap, interp_field=None, manifest=static)
    if not bands and global_min <= global_max:
        static["field_range"] = [global_min, global_max]
    _finish_manifest(output_dir, result, static)
    result.update({"field": None if bands else field, "object_name": object_name})
    _print_summary("export_particle_vdb_sequence", result)
    return result


def export_particle_surface_sequence(
    input_dir: str,
    output_dir: str,
    num_snapshot: Optional[int] = None,
    ptype: str = "stars",
    fields: Optional[Union[str, List[str], Dict[str, Callable]]] = None,
    res: int = 256,
    field: str = "density",
    threshold: Optional[float] = None,
    log: bool = True,
    intensive: bool = True,
    center: bool = True,
    scale: float = 1.0,
    interpolate_missing: bool = True,
    max_interp_gap: int = 3,
    start_frame: Optional[int] = None,
    end_frame: Optional[int] = None,
    **kwargs,
):
    """
    Particle snapshot directory -> surface HDF5 sequence.
    """
    import yt
    from .particle_data import load_particles
    from .sph_particle_to_grid import sph_to_grid
    from .grid_to_surface import grid_to_surface
    from .save_load_hdf5 import save

    object_name = _object_name_from_output_dir(output_dir)
    rasterize_fields = _field_names(fields) if fields is not None else field

    def load_fn(path):
        particles = load_particles(yt.load(path), ptype=ptype, fields=fields)
        return sph_to_grid(particles, fields=rasterize_fields, res=res, intensive=intensive, center=center)

    def write_fn(volume, frame_num, interpolated):
        if threshold is None:
            # midpoint of the range, taken in log space when log=True; marching cubes
            # runs on the linear field, so convert back
            lo, hi = volume.get_field_value_ranges(fields=field, log=log).get(field, (0.0, 1.0))
            frame_threshold = float(10 ** ((lo + hi) / 2.0)) if log else float((lo + hi) / 2.0)
        else:
            frame_threshold = threshold
        surface = grid_to_surface(volume, threshold=frame_threshold, field=field,
                                  center=center, scale=scale, plot_surface=False)
        surface_path = os.path.join(_frame_dir(output_dir, frame_num), "surface.h5")
        if surface is not None:
            save(surface_path, {object_name: surface})
        return {"path": os.path.dirname(surface_path), "surface_path": surface_path,
                "files": [surface_path] if surface is not None else [], "threshold": frame_threshold}

    start_frame, end_frame = _frame_range(start_frame, end_frame, num_snapshot)
    result = export_sequence(input_dir, output_dir, load_fn, write_fn, start_frame=start_frame, end_frame=end_frame,
                             interpolate_missing=interpolate_missing, max_interp_gap=max_interp_gap,
                             interp_field=field,
                             manifest={"kind": "surface", "object_name": object_name, "field": field,
                                       "export": export_info("export_particle_surface_sequence", dict(
                                           input_dir=input_dir, output_dir=output_dir, ptype=ptype, fields=fields,
                                           res=res, field=field, threshold=threshold, log=log,
                                           intensive=intensive, center=center, scale=scale))})
    result.update({"field": field, "object_name": object_name})
    return result


def export_particle_particle_sequence(
    input_dir: str,
    output_dir: str,
    num_snapshot: Optional[int] = None,
    ptype: str = "stars",
    fields: Optional[Union[str, List[str]]] = None,
    start_frame: Optional[int] = None,
    end_frame: Optional[int] = None,
):
    """
    Particle snapshot directory -> particle HDF5 sequence.

    No interpolation is performed for missing/failed frames here: particle
    count and ordering can differ between snapshots, so a linear blend
    between two particle sets isn't well-defined without per-particle ID
    matching. Gaps are reported in 'unfilled_frames', not filled.
    """
    import yt
    from .particle_data import load_particles
    from .save_load_hdf5 import save

    object_name = _object_name_from_output_dir(output_dir)

    def load_fn(path):
        return load_particles(yt.load(path), ptype=ptype, fields=fields)

    def write_fn(particles, frame_num, interpolated):
        particle_file = os.path.join(_frame_dir(output_dir, frame_num), "particles.h5")
        save(particle_file, {object_name: particles})
        return {"path": os.path.dirname(particle_file), "particle_file": particle_file, "files": [particle_file]}

    start_frame, end_frame = _frame_range(start_frame, end_frame, num_snapshot)
    result = export_sequence(input_dir, output_dir, load_fn, write_fn, start_frame=start_frame, end_frame=end_frame,
                             interpolate_missing=False,
                             manifest={"kind": "particles", "object_name": object_name,
                                       "export": export_info("export_particle_particle_sequence", dict(
                                           input_dir=input_dir, output_dir=output_dir, ptype=ptype, fields=fields))})
    result["object_name"] = object_name
    return result
