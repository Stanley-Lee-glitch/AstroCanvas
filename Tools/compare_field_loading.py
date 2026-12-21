#!/usr/bin/env python3
"""Compare old (BlockField) and new (LevelField) field loading and magnetic field lines on real data.

Measures three things on two consecutive simulation snapshots (--a and --b):
  1. Memory and time in fresh subprocesses (clean per-method peak RSS via RUSAGE_SELF):
     - density_only: load_volume(..., fields=[density], layout="levels")
     - all_fields:   load_volume(..., fields=<all 7 fields>, layout="levels")
     - old_blocks:   BlockField.load(a, velocity=True) if still present, else --baseline-metrics
  2. Field-line tracing and one tracking gap (a -> b) with LineTracker:
     per set: line counts, survived / merged / left / short, median seed displacement
     (disp_R, disp_cells), median flux-freezing mismatch (freeze_R), and |B| min/max.
  3. Line geometry agreement on snapshot 1 (in absolute code units):
     core position difference, per-line matched distance (old line -> nearest new line),
     and all-point KD-tree distance (old points -> nearest new point), each reported as
     median and 95th percentile in set radii R and in finest-level cells dx_finest.

Examples:
    python Tools/compare_field_loading.py \\
        --a Example/Star_Formation/Data/DiskForm.hydro.00003.athdf \\
        --b Example/Star_Formation/Data/DiskForm.hydro.00004.athdf \\
        --sets Example/Star_Formation/pipeline.json \\
        --baseline-dir Output_old_03_04 \\
        --baseline-metrics baseline_metrics.json \\
        --json comparison.json
"""

import argparse
import glob
import inspect
import json
import math
import os
import resource
import runpy
import subprocess
import sys
import time

import numpy as np


HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
BENCH_MARKER = "__COMPARE_BENCH_JSON__:"

DEFAULT_MAG_FIELDS = ["magnetic_field_x", "magnetic_field_y", "magnetic_field_z"]
DEFAULT_VEL_FIELDS = ["velocity_x", "velocity_y", "velocity_z"]


def _ensure_astrocanvas():
    """Make `import astrocanvas` work from a non-installed clone via local_import.py."""
    if "astrocanvas" not in sys.modules:
        local_import = os.path.join(REPO_ROOT, "local_import.py")
        if os.path.isfile(local_import):
            runpy.run_path(local_import)


def _maxrss_kb() -> float:
    """Peak resident set size of the current process in KiB."""
    rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return rss / 1024.0 if sys.platform == "darwin" else rss


def _has_block_field() -> bool:
    _ensure_astrocanvas()
    from astrocanvas.backend.calculate import field_lines
    return hasattr(field_lines, "BlockField")


def _as_list(val):
    if val is None:
        return []
    return list(val) if isinstance(val, (list, tuple)) else [val]


def _resolve_path(path: str) -> str:
    if os.path.exists(path):
        return os.path.abspath(path)
    candidate = os.path.join(REPO_ROOT, path)
    if os.path.exists(candidate):
        return os.path.abspath(candidate)
    return os.path.abspath(path)


def load_pipeline_spec(sets_path: str) -> dict:
    """Read loading and field_lines settings from a pipeline.json file."""
    resolved = _resolve_path(sets_path)
    with open(resolved, encoding="utf-8") as fh:
        cfg = json.load(fh)

    loading = cfg.get("loading") or {}
    vtype = loading.get("vtype", "gas")
    levels = loading.get("levels", None)
    yt_kwargs = loading.get("yt") or {}
    loading_fields = _as_list(loading.get("fields")) or ["density"]

    fl_step = None
    for step in cfg.get("calculation") or []:
        if step.get("op") == "field_lines":
            fl_step = step
            break
    if fl_step is None:
        raise ValueError(f"No 'field_lines' calculation step found in {resolved}")

    mag_fields = list(fl_step.get("magnetic_field") or DEFAULT_MAG_FIELDS)
    vel_fields = list(fl_step.get("velocity") or DEFAULT_VEL_FIELDS)
    rho_field = fl_step.get("density") or "density"

    all_fields = []
    for f in [*loading_fields, rho_field, *mag_fields, *vel_fields]:
        if f not in all_fields:
            all_fields.append(f)

    sets = [
        (
            s["name"],
            float(s["radius"]),
            s.get("centre", "origin"),
            int(s.get("seeds", 35)),
            float(s.get("dense_seeds", 0.3)),
            float(s.get("min_separation", 0.1)),
        )
        for s in (fl_step.get("sets") or [])
    ]
    if not sets:
        raise ValueError(f"The 'field_lines' step in {resolved} has no 'sets'.")

    lines_obj_name = "B_lines"
    for obj in (cfg.get("export") or {}).get("objects") or []:
        if obj.get("type") == "lines" and obj.get("name"):
            lines_obj_name = obj["name"]
            break

    return {
        "path": resolved,
        "vtype": vtype,
        "levels": levels,
        "yt_kwargs": yt_kwargs,
        "density": rho_field,
        "magnetic_field": mag_fields,
        "velocity": vel_fields,
        "all_fields": all_fields,
        "sets": sets,
        "steps_per_radius": int(fl_step.get("steps_per_radius", 150)),
        "points_per_line": int(fl_step.get("points_per_line", 96)),
        "track_separation": float(fl_step.get("track_separation", 0.3)),
        "seed": int(fl_step.get("seed", 1)),
        "lines_obj_name": lines_obj_name,
    }


