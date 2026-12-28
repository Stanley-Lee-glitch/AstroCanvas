"""
Example plugin: material state (an "op" plugin that uses an external table).

Material state (solid / melt / liquid / vapour / supercritical) of SPH particles from
their density and specific internal energy, with the ANEOS tables the simulation used.

SWIFT planetary snapshots store density, internal energy and pressure, but no
temperature or phase. Inverting the ANEOS table (rho, u) -> T gives the temperature,
entropy and ANEOS's own phase flag; the vapour dome from ANEOS.OUTPUT gives the
vapour mass fraction of two-phase particles (lever rule).

Tables: Stewart et al. ANEOS releases on GitHub (github.com/ststewart/aneos-*),
downloaded once and cached as .npz. Only numpy is needed.

pipeline.json:
  "plugins": ["aneos_phase"],
  "calculation": [{"op": "phase_fields", "input": {"eos_dir": "Data/EoS"}}]
The op adds the arrays temperature, logT, phase_state, melt_fraction, vapour_fraction ...
to the particles; later steps use them by name.
"""

import os
import re
import urllib.request
from typing import Dict, Optional

import numpy as np

import logging
logger = logging.getLogger("astrocanvas")

# SWIFT planetary material ids -> ANEOS table name
SWIFT_ANEOS = {400: "forsterite", 401: "iron", 402: "Fe85Si15"}
ANEOS_SOURCES = {
    "forsterite": "https://raw.githubusercontent.com/ststewart/aneos-forsterite-2019/master/",
    "iron": "https://raw.githubusercontent.com/ststewart/aneos-iron-2020/master/",
    "Fe85Si15": "https://raw.githubusercontent.com/ststewart/aneos-Fe85Si15-2020/master/",
}
_TABLE_FILES = ("NEW-SESAME-STD.TXT", "NEW-SESAME-EXT.TXT", "ANEOS.OUTPUT")

# Index = value of the "phase_state" field
PHASE_STATES = ("solid", "partial melt", "liquid", "liquid+vapour", "vapour",
                "supercritical liquid-like", "supercritical vapour-like")

# ANEOS KPA flag in the extended SESAME table
_KPA_TWO_PHASE, _KPA_SOLID, _KPA_MELTING, _KPA_LIQUID = 2, 4, 5, 6


def default_eos_dir() -> str:
    return os.path.join(os.path.expanduser("~"), ".cache", "astrocanvas", "eos")


