# `view.json`: the web viewer

The interactive viewer is one generic WebGL page (`Viewer/viewer.html`) that reads a data folder.
`view.json` in that folder says how the data looks: title and texts, colour bands or shell colours,
tone, and camera views.

```json
{
  "title": "Star formation",
  "camera": {"fov": 35, "direction": [1, 0.75, 0.6], "views": {"full": 165, "mid": 22, "inner": 2.6}},
  "bands": {"centers": [-1.0, 0.4, 2.0, 4.2, 6.2], "cmap_range": [-1.3, 7.3], "width": 0.09}
}
```

Every key is optional: a missing key gets an automatic default from the data. Edit it and reload the
page. `view.json` sits next to the viewer's `index.html` and `data.json` (the data description, which you
rebuild rather than edit).

**All viewers**

| Key | Default | Choices |
|---|---|---|
| `title`, `subtitle`, `note`, `description` | from the data | texts shown on the page |
| `theme` | `"night"` (`"ember"` for impacts) | page colours |
| `camera.fov` | `35` (glass `30`, impact `25`) | field of view in degrees |
| `camera.direction` | `[1, 0.75, 0.6]` | the direction the camera looks from |
| `camera.views` | e.g. `{"full", "mid", "inner"}` | named camera distances, one button each |

**Volume with density bands** (Star Formation)

| Key | Default | Choices |
|---|---|---|
| `bands.centers` | 10 evenly spaced in the data range | log10 value of each glowing shell |
| `bands.count` | `10` | number of bands when `centers` is not given |
| `bands.cmap_range` | centres ± 0.3 | value range of the colour map |
| `bands.width` | `0.09` | thickness of each band (in log10) |
| `bands.base`, `bands.slope` | `0.003`, `0.55` | brightness per band: `base x 10^(slope x center)` |
| `camera.follow_views` | `["inner"]` when cores are stored | views that follow the collapsing core |
| `camera.auto.form_value`, `camera.auto.zoom_snapshots` | `3.3`, `40` | when the auto camera starts flying in, and how long it takes (rebuild with `make_viewer.py camera`) |
| `lines` | from the data | per field-line set: `name`, `bmin`, `bmax` (colour range), `radius` |
| `lines_visible` | `true` | show the magnetic field lines at start (`?bfield=0` or `1` in the URL overrides it) |

**Glass shells** (Strömgren)

| Key | Default | Choices |
|---|---|---|
| `shells` | colours from a turbo map | per shell (matched by `field`): `label`, `color` (RGB 0-1), `gain`, `fade_faces` |
| `tone` | `percentile 99.95, soft 0.45, saturation 1.1, exposure 1.3, gamma 1.07, face_keep 0.57, edge_lo 0.25, edge_hi 0.6` | how the shells are combined into the image |
| `fade` | `[0.42, 0.5]` | soft edge of the box, as a fraction of its size |

**Impact** (Planet Impact)

| Key | Default | Choices |
|---|---|---|
| `impact.t_range` | data range | temperature range of the colours |
| `impact.point_radius` | `0.04` | debris point size |
| `camera.elevation`, `camera.azimuth`, `camera.distance`, `camera.target` | `55`, `-90`, first view, `[0, 0, 0]` | starting camera |
| `camera.zoom_limits` | from the box size | closest and farthest zoom |

## URL parameters

| Parameter | Does |
|---|---|
| `?data=<folder>/` | open another data folder with the same page (e.g. `Viewer/viewer.html?data=../Example/Star_Formation/Viewer/`) |
| `?bfield=0` / `?bfield=1` | hide or show the magnetic field lines at start (overrides `lines_visible`) |

## Controls

Drag to orbit, right-drag to pan, scroll to zoom, W A S D Q E to fly. Space plays an animation,
`C` toggles the auto camera, `B` the field lines. The side panel has the view presets and sliders for
the look; the sliders change the page only, so copy values you like into `view.json`.

## Opening a viewer folder

```bash
cd Example/Star_Formation/Viewer && python -m http.server 8000   # any static web server
```

- On any static host (GitHub Pages) or in Jupyter: `IFrame("Viewer/index.html", "100%", 650)`.
- Double-clicking `index.html` works too: browsers don't let a page opened from disk read the files
  next to it, so the page asks you to pick the folder and reads it locally (nothing is uploaded).

How the folder is built, and what `data.json` holds: [Viewer internals](Internals.md).
