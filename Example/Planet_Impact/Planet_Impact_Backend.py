# Planet Impact, step 1 (normal Python env with yt + openvdb): SWIFT planetary snapshots ->
# per frame one gas VDB (volume), one surface mesh and the debris particles.
#   python Planet_Impact_Backend.py
#
# Every particle first gets its material state (solid, partial melt, liquid, liquid+vapour,
# vapour, supercritical) from the ANEOS tables the run used (add_phase_fields: density +
# internal energy -> temperature, entropy, phase). The tables (~75 MB per material) are
# downloaded into Data/EoS/ on the first run. Then each state goes where it renders best:
#   condensed mass (1 - vapour fraction) -> Impact_surface: isosurface of the smoothed
#                                           condensed density, with per-vertex temperature,
#                                           melt and vapour fractions for the shader
#   vapour mass + low-density ejecta    -> Impact_gas: VDB with grids vapour, spray, logT
#   condensed particles outside the     -> Impact_debris: particles with temperature,
#     surface                              velocity, size, for fragments in Blender
#
# Output/Impact_gas/Impact_gas_NNNN.vdb (+ .vdb.json), Output/Impact_mesh/Impact_mesh_NNNN.h5
# (objects Impact_surface and Impact_debris, read with AstroCanvas load()) and Output/sequence.json.
# Settings (environment variables): RES, BOX, THRESHOLD, FRAME_START, FRAME_END.
import os
import runpy
import sys
runpy.run_path("../../local_import.py")  # only needed if astrocanvas is not pip-installed (pip install -e .)

import numpy as np
import yt
from scipy.ndimage import gaussian_filter, map_coordinates

from astrocanvas.backend import (
    SPHParticleData, SurfaceData, load_particles, add_phase_fields, sph_to_grid, grid_to_surface,
    make_grid_entry, write_vdb, stream_file_path, save, collect_snapshot_files, export_sequence,
)
from astrocanvas.Backend.workflow import export_info

yt.set_log_level(40)

input_dir = "Data"
output_dir = "Output"
eos_dir = os.path.join(input_dir, "EoS")
RES = int(os.environ.get("RES", 384))            # grid cells per side (384: ~1 min per snapshot)
FLUID_T = (2000.0, 5000.0)                       # K: debris fluidity ramps from blobby to stringy
BOX = float(os.environ.get("BOX", 110.0))        # box side in code length (1000 km), centred on the target
THRESHOLD = float(os.environ.get("THRESHOLD", 1.0))   # surface = condensed density of 1 g/cm3
# Smoothing. The run caps the smoothing length at 1 code unit, so expanding material breaks
# into separate kernels; these keep the gas and the surface continuous.
GAS_KERNEL_SCALE = 2.5     # gas and spray are deposited with kernels this much wider
GAS_BLUR = 2.0             # then blurred by this many cells (Gaussian sigma)
SURFACE_BLUR = 1.5         # condensed density is blurred before the isosurface is taken
SPRAY_DENSITY = 1.0        # g/cm3: condensed particles below this also go into the "spray" haze
FRAME_START = int(os.environ["FRAME_START"]) if "FRAME_START" in os.environ else None
FRAME_END = int(os.environ["FRAME_END"]) if "FRAME_END" in os.environ else None

FIELDS = ["InternalEnergies", "MaterialIDs", "Velocities", "ParticleIDs"]


def load_snapshot(path):
    particles = load_particles(yt.load(path), ptype="PartType0", fields=FIELDS)
    return add_phase_fields(particles, eos_dir=eos_dir)


# One fixed box for the whole sequence, centred on the target body at the first snapshot
# (the centre of its solid particles). The target barely moves in this run, so the camera
# can stay put; no per-frame recentring.
first = load_snapshot(collect_snapshot_files(input_dir, patterns="*.hdf5")[0])
solid = first["phase_state"] == 0
CENTER = np.average(first.coordinates[solid], axis=0, weights=first.masses[solid])
units = first.units
RHO_CGS = float(np.asarray(units["mass"][0])) / float(np.asarray(units["length"][0])) ** 3
print(f"Box of side {BOX} centred on {CENTER}; density unit {RHO_CGS:g} g/cm3")
del first


def box_particles(p, fields, kernel_scale=1.0, mask=None):
    """Particles inside the box (shifted so the box is -BOX/2..BOX/2), as SPHParticleData."""
    x = p.coordinates - CENTER
    h = p.smoothing_lengths * kernel_scale
    keep = np.all(np.abs(x) < BOX / 2 - h[:, None], axis=1)
    if mask is not None:
        keep &= mask
    return SPHParticleData(coordinates=x[keep], smoothing_lengths=h[keep], masses=p.masses[keep],
                           densities=p.densities[keep], time=p.time, units=p.units,
                           fields=type(p.fields)(data={k: np.asarray(v)[keep] for k, v in fields.items()}),
                           left_edge=np.full(3, -BOX / 2), right_edge=np.full(3, BOX / 2))


