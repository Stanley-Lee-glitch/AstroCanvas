# Gallery

What the three examples look like once rendered. Each section has a short video and a few stills.

- **Blender** images come from each example's `blender.json`, rendered by `astrocanvas render` (Cycles or Eevee).
- **Viewer** images and videos are recorded from the [interactive viewers](Viewers.md) (WebGL in the browser), which
  use the same bands and colours as the Blender scripts with simpler lighting.

All files here are small previews (videos under 2 MB). The full data and outputs are in the public
[AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing) Google Drive folder.

## Star Formation

Athena++ AMR simulation of a collapsing cloud that forms a disk, 29 snapshots (0 to 140).
Density is rendered as Gaussian bands; the camera frames the whole cloud, then flies in and follows the
collapsing core (**Moving camera** on the page, `"view": "track"` in `blender.json`).

<video controls muted loop playsinline preload="metadata" width="100%" poster="../assets/gallery/star_formation_poster.jpg">
  <source src="../assets/gallery/star_formation.mp4" type="video/mp4">
  Your browser cannot play this video: <a href="../assets/gallery/star_formation.mp4">download it (MP4)</a>.
</video>
*Viewer: all 29 snapshots blended into one smooth collapse, with the moving camera and the magnetic field lines on.*

![Twelve Blender frames of the Star Formation example, from the round initial cloud to a disk](assets/gallery/star_formation_blender_frames.jpg)
*Blender: twelve frames from snapshot 0 to 140. The cloud collapses and a hot (orange) disk forms at the core.*

![Magnetic field lines that follow the same gas through time, Blender, cloud scale](assets/gallery/star_formation_bfield_blender_cloud.jpg)
*Blender: tracked magnetic field lines around the whole cloud.*

![Magnetic field lines near the core at snapshots 50, 52.5 and 55](assets/gallery/star_formation_bfield_blender_core.jpg)
*Blender: field lines around the core just before and at collapse (snapshots 50, 52.5, 55).*

![Magnetic field lines around the disk in the viewer](assets/gallery/star_formation_bfield_viewer_disk.jpg)
*Viewer: field lines around the disk at snapshots 100, 102.5 and 105 (open the viewer [with lines](viewer/star-formation/index.html?bfield=1)).*

## Strömgren ionisation front

SWIFT/CHIMES SPH snapshot 0060 ([what to cite](References.md#example-data)): shells of nitrogen ions around an ionising source, rendered as coloured glass bands
(`blender.json`).

<video controls muted loop playsinline preload="metadata" width="100%" poster="../assets/gallery/stromgren_turntable_poster.jpg">
  <source src="../assets/gallery/stromgren_turntable.mp4" type="video/mp4">
  Your browser cannot play this video: <a href="../assets/gallery/stromgren_turntable.mp4">download it (MP4)</a>.
</video>
*Viewer: one full turn around the ionisation front.*

![Strömgren ionisation front rendered in Blender with glass bands](assets/gallery/stromgren_blender.jpg)
*Blender: glass-band render of the ion shells.*

![Strömgren ionisation front in the viewer](assets/gallery/stromgren_viewer.jpg)
*Viewer: the same shells from another angle.*

## Planet Impact

SWIFT SPH giant impact with ANEOS material states ([what to cite](References.md#example-data)), 0 to 5.6 hours: condensed material as a surface, vapour and
spray as a volume, debris as points. Cold rock is dark brown, hot melt orange, the hottest vapour nearly white.

<video controls muted loop playsinline preload="metadata" width="100%" poster="../assets/gallery/planet_impact_poster.jpg">
  <source src="../assets/gallery/planet_impact.mp4" type="video/mp4">
  Your browser cannot play this video: <a href="../assets/gallery/planet_impact.mp4">download it (MP4)</a>.
</video>
*Viewer: the first 5.6 hours with a slow orbit. The [web viewer](Viewers.md) goes on to 19.4 hours.*

![The impactor hits the planet and throws out a hot vapour plume](assets/gallery/planet_impact_early.jpg)
*Viewer: first contact, the impactor smears across the planet and a vapour plume forms.*

![A tidal arm of molten material stretches away from the merged body](assets/gallery/planet_impact_mid.jpg)
*Viewer: a molten arm stretches away from the merged body.*

![The merged planet inside a white-hot vapour envelope with a molten clump](assets/gallery/planet_impact_late.jpg)
*Viewer: about 5.6 hours in, a white-hot vapour envelope surrounds the merged planet and a molten clump moves away.*

## Make your own

- Stills from a viewer: the **Save PNG (2×)** button in its side panel.
- Videos from a viewer: the recording script `Tools/record_viewer.js` (see its header for usage).
- Blender frames: run `astrocanvas render` on an example's `blender.json`, or open its `.blend` and render.
