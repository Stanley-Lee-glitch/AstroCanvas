"""
backend/snapshot_loop.py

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

from .export.manifest import build_manifest, read_sequence_manifest, write_sequence_manifest
from .settings import ConfigError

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


# The snapshot names found without a pattern, as paths in the input folder. AMReX snapshots are folders.
_KNOWN_NAMES = [
    ("FLASH", r".*_hdf5_(plt_cnt|chk)_\d+(\.hdf5)?"),
    ("HDF5", r"[^/]*\.(athdf|hdf5|h5)"),               # Athena++, SWIFT, GIZMO, GADGET, AREPO, ...
    ("Athena", r"(id0/)?[^/]*\d\.vtk"),
    ("RAMSES", r"output_(\d+)/info_\1\.txt"),
    ("AMReX", r"[^/]*plt\d+"),
    ("Enzo", r"([^/]*\d/)?[^/]*\d"),                   # next to its .hierarchy file
]


def _is_snapshot(path: str) -> bool:
    """A file, or an AMReX snapshot folder (Castro, Nyx, ...)."""
    return os.path.isfile(path) or os.path.isfile(os.path.join(path, "Header"))


def _known_snapshots(input_dir: str) -> Dict[Tuple[str, str], List[str]]:
    """The snapshots with a known name, as {(code, pattern that finds this series): [path, ...]}."""
    names = []
    for entry in sorted(os.listdir(input_dir)):
        names.append(entry)
        if re.search(r"\d$|^id0$", entry) and os.path.isdir(os.path.join(input_dir, entry)):
            names += [f"{entry}/{n}" for n in sorted(os.listdir(os.path.join(input_dir, entry)))]
    series: Dict[Tuple[str, str], List[str]] = {}
    for name in names:
        path = os.path.join(input_dir, *name.split("/"))
        code = next((c for c, regex in _KNOWN_NAMES if re.fullmatch(regex, name)
                     and (c != "Enzo" or os.path.isfile(path + ".hierarchy"))
                     and (os.path.isdir(path) == (c == "AMReX")) and _is_snapshot(path)), None)
        if code:
            # one series: the same name apart from the snapshot number at the end of each path part
            pattern = "*" + os.path.splitext(name)[1] if code == "HDF5" else re.sub(
                r"\d+(?=(\.\w+)?(/|$))", "[0-9]*", name)
            series.setdefault((code, pattern), []).append(path)
    return series


def _no_snapshots_message(input_dir: str, patterns: Optional[List[str]]) -> str:
    names = sorted(n + "/" * os.path.isdir(os.path.join(input_dir, n)) for n in os.listdir(input_dir))
    listing = ", ".join(names[:10]) + (f", ... ({len(names)} in total)" if len(names) > 10 else "")
    looked = f"that match {', '.join(patterns)}" if patterns else "with a name AstroCanvas knows"
    return (f"No snapshots {looked} in {input_dir}. The folder holds: {listing or 'nothing'}. "
            'Set the file names in pipeline.json, for example "input": {"dir": "Data", "pattern": "snapshot_*"} '
            '(one folder per snapshot: "DD????/DD????").')


def collect_snapshot_files(input_dir: str, patterns: Optional[Union[str, List[str]]] = None) -> List[str]:
    """
    Snapshots in a directory that match the glob ``patterns``, sorted by their trailing integer (if
    present) or by file name otherwise. A pattern with a "/" looks in subfolders, for codes that write
    one folder per snapshot (Enzo: "DD????/DD????").

    Without ``patterns``, the usual names of Athena++, SWIFT, GIZMO, GADGET (.athdf, .hdf5, .h5), FLASH,
    Enzo, RAMSES, AMReX and Athena (.vtk) are found. More than one series in the folder (FLASH plot
    files next to checkpoints) is a ConfigError, because their numbers do not belong together.
    """
    import fnmatch
    import glob
    if not os.path.isdir(input_dir):
        raise FileNotFoundError(f"Snapshot directory does not exist: {input_dir}")
    if patterns is None:
        series = _known_snapshots(input_dir)
        if len(series) > 1:
            kinds = "; ".join(f'{len(files)} {code} ("{pattern}")' for (code, pattern), files in series.items())
            raise ConfigError(f"{input_dir} holds more than one series of snapshots: {kinds}. "
                              'Choose one with "pattern" under snapshot.input in pipeline.json.')
        found = [f for files in series.values() for f in files]
    else:
        patterns = [patterns] if isinstance(patterns, str) else patterns
        names = sorted(n for n in os.listdir(input_dir) if _is_snapshot(os.path.join(input_dir, n)))
        found = [os.path.join(input_dir, n) for n in names if any(fnmatch.fnmatch(n, p) for p in patterns)]
        for p in patterns:
            if "/" in p:
                found += [f for f in glob.glob(os.path.join(glob.escape(input_dir), p)) if _is_snapshot(f) and f not in found]
    if not found:
        raise FileNotFoundError(_no_snapshots_message(input_dir, patterns))
    found.sort(key=lambda path: _snapshot_sort_key(os.path.basename(path)))
    logger.info(f"Discovered {len(found)} snapshots in '{input_dir}':")
    logger.info(f"  from {found[0]} to {found[-1]}")
    return found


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
    snapshot_files = collect_snapshot_files(input_dir, patterns=patterns)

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
    # a copy, not dataclasses.replace(): steps also set attributes that are not dataclass fields
    # (units, the band list of glass shells), and the writer needs them
    out = copy.copy(b0)
    out.fields = new_fields
    t0, t1 = getattr(b0, "time", None), getattr(b1, "time", None)
    if t0 is not None and t1 is not None:
        out.time = (1 - t) * t0 + t * t1
        if "time" in (getattr(b0, "extra", None) or {}):
            out.extra = dict(b0.extra, time=float(out.time))
    return out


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
    return dataclass_replace(h_before, levels=new_levels)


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
    missing_snapshot_numbers: Dict[int, int],
    interpolate_missing: bool = True,
    max_interp_gap: int = 3,
) -> Tuple[List[int], List[int]]:
    """
    Given the successfully-loaded data keyed by frame index (`good_data`) and
    the frames that are missing/failed (`missing_snapshot_numbers`:
    {frame: snapshot number}), interpolate short
    contiguous gaps and call `write_fn(data, frame_num)` for each filled frame.
    `field=None` interpolates every field.

    If `interpolate_missing` is False, no interpolation is attempted and every
    missing frame is reported as unfilled (write_fn is never called here).

    Returns (interpolated_frames, unfilled_frames).
    """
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


def _file_written(path: str, volume_format: str = "vdb") -> bool:
    """True when an earlier run wrote this file in the format this run needs (a volume listed as
    ``.vdb`` is an ``.npz`` in a viewer-only run)."""
    if not path.endswith(".vdb"):
        return os.path.exists(path)
    from .export.vdb import volume_files
    return volume_format in volume_files(path)


def _previous_records(output_dir: str, volume_format: str = "vdb") -> Dict[int, dict]:
    """Frames of an earlier run of this export whose files all exist (for resume)."""
    old = read_sequence_manifest(output_dir)
    done = {}
    for rec in (old or {}).get("frames", []):
        files = [os.path.join(output_dir, f) for f in rec.get("files", [])]
        if rec.get("interpolated") or not files or not all(_file_written(f, volume_format) for f in files):
            continue
        done[int(rec["frame"])] = dict(rec, files=files)
    return done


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
    volume_format: str = "vdb",
    every: int = 1,
    write_disk: bool = True,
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
    volume_format : "vdb" or "npz", the volume file ``resume`` needs a finished frame to have
    every    : process only every N-th snapshot, starting from the first (they keep their frame
               numbers). All are processed when missing snapshots have to be interpolated,
               because that needs their neighbours.

    Frame numbers are positions in the sorted snapshot list (plus `start_frame`),
    so a missing snapshot keeps its frame. Missing snapshots and snapshots that fail
    to load are filled by linear interpolation of their neighbours (`interp_field`,
    None = every field) when the gap is at most `max_interp_gap` long.

    Returns a summary dict: exports, interpolated_frames, unfilled_frames,
    failed_frames, missing_snapshot_numbers ({frame: snapshot number}),
    snapshot_count, irregular_gaps, output_dir, resumed_frames, every (1 when all were processed).
    """
    if write_disk:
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

    if every > 1 and interpolate_missing and _neighbours(missing):
        logger.info("Missing snapshots are interpolated from their neighbours, so every snapshot is processed.")
        every = 1
    if every > 1:
        present = [f for f, (num, path) in sorted(frames.items()) if path is not None]
        skipped = set(present) - set(present[::every])
        frames = {f: slot for f, slot in frames.items() if f not in skipped}
        logger.info(f"Processing 1 in {every} snapshots: {len(present) - len(skipped)} of {len(present)}")

    previous = _previous_records(output_dir, volume_format) if (resume and write_disk) else {}
    previous = {f: r for f, r in previous.items() if f in frames and frames[f][1] is not None}
    if previous:
        logger.info(f"Resuming: {len(previous)} frame(s) already written, skipped: {sorted(previous)}")
    parallel = workers is not None and workers > 1
    keep = _neighbours(missing) if interpolate_missing and not parallel else set()
    kept: Dict[int, object] = {}
    exports: List[dict] = list(previous.values())
    failed: Dict[int, int] = {}
    static = dict(manifest or {})
    memory = {"vdb_meta": {}, "vdb_arrays": {}, "objects": {}}

    def _rel(p):
        return os.path.relpath(os.path.abspath(p), os.path.abspath(output_dir)).replace(os.sep, "/")

    def _record(record, frame_num, interpolated, time):
        record = dict(record or {})
        mem = record.pop("_memory", None)
        if mem:
            for k in ("vdb_meta", "vdb_arrays", "objects"):
                for p, val in (mem.get(k) or {}).items():
                    memory[k][_rel(p)] = val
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
        if write_disk:
            write_sequence_manifest(output_dir, build_manifest(
                output_dir, {"exports": exports, "missing_snapshot_numbers": missing,
                             "failed_frames": sorted(failed), "irregular_gaps": slot_info["irregular_gaps"],
                             "snapshot_step": slot_info.get("step"), "every": every}, static, complete=False))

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
        "every": every,
    }
    if write_disk:
        result["manifest_path"] = write_sequence_manifest(output_dir, build_manifest(output_dir, result, static))
    else:
        result["manifest_path"] = None
        result["memory"] = memory
    return result
