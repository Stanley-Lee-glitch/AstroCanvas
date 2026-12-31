# Interactive viewers

The example data as WebGL pages you can fly through in the browser, no Blender needed. Drag to orbit,
right-drag to pan, scroll to zoom, W A S D Q E to fly; the side panel has view presets and sliders for the look.
Most load in a few seconds. The Star Formation animation is the largest: it loads the snapshots you look at, and
downloads all 141 (about 420 MB) when you press Play, with the progress next to the time slider.

<!-- example viewers: filled in from Tools/example_data.json when the site is built -->

In animated viewers, Space plays and the slider scrubs. **Moving camera** (`C`) follows the structure through the run.
In Star Formation, the *Magnetic field lines* box or `B` shows and hides the field lines; open it
[with lines](viewer/star-formation/index.html?bfield=1) or [without](viewer/star-formation/index.html?bfield=0). In the
Strömgren viewer, click a shell to hide it. The examples made from public datasets come from the
[yt project's sample data](https://yt-project.org/data/); each one names the simulation code that made it,
and [References](References.md#example-data) says what to cite.

The look comes from the same settings as the Blender scripts (bands, colours, composite), but the lighting is simpler
than Cycles (no shadows or reflections) and the colour tone is Standard. In Blender, `--set look=null` draws the same settings; the examples' default is a cinematic look
(AgX, invented fine texture) that only Blender has.
Use the viewers to explore and tune, and Blender for final frames.

Density bands are drawn in the colours of their legend. Still, colours in the 3D view are a guide, not a measurement: glow, lighting and overlapping gas change brightness and mix
colours, and anything brighter than the screen allows is clipped. To read a value, turn on the slice plane (volume
viewers with density bands) and move the cursor over it.
To run one yourself, [download the example](Examples.md); to add one, see [Adding an example](Examples.md#adding-an-example).

They are all the **same generic page** (`astrocanvas/viewer/viewer.html`) pointed at different data folders. Each folder holds
`data.json` (what the data is), `blender.json` (the look, the same file Blender reads; every key optional) and `data/`. Edit
`blender.json` and reload to change the look; a folder without it gets automatic defaults. **Export blender.json** on
the page saves the view and settings on screen for Blender: see [the web page](Viewer/html_settings.md).

## Automatic camera

When `blender.json` sets no camera distances, **Moving camera** follows the automatic camera: for every snapshot the
pipeline chose a centre and a distance that show the most structure, and one smooth path through the run
([how it works](Blender/Animation_setup.md#automatic-camera)). The view buttons are then **Full**, **Mid** and
**Inner** (below). `"camera": {"zoom": 2}` stands twice as far away on the path and in Mid and Inner.
Setting `views`, `far`, `near`, `keyframes`, `form_value`, `zoom_snapshots` or `smooth_snapshots` replaces it with your
own camera, as in the Star Formation example below. Glass-shell and Planet Impact pages keep their own cameras.

The three buttons mean the same thing for every dataset:

| Button | Frames |
|---|---|
| **Full** | 95 % of the light given off by the density bands that are switched on, leaving out gas too faint to see: nearly the whole box where the gas fills it (Cosmology), only the galaxy where the box is nearly empty (Isolated Galaxy). In an animation it widens when a later snapshot needs more room |
| **Mid** | the ball around the densest region that holds 25 % of the gas mass in the box |
| **Inner** | the same with 10 % |

Mid and Inner take their size from the snapshot where the gas is most concentrated and keep it for the whole run; the button
centres on where that gas is in the snapshot on screen. A field that is not a density counts by its value. Distances set in `camera.views` win.
The page builder calculates Mid and Inner; `astrocanvas viewer --update DIR` adds them to a page built earlier (until then its buttons are Full, Close and sometimes Mid).

## Hand-set moving camera (Star Formation)

With **Moving camera** on (the default; button or `C`), the camera position follows the time slider: the whole cloud
while nothing has collapsed, then, once the core has formed (snapshot ~30), a slow fly-in onto the collapsing core,
which it then follows. Orbiting keeps it on, so you can choose the angle; zooming, panning, flying or a view preset
hands the camera to you, and **Moving camera** glides back onto the path.

The path is the one the Blender example renders with `camera.view` `track`: the pipeline computes it once per run and writes
it into `Output/sequence.json` (`camera_track`), with settings chosen from the data (the fly-in starts when the peak
density has made a quarter of its rise, and lasts a third of the snapshots left). `form_value`, `zoom_snapshots`
and `smooth_snapshots` in `blender.json` `camera` override them (rebuild with `astrocanvas viewer`).

## Interactive Slice & 3D Probe

Volume viewers include a **Slice & Probe** section in the side panel. Enable **Slice plane** to cut an orthogonal
`X`, `Y`, or `Z` plane through the finest available AMR level (or uniform grid) using the active colour map, with
controls for slice position, opacity, and **Slice only** (to hide the 3D volume). Moving the cursor or clicking over
the active slice displays a live readout of the 3D world coordinates `(x, y, z)`, AMR level, and physical field value
(showing both `log10` and `10^v` when the field is stored in log space, plus the unit of the values from the sidecar, usually the simulation's code units).

## Planet Impact: cut open and colour choice

The Planet Impact page shows these controls only when the output carries the data for them; without it the page
looks and behaves as usual.

- **Cut open** (needs a `rock` grid, the density of all condensed matter in g/cm3, in the gas file): removes the near
  half of the target planet through its dense core. The cut face is coloured by density. A slider moves the cut.
- **See-through scan** (needs the `rock` grid): shows only the condensed matter, brighter where there is more of it along
  the line of sight, with the core (denser than 7 g/cm3) in its own colour. Core and rock colours can be chosen.
- **Colour by** (needs a `body` or `iron` value from 0 to 1 on the surface and the debris): temperature as usual,
  origin (share of the impactor, `body`) or material (share of iron, `iron`).

- An `impactor_iron` grid (same units as `rock`) shows that iron in green on the cut face and in the scan.

The example pipeline writes all of them (`planet_impact.py` tells the two bodies apart by position in the first
snapshot and follows them by ParticleIDs).
