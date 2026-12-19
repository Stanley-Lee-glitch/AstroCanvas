# AstroCanvas

**AstroCanvas** is a modular astrophysical visualization framework that turns simulation data into physically interpretable renders in Blender. It bridges scientific data libraries like `yt` with Blender's rendering engine, enabling automated, reproducible visualization workflows.

Comparison with other visualization tools:

| Capability | AstroCanvas | `yt` | ParaView / VisIt | AstroBlend | Houdini-astro | SciBlend | 3D Slicer |
|---|---|---|---|---|---|---|---|
| Particle-based snapshot input | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | — |
| Grid-based (AMR) snapshot input | ✓ | ✓ | ~ | ~ | ✓ | ~ | ~ |
| Volume rendering | ✓ | ✓ | ✓ | — | ✓ | — | ✓ |
| Feature extraction (isosurface/ridge) | ✓ | ✓ | ✓ | ~ | ~ | ~ | ~ |
| Physically-based ray-traced rendering | ✓ | — | ~ | ✓ | ✓ | ✓ | — |
| Field-driven color/opacity mapping | ✓ | ✓ | ✓ | ~ | ~ | ✓ | ✓ |
| Multi-frame 3D animation | ✓ | ~ | ~ | ~ | ✓ | ✓ | ~ |
| Open-source | ✓ | ✓ | ✓ | ✓ | — | ✓ | ✓ |

See more in the documentation:
https://stanley-lee-glitch.github.io/AstroCanvas/

## Architecture

AstroCanvas is split into five layers. Each layer only talks to the one after it, so the heavy
science runs in a normal Python environment and Blender only reads finished files.

```text
 snapshots ──► 1. Load ──► 2. Calculate ──► 3. Convert ──► .vdb + .vdb.json / .hdf5 ──► 5. Blender
                 (yt)       (numpy/scipy)     (openvdb, h5py)                              (bpy)
              └──────────────── 4. Sequence: one loop over all snapshots ────────────────┘
```

| Layer | Files | What it does |
|---|---|---|
| **1. Load** | `Backend/volume_data.py`, `Backend/particle_data.py`, `Backend/swift_species_map.py` | The only code that calls `yt`. `load_volume` reads AMR/grid snapshots into a `FieldHierarchy` (`layout="levels"`, `"blocks"` or `"auto"`); `load_particles` reads SPH snapshots into `SPHParticleData`. |
| **2. Calculate** | `Backend/field_ops.py`, `Backend/sph_particle_to_grid.py` | Pure numpy/scipy maths on arrays: SPH → grid, ridge detection, band fields for glass bands, filling AMR levels from finer ones, finding the collapsing core. |
| **3. Convert** | `Backend/vdb_io.py`, `Backend/volume_export.py`, `Backend/grid_to_surface.py`, `Backend/save_load_hdf5.py` | Writes files. `write_volume` writes any grid or AMR hierarchy; every `.vdb` goes through `vdb_io.write_vdb`, which always writes a `<name>.vdb.json` sidecar (grid names, value ranges, boxes, and extra data such as the AMR level box, the core position or the glass-band layers). Surfaces and particles go to HDF5. |
| **4. Sequence** | `Backend/pipeline.py`, `Backend/workflow.py` | `astrocanvas run pipeline.json` runs the whole backend from one settings file (see [Pipeline](Documentation/Pipeline.md)). Underneath, `export_sequence` is the one loop over a snapshot folder: it finds gaps in the numbering, fills missing or failed snapshots by interpolating their neighbours, keeps only those neighbours in memory, and can run frames in parallel and resume a killed run. |
| **5. Blender** | `Blender_Import/`, `Blender_Effect/` | Runs inside Blender. `setup_volume_animation` imports a VDB sequence and stores each sidecar on its object (`astrovis_meta`); materials (`amr_level_band_material`, `create_band_material`), the core-tracking camera and the glass-band renderer read that metadata instead of guessing from file names. |

