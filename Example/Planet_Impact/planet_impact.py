"""
Planet Impact plugin for astrocanvas run (named in pipeline.json under "plugins").

Every particle first gets its material state from the ANEOS tables (the built-in
"phase_fields" op). Then each state goes where it renders best:

  condensed mass (1 - vapour fraction) -> <surface_name>: isosurface of the smoothed condensed
                                          density, with per-vertex temperature, melt and vapour
                                          fractions for the shader
  vapour mass + low-density ejecta    -> <gas_name>: VDB with grids vapour, spray, logT
  condensed particles outside the     -> <debris_name>: particles with temperature, velocity,
    surface                              size, for fragments in Blender

Files per frame: <gas_name>/<gas_name>_NNNN.vdb (+ .vdb.json) and
<mesh_name>/<mesh_name>_NNNN.h5 (objects <surface_name> and <debris_name>, read with
astrocanvas load()).
"""
import os

import numpy as np
from scipy.ndimage import gaussian_filter, map_coordinates

from astrocanvas.backend import (
    register, SPHParticleData, SPHFields, SurfaceData, sph_to_grid, grid_to_surface,
    make_grid_entry, write_vdb, stream_file_path, save,
)
from astrocanvas.Backend.builtin_plugins import crop_particles


@register("setup", "impact_center")
def impact_center(first, options, cfg):
    """
    One fixed box for the whole sequence, centred on the target body at the first snapshot
    (the mass-weighted centre of its solid particles). The target barely moves in this run,
    so the camera can stay put; no per-frame recentring. Also the density unit in g/cm3.
    """
    solid = first["phase_state"] == 0
    center = np.average(first.coordinates[solid], axis=0, weights=first.masses[solid])
    units = first.units
    rho_cgs = float(np.asarray(units["mass"][0])) / float(np.asarray(units["length"][0])) ** 3
    return {"impact_center": center.tolist(), "density_unit_cgs": rho_cgs}


impact_center.options = {}


