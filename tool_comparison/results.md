# Blender Astro Visualization Tool Comparison

**Date:** Dec 25, 2026  
**Workspace:** `tool_comparison/` (AstroCanvas repository untouched)

## Test Environment

| Item | Value |
| --- | --- |
| OS | Ubuntu 26.04.1 LTS (WSL2 Linux x86_64) |
| CPU | Intel(R) Core(TM) Ultra 5 226V |
| GPU | None exposed to WSL Linux (`nvidia-smi` not found; Blender Cycles reports `OPTIX []`, `CUDA []`, `HIP []`, `ONEAPI []`) |
| Blender | Blender 4.2.0 (hash `a51f293548ad`, built 2024-07-16) |
| Render settings | 960×540, Cycles **CPU**, 32 samples, camera `[0, -140, 50]` → `[0, 0, 0]`, 35 mm lens |
| Star Formation (AMR) | `Example/Star_Formation/Data/DiskForm.hydro.00070.athdf` (Athena++ AMR) |
| Planet Impact (SPH) | `Example/Planet_Impact/Data/demo_impact_n50_0150.hdf5` (SWIFT SPH) |

---

## Results Table

| Tool | Dataset | Status | Load / Export Time | Render Time (960×540, 32 spp) | Peak Memory (RSS) | Output Image | Settings File |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **A. yt-volumes** (`matthewturk/blender-yt-volumes`) | Star Formation (AMR) | **Failed (install/platform)** | not tested | not tested | not tested | — | — |
| **A. yt-volumes** (`matthewturk/blender-yt-volumes`) | Planet Impact (SPH) | **Failed (install/platform)** | not tested | not tested | not tested | — | — |
| **B. Space Converter + BSpace** (`It4innovations/space-converter`) | Star Formation (AMR) | **Failed (unsupported format & build deps)** | not tested | not tested | not tested | — | — |
| **B. Space Converter + BSpace** (`It4innovations/space-converter`) | Planet Impact (SPH) | **Failed (unsupported format & build deps)** | not tested | not tested | not tested | — | — |
| **C. AstroCanvas** (`main` @ `e2a02b5`) | Star Formation (AMR) | **Succeeded** | 29.44 s | 16m 17.42s (CPU) | 870 MB (load) / 596 MB (render) | `renders/astrocanvas_star_formation.png` | `settings/astrocanvas_star_formation_pipeline.json`, `settings/astrocanvas_star_formation_blender.json` |
| **C. AstroCanvas** (`main` @ `e2a02b5`) | Planet Impact (SPH, 192³) | **Succeeded** | 23.81 s | 12m 59.90s (CPU) | 556 MB (load) / 536 MB (render) | `renders/astrocanvas_planet_impact.png` | `settings/astrocanvas_planet_impact_pipeline.json`, `settings/astrocanvas_planet_impact_blender.json` |

*(Note: Both AstroCanvas Cycles CPU renders ran concurrently on the same 8-core laptop CPU, so wall-clock render times include CPU contention.)*

---

## Install Steps & Everything That Failed

### A. `yt-volumes` (`https://github.com/matthewturk/blender-yt-volumes`)
- **Steps followed:**
  1. `git clone --depth 1 https://github.com/matthewturk/blender-yt-volumes.git`
  2. Inspected `README.md` and `pyproject.toml`.
- **Failures / blockers:**
  - **Blender version:** README specifies `Blender 5.2 or later on Linux x64` (`pyproject.toml` pins `bpy==5.2.0`). This machine has **Blender 4.2.0**.
  - **Python / tooling:** `pyproject.toml` specifies `requires-python = ">=3.13,<3.14"` and `uv`. Neither `python3.13` nor `uv` is installed on this machine.
  - **GPU / EGL requirement:** README requires a Linux GPU driver providing EGL (`NVIDIA, AMD or Intel`) for `yt_idv`. No GPU / EGL hardware driver is exposed in this WSL Linux environment (`MESA-EGL: warning: failed to get driver name for fd -1`).
  - Rendering Star Formation and Planet Impact with `yt-volumes` was therefore **not tested**.

### B. Space Converter + BSpace (`https://github.com/It4innovations/space-converter`)
- **Steps followed:**
  1. `git clone --depth 1 https://github.com/It4innovations/space-converter.git`
  2. Inspected `README.md` and `src/` (`bhac`, `changa`, `fil`, `fil_grace`, `gadget`, `hacc`, `ipic3d`, `pluto`, `ramses`).
- **Failures / blockers:**
  - **Unsupported data formats:** Space Converter supports OpenGADGET3, ChaNGa, HACC, iPIC3D, PLUTO, RAMSES, BHAC, Einstein Toolkit (Carpet HDF5), and GRACE. It has **no reader for Athena++ (`.athdf`) or SWIFT (`.hdf5`)** (per benchmark rules, data was not converted).
  - **Build dependencies:** Requires CMake, C++ compiler (`g++`), MPI, and OpenVDB submodules; `cmake` and `g++` are not installed on this machine.
  - Rendering Star Formation and Planet Impact with Space Converter / BSpace was therefore **not tested**.

### C. AstroCanvas (`main` @ `e2a02b5`)
- **Steps followed:**
  1. `git clone --depth 1 --branch main https://github.com/Stanley-Lee-glitch/AstroCanvas.git astrocanvas_main`
  2. Ran `astrocanvas.backend.pipeline.run(...)` using the existing `astrocanvas` conda environment (`/home/stanley/miniconda3/envs/astrocanvas/bin/python`) with `PYTHONPATH=tool_comparison/astrocanvas_main`.
  3. Rendered frame 0 with Linux Blender 4.2.0 (`/home/stanley/code/blender-4.2.0-linux-x64/blender -b --factory-startup --python tool_comparison/astrocanvas_main/astrocanvas/blender/blender_scene.py -f 0 -- <blender.json>`).
- **Notes / minor issues:**
  - Conda-forge `openvdb` writes VDB version 225, causing Blender 4.2.0 to print `WARNING: unsupported VDB file format (expected version 224 or earlier, got version 225)` (non-fatal; volume still loaded and rendered cleanly with automatic emission bands).
  - Both datasets loaded and rendered on CPU with zero manual transfer-function tuning (`automatic: ['levels', 'width', 'cmap', 'cmap_range', 'amplitude']`).

---

## What Each Tool Can Do That the Others Cannot

- **yt-volumes:**
  - Direct GPU ray-marching via `yt_idv` inside Blender (no intermediate VDB export required), depth-clipped against Cycles/EEVEE geometry via Z-pass + Cryptomatte smooth edges.
  - Deep zoom past float32 precision (`extensions/deep_zoom`, 12+ decades), spherical geometry, stereoscopic/panoramic cameras, and live Geometry Nodes colorbars/probes/annotations.
- **Space Converter + BSpace:**
  - MPI + CUDA/HIP distributed C++ converter for massive HPC simulations, with TCP remote mode streaming directly to CyclesPhi on supercomputers (`BRaaS-HPC`) so petascale data never leaves the cluster.
- **AstroCanvas:**
  - Single declarative JSON pipeline (`pipeline.json` + `blender.json`) backed by `yt` that reads both Athena++ AMR and SWIFT SPH out of the box, computes automatic distribution-driven transfer functions/cameras, exports **both** Blender Cycles scenes (`.vdb`/`.h5` including tracked B-field lines, isosurfaces, and debris) **and** standalone zero-install WebGL viewers (`Viewer/`), and runs on Blender 4.2+ CPU or GPU without requiring Blender 5.2, EGL, or an HPC cluster.
