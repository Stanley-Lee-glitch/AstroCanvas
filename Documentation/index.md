# AstroCanvas

**AstroCanvas turns astrophysical simulation snapshots into ray-traced Blender renders and interactive
3D web viewers.** It reads any snapshot [`yt`](References.md#turk-2011) can read (AMR grids such as Athena++ and Enzo, SPH particles
such as SWIFT and GIZMO), computes what you want to show, and writes volumes (`.vdb`), meshes and points
(`.h5`) that Blender and the browser viewer both read.

[![Star Formation renders](assets/gallery/star_formation_blender_frames.jpg)](Gallery.md)

## Two JSON files control everything

You don't write code to run AstroCanvas. Each example is a folder with two settings files:

```text
snapshots ──pipeline.json──► Output/ (.vdb, .h5, sequence.json) ──blender.json──► Blender renders
                                                                                └► web viewer
```

| File | Controls | Run with | Guide |
|---|---|---|---|
| `pipeline.json` | the backend: which snapshots, which fields, what to compute and write | `astrocanvas run pipeline.json` | [pipeline.json](Pipeline/pipeline_json.md) |
| `blender.json` | the look, in Blender and on the web page: objects and materials, camera, lights, render | the shared `blender_scene.py`, or reload the page | [blender.json](Blender/blender_json.md), [web page](Viewer/html_settings.md) |

The backend says **what** to compute; `blender.json` says **how it looks**. Changing a colour or a
camera never re-runs the backend.

## Where to start

- **New here:** [Getting started](Getting_started.md) installs AstroCanvas, downloads one example and
  renders it in a few minutes.
- **Just looking:** open the [interactive viewers](Viewers.md) in your browser, or browse the [Gallery](Gallery.md).
- **Your own data:** copy the closest [example](Examples.md), then edit its `pipeline.json`. If the
  built-in steps are not enough, write a [plugin](Pipeline/Plugins.md).
- **Using it in a paper or talk:** [References](References.md) lists what to cite for AstroCanvas, the example data, the
  simulation codes and the methods.
- **How it works inside:** each JSON file has an internals page
  ([pipeline](Pipeline/Internals.md), [viewer](Viewer/Internals.md), [Blender](Blender/Internals.md)), and
  [Architecture](Architecture.md) shows how the layers fit together.

## Why AstroCanvas exists

Simulation analysis tools are excellent for fast inspection but not built for physically rich 3D
presentation. AstroCanvas bridges that gap so you can:

- render **volumetric fields** such as density, temperature or ion fractions with Blender volume shaders,
- extract **surfaces** from SPH or AMR data and animate them as meshes,
- keep **time series** in sync as a Blender animation, with gaps filled by interpolation,
- explore the same data in a **browser viewer** before spending render time,
- get **reproducible** results: every output folder records the exact pipeline and package versions that made it.
