"""
SPH kernel and scatter implementation adapted from swiftsimio
(https://github.com/SWIFTSIM/swiftsimio).

"""

import numpy as np
from numba import jit, prange, get_num_threads
from ..load.particle_data import SPHParticleData
from ..load.volume_data import GridBlock
from typing import Union, List

import logging
logger = logging.getLogger("astrocanvas")

# Taken from Dehnen & Aly 2012
kernel_gamma = 1.936492
kernel_constant = 21.0 * 0.31830988618379067154 / 2.0


@jit(nopython=True, fastmath=True)
def kernel(r: Union[float, np.float32], H: Union[float, np.float32]) -> float:    
    """
    Kernel implementation for swiftsimio.

    Parameters
    ----------
    r : float or np.float32
        Distance from particle.

    H : float or np.float32
        Kernel width (i.e. radius of compact support of kernel).

    Returns
    -------
    float
        Contribution to density by particle at distance `r`.

    Notes
    -----
    Swiftsimio uses the Wendland-C2 kernel as described in [1]_.

    References
    ----------
    .. [1] Dehnen W., Aly H., 2012, MNRAS, 425, 1068
    """
    inverse_H = 1.0 / H
    ratio = r * inverse_H

    kernel = 0.0

    if ratio < 1.0:
        one_minus_ratio = 1.0 - ratio
        one_minus_ratio_2 = one_minus_ratio * one_minus_ratio
        one_minus_ratio_4 = one_minus_ratio_2 * one_minus_ratio_2

        kernel = max(one_minus_ratio_4 * (1.0 + 4.0 * ratio), 0.0)

        kernel *= kernel_constant * inverse_H * inverse_H * inverse_H

    return kernel

"""
Basic volume render for SPH data.

Takes the 3D positions of the particles and projects them onto a grid.
"""

