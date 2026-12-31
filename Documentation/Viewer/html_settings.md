# The web page: look and export

The interactive viewer is one generic WebGL page (`astrocanvas/viewer/viewer.html`) that reads a data folder. Its look comes
from `blender.json`, the file Blender reads too, so there is one place for bands and colours. Use the page to
look at your data and set the look, then export a `blender.json` from it.

```json
{
  "objects": {"density": {"type": "volume", "material": {"type": "amr_level_bands", "levels": [-1, 0.4, 2, 4.2]}}},
  "html": {
    "title": "Star formation",
    "camera": {"fov": 35, "views": {"full": 165, "mid": 22, "inner": 2.6}}
  }
}
```

Every key is optional: a missing key gets an automatic default from the data. `blender.json` next to
`pipeline.json` is copied next to the page's `index.html` when the page is built; edit the copy and reload to try
something. (`data.json` there describes the data: rebuild it rather than edit it.)

**What the page takes from the Blender settings**

| Page | From `blender.json` |
|---|---|
| density bands | the `material` of the first `volume` object: `levels`, `count`, `width`, `cmap`, `cmap_range`, `cmap_start`, `amplitude {base, slope}`; a missing key is automatic from the data |
| surfaces and particles | the `mesh_sequence` object that shows them: `enabled`, and in its `material` (for particles, `fragments.material`) `attribute`, `log10` and `palette`. Without one: the first field in alphabetical order that has one number per point and is not the same everywhere, in log10 when positive and spanning more than a factor of 10, from its 1st to its 99th percentile over all snapshots |
| glass shells | the `glass_bands` object: `layers` (`color`, `gain`, `fade_faces`, `mode`, `level`, `width`, `enabled`), `tone`, `fade` |
| moving camera | `camera`: `views`, `direction`, `fov`, `far`, `near`, `keyframes`, and `form_value`, `zoom_snapshots`, `smooth_snapshots` (these three need a rebuild). With none of `views`, `far`, `near`, `keyframes` or these three: the automatic camera, with `zoom` (times its distance) and `track` (`"auto"` / `"core"`) |

**The `html` block** (only for the page; Blender ignores it; where both say something, `html` wins)

