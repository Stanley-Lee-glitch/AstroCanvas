import numpy as np

from Backend.calculate.field_lines import UniformField, SphereView, trace, seeds_flux_sphere, dedupe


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


def _rotating(n=48, omega=2.0):
    """Uniform Bz with gas in solid-body rotation about z."""
    x = (np.arange(n) + 0.5) / n - 0.5
    X, Y, _ = np.meshgrid(x, x, x, indexing="ij")
    z = np.zeros((n, n, n), np.float32)
    return UniformField(x, [z, z, z + 1.0], {"rho": z + 1.0}, vel=[-omega * Y, omega * X, z])


def test_advect_follows_rotation():
    from Backend.calculate.field_lines import advect
    F = _rotating()
    p0 = np.array([[0.2, 0.0, 0.1], [0.0, -0.15, -0.2]])
    p1 = advect(F, F, p0, dt=np.pi / 4)                  # quarter turn at omega = 2
    want = np.array([[0.0, 0.2, 0.1], [0.15, 0.0, -0.2]])
    assert np.allclose(p1, want, atol=2e-3)


def test_resample_keeps_seed_in_the_middle():
    from Backend.calculate.field_lines import resample_lines
    F = _uniform_bz()
    L = trace(F, np.array([[0.0, 0.0, 0.1]]), ds=0.01, max_len=0.6)
    R = resample_lines(L, 33)
    assert R.shape == (1, 33, 3)
    assert np.allclose(R[0, 16], [0.0, 0.0, 0.1], atol=1e-5)
    assert np.all(np.diff(R[0, :, 2]) > 0)                # still ordered along +B
