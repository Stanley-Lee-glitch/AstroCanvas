import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree
import matplotlib.pyplot as plt
from .volume_data import GridBlock
from .surface_data import SurfaceData
from .field_ops import detect_ridges
from typing import Union, List, Dict

import logging
logger = logging.getLogger("astrocanvas")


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


def write_obj(path, vertices, faces, normals=None):
    """Write a triangle mesh as Wavefront .obj (no extra dependency)."""
    with open(path, "w") as fh:
        for v in vertices:
            fh.write(f"v {v[0]:.7g} {v[1]:.7g} {v[2]:.7g}\n")
        if normals is not None:
            for n in normals:
                fh.write(f"vn {n[0]:.6g} {n[1]:.6g} {n[2]:.6g}\n")
            for f in np.asarray(faces) + 1:
                fh.write(f"f {f[0]}//{f[0]} {f[1]}//{f[1]} {f[2]}//{f[2]}\n")
        else:
            for f in np.asarray(faces) + 1:
                fh.write(f"f {f[0]} {f[1]} {f[2]}\n")

# Method 1: Isosurface Extraction

def grid_to_surface(
    grid_data   : GridBlock,
    threshold   : float,
    field       : str = None,
    # --- Parameters of surface ---
    build_obj   : bool = False,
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

    if build_obj:
        obj_path = f"{field}_surface.obj"
        write_obj(obj_path, verts, faces, normals)
        logger.debug(f"  Exported  : {obj_path}")

    if plot_surface:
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
    passed through to grid_to_surface for every field (e.g. build_obj, center,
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
    build_obj        = False,   # If True, export mesh as .obj file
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
    build_obj        : bool         If True, export mesh as .obj file
    center           : bool         If True, center the surface at the origin (default True)

    """
    if field is None:
        field = list(grid_data.fields.keys())[0] if len(grid_data.fields) == 1 else "density"
        
    volume = grid_data.fields[field]
    shape = volume.shape

    logger.debug(f"Running Ridge Surface Extraction for field {field}...")
    logger.debug(f"{'-'*50}")
    # STEP 1 + 2: Ridge detection (Hessian + NMS) and component filtering, shared with
    # the "ridge" band mode of write_volume(bands=...) (see field_ops.py)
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
    logger.debug(f"STEP 3: Poisson Reconstruction")
    logger.debug(f"  Normal K     : {normal_k}")
    logger.debug(f"  Grid sigma   : {grid_sigma}")
    logger.debug(f"  Isovalue pct : {isovalue_pct}")

    z_pts, y_pts, x_pts = np.where(cleaned_mask)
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

    isovalue = np.percentile(chi[zi, yi, xi], isovalue_pct)
    logger.debug(f"  Isovalue     : {isovalue:.6f}  (percentile {isovalue_pct})")

    verts, faces, _, _ = _marching_cubes(chi, level=isovalue)
    verts = _place_vertices(verts, grid_data, scale=scale, center=center)
    logger.debug(f"  Placed in the box {grid_data.left_edge} .. {grid_data.right_edge}, scale {scale}")
    

    logger.debug(f"\n  {'-'*44}")
    logger.debug(f"  Final Surface:")
    logger.debug(f"  Vertices : {len(verts)}")
    logger.debug(f"  Faces    : {len(faces)}")
    logger.debug(f"  {'-'*44}\n")
    
    if build_obj:
        obj_path = f"{field}_surface.obj"
        write_obj(obj_path, verts, faces)
        logger.debug(f"  Exported     : {obj_path}")

    if plot_check:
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