@jit(nopython=True, parallel=True, fastmath=True)
def scatter(
    x: np.float64,
    y: np.float64,
    z: np.float64,
    m: np.float32,
    h: np.float32,
    res: int,
    box_x: np.float64 = 0.0,
    box_y: np.float64 = 0.0,
    box_z: np.float64 = 0.0,
) -> np.ndarray:
    """
    Create a weighted voxel grid using race-free Z-slab parallelization.

    Computes contributions to a voxel grid from particles with positions
    (`x`,`y`,`z`) with smoothing lengths `h` weighted by quantities `m`.
    This includes periodic boundary effects.

    Parameters
    ----------
    x : np.ndarray[np.float64]
        Array of x-positions of the particles. Must be bounded by [0, 1].

    y : np.ndarray[np.float64]
        Array of y-positions of the particles. Must be bounded by [0, 1].

    z : np.ndarray[np.float64]
        Array of z-positions of the particles. Must be bounded by [0, 1].

    m : np.ndarray[np.float32]
        Array of masses (or otherwise weights) of the particles.

    h : np.ndarray[np.float32]
        Array of smoothing lengths of the particles.

    res : int
        The number of voxels along one axis, i.e. this returns a cube
        of res * res * res.

    box_x : np.float64
        Box size in x, in the same rescaled length units as x, y and z.
        Used for periodic wrapping.

    box_y : np.float64
        Box size in y, in the same rescaled length units as x, y and z.
        Used for periodic wrapping.

    box_z : np.float64
        Box size in z, in the same rescaled length units as x, y and z.
        Used for periodic wrapping.

    Returns
    -------
    np.ndarray[np.float32, np.float32, np.float32]
        Voxel grid of quantity.

    Notes
    -----
    Parallelizes across disjoint cyclic Z-slabs using ``numba.prange`` so each
    thread writes to a mutually exclusive set of ``z`` planes with zero race
    conditions and zero extra grid memory.
    """
    # Output np.array for our image
    image = np.zeros((res, res, res), dtype=np.float32)
    n_particles = len(x)
    if res <= 0 or n_particles == 0:
        return image

    maximal_array_index = np.int32(res) - 1

    # Change that integer to a float, we know that our x, y are bounded
    # by [0, 1].
    float_res = np.float32(res)
    pixel_width = 1.0 / float_res

    # We need this for combining with the x_pos and y_pos variables.
    float_res_64 = np.float64(res)

    # If the kernel width is smaller than this, we drop to just PIC method
    drop_to_single_cell = pixel_width * 0.5

    # Pre-calculate this constant for use with the above
    inverse_cell_volume = float_res * float_res * float_res

    if box_x == 0.0:
        xshift_min = 0
        xshift_max = 1
    else:
        xshift_min = -1  # x_min is always at x=0
        xshift_max = int(np.ceil(1 / box_x) + 1)  # tile the box to cover [0, 1]
    if box_y == 0.0:
        yshift_min = 0
        yshift_max = 1
    else:
        yshift_min = -1  # y_min is always at y=0
        yshift_max = int(np.ceil(1 / box_y) + 1)  # tile the box to cover [0, 1]
    if box_z == 0.0:
        zshift_min = 0
        zshift_max = 1
    else:
        zshift_min = -1  # z_min is always at z=0
        zshift_max = int(np.ceil(1 / box_z) + 1)  # tile the box to cover [0, 1]

    # Partition z-planes into contiguous slabs of thickness `slab_size` and assign
    # them cyclically across workers for load balance and cache locality.
    n_threads = get_num_threads()
    slab_size = np.int32(4) if res >= n_threads * 4 else np.int32(1)
    n_slabs = (np.int32(res) + slab_size - 1) // slab_size
    n_workers = n_threads if n_threads < n_slabs else n_slabs
    if n_workers < 1:
        n_workers = 1

    for worker in prange(n_workers):
        for i in range(n_particles):
            x_pos_original = x[i]
            y_pos_original = y[i]
            z_pos_original = z[i]
            mass = m[i]
            hsml = h[i]

            # SWIFT stores hsml as the FWHM.
            kernel_width = kernel_gamma * hsml
            cells_spanned = np.int32(1.0 + kernel_width * float_res)

            # Loop over z periodic copies first so particles outside this worker's
            # Z-slabs are skipped before touching x/y.
            for zshift in range(zshift_min, zshift_max):
                z_pos = z_pos_original + zshift * box_z
                particle_cell_z = np.int32(np.floor(float_res_64 * z_pos))

                if kernel_width < drop_to_single_cell:
                    if (
                        particle_cell_z < 0
                        or particle_cell_z > maximal_array_index
                        or (particle_cell_z // slab_size) % n_workers != worker
                    ):
                        continue

                    for xshift in range(xshift_min, xshift_max):
                        x_pos = x_pos_original + xshift * box_x
                        particle_cell_x = np.int32(np.floor(float_res_64 * x_pos))
                        if particle_cell_x < 0 or particle_cell_x > maximal_array_index:
                            continue
                        for yshift in range(yshift_min, yshift_max):
                            y_pos = y_pos_original + yshift * box_y
                            particle_cell_y = np.int32(np.floor(float_res_64 * y_pos))
                            if particle_cell_y < 0 or particle_cell_y > maximal_array_index:
                                continue
                            image[
                                particle_cell_x, particle_cell_y, particle_cell_z
                            ] += mass * inverse_cell_volume
                else:
                    z_lo = max(np.int32(0), particle_cell_z - cells_spanned)
                    z_hi = min(particle_cell_z + cells_spanned, maximal_array_index + 1)
                    if z_lo >= z_hi:
                        continue

                    slab_lo = z_lo // slab_size
                    slab_hi = (z_hi - 1) // slab_size
                    rem = slab_lo % n_workers
                    offset = worker - rem
                    if offset < 0:
                        offset += n_workers
                    first_slab = slab_lo + offset
                    if first_slab > slab_hi:
                        continue

                    for xshift in range(xshift_min, xshift_max):
                        x_pos = x_pos_original + xshift * box_x
                        particle_cell_x = np.int32(np.floor(float_res_64 * x_pos))
                        x_lo = max(np.int32(0), particle_cell_x - cells_spanned)
                        x_hi = min(
                            particle_cell_x + cells_spanned, maximal_array_index + 1
                        )
                        if x_lo >= x_hi:
                            continue

                        for yshift in range(yshift_min, yshift_max):
                            y_pos = y_pos_original + yshift * box_y
                            particle_cell_y = np.int32(np.floor(float_res_64 * y_pos))
                            y_lo = max(np.int32(0), particle_cell_y - cells_spanned)
                            y_hi = min(
                                particle_cell_y + cells_spanned,
                                maximal_array_index + 1,
                            )
                            if y_lo >= y_hi:
                                continue

                            for cell_x in range(x_lo, x_hi):
                                distance_x = (
                                    np.float32(cell_x) + 0.5
                                ) * pixel_width - np.float32(x_pos)
                                distance_x_2 = distance_x * distance_x
                                for cell_y in range(y_lo, y_hi):
                                    distance_y = (
                                        np.float32(cell_y) + 0.5
                                    ) * pixel_width - np.float32(y_pos)
                                    distance_y_2 = distance_y * distance_y
                                    s = first_slab
                                    while s <= slab_hi:
                                        cz_lo = max(z_lo, s * slab_size)
                                        cz_hi = min(z_hi, (s + 1) * slab_size)
                                        for cell_z in range(cz_lo, cz_hi):
                                            distance_z = (
                                                np.float32(cell_z) + 0.5
                                            ) * pixel_width - np.float32(z_pos)
                                            distance_z_2 = distance_z * distance_z

                                            r = np.sqrt(
                                                distance_x_2
                                                + distance_y_2
                                                + distance_z_2
                                            )

                                            kernel_eval = kernel(r, kernel_width)

                                            image[cell_x, cell_y, cell_z] += (
                                                mass * kernel_eval
                                            )
                                        s += n_workers

    return image

# Convert SPH particle data to a cubic GridBlock
def sph_to_grid(
    particle_data: SPHParticleData,
    fields: Union[str, List[str]] = None,
    res: int = 256,
    intensive: bool = True,
    center: bool = True,
    ) -> GridBlock :
    """
    Deposit SPH particles onto a res^3 grid with the Wendland-C2 kernel.

    The grid is a cube of side L = the longest side of the particle domain, starting
    at the domain's left edge (a non-cubic domain gets empty space on its short
    sides, so every voxel is a cube and kernels stay round).

    fields    : particle fields to deposit. "density" is always the SPH mass density,
                sum_j m_j W(r - r_j, h_j), in the dataset's mass / length^3 units.
    intensive : True  -> field = sum m f / rho W / sum m / rho W (a kernel-weighted
                         average, for temperatures, fractions, ...)
                False -> field = sum f W (a per-volume deposit of an extensive field)
    center    : place the grid centre at the origin instead of at the domain centre.
    """
    if isinstance(fields, str):
        fields = [fields]

    if fields is None:
        fields = list(particle_data.fields.keys())
        if "density" not in fields:
            fields.append("density")

    logger.debug(f"Converting SPH particle data to grid with resolution {res} and field(s) {fields}...")
    logger.debug(f"{'-'*50}")

    domain_left = np.asarray(particle_data.left_edge, dtype=np.float64)
    domain_right = np.asarray(particle_data.right_edge, dtype=np.float64)
    boxsize = domain_right - domain_left
    side = float(boxsize.max())
    if not np.allclose(boxsize, side):
        logger.debug(f"  Domain {boxsize} is not cubic; using a cube of side {side:.6g}.")
    logger.debug(f"  Boxsize: {boxsize}")

    # positions in [0, 1] of the cube that starts at the domain's left edge
    rel = (np.asarray(particle_data.coordinates, dtype=np.float64) - domain_left) / side
    x = np.ascontiguousarray(rel[:, 0])
    y = np.ascontiguousarray(rel[:, 1])
    z = np.ascontiguousarray(rel[:, 2])
    h = (np.asarray(particle_data.smoothing_lengths, dtype=np.float64) / side).astype(np.float32)
    outside = np.any((rel < 0.0) | (rel > 1.0), axis=1).sum()
    if outside:
        logger.warning(f"  {outside} particles lie outside the domain and are only partly deposited.")

    m_particle = np.asarray(particle_data.masses, dtype=np.float32)
    # scatter works in unit-cube coordinates: divide by side^3 for physical volume
    inv_volume = np.float32(1.0 / side ** 3)

    den = None
    den_mask = None
    if intensive and any(f != "density" for f in fields):
        rho = np.asarray(particle_data.densities, dtype=np.float32)
        den = scatter(x, y, z, m_particle / rho, h, res)
        den_mask = den > 0

    field_grids = {}
    for f in fields:
        if f == 'density':
            attribute_grid = scatter(x, y, z, m_particle, h, res) * inv_volume
            logger.debug(f"  Density field computed successfully.")
        else:
            field_values = np.asarray(particle_data[f], dtype=np.float32)  ## Allow both attribute of SPH particle and Field Data
            if intensive:
                num = scatter(x, y, z, m_particle * field_values / rho, h, res)
                attribute_grid = np.zeros_like(num)
                attribute_grid[den_mask] = num[den_mask] / den[den_mask]
                logger.debug(f"  Intensive field '{f}' computed successfully.")
            else:
                attribute_grid = scatter(x, y, z, field_values, h, res) * inv_volume
                logger.debug(f"  Extensive field '{f}' computed successfully.")

        field_grids[f] = attribute_grid

    left_edge = domain_left.copy()
    right_edge = domain_left + side
    if center:
        shift = (left_edge + right_edge) / 2.0
        left_edge, right_edge = left_edge - shift, right_edge - shift
        logger.debug(f"\n  Centering grid: left_edge={left_edge}, right_edge={right_edge}")
    else:
        logger.debug(f"\n  Grid edges: left_edge={left_edge}, right_edge={right_edge}")

    logger.debug(f"  Conversion completed successfully.")
    logger.debug(f"{'='*50}")

    return GridBlock(
        block_id=0,
        left_edge=left_edge,
        right_edge=right_edge,
        dims=np.array([res, res, res]),
        fields=field_grids
    )