Two entry points collect the public functions:

| | `astrocanvas.backend` | `astrocanvas.api` |
|---|---|---|
| Where you run it | **Normal Python** (terminal, Jupyter, a cluster job) | **Inside Blender** (Script Editor or `blender -b --python`) |
| Needs | `pip install -e .` (see below); `openvdb` for any VDB export (`volume` layers, `write_volume`) | Blender's bundled Python + `h5py` |
| What it's for | Step 1: turning simulation snapshots into `.vdb` / `.hdf5` files | Step 2: importing those files, building materials, cameras and the scene, rendering |

In short: **export with `backend` outside Blender, then import and render with `api` inside Blender.**
The backend is driven by one settings file per example, `pipeline.json`:

```json
{
  "input":  {"dir": "Data", "pattern": "*.athdf"},
  "load":   {"type": "volume", "fields": ["density"], "layout": "levels"},
  "layers": [{"type": "volume", "log": true}],
  "space":  {"scale": 100}
}
```

```bash
astrocanvas check pipeline.json     # list mistakes before anything runs
astrocanvas run pipeline.json       # export every snapshot (--workers 4, --resume, --set layers.0.res=128)
```

Loaders, ops and layers are plugins picked by name; your own steps go in a small Python file listed
in `"plugins"`. See [Pipeline](Documentation/Pipeline.md).

## Installation

### Step 1: Get the code (and, if you want, the example data)

The repository holds only the code and the light part of each example: scripts, notebooks,
small `.blend` files and settings (about 4 MB in all). The simulation data, the full backend
output and the examples' web viewers are too big for git and live in a public Google Drive
folder instead:
**[AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing)**.

```bash
git clone --depth 1 https://github.com/Stanley-Lee-glitch/AstroCanvas
cd AstroCanvas
```

Leave out `--depth 1` if you want the full history. GitHub's **Code → Download ZIP** gives the
same files.

#### Step 1b: Put the example data in place

One command from the root of your clone downloads an example's data and its web viewer straight
into the right folders (only the Python standard library is needed, nothing to install first):

```bash
python Tools/get_example_data.py stromgren        # 90 MB: snapshot + precomputed VDB (renders without the backend) + viewer
python Tools/get_example_data.py planet_impact    # 3.6 GB: 300 SPH snapshots + viewer
python Tools/get_example_data.py star_formation   # 8.8 GB: 29 Athena++ snapshots + viewer
python Tools/get_example_data.py all              # everything
python Tools/get_example_data.py all --viewer-only   # only the three web viewers (97 MB)
python Tools/get_example_data.py --list           # sizes, and what you already have
```

Files that are already in place are skipped, so an interrupted download can be run again.
`--data-only` skips the viewer, and `--only PATTERN` picks some snapshots, for example
`python Tools/get_example_data.py star_formation --only '*00140*'` for one.

To do it by hand instead, download what you need from the [Drive folder](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing) (each example has its own subfolder; in
Drive, select files or a folder and choose **Download**) and put it into your clone like this:

