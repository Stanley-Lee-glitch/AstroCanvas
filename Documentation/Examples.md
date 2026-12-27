# Examples

Each example is a folder with its settings, its snapshots, some backend output and its web viewer. The folders live in
the public [AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing)
Google Drive folder, not in git. One command puts them into `Example/` of your clone:

```bash
python Tools/get_example_data.py sedov_blast          # one example, ready to run
python Tools/get_example_data.py all --settings-only  # only the settings, notebooks and scripts of all of them
```

Every example has the same four folders, in Drive, after a download and after a run:

| Folder | Holds |
|---|---|
| `Data/` | the snapshots (public datasets come from their own site) |
| `Output/` | what the backend writes for Blender |
| `Viewer/` | the web page |
| `Images/` | example pictures, and your Blender renders |

In Drive, `Viewer/` and most `Output/` folders hold a zip; the command above unpacks it.

(More options in [Getting started](Getting_started.md#4-get-example-data).) See them all running in the
[interactive viewers](Viewers.md).

## The three full examples

These come with a notebook that walks through the example, a `.blend` that runs the shared Blender script, and a
`run.sh` that does everything in one (Slurm) job.

| Example | Input | Shows | Size |
|---|---|---|---|
| [Star Formation](#star-formation) | Athena++ AMR, 29 snapshots | one VDB per AMR level, Gaussian density bands, a camera that follows the collapsing core, magnetic field lines | 9.8 GB |
| [Strömgren ionisation front](#stromgren-ionisation-front) | SWIFT SPH with CHIMES chemistry, 1 snapshot | ion fractions deposited on a grid, glass-like shells (one per ion) | 254 MB |
| [Planet Impact](#planet-impact) | SWIFT planetary SPH, 300 snapshots | material states from ANEOS tables, gas volume + surface mesh + debris fragments, a custom plugin | 3.9 GB |

## Small examples from public datasets

Each is one `pipeline.json` and one `blender.json`, a good start for data from the same kind of code. The snapshots are
other people's public data, so they are downloaded from the [yt project's site](https://yt-project.org/data/) instead of
our Drive folder. The Drive folder has the backend output of one snapshot and the full viewer.

| Name | Shows | Code | Size |
|---|---|---|---|
| `sedov_blast` | a point explosion in uniform gas, 4 snapshots | FLASH | 40 MB |
| `two_spheres` | two gas spheres collapsing, 12 snapshots | Enzo | 24 MB |
| `turbulent_box` | filaments and clumps in turbulent gas, 1 snapshot | Orion2 | 98 MB |
| `shock_cloud` | a shock hitting a dense cloud | Athena | 113 MB |
| `gas_sloshing` | hot gas sloshing in a galaxy cluster, 7 snapshots | FLASH | 1.1 GB |
| `isolated_galaxy` | a disc galaxy and the gas around it, 1 snapshot | Enzo | 322 MB |
| `cosmology` | the cosmic web forming, 47 snapshots | Enzo | 453 MB |

If you show one of these in your own work, cite the data and the code: [what to cite for each example](References.md#example-data).

The camera is automatic in all of them: `blender.json` sets none. To frame one differently, see
[the camera settings](Blender/blender_json.md#camera).

## Running an example

Every example runs the same two steps:

```bash
cd Example/<name>
astrocanvas run pipeline.json       # 1. backend -> Output/
astrocanvas render blender.json     # 2. render -> Images/
```

For the three full examples, `bash run.sh` (`sbatch run.sh` on a cluster) does both and renders each frame as soon as the backend has
written it. Its settings are environment variables listed at the top of each `run.sh`
(`FRAME_START`, `FRAME_END`, `SKIP_BACKEND=1`, `BLENDER_SET="key=value ..."`, ...).

For the three full examples, `astrocanvas render` draws the cinematic look by default; pass `--set look=null` for the scientific look of the web page.

## Star Formation

`Example/Star_Formation/`: a collapsing, magnetised cloud with nested AMR levels, from the
simulations of [Tu et al. 2024](References.md#tu-2024) with Athena++ ([Stone et al. 2020](References.md#stone-2020)).

**`pipeline.json`** loads `density`, `magnetic_field_x/y/z` and `velocity_x/y/z` as one seamless grid per
AMR level, traces the magnetic field lines on those level grids, from the whole cloud down to the disk,
tracked from snapshot to snapshot with the gas velocity, and writes
only `density` (as log10) to the per-level VDBs alongside the field lines:

```json
{
  "snapshot": {"name": "Star_Formation", "input": {"dir": "Data", "pattern": "*.athdf"}},
  "loading":  {"type": "volume", "layout": "levels",
               "fields": ["density", "magnetic_field_x", "magnetic_field_y", "magnetic_field_z",
                          "velocity_x", "velocity_y", "velocity_z"]},
  "calculation": [{"op": "field_lines",
                   "input": {"magnetic_field": ["magnetic_field_x", "magnetic_field_y", "magnetic_field_z"],
                             "velocity": ["velocity_x", "velocity_y", "velocity_z"],
                             "density": "density"},
                   "settings": {"track": true}}],
  "export":   {"space": {"scale": 100},
               "blender": {"enabled": true, "dir": "Output"},
               "viewer": {"enabled": true, "dir": "Viewer", "res": 128, "every": 1},
               "objects": [{"type": "volume", "name": "Star_Formation", "fields": ["density"], "log": true},
                           {"type": "lines", "name": "B_lines"}]}
}
```

Output: `Output/Star_Formation_level_<L>/Star_Formation_level_<L>_NNNN.vdb` and the field lines in
`Output/B_lines/B_lines_NNNN.h5`. Each sidecar stores the
level's box, the next finer box and the density peak (the "core"), which Blender uses to blend levels
and to follow the core. Each sidecar also stores the distribution of log density (percentiles and a
histogram), from which Blender and the viewer pick their band levels automatically.

**`blender.json`** uses a `views` camera with `"view": "track"` (frame the cloud, fly in once the core forms,
then follow the core, along the track the pipeline wrote into `Output/sequence.json`) and an `amr_level_bands` material with the ten
hand-tuned log-density bands (0.09 dex wide, [turbo](References.md#mikhailov-2019) colours), blended across AMR levels; leave out
`levels` for the automatic ones. Set `objects.field_lines.enabled` to `true` to add the magnetic field
lines from `Output/B_lines/` as glowing tubes (`field_lines.sets` can set their tube radius and colour range).

The web page uses the same bands; the `html` block of `blender.json` adds its title, view buttons and whether
the field lines show at start.

The shipped data is every 5th snapshot, so frame *N* is snapshot 5*N*.

## Strömgren ionisation front

`Example/Stromgren_Ionization_Front/`: an ionisation front expanding into gas, with nitrogen ions from
CHIMES chemistry ([Richings et al. 2014a](References.md#richings-2014a), [b](References.md#richings-2014b)). The snapshot
is from T. K. Chan and couples radiation and chemistry in SWIFT ([Schaller et al. 2024](References.md#schaller-2024);
SPARCS, [Chan et al. 2026](References.md#chan-2026)).

**`pipeline.json`** loads the SPH particles with the `species_fraction` derived field (example plugin `astrocanvas/backend/plugin/swift_chimes_species.py`) (`NI_fraction`,
`NII_fraction`, ...), deposits them on a 256³ grid, finds their ridges, and writes four
thin **bands**, one shell per ion, in a box centred and scaled to [-0.5, 0.5]:

```json
{
  "loading": {"type": "particles", "ptype": "PartType0", "fields": ["particle_mass", "smoothing_length", "density"],
              "derived": [{"type": "species_fraction", "element": "N"}]},
  "calculation": [
    {"op": "deposit",
     "input": {"field": ["NI_fraction", "NII_fraction"], "smoothing_length": "smoothing_length",
               "mass": "particle_mass", "density": "density"},
     "settings": {"res": 256}, "output": {"grid": "ions"}},
    {"op": "ridges", "input": {"grid": "ions", "field": ["NI_fraction", "NII_fraction"]}},
    {"op": "bands", "input": {"grid": "ions"},
     "settings": {"both_modes": true,
                  "bands": [{"field": "NI_fraction",  "mode": "contour", "level": 0.5, "width": 0.02},
                            {"field": "NII_fraction", "mode": "ridge",   "level": 0.9, "width": 0.04}]}}
  ],
  "export": {"space": {"center": true, "fit": 1},
             "blender": {"enabled": true, "dir": "Output"},
             "viewer": {"enabled": true, "dir": "Viewer", "res": 256, "every": 1},
             "objects": [{"type": "volume", "grid": "ions", "half_float": true}]}
}
```

On the web page each ion has its own colour, level and width, and with `"both_modes": true` a switch between
contour and ridge. Ridge suits ions that peak inside a layer (NII, NIII). NI and NIV fill whole regions
instead, so their ridges come out in pieces and contour shows them better.

**`blender.json`** has one `glass_bands` object: each ion shell is rendered on its own and the shells
are composited with the colours, gains and `tone` you set. `"render": "none"` (the default in the
`.blend`) shows a live look in the viewport; `"composite"` renders the final images to `Images/`.
After changing only colours, `--set objects.shells.reuse_layers=true` redoes the composite in seconds.

`Output/` ships precomputed, so you can render without running the backend.

## Planet Impact

`Example/Planet_Impact/`: a giant impact between planets, the example that comes with SWIFT
([Schaller et al. 2024](References.md#schaller-2024); planetary SPH: [Kegerreis et al. 2019](References.md#kegerreis-2019)).
It is the Moon-forming impact of [Kegerreis et al. 2022](References.md#kegerreis-2022), the paper behind
[NASA's Moon origin simulation](https://www.nasa.gov/feature/ames/lunar-origins-simulations), with about 118,000 particles
instead of their 10 to 100 million: a Mars-sized body (0.13 Earth masses) hits the young Earth (0.89) at 45° and at the
mutual escape speed. The 300 snapshots to download cover 0 to 5.8 hours;
the web viewer was made from the complete run, 1001 snapshots up to 19.4 hours.

**`pipeline.json`** shows how far plugins go. It loads SWIFT particles, runs the
`phase_fields` step of an example plugin (`astrocanvas/backend/plugin/aneos_phase.py`: temperature, phase, melt and vapour fractions from [ANEOS tables](Pipeline/Planetary_EoS.md#4-aneos-tables), downloaded into
`Data/EoS/` on the first run). Its own plugin file `planet_impact.py` only calculates:

- a step run once (`"once": true`), `impact_center`, that fixes one box on the target body at the first snapshot;
- steps that return arrays: `impact_fields` (condensed and vapour mass, temperature, spray and debris
  fields per particle), `gas_temperature` and `debris` (condensed particles outside the surface).

The built-in `deposit` step puts those fields on two grids, and three export objects write each frame,
each to its own file: a gas VDB (`volume`: vapour, spray, temperature), a surface mesh of the condensed
material (`surface`) and the debris particles (`particles`).

**`blender.json`** puts the gas in a `glow_gas` volume, the surface on a `glow_surface` mesh (rough
dark crust, glossy glowing melt) and the debris as fragments with rocky or molten surfaces, all coloured by one `amber`
temperature palette and lit by two suns. The web page uses the same palette, glow, densities and lights; only
`html.impact` fades the vapour with time, for the page alone. It shows every 10th snapshot (`export.viewer.every`), 30 if you
run the downloaded snapshots. The website shows all 1001 of the complete run:
the page reads them from [Zenodo](https://doi.org/10.5281/zenodo.25596479), so it needs an internet connection, also after a download.

The plugin is explained line by line in [Plugins](Pipeline/Plugins.md#a-full-example-planet-impact).

## Notebooks

The notebook of each full example (`Star_Formation.ipynb`, `Stromgren_Ionization_Front.ipynb`,
`Planet_Impact.ipynb`) runs the same steps cell by cell, shows intermediate results, and opens the web
viewer in its last cell.

## Adding an example

1. Make `Example/<Name>/` with `pipeline.json`, `blender.json` and a short `README.md`, and run it with both
   `export.blender` and `export.viewer` enabled. Add a `preview.jpg` (640 pixels wide) to its `Viewer/`
   and at least one picture to `Images/`.
2. Add an entry to `Tools/example_data.json`: `title`, `description` and `credit` (the menu entry and text on the
   [viewers page](Viewers.md)), a row in the [table of what to cite](References.md#example-data), and the `viewer` and `output` folders. Snapshots that are published elsewhere go under
   `archive` (address, size, sha256), so they are downloaded from their own site.
3. `python Tools/get_example_data.py --pack-viewer <name>` and `--pack-output <name>` zip the two folders and print what
   to upload to Drive and what to write in the entry. List each settings file and picture under `files` with `"settings": true`.

The website needs nothing else: its build downloads every viewer in the list and adds it to the viewers page. The whole
site has to stay under 1 GB, the limit of GitHub Pages.

Settings kept in Drive have no git history. To change one, upload the new file and put its new id and size in
`example_data.json`: that change is in git.