# ---------------------------------------------------------------------------
# 1. Subprocess memory and time benchmarks
# ---------------------------------------------------------------------------

def _hierarchy_nbytes(hierarchy) -> int:
    total = 0
    for lvl in hierarchy.levels.values():
        for blk in lvl.blocks:
            for arr in blk.fields.values():
                if hasattr(arr, "nbytes"):
                    total += int(arr.nbytes)
    return total


def _run_bench_worker(method: str, snap_a: str, sets_path: str) -> None:
    """Subprocess entry point: load snapshot `snap_a` with `method` and emit JSON metrics."""
    _ensure_astrocanvas()
    spec = load_pipeline_spec(sets_path)

    import yt
    yt.set_log_level(40)

    obj = None
    array_bytes = None
    t0 = time.perf_counter()

    if method == "density_only":
        from astrocanvas.backend.load.volume_data import load_volume
        ds = yt.load(snap_a, **spec["yt_kwargs"])
        obj = load_volume(ds, vtype=spec["vtype"], fields=[spec["density"]],
                          levels=spec["levels"], layout="levels")
        array_bytes = _hierarchy_nbytes(obj)
    elif method == "all_fields":
        from astrocanvas.backend.load.volume_data import load_volume
        ds = yt.load(snap_a, **spec["yt_kwargs"])
        obj = load_volume(ds, vtype=spec["vtype"], fields=spec["all_fields"],
                          levels=spec["levels"], layout="levels")
        array_bytes = _hierarchy_nbytes(obj)
    elif method == "old_blocks":
        from astrocanvas.backend.calculate import field_lines
        if not hasattr(field_lines, "BlockField"):
            raise RuntimeError("BlockField is not available in backend.calculate.field_lines.")
        obj = field_lines.BlockField.load(snap_a, velocity=True)
        blocks = getattr(obj, "blocks", None)
        if blocks:
            array_bytes = sum(
                int(arr.nbytes)
                for b in blocks
                for arr in (b.get("data", {}) if isinstance(b, dict) else {}).values()
                if hasattr(arr, "nbytes")
            ) or None
    else:
        raise ValueError(f"Unknown benchmark method: {method!r}")

    wall_s = time.perf_counter() - t0
    maxrss_kb = _maxrss_kb()
    # Keep obj alive until after maxrss_kb is recorded.
    _ = obj

    payload = {
        "method": method,
        "source": "subprocess",
        "wall_s": wall_s,
        "maxrss_kb": maxrss_kb,
        "maxrss_mb": maxrss_kb / 1024.0,
        "array_mb": (array_bytes / (1024.0 * 1024.0)) if array_bytes is not None else None,
    }
    print(BENCH_MARKER + json.dumps(payload), flush=True)


def _invoke_bench_subprocess(method: str, snap_a: str, sets_path: str) -> dict:
    cmd = [
        sys.executable,
        os.path.abspath(__file__),
        "--_bench", method,
        "--a", snap_a,
        "--b", snap_a,
        "--sets", sets_path,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Benchmark subprocess for {method!r} failed (exit {proc.returncode}):\n"
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(BENCH_MARKER):
            return json.loads(line[len(BENCH_MARKER):])
    raise RuntimeError(
        f"Benchmark subprocess for {method!r} did not produce metrics.\n"
        f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    )


def _load_baseline_metrics(path: str) -> dict:
    """Read saved old_blocks load wall time and maxrss_kb from a JSON file."""
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)

    node = raw
    if isinstance(node, dict) and isinstance(node.get("memory_time"), dict) and "old_blocks" in node["memory_time"]:
        node = node["memory_time"]["old_blocks"]
    elif isinstance(node, dict) and isinstance(node.get("old_blocks"), dict):
        node = node["old_blocks"]

    if not isinstance(node, dict):
        raise ValueError(f"Could not parse old_blocks metrics from {path}")

    wall_s = None
    for k in ("wall_s", "wall_time_s", "wall_seconds", "time_s", "elapsed_s"):
        if node.get(k) is not None:
            wall_s = float(node[k])
            break

    maxrss_kb = None
    for k in ("maxrss_kb", "rss_kb", "ru_maxrss"):
        if node.get(k) is not None:
            maxrss_kb = float(node[k])
            break
    if maxrss_kb is None:
        for k in ("maxrss_mb", "rss_mb"):
            if node.get(k) is not None:
                maxrss_kb = float(node[k]) * 1024.0
                break

    return {
        "method": "old_blocks",
        "source": f"baseline_metrics ({os.path.basename(path)})",
        "wall_s": wall_s,
        "maxrss_kb": maxrss_kb,
        "maxrss_mb": (maxrss_kb / 1024.0) if maxrss_kb is not None else None,
        "array_mb": float(node["array_mb"]) if node.get("array_mb") is not None else None,
    }


