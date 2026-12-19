# AstroCanvas

**A Python package for moving astrophysical simulation data into Blender for 3D rendering and animation.**

AstroCanvas turns hydrodynamic simulation outputs into Blender-ready particles, surfaces, and volumes. It separates the workflow into **backend layers** (load, calculate, convert, sequence) and a **Blender layer**, so heavy scientific processing can happen in a normal Python environment while rendering and scene assembly happen inside Blender.

## Table of contents

- [Why AstroCanvas exists](#why-astrocanvas-exists)
- [General pipeline overview](#general-pipeline-overview)
- [Installation](#installation)
- [Quickstart](#quickstart)
- [Example notebooks](#example-notebooks)
- [Main modules](#main-modules)

## Why AstroCanvas exists

Standard simulation inspection tools are excellent for fast analysis, but they are not designed around physically rich 3D presentation. AstroCanvas bridges that gap so you can:

- render **volumetric fields** such as density or temperature with Blender volume shaders,
- extract **surfaces** from SPH or AMR data and animate them as meshes,
- keep **time series** data synchronized as Blender animation,
- build **repeatable scenes** with scripted materials, lights, and camera setup.

## General pipeline overview

AstroCanvas has five layers (details in [Architecture](Architecture.md)):

```text
Simulation snapshots
    |
    | 1. Load (the only layer that uses yt)
    v
Backend/
    volume_data.py            load_volume(ds, layout="levels"|"blocks"|"auto") -> FieldHierarchy
    particle_data.py          load_particles(ds, ...)                         -> SPHParticleData
    |
    | 2. Calculate (numpy / scipy)
    v
    sph_particle_to_grid.py   SPH -> grid
    field_ops.py              ridges, glass-band fields, AMR level filling, core finding
    |
    | 3. Convert (write files)
    v
    vdb_io.py / volume_export.py    -> .vdb + .vdb.json sidecar (needs openvdb; write_volume)
    grid_to_surface.py              -> SurfaceData
    save_load_hdf5.py               -> .hdf5 for particles / surfaces
    |
    | 4. Sequence: pipeline.run(pipeline.json) on workflow.export_sequence
    |    (gap detection, interpolation of missing snapshots, parallel frames, resume)
    v
Blender_Import/                (5. Blender)
    setup_volume_animation()   VDB sequence import, sidecar stored as obj["astrovis_meta"]
    setup_animation()          HDF5 + VDB import in one call
    compute_core_track() / setup_core_tracking_camera()
    v
Blender_Effect/
    material.py                band materials (create_band_material, amr_level_band_material) and others
    glass_bands.py             render_glass_bands, composite_glass_bands
    node.py / object.py / scene.py
```

## Installation

See the [README](https://github.com/Stanley-Lee-glitch/AstroCanvas#installation) for the full steps. In short:

```bash
git clone --depth 1 https://github.com/Stanley-Lee-glitch/AstroCanvas      # code + light example files (~4 MB)
cd AstroCanvas
python Tools/get_example_data.py stromgren                                       # optional: example data + viewer from Google Drive
conda install -c conda-forge openvdb                                             # VDB export (not on PyPI)
pip install -e .                                                                 # the AstroCanvas package + its dependencies
```

AstroCanvas is a pip package (`pyproject.toml`); `pip install -e .` makes `import astrocanvas.backend` work from any folder.
`pip install "git+https://github.com/Stanley-Lee-glitch/AstroCanvas"` installs the package without cloning.
AstroCanvas targets **Python 3.11** for the export step. The `Blender_Import` and `Blender_Effect` modules run inside
Blender's Python (they need `bpy`) and only need `h5py` installed there. In Blender, run the clone's `local_import.py`
(`import runpy; runpy.run_path(r"<clone>/local_import.py")`), then `import astrocanvas.api`.

## Quickstart

### 1. Export a volume (normal Python)

Write a `pipeline.json` next to your `Data/` folder:

```json
{
  "name": "Gas",
  "input":  {"dir": "Data"},
  "load":   {"type": "volume", "fields": ["density"], "layout": "levels"},
  "layers": [{"type": "volume", "log": true}]
}
```

and run it:

```bash
astrocanvas check pipeline.json
astrocanvas run pipeline.json          # or, in Python: astrocanvas.run("pipeline.json")
```

`layout="levels"` writes one seamless grid per AMR level as `Output/Gas_level_<L>/Gas_level_<L>_NNNN.vdb`,
each with a `.vdb.json` sidecar, plus `Output/sequence.json`. Every key, plugin and option is described in
[Pipeline](Pipeline.md).

### 2. Import and shade it in Blender

```python
from astrocanvas.api import SceneManager, setup_volume_animation, amr_level_band_material, log_band_amplitudes

scene = SceneManager()
scene.clear_scene(use_empty=True)
scene.set_camera(location=(165, 0, 0), look_at=(0, 0, 0))

centers = [-1.0, 0.4, 2.0, 4.2, 6.2]          # log10 density of each glowing band
frames = setup_volume_animation("Output", material=amr_level_band_material(
    centers, widths=0.09, amplitudes=log_band_amplitudes(centers), fade=(22, 48)))
# frames == {frame_number: [one volume object per AMR level]}
```

For a single-grid export (`layout="blocks"` or particle data), `create_field_volume_material` gives a simple colormap shader:

```python
from astrocanvas.api import create_field_volume_material, setup_volume_animation

material = create_field_volume_material("Gas", field="density", field_min=-8.0, field_max=0.0,
                                        cmap_name="inferno", apply=False)["Gas"]
setup_volume_animation("Output", object_name="Gas", material=material)
```

### 3. Build the scene and render

```python
scene.set_world_background(color=(0.0, 0.0, 0.0, 1.0), strength=0.0)
scene.set_render(engine="CYCLES", samples=32, resolution=(1920, 1080))
```

## Example notebooks

The `Example/` folder has one notebook per example. Each also has the `pipeline.json` (backend,
normal Python) and `*_Blender.py` (inside Blender) their notebooks walk through:

- `Star_Formation/Star_Formation.ipynb`: AMR snapshots, one VDB per level, Gaussian-band volume render, core-tracking camera
- `Stromgren_Ionization_Front/Stromgren_Ionization_Front.ipynb`: SPH snapshot, ion-fraction band VDB, glass-band render
- `Planet_Impact/Planet_Impact.ipynb`: SPH impact with material states (ANEOS): gas as a volume, the planet as a mesh, debris as fragments; `Planet_Impact.blend` runs the Blender step from inside Blender

The example data (simulation snapshots and the full backend output) is in the public [AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing) Google Drive folder; `python Tools/get_example_data.py stromgren` (or `planet_impact`, `star_formation`, `all`) downloads it into the right folders of your clone, and the README says where each file goes if you download it by hand.

## Main modules

| Layer | Module | Purpose |
|---|---|---|
| Load | `Backend/volume_data.py` | Load AMR/grid data into `FieldHierarchy` (`load_volume`). |
| Load | `Backend/particle_data.py` | Load SPH particle data (`load_particles`). |
| Calculate | `Backend/sph_particle_to_grid.py` | Deposit SPH particles onto a grid. |
| Calculate | `Backend/field_ops.py` | Ridge detection, band fields, AMR level filling, core finding. |
| Calculate | `Backend/planetary_eos.py` | Material state of planetary SPH particles from ANEOS tables (`add_phase_fields`), see [Planetary material states](Backend/Planetary_EoS.md). |
| Convert | `Backend/vdb_io.py` | `write_vdb` / `read_vdb_metadata`: every VDB with its `.vdb.json` sidecar. |
| Convert | `Backend/volume_export.py` | `write_volume`: grids, AMR hierarchies and glass bands to VDB, with one `space` rule. |
| Convert | `Backend/grid_to_surface.py` | Isosurfaces and ridge surfaces. |
| Convert | `Backend/save_load_hdf5.py` | Save/load the HDF5 exchange format. |
| Sequence | `Backend/pipeline.py`, `Backend/builtin_plugins.py` | `run(pipeline.json)`, `check`, the plugin registry and the built-in loaders, ops and layers. |
| Sequence | `Backend/workflow.py` | `export_sequence`: the snapshot loop, `sequence.json`. |
| Blender | `Blender_Import/volume_animation.py` | Import VDB sequences frame by frame, with sidecar metadata. |
| Blender | `Blender_Import/mesh_animation.py` | Animate particles or surfaces. |
| Blender | `Blender_Import/core_tracking.py` | Camera that follows a collapsing core. |
| Blender | `Blender_Effect/material.py` | Band materials and other procedural materials. |
| Blender | `Blender_Effect/glass_bands.py` | Glass-like multi-layer shell rendering. |
| Blender | `Blender_Effect/node.py` | Geometry Nodes effects and selections. |
| Blender | `Blender_Effect/scene.py` | Camera, lights, cleanup, world, and render settings. |

## Related documentation

- [`Architecture.md`](Architecture.md)
- [`Pipeline.md`](Pipeline.md)
- [`Backend/Volume_Data.md`](Backend/Volume_Data.md)
- [`Backend/Particle_Data.md`](Backend/Particle_Data.md)
- [`Backend/Save_and_load.md`](Backend/Save_and_load.md)
- [`Blender/Animation_setup.md`](Blender/Animation_setup.md)
- [`Blender/Node_and_shading.md`](Blender/Node_and_shading.md)
- [`Blender/Object_and_scene.md`](Blender/Object_and_scene.md)