class PlanetImpactLayer:
    """Gas VDB + surface mesh + debris particles per frame (see the module docstring)."""
    kind = "volume+surface+points"
    interpolable = False
    options = {
        "res": 384,                  # grid cells per side (384: ~1 min per snapshot)
        "box": 110.0,                # box side in code length (1000 km), centred on the target
        "threshold": 1.0,            # surface = condensed density of 1 g/cm3
        # The run caps the smoothing length at 1 code unit, so expanding material breaks into
        # separate kernels; these keep the gas and the surface continuous.
        "gas_kernel_scale": 2.5,     # gas and spray are deposited with kernels this much wider
        "gas_blur": 2.0,             # then blurred by this many cells (Gaussian sigma)
        "surface_blur": 1.5,         # condensed density is blurred before the isosurface is taken
        "spray_density": 1.0,        # g/cm3: condensed particles below this also go into the spray haze
        "fluid_T": [2000.0, 5000.0], # K: debris fluidity ramps from blobby to stringy
        "gas_name": "Impact_gas", "mesh_name": "Impact_mesh",
        "surface_name": "Impact_surface", "debris_name": "Impact_debris",
    }

    def prepare(self, p, o, cfg, context):
        return p

    def write(self, p, name, frame, o, cfg, context):
        out = cfg["output"]["dir"]
        BOX, RES, THRESHOLD = float(o["box"]), int(o["res"]), float(o["threshold"])
        CENTER = np.asarray(context["impact_center"])
        RHO_CGS = context["density_unit_cgs"]
        box = {"center": CENTER.tolist(), "size": BOX}

        m = p.masses.astype(np.float32)
        fv = np.nan_to_num(np.asarray(p["vapour_fraction"], dtype=np.float32))
        logT = np.log10(np.nan_to_num(p["temperature"], nan=1e3)).astype(np.float32)
        rho_cgs = p.densities * RHO_CGS

        # --- grids (densities in g/cm3)
        q = SPHParticleData(coordinates=p.coordinates, smoothing_lengths=p.smoothing_lengths, masses=p.masses,
                            densities=p.densities, time=p.time, units=p.units,
                            fields=SPHFields(data=dict(m_cond=m * (1 - fv), m_vap=m * fv, logT=logT,
                                                       melt=np.asarray(p["melt_fraction"], dtype=np.float32), fv=fv)),
                            left_edge=p.left_edge, right_edge=p.right_edge)
        grid = lambda fields, intensive, k=1.0, mask=None: sph_to_grid(
            crop_particles(q, box, k, mask=mask), fields, res=RES, intensive=intensive, center=False)
        cond = grid(["m_cond"], False)
        avg = grid(["logT", "melt", "fv"], True)
        gas = grid(["m_vap"], False, o["gas_kernel_scale"])
        spray = grid(["m_cond"], False, o["gas_kernel_scale"], rho_cgs < o["spray_density"])
        g = {
            "condensed": gaussian_filter(cond.fields["m_cond"] * RHO_CGS, o["surface_blur"]),
            "vapour": gaussian_filter(gas.fields["m_vap"] * RHO_CGS, o["gas_blur"]),
            "spray": gaussian_filter(spray.fields["m_cond"] * RHO_CGS, o["gas_blur"]),
            "logT": gaussian_filter(avg.fields["logT"], o["gas_blur"]),
        }
        cell = BOX / RES
        occupied = (g["vapour"] + g["spray"] + g["condensed"]) > 1e-6
        logT_gas = np.where(occupied, g["logT"], 3.0)

        # --- gas volume
        vdb = stream_file_path(os.path.join(out, o["gas_name"]), frame)
        corner = [-BOX / 2] * 3
        write_vdb(vdb, [make_grid_entry("vapour", g["vapour"], corner, [cell] * 3, background=0.0),
                        make_grid_entry("spray", g["spray"], corner, [cell] * 3, background=0.0),
                        make_grid_entry("logT", logT_gas, corner, [cell] * 3, background=3.0)],
                  object_name=o["gas_name"], extra={"time": float(p.time), "center": CENTER.tolist(), "box": BOX})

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
        T = np.nan_to_num(p["temperature"][deb], nan=1e3)
        melt = np.asarray(p["melt_fraction"])[deb]
        lo, hi = o["fluid_T"]
        debris = SPHParticleData(
            coordinates=x[deb].astype(np.float32), smoothing_lengths=p.smoothing_lengths[deb].astype(np.float32),
            masses=m[deb], densities=p.densities[deb].astype(np.float32), time=p.time, units=p.units,
            fields=SPHFields(data={
                # (not "temperature"/"velocity": Cycles reserves those names for volumes / motion blur)
                "T_K": T.astype(np.float32),
                "vel": np.asarray(p["Velocities"])[deb].astype(np.float32),          # code length / code time
                "kernel": p.smoothing_lengths[deb].astype(np.float32),              # ("radius" is taken by Mesh to Points)
                "melt": melt.astype(np.float32),
                # how runny the material is (0 solid .. 1 hot melt): silicate melt viscosity drops steeply
                # with temperature, so near the solidus it stays blobby and only hot melt pulls into filaments
                "fluidity": (melt * np.clip((T - lo) / (hi - lo), 0.15, 1.0)).astype(np.float32),
                "pid": np.asarray(p["ParticleIDs"])[deb].astype(np.float32)}),        # stable fragments per particle
            left_edge=np.full(3, -BOX / 2), right_edge=np.full(3, BOX / 2))

        mesh_path = os.path.join(out, o["mesh_name"], f"{o['mesh_name']}_{frame:04d}.h5")
        os.makedirs(os.path.dirname(mesh_path), exist_ok=True)
        save(mesh_path, {o["surface_name"]: surf, o["debris_name"]: debris})
        return {"files": [vdb, mesh_path],
                "facts": {"time_h": float(p.time) / 3600, "surface_vertices": int(surf.N_vertices),
                          "debris": int(deb.sum())}}


register("layer", "planet_impact")(PlanetImpactLayer)
