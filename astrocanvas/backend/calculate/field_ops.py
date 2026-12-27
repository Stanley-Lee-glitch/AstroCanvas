"""
Field calculations on uniform grids (numpy / scipy only: arrays in, arrays out).

No file I/O and no plots here. The calculation steps (calculate/steps.py) call these:
ridges, bands, surfaces (grid -> triangle mesh), the densest point, and cropping
particles to a box.

Ridge detection (the "ridges" step: the "ridge" band mode and the ridge surface)
--------------------------------------------------------------------------------
  hessian_ridge_mask       step 1: Hessian eigenvalues + non-maximum suppression
  filter_ridge_components  step 2: drop small connected components
  detect_ridges            steps 1 + 2 with the usual printed diagnostics
  ridge_relative_field     field / height of the nearest ridge

Band (glass shell) fields
-------------------------
  band_grid_name           VDB grid name for a layer
  band_fields              the field each layer is drawn on ("contour" or "ridge")

Surfaces
--------
  grid_to_surface          isosurface of one field (marching cubes), outward faces
  poisson_chi              smooth field whose isosurface runs through a ridge mask
  (joining the meshes of AMR levels: surface.py)

AMR levels
----------
  find_core                position of the densest gas (for core-tracking cameras)
"""

from dataclasses import replace
from typing import Dict, List, Optional, Tuple

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from ..load.particle_data import SPHFields
from .surface import SurfaceData

import logging
logger = logging.getLogger("astrocanvas")

BAND_MODES = ("contour", "ridge")


# ---------------------------------------------------------------------------
# Ridge detection
# ---------------------------------------------------------------------------

