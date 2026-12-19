"""
Field calculations on uniform grids (numpy / scipy only: arrays in, arrays out).

No file I/O here: export/vdb.py (volume bands) and the surface functions below
use the same ridge and band code, so the mesh path and the volume path share one
implementation. Also here: surfaces (grid -> triangle mesh), the AMR helpers, and
cropping particles to a box / merging meshes for the pipeline steps.

Ridge detection (used by ``grid_to_ridge_surface`` and the "ridge" band mode)
------------------------------------------------------------------------------
  hessian_ridge_mask       step 1: Hessian eigenvalues + non-maximum suppression
  filter_ridge_components  step 2: drop small connected components
  detect_ridges            steps 1 + 2 with the usual printed diagnostics
  ridge_relative_field     field / height of the nearest ridge

Band (glass shell) fields
-------------------------
  band_grid_name           VDB grid name for a layer
  band_fields              the field each layer is drawn on ("contour" or "ridge")
  band_gradient_name       VDB grid name of a layer's gradient
  band_gradient_fields     gradient of each band field near its shell (for live shading)
  band_crossings           typical number of shell crossings along a line of sight

AMR levels
----------
  fill_from_finer          fill the cells of a coarse level that a finer level covers
  find_core                position of the densest gas (for core-tracking cameras)
"""

from typing import Dict, List, Optional, Tuple

import numpy as np
from scipy import ndimage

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
        logger.debug(f"STEP 1: Ridge Detection")
        logger.debug(f"  Volume shape : {np.shape(volume)}")
        logger.debug(f"  Sigma        : {sigma}")
        logger.debug(f"  Lambda pct   : {lambda_pct}")
    raw_mask, smoothed = hessian_ridge_mask(volume, sigma=sigma, lambda_pct=lambda_pct, verbose=verbose,
                                           log_transform=log_transform)
    if verbose:
        logger.debug(f"STEP 2: Component Filtering")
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



def band_gradient_name(layer: dict) -> str:
    """VDB grid name of a layer's gradient: ``<band grid>_grad``."""
    return f"{band_grid_name(layer)}_grad"


def band_gradient_fields(
    arrays: Dict[str, np.ndarray],
    layers: List[dict],
    cell_size: float,
    smooth_sigma: float = 0.7,
    cutoff: float = 3.0,
) -> Dict[str, np.ndarray]:
    """
    Gradient of each layer's band field (from ``band_fields``), keyed by
    ``band_gradient_name``. Arrays of shape (nx, ny, nz, 3), in field units per
    world unit, and exactly 0 farther than ``cutoff`` x width from the shell, so the
    VDB stores only the voxels near each shell.

    The direction is the shell normal; the length says how thin the shell is (a
    Gaussian band of width w across a gradient g is sqrt(2 pi) w / |g| thick). A
    volume shader uses both to light the shell like a surface (bright at grazing
    angles, see-through face-on) with the same brightness however thick it is:
    ``glass_bands.create_live_glass_material``.

    cell_size    : voxel size in world units (after normalisation)
    smooth_sigma : Gaussian smoothing (voxels) before the derivative, for smooth normals
    """
    out = {}
    for layer in layers:
        name = band_gradient_name(layer)
        if name in out:
            continue
        a = np.asarray(arrays[band_grid_name(layer)], dtype=np.float32)
        s = ndimage.gaussian_filter(a, smooth_sigma) if smooth_sigma else a
        g = np.stack(np.gradient(s, float(cell_size)), axis=-1).astype(np.float32)
        g[np.abs(a - float(layer["level"])) > cutoff * float(layer["width"])] = 0.0
        out[name] = g
    return out


def band_crossings(
    arrays: Dict[str, np.ndarray],
    gradients: Dict[str, np.ndarray],
    layers: List[dict],
    cell_size: float,
) -> Dict[str, float]:
    """
    Median number of times a line of sight crosses each layer's shell (over the
    lines that cross it at least once, along x, y and z), keyed by band grid name.
    A layer made of many stacked sheets (ridge mode) crosses often and would look
    brighter than a single shell; the live shader divides by this, like the
    composite normalises each layer to its own brightest pixels.
    """
    out = {}
    for layer in layers:
        name = band_grid_name(layer)
        if name in out:
            continue
        a = np.asarray(arrays[name], dtype=np.float32)
        g = gradients[band_gradient_name(layer)]
        w = float(layer["width"])
        dens = np.exp(-0.5 * ((a - float(layer["level"])) / w) ** 2) / (np.sqrt(2 * np.pi) * w)
        meds = []
        for axis in range(3):
            proj = (dens * np.abs(g[..., axis])).sum(axis) * float(cell_size)
            hit = proj[proj > 0.5]
            if hit.size:
                meds.append(float(np.median(hit)))
        out[name] = round(float(np.mean(meds)), 3) if meds else 1.0
    return out