| Drive folder | What it holds | Put it in your clone at | Size |
|---|---|---|---|
| `Star_Formation/` | `DiskForm.hydro.00000` … `00140.athdf` (29 files: every 5th snapshot of the Athena++ AMR run, with density, velocity and magnetic field) | `Example/Star_Formation/Data/` | ~10 GB |
| `Star_Formation/` | `Star_Formation.blend` | `Example/Star_Formation/` (already in the repo) | 90 KB |
| `Stromgren_Ionization_Front/Data/` | `output_7bin_HHeZdust_real_0060.hdf5` (one trimmed SWIFT/CHIMES snapshot) | `Example/Stromgren_Ionization_Front/Data/` | ~28 MB |
| `Stromgren_Ionization_Front/Output/` | the precomputed backend output: `sequence.json` and `Stromgren/Stromgren_0000.vdb` (+ `.vdb.json`) | `Example/Stromgren_Ionization_Front/Output/` (keep the `Stromgren/` subfolder) | ~60 MB |
| `Stromgren_Ionization_Front/` | `Stromgren_Ionization_Front.blend` | `Example/Stromgren_Ionization_Front/` (already in the repo) | 90 KB |
| `Planet_Impact/` | `demo_impact_n50_*.hdf5` (SPH snapshots of the impact) | `Example/Planet_Impact/Data/` (next to `demo_impact_n50.xmf`, which is in the repo) | ~13 MB each |
| `Planet_Impact/` | `Planet_Impact.blend` | `Example/Planet_Impact/` (already in the repo) | 90 KB |
| each example folder (`Stromgren_Ionization_Front/`, or `Viewer_zip_parts/` in the other two) | the web viewer as `<Example>_Viewer.zip` (split into `.part00`, `.part01`, … under 7 MB) | join the parts in order (`cat *.part* > Viewer.zip`, or `copy /b` on Windows) and unzip into `Example/<Example>/`, which makes `Viewer/` | 6 to 77 MB |

The ANEOS tables for Planet Impact are fetched into `Data/EoS/` on the first run. Downloads of
big folders come as several zip files; unzip them all into the same target folder.

When it is in place an example folder looks like this (Strömgren shown):

```text
Example/Stromgren_Ionization_Front/
├── Data/output_7bin_HHeZdust_real_0060.hdf5          <- from Drive
├── Output/sequence.json                               <- from Drive (also in the repo)
├── Output/Stromgren/Stromgren_0000.vdb                <- from Drive
├── Output/Stromgren/Stromgren_0000.vdb.json           <- from Drive (also in the repo)
├── Viewer/                                            <- from Drive (web viewer)
├── Stromgren_Ionization_Front.blend, *.ipynb, pipeline.json, blender.json, Images/   <- in the repo
```

With the Strömgren `Output/` in place you can open `Stromgren_Ionization_Front.blend` and render
without running the backend (useful where `yt` cannot run, for example on Windows with
Application Control). You only need the data for the examples you want to run; the online
viewers and the docs work without any of it.

### Step 2: Install the `astrocanvas` package (for the export step)

AstroCanvas is a pip package. It targets **Python 3.11** (3.9 or newer works). This is the Python
you use for the export step, outside Blender. From inside your clone:

```bash
pip install -e .
```

This installs `astrocanvas` and its dependencies (`numpy`, `scipy`, `h5py`, `matplotlib`,
`scikit-image`, `numba`, `yt`). `-e` (editable) means the installed package *is* your clone, so
changes to the code (or a `git pull`) take effect without reinstalling. After this,
`import astrocanvas.backend` works from any folder; no `sys.path` lines are needed.

`requirements.txt` still lists the exact versions AstroCanvas was tested with, if you want to pin
them: `pip install -r requirements.txt -e .`.

#### Without cloning

pip can install straight from GitHub (it downloads the ~4 MB repository; the installed package
holds only the code):

```bash
pip install "git+https://github.com/Stanley-Lee-glitch/AstroCanvas"
```

#### VDB export support (`openvdb`)

Needed for every volume render, i.e. any `volume` layer or `write_volume`
call (every bundled example uses it). It is not on PyPI, so pip cannot install it as a
dependency. Install it with conda, into the same environment as AstroCanvas:

```bash
conda install -c conda-forge openvdb
```

Without it, the surface and particle (HDF5) exports still work, and `import astrocanvas.backend`
still works (`openvdb` is only imported when a VDB is written).

### Step 3: Set up Blender's Python

**Blender does not use your system Python**; it has its own bundled interpreter.
AstroCanvas supports Blender 4.2 LTS and 5.x: CI (`.github/workflows/tests.yml`) runs a headless
smoke test of the Blender side with both (`tests/blender_smoke.py`).

#### (A) Make `astrocanvas` importable in Blender