def run_memory_time_benchmarks(snap_a: str, spec: dict, baseline_metrics_path: str = None) -> dict:
    results = {}
    results["density_only"] = _invoke_bench_subprocess("density_only", snap_a, spec["path"])
    results["all_fields"] = _invoke_bench_subprocess("all_fields", snap_a, spec["path"])

    if _has_block_field():
        results["old_blocks"] = _invoke_bench_subprocess("old_blocks", snap_a, spec["path"])
    elif baseline_metrics_path:
        results["old_blocks"] = _load_baseline_metrics(baseline_metrics_path)
    else:
        results["old_blocks"] = None
    return results


# ---------------------------------------------------------------------------
# 2. Lines & tracking gap (snapshot a -> snapshot b)
# ---------------------------------------------------------------------------

def _load_level_field(path: str, spec: dict):
    _ensure_astrocanvas()
    import yt
    yt.set_log_level(40)
    from astrocanvas.backend.load.volume_data import load_volume
    from astrocanvas.backend.calculate.field_lines import LevelField

    ds = yt.load(path, **spec["yt_kwargs"])
    hierarchy = load_volume(ds, vtype=spec["vtype"], fields=spec["all_fields"],
                            levels=spec["levels"], layout="levels")
    hierarchy.time = float(ds.current_time.to("code_time").value)
    return LevelField(hierarchy, spec["magnetic_field"], spec["velocity"],
                      spec["density"], time=hierarchy.time)


def _gap_rows_by_set(gap) -> dict:
    if not gap:
        return {}
    _ensure_astrocanvas()
    from astrocanvas.backend.calculate.field_lines import gap_report
    return {row["set"]: row for row in gap_report([gap])}


def _run_new_tracker(snap_a: str, snap_b: str, spec: dict) -> dict:
    _ensure_astrocanvas()
    from astrocanvas.backend.calculate.field_lines import LineTracker

    F_a = _load_level_field(snap_a, spec)
    F_b = _load_level_field(snap_b, spec)
    dx_finest = float(np.min(F_a.grids[0]["dx"]))
    finest_level = int(F_a.levels[0])

    tracker = LineTracker(
        spec["sets"],
        steps_per_radius=spec["steps_per_radius"],
        seed=spec["seed"],
        npts=spec["points_per_line"],
        old_sep=spec["track_separation"],
        log=lambda _msg: None,
    )
    fr_a, _ = tracker.step(F_a, label=os.path.basename(snap_a))
    fr_b, gap_b = tracker.step(F_b, label=os.path.basename(snap_b))
    return {
        "source": "LevelField",
        "frame_a": fr_a,
        "frame_b": fr_b,
        "gaps": _gap_rows_by_set(gap_b),
        "dx_finest": dx_finest,
        "finest_level": finest_level,
    }


def _find_baseline_line_files(baseline_dir: str, preferred_name: str) -> tuple:
    """Return (obj_name, {frame_idx: h5_path}) inside baseline_dir."""
    _ensure_astrocanvas()
    from astrocanvas.backend.export.lines import frame_files

    candidates = []
    for name in (preferred_name, "B_lines"):
        if name and name not in candidates:
            candidates.append(name)
    for sub in sorted(glob.glob(os.path.join(baseline_dir, "*"))):
        if os.path.isdir(sub):
            bn = os.path.basename(sub)
            if bn not in candidates:
                candidates.append(bn)

    for name in candidates:
        files = frame_files(baseline_dir, name)
        if files:
            return name, files
    raise FileNotFoundError(
        f"No field-line HDF5 files (<name>/<name>_NNNN.h5) found in baseline directory {baseline_dir}"
    )