# ---------------------------------------------------------------------------
# AMR levels
# ---------------------------------------------------------------------------

def fill_from_finer(
    coarse: np.ndarray,
    coarse_left_edge,
    coarse_cell_size,
    fine: np.ndarray,
    fine_left_edge,
    refine_by: int,
    hole: Optional[np.ndarray] = None,
) -> np.ndarray:
    """
    Fill the cells of ``coarse`` that are covered only by a finer level with the
    average of the ``refine_by**3`` fine cells inside each of them.

    ``hole`` marks the cells to fill (default: cells equal to 0, which is what yt's
    ``covering_grid`` leaves where only a finer level has data). Proper nesting is
    assumed, so the fine box starts on a whole coarse cell. Returns a new array.
    """
    out = np.array(coarse, copy=True)
    hole = (out == 0) if hole is None else np.asarray(hole, dtype=bool)
    r = int(refine_by)
    dx = np.asarray(coarse_cell_size, dtype=np.float64)
    i0 = np.round((np.asarray(fine_left_edge, dtype=np.float64)
                   - np.asarray(coarse_left_edge, dtype=np.float64)) / dx).astype(int)
    n = np.array(fine.shape) // r
    f = np.asarray(fine)[: n[0] * r, : n[1] * r, : n[2] * r]
    avg = f.reshape(n[0], r, n[1], r, n[2], r).mean(axis=(1, 3, 5))
    sl = tuple(slice(i0[k], i0[k] + n[k]) for k in range(3))
    sub, subhole = out[sl], hole[sl]
    sub[subhole] = avg[subhole]
    out[sl] = sub
    return out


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

from typing import Union, List, Dict  # noqa: E402
from scipy import ndimage  # noqa: E402
from scipy.spatial import cKDTree  # noqa: E402
from ..load.volume_data import GridBlock  # noqa: E402
from ..export.h5 import SurfaceData  # noqa: E402

def _marching_cubes(volume, level, spacing=(1.0, 1.0, 1.0)):
    """scikit-image's marching cubes (Lewiner et al. 2003), imported only when needed."""
    try:
        from skimage.measure import marching_cubes
    except ImportError as e:
        raise ImportError("Surface extraction needs scikit-image: pip install scikit-image") from e
    return marching_cubes(volume, level=level, spacing=spacing)


def _place_vertices(verts_index, grid_data, scale=1.0, center=True):
    """
    Voxel-index vertex positions -> world positions. Voxel i is centred at
    left_edge + (i + 0.5) * cell, the same placement as the VDB export. center=True
    puts the box centre (not the mesh centroid) at the origin, so a sequence of
    surfaces does not jump from frame to frame.
    """
    le = np.asarray(grid_data.left_edge, dtype=np.float64)
    re = np.asarray(grid_data.right_edge, dtype=np.float64)
    cell = (re - le) / np.asarray(grid_data.dims, dtype=np.float64)
    pos = le + (np.asarray(verts_index, dtype=np.float64) + 0.5) * cell
    if center:
        pos -= (le + re) / 2.0
    return pos * scale


# Method 1: Isosurface Extraction

