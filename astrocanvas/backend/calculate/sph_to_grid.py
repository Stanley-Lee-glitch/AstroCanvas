"""
SPH kernel and scatter implementation adapted from swiftsimio
(https://github.com/SWIFTSIM/swiftsimio).

"""

import os
import numpy as np
from numba import jit, prange, get_num_threads
from ..load.particle_data import SPHParticleData, SWIFT_KERNEL_GAMMA
from ..load.volume_data import GridBlock
from typing import Union, List

import logging
logger = logging.getLogger("astrocanvas")

# Record the PID at import time so forked worker processes (e.g. from
# ProcessPoolExecutor) can fall back to the serial Numba kernel and avoid
# Numba/OpenMP threadpool deadlocks after fork().
_INIT_PID = os.getpid()

# scatter() takes smoothing lengths as SWIFT defines them: kernel radius = kernel_gamma * h
# (Dehnen & Aly 2012). sph_to_grid converts those of other codes.
kernel_gamma = SWIFT_KERNEL_GAMMA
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

@jit(nopython=True, fastmath=True)
def _scatter_serial(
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
    """Serial SPH scatter kernel (safe to call in forked worker processes)."""
    image = np.zeros((res, res, res), dtype=np.float32)
    n_particles = len(x)
    if res <= 0 or n_particles == 0:
        return image

    maximal_array_index = np.int32(res) - 1
    float_res = np.float32(res)
    pixel_width = 1.0 / float_res
    float_res_64 = np.float64(res)
    drop_to_single_cell = pixel_width * 0.5
    inverse_cell_volume = float_res * float_res * float_res

    if box_x == 0.0:
        xshift_min = 0
        xshift_max = 1
    else:
        xshift_min = -1
        xshift_max = int(np.ceil(1 / box_x) + 1)
    if box_y == 0.0:
        yshift_min = 0
        yshift_max = 1
    else:
        yshift_min = -1
        yshift_max = int(np.ceil(1 / box_y) + 1)
    if box_z == 0.0:
        zshift_min = 0
        zshift_max = 1
    else:
        zshift_min = -1
        zshift_max = int(np.ceil(1 / box_z) + 1)

    for i in range(n_particles):
        x_pos_original = x[i]
        y_pos_original = y[i]
        z_pos_original = z[i]
        mass = m[i]
        hsml = h[i]

        kernel_width = kernel_gamma * hsml
        cells_spanned = np.int32(1.0 + kernel_width * float_res)

        for zshift in range(zshift_min, zshift_max):
            z_pos = z_pos_original + zshift * box_z
            particle_cell_z = np.int32(np.floor(float_res_64 * z_pos))

            if kernel_width < drop_to_single_cell:
                if particle_cell_z < 0 or particle_cell_z > maximal_array_index:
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
                            particle_cell_y + cells_spanned, maximal_array_index + 1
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
                                for cell_z in range(z_lo, z_hi):
                                    distance_z = (
                                        np.float32(cell_z) + 0.5
                                    ) * pixel_width - np.float32(z_pos)
                                    distance_z_2 = distance_z * distance_z

                                    r = np.sqrt(
                                        distance_x_2 + distance_y_2 + distance_z_2
                                    )

                                    kernel_eval = kernel(r, kernel_width)

                                    image[cell_x, cell_y, cell_z] += mass * kernel_eval

    return image


@jit(nopython=True, parallel=True, fastmath=True)
def _scatter_parallel(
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
    """Parallel SPH scatter kernel using CSR X-slab binning.

    Partitioning along the outermost axis (x) ensures each slab occupies a
    contiguous block of memory in C-order ``image[x, y, z]``, eliminating
    false sharing between threads while keeping the innermost ``z`` loop
    stride-1.
    """
    image = np.zeros((res, res, res), dtype=np.float32)
    n_particles = len(x)
    if res <= 0 or n_particles == 0:
        return image

    maximal_array_index = np.int32(res) - 1
    float_res = np.float32(res)
    pixel_width = 1.0 / float_res
    float_res_64 = np.float64(res)
    drop_to_single_cell = pixel_width * 0.5
    inverse_cell_volume = float_res * float_res * float_res

    if box_x == 0.0:
        xshift_min = 0
        xshift_max = 1
    else:
        xshift_min = -1
        xshift_max = int(np.ceil(1 / box_x) + 1)
    if box_y == 0.0:
        yshift_min = 0
        yshift_max = 1
    else:
        yshift_min = -1
        yshift_max = int(np.ceil(1 / box_y) + 1)
    if box_z == 0.0:
        zshift_min = 0
        zshift_max = 1
    else:
        zshift_min = -1
        zshift_max = int(np.ceil(1 / box_z) + 1)

    # Partition x-planes into contiguous slabs (~4 per thread for load balance).
    n_threads = get_num_threads()
    target_slabs = n_threads * 4
    slab_size = (np.int32(res) + target_slabs - 1) // target_slabs
    if slab_size < 1:
        slab_size = np.int32(1)
    n_slabs = (np.int32(res) + slab_size - 1) // slab_size

    # Pass 1: count how many (particle, xshift) entries overlap each X-slab.
    counts = np.zeros(n_slabs, dtype=np.int32)
    for i in range(n_particles):
        x_pos_original = x[i]
        kernel_width = kernel_gamma * h[i]
        cells_spanned = np.int32(1.0 + kernel_width * float_res)

        for xshift in range(xshift_min, xshift_max):
            x_pos = x_pos_original + xshift * box_x
            particle_cell_x = np.int32(np.floor(float_res_64 * x_pos))

            if kernel_width < drop_to_single_cell:
                if 0 <= particle_cell_x <= maximal_array_index:
                    counts[particle_cell_x // slab_size] += 1
            else:
                x_lo = max(np.int32(0), particle_cell_x - cells_spanned)
                x_hi = min(particle_cell_x + cells_spanned, maximal_array_index + 1)
                if x_lo < x_hi:
                    slab_lo = x_lo // slab_size
                    slab_hi = (x_hi - 1) // slab_size
                    for s in range(slab_lo, slab_hi + 1):
                        counts[s] += 1

    # Pass 2: prefix sum to build CSR offsets.
    offsets = np.empty(n_slabs + 1, dtype=np.int32)
    offsets[0] = 0
    for s in range(n_slabs):
        offsets[s + 1] = offsets[s] + counts[s]

    total_entries = offsets[n_slabs]
    if total_entries == 0:
        return image

    # Pass 3: fill CSR arrays with (particle_index, xshift) in particle order.
    slab_particles = np.empty(total_entries, dtype=np.int32)
    slab_xshifts = np.empty(total_entries, dtype=np.int32)
    cursor = np.empty(n_slabs, dtype=np.int32)
    for s in range(n_slabs):
        cursor[s] = offsets[s]

    for i in range(n_particles):
        x_pos_original = x[i]
        kernel_width = kernel_gamma * h[i]
        cells_spanned = np.int32(1.0 + kernel_width * float_res)

        for xshift in range(xshift_min, xshift_max):
            x_pos = x_pos_original + xshift * box_x
            particle_cell_x = np.int32(np.floor(float_res_64 * x_pos))

            if kernel_width < drop_to_single_cell:
                if 0 <= particle_cell_x <= maximal_array_index:
                    s = particle_cell_x // slab_size
                    idx = cursor[s]
                    slab_particles[idx] = i
                    slab_xshifts[idx] = xshift
                    cursor[s] = idx + 1
            else:
                x_lo = max(np.int32(0), particle_cell_x - cells_spanned)
                x_hi = min(particle_cell_x + cells_spanned, maximal_array_index + 1)
                if x_lo < x_hi:
                    slab_lo = x_lo // slab_size
                    slab_hi = (x_hi - 1) // slab_size
                    for s in range(slab_lo, slab_hi + 1):
                        idx = cursor[s]
                        slab_particles[idx] = i
                        slab_xshifts[idx] = xshift
                        cursor[s] = idx + 1

    # Pass 4: deposit each X-slab in parallel; threads only touch their own
    # contiguous x-planes and only iterate over particles overlapping their slab.
    for s in prange(n_slabs):
        slab_x_start = s * slab_size
        slab_x_end = min((s + 1) * slab_size, np.int32(res))
        start = offsets[s]
        end = offsets[s + 1]

        for k in range(start, end):
            i = slab_particles[k]
            xshift = slab_xshifts[k]

            x_pos = x[i] + xshift * box_x
            y_pos_original = y[i]
            z_pos_original = z[i]
            mass = m[i]
            hsml = h[i]

            kernel_width = kernel_gamma * hsml
            cells_spanned = np.int32(1.0 + kernel_width * float_res)
            particle_cell_x = np.int32(np.floor(float_res_64 * x_pos))

            if kernel_width < drop_to_single_cell:
                for yshift in range(yshift_min, yshift_max):
                    y_pos = y_pos_original + yshift * box_y
                    particle_cell_y = np.int32(np.floor(float_res_64 * y_pos))
                    if particle_cell_y < 0 or particle_cell_y > maximal_array_index:
                        continue
                    for zshift in range(zshift_min, zshift_max):
                        z_pos = z_pos_original + zshift * box_z
                        particle_cell_z = np.int32(np.floor(float_res_64 * z_pos))
                        if particle_cell_z < 0 or particle_cell_z > maximal_array_index:
                            continue
                        image[
                            particle_cell_x, particle_cell_y, particle_cell_z
                        ] += mass * inverse_cell_volume
            else:
                cx_lo = max(slab_x_start, particle_cell_x - cells_spanned)
                cx_hi = min(slab_x_end, particle_cell_x + cells_spanned)
                if cx_lo >= cx_hi:
                    continue

                for yshift in range(yshift_min, yshift_max):
                    y_pos = y_pos_original + yshift * box_y
                    particle_cell_y = np.int32(np.floor(float_res_64 * y_pos))
                    y_lo = max(np.int32(0), particle_cell_y - cells_spanned)
                    y_hi = min(
                        particle_cell_y + cells_spanned, maximal_array_index + 1
                    )
                    if y_lo >= y_hi:
                        continue

                    for zshift in range(zshift_min, zshift_max):
                        z_pos = z_pos_original + zshift * box_z
                        particle_cell_z = np.int32(np.floor(float_res_64 * z_pos))
                        z_lo = max(np.int32(0), particle_cell_z - cells_spanned)
                        z_hi = min(
                            particle_cell_z + cells_spanned, maximal_array_index + 1
                        )
                        if z_lo >= z_hi:
                            continue

                        for cell_x in range(cx_lo, cx_hi):
                            distance_x = (
                                np.float32(cell_x) + 0.5
                            ) * pixel_width - np.float32(x_pos)
                            distance_x_2 = distance_x * distance_x
                            for cell_y in range(y_lo, y_hi):
                                distance_y = (
                                    np.float32(cell_y) + 0.5
                                ) * pixel_width - np.float32(y_pos)
                                distance_y_2 = distance_y * distance_y
                                for cell_z in range(z_lo, z_hi):
                                    distance_z = (
                                        np.float32(cell_z) + 0.5
                                    ) * pixel_width - np.float32(z_pos)
                                    distance_z_2 = distance_z * distance_z

                                    r = np.sqrt(
                                        distance_x_2 + distance_y_2 + distance_z_2
                                    )

                                    kernel_eval = kernel(r, kernel_width)

                                    image[cell_x, cell_y, cell_z] += mass * kernel_eval

    return image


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
    Create a weighted voxel grid using race-free X-slab parallelization.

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
        Array of smoothing lengths of the particles, as SWIFT defines them: each
        kernel ends at ``kernel_gamma * h``.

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
    Bins particles into disjoint X-slabs via a CSR pass and deposits each slab
    in parallel using ``numba.prange``. Inside forked worker processes (where
    ``os.getpid() != _INIT_PID``), falls back to the serial Numba kernel to
    avoid Numba/OpenMP threadpool deadlocks after ``fork()``.
    """
    if os.getpid() != _INIT_PID or get_num_threads() <= 1:
        return _scatter_serial(x, y, z, m, h, res, box_x, box_y, box_z)
    return _scatter_parallel(x, y, z, m, h, res, box_x, box_y, box_z)

# Convert SPH particle data to a cubic GridBlock
def sph_to_grid(
    particle_data: SPHParticleData,
    fields: Union[str, List[str]],
    smoothing_length: str,
    mass: str = None,
    density: str = None,
    res: int = 256,
    intensive: bool = True,
    center: bool = True,
    ) -> GridBlock :
    """
    Deposit SPH particles onto a res^3 grid with the Wendland-C2 kernel.

    The grid is a cube of side L = the longest side of the particle domain, starting
    at the domain's left edge (a non-cubic domain gets empty space on its short
    sides, so every voxel is a cube and kernels stay round).

    fields    : particle fields to deposit.
    smoothing_length, mass, density : names of the particle fields used for the kernel size and,
                for an average, for the weight of each particle.
    intensive : True  -> field = sum m f / rho W / sum m / rho W (a kernel-weighted average, for
                         temperatures, fractions, ...); without ``density``, sum m f W / sum m W
                False -> field = sum f W (per volume, for an extensive field: the masses give the
                         mass density, sum_j m_j W(r - r_j, h_j), in the dataset's mass / length^3)
    Each kernel ends at particle_data.kernel_gamma * smoothing length (1.936 for SWIFT and
    AREPO, 1 for codes that store the full radius, such as GADGET and GIZMO).
    In a periodic box (particle_data.period) the part of a kernel that crosses an edge is
    deposited at the opposite edge, so the grid holds all of the mass.
    center    : place the grid centre at the origin instead of at the domain centre.
    """
    if isinstance(fields, str):
        fields = [fields]

    if intensive and mass is None:
        raise ValueError("sph_to_grid: an average (intensive) needs the name of the mass field.")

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
    period = np.zeros(3) if particle_data.period is None else np.asarray(particle_data.period, dtype=np.float64) / side
    wraps = period > 0
    rel[:, wraps] %= period[wraps]
    x = np.ascontiguousarray(rel[:, 0])
    y = np.ascontiguousarray(rel[:, 1])
    z = np.ascontiguousarray(rel[:, 2])
    # scatter multiplies h by its own kernel_gamma: undo that for codes with another ratio
    to_scatter = particle_data.kernel_gamma / kernel_gamma
    h = (np.asarray(particle_data[smoothing_length], dtype=np.float64) * to_scatter / side).astype(np.float32)
    outside = np.any((rel < 0.0) | (rel > 1.0), axis=1).sum()
    if outside:
        logger.warning(f"  {outside} particles lie outside the domain and are only partly deposited.")

    # wrapping also fills the empty space beside a short periodic side with copies: clear it again
    beside = [np.arange(res) + 0.5 > period[a] * res if wraps[a] else np.zeros(res, dtype=bool) for a in range(3)]

    def deposit(weights):
        grid = scatter(x, y, z, weights, h, res, *period)
        grid[beside[0]] = 0
        grid[:, beside[1]] = 0
        grid[:, :, beside[2]] = 0
        return grid

    m_particle = None if mass is None else np.asarray(particle_data[mass], dtype=np.float32)
    # scatter works in unit-cube coordinates: divide by side^3 for physical volume
    inv_volume = np.float32(1.0 / side ** 3)

    if intensive:
        # each particle counts with its volume m / rho, or with its mass if no density field is named
        weight = m_particle if density is None else m_particle / np.asarray(particle_data[density], dtype=np.float32)
        den = deposit(weight)
        den_mask = den > 0

    field_grids = {}
    for f in fields:
        field_values = np.asarray(particle_data[f], dtype=np.float32)
        if intensive:
            num = deposit(m_particle * field_values if density is None else
                          m_particle * field_values / np.asarray(particle_data[density], dtype=np.float32))
            attribute_grid = np.zeros_like(num)
            attribute_grid[den_mask] = num[den_mask] / den[den_mask]
            logger.debug(f"  Intensive field '{f}' computed successfully.")
        else:
            attribute_grid = deposit(field_values) * inv_volume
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

    logger.debug("  Conversion completed successfully.")
    logger.debug(f"{'='*50}")

    return GridBlock(
        block_id=0,
        left_edge=left_edge,
        right_edge=right_edge,
        dims=np.array([res, res, res]),
        fields=field_grids
    )
