# Planetary material states (ANEOS)

The [Planet Impact example](https://github.com/Stanley-Lee-glitch/AstroCanvas/blob/main/Example/Planet_Impact/Planet_Impact.ipynb)
draws each SPH particle according to its **material state**. The state is not stored in the
snapshot (SWIFT writes density and internal energy, but no temperature, and its `Entropies`
field is zero), so `add_phase_fields` (`Backend/planetary_eos.py`) recomputes it from the same
ANEOS tables the simulation used. This page explains how a particle is classified, and which
visual effect each state becomes.

## 1. From (density, energy) to temperature and phase

```python
from astrocanvas.Backend.planetary_eos import add_phase_fields, PHASE_STATES

add_phase_fields(particles)   # MaterialIDs 400 -> forsterite, 402 -> Fe85Si15
```

For every particle with a known material:

1. Convert the code density and specific internal energy to g/cm³ and MJ/kg (from the snapshot's units).
2. In the ANEOS table (a grid in log density x log temperature), find the temperature at which
   the tabulated energy equals the particle's energy, along the particle's density column.
3. Read the pressure, entropy and the ANEOS phase flag (`KPA`) at that (density, temperature).
4. Below the critical temperature, use the **vapour dome** (liquid and vapour densities on the
   phase boundary, from `ANEOS.OUTPUT`) to get the vapour **mass** fraction by the lever rule:

    x_v = (1/ρ − 1/ρ_liq(T)) / (1/ρ_vap(T) − 1/ρ_liq(T))

    with x_v = 1 when ρ ≤ ρ_vap(T) and x_v = 0 when ρ ≥ ρ_liq(T).

The table pressure matches the snapshot's `Pressures` for the demo run (ratio 1.000), a check
that the right table and units are used.

Fields added to the particles:

| Field | Meaning |
|---|---|
| `temperature` | K |
| `entropy` | J/kg/K |
| `eos_pressure` | GPa, from the table (compare with the snapshot's `Pressures`) |
| `phase_state` | index into `PHASE_STATES` (below); −1 for a material with no table |
| `vapour_fraction` | continuous vapour mass fraction 0..1, used for rendering |
| `melt_fraction` | 0 solid, 0.5 partial melt, 1 molten or fluid |

## 2. The states

T_c and S_c are the temperature and entropy of the critical point (the top of the vapour dome).

| `phase_state` | State | Criterion | `melt_fraction` |
|---|---|---|---|
| 0 | solid | ANEOS flag `KPA` = 4 | 0 |
| 1 | partial melt | `KPA` = 5 (on the melting curve) | 0.5 |
| 2 | liquid | `KPA` = 6, or any other flag outside the dome | 1 |
| 3 | liquid+vapour | T < T_c and 0 < x_v < 0.9 (inside the vapour dome) | 1 |
| 4 | vapour | T < T_c and x_v ≥ 0.9 (`vapour_threshold`) | 1 |
| 5 | supercritical liquid-like | T ≥ T_c, not solid, S < S_c | 1 |
| 6 | supercritical vapour-like | T ≥ T_c, not solid, S ≥ S_c | 1 |

The discrete `phase_state` is for counting and checks. The renderer uses the continuous
`vapour_fraction` instead, so the gas does not jump at a threshold: the lever-rule x_v below
T_c, and above T_c a smooth step from 0 to 1 across S_c (width 3 % of S_c), since there is no
sharp liquid/vapour boundary there.

## 3. From state to visual effect

The backend (the `planet_impact` layer in `Example/Planet_Impact/planet_impact.py`, run by its `pipeline.json`) splits each particle's mass into
a condensed part, m (1 − x_v), and a vapour part, m x_v, and puts them on a grid:

| Material | Criterion | Drawn as | Look (Blender script) |
|---|---|---|---|
| condensed, solid | condensed density ≥ `THRESHOLD` (1 g/cm³) after a `SURFACE_BLUR` blur, `melt` ≈ 0 | **surface mesh** `Impact_surface`: isosurface of the condensed density | rough (`rough_solid`), dark, faint glow (`solid_glow`), colour from T |
| condensed, partial melt or liquid | as above, `melt` 0.5 to 1 | same mesh; `melt` is a vertex attribute | glossy (`rough_melt`), brighter glow (+ `melt_glow` x melt) |
| vapour (incl. vapour part of liquid+vapour and of supercritical) | vapour mass m x_v, kernels x `GAS_KERNEL_SCALE` (2.5), blur `GAS_BLUR` | **volume** grid `vapour` in `Impact_gas` | glowing gas, colour and glow from the `logT` grid |
| low-density condensed ejecta | condensed particles with ρ < `SPRAY_DENSITY` (1 g/cm³) | **volume** grid `spray` | faint haze |
| debris | condensed particles where the condensed density is below `THRESHOLD` (outside the surface) and x_v < 0.9 | **fragments** `Impact_debris` (`particle_fragments`) | size from the smoothing length, trail length from the speed, stretch from `fluidity`, colour from T |

All three use the same amber palette: `log10 T` from 3.25 to 4.1 (about 1800 to 12600 K) maps
from dark red to white (`T_RANGE`, `PALETTE`). The mesh takes `logT` 1.5 cells inside the surface,
so the colour is that of the material, not of the thin gas around it.

Debris `fluidity` = `melt_fraction` x a ramp from 2000 K to 5000 K (`FLUID_T`, clipped to at
least 0.15): hot melt pulls into filaments, cooler material stays blobby. A fragment's random
shape (number of pieces, sizes, curl) is seeded by the particle ID, so it keeps its shape from
frame to frame.

## 4. ANEOS tables

The tables are downloaded into `Example/Planet_Impact/Data/EoS/` on the first run
(`NEW-SESAME-STD.TXT`, `NEW-SESAME-EXT.TXT` with the `KPA` flag, and `ANEOS.OUTPUT` with the
vapour dome) and cached as `table.npz`.

| SWIFT MatID | Material | Source |
|---|---|---|
| 400 | forsterite (mantle) | [ststewart/aneos-forsterite-2019](https://github.com/ststewart/aneos-forsterite-2019), version 1.0.0, [doi:10.5281/zenodo.3478631](https://doi.org/10.5281/zenodo.3478631) |
| 401 | iron (not used by the demo run) | [ststewart/aneos-iron-2020](https://github.com/ststewart/aneos-iron-2020) |
| 402 | Fe85Si15 (core) | [ststewart/aneos-Fe85Si15-2020](https://github.com/ststewart/aneos-Fe85Si15-2020), version SLVTv0.2G1, [doi:10.5281/zenodo.3866550](https://doi.org/10.5281/zenodo.3866550) |

Please cite the tables when you use these states:

- Stewart, S. T., et al. (2020). The shock physics of giant impacts: Key requirements for the
  equations of state. *AIP Conference Proceedings* (SCCM19).
  [arXiv:1910.04687](https://arxiv.org/abs/1910.04687). ANEOS forsterite:
  [doi:10.5281/zenodo.3478631](https://doi.org/10.5281/zenodo.3478631).
- Stewart, S. T. (2020). Equation of State Model Fe85Si15-ANEOS: Development and documentation
  (Version SLVTv0.2G1). Zenodo. [doi:10.5281/zenodo.3866550](https://doi.org/10.5281/zenodo.3866550).

## 5. Limits

- The state is evaluated per particle, from its SPH density. Very low-density ejecta sit on the
  run's density floor (smoothing length capped at 1000 km, about 0.019 g/cm³), so their
  vapour fraction from the lever rule can be overestimated.
- Particles with a MatID that has no table get NaN temperature and `phase_state` −1, and are
  drawn as condensed material.
- The fragment shapes are made up: an SPH particle is a parcel of material, not a rock. Only
  their size, direction, length, stretch and colour follow the particle.