def _read_sequence_gaps(baseline_dir: str, obj_name: str, frame_key: int) -> dict:
    """Extract per-set gap dicts for frame_key from sequence.json, if present."""
    seq_path = os.path.join(baseline_dir, "sequence.json")
    if not os.path.isfile(seq_path):
        return {}
    with open(seq_path, encoding="utf-8") as fh:
        seq = json.load(fh)
    frames = seq.get("frames") or []
    entry = None
    for f in frames:
        if f.get("frame") == frame_key:
            entry = f
            break
    if entry is None and len(frames) >= 2:
        entry = frames[1]
    if not entry:
        return {}
    sets_facts = ((entry.get("facts") or {}).get(obj_name) or {}).get("sets") or {}
    return {sname: sdata["gap"] for sname, sdata in sets_facts.items() if isinstance(sdata, dict) and sdata.get("gap")}


def _load_old_results(snap_a: str, snap_b: str, spec: dict, baseline_dir: str = None):
    """Load old baseline lines and gap stats from --baseline-dir or live BlockField."""
    _ensure_astrocanvas()
    if baseline_dir:
        from astrocanvas.backend.export.lines import read_frame

        obj_name, files = _find_baseline_line_files(baseline_dir, spec["lines_obj_name"])
        keys = sorted(files)
        if len(keys) < 2:
            raise ValueError(f"Need at least 2 frames in {baseline_dir}/{obj_name}; found {len(keys)}.")
        fr_a = read_frame(files[keys[0]])
        fr_b = read_frame(files[keys[1]])

        gaps = {}
        seq_gaps = _read_sequence_gaps(baseline_dir, obj_name, keys[1])
        for sname, sdata in fr_b["sets"].items():
            g = sdata.get("gap") or seq_gaps.get(sname)
            if g:
                gaps[sname] = dict(g)
        for sname, g in seq_gaps.items():
            gaps.setdefault(sname, dict(g))

        return {
            "source": f"baseline_dir ({os.path.basename(os.path.normpath(baseline_dir))})",
            "frame_a": fr_a,
            "frame_b": fr_b,
            "gaps": gaps,
        }

    if _has_block_field():
        from astrocanvas.backend.calculate.field_lines import BlockField, LineTracker

        tracker = LineTracker(
            spec["sets"],
            steps_per_radius=spec["steps_per_radius"],
            seed=spec["seed"],
            npts=spec["points_per_line"],
            old_sep=spec["track_separation"],
            log=lambda _msg: None,
        )
        params = list(inspect.signature(tracker.step).parameters)
        if params and params[0] == "path":
            fr_a, _ = tracker.step(snap_a)
            fr_b, gap_b = tracker.step(snap_b)
        else:
            B_a = BlockField.load(snap_a, velocity=True)
            B_b = BlockField.load(snap_b, velocity=True)
            fr_a, _ = tracker.step(B_a)
            fr_b, gap_b = tracker.step(B_b)
        return {
            "source": "BlockField",
            "frame_a": fr_a,
            "frame_b": fr_b,
            "gaps": _gap_rows_by_set(gap_b),
        }

    return None


def _unpack_set_lines(sdata: dict):
    """Return (lines_abs_list, bmag_1d, centre, R) for either read_frame or LineTracker output."""
    centre = np.asarray(sdata["centre"], dtype=np.float64)
    R = float(sdata["R"])
    bmag = np.asarray(sdata["bmag"], dtype=np.float64).ravel()

    if "offsets" in sdata:
        offsets = np.asarray(sdata["offsets"], dtype=np.int64)
        pts = np.asarray(sdata["points"], dtype=np.float64).reshape(-1, 3)
        lines_rel = [pts[offsets[i]:offsets[i + 1]] for i in range(len(offsets) - 1)]
    else:
        pts3 = np.asarray(sdata["points"], dtype=np.float64)
        if pts3.ndim == 3:
            lines_rel = [pts3[i] for i in range(len(pts3))]
        else:
            lines_rel = []

    lines_abs = [centre + R * L for L in lines_rel]
    return lines_abs, bmag, centre, R


