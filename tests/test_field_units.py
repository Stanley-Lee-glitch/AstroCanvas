"""The unit stored next to a volume's values must be the unit those values are in."""
import numpy as np
import pytest

from astrocanvas.backend.calculate.volume import prepare_volume_data
from astrocanvas.backend.export.vdb import read_vdb_metadata, write_volume
from astrocanvas.backend.load.volume_data import load_volume

yt = pytest.importorskip("yt")


@pytest.fixture
def ds():
    """A root grid with one refined patch, in units far from cgs (as Enzo writes them)."""
    yt.set_log_level(50)
    rng = np.random.default_rng(0)

    def grid(level, left, right):
        return {"level": level, "left_edge": left, "right_edge": right, "dimensions": [8, 8, 8],
                ("gas", "density"): (rng.uniform(1.0, 2.0, (8, 8, 8)) * 1e-24, "g/cm**3"),
                ("gas", "velocity_x"): (rng.uniform(1.0, 2.0, (8, 8, 8)) * 1e5, "cm/s"),
                ("gas", "metallicity"): (rng.uniform(0.1, 0.2, (8, 8, 8)), "")}

    return yt.load_amr_grids([grid(0, [0.0] * 3, [1.0] * 3), grid(1, [0.25] * 3, [0.75] * 3)], [8, 8, 8],
                             length_unit=(1.0, "kpc"), mass_unit=(1e9, "Msun"), time_unit=(1.0, "Myr"))


@pytest.mark.parametrize("layout", ["levels", "blocks"])
def test_label_matches_the_values(ds, layout):
    h = load_volume(ds, fields=["density", "velocity_x", "metallicity"], layout=layout)
    values = h.levels[1].blocks[0].fields
    fine = ds.index.grids[1]
    for name in ("density", "velocity_x"):
        labelled = ds.arr(values[name], h.field_units[name])
        np.testing.assert_allclose(labelled.to(fine["gas", name].units).v, fine["gas", name].v, rtol=1e-6)
    assert h.field_units["metallicity"] == ""


def test_sidecar_keeps_the_unit(ds, tmp_path):
    h = load_volume(ds, fields=["density"], layout="levels")
    paths = write_volume(prepare_volume_data(h, log=True), str(tmp_path / "gas"), frame=0, log=True, units=h.field_units, npz=True, vdb_file=False)
    for p in paths:
        assert read_vdb_metadata(p[:-len(".json")])["grids"][0]["units"] == "code_mass/code_length**3"


def test_callable_is_labelled_derived(ds):
    h = load_volume(ds, fields={"double": lambda source: 2 * source["gas", "density"].v}, layout="levels")
    assert h.field_units == {"double": "derived"}