def grid_to_surface(
    grid_data   : GridBlock,
    threshold   : float,
    field       : str = None,
    # --- Parameters of surface ---
    center      : bool = True,
    scale       : float = 1.0,
    # --- Plotting Check ---
    plot_surface: bool = True,
    axis        : int  = 0,
    slice_idx   : int  = None,
    path        : str  = None,
) -> SurfaceData:
    """
    Extract an isosurface from a single 3D grid field using marching cubes.
    """
    if field is None:
        field = list(grid_data.fields.keys())[0] if len(grid_data.fields) == 1 else "density"

    logger.debug(f"Running Isosurface Extraction for field {field} at threshold {threshold}...")
    logger.debug(f"{'-'*50}")

    try:
        verts, faces, normals, _ = _marching_cubes(grid_data.fields[field], level=threshold)
    except ValueError as e:
        logger.warning(f"  marching_cubes failed for {field}: {e}")
        return None

    logger.debug(f"  Vertices  : {len(verts)}")
    logger.debug(f"  Faces     : {len(faces)}")

    verts = _place_vertices(verts, grid_data, scale=scale, center=center)
    logger.debug(f"  Placed in the box {grid_data.left_edge} .. {grid_data.right_edge}"
          f"{' (centred on the box centre)' if center else ''}, scale {scale}")


    if plot_surface:
        import matplotlib.pyplot as plt
        field_volume = grid_data.fields[field]
        s_idx = slice_idx if slice_idx is not None else field_volume.shape[axis] // 2
        slice_2d = np.take(field_volume, s_idx, axis=axis)

        fig, ax = plt.subplots(figsize=(6, 6))
        im = ax.imshow(slice_2d, cmap='viridis', origin='lower')
        ax.contour(slice_2d, levels=[threshold], colors='red', linewidths=1.5)
        plt.colorbar(im, ax=ax)
        ax.set_title(f"Isosurface Extraction  |  field='{field}'  index={s_idx}\nthreshold={threshold}")
        plt.tight_layout()
        output_path = path if path is not None else f"{field}_isosurface.png"
        plt.savefig(output_path, dpi=150)
        plt.show()
        logger.debug(f"  Saved        : {output_path}")

    logger.debug(f"{'='*50}\n")
    return SurfaceData(vertices=verts, faces=faces, normals=normals)


def grid_to_surfaces(
    grid_data : GridBlock,
    threshold : float,
    fields    : Union[str, List[str]] = None,
    **kwargs,
) -> Dict[str, SurfaceData]:
    """
    Run grid_to_surface across multiple fields. Extra keyword arguments are
    passed through to grid_to_surface for every field (e.g. center,
    scale, plot_surface, axis, slice_idx).

    Parameters
    ----------
    fields : str | list[str] | None   Field name(s) (default: all fields in grid_data)

    Returns
    -------
    dict[str, SurfaceData]   One entry per successfully extracted field.
                              Fields that fail marching_cubes are skipped with a warning
                              and simply omitted from the result.
    """
    if fields is None:
        fields = list(grid_data.fields.keys())
    elif isinstance(fields, str):
        fields = [fields]

    surfaces = {}
    for field in fields:
        result = grid_to_surface(grid_data, threshold, field=field, **kwargs)
        if result is not None:
            surfaces[field] = result
        else:
            logger.warning(f"  Skipping '{field}' due to extraction failure.")
            logger.debug(f"{'='*50}\n")

    return surfaces


def poisson_chi(mask: np.ndarray, normal_k: int = 20, grid_sigma: float = 1.5, isovalue_pct: float = 50):
    """
    Step 3 of the ridge surface: a smooth indicator field ``chi`` whose isosurface at
    ``isovalue`` (returned with it) runs through the ridge voxels of ``mask``
    (Poisson reconstruction from ridge normals, via FFT).
    """
    shape = mask.shape
    logger.debug(f"STEP 3: Poisson Reconstruction")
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
    logger.debug(f"  Normals      : computed")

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
    logger.debug(f"  Normal field : splatted")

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



# Method 2: Ridge Surface Extraction