def _summarize_set_tracking(run_data: dict, sname: str):
    if run_data is None:
        return None
    sa = run_data["frame_a"]["sets"].get(sname)
    sb = run_data["frame_b"]["sets"].get(sname)
    if sa is None and sb is None:
        return None

    lines_a, bmag_a, centre_a, R = _unpack_set_lines(sa) if sa is not None else ([], np.zeros(0), None, float("nan"))
    lines_b, bmag_b, _, _ = _unpack_set_lines(sb) if sb is not None else ([], np.zeros(0), None, R)
    bmag_both = np.concatenate([bmag_a, bmag_b]) if (len(bmag_a) or len(bmag_b)) else np.zeros(0)

    g = run_data["gaps"].get(sname) or {}
    carried = g.get("carried")
    survived = g.get("survived")
    left = g.get("left")
    short = g.get("short")
    merged = g.get("merged")
    if merged is None and all(v is not None for v in (carried, survived, left, short)):
        merged = int(carried) - int(left) - int(short) - int(survived)

    return {
        "n_snap1": len(lines_a),
        "n_snap2": len(lines_b),
        "carried": int(carried) if carried is not None else None,
        "survived": int(survived) if survived is not None else None,
        "merged": int(merged) if merged is not None else None,
        "left": int(left) if left is not None else None,
        "short": int(short) if short is not None else None,
        "disp_R": float(g["disp_R"]) if g.get("disp_R") is not None else None,
        "rel_R": float(g["rel_R"]) if g.get("rel_R") is not None else None,
        "disp_cells": float(g["disp_cells"]) if g.get("disp_cells") is not None else None,
        "dv": float(g["dv"]) if g.get("dv") is not None else None,
        "freeze_R": float(g["freeze_R"]) if g.get("freeze_R") is not None else None,
        "bmag_min_snap1": float(np.min(bmag_a)) if len(bmag_a) else None,
        "bmag_max_snap1": float(np.max(bmag_a)) if len(bmag_a) else None,
        "bmag_med_snap1": float(np.median(bmag_a)) if len(bmag_a) else None,
        "bmag_min_all": float(np.min(bmag_both)) if len(bmag_both) else None,
        "bmag_max_all": float(np.max(bmag_both)) if len(bmag_both) else None,
        "bmag_p05_all": float(np.percentile(bmag_both, 5)) if len(bmag_both) else None,
        "bmag_p99_all": float(np.percentile(bmag_both, 99)) if len(bmag_both) else None,
        "centre_snap1": centre_a.tolist() if centre_a is not None else None,
        "R": float(R),
    }


# ---------------------------------------------------------------------------
# 3. Line agreement on snapshot 1
# ---------------------------------------------------------------------------

def _distance_stats(dists: np.ndarray, R: float, dx_finest: float) -> dict:
    med = float(np.median(dists))
    p95 = float(np.percentile(dists, 95))
    return {
        "median_code": med,
        "p95_code": p95,
        "median_R": med / R if R > 0 else float("nan"),
        "p95_R": p95 / R if R > 0 else float("nan"),
        "median_cells": med / dx_finest if dx_finest > 0 else float("nan"),
        "p95_cells": p95 / dx_finest if dx_finest > 0 else float("nan"),
    }


def compute_line_agreement_snap1(old_run: dict, new_run: dict, set_names: list) -> dict:
    """Compare old vs new snapshot-1 field lines in absolute code units."""
    from scipy.spatial import cKDTree

    dx_finest = float(new_run["dx_finest"])
    core_old_1 = np.asarray(old_run["frame_a"]["core"], dtype=np.float64)
    core_new_1 = np.asarray(new_run["frame_a"]["core"], dtype=np.float64)
    dcore_1 = float(np.linalg.norm(core_new_1 - core_old_1))

    core_old_2 = np.asarray(old_run["frame_b"]["core"], dtype=np.float64)
    core_new_2 = np.asarray(new_run["frame_b"]["core"], dtype=np.float64)
    dcore_2 = float(np.linalg.norm(core_new_2 - core_old_2))

    per_set = {}
    for sname in set_names:
        sa_old = old_run["frame_a"]["sets"].get(sname)
        sa_new = new_run["frame_a"]["sets"].get(sname)
        if sa_old is None or sa_new is None:
            per_set[sname] = None
            continue

        old_lines, _, old_c, R_old = _unpack_set_lines(sa_old)
        new_lines, _, new_c, R_new = _unpack_set_lines(sa_new)
        R = R_new
        dcentre = float(np.linalg.norm(new_c - old_c))

        if not old_lines or not new_lines:
            per_set[sname] = {
                "n_old": len(old_lines),
                "n_new": len(new_lines),
                "R": R,
                "dx_finest": dx_finest,
                "centre_diff_code": dcentre,
                "centre_diff_cells": dcentre / dx_finest if dx_finest > 0 else float("nan"),
                "matched_line": None,
                "all_points": None,
            }
            continue

        # 1) Per-line matched distance: match each old line to its closest new line
        #    using symmetric median point-to-line distance, then collect all point
        #    distances from each old line to its matched new line.
        new_trees = [cKDTree(L) for L in new_lines]
        matched_pts_dists = []
        per_line_medians = []
        for L_old in old_lines:
            old_tree = cKDTree(L_old)
            best_score = float("inf")
            best_dists = None
            for L_new, nt in zip(new_lines, new_trees):
                d_on = nt.query(L_old)[0]
                d_no = old_tree.query(L_new)[0]
                score = 0.5 * (float(np.median(d_on)) + float(np.median(d_no)))
                if score < best_score:
                    best_score = score
                    best_dists = d_on
            matched_pts_dists.append(best_dists)
            per_line_medians.append(float(np.median(best_dists)))

        matched_all = np.concatenate(matched_pts_dists)
        matched_stats = _distance_stats(matched_all, R, dx_finest)
        matched_stats["per_line_median_of_medians_cells"] = float(np.median(per_line_medians)) / dx_finest

        # 2) All-point KD-tree distance: every old point -> nearest point across all new lines.
        all_old_pts = np.vstack(old_lines)
        all_new_pts = np.vstack(new_lines)
        d_all = cKDTree(all_new_pts).query(all_old_pts)[0]
        all_stats = _distance_stats(d_all, R, dx_finest)

        per_set[sname] = {
            "n_old": len(old_lines),
            "n_new": len(new_lines),
            "R": R,
            "dx_finest": dx_finest,
            "centre_diff_code": dcentre,
            "centre_diff_cells": dcentre / dx_finest if dx_finest > 0 else float("nan"),
            "matched_line": matched_stats,
            "all_points": all_stats,
        }

    return {
        "dx_finest": dx_finest,
        "finest_level": new_run["finest_level"],
        "core_diff_snap1": {
            "old": core_old_1.tolist(),
            "new": core_new_1.tolist(),
            "diff_code": dcore_1,
            "diff_cells": dcore_1 / dx_finest if dx_finest > 0 else float("nan"),
        },
        "core_diff_snap2": {
            "old": core_old_2.tolist(),
            "new": core_new_2.tolist(),
            "diff_code": dcore_2,
            "diff_cells": dcore_2 / dx_finest if dx_finest > 0 else float("nan"),
        },
        "sets": per_set,
    }


