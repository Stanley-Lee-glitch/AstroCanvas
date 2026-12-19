"""
Planet Impact plugin for astrocanvas run (named in pipeline.json under "plugins").

This file only does the calculations. What is written each frame, and from which
field, is declared in pipeline.json:

  calculation (one ordered list, run on every snapshot)
    phase_fields (backend/plugin/aneos_phase.py)  material state of every particle from the ANEOS tables
    impact_center (once: true)  first snapshot only: box centred on the target body, density unit in g/cm3
    impact_fields               per particle: condensed and vapour mass, log T, spray, ...
    deposit (built in)          those fields onto the "planet" and "gas" grids
    gas_temperature             log T of the gas grid, 3 (1000 K) where it is empty
    debris                      condensed particles outside the surface
    isosurface (built in)       the planet surface: condensed density 1 g/cm3, with logT, melt,
                                vapour_fraction sampled at its vertices
  export objects (one file each per frame)
    volume "Impact_gas"         grids vapour, spray, logT              -> Impact_gas/Impact_gas_NNNN.vdb
    surface "Impact_surface"    the isosurface mesh                    -> Impact_surface/Impact_surface_NNNN.h5
    particles "Impact_debris"   debris particles                       -> Impact_debris/Impact_debris_NNNN.h5
"""
import numpy as np
from scipy.ndimage import map_coordinates

from astrocanvas import register


@register("op", "impact_center")
def impact_center(first, options, context):
    """
    One fixed box for the whole sequence, centred on the target body at the first snapshot
    (the mass-weighted centre of its solid particles). The target barely moves in this run,
    so the camera can stay put; no per-frame recentring. Also the density unit in g/cm3.
    Run it with "once": true: its results go into the context for the later steps.
    """
    solid = first["phase_state"] == 0
    center = np.average(first.coordinates[solid], axis=0, weights=first.masses[solid])
    units = first.units
    rho_cgs = float(np.asarray(units["mass"][0])) / float(np.asarray(units["length"][0])) ** 3
    return {"impact_center": center.tolist(), "density_unit_cgs": rho_cgs}


impact_center.options = {}


@register("op", "impact_fields")
def impact_fields(p, o, context):
    """Per-particle fields for the grids and the debris (each state goes where it renders best)."""
    m = p.masses.astype(np.float32)
    fv = np.nan_to_num(np.asarray(p["vapour_fraction"], dtype=np.float32))
    T = np.nan_to_num(p["temperature"], nan=1e3)
    melt = np.asarray(p["melt_fraction"], dtype=np.float32)
    lo, hi = o["fluid_T"]
    return {
        "m_cond": m * (1 - fv),                    # condensed mass -> surface
        "m_vap": m * fv,                           # vapour mass -> gas
        "logT": np.log10(T).astype(np.float32),
        "melt": melt, "fv": fv,
        # low-density condensed material also goes into the spray haze
        "spray": p.densities * context["density_unit_cgs"] < o["spray_density"],
        # debris fields (not "temperature"/"velocity": Cycles reserves those names for volumes /
        # motion blur; not "radius": taken by Mesh to Points)
        "T_K": T.astype(np.float32),
        "vel": np.asarray(p["Velocities"]).astype(np.float32),            # code length / code time
        "kernel": p.smoothing_lengths.astype(np.float32),
        # how runny the material is (0 solid .. 1 hot melt): silicate melt viscosity drops steeply
        # with temperature, so near the solidus it stays blobby and only hot melt pulls into filaments
        "fluidity": (melt * np.clip((T - lo) / (hi - lo), 0.15, 1.0)).astype(np.float32),
        "pid": np.asarray(p["ParticleIDs"]).astype(np.float32),           # stable fragments per particle
    }


impact_fields.options = {
    "spray_density": 1.0,          # g/cm3: condensed particles below this also go into the spray haze
    "fluid_T": [2000.0, 5000.0],   # K: debris fluidity ramps from blobby to stringy
}


@register("op", "gas_temperature")
def gas_temperature(p, o, context):
    """log T on the gas grid where there is any material, 3 (1000 K) elsewhere."""
    gas, planet = p.grids["gas"], p.grids["planet"]
    occupied = (gas.fields["vapour"] + gas.fields["spray"] + planet.fields["condensed"]) > 1e-6
    return {"gas/logT": np.where(occupied, gas.fields["logT"], 3.0)}


gas_temperature.options = {}


@register("op", "debris")
def debris(p, o, context):
    """Condensed particles that are not inside the surface (also those outside the box)."""
    g = p.grids["planet"]
    cell = (g.right_edge - g.left_edge) / g.fields["condensed"].shape
    x = p.coordinates - np.asarray(g.box["center"])
    local = map_coordinates(g.fields["condensed"], ((x - g.left_edge) / cell - 0.5).T,
                            order=1, mode="constant", cval=0.0)
    return {"debris": (local < o["threshold"]) & (p["fv"] < 0.9)}


debris.options = {"threshold": 1.0}   # g/cm3, the same as the surface threshold
