# Examples

Each folder in `Example/` is a complete project: its three JSON files, a notebook that walks through
it, a `.blend` that runs the shared Blender script, and a `run.sh` that does everything in one (Slurm)
job. Download the data first with `python Tools/get_example_data.py <name>` (see
[Getting started](Getting_started.md#4-get-example-data)).

| Example | Input | Shows | Size |
|---|---|---|---|
| [Star Formation](#star-formation) | Athena++ AMR, 29 snapshots | one VDB per AMR level, Gaussian density bands, a camera that follows the collapsing core, magnetic field lines | 8.8 GB |
| [Strömgren ionisation front](#stromgren-ionisation-front) | SWIFT SPH with CHIMES chemistry, 1 snapshot | ion fractions deposited on a grid, glass-like shells (one per ion) | 90 MB |
| [Planet Impact](#planet-impact) | SWIFT planetary SPH, 300 snapshots | material states from ANEOS tables, gas volume + surface mesh + debris fragments, a custom plugin | 3.6 GB |

Every example runs the same two steps:

```bash
cd Example/<name>
astrocanvas run pipeline.json                                              # 1. backend -> Output/
blender -b --factory-startup --python ../../blender_scene.py -a -- blender.json   # 2. render
```

or `bash run.sh` (`sbatch run.sh` on a cluster), which renders each frame as soon as the backend has
written it. Its settings are environment variables listed at the top of each `run.sh`
(`FRAME_START`, `FRAME_END`, `SKIP_BACKEND=1`, `BLENDER_SET="key=value ..."`, ...).

## Star Formation

`Example/Star_Formation/`: a collapsing, magnetised cloud from Athena++ with nested AMR levels.

**`pipeline.json`** loads `density`, `magnetic_field_x/y/z` and `velocity_x/y/z` as one seamless grid per
AMR level, traces the magnetic field lines on those level grids in three sets (Cloud around the origin,
Core and Disk around the densest cell) tracked from snapshot to snapshot with the gas velocity, and writes
only `density` (as log10) to the per-level VDBs alongside the field lines:

```json
{
  "snapshot": {"name": "Star_Formation", "input": {"dir": "Data", "pattern": "*.athdf"}},
  "loading":  {"type": "volume", "layout": "levels",
               "fields": ["density", "magnetic_field_x", "magnetic_field_y", "magnetic_field_z",
                          "velocity_x", "velocity_y", "velocity_z"]},
  "calculation": [{"op": "field_lines",
                   "magnetic_field": ["magnetic_field_x", "magnetic_field_y", "magnetic_field_z"],
                   "velocity": ["velocity_x", "velocity_y", "velocity_z"],
                   "density": "density", "track": true, "sets": [
      {"name": "Cloud", "radius": 0.25,  "centre": "origin", "seeds": 35, "dense_seeds": 0.3},
      {"name": "Core",  "radius": 0.03,  "centre": "core",   "seeds": 35, "dense_seeds": 0.3},
      {"name": "Disk",  "radius": 0.006, "centre": "core",   "seeds": 30, "dense_seeds": 0.5}]}],
  "export":   {"space": {"scale": 100}, "output": {"dir": "Output", "formats": ["blender", "html"]},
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
hand-tuned log-density bands (0.09 dex wide, turbo colours), blended across AMR levels; leave out
`levels` for the automatic ones. Set `objects.field_lines.enabled` to `true` to add the magnetic field
lines from `Output/B_lines/` as glowing tubes (`field_lines.sets` only sets their tube radius and colour range).

**`view.json`** sets the same bands and camera views for the browser, plus the field-line sets and
whether they show at start.

The shipped data is every 5th snapshot, so frame *N* is snapshot 5*N*.

## Strömgren ionisation front

`Example/Stromgren_Ionization_Front/`: an ionisation front expanding into gas, with nitrogen ions from
CHIMES chemistry.

**`pipeline.json`** loads the SPH particles with the `species_fraction` derived field (example plugin `backend/plugin/swift_chimes_species.py`) (`NI_fraction`,
`NII_fraction`, ...), deposits them on a 256³ grid, finds the ridges of NII and NIII, and writes four
thin **bands**, one shell per ion, in a box centred and scaled to [-0.5, 0.5]:

```json
{
  "loading": {"type": "particles", "ptype": "PartType0",
              "derived": [{"type": "species_fraction", "element": "N"}]},
  "calculation": [
    {"op": "deposit", "grid": "ions", "field": ["NI_fraction", "NII_fraction"], "res": 256},
    {"op": "ridges", "grid": "ions", "field": ["NII_fraction"]},
    {"op": "bands", "grid": "ions",
     "bands": [{"field": "NI_fraction",  "mode": "contour", "level": 0.5, "width": 0.02},
               {"field": "NII_fraction", "mode": "ridge",   "level": 0.9, "width": 0.04}]}
  ],
  "export": {"space": {"center": true, "fit": 1},
             "objects": [{"type": "volume", "grid": "ions", "half_float": true}]}
}
```

**`blender.json`** has one `glass_bands` object: each ion shell is rendered on its own and the shells
are composited with the colours, gains and `tone` you set. `"render": "none"` (the default in the
`.blend`) shows a live look in the viewport; `"composite"` renders the final images to `Render/`.
After changing only colours, `--set objects.shells.reuse_layers=true` redoes the composite in seconds.

`Output/` ships precomputed, so you can render without running the backend.

## Planet Impact

`Example/Planet_Impact/`: a giant impact between planets, 0 to 5.8 hours.

**`pipeline.json`** shows how far plugins go. It loads SWIFT particles, runs the built-in
`phase_fields` op (example plugin `backend/plugin/aneos_phase.py`: temperature, phase, melt and vapour fractions from ANEOS tables, downloaded into
`Data/EoS/` on the first run). Its own plugin file `planet_impact.py` only calculates:

- a step run once (`"once": true`), `impact_center`, that fixes one box on the target body at the first snapshot;
- steps that return arrays: `impact_fields` (condensed and vapour mass, temperature, spray and debris
  fields per particle), `gas_temperature` and `debris` (condensed particles outside the surface).

The built-in `deposit` step puts those fields on two grids, and three export objects write each frame,
each to its own file: a gas VDB (`volume`: vapour, spray, temperature), a surface mesh of the condensed
material (`surface`) and the debris particles (`particles`).

**`blender.json`** puts the gas in a `glow_gas` volume, the surface on a `glow_surface` mesh (rough
dark crust, glossy glowing melt) and the debris as fragments, all coloured by one `amber` temperature
palette.

The plugin is explained line by line in [Plugins](Pipeline/Plugins.md#a-full-example-planet-impact).

## Notebooks

Each example's notebook (`Star_Formation.ipynb`, `Stromgren_Ionization_Front.ipynb`,
`Planet_Impact.ipynb`) runs the same steps cell by cell, shows intermediate results, and opens the web
viewer in its last cell.

## Rebuilding the `.blend` files

Each `.blend` holds no data, only a copy of `blender_scene.py` in its Scripting tab. After editing
`blender_scene.py`, run `python Example/build_example_blends.py` (needs `pip install bpy==4.2.0`) so the
copies match. `--check` only reports differences.
