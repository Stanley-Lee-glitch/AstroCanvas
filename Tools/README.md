# Tools

## `get_example_data.py`: download the examples

Downloads the examples (settings, snapshots, some backend output, web viewers) from the
[AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing)
Google Drive folder into `Example/`, which is not in git. Snapshots of other people's public datasets come from
their original site. Standard library only.

```bash
python Tools/get_example_data.py --list                 # examples, sizes, what you have
python Tools/get_example_data.py stromgren planet_impact
python Tools/get_example_data.py star_formation --only '*00140*'   # one snapshot
python Tools/get_example_data.py all --settings-only    # only the JSON files, notebooks and scripts
python Tools/get_example_data.py all --viewer-only      # only the web viewers
python Tools/get_example_data.py all --viewer-only --site Documentation   # docs build: viewers into the site
python Tools/get_example_data.py --pack-viewer stromgren  # maintainers: zip a rebuilt viewer for Drive (--pack-output: Output/)
```

The viewers are stored in Drive as `<Example>_Viewer.zip`, split into parts under 7 MB
(the most the Google Drive connector uploads at once); the script joins the parts,
checks the sha256 and unzips into `Example/<Example>/Viewer/`.
After unzipping (and on every later run) the page `index.html` is replaced by this clone's
`astrocanvas/viewer/viewer.html`, and `Example/<Example>/blender.json`, when it is there, becomes its look. A fix to the
viewer page therefore reaches the downloaded viewers and the docs site with a `git pull`; new data or a new
look needs a repacked zip.

The file list (Drive file id, target path and size of every file, and the text for the docs site) is in
`example_data.json`. How to add an example: [Examples](../Documentation/Examples.md#adding-an-example). When files are added to or replaced in the Drive folder,
update that list: a replaced file gets a new id.

## `pack_viewer.py`: host a large viewer on Zenodo

GitHub Pages holds 1 GB, so a viewer with very many snapshots can keep them in a [Zenodo](https://zenodo.org) record
instead (free, up to 50 GB and 100 files). Standard library only.

```bash
python Tools/pack_viewer.py Example/Planet_Impact/Viewer Planet_Impact_Zenodo                    # 1. pack
python Tools/pack_viewer.py --record 1234567 Planet_Impact_Zenodo Example/Planet_Impact/Viewer_online   # 3. the page
```

1. Pack the viewer folder into at most 90 `snapshots_NN.bin` files, plus `data.json`, `blender.json` and `preview.jpg`.
2. Upload every file of the new folder to one Zenodo record and publish it. A published record can't be deleted;
   changed files go into a new version, which has its own number.
3. Write the small page folder that reads the snapshots from that record. It goes on the site like any other viewer.

The page asks for about 4 MB (a few neighbouring snapshots) at a time and keeps background downloads under 50 requests a
minute, because Zenodo allows a visitor 60. Viewers with field-line files can't be packed yet.

## `record_viewer.js`: record a viewer as a video

Records the videos of the docs [Gallery](../Documentation/Gallery.md) from a web viewer, frame by frame, in a headless
browser. Usage is at the top of the file.

## `build_example_blends.py`: rebuild the examples' `.blend` files

The `.blend` files hold a copy of `astrocanvas/blender/blender_scene.py`. After editing it, download the examples' settings, run
`python Tools/build_example_blends.py` (needs `pip install bpy==4.2.0`) and upload the new files to Drive.