# ---------------------------------------------------------------------------
# Formatting and JSON helpers
# ---------------------------------------------------------------------------

def _fmt(val, fmt=".4g", na="N/A"):
    if val is None:
        return na
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return na
    return format(val, fmt)


def _fmt_int(val, na="N/A"):
    return na if val is None else str(int(val))


def _json_clean(obj):
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        v = float(obj)
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(obj, np.ndarray):
        return _json_clean(obj.tolist())
    if isinstance(obj, dict):
        return {str(k): _json_clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_clean(v) for v in obj]
    return str(obj)


def _print_section(title: str):
    bar = "=" * 78
    print(f"\n{bar}\n{title}\n{bar}")


def print_memory_time_report(mem_time: dict):
    _print_section("1. Memory and Time (snapshot 1, fresh subprocess per method)")
    header = f"{'Method':<14} {'Wall (s)':>10} {'Peak RSS (MiB)':>16} {'Peak RSS (KiB)':>16} {'Arrays (MiB)':>14}  Source"
    print(header)
    print("-" * len(header))
    for key in ("density_only", "all_fields", "old_blocks"):
        rec = mem_time.get(key)
        if rec is None:
            print(f"{key:<14} {'N/A':>10} {'N/A':>16} {'N/A':>16} {'N/A':>14}  (BlockField removed; pass --baseline-metrics)")
        else:
            print(
                f"{key:<14} "
                f"{_fmt(rec.get('wall_s'), '.2f'):>10} "
                f"{_fmt(rec.get('maxrss_mb'), '.1f'):>16} "
                f"{_fmt(rec.get('maxrss_kb'), '.0f'):>16} "
                f"{_fmt(rec.get('array_mb'), '.1f'):>14}  "
                f"{rec.get('source', '')}"
            )

    d = mem_time.get("density_only")
    a = mem_time.get("all_fields")
    o = mem_time.get("old_blocks")
    if d and a and d.get("wall_s") and d.get("maxrss_kb"):
        print(
            f"\nRatio all_fields / density_only: "
            f"wall={a['wall_s'] / d['wall_s']:.2f}x, "
            f"peak_rss={a['maxrss_kb'] / d['maxrss_kb']:.2f}x "
            f"(+{a['maxrss_mb'] - d['maxrss_mb']:.1f} MiB)"
        )
    if o and a and o.get("wall_s") and o.get("maxrss_kb"):
        print(
            f"Ratio all_fields / old_blocks:   "
            f"wall={a['wall_s'] / o['wall_s']:.2f}x, "
            f"peak_rss={a['maxrss_kb'] / o['maxrss_kb']:.2f}x "
            f"({a['maxrss_mb'] - o['maxrss_mb']:+.1f} MiB)"
        )


