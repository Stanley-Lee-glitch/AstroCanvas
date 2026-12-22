# Getting started

This page installs AstroCanvas, downloads the smallest example and takes it all the way to a Blender
render and a web viewer.

## 1. Get the code

```bash
git clone --depth 1 https://github.com/Stanley-Lee-glitch/AstroCanvas
cd AstroCanvas
```

The repository is about 4 MB: code, notebooks, small `.blend` files and settings. Example data is
downloaded separately (step 4).

## 2. Install the `astrocanvas` package

AstroCanvas targets **Python 3.11** (3.9 or newer works). From inside your clone:

```bash
pip install -e .                          # astrocanvas + numpy, scipy, h5py, matplotlib, scikit-image, numba, yt
pip install -r requirements.txt -e .      # the same, with the exact tested versions
```

**VDB export** needs `openvdb`, which comes from conda:

```bash
conda install -c conda-forge openvdb
```

Without it, surface and particle (HDF5) exports still work, but no `volume` layer can be written.

## 3. Set up Blender

AstroCanvas supports **Blender 4.2 LTS and 5.x**. Blender has its own Python, so two small steps:

**Make `astrocanvas` importable in Blender.** The shared `blender_scene.py` and the example `.blend`
files do this for you. In your own scripts, in the **Scripting** tab:

```python
import runpy
runpy.run_path(r"C:\path\to\AstroCanvas\local_import.py")   # inside your clone
import astrocanvas.blender.scene
```

**Install `h5py` into Blender's Python** (only to import `.h5` meshes and particles; VDB volumes work in stock Blender):

```bash
"<path-to-blender-python>" -m ensurepip
"<path-to-blender-python>" -m pip install h5py
```

Blender's Python is under `<blender_install>/<version>/python/bin/`
(Windows: `C:\Program Files\Blender Foundation\Blender <version>\<version>\python\bin\python.exe`).

## 4. Get example data

The snapshots and precomputed outputs live in the public
[AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing)
Google Drive folder. One command puts them in the right place of your clone:

```bash
python Tools/get_example_data.py stromgren          # 90 MB: snapshot + precomputed VDB + viewer
python Tools/get_example_data.py planet_impact      # 3.6 GB: 300 SPH snapshots + viewer
python Tools/get_example_data.py star_formation     # 8.8 GB: 29 Athena++ snapshots + viewer
python Tools/get_example_data.py all                # everything
python Tools/get_example_data.py all --viewer-only  # only the three web viewers (97 MB)
python Tools/get_example_data.py --list             # sizes, and what you already have
```

`--data-only` skips the viewer and `--only PATTERN` picks some snapshots. Downloads are checked against
their checksums, and files you already have are skipped.

## 5. Run your first example

Strömgren is the smallest. From its folder:

```bash
cd Example/Stromgren_Ionization_Front
astrocanvas check pipeline.json        # lists mistakes before anything runs
astrocanvas run pipeline.json          # snapshot -> Output/*.vdb + Output/sequence.json
                                       # (without pip install: python ../../cli.py run pipeline.json)
```

Strömgren ships its `Output/` precomputed, so you can skip `run` if you only want to render.

Then build the Blender scene from `blender.json`, either headless:

```bash
blender -b --factory-startup --python ../../blender_scene.py -f 0 -- blender.json
```

or by opening `Stromgren_Ionization_Front.blend` and pressing **Run Script** in the Scripting tab.

And open the web viewer, which needs no Blender:

```bash
cd Viewer && python -m http.server 8000      # then open http://localhost:8000
```

Or inspect any `yt` dataset directly in a Jupyter notebook in one line (no `pipeline.json`, `openvdb`, or Blender needed):

```python
import yt, astrocanvas

ds = yt.load("DiskForm.hydro.00040.athdf")
astrocanvas.view(ds, field="density", layout="levels", height=600)
```

Pass `center=[x, y, z], size=L` to crop a sub-region in simulation code units, or `out="preview.html"` to save a standalone HTML file.

## 6. Tests

The calculation, conversion and sequence layers have a test suite that needs neither `yt` data nor
Blender (VDB tests are skipped without `openvdb`):

```bash
pip install -e ".[test]"
python -m pytest tests
```

## Next

- [Examples](Examples.md): what each of the three examples shows and how its three files fit together.
- [pipeline.json](Pipeline/pipeline_json.md): point AstroCanvas at your own snapshots.