The pip install from Step 2 is not visible to Blender, which has its own Python. The cloned
folder *is* the `astrocanvas` package; its `local_import.py` registers it under that name,
whatever the folder is called (git clones it as `AstroCanvas/`). In Blender's **Scripting** tab:

```python
import runpy
runpy.run_path(r"C:\path\to\AstroCanvas\local_import.py")   # inside your clone
import astrocanvas.api
```

If the last line runs without an error, the package is found. The example scripts do this
for you with `runpy.run_path("../../local_import.py")`.

#### (B) Install `h5py` into Blender's Python

`astrocanvas.api` needs `numpy` (already bundled with Blender) and, to import astrocanvas `.h5` files, `h5py`.
VDB workflows (for example the Strömgren `.blend` with its shipped `Output/`) run in stock Blender
without `h5py`, so you can skip this step if you only use those. Common colormaps (viridis,
plasma, inferno, magma, cividis, turbo, coolwarm, twilight) are built in; install `matplotlib` too
only if you want another matplotlib colormap name.

1. Find Blender's bundled Python executable. Typical locations:
   - **Windows:** `C:\Program Files\Blender Foundation\Blender <version>\<version>\python\bin\python.exe`
   - **macOS:** `/Applications/Blender.app/Contents/Resources/<version>/python/bin/python3.x`
   - **Linux:** `<blender_install_dir>/<version>/python/bin/python3.x`
2. Install through that interpreter:
   ```bash
   "<path-to-blender-python>" -m ensurepip
   "<path-to-blender-python>" -m pip install h5py
   ```
3. Restart Blender and check in the Python console:
   ```python
   import numpy, h5py
   print(numpy.__version__, h5py.__version__)
   ```

## Quickstart

There are runnable examples in the [`Example/`](Example/) folder. Each has a notebook that
walks through it, a `pipeline.json` (the backend, step 1: `astrocanvas run pipeline.json`)
and a `blender.json` (the Blender scene, step 2: read by the shared `blender_scene.py`, no Blender code to write). Start with [`Star_Formation`](Example/Star_Formation/Star_Formation.ipynb).

| Example | Demonstrates | Needs |
|---|---|---|
| [`Star_Formation`](Example/Star_Formation/Star_Formation.ipynb) | AMR snapshots → one seamless VDB per AMR level (`layout="levels"`) → Gaussian-band volume render with a camera that follows the collapsing core | `astrocanvas` + `openvdb`, Star Formation data |
| [`Stromgren_Ionization_Front`](Example/Stromgren_Ionization_Front/Stromgren_Ionization_Front.ipynb) | SPH snapshot → ion-fraction grids → band VDB → glass-band render (one shell per ion) | `astrocanvas` + `openvdb`, Stromgren data |
| [`Planet_Impact`](Example/Planet_Impact/Planet_Impact.ipynb) | SPH snapshots → material state from ANEOS → gas VDB + surface mesh + debris fragments; all of the look in `blender.json` | `astrocanvas` + `openvdb` (snapshots downloaded separately) |

