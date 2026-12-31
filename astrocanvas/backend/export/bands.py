"""
Emission bands of a volume export: reads sidecar distributions and combines them with
pipeline.json / blender.json overrides using backend/calculate/bands.py.
"""

import os
from typing import Optional

from ..calculate.bands import auto_emission_bands, band_list
from .manifest import read_sequence_manifest
from .vdb import read_vdb_metadata


def read_emission_bands(folder: str, obj: Optional[str] = None, override: Optional[dict] = None) -> dict:
    """
    The emission bands Blender and the web viewer draw on a volume export, from its folder's
    sidecars. Each key comes from, first to last: ``override`` (the blender.json
    material), the object's "emission_bands" in pipeline.json (extra.emission_bands),
    then the automatic rule (auto_emission_bands) over every frame's extra.distribution.
    ``obj`` picks one export object by name (default: the first volume). The result has the
    settings (levels, width, cmap, cmap_range, amplitude {base, slope}), "bands": the finished
    list to draw (band_list), "auto": the keys that were computed automatically, and "object".
    The pipeline writes the result for every volume object into sequence.json "emission_bands".
    """
    manifest = read_sequence_manifest(folder, required=True)
    base = os.path.dirname(folder) if folder.lower().endswith(".json") else folder
    declared, dists, cmap = None, [], None
    for rec in manifest.get("frames", []):
        for f in rec.get("files", []):
            if not f.endswith(".vdb") or (obj is not None and not os.path.basename(f).startswith(obj)):
                continue
            extra = (read_vdb_metadata(os.path.join(base, f), required=False) or {}).get("extra") or {}
            if extra.get("layout") == "glass_bands":
                continue
            obj = obj or os.path.basename(os.path.dirname(f)).split("_level_")[0] or None
            if declared is None:
                declared = extra.get("emission_bands") or {}
                cmap = extra.get("cmap")
            if extra.get("distribution"):
                dists.append(extra["distribution"])
    given = dict(declared or {})
    for k, v in (override or {}).items():
        if k == "amplitude":
            given["amplitude"] = dict(given.get("amplitude", {}), **v)
        elif not k.startswith("_"):
            given[k] = v
    auto_keys = [k for k in ("levels", "width", "cmap", "cmap_range", "amplitude") if k not in given]
    if auto_keys and not dists:
        raise KeyError(f"No value distribution in the sidecars of {folder} to set {auto_keys} automatically; "
                       f"export again with this AstroCanvas, or give them in emission_bands.")
    auto = auto_emission_bands(dists, int(given.get("count", 10))) if dists else {}
    if cmap:
        auto["cmap"] = cmap
    out = {k: given.get(k, auto.get(k)) for k in ("levels", "width", "cmap")}
    out["amplitude"] = dict(auto.get("amplitude", {"base": 0.003, "slope": 0.55}), **given.get("amplitude", {}))
    out["levels"] = [float(x) for x in out["levels"]]
    linear = bool(dists) and not any(d.get("log", True) for d in dists)
    margin = 0.05 * (max(out["levels"]) - min(out["levels"])) if linear else 0.3
    out["cmap_range"] = (given.get("cmap_range") or (auto["cmap_range"] if linear and "levels" not in given else None)
                         or [min(out["levels"]) - margin, max(out["levels"]) + margin])
    out["bands"] = band_list(out["levels"], out["width"], out["amplitude"], out["cmap"], out["cmap_range"],
                             given.get("cmap_start", 0.15))
    if "cmap_start" in given:
        out["cmap_start"] = given["cmap_start"]
    elif cmap and out["cmap"] == cmap:
        out["cmap_start"] = 0.15             # its dark end does not show on the page's black background
    out["auto"] = auto_keys
    out["object"] = obj
    if dists:
        out["data_range"] = [min(d["min"] for d in dists), max(d["max"] for d in dists)]
    return out
