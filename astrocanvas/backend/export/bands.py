"""
Emission bands of a volume export: the levels, widths and colours that Blender and the web page draw.
Automatic from the value distributions in the sidecars, unless pipeline.json or blender.json set them.
"""

import os
from typing import Optional

from ..calculate.colormaps import get_cmap
from .manifest import read_sequence_manifest
from .vdb import read_vdb_metadata


def auto_emission_bands(distributions, count: int = 10) -> dict:
    """
    Automatic emission bands from the value distributions of a sequence (extra.distribution of
    its sidecars): ``count`` levels evenly spaced over 10%..90% of [lo, hi], where lo is the
    lowest 1st percentile and hi the highest maximum over all frames (so the dense core that
    forms late, in a tiny volume, still gets bands). width = 0.12 x the level spacing (0.09 dex
    for levels 0.75 dex apart), cmap_range = levels -/+ 0.3, amplitude base 0.003, slope 0.55.
    A field without "log" has units of its own (km/s, erg, ...), so nothing there is a fixed number:
    cmap_range = levels -/+ half a spacing, and every band has the same amplitude (slope 0).
    """
    lo = min(d["percentiles"]["1"] for d in distributions)
    hi = max(d["max"] for d in distributions)
    if not hi > lo:
        hi = lo + 1.0
    log = all(d.get("log", True) for d in distributions)
    if not log:
        sig = lambda x: float(f"{x:.4g}")
        step = 0.8 * (hi - lo) / max(count - 1, 1)
        levels = [sig(lo + 0.1 * (hi - lo) + i * step) for i in range(count)]
        return {"levels": levels, "width": sig(0.12 * step), "cmap": "turbo",
                "cmap_range": [sig(levels[0] - 0.5 * step), sig(levels[-1] + 0.5 * step)],
                "amplitude": {"base": 0.02, "slope": 0.0}}
    levels = [round(lo + (hi - lo) * (0.1 + 0.8 * i / max(count - 1, 1)), 3) for i in range(count)]
    step = (levels[-1] - levels[0]) / max(count - 1, 1) or 1.0
    return {"levels": levels, "width": round(0.12 * step, 4), "cmap": "turbo",
            "cmap_range": [round(levels[0] - 0.3, 3), round(levels[-1] + 0.3, 3)],
            "amplitude": {"base": 0.003, "slope": 0.55}}


def band_list(levels, width, amplitude, cmap, cmap_range, cmap_start=0.15) -> list:
    """
    The finished bands that Blender and the web viewer draw, one dict per level:
    {level, width, amplitude, color [r, g, b]}.

    amplitude = base x 10^(slope x (level - lowest level)): denser gas sits in much smaller
    regions, so a band at a higher log density needs more emission per unit length to be seen
    next to the large, diffuse outer layers (slope 0.55 balanced Star Formation).
    color = cmap at s + (1 - s) x (level - cmap_range[0]) / (cmap_range[1] - cmap_range[0]), where
    s = cmap_start: 0.15 leaves out the dark end of the map. The web page starts at 0 unless
    blender.json says otherwise; its export writes cmap_start, so both then draw the same colours.
    """
    cm = get_cmap(cmap)
    lo, hi = cmap_range
    c0 = min(levels)
    return [{"level": float(c), "width": float(width),
             "amplitude": float(amplitude["base"] * 10 ** (amplitude["slope"] * (c - c0))),
             "color": [round(v, 4) for v in cm(cmap_start + (1 - cmap_start) * (c - lo) / ((hi - lo) or 1.0))[:3]]}
            for c in levels]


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
    declared, dists = None, []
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
    out["auto"] = auto_keys
    out["object"] = obj
    if dists:
        out["data_range"] = [min(d["min"] for d in dists), max(d["max"] for d in dists)]
    return out