Each example also has an interactive browser viewer in `Viewer/`, see [Interactive viewer](#interactive-viewer-no-blender).

Running an example from the command line looks like this (Star Formation shown):

```bash
cd Example/Star_Formation
astrocanvas run pipeline.json               # writes Output/Star_Formation_level_<L>/*_NNNN.vdb + Output/sequence.json
                                            # (without pip install: python ../../cli.py run pipeline.json)
blender -b --factory-startup -E CYCLES --python ../../blender_scene.py -o "//Blender_Plot/frame_" -s 0 -e 28 -a -- blender.json
                                            # Blender's options go before "--"; after it: the settings file and
                                            # --set camera.view=mid (any blender.json key) for one run
```

`blender.json` describes the whole Blender scene: `objects` (each with a `type`: `volume`,
`mesh_sequence`, `glass_bands`, `field_lines`, and a `material`: `amr_level_bands`, `glow_gas`,
`glow_surface`), `camera` (`look_at`, `orbit`, or `views` with the core-tracking camera),
`lights`, `world` and `render`. Keys starting with `_` are comments. `blender_scene.py` at the top
of the clone reads it for every example (`python blender_scene.py --describe` with `bpy`
installed lists every type and option; the code is `Blender_Effect/scene_config.py`).

Or open the example's `.blend` in Blender (`Star_Formation.blend`, `Stromgren_Ionization_Front.blend`, `Planet_Impact.blend`):
it holds no data, only `blender_scene.py` in the Scripting tab, which reads `blender.json` next to the .blend. Run step 1 first so `Output/`
exists (Strömgren ships its `Output/` precomputed, so it can skip step 1), then press **Run Script** (Star Formation: then F12 / Ctrl+F12 to render; Strömgren shows its glass
bands live in the viewport, in Rendered mode with Eevee, and renders the final composite only with `objects.shells.render` set to `composite`). Edit `blender.json` and press Run Script again to change the look. The `.blend` keeps a copy of `blender_scene.py`: after editing it, run
`python Example/build_example_blends.py` (needs `pip install bpy==4.2.0`) so the copy matches.
`--check` only reports differences, and `tests/test_example_blends.py` runs it when `bpy` is installed.

The shipped Star Formation data is every 5th snapshot, so frame *N* is snapshot 5*N*. The
`run.sh` next to each script runs both steps in one (Slurm) job and renders each frame as soon as
`Output/sequence.json` lists it.

## Interactive viewer (no Blender)

[`Viewer/viewer.html`](Viewer/viewer.html) is **one generic WebGL page for every dataset**. It holds only drawing code
(ray-marched volumes and nested AMR levels, glass-band shells, surface meshes, points, field lines) and reads
everything else from a data folder, so the same page works for any data AstroCanvas exports:

| File in the folder | What it holds |
|---|---|
| `index.html` | a copy of `Viewer/viewer.html` (the page reads the folder it sits in) |
| `data.json` | what the data is: frames, AMR boxes, value ranges, file names. Written by the builder; rebuild rather than edit |
| `view.json` | how it looks: title and texts, density bands or shell colours, tone, camera views. Edit and reload; every key is optional and has an automatic default, so a folder without `view.json` still shows a sensible picture |
| `data/` | volumes as PNG mosaics, field lines and meshes as JSON |

Drag to orbit, scroll to zoom, W A S D Q E to fly. It ray-marches the same density bands / glass-band shells /
impact look as the Blender scripts, in real time, but with simpler lighting than Cycles (no shadows or reflections),
so use it to explore and tune, and Blender for final frames. Open the examples online at
**https://stanley-lee-glitch.github.io/AstroCanvas/Viewers/**, or download the viewer folders next to each
example with `python Tools/get_example_data.py all --viewer-only`:

| Viewer | What it shows |
|---|---|
| [`Example/Star_Formation/Viewer`](Example/Star_Formation/Viewer/index.html) | all shipped snapshots as an animation (play, scrub, blend between snapshots; downloads everything in the background), with animated magnetic field lines you can show or hide (*Show magnetic field lines* box, `B` key, `?bfield=0` or `1` in the URL, `"lines_visible"` in `view.json`) |
| [`Example/Stromgren_Ionization_Front/Viewer`](Example/Stromgren_Ionization_Front/Viewer/index.html) | the four nitrogen ion shells with the `blender.json` glass-band colours |
| [`Example/Planet_Impact/Viewer`](Example/Planet_Impact/Viewer/index.html) | surface mesh + vapour/spray volume + debris for 31 snapshots (every 10th, 0 to 5.8 h), time slider and Play |

Three ways to open a folder, none needs a server of ours:

```bash
cd Example/Star_Formation/Viewer && python -m http.server 8000   # 1. any static web server: open http://localhost:8000
```

2. `viewer.html?data=<folder>/` on any static host (GitHub Pages) or in Jupyter, e.g.
   `IFrame("Viewer/index.html", "100%", 650)` in the example notebooks (last cell).
3. Double-click `index.html`: browsers do not let a page opened from disk read the files next to it, so the page
   asks you to drop or pick the folder, and reads it locally (nothing is uploaded).

To build a viewer folder from data (only `numpy h5py scipy pillow`; Stromgren also needs the backend):

```bash
python Viewer/make_viewer.py sf Example/Star_Formation/Data/*.athdf --out Example/Star_Formation/Viewer
python Viewer/build_stromgren.py Example/Stromgren_Ionization_Front/Data/output_7bin_HHeZdust_real_0060.hdf5 strom 256
python Viewer/make_viewer.py strom strom.npz --out Example/Stromgren_Ionization_Front/Viewer
python Viewer/make_viewer.py update Example/*/Viewer*   # put the newest viewer.html into built folders (data untouched)
```

The example viewers are not in git. After rebuilding one that should be published (the docs site downloads them
from Drive when it builds), run `python Tools/get_example_data.py --pack-viewer star_formation` (or `stromgren`,
`planet_impact`): it zips the folder into parts under 7 MB in `viewer_upload/` and prints what to upload to Drive
and which ids, size and checksum to put in `Tools/example_data.json`.

`--inline` writes a single self-contained `index.html` instead (settings and data embedded). See the docstrings
of `make_viewer.py` (field lines: `--lines`, or `bfield DIR <athdf files with Bcc1-3 and vel1-3>` to add animated lines to a built
Star Formation viewer) and `build_impact.py` for the other options.

The `bfield` lines are *tracked*: each line's seed is carried with the gas velocity from snapshot to snapshot and the
line is traced again, so the page moves the same lines smoothly between snapshots instead of cross-fading unrelated
sets (`--crossfade` keeps the old way). `DIR/data/lines_accuracy.json` reports, per gap and set, how many lines carried
over and how far the advected lines drift from the retraced ones. The same lines go into Blender as glowing tubes with
`import_field_lines` (`objects.field_lines` in `Example/Star_Formation/blender.json`, off by default).

The Star Formation animation opens with an **Auto camera** (button or `C`): the camera frames the cloud, flies in
as the core collapses and follows it, the same path as the Blender example's `camera.view` `track` (`Backend/camera_path.py`).
Retune it without the snapshots: `python Viewer/make_viewer.py camera Example/Star_Formation/Viewer --form-value 3.3 --zoom-snapshots 40`.

## Tests

The calculation, conversion and sequence layers have a small test suite that needs neither
`yt` nor Blender (the VDB tests are skipped without `openvdb`):

```bash
pip install -e ".[test]"     # AstroCanvas + pytest
python -m pytest tests
```

## Next steps

The documentation explains each layer and the lower-level functions behind the export presets:

- [`Documentation/Architecture.md`](Documentation/Architecture.md): the five layers, the export loop and the `.vdb.json` sidecar format
- [`Documentation/Backend/Volume_Data.md`](Documentation/Backend/Volume_Data.md): AMR/grid loading (`load_volume` layouts), VDB and surface export
- [`Documentation/Backend/Particle_Data.md`](Documentation/Backend/Particle_Data.md): SPH loading, SPH → grid, band VDBs for glass bands
- [`Documentation/Backend/Save_and_load.md`](Documentation/Backend/Save_and_load.md): the HDF5 exchange format
- [`Documentation/Blender/Animation_setup.md`](Documentation/Blender/Animation_setup.md): importing sequences, the core-tracking camera
- [`Documentation/Blender/Node_and_shading.md`](Documentation/Blender/Node_and_shading.md): materials (band materials, AMR level blending), glass bands, Geometry Nodes
- [`Documentation/Blender/Object_and_scene.md`](Documentation/Blender/Object_and_scene.md): objects, camera, lights, render settings