def _read_sesame_301(fname: str) -> np.ndarray:
    """Values of the 301 record of a SESAME-style table written by ANEOS."""
    with open(fname) as fh:
        lines = fh.readlines()
    nwds = int(re.search(r"NWDS =\s*(\d+)", lines[5]).group(1))
    vals = np.array(" ".join(lines[6:6 + (nwds + 4) // 5]).split(), dtype=np.float64)
    return vals[:nwds]


def _read_vapour_dome(fname: str) -> Dict[str, np.ndarray]:
    """TWO-PHASE BOUNDARIES table of ANEOS.OUTPUT, sorted by temperature (critical point last)."""
    rows, inside = [], False
    with open(fname) as fh:
        for line in fh:
            if "TWO-PHASE BOUNDARIES" in line:
                inside = True
                continue
            if not inside:
                continue
            parts = line.replace("D", "E").split()
            if len(parts) == 14:
                try:
                    rows.append([float(p) for p in parts])
                except ValueError:
                    pass
            elif rows and not parts:
                break
    a = np.array(rows)
    a = a[np.argsort(a[:, 0])]
    # columns: T [K], rho_liq, rho_vap [kg/m3], P_liq, P_vap [GPa], E_liq, E_vap [J/kg], S_liq, S_vap [J/kg/K], ...
    return {"T": a[:, 0], "rho_liq": a[:, 1] / 1e3, "rho_vap": a[:, 2] / 1e3, "S_liq": a[:, 7], "S_vap": a[:, 8]}


def load_aneos_table(material: str, eos_dir: Optional[str] = None, download: bool = True) -> Dict[str, np.ndarray]:
    """
    ANEOS table of `material` ("forsterite", "iron", "Fe85Si15") as a dict:
    rho [g/cm3] (ND), T [K] (NT), U [MJ/kg], P [GPa], S [J/kg/K], KPA (NT x ND), and the
    vapour dome dome_T, dome_rho_liq, dome_rho_vap, dome_S_liq, dome_S_vap.

    The text tables (~75 MB per material) are downloaded into eos_dir/<material>/ when
    missing and parsed once into eos_dir/<material>/table.npz.
    """
    folder = os.path.join(eos_dir or default_eos_dir(), material)
    cache = os.path.join(folder, "table.npz")
    if os.path.exists(cache):
        with np.load(cache) as z:
            return {k: z[k] for k in z.files}

    os.makedirs(folder, exist_ok=True)
    for name in _TABLE_FILES:
        path = os.path.join(folder, name)
        if not os.path.exists(path):
            if not download:
                raise FileNotFoundError(f"{path} is missing (download=False)")
            url = ANEOS_SOURCES[material] + name
            logger.info(f"  Downloading {url}")
            urllib.request.urlretrieve(url, path + ".part")
            os.replace(path + ".part", path)

    std = _read_sesame_301(os.path.join(folder, "NEW-SESAME-STD.TXT"))
    ext = _read_sesame_301(os.path.join(folder, "NEW-SESAME-EXT.TXT"))
    nd, nt = int(std[0]), int(std[1])
    o, n = 2 + nd + nt, nd * nt
    table = {
        "rho": std[2:2 + nd], "T": std[2 + nd:o],
        "P": std[o:o + n].reshape(nt, nd).astype(np.float32),
        "U": std[o + n:o + 2 * n].reshape(nt, nd),
        "S": (ext[o:o + n].reshape(nt, nd) * 1e6).astype(np.float32),       # MJ/K/kg -> J/kg/K
        "KPA": ext[o + 3 * n:o + 4 * n].reshape(nt, nd).astype(np.int8),
    }
    table.update({"dome_" + k: v for k, v in _read_vapour_dome(os.path.join(folder, "ANEOS.OUTPUT")).items()})
    np.savez_compressed(cache, **table)
    return table


def aneos_lookup(density: np.ndarray, energy: np.ndarray, table: Dict[str, np.ndarray],
                 chunk: int = 20000) -> Dict[str, np.ndarray]:
    """
    (density [g/cm3], specific internal energy [MJ/kg]) -> temperature [K], pressure [GPa],
    entropy [J/kg/K], ANEOS phase flag and vapour mass fraction (lever rule inside the
    vapour dome, NaN above the critical temperature).

    T is found per particle by interpolating the table in log rho and inverting U(T)
    along that column (made monotonic); P and S are then bilinear in (log rho, log T).
    """
    density = np.asarray(density, dtype=np.float64)
    energy = np.asarray(energy, dtype=np.float64)
    lr, lT = np.log(table["rho"][1:]), np.log(table["T"])     # first density column is rho = 0
    U, P, S, K = (table[k][:, 1:] for k in ("U", "P", "S", "KPA"))

    x = np.clip(np.log(np.maximum(density, 1e-30)), lr[0], lr[-1])
    i = np.clip(np.searchsorted(lr, x) - 1, 0, len(lr) - 2)
    w = (x - lr[i]) / (lr[i + 1] - lr[i])

    T = np.empty_like(x)
    for a in range(0, len(x), chunk):
        sl = slice(a, a + chunk)
        col = U[:, i[sl]] * (1 - w[sl]) + U[:, i[sl] + 1] * w[sl]        # (NT, n) U along each particle's column
        col = np.maximum.accumulate(col, axis=0)
        j = np.clip((col < energy[sl]).sum(0) - 1, 0, len(lT) - 2)
        c = np.arange(col.shape[1])
        u0, u1 = col[j, c], col[j + 1, c]
        f = np.clip((energy[sl] - u0) / np.maximum(u1 - u0, 1e-30), 0, 1)
        T[sl] = np.exp(lT[j] + f * (lT[j + 1] - lT[j]))

    y = np.log(T)
    jt = np.clip(np.searchsorted(lT, y) - 1, 0, len(lT) - 2)
    v = (y - lT[jt]) / (lT[jt + 1] - lT[jt])

    def bilinear(A):
        return (A[jt, i] * (1 - w) * (1 - v) + A[jt, i + 1] * w * (1 - v)
                + A[jt + 1, i] * (1 - w) * v + A[jt + 1, i + 1] * w * v)

    flag = K[np.where(v < 0.5, jt, jt + 1), np.where(w < 0.5, i, i + 1)]

    dT = table["dome_T"]
    rho_l = np.interp(T, dT, table["dome_rho_liq"])
    rho_v = np.interp(T, dT, table["dome_rho_vap"])
    with np.errstate(divide="ignore", invalid="ignore"):
        xv = (1 / density - 1 / rho_l) / (1 / rho_v - 1 / rho_l)
    xv = np.where(density <= rho_v, 1.0, np.where(density >= rho_l, 0.0, xv))
    xv = np.where(T < dT[-1], np.clip(xv, 0, 1), np.nan)
    return {"temperature": T, "pressure": bilinear(P), "entropy": bilinear(S),
            "phase_flag": flag, "vapour_fraction": xv}


def phase_state(lookup: Dict[str, np.ndarray], table: Dict[str, np.ndarray],
                vapour_threshold: float = 0.9) -> np.ndarray:
    """
    Index into PHASE_STATES per particle:
      solid / partial melt / liquid  = ANEOS phase flag (below the critical temperature)
      liquid+vapour                  = inside the vapour dome (vapour fraction > 0)
      vapour                         = vapour fraction >= vapour_threshold
      supercritical liquid-/vapour-like = above the critical temperature, split at the
                                       critical-point entropy
    """
    flag, xv, T, S = lookup["phase_flag"], lookup["vapour_fraction"], lookup["temperature"], lookup["entropy"]
    state = np.full(len(T), 2, dtype=np.int8)
    state[flag == _KPA_SOLID] = 0
    state[flag == _KPA_MELTING] = 1
    supercritical = T >= table["dome_T"][-1]
    two_phase = (xv > 0) & ~supercritical
    state[two_phase] = 3
    state[two_phase & (xv >= vapour_threshold)] = 4
    hot = supercritical & (flag != _KPA_SOLID)
    state[hot] = np.where(S[hot] >= table["dome_S_liq"][-1], 6, 5)
    return state


def vapour_mass_fraction(lookup: Dict[str, np.ndarray], table: Dict[str, np.ndarray],
                         width: float = 0.03) -> np.ndarray:
    """Continuous vapour fraction for rendering: lever rule in the dome, a smooth step
    across the critical-point entropy (relative width `width`) above it."""
    Sc = table["dome_S_liq"][-1]
    s = np.clip((lookup["entropy"] / Sc - 1) / width * 0.5 + 0.5, 0, 1)
    s = s * s * (3 - 2 * s)
    xv = lookup["vapour_fraction"]
    return np.where(np.isnan(xv), s, xv)


def _code_to_cgs(units: dict):
    """(density, specific energy) conversion factors from load_particles' units dict."""
    def unit(key, expect):
        value, name = units[key]
        if name != expect:
            raise ValueError(f"{key} unit is {name!r}; add_phase_fields expects cgs ({expect!r}) code units")
        return float(np.asarray(value))
    L, M, t = unit("length", "cm"), unit("mass", "g"), unit("time", "s")
    return M / L ** 3, (L / t) ** 2 * 1e-10                           # g/cm3, erg/g -> MJ/kg


def add_phase_fields(particles, material_field: str = "MaterialIDs", energy_field: str = "InternalEnergies",
                     density_field: str = "density",
                     materials: Optional[Dict[int, str]] = None, eos_dir: Optional[str] = None,
                     vapour_threshold: float = 0.9):
    """
    Add EoS fields to an SPHParticleData from load_particles (with `material_field`,
    `energy_field` and `density_field` loaded): temperature [K], entropy [J/kg/K], eos_pressure [GPa],
    phase_state (index into PHASE_STATES), vapour_fraction (continuous, 0..1) and
    melt_fraction (0 solid, 0.5 partial melt, 1 molten or fluid).

    materials : {material id: ANEOS table name}, default SWIFT_ANEOS. Particles of other
                materials get NaN temperature and state -1.
    Returns `particles` (the fields are added in place).
    """
    materials = materials or SWIFT_ANEOS
    rho_f, u_f = _code_to_cgs(particles.units)
    mat = np.asarray(particles[material_field]).astype(int)
    rho = np.asarray(particles[density_field], dtype=np.float64) * rho_f
    u = np.asarray(particles[energy_field], dtype=np.float64) * u_f

    n = len(mat)
    out = {k: np.full(n, np.nan, dtype=np.float32) for k in ("temperature", "entropy", "eos_pressure", "vapour_fraction")}
    state = np.full(n, -1, dtype=np.int8)
    for m in np.unique(mat):
        if m not in materials:
            logger.warning(f"  material id {m} has no ANEOS table; its particles get no phase.")
            continue
        sel = mat == m
        table = load_aneos_table(materials[m], eos_dir)
        look = aneos_lookup(rho[sel], u[sel], table)
        out["temperature"][sel] = look["temperature"]
        out["entropy"][sel] = look["entropy"]
        out["eos_pressure"][sel] = look["pressure"]
        out["vapour_fraction"][sel] = vapour_mass_fraction(look, table)
        state[sel] = phase_state(look, table, vapour_threshold)
    melt = np.select([state == 0, state == 1], [0.0, 0.5], 1.0).astype(np.float32)
    particles.fields.data.update(out, phase_state=state, melt_fraction=melt)
    counts = {PHASE_STATES[s]: f"{np.mean(state == s) * 100:.1f}%" for s in range(len(PHASE_STATES)) if np.any(state == s)}
    logger.debug(f"  Phase states (by particle): {counts}")
    return particles


# ------------------------------------------------------------------
# pipeline.json entry point
# ------------------------------------------------------------------

from astrocanvas import register   # noqa: E402


def phase_fields(data, options, context):
    """ANEOS phase fields on particles (add_phase_fields)."""
    inp, cfg = options["input"], options["settings"]
    eos_dir = inp["eos_dir"]
    if eos_dir is not None and not os.path.isabs(eos_dir):
        eos_dir = os.path.join(context.get("base_dir", ""), eos_dir)
    materials = {int(k): v for k, v in cfg["materials"].items()} if cfg["materials"] else None
    return add_phase_fields(data, material_field=inp["material_field"], energy_field=inp["energy_field"],
                            density_field=inp["density_field"],
                            materials=materials, eos_dir=eos_dir, vapour_threshold=cfg["vapour_threshold"])


phase_fields.options = {
    "input": {"material_field": "MaterialIDs", "energy_field": "InternalEnergies", "density_field": "density",
              "eos_dir": None},
    "settings": {"materials": None, "vapour_threshold": 0.9},
    "output": {},
}
register("op", "phase_fields")(phase_fields)