def print_tracking_report(set_names: list, tracking_sets: dict, old_source: str, new_run: dict, old_run):
    _print_section("2. Field Lines & Tracking Gap (snapshot 1 -> snapshot 2)")
    t0_new = new_run["frame_a"]["time"]
    t1_new = new_run["frame_b"]["time"]
    print(f"New source: {new_run['source']}  (t1={t0_new:.6g}, t2={t1_new:.6g}, dt={t1_new - t0_new:.6g})")
    if old_run is not None:
        t0_old = old_run["frame_a"]["time"]
        t1_old = old_run["frame_b"]["time"]
        print(f"Old source: {old_source}  (t1={t0_old:.6g}, t2={t1_old:.6g}, dt={t1_old - t0_old:.6g})")
        if abs(t0_new - t0_old) > 1e-6 * max(1.0, abs(t0_new)) or abs(t1_new - t1_old) > 1e-6 * max(1.0, abs(t1_new)):
            print("WARNING: baseline snapshot times differ from new snapshot times!")
    else:
        print("Old source: N/A (BlockField removed; pass --baseline-dir PATH to compare)")

    h1 = (f"\n{'Set':<10} {'Side':<5} {'Snap1':>6} {'Snap2':>6} {'Carried':>8} "
          f"{'Surv':>6} {'Merged':>7} {'Left':>6} {'Short':>6}")
    print(h1)
    print("-" * len(h1.lstrip()))
    for sname in set_names:
        pair = tracking_sets[sname]
        for label, key in (("old", "old"), ("new", "new")):
            s = pair.get(key)
            if s is None:
                continue
            print(
                f"{sname:<10} {label:<5} "
                f"{_fmt_int(s['n_snap1']):>6} {_fmt_int(s['n_snap2']):>6} "
                f"{_fmt_int(s['carried']):>8} {_fmt_int(s['survived']):>6} "
                f"{_fmt_int(s['merged']):>7} {_fmt_int(s['left']):>6} {_fmt_int(s['short']):>6}"
            )

    h2 = (f"\n{'Set':<10} {'Side':<5} {'disp_R':>9} {'disp_cells':>11} {'freeze_R':>10} "
          f"{'|B| min':>11} {'|B| max':>11} {'|B| med':>11}")
    print(h2)
    print("-" * len(h2.lstrip()))
    for sname in set_names:
        pair = tracking_sets[sname]
        for label, key in (("old", "old"), ("new", "new")):
            s = pair.get(key)
            if s is None:
                continue
            print(
                f"{sname:<10} {label:<5} "
                f"{_fmt(s['disp_R'], '.4f'):>9} {_fmt(s['disp_cells'], '.2f'):>11} "
                f"{_fmt(s['freeze_R'], '.4f'):>10} "
                f"{_fmt(s['bmag_min_snap1'], '.4g'):>11} "
                f"{_fmt(s['bmag_max_snap1'], '.4g'):>11} "
                f"{_fmt(s['bmag_med_snap1'], '.4g'):>11}"
            )
        so, sn = pair.get("old"), pair.get("new")
        if so and sn and so.get("bmag_med_snap1") and sn.get("bmag_med_snap1"):
            r_min = (sn["bmag_min_snap1"] / so["bmag_min_snap1"]) if so["bmag_min_snap1"] else float("nan")
            r_max = (sn["bmag_max_snap1"] / so["bmag_max_snap1"]) if so["bmag_max_snap1"] else float("nan")
            r_med = sn["bmag_med_snap1"] / so["bmag_med_snap1"]
            print(f"{'':<10} {'n/o':<5} {'':>32} {_fmt(r_min, '.4f'):>11} {_fmt(r_max, '.4f'):>11} {_fmt(r_med, '.4f'):>11}")