| Key | Default | Choices |
|---|---|---|
| `title`, `subtitle`, `note`, `description` | title from the data | texts shown on the page |
| `theme` | `"night"` (`"ember"` for impacts) | page colours |
| `camera.fov` | `35` (glass `30`, impact `25`) | vertical field of view in degrees |
| `camera.direction` | `[1, 0.75, 0.6]` | the direction the camera looks from |
| `camera.views` | automatic camera: `{"full", "mid", "inner"}` found from the data, else `{"full", "mid", "inner"}` | named camera distances, one button each. Without them, the buttons fit the gas ([how](../Viewers.md#automatic-camera)) |
| `camera.follow_views` | automatic camera: all but `full`, else `["inner"]` when cores are stored | views that follow the moving target |
| `camera.view` | none: the automatic camera moves | the named view the page opens on, such as `"full"`; `camera.start` wins |
| `camera.start` | none | the view the page opens on: `frame` (Blender frame), `target`, `distance`, `direction`. Written by the export |
| `camera.elevation`, `azimuth`, `distance`, `target`, `zoom_limits` | `55`, `-90`, first view, `[0, 0, 0]`, from the box size | Planet Impact: starting camera, closest and farthest zoom |
| `lines_visible` | the `field_lines` object's `enabled` | show the magnetic field lines at start (`?bfield=0` or `1` in the URL overrides it) |
| `impact.point_radius` | `0.04` | debris point size |
| `impact.t_range` | the surface palette's `range` | log10 T range of the colours |
| `impact.vapour_density`, `impact.vapour_emission` | the `glow_gas` material's vapour density, and that x its `glow` | vapour opacity and glow: a number, or `[[hours, value], ...]` over time, linear in between |
| `impact.spray_density` | the `glow_gas` material's spray density | how much denser spray looks than vapour |
| `sliders` | none | page-only sliders (quality, fade radius, edge highlight, line width, particle size, ...). Written by the export |
| `bands`, `shells`, `tone`, `fade`, `lines` | the Blender objects | make the page differ from Blender: the keys of the volume material, a list of `{field, color, gain, ...}`, the glass `tone` and `fade`, and a list of `{id, radius, bmin, bmax}` |

For Planet Impact, the palette, surface glow and roughness, debris glow, gas densities and `SUN` lights come from the
Blender part of the same `blender.json`, so a change there changes both. `html.impact` is only for making the page differ.

The Scientific mode always draws with the Standard colour tone (plain sRGB), whatever `render.view_transform` says; that key is
Blender's. The plain settings of the examples use Standard too, so `--set look=null` renders what the page shows. An exported `blender.json` is always Scientific and Standard.

## Scientific and Cinematic

When `blender.json` names a `look` whose material the page can draw — `lit_dust` on a log-scaled volume (Star Formation),
or `glow_gas` with a surface (Planet Impact) — the side panel shows a **Mode** switch between **Scientific** and
**Cinematic**. The page always opens in **Scientific**.

- **Only presets by name:** a look that `"extends"` one of Blender's built-in presets in `astrocanvas/blender/presets/`
  works on the page; `astrocanvas/viewer/page.py` embeds those presets into `index.html` when the page is built. A look
  that points to a local file path is ignored by the page (no switch is shown).
- **What is invented in Cinematic:** Cinematic mode is for beauty, not for reading values. It adds procedural 3D noise
  for dust wisps or rock relief, a background starfield, AgX tone mapping with bloom (and star streaks where configured),
  and hard sunlight or an internal star light.
- **Between snapshots:** a `lit_dust` look with `frames.in_between` (Star Formation: 2) also shows that many blended
  steps between two snapshots while playing, the same steps as Blender's video. It needs **Blend between snapshots** on.
- **Debris in Cinematic:** each particle is drawn as a small irregular shard, lit by the look's two suns and glowing
  where hot. The shapes and the spread of sizes are invented.
- **Field lines in Cinematic:** off at first. **Field lines: brightness** in the side panel draws the same lines as in
  Scientific, hidden where gas in front of them is thick. Blender's cinematic look has them off.
- **Export is scientific:** **Export blender.json** always writes the scientific view (Standard tone, no `look` active),
  even if exported while viewing Cinematic mode.

## Export to Blender

**Export blender.json** (under **Render** on the page) saves a complete `blender.json` for what you see: the
camera and snapshot, bands or shells with brightness, hidden ones left out, and everything else kept from the
file the page loaded. Put it next to `pipeline.json`: Blender renders that view, and the page opens on it after
the next build. With several snapshots, **Export blender.json (animation)** writes the moving camera over all
snapshots instead (not on Planet Impact pages). **Copy JSON** puts the same file on the clipboard.

Three things have no Blender version, and the page says so when you export: edge highlight, the slice plane, and
a moment between two snapshots (the nearest snapshot is used). Lighting stays simpler on the page than in
Cycles, so Planet Impact is close rather than identical.

## URL parameters

| Parameter | Does |
|---|---|
| `?data=<folder>/` | open another data folder with the same page (e.g. `astrocanvas/viewer/viewer.html?data=../Example/Star_Formation/Viewer/`) |
| `?bfield=0` / `?bfield=1` | hide or show the magnetic field lines at start (overrides `html.lines_visible`) |

## Controls

| Input | Does |
|---|---|
| drag; right-drag or Shift-drag; scroll or pinch | orbit; pan; zoom |
| W A S D Q E | fly |
| Space | play or stop the animation |
| `C` | **Moving camera** on or off |
| `F` | go to the moving target, press again for the closest view |
| `B` | show or hide the magnetic field lines |
| Left and right arrow | previous and next snapshot (Planet Impact) |

The side panel has the view buttons, **Turntable**, the bands or shells, sliders for the look, **Slice & Probe**
([how it works](../Viewers.md#interactive-slice-3d-probe)) and **Save PNG (2×)**. They change the page only, until you
save them with **Export blender.json**.

**Camera keyframes** (under the view buttons, on pages with several snapshots) is a table of your own camera path: *Add preset* adds a view
button at the current snapshot, *Insert current view* adds what you see now, *Reset to auto track* goes back. With two
or more rows, **Moving camera** follows the table, and the animation export writes it as
[`camera.keyframes`](../Blender/blender_json.md#camera-keyframes).

## Opening a viewer folder

```bash
cd Example/Star_Formation/Viewer && python -m http.server 8000   # any static web server
```

- On any static host (GitHub Pages) or in Jupyter: `IFrame("Viewer/index.html", "100%", 650)`.
- Double-clicking `index.html` works too: browsers don't let a page opened from disk read the files
  next to it, so the page asks you to pick the folder and reads it locally (nothing is uploaded).

How the folder is built, and what `data.json` holds: [Viewer internals](Internals.md).

## A quick page in Jupyter: `astrocanvas.view`

One line shows any snapshot `yt` can load, a good first look before you write any calculation, with no `pipeline.json`, `openvdb` or Blender:

```python
import yt, astrocanvas

ds = yt.load("Example/Sedov_Blast/Data/sedov_hdf5_chk_0003")
astrocanvas.view(ds)                             # in a notebook cell
astrocanvas.view(ds, out="preview.html")         # or one self-contained file
astrocanvas.view("Example/Sedov_Blast/Data/sedov_hdf5_chk_0003")   # the path works too
```

| Option | Default | Meaning |
|---|---|---|
| `field` | `"density"` | the field to show |
| `vtype`, `ptype` | `"gas"` | yt field type (grids), particle type (SPH) |
| `layout` | `"auto"` | grids: `"levels"`, `"blocks"` or `"auto"`, as in `pipeline.json` |
| `res` | `128` | cells per side of the volumes on the page; for SPH data also of the grid the particles go on |
| `log` | automatic | show log10 of the field. Automatic: as `yt` plots the field, but linear when it has negative values (a velocity) or spans less than 1 power of ten (for a field `yt` does not know, also more than 12). In `pipeline.json` you say it yourself, [field by field](../Pipeline/pipeline_json.md#exportobjects-the-full-object-settings) |
| `center`, `size` | the whole box | only a cube of side `size` around `center`, in code units. Without `center`: the box centre (grids) or the centre of mass (SPH) |
| `height` | `600` | height in the notebook, in pixels |
| `out` | none | write this HTML file and return its path, instead of showing it |

It shows one snapshot, with automatic bands and the automatic camera. Units (density in g/cm³, for example) and
colours (the `arbre` colour map over the full range of values) are `yt`'s defaults for its own plots. For several snapshots, shells, surfaces or
field lines, write a [`pipeline.json`](../Pipeline/pipeline_json.md).