def grid_to_ridge_surface(
    grid_data   : GridBlock,
    field       : str  = None,
    # --- Step 1: Ridge Detection ---
    sigma            = 1.2,    # Gaussian smoothing. Higher = smoother, loses fine detail
    lambda_pct       = 10,     # Percentile of l3 threshold. Higher = more surface (looser)
    # --- Step 2: Component Filtering ---
    min_cluster_size = 250,    # Remove components smaller than this
    # --- Step 3: Poisson Reconstruction ---
    normal_k         = 20,     # Neighbors for normal estimation
    grid_sigma       = 1.5,    # Normal field smoothing
    isovalue_pct     = 50,     # 50=median. Lower=expand surface, Higher=shrink
    # --- Quick Checks ---
    plot_check       = True,   # If True, plot all three diagnostic figures: raw ridge, cleaned ridge, chi+contour
    path             = None,   # If not None, save the diagnostic figure to this path
    print_components = True,   # Print component size table after filtering
    axis             = 0,      # Axis to slice diagnostic plots along: 'x', 'y', or 'z'
    slice_idx        = None,   # Index along `axis` for diagnostic plots (default: middle)
    # --- Parameter of Surface ---
    center           = True,   # If True, center the surface at the origin
    scale            = 1.0,    # The scale factor for the surface (from the width of GridBlock)
):
    """
    Extract a surface from a 3D volume by detecting intensity ridges.

    Steps
    -----
    1) Ridge detection via Hessian eigenvalues + non-maximum suppression (NMS)
    2) Connected component filtering to remove small isolated pieces
    3) Poisson surface reconstruction via FFT to produce a smooth mesh

    Parameters
    ----------
    grid_data        : GridBlock    The grid data containing the 3D volume
    field            : str          The field to extract the surface from
    sigma            : float        Gaussian smoothing before Hessian (default 1.2)
    lambda_pct       : int          Percentile of l3 for surface threshold (default 10)
    min_cluster_size : int          Min voxels to keep a connected component (default 250)
    normal_k         : int          KNN neighbors for normal estimation (default 20)
    grid_sigma       : float        Smoothing of normal vector field (default 1.5)
    isovalue_pct     : int          Percentile of chi at ridge for isovalue (default 50)
    scale            : float        Scale factor for the surface (default 1.0)
    plot_check       : bool         Plot ridge detection and surface result (default True)
    print_components : bool         Print connected component table (default True)
    axis             : int          0 for z-axis, 1 for y-axis, 2 for x-axis (default: z)
    slice_idx:       : int          Index along `axis` for plot  (default: middle)
    center           : bool         If True, center the surface at the origin (default True)

    """
    if field is None:
        field = list(grid_data.fields.keys())[0] if len(grid_data.fields) == 1 else "density"
        
    volume = grid_data.fields[field]
    shape = volume.shape

    logger.debug(f"Running Ridge Surface Extraction for field {field}...")
    logger.debug(f"{'-'*50}")
    # STEP 1 + 2: Ridge detection (Hessian + NMS) and component filtering, shared with
    # the "ridge" band mode of write_volume(bands=...) (see detect_ridges above)
    ridges = detect_ridges(
        volume,
        sigma=sigma,
        lambda_pct=lambda_pct,
        min_cluster_size=min_cluster_size,
        print_components=print_components,
        verbose=True,
    )
    cleaned_mask = ridges["mask"]
    thin_ridge_mask = ridges["raw_mask"]
    smoothed = ridges["smoothed"]

    # STEP 3: Poisson Surface Reconstruction
    chi, isovalue = poisson_chi(cleaned_mask, normal_k=normal_k, grid_sigma=grid_sigma, isovalue_pct=isovalue_pct)
    zi, yi, xi = np.where(cleaned_mask)

    verts, faces, _, _ = _marching_cubes(chi, level=isovalue)
    verts = _place_vertices(verts, grid_data, scale=scale, center=center)
    logger.debug(f"  Placed in the box {grid_data.left_edge} .. {grid_data.right_edge}, scale {scale}")
    

    logger.debug(f"\n  {'-'*44}")
    logger.debug(f"  Final Surface:")
    logger.debug(f"  Vertices : {len(verts)}")
    logger.debug(f"  Faces    : {len(faces)}")
    logger.debug(f"  {'-'*44}\n")
    

    if plot_check:
        import matplotlib.pyplot as plt
        shape = volume.shape
        s_idx = slice_idx if slice_idx is not None else shape[axis] // 2
        
        smoothed_slice = np.take(smoothed, s_idx, axis=axis)
        raw_ridge_slice = np.take(thin_ridge_mask, s_idx, axis=axis)
        cleaned_slice = np.take(cleaned_mask, s_idx, axis=axis)
        chi_slice = np.take(chi, s_idx, axis=axis)

        fig, axes = plt.subplots(1, 3, figsize=(15, 5))
        fig.suptitle(f"Ridge Surface Extraction  |  field='{field}'  axis={axis}, index={s_idx}")

        # Panel 1: raw detected ridge
        axes[0].imshow(smoothed_slice, cmap='gray', origin='lower')
        r0, c0 = np.where(raw_ridge_slice)
        axes[0].scatter(c0, r0, color='red', s=1)
        axes[0].set_title(f"Step 1: Raw Ridge  (n={thin_ridge_mask.sum()})")

        # Panel 2: cleaned ridge
        axes[1].imshow(smoothed_slice, cmap='gray', origin='lower')
        r1, c1 = np.where(cleaned_slice)
        axes[1].scatter(c1, r1, color='lime', s=1)
        axes[1].set_title(f"Step 2: Cleaned Ridge  (n={cleaned_mask.sum()}, min={min_cluster_size})")

        # Panel 3: chi field + isocontour
        im3 = axes[2].imshow(chi_slice, cmap='RdBu', origin='lower')
        axes[2].contour(chi_slice, levels=[isovalue], colors='yellow', linewidths=1.5)
        plt.colorbar(im3, ax=axes[2])
        axes[2].set_title(f"Step 3: Chi Field + Isocontour\nisovalue={isovalue:.4f} (pct={isovalue_pct})")

        plt.tight_layout()
        
        output_path = path if path is not None else f"{field}_ridge_surface.png"
        plt.savefig(output_path, dpi=150)
        plt.show()
        logger.debug(f"  Saved        : {output_path}")
        logger.debug(f"  {'='*50}\n")

    return SurfaceData(vertices=verts, faces=faces)