def print_agreement_report(agreement: dict, set_names: list):
    _print_section("3. Line Agreement on Snapshot 1 (absolute code units)")
    if agreement is None:
        print("Skipped (no old baseline available; pass --baseline-dir PATH).")
        return

    dx = agreement["dx_finest"]
    c1 = agreement["core_diff_snap1"]
    c2 = agreement["core_diff_snap2"]
    print(f"Finest level: L={agreement['finest_level']}, dx_finest = {dx:.6g} code units")
    print(
        f"Core diff (snap 1): |core_new - core_old| = {c1['diff_code']:.6g} code units "
        f"({c1['diff_cells']:.3f} finest cells)"
    )
    print(
        f"  old={np.round(c1['old'], 6).tolist()}  new={np.round(c1['new'], 6).tolist()}"
    )
    print(
        f"Core diff (snap 2): |core_new - core_old| = {c2['diff_code']:.6g} code units "
        f"({c2['diff_cells']:.3f} finest cells)"
    )

    header = (
        f"\n{'Set':<10} {'n_old/new':>9}  "
        f"{'Match med (R / cells)':>22} {'Match p95 (R / cells)':>22}  "
        f"{'AllPt med (R / cells)':>22} {'AllPt p95 (R / cells)':>22}"
    )
    print(header)
    print("-" * len(header.lstrip()))
    for sname in set_names:
        rec = agreement["sets"].get(sname)
        if rec is None or rec.get("matched_line") is None:
            print(f"{sname:<10} {'N/A':>9}")
            continue
        m = rec["matched_line"]
        a = rec["all_points"]
        counts = f"{rec['n_old']}/{rec['n_new']}"
        m_med = f"{m['median_R']:.4f} / {m['median_cells']:.2f}"
        m_p95 = f"{m['p95_R']:.4f} / {m['p95_cells']:.2f}"
        a_med = f"{a['median_R']:.4f} / {a['median_cells']:.2f}"
        a_p95 = f"{a['p95_R']:.4f} / {a['p95_cells']:.2f}"
        print(f"{sname:<10} {counts:>9}  {m_med:>22} {m_p95:>22}  {a_med:>22} {a_p95:>22}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Compare old (BlockField) vs new (LevelField) field loading, tracking, and line agreement."
    )
    p.add_argument("--a", required=True, help="Path to snapshot 1")
    p.add_argument("--b", required=True, help="Path to snapshot 2")
    p.add_argument(
        "--sets",
        default="Example/Star_Formation/pipeline.json",
        help="Path to pipeline.json containing loading and field_lines settings "
             "(default: Example/Star_Formation/pipeline.json)",
    )
    p.add_argument(
        "--baseline-dir",
        default=None,
        help="Optional saved old baseline output directory (e.g. Output_old_03_04) containing "
             "B_lines/B_lines_0000.h5, B_lines/B_lines_0001.h5, and sequence.json",
    )
    p.add_argument(
        "--baseline-metrics",
        default=None,
        help="Optional JSON file with saved old_blocks load wall_s and maxrss_kb "
             "(used when BlockField is no longer present)",
    )
    p.add_argument(
        "--json",
        dest="json_out",
        default=None,
        help="Optional output path to write the structured comparison summary as JSON",
    )
    p.add_argument("--_bench", dest="bench_method", default=None, help=argparse.SUPPRESS)
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)

    if args.bench_method:
        _run_bench_worker(args.bench_method, os.path.abspath(args.a), args.sets)
        return 0

    snap_a = _resolve_path(args.a)
    snap_b = _resolve_path(args.b)
    spec = load_pipeline_spec(args.sets)
    baseline_dir = _resolve_path(args.baseline_dir) if args.baseline_dir else None
    baseline_metrics = _resolve_path(args.baseline_metrics) if args.baseline_metrics else None

    print(f"Snapshot 1 (--a): {snap_a}")
    print(f"Snapshot 2 (--b): {snap_b}")
    print(f"Pipeline config:  {spec['path']}")
    print(f"Loaded fields:    vtype={spec['vtype']!r}, fields={spec['all_fields']}")

    # 1. Memory and time
    mem_time = run_memory_time_benchmarks(snap_a, spec, baseline_metrics_path=baseline_metrics)
    print_memory_time_report(mem_time)

    # 2. Lines & tracking gap
    new_run = _run_new_tracker(snap_a, snap_b, spec)
    old_run = _load_old_results(snap_a, snap_b, spec, baseline_dir=baseline_dir)

    set_names = [s[0] for s in spec["sets"]]
    for run in (old_run, new_run):
        if run:
            for sname in run["frame_a"]["sets"]:
                if sname not in set_names:
                    set_names.append(sname)

    tracking_sets = {
        sname: {
            "old": _summarize_set_tracking(old_run, sname),
            "new": _summarize_set_tracking(new_run, sname),
        }
        for sname in set_names
    }
    print_tracking_report(set_names, tracking_sets, old_run["source"] if old_run else None, new_run, old_run)

    # 3. Line agreement on snapshot 1
    agreement = compute_line_agreement_snap1(old_run, new_run, set_names) if old_run is not None else None
    print_agreement_report(agreement, set_names)

    if args.json_out:
        summary = {
            "snapshots": {
                "a": snap_a,
                "b": snap_b,
                "sets_config": spec["path"],
                "vtype": spec["vtype"],
                "fields": spec["all_fields"],
                "dx_finest": new_run["dx_finest"],
                "finest_level": new_run["finest_level"],
            },
            "memory_time": mem_time,
            "tracking": {
                "new_source": new_run["source"],
                "old_source": old_run["source"] if old_run else None,
                "sets": tracking_sets,
            },
            "line_agreement_snap1": agreement,
        }
        out_path = os.path.abspath(args.json_out)
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(_json_clean(summary), fh, indent=2)
        print(f"\nWrote JSON summary to {out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
