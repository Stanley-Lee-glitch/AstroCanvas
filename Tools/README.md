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
`Viewer/viewer.html`, and `Example/<Example>/blender.json` becomes its look (a `view.json` in an
older zip is removed). A fix to the viewer page or to an example's look therefore reaches the
downloaded viewers and the docs site with a `git pull`; only new data needs a repacked zip.

The file list (Drive file id, target path and size of every file) is in
`example_data.json`. When files are added to or replaced in the Drive folder,
update that list: a replaced file gets a new id.
