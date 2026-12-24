import numpy as np

from astrocanvas.backend.load.particle_data import SPHFields, SPHParticleData
from astrocanvas.backend.plugin.aneos_phase import PHASE_STATES, add_phase_fields, aneos_lookup, phase_state
from astrocanvas.backend.export.h5 import load, save
from astrocanvas.backend.calculate.surface import SurfaceData


def _table():
    """Toy ANEOS-style table: U = T / 1000 MJ/kg at every density, solid below 2000 K at
    rho >= 3, two-phase below the critical point (T 5000 K) at rho < 1."""
    rho = np.concatenate([[0.0], np.logspace(-3, 1, 41)])
    T = np.logspace(2, 5, 61)
    U = np.repeat((T / 1000.0)[:, None], len(rho), axis=1)
    KPA = np.full(U.shape, 6, np.int8)
    KPA[np.ix_(T < 2000, rho >= 3)] = 4
    KPA[np.ix_(T < 5000, rho < 1)] = 2
    S = np.repeat((T / 10.0)[:, None], len(rho), axis=1).astype(np.float32)   # J/kg/K
    dT = np.linspace(1000, 5000, 9)
    return {"rho": rho, "T": T, "U": U, "P": np.zeros_like(U, np.float32), "S": S, "KPA": KPA,
            "dome_T": dT, "dome_rho_liq": np.full(9, 1.0), "dome_rho_vap": np.full(9, 0.01),
            "dome_S_liq": np.full(9, 400.0), "dome_S_vap": np.full(9, 600.0)}


def test_lookup_inverts_energy_and_applies_lever_rule():
    t = _table()
    look = aneos_lookup(np.array([5.0, 0.1, 0.01, 5.0]), np.array([1.5, 3.0, 3.0, 8.0]), t)
    assert np.allclose(look["temperature"], [1500, 3000, 3000, 8000], rtol=5e-3)  # U is interpolated linearly between log-spaced T
    # rho 0.1 between rho_vap 0.01 and rho_liq 1: x_v = (1/0.1 - 1) / (1/0.01 - 1)
    assert np.isclose(look["vapour_fraction"][1], 9 / 99)
    assert look["vapour_fraction"][2] == 1.0 and np.isnan(look["vapour_fraction"][3])
    states = [PHASE_STATES[s] for s in phase_state(look, t)]
    assert states == ["solid", "liquid+vapour", "vapour", "supercritical vapour-like"]  # S = 800 > S_crit


def test_add_phase_fields_uses_code_units(monkeypatch):
    import astrocanvas.backend.plugin.aneos_phase as eos
    monkeypatch.setattr(eos, "load_aneos_table", lambda name, eos_dir=None: _table())
    # code units L = 1e8 cm, M = 1e27 g, t = 1 s: rho 5e-3 -> 5 g/cm3, u 1.5e-6 -> 1.5 MJ/kg
    p = SPHParticleData(coordinates=np.zeros((2, 3)), smoothing_lengths=np.ones(2), masses=np.ones(2),
                        densities=np.array([5e-3, 5e-3]), time=0.0,
                        fields=SPHFields(data={"MaterialIDs": np.array([400, 999]),
                                               "InternalEnergies": np.array([1.5e-6, 1.5e-6])}),
                        units={"length": (1e8, "cm"), "mass": (1e27, "g"), "time": (1.0, "s")})
    add_phase_fields(p)
    assert np.isclose(p["temperature"][0], 1500, rtol=5e-3)  # U is interpolated linearly between log-spaced T and np.isnan(p["temperature"][1])
    assert p["phase_state"].tolist() == [0, -1] and p["melt_fraction"][0] == 0.0


def test_surface_attributes_round_trip(tmp_path):
    s = SurfaceData(vertices=np.eye(3), faces=np.array([[0, 1, 2]]), normals=None,
                    attributes={"logT": np.array([3.0, 3.5, 4.0], np.float32)})
    save(str(tmp_path / "m.h5"), {"surf": s})
    back = load(str(tmp_path / "m.h5"))["surf"][0]
    assert back.attributes["logT"].tolist() == [3.0, 3.5, 4.0]
