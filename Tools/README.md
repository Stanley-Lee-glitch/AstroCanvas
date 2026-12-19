# Tools

## `get_example_data.py`: download the example data

Downloads the example snapshots, the precomputed Strömgren output and the web viewers from the
[AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing)
Google Drive folder into the right `Example/*/Data/` and `Output/` folders. Standard library only.

```bash
python Tools/get_example_data.py --list                 # examples, sizes, what you have
python Tools/get_example_data.py stromgren planet_impact
python Tools/get_example_data.py star_formation --only '*00140*'   # one snapshot
python Tools/get_example_data.py all --viewer-only      # only the web viewers
python Tools/get_example_data.py --pack-viewer stromgren  # maintainers: zip a rebuilt viewer for Drive
```

The viewers are stored in Drive as `<Example>_Viewer.zip`, split into parts under 7 MB
(the most the Google Drive connector uploads at once); the script joins the parts,
checks the sha256 and unzips into `Example/<Example>/Viewer/`.
After unzipping (and on every later run) the page `index.html` is replaced by this clone's
`Viewer/viewer.html`, and `Example/<Example>/view.json`, where the repository has one, replaces
the zip's `view.json`. A fix to the viewer page or to an example's look therefore reaches the
downloaded viewers and the docs site with a `git pull`; only new data needs a repacked zip.

The file list (Drive file id, target path and size of every file) is in
`example_data.json`. When files are added to or replaced in the Drive folder,
update that list: a replaced file gets a new id.

## `extract_snapshot.py`: shrink snapshots for sharing

Raw simulation snapshots carry many fields AstroCanvas never reads (potential,
face-centred B, curl B, resistivity, 157 CHIMES species, feedback
bookkeeping, ...), usually in float64 and uncompressed. This script writes a
reduced copy of each snapshot that keeps the original layout, so it still
opens with `yt.load(...)` and every AstroCanvas backend function, unchanged.

Needs only `numpy` and `h5py`. Formats are detected automatically:

| Format | Kept by default | Extra options |
|---|---|---|
| Athena++ `.athdf` | `rho`, `vel1-3`, `Bcc1-3` (whichever exist) | `--max-level N` drops blocks finer than level N |
| SWIFT `.hdf5` | gas: positions, velocities, masses, densities, smoothing lengths, IDs, temperatures, internal energies, `SpeciesFractions`, B field if present; other particle types: positions, velocities, masses, smoothing lengths, IDs | `--species H,He,O` zeroes the other elements' species columns (column numbers stay the same) |

Every file is also downcast to float32 (positions and Athena++ cell
coordinates stay float64; `--keep-float64` keeps everything) and gzip +
shuffle compressed.

### Usage

```bash
# See what a snapshot contains and how big each field is
python Tools/extract_snapshot.py path/to/snapshot_0120.athdf --info

# Reduce a whole run (directory, glob or list of files)
python Tools/extract_snapshot.py path/to/run/ -o run_small/

# Density only, AMR levels 0-4 only, every 2nd snapshot
python Tools/extract_snapshot.py "path/to/run/*.athdf" -o run_small/ \
    --fields rho --max-level 4 --stride 2

# SWIFT: keep only H, He and O ionisation states
python Tools/extract_snapshot.py path/to/swift_run/ -o swift_small/ --species H,He,O
```

Files that already exist in the output folder are skipped, so an interrupted
run can be restarted (`--overwrite` redoes them). Output files keep the input
file names.

### Size reduction measured (Dec 2026)

| Input | Settings | Before | After |
|---|---|---|---|
| Star_Formation frame 0120, 13 variables in float64 (rebuilt from the repo file) | defaults (7 variables) | 1748 MB | 361 MB (4.8x) |
| same | `--fields rho --max-level 4` | 1748 MB | 36 MB (49x) |
| Star_Formation frame 0120 as in the repo (density only) | defaults | 134 MB | 51 MB (2.6x) |
| SWIFT RT snapshot, 262k gas particles, 69 fields | defaults | 293 MB | 95 MB (3.1x) |
| same | `--species H,He,O` | 293 MB | 28 MB (10.3x) |
| same | `--species H` | 293 MB | 16 MB (18x) |

The 13-variable test file was built from the repo's density with added noise,
so real velocity and B-field data will likely compress a bit better.

### Accuracy

Values round to float32 (relative error about 6e-8). yt reads the reduced
files with the same fields and units; kept SWIFT species columns are
bit-identical. Spatial cropping is deliberately not offered for Athena++,
because removing root-level blocks leaves holes in the yt domain; use
`--max-level` instead.
