import numpy as np

from Backend.field_lines import UniformField, SphereView, trace, seeds_flux_sphere, dedupe


def _uniform_bz(n=32):
    x = (np.arange(n) + 0.5) / n - 0.5
    z = np.zeros((n, n, n), np.float32)
    return UniformField(x, [z, z, z + 2.0], {"rho": z + 1.0})


def test_trace_follows_uniform_field():
    F = _uniform_bz()
    L = trace(F, np.array([[0.1, -0.05, 0.0]]), ds=0.01, max_len=0.8)
    assert L.n_lines == 1
    p = L.line(0)
    assert np.allclose(p[:, 0], 0.1, atol=1e-5) and np.allclose(p[:, 1], -0.05, atol=1e-5)
    assert p[:, 2].min() < -0.35 and p[:, 2].max() > 0.35
    assert np.allclose(L.fields["Bmag"], 2.0)


def test_sphere_view_limits_and_dedupe():
    V = SphereView(_uniform_bz(), (0, 0, 0), 0.3)
    rng = np.random.default_rng(0)
    s = seeds_flux_sphere(V, 20, 0.15, rng)
    L = trace(V, s, ds=0.005, max_len=1.2)
    assert np.linalg.norm(L.points, axis=1).max() <= 0.3 + 1e-6
    D = dedupe(L, 0.05)
    assert 0 < D.n_lines <= L.n_lines
