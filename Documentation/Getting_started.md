# Getting started

This page installs AstroCanvas, downloads a small example and takes it all the way to a Blender
render and a web page, then does the same for data of your own.

## 1. Get the code

```bash
git clone --depth 1 https://github.com/Stanley-Lee-glitch/AstroCanvas
cd AstroCanvas
```

The repository is about 5 MB: code, documentation and tests. Example data is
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

Without it you can still build web pages (`export.viewer` without `export.blender`), and write surfaces and particles
(`.h5`) for Blender. Only the `.vdb` volumes for Blender need it.

## 3. Set up Blender

AstroCanvas supports **Blender 4.2 LTS and 5.x**. Get it from [blender.org](https://www.blender.org/download/): the one in Ubuntu's own packages
uses an old OpenVDB and shows our volumes as black. Blender has its own Python, so two small steps:

**Make `astrocanvas` importable in Blender.** `astrocanvas render` and the example `.blend`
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

The examples are not in git. Their settings, snapshots, some backend output and their web viewers live in the public
[AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing)
Google Drive folder. One command puts them into `Example/` of your clone:

```bash
python Tools/get_example_data.py --list               # all examples, their sizes, and what you already have
python Tools/get_example_data.py sedov_blast          # 40 MB: four snapshots of a point explosion
python Tools/get_example_data.py stromgren            # 95 MB: one SPH snapshot
python Tools/get_example_data.py planet_impact        # 3.9 GB: 300 SPH snapshots
python Tools/get_example_data.py star_formation       # 9.8 GB: 29 Athena++ snapshots
python Tools/get_example_data.py all --settings-only  # the JSON files, notebooks and scripts of every example
python Tools/get_example_data.py all --viewer-only    # only the web viewers
```

`--data-only` skips the viewer and `--only PATTERN` picks some snapshots (the settings always come along). Files you
already have are skipped, and a settings file you changed is kept (`--reset-settings` puts the original back). Snapshots of public
datasets made by others come from the [yt project's site](https://yt-project.org/data/), not from Drive. Downloads are
checked for completeness. The [Examples](Examples.md) page describes each one.

## 5. Run your first example

Strömgren (`python Tools/get_example_data.py stromgren`) shows every step. From its folder:

```bash
cd Example/Stromgren_Ionization_Front
astrocanvas check pipeline.json        # lists mistakes before anything runs
astrocanvas run pipeline.json          # snapshot -> Output/ (.vdb, sequence.json) and the web page in Viewer/
                                       # (without pip install: python ../../cli.py run pipeline.json)
```

This takes one to two minutes. Strömgren ships its `Output/` precomputed, so you can skip `run` if you only want to render.

Then build the Blender scene from `blender.json`, either from the command line (it looks for Blender on the PATH, in the usual install folder and in the `BLENDER` variable; or give `--blender PATH`):

```bash
astrocanvas render blender.json --frames 0
```

or by opening `Stromgren_Ionization_Front.blend` and pressing **Run Script** in the Scripting tab.

And open the web viewer, which needs no Blender:

```bash
cd Viewer && python -m http.server 8000      # then open http://localhost:8000
```

## 6. Your own data

The steps below use the Sedov example's snapshots (`python Tools/get_example_data.py sedov_blast`) as if they were yours.

**Look at one snapshot.** One command and no settings file: it writes the web page and opens it in your browser
([options](Viewer/html_settings.md#one-snapshot-with-no-settings-astrocanvas-view)):

```bash
astrocanvas view Example/Sedov_Blast/Data/sedov_hdf5_chk_0003
astrocanvas view Example/Sedov_Blast/Data/sedov_hdf5_chk_0003 --field velocity_x
```

Or in a Jupyter notebook:

```python
import astrocanvas
astrocanvas.view("Example/Sedov_Blast/Data/sedov_hdf5_chk_0003", field="density")
```

Bands, colours, slices and values are all tuned and read on the page itself.

**See which fields it has**, and whether to load it as `volume` (grids) or `particles`:

```bash
astrocanvas fields Example/Sedov_Blast/Data/sedov_hdf5_chk_0003
```

**Write a `pipeline.json`** in a new folder. This one is enough for a grid code:

```json
{
  "snapshot": {"name": "Blast", "input": {"dir": "../Example/Sedov_Blast/Data", "pattern": "sedov_hdf5_chk_*"}},
  "loading": {"type": "volume", "fields": ["density"], "layout": "auto"},
  "export": {
    "space": {"center": true, "fit": 100},
    "blender": {"enabled": true, "dir": "Output"},
    "viewer": {"enabled": true, "dir": "Viewer", "res": 128, "every": 1},
    "objects": [{"type": "volume", "log": true}]
  }
}
```

SPH particles go onto a grid first: see [Particle (SPH) data](Pipeline/Particle_Data.md) for that `pipeline.json`.

**Build only the web page**, which is quick and needs no `openvdb`:

```bash
astrocanvas check pipeline.json
astrocanvas run pipeline.json --set export.blender.enabled=false --set export.viewer.every=2   # every 2nd snapshot
cd Viewer && python -m http.server 8000                                                        # open http://localhost:8000
```

The bands and the camera are automatic. Change them on the page until you like the picture, then press
**Export blender.json (animation)**, or **Export blender.json** for only the view and snapshot on screen, and put the
file next to `pipeline.json`. Its `frames` go up to the last snapshot on the page: write `"end": null` to render them all.

**Run everything and render:**

```bash
astrocanvas run pipeline.json
astrocanvas render blender.json
```

Blender now shows what the page showed. From here on, changing the look never needs a new `run`.

## 7. Tests

The calculation, conversion and sequence layers have a test suite that needs neither example data nor
Blender (VDB tests are skipped without `openvdb`):

```bash
pip install -e ".[test]"
python -m pytest tests
```

## Next

- [Examples](Examples.md): what each example shows and how its files fit together.
- [pipeline.json](Pipeline/pipeline_json.md): point AstroCanvas at your own snapshots.
