# Interactive viewers

The example data as WebGL pages you can fly through in the browser, no Blender needed. Drag to orbit,
right-drag to pan, scroll to zoom, W A S D Q E to fly; the side panel has view presets and sliders for the look.
They load several MB of data, so give them a few seconds (the Star Formation animation downloads all 29
snapshots, about 78 MB, in the background and shows its progress next to the time slider).

| Viewer | What it shows |
|---|---|
| [Star Formation, animated](viewer/star-formation/index.html) | all shipped snapshots: play (Space), scrub, blend between snapshots; the **Moving camera** (on by default) frames the cloud, flies in as the core collapses and follows it; the Inner view follows the core too. **Magnetic field lines** (coloured by log \|B\|) can be shown or hidden with the *Magnetic field lines* box under the views or `B`; open it [with lines](viewer/star-formation/index.html?bfield=1) or [without](viewer/star-formation/index.html?bfield=0) |
| [Strömgren ionisation front](viewer/stromgren/index.html) | nitrogen ion shells with the `blender.json` glass-band colours; click a shell to hide it |
| [Planet Impact](viewer/planet-impact/index.html) | condensed-material surface, vapour/spray volume and debris, coloured by temperature, 31 snapshots (0 to 5.8 h) with a time slider and Play |

The look matches the Blender scripts (same bands, colours and composite), but the lighting is simpler than
Cycles: no shadows or reflections. Use the viewers to explore and tune, and Blender for final frames.
How to rebuild them from data: see the "Interactive viewer" section of the README and `Viewer/make_viewer.py`.

All four are the **same generic page** (`Viewer/viewer.html`) pointed at different data folders. Each folder holds
`data.json` (what the data is), `blender.json` (the look, the same file Blender reads; every key optional) and `data/`. Edit
`blender.json` and reload to change the look; a folder without it gets automatic defaults. **Export blender.json** on
the page saves the view and settings on screen for Blender: see [the web page](Viewer/html_settings.md).

## Automatic camera

When `blender.json` sets no camera distances, **Moving camera** follows the automatic camera: for every snapshot the
pipeline chose a centre and a distance that show the most structure, and one smooth path through the run
([how it works](Blender/Animation_setup.md#automatic-camera)). The view buttons are then **Full** (whole box), **Close** (the
closest point of the path) and, when these are far apart, **Mid**. `"camera": {"zoom": 2}` stands twice as far away.
Setting `views`, `far`, `near`, `keyframes`, `form_value`, `zoom_snapshots` or `smooth_snapshots` replaces it with your
own camera, as in the Star Formation example below. Glass-shell and Planet Impact pages keep their own cameras.

## Hand-set moving camera (Star Formation)

With **Moving camera** on (the default; button or `C`), the camera position follows the time slider: the whole cloud
while nothing has collapsed, then, once the core has formed (snapshot ~30), a slow fly-in onto the collapsing core,
which it then follows. Orbiting keeps it on, so you can choose the angle; zooming, panning, flying or a view preset
hands the camera to you, and **Moving camera** glides back onto the path.

The path is the one the Blender example renders with `VIEW=track`: the pipeline computes it once per run and writes
it into `Output/sequence.json` (`camera_track`), with settings chosen from the data (the fly-in starts when the peak
density has made a quarter of its rise, and lasts a third of the snapshots left). `form_value`, `zoom_snapshots`
and `smooth_snapshots` in `blender.json` `camera` override them (rebuild with `make_viewer.py`).

## Interactive Slice & 3D Probe

Volume viewers include a **Slice & Probe** section in the side panel. Enable **Slice plane** to cut an orthogonal
`X`, `Y`, or `Z` plane through the finest available AMR level (or uniform grid) using the active colour map, with
controls for slice position, opacity, and **Slice only** (to hide the 3D volume). Moving the cursor or clicking over
the active slice displays a live readout of the 3D world coordinates `(x, y, z)`, AMR level, and physical field value
(showing both `log10` and `10^v` when the field is stored in log space, plus its physical units from the sidecar).
