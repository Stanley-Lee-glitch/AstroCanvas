# Interactive viewers

The example data as WebGL pages you can fly through in the browser, no Blender needed. Drag to orbit,
right-drag to pan, scroll to zoom, W A S D Q E to fly; the side panel has view presets and sliders for the look.
They load several MB of data, so give them a few seconds (the Star Formation animation downloads all 29
snapshots, about 78 MB, in the background and shows its progress next to the time slider).

| Viewer | What it shows |
|---|---|
| [Star Formation, animated](viewer/star-formation/index.html) | all shipped snapshots: play (Space), scrub, blend between snapshots; the **Auto camera** (on by default) frames the cloud, flies in as the core collapses and follows it; the Inner view follows the core too. **Magnetic field lines** (Cloud, Core, Disk sets, coloured by log \|B\|) can be shown or hidden with the *Magnetic field lines* box under the views or `B`; open it [with lines](viewer/star-formation/index.html?bfield=1) or [without](viewer/star-formation/index.html?bfield=0) |
| [Strömgren ionisation front](viewer/stromgren/index.html) | nitrogen ion shells with the `blender.json` glass-band colours; click a shell to hide it |
| [Planet Impact](viewer/planet-impact/index.html) | condensed-material surface, vapour/spray volume and debris, coloured by temperature, 31 snapshots (0 to 5.8 h) with a time slider and Play |

The look matches the Blender scripts (same bands, colours and composite), but the lighting is simpler than
Cycles: no shadows or reflections. Use the viewers to explore and tune, and Blender for final frames.
How to rebuild them from data: see the "Interactive viewer" section of the README and `Viewer/make_viewer.py`.

All four are the **same generic page** (`Viewer/viewer.html`) pointed at different data folders. Each folder holds
`data.json` (what the data is), `view.json` (title, colours, bands or shells, tone, camera; every key optional) and
`data/`. Edit `view.json` and reload to change the look; a folder without `view.json` gets automatic defaults.

## Auto camera (Star Formation)

With **Auto camera** on (the default; button or `C`), the camera position follows the time slider: the whole cloud
while nothing has collapsed, then, once the peak log10 density reaches 3.3 (snapshot ~30), a slow fly-in over 40
snapshots onto the collapsing core, which it then follows. Orbiting keeps it on, so you can choose the angle;
zooming, panning, flying or a view preset hands the camera to you, and **Auto camera** glides back onto the path.

The path is the one the Blender example renders with `VIEW=track`: both come from `backend/calculate/camera_path.py`
(`core_track`, `auto_camera_path`), with the same `FORM_VALUE` / `ZOOM_SNAPSHOTS` settings. To retune it in a built
page without the snapshots: `python Viewer/make_viewer.py camera Example/Star_Formation/Viewer --form-value 5 --zoom-snapshots 20`.