def hessian_ridge_mask(
    volume: np.ndarray,
    sigma: float = 1.2,
    lambda_pct: float = 10,
    verbose: bool = False,
    log_transform: Optional[bool] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Step 1 of ridge detection. Smooth the volume, take the most negative Hessian
    eigenvalue l3 and its eigenvector v3 (the ridge normal), keep voxels with
    l3 below its `lambda_pct` percentile (and l3 < l2), then keep only voxels that
    are a local maximum along v3 (non-maximum suppression).

    log_transform: apply log1p(volume - min) first. None (default) does it when the
    volume's maximum is above 50 (raw densities rather than fractions or logs).

    Vectorised: gives the same voxels as the original per-voxel loop.
    Returns (thin_ridge_mask, smoothed_volume).
    """
    volume = np.asarray(volume)
    if log_transform is None:
        log_transform = bool(volume.max() > 50)
    if log_transform:
        volume = np.log1p(volume - volume.min())
    smoothed = ndimage.gaussian_filter(volume, sigma=sigma)
    shape = smoothed.shape

    grad_z, grad_y, grad_x = np.gradient(smoothed)
    Izz, Izy, Izx = np.gradient(grad_z)
    _, Iyy, Iyx = np.gradient(grad_y)
    _, _, Ixx = np.gradient(grad_x)
    H = np.empty(shape + (3, 3), dtype=np.float64)
    H[..., 0, 0] = Ixx
    H[..., 1, 1] = Iyy
    H[..., 2, 2] = Izz
    H[..., 0, 1] = H[..., 1, 0] = Iyx
    H[..., 0, 2] = H[..., 2, 0] = Izx
    H[..., 1, 2] = H[..., 2, 1] = Izy
    eigvals, eigvecs = np.linalg.eigh(H)
    del H
    l3, l2 = eigvals[..., 0], eigvals[..., 1]
    v3 = eigvecs[..., :, 0]

    lambda_th = np.percentile(l3, lambda_pct)
    wide_surface_zone = (l3 < lambda_th) & (l3 < l2)
    if verbose:
        logger.debug(f"  Threshold l3 : {lambda_th:.6f}  (percentile {lambda_pct})")
        logger.debug(f"  Wide zone    : {wide_surface_zone.sum()} / {volume.size} voxels")

    # NMS along the ridge normal (border voxels are skipped, as in the original loop)
    zone = wide_surface_zone.copy()
    zone[[0, -1], :, :] = False
    zone[:, [0, -1], :] = False
    zone[:, :, [0, -1]] = False
    z, y, x = np.nonzero(zone)
    normal = v3[z, y, x]
    step = np.round(normal).astype(int)
    zero = ~step.any(axis=1)
    ax = np.argmax(np.abs(normal[zero]), axis=1)
    step[zero, ax] = np.where(normal[zero, ax] > 0, 1, -1)
    dz, dy, dx = step[:, 0], step[:, 1], step[:, 2]
    val_center = smoothed[z, y, x]
    val_forward = smoothed[z + dz, y + dy, x + dx]
    val_backward = smoothed[z - dz, y - dy, x - dx]
    keep = (val_center >= val_forward) & (val_center >= val_backward)

    thin_ridge_mask = np.zeros(shape, dtype=bool)
    thin_ridge_mask[z[keep], y[keep], x[keep]] = True
    if verbose:
        logger.debug(f"  Ridge voxels : {thin_ridge_mask.sum()}  (after NMS)")
    return thin_ridge_mask, smoothed


def filter_ridge_components(
    mask: np.ndarray,
    min_cluster_size: int = 250,
    print_components: bool = False,
    verbose: bool = False,
) -> np.ndarray:
    """Step 2 of ridge detection: remove 26-connected components smaller than `min_cluster_size`."""
    struct = ndimage.generate_binary_structure(3, 3)
    labeled, num_features = ndimage.label(mask, structure=struct)
    component_sizes = np.bincount(labeled.ravel())
    sorted_sizes = np.sort(component_sizes[1:])[::-1]

    if print_components:
        logger.debug(f"  Total components : {num_features}")
        logger.debug(f"\n  {'Rank':>4}  {'Size (voxels)':>14}  {'Kept?':>6}")
        logger.debug(f"  {'-'*30}")
        for i, s in enumerate(sorted_sizes[:30]):
            kept = "YES" if s >= min_cluster_size else "no"
            logger.debug(f"  #{i+1:>3}  {s:>14}  {kept:>6}")
        if len(sorted_sizes) > 30:
            logger.debug(f"  ... ({len(sorted_sizes)-30} more, all smaller than #{30})")

    large_components = component_sizes >= min_cluster_size
    large_components[0] = False
    cleaned_mask = large_components[labeled]
    if verbose:
        logger.debug(f"\n  Components kept  : {int(large_components[1:].sum())} / {num_features}")
        logger.debug(f"  Voxels           : {mask.sum()} → {cleaned_mask.sum()}")
    return cleaned_mask


def detect_ridges(
    volume: np.ndarray,
    sigma: float = 1.2,
    lambda_pct: float = 10,
    min_cluster_size: int = 250,
    print_components: bool = False,
    verbose: bool = False,
    log_transform: Optional[bool] = None,
) -> Dict[str, np.ndarray]:
    """
    Steps 1 + 2. Returns a dict with
      "mask"     : cleaned ridge mask (step 2)
      "raw_mask" : ridge mask after NMS, before filtering (step 1)
      "smoothed" : the smoothed volume the ridges were found on
    """
    if verbose:
        logger.debug("STEP 1: Ridge Detection")
        logger.debug(f"  Volume shape : {np.shape(volume)}")
        logger.debug(f"  Sigma        : {sigma}")
        logger.debug(f"  Lambda pct   : {lambda_pct}")
    raw_mask, smoothed = hessian_ridge_mask(volume, sigma=sigma, lambda_pct=lambda_pct, verbose=verbose,
                                           log_transform=log_transform)
    if verbose:
        logger.debug("STEP 2: Component Filtering")
        logger.debug(f"  Min cluster size : {min_cluster_size}")
    mask = filter_ridge_components(raw_mask, min_cluster_size, print_components=print_components, verbose=verbose)
    return {"mask": mask, "raw_mask": raw_mask, "smoothed": smoothed}


def ridge_relative_field(
    volume: np.ndarray,
    sigma: float = 1.2,
    lambda_pct: float = 10,
    min_cluster_size: int = 250,
    max_distance: Optional[float] = 12.0,
    min_height: float = 1e-3,
) -> np.ndarray:
    """
    ``volume / height of the nearest ridge`` (ridge height read from the smoothed
    volume). A band at 0.9 on this field means "90 % of the local peak", so it
    follows ridges whose height changes along the shell. Voxels further than
    ``max_distance`` voxels from any ridge are set to 0.
    """
    volume = np.asarray(volume, dtype=np.float64)
    ridges = detect_ridges(volume, sigma=sigma, lambda_pct=lambda_pct, min_cluster_size=min_cluster_size)
    mask, smoothed = ridges["mask"], ridges["smoothed"]
    if not mask.any():
        logger.warning("  Warning: no ridge found, ridge-relative field is empty.")
        return np.zeros(volume.shape, dtype=np.float32)
    dist, idx = ndimage.distance_transform_edt(~mask, return_indices=True)
    height = smoothed[tuple(idx)]
    rel = np.where(height > min_height, volume / np.maximum(height, min_height), 0.0)
    if max_distance is not None:
        rel[dist > max_distance] = 0.0
    return rel.astype(np.float32)


# ---------------------------------------------------------------------------
# Band (glass shell) fields
# ---------------------------------------------------------------------------

def band_grid_name(layer: dict) -> str:
    """VDB grid name of a layer: the field itself, or ``<field>_ridge``."""
    return f"{layer['field']}_ridge" if layer.get("mode", "contour") == "ridge" else layer["field"]


def band_fields(
    fields: Dict[str, np.ndarray],
    layers: List[dict],
    smooth_sigma: float = 0.8,
    ridge_kwargs: Optional[dict] = None,
) -> Dict[str, np.ndarray]:
    """
    The field each layer is drawn on, keyed by ``band_grid_name``:
      mode "contour" : the (lightly smoothed) field; the shell is where it == level
      mode "ridge"   : ``ridge_relative_field`` of it; level is a fraction of the local peak

    fields : dict of 3D arrays (e.g. ``GridBlock.fields``)
    layers : dicts with at least "field", "mode" ("contour" default), "level", "width"
    """
    ridge_kwargs = ridge_kwargs or {}
    out = {}
    for layer in layers:
        mode = layer.get("mode", "contour")
        if mode not in BAND_MODES:
            raise ValueError(f"Unknown mode '{mode}' for layer {layer}; use one of {BAND_MODES}.")
        if layer["field"] not in fields:
            raise KeyError(f"Field '{layer['field']}' not in grid (have {list(fields)}).")
        name = band_grid_name(layer)
        if name in out:
            continue
        a = np.nan_to_num(np.asarray(fields[layer["field"]], dtype=np.float64))
        if smooth_sigma:
            a = ndimage.gaussian_filter(a, smooth_sigma)
        if mode == "ridge":
            logger.debug(f"  Ridge-relative field for {layer['field']} ...")
            a = ridge_relative_field(a, **ridge_kwargs)
        out[name] = a.astype(np.float32)
    return out


# ---------------------------------------------------------------------------
# AMR levels
# ---------------------------------------------------------------------------


def find_core(
    data: np.ndarray,
    left_edge,
    cell_size,
    window: float = 1.0,
) -> dict:
    """
    Locate the densest gas, for cameras that follow a collapsing core.

    data : 3D array of the (raw, not logged) field, usually the finest AMR level.
    Returns positions in the same units as ``left_edge``/``cell_size``:
      "peak"     : centre of the densest cell
      "position" : field-weighted centroid of cells within ``window`` dex of the
                   peak (moves more smoothly than the single densest cell)
      "max"      : log10 of the peak value
    """
    a = np.asarray(data, dtype=np.float64)
    la = np.log10(np.clip(a, 1e-300, None))
    i = np.unravel_index(np.argmax(la), la.shape)
    dx = np.asarray(cell_size, dtype=np.float64)
    le = np.asarray(left_edge, dtype=np.float64)
    peak = le + (np.asarray(i) + 0.5) * dx
    sel = np.nonzero(la >= la[i] - window)
    w = a[sel]
    pos = le + (np.stack(sel, axis=1) + 0.5) * dx
    centroid = (pos * w[:, None]).sum(axis=0) / w.sum()
    return {"peak": peak.tolist(), "position": centroid.tolist(), "max": float(la[i])}


# ===========================================================================
# Surfaces: grid -> triangle mesh
# ===========================================================================


def _marching_cubes(volume, level, spacing=(1.0, 1.0, 1.0)):
    """scikit-image's marching cubes (Lewiner et al. 2003), imported only when needed."""
    try:
        from skimage.measure import marching_cubes
    except ImportError as e:
        raise ImportError("Surface extraction needs scikit-image: pip install scikit-image") from e
    return marching_cubes(volume, level=level, spacing=spacing)


def grid_to_surface(block, threshold: float, field: str = "density") -> Optional[SurfaceData]:
    """
    Isosurface of one field of a uniform grid (marching cubes), in data coordinates: voxel i
    is centred at left_edge + (i + 0.5) * cell, the same placement as the VDB export. Faces
    are wound outward (from high values to low), matching the normals. None if the field
    never reaches ``threshold``.
    """
    try:
        verts, faces, normals, _ = _marching_cubes(block.fields[field], level=threshold)
    except ValueError as e:
        logger.warning(f"  marching_cubes failed for {field}: {e}")
        return None
    le = np.asarray(block.left_edge, dtype=np.float64)
    re = np.asarray(block.right_edge, dtype=np.float64)
    cell = (re - le) / np.asarray(np.shape(block.fields[field])[:3], dtype=np.float64)
    verts = le + (np.asarray(verts, dtype=np.float64) + 0.5) * cell
    # marching cubes winds faces inward for "high inside": turn them outward
    faces = np.ascontiguousarray(np.asarray(faces)[:, ::-1])
    return SurfaceData(vertices=verts, faces=faces, normals=normals)


def poisson_chi(mask: np.ndarray, normal_k: int = 20, grid_sigma: float = 1.5, isovalue_pct: float = 50):
    """
    Step 3 of the ridge surface: a smooth indicator field ``chi`` whose isosurface at
    ``isovalue`` (returned with it) runs through the ridge voxels of ``mask``
    (Poisson reconstruction from ridge normals, via FFT).
    """
    shape = mask.shape
    logger.debug("STEP 3: Poisson Reconstruction")
    logger.debug(f"  Normal K     : {normal_k}")
    logger.debug(f"  Grid sigma   : {grid_sigma}")
    logger.debug(f"  Isovalue pct : {isovalue_pct}")

    z_pts, y_pts, x_pts = np.where(mask)
    points = np.column_stack([x_pts, y_pts, z_pts]).astype(np.float32)
    logger.debug(f"  Ridge points : {len(points)}")

    tree      = cKDTree(points)
    _, idx    = tree.query(points, k=normal_k)
    neighbors = points[idx]
    centered  = neighbors - neighbors.mean(axis=1, keepdims=True)
    cov       = np.einsum('nki,nkj->nij', centered, centered)
    _, eigvecs = np.linalg.eigh(cov)
    normals   = eigvecs[:, :, 0].astype(np.float32)

    outward   = points - points.mean(axis=0)
    flip_mask = np.einsum('ni,ni->n', normals, outward) < 0
    normals[flip_mask] *= -1
    logger.debug("  Normals      : computed")

    xi, yi, zi = x_pts.astype(int), y_pts.astype(int), z_pts.astype(int)
    nx_grid = np.zeros(shape, dtype=np.float32)
    ny_grid = np.zeros(shape, dtype=np.float32)
    nz_grid = np.zeros(shape, dtype=np.float32)
    np.add.at(nx_grid, (zi, yi, xi), normals[:, 0])
    np.add.at(ny_grid, (zi, yi, xi), normals[:, 1])
    np.add.at(nz_grid, (zi, yi, xi), normals[:, 2])
    nx_grid = ndimage.gaussian_filter(nx_grid, sigma=grid_sigma)
    ny_grid = ndimage.gaussian_filter(ny_grid, sigma=grid_sigma)
    nz_grid = ndimage.gaussian_filter(nz_grid, sigma=grid_sigma)
    logger.debug("  Normal field : splatted")

    divergence = (np.gradient(nx_grid, axis=2) +
                  np.gradient(ny_grid, axis=1) +
                  np.gradient(nz_grid, axis=0))

    div_fft          = np.fft.fftn(divergence)
    kx               = np.fft.fftfreq(shape[2]) * 2 * np.pi
    ky               = np.fft.fftfreq(shape[1]) * 2 * np.pi
    kz               = np.fft.fftfreq(shape[0]) * 2 * np.pi
    KZ, KY, KX       = np.meshgrid(kz, ky, kx, indexing='ij')
    lap_eig          = -(KX**2 + KY**2 + KZ**2)
    lap_eig[0, 0, 0] = 1.0
    chi_fft          = div_fft / lap_eig
    chi_fft[0, 0, 0] = 0.0
    chi              = np.real(np.fft.ifftn(chi_fft)).astype(np.float32)
    logger.debug(f"  Poisson      : solved, chi range [{chi.min():.4f}, {chi.max():.4f}]")

    isovalue = float(np.percentile(chi[zi, yi, xi], isovalue_pct))
    logger.debug(f"  Isovalue     : {isovalue:.6f}  (percentile {isovalue_pct})")
    return chi, isovalue


# ===========================================================================
# Particles
# ===========================================================================

def neighbour_smoothing_length(p, neighbours=64):
    """
    A smoothing length for particles that have none (dark matter, often stars): the kernel ends at the
    ``neighbours``-th nearest particle, the particle itself included, so it is small in a halo and
    large in a void. In a periodic box (``p.period``) neighbours across the edge count.
    """
    n = p.N
    x = np.array(p.coordinates, dtype=np.float64)
    if p.left_edge is not None:
        x -= np.asarray(p.left_edge, dtype=np.float64)
    period = np.zeros(3) if p.period is None else np.asarray(p.period, dtype=np.float64)
    for a in np.flatnonzero(period > 0):
        x[:, a] %= period[a]
        x[x[:, a] >= period[a], a] = 0.0      # a tiny negative number % period rounds up to the period
    radius = np.zeros(n)
    if n > 1:
        tree = cKDTree(x, boxsize=period)
        order = tree.indices                  # particles next to each other in the tree: much faster
        for i in range(0, n, 1_000_000):      # in parts, to keep the memory for the answers small
            part = order[i:i + 1_000_000]
            radius[part] = tree.query(x[part], k=[min(neighbours, n)], workers=-1)[0][:, 0]
    return radius / p.kernel_gamma


def crop_particles(p, box, smoothing_length=None, kernel_scale=1.0, mask=None):
    """
    Particles (optionally only those inside ``box`` = {"center": [x, y, z], "size": L},
    and only where ``mask`` is True), with the field named ``smoothing_length`` times ``kernel_scale``.
    Inside a box, positions are shifted so the box is centred on the origin and the
    domain becomes the box; a particle is kept only if its whole kernel is inside (only its
    centre, if no ``smoothing_length`` is named). The box does not wrap, also when the domain is periodic.
    """
    if mask is not None:
        p = p.filter(np.asarray(mask, dtype=bool))
    h = None if smoothing_length is None else np.asarray(p[smoothing_length]) * kernel_scale
    if h is not None and kernel_scale != 1.0:
        p = replace(p, fields=SPHFields({**p.fields.data, smoothing_length: h}))
    if not box:
        return p
    center = np.asarray(box.get("center", [0.0, 0.0, 0.0]), dtype=np.float64)
    half = float(box["size"]) / 2.0
    x = np.asarray(p.coordinates) - center
    inside = np.all(np.abs(x) < (half if h is None else half - h[:, None]), axis=1)
    return replace(p.filter(inside), coordinates=x[inside], left_edge=np.full(3, -half), right_edge=np.full(3, half),
                   period=None)
