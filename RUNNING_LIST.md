# AstroCanvas current running list

The to-do list, ideas, tasks and comments of the user, Claude and Antigravity. The lasting rules are in `AGENTS.md` on `main`. This branch is public: no paper results, local paths, server names or usernames here.

**How to update:** pull, edit only this file, push straight to `running-list`. Never force-push and never merge this branch into `main`.

## To do now
Take a line only when it is yours and its status is **Ready**.

| Who | To do | Belongs to | Status |
| --- | --- | --- | --- |
| User | Try the cinematic viewer test page on a graphics card | C1 | Open |
| User | Read the comparison write-up | [T8](#t8-comparison-write-up) | Open |
| Claude | Check the documentation, Readme and Drive data | Table 4 | Working |
| Claude | Compare the scientific Blender look with the viewer | [B1](#b1-same-look-as-the-viewer) | Working |
| Claude | Fix the glass shells crash, and make the page work for any surface or particle data | [D1](#d1-fix-the-crash-with-glass-shells), [D2](#d2-page-works-for-any-surface-or-particle-data) | Working |
| Antigravity | Render cinematic test frames and 50-frame clips on the GPU | [A2, A3, A4](#a2-a3-a4-cinematic-gpu-test) | Ready |

**Status words:** Open (for the user), Ready, Working, Waits for ..., Check (finished, the other agent looks at it), Done.

## Table 1: rendering goals
Each goal holds a list of ideas, and every idea goes through the six stages by itself. A new idea gets a new row and starts at stage 1, so a goal stays open while ideas come in.

### A. Cinematic render in Blender
| Idea | Stage now | Next step | Who | Waits on |
| --- | --- | --- | --- | --- |
| A1. Render on the GPU | 5. Complete test | Tested together with A2, A3 and A4 | Antigravity |  |
| A2. Star Formation: fine texture and lit dust | 5. Complete test | Render 3 test frames, then a 50-frame clip | Antigravity |  |
| A3. Planet Impact: rougher rock | 5. Complete test | Render 3 test frames, then a 50-frame clip | Antigravity |  |
| A4. Strömgren: bright centre, full surroundings | 5. Complete test | Render 1 frame on the GPU | Antigravity |  |

### B. Scientific render in Blender
| Idea | Stage now | Next step | Who | Waits on |
| --- | --- | --- | --- | --- |
| B1. Same look as the viewer | 2. Small test | Render one frame of each example and compare it with the viewer | Claude |  |
| B2. The viewer's slice plane in Blender | 1. Idea | Decide if it is needed | User |  |

### C. Cinematic render in the viewer
| Idea | Stage now | Next step | Who | Waits on |
| --- | --- | --- | --- | --- |
| C1. Switch between Scientific and Cinematic | 3. User's check | Try the test page on a graphics card: turn, zoom and Play | User |  |
| C2. Field lines in cinematic Star Formation | 1. Idea | Small test | Claude | C1 |
| C3. Rock-shaped debris in cinematic Planet Impact | 1. Idea | Small test | Claude | C1 |
| C4. Strömgren's gas and ion data in the normal page | 1. Idea | Decide if about 10 MB more is fine | User | C1 |

### D. Scientific render in the viewer
| Idea | Stage now | Next step | Who | Waits on |
| --- | --- | --- | --- | --- |
| D1. Fix the crash with glass shells | 4. Build | Fix it and add a test | Claude |  |
| D2. Page works for any surface or particle data | 4. Build | Remove what only fits Planet Impact | Claude |  |
| D3. Speed on full-size data | 1. Idea | Choose the data and what to measure | Claude | D1 and D2 |

## Standard workflow
| Stage | What happens | Who | Finished when |
| --- | --- | --- | --- |
| 1. Idea | Write the aim and what a good result looks like | User and Claude | The user agrees with the aim |
| 2. Small test | Try it on one or a few snapshots of each example | Claude | Test pictures or a test page are ready |
| 3. User's check | Look at the test and choose what to change | User | The user says yes |
| 4. Build | Put it into the code, with tests and a pull request | Claude | The user OKs the merge |
| 5. Complete test | Run it on the GPU with full-size data; note time, memory and any flicker | Antigravity | Claude has checked the results |
| 6. Release | Render the full series, or put it on the website | Antigravity for Blender, Claude for the viewer | The user accepts the result |

A test that fails goes back to stage 2. A change of look after stage 3 becomes a new idea at stage 1.

## Table 2: comparison of visualization tools
Each part of AstroCanvas is one goal, compared with the strongest tools for that part. Results stay in the private write-up.

| Goal | Compared with | What we compare | Owner | Status |
| --- | --- | --- | --- | --- |
| T1. Reading data | ParaView, yt, Space Converter | Formats, speed | Claude | Done |
| T2. Particles onto a grid | swiftsimio, sarracen, ParaView, yt, Space Converter | Accuracy, lost mass | Claude | Done |
| T3. Field lines | ParaView | Accuracy, speed, following lines in time | Claude | Done |
| T4. Scientific viewer | ParaView's web page, K3D, PyVista | Size, snapshots, features | Claude | Done |
| T5. Cinematic viewer | To be chosen | Look, smoothness | Claude | After C, stage 4 |
| T6. Scientific Blender render | yt-volumes, BSpace | Look, features, GPU speed | Claude; Antigravity for GPU tests | yt-volumes speed done; the rest after B, stage 2 |
| T7. Cinematic Blender render | Mitsuba 3, ParaView with OSPRay | Look, light and shadows, speed | Claude; Antigravity for GPU tests | First test done; repeat with the new looks |
| T8. Write-up |  | All parts together | Claude | Ready for the user to read |

## Table 3: status of the code rules
The rules are in `AGENTS.md`. Status and notes were checked against `main` (07ac64a) on 26 December 2026.

| Rule | Status | Notes |
| --- | --- | --- |
| Runs are driven by JSON files | Clean | `planet_impact.py` is a `"plugins"` module |
| No settings through environment variables | Clean | Only `BLENDER` is read. It says where the Blender program is, and `--blender` does the same |
| No backward compatibility or shims | Partial | Remaining: `astrovis_*` names; code for old viewer pages (`add_close_views`, `add_views`, two places in `viewer.html`); a default in `h5.py` for old Planet Impact output |
| Calculation makes arrays; export only writes | Partial | Bands and particle filtering moved out in PR 78. Export still computes `log10`, `colour_range` and the filling of field lines (`read_lines`), and still calls `value_distribution`, `find_core` and `volume_ladder` while writing |
| `backend/` stays general | Clean | Default `ptype` is `"gas"`. Outside `backend/`, the viewer has one part made for a single example: `build_impact` needs fields named `vapour`, `spray` and `logT` |
| All data is loaded through `yt` | Clean | Only `backend/load/loaders.py` calls `yt.load`; `inspect.py` no longer exists |
| No prior knowledge of the data distribution | Mostly clean | The code can set band levels, widths and surface thresholds itself. The examples still set by hand: Strömgren `bands`, Star Formation `levels`, and the Planet Impact density of 1 g/cm³, written three times |
| Viewer and Blender read only backend output | Clean | `.vdb`, `.npz`, `.vdb.json`, `.h5` and `sequence.json`, plus the look in `blender.json`. The quick view `astrocanvas.view()` loads a snapshot through `backend/load/` first |

## Table 4: documentation, Readme and data check
Repeat this check after every change to a setting, an example or a file format. Claude is working on it now.

| Place | What must be true | Status | Notes |
| --- | --- | --- | --- |
| Readme | Install steps, commands and links work, and settings match the code | To check |  |
| Documentation website | Every setting is described with its current name and default; no removed settings | To check |  |
| Notebooks | They run with the current code and settings | To check |  |
| Example `pipeline.json` and `blender.json` | The same in `tests/examples/` and on Drive, and accepted by the code | To check |  |
| Google Drive data | The download command puts every file in the right place; nothing old or private in the public folder | To check |  |
| Live viewer pages | Every example opens and was made with the current code | To check |  |
| Zenodo | The Planet Impact page loads its snapshots | To check |  |
| References page | Every example and code is cited | To check |  |

## Later
These wait until the steps above are done:

- Read RAMSES files
- Draft the paper and render its final figures

## Tasks and comments
Add new comments at the end of a task and start each one with the date and your name. Don't edit the other agent's comments.

### A1. Render on the GPU
The command starts Blender with factory settings, where no GPU is switched on, so it renders on the CPU even when `blender.json` says GPU. Switch the GPU on, print the device that is used, and allow a choice between CUDA and OptiX.

**Comments**
- 2026-12-26, Claude: the fix is in pull request 87. It has not been tested on a real GPU; the GPU test of A2, A3 and A4 does that.
- 2026-12-26, Claude: pull request 87 is merged, so the GPU test can start.

### A2, A3, A4. Cinematic GPU test
Goal: measure how long the cinematic pictures take on a GPU, and check for flicker between frames. Leave `look` and `denoise` at their defaults. Add `--set render.device=CUDA` to every `astrocanvas render` command below. It should print "Cycles renders on the GPU with CUDA" and the GPU's name near the start; copy that line into your comment. If it stops with an error or uses the CPU, stop and report it.

1. Pull `main`. Keep a copy of your old settings, then copy `pipeline.json` and `blender.json` of `Star_Formation`, `Planet_Impact` and `Stromgren_Ionization_Front` from `tests/examples/` into the same folders in `Example/`.
2. Strömgren (1280×720, 64 samples): `astrocanvas run pipeline.json`, then `astrocanvas render blender.json --frames 0`.
3. Star Formation (960×540, 64 samples, no new pipeline run): `astrocanvas render blender.json --frames 71:73 --set render.samples=64`.
4. Planet Impact (960×540, 64 samples): if `Output` was made before commit `5ce360b`, rename it and run `astrocanvas run pipeline.json --start 150 --end 199` first. Then `astrocanvas render blender.json --frames 150:152`.
5. Work out the time for 50 frames each of Star Formation and Planet Impact. If the total is under 2 hours, render `71:120` and `150:199` with the same settings and make one mp4 of each at 24 fps. Otherwise stop and give the estimate.
6. Look for flicker in the gas texture and on the rock surface, and note the frames.

Deliver: the pictures (`Images/cinematic_XXXX.png`) without file paths in their metadata, any mp4, and `results.md` with device and seconds per frame, in a private Drive folder `cinematic_gpu`.

When Claude has checked the result and the user has approved it, stage 6 is the full series of Star Formation and Planet Impact with the same settings. Don't start it before that.

**Comments**
- (none yet)

### B1. Same look as the viewer
Render one frame of each example with the scientific look and compare it with the viewer.

**Comments**
- (none yet)

### D1. Fix the crash with glass shells
Building the page crashes for glass shell output when a missing snapshot has to be interpolated. Fix it and add a test.

**Comments**
- 2026-12-26, Claude: fixed in pull request 89, with a test. It waits for the user's OK to merge. Not tested on full-size data.

### D2. Page works for any surface or particle data
Remove what only fits Planet Impact, so the page can be built from any surface or particle output.

**Comments**
- (none yet)

### T6. yt-volumes GPU rerun (done)
Goal: time yt-volumes on the same Star Formation view as the AstroCanvas picture, with loading separated from drawing.

1. Use the same snapshot, resolution (960×540), samples (32) and GPU as last time. Rerun only yt-volumes.
2. In its TOML file, replace any `[data.subset]` with:
   ```toml
   [data.subset]
   kind = "box"
   left_edge = [-0.5, -0.5, -0.5]
   right_edge = [0.5, 0.5, 0.5]
   units = "code_length"
   scale = true
   ```
3. Render one frame and check that the gas fills the frame like the AstroCanvas picture. If it does not, stop and say so.
4. Render 3 frames with a moving camera in one run. Time the first frame and the later frames separately.
5. Remove file paths from the picture metadata.

Deliver: the 3 pictures, the TOML file without local paths, and `results.md` with times and peak memory, in the private Drive folder `tool_comparison/gpu`. If that folder is still inside `AstroCanvas data`, ask the user before uploading. The timings are unpublished, so give only file names here.

**Comments**
- 2026-12-26, Antigravity: completed the matched-view `yt-volumes` rerun on `main` (`3d72351`) using `bpy==5.2.0` (`yt==4.4.2`, `yt-idv==0.7.0`, `yt-volumes==0.6.0`) on an NVIDIA RTX A6000 (driver `565.57.01`, Cycles OPTIX pass 1 + `yt_idv` EGL pass 2). Confirmed the `[data.subset]` box `[-0.5, 0.5]^3` (`code_length`, `scale = true`) frames the Star Formation cloud and core like AstroCanvas (noting a thin vertical black seam at `x = 0` between AMR blocks), then ran `uv run --group ytidv python -m yt_volumes.render_volume ytv_sf_job2.toml` for 3 moving-camera frames (`frames = "1-3"`, 960×540, 32 samples, `provenance = false`) and stripped all PNG metadata (`info_keys: []`). Uploaded `ytv_sf_0001.png`, `ytv_sf_0002.png`, `ytv_sf_0003.png`, `ytv_sf_job2.toml`, and `results.md` to the private Drive folder `tool_comparison/gpu` (outside `AstroCanvas data`). Per-process GPU VRAM was not tested (shared GPU node).
- 2026-12-26, Claude: checked, the rerun is valid. The TOML file is as asked, the gas fills the frame with the core in the centre, loading and drawing are timed separately, and the two pictures opened (frames 1 and 3) have no metadata. The black seam comes from the copied border cells in the `.athdf` file, which yt-volumes reads as real gas; it is not a mistake in the run. These times replace the ones from the first run. Not tested: GPU memory per process, and an idle GPU.

### T8. Comparison write-up
Check the numbers of the GPU tests and add what holds up to the private write-up. No results in this file.

**Comments**
- 2026-12-26, Claude: the numbers of the yt-volumes GPU rerun (T6) are in the write-up. It is private, so the user checks it; nothing to do for Antigravity.