def write_frame(p, frame, interpolated):
    m = p.masses.astype(np.float32)
    fv = np.nan_to_num(np.asarray(p["vapour_fraction"], dtype=np.float32))
    logT = np.log10(np.nan_to_num(p["temperature"], nan=1e3)).astype(np.float32)
    rho_cgs = p.densities * RHO_CGS

    # --- grids (densities in g/cm3)
    fields = dict(m_cond=m * (1 - fv), m_vap=m * fv, logT=logT,
                  melt=np.asarray(p["melt_fraction"], dtype=np.float32), fv=fv)
    cond = sph_to_grid(box_particles(p, fields), ["m_cond"], res=RES, intensive=False, center=False)
    avg = sph_to_grid(box_particles(p, fields), ["logT", "melt", "fv"], res=RES, intensive=True, center=False)
    gas = sph_to_grid(box_particles(p, fields, GAS_KERNEL_SCALE), ["m_vap"], res=RES, intensive=False, center=False)
    spray = sph_to_grid(box_particles(p, fields, GAS_KERNEL_SCALE, mask=rho_cgs < SPRAY_DENSITY), ["m_cond"],
                        res=RES, intensive=False, center=False)
    g = {
        "condensed": gaussian_filter(cond.fields["m_cond"] * RHO_CGS, SURFACE_BLUR),
        "vapour": gaussian_filter(gas.fields["m_vap"] * RHO_CGS, GAS_BLUR),
        "spray": gaussian_filter(spray.fields["m_cond"] * RHO_CGS, GAS_BLUR),
        "logT": gaussian_filter(avg.fields["logT"], GAS_BLUR),
    }
    cell = BOX / RES
    occupied = (g["vapour"] + g["spray"] + g["condensed"]) > 1e-6
    logT_gas = np.where(occupied, g["logT"], 3.0)

    # --- gas volume
    vdb = stream_file_path(os.path.join(output_dir, "Impact_gas"), frame)
    write_vdb(vdb, [make_grid_entry("vapour", g["vapour"], [-BOX / 2] * 3, [cell] * 3, background=0.0),
                    make_grid_entry("spray", g["spray"], [-BOX / 2] * 3, [cell] * 3, background=0.0),
                    make_grid_entry("logT", logT_gas, [-BOX / 2] * 3, [cell] * 3, background=3.0)],
              object_name="Impact_gas", extra={"time": float(p.time), "center": CENTER.tolist(), "box": BOX})

    # --- surface: isosurface of the condensed density, vertex values sampled from the grids
    cond.fields = {"condensed": g["condensed"]}
    surf = grid_to_surface(cond, THRESHOLD, field="condensed", center=False, plot_surface=False)
    idx = (surf.vertices + BOX / 2) / cell - 0.5                    # world -> voxel index
    inward = idx - 1.5 * surf.normals                               # 1.5 cells inside the surface
    sample = lambda f, at: map_coordinates(f, at.T, order=1, mode="nearest").astype(np.float32)
    surf = SurfaceData(vertices=surf.vertices.astype(np.float32),
                       faces=surf.faces[:, ::-1].astype(np.int32),   # outward-facing winding
                       normals=surf.normals.astype(np.float32),
                       attributes={"logT": sample(avg.fields["logT"], inward),
                                   "melt": sample(avg.fields["melt"], idx),
                                   "vapour_fraction": sample(avg.fields["fv"], idx)})

    # --- debris: condensed particles that are not inside the surface (also outside the box)
    x = p.coordinates - CENTER
    local = map_coordinates(g["condensed"], ((x + BOX / 2) / cell - 0.5).T, order=1, mode="constant", cval=0.0)
    deb = (local < THRESHOLD) & (fv < 0.9)
    debris = SPHParticleData(
        coordinates=x[deb].astype(np.float32), smoothing_lengths=p.smoothing_lengths[deb].astype(np.float32),
        masses=m[deb], densities=p.densities[deb].astype(np.float32), time=p.time, units=p.units,
        fields=type(p.fields)(data={
            # (not "temperature"/"velocity": Cycles reserves those names for volumes / motion blur)
            "T_K": np.nan_to_num(p["temperature"][deb], nan=1e3).astype(np.float32),
            "vel": np.asarray(p["Velocities"])[deb].astype(np.float32),          # code length / code time
            "kernel": p.smoothing_lengths[deb].astype(np.float32),              # ("radius" is taken by Mesh to Points)
            "melt": np.asarray(p["melt_fraction"])[deb].astype(np.float32),
            # how runny the material is (0 solid .. 1 hot melt): silicate melt viscosity drops steeply
            # with temperature, so near the solidus it stays blobby and only hot melt pulls into filaments
            "fluidity": (np.asarray(p["melt_fraction"])[deb]
                         * np.clip((np.nan_to_num(p["temperature"][deb], nan=1e3) - FLUID_T[0])
                                   / (FLUID_T[1] - FLUID_T[0]), 0.15, 1.0)).astype(np.float32),
            "pid": np.asarray(p["ParticleIDs"])[deb].astype(np.float32)}),        # stable fragments per particle
        left_edge=np.full(3, -BOX / 2), right_edge=np.full(3, BOX / 2))

    mesh_path = os.path.join(output_dir, "Impact_mesh", f"Impact_mesh_{frame:04d}.h5")
    os.makedirs(os.path.dirname(mesh_path), exist_ok=True)
    save(mesh_path, {"Impact_surface": surf, "Impact_debris": debris})
    print(f"Frame {frame}: t = {p.time / 3600:.2f} h, {surf.N_vertices} surface vertices, {deb.sum()} debris")
    return {"files": [vdb, mesh_path]}


export_sequence(
    input_dir, output_dir, load_snapshot, write_frame, start_frame=FRAME_START, end_frame=FRAME_END,
    interpolate_missing=False, patterns="*.hdf5",
    manifest={"kind": "planet_impact", "object_name": "Impact",
              "export": export_info("Planet_Impact_Backend.py", dict(
                  res=RES, box=BOX, threshold=THRESHOLD, center=CENTER, gas_kernel_scale=GAS_KERNEL_SCALE,
                  gas_blur=GAS_BLUR, surface_blur=SURFACE_BLUR, spray_density=SPRAY_DENSITY))},
)
