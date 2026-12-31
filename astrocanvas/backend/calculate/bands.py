"""
Emission-band calculation for volume exports: automatic level placement from value
distributions and the finished per-band list (level, width, amplitude, RGB colour) that
Blender and the web viewer draw.
"""

from .colormaps import get_cmap


# particle types that are dark matter: the GADGET family's PartType1 and codes that name it
DARK_MATTER_PTYPES = {"parttype1", "darkmatter", "dark_matter", "dm"}


def is_dark_matter(ptype) -> bool:
    return str(ptype).lower() in DARK_MATTER_PTYPES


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