# ===========================================================================
# Particles and meshes
# ===========================================================================

def crop_particles(p, box, kernel_scale=1.0, mask=None):
    """
    Particles (optionally only those inside ``box`` = {"center": [x, y, z], "size": L},
    and only where ``mask`` is True), with smoothing lengths times ``kernel_scale``.
    Inside a box, positions are shifted so the box is centred on the origin and the
    domain becomes the box; a particle is kept only if its whole kernel is inside.
    """
    from ..load.particle_data import SPHParticleData
    h = np.asarray(p.smoothing_lengths) * kernel_scale
    if not box and mask is not None:
        p = p.filter(np.asarray(mask, dtype=bool))
        h = np.asarray(p.smoothing_lengths) * kernel_scale
    if not box:
        if kernel_scale == 1.0:
            return p
        return SPHParticleData(coordinates=p.coordinates, smoothing_lengths=h, masses=p.masses,
                               densities=p.densities, fields=p.fields, time=p.time, units=p.units,
                               left_edge=p.left_edge, right_edge=p.right_edge)
    center = np.asarray(box.get("center", [0.0, 0.0, 0.0]), dtype=np.float64)
    half = float(box["size"]) / 2.0
    x = np.asarray(p.coordinates) - center
    keep = np.all(np.abs(x) < half - h[:, None], axis=1)
    if mask is not None:
        keep &= np.asarray(mask, dtype=bool)
    return SPHParticleData(coordinates=x[keep], smoothing_lengths=h[keep], masses=np.asarray(p.masses)[keep],
                           densities=np.asarray(p.densities)[keep], time=p.time, units=p.units,
                           fields=p.fields.filter(keep), left_edge=np.full(3, -half), right_edge=np.full(3, half))


def merge_surfaces(surfaces):
    """Concatenate SurfaceData objects into one."""
    surfaces = [s for s in surfaces if s is not None and np.asarray(s.vertices).size and np.asarray(s.faces).size]
    if not surfaces:
        raise ValueError("No valid surfaces to merge.")
    if len(surfaces) == 1:
        return surfaces[0]
    vertices, faces, normals, offset = [], [], [], 0
    for s in surfaces:
        v = np.asarray(s.vertices, dtype=float)
        vertices.append(v)
        faces.append(np.asarray(s.faces, dtype=int) + offset)
        if s.normals is not None:
            normals.append(np.asarray(s.normals, dtype=float))
        offset += v.shape[0]
    return type(surfaces[0])(vertices=np.concatenate(vertices), faces=np.concatenate(faces),
                             normals=np.concatenate(normals) if len(normals) == len(vertices) else None)


def drop_faces_inside(surface, left_edge, right_edge):
    """Remove triangles whose centroid lies inside the box (covered by a finer AMR level)."""
    if surface is None:
        return None
    v = np.asarray(surface.vertices, dtype=float)
    f = np.asarray(surface.faces, dtype=int)
    c = v[f].mean(axis=1)
    keep = ~np.all((c > np.asarray(left_edge)) & (c < np.asarray(right_edge)), axis=1)
    return type(surface)(vertices=v, faces=f[keep], normals=surface.normals)
