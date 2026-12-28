"""
sequence.json, the record of one export folder: which frames, files, value ranges and versions.
The snapshot loop writes it after every frame; Blender and the web page read it.
"""

import datetime
import json
import logging
import os
import re
import subprocess
from typing import Optional

import numpy as np

logger = logging.getLogger("astrocanvas")

MANIFEST_NAME = "sequence.json"
MANIFEST_VERSION = 2


def manifest_path(folder: str) -> str:
    """``Output`` -> ``Output/sequence.json``"""
    return os.path.join(folder, MANIFEST_NAME)


def write_sequence_manifest(folder: str, manifest: dict) -> str:
    """Write ``folder/sequence.json`` atomically (readers never see half a file)."""
    os.makedirs(folder, exist_ok=True)
    path = manifest_path(folder)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(manifest, fh, indent=2)
    os.replace(tmp, path)
    return path


def read_sequence_manifest(folder: str, required: bool = False) -> Optional[dict]:
    """
    Read ``folder/sequence.json`` (or the file itself if a .json path is given).
    Returns None when there is none and required=False.

    Schema (version 2):
      astrocanvas_sequence : 2
      complete          : False while the export is still running
      object_name       : name of the run (pipeline "name")
      layers            : [{name, type, kind}] one per pipeline layer (kind: volume, surface, points)
      field_ranges      : {layer: {grid: [min, max]}} over all frames, as written (log10 if logged)
      emission_bands    : {volume object: read_emission_bands result}: the suggested bands
                          (automatic or as pipeline.json fixed them), with the finished "bands" list
      field, field_range: the same, when the run wrote exactly one grid
      snapshot_step     : spacing of the snapshot numbers
      frames  : [{frame, snapshot_number, source, time, interpolated,
                  files: [paths relative to folder],
                  facts: {layer: {ranges, core, vertices, count, ...}}}]   per-frame values
      streams : {name: {dir, format, frames}}: each stream is one numbered file sequence
                ``<dir>/<name>_NNNN.vdb`` (or .h5) that Blender plays on one object
      missing_snapshot_numbers, failed_frames, unfilled_frames, irregular_gaps
      context : values computed once for the run by setup plugins
      versions: {astrocanvas, astrocanvas_commit, python, numpy, yt, openvdb, ...}
      export  : {function, arguments (the whole pipeline), written}
    """
    path = folder if folder.lower().endswith(".json") else manifest_path(folder)
    if not os.path.exists(path):
        if required:
            raise FileNotFoundError(f"No {MANIFEST_NAME} in {folder}; export it again with AstroCanvas.")
        return None
    with open(path) as fh:
        meta = json.load(fh)
    if meta.get("astrocanvas_sequence") != MANIFEST_VERSION:
        logger.warning(f"  Warning: {path} has manifest version {meta.get('astrocanvas_sequence')}, expected {MANIFEST_VERSION}.")
    return meta


def _git_commit() -> Optional[str]:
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
        from ... import __version__       # the code that runs, installed or a clone
        v = {"astrocanvas": __version__, "astrocanvas_commit": _git_commit(),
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
    return {"function": function, "arguments": _json_safe(arguments)}


def build_manifest(output_dir: str, result: dict, static: Optional[dict] = None, complete: bool = True) -> dict:
    """
    The sequence.json content for an export_sequence result (see read_sequence_manifest).
    `static` adds or overrides top-level entries (object_name, objects, field_ranges, export, ...).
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
        "astrocanvas_sequence": MANIFEST_VERSION,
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
    if result.get("every", 1) > 1:
        manifest["every"] = result["every"]
    manifest.update(_json_safe(static or {}))
    manifest.setdefault("export", {})
    manifest["export"]["written"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    return manifest


def finish_manifest(output_dir: str, result: dict, static: dict) -> None:
    """Rewrite the manifest once the run knows the global ranges etc."""
    result["manifest_path"] = write_sequence_manifest(output_dir, build_manifest(output_dir, result, static))
