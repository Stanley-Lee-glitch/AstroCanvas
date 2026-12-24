#!/usr/bin/env python3
"""Pack a web viewer's thousands of small files into fewer than 100 large ones, for a host such as Zenodo.

    python Tools/pack_viewer.py Example/Planet_Impact/Viewer Planet_Impact_Zenodo

Upload everything in the new folder to ONE Zenodo record. When the record is published, point the page at it:

    python Tools/pack_viewer.py --record 1234567 Planet_Impact_Zenodo Example/Planet_Impact/Viewer_online

That writes the small folder for the website (index.html, data.json, blender.json, preview.jpg): the page reads
the snapshots from the record. Only the Python standard library is needed. The input folder is not changed.
"""
import argparse
import gzip
import json
import os
import shutil
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_PACKS = 90                       # Zenodo takes 100 files a record; the rest is for data.json and friends
ZENODO = "https://zenodo.org/api/records/{record}/files/{{name}}/content"     # this address allows other websites, /records/ does not
SMALL = ("blender.json", "preview.jpg")


def pack(src, out):
    """SRC (a viewer folder) -> OUT/snapshots_00.bin ... + data.json that says where each snapshot is."""
    with open(os.path.join(src, "data.json"), encoding="utf-8") as fh:
        data = json.load(fh)
    frames = data["frames"]
    if data.get("packs"):
        raise SystemExit(f"{src} is packed already")
    if any(s.get("src") or s.get("files") for s in data.get("lines") or []):
        raise SystemExit("viewers with field-line files are not supported yet")
    if any(p.startswith(("data:", "http")) for f in frames for p in f["parts"]):
        raise SystemExit(f"{src} is a self-contained page: build it without inline first")
    missing = [p for f in frames for p in files_of(f) if not os.path.isfile(os.path.join(src, p))]
    if missing:
        raise SystemExit(f"{len(missing)} files are missing in {src}, for example {missing[0]}")
    if os.path.isdir(out) and os.listdir(out):
        raise SystemExit(f"{out} is not empty: choose a new folder")
    os.makedirs(out, exist_ok=True)
    per = -(-len(frames) // MAX_PACKS)
    names, total = [], 0
    for first in range(0, len(frames), per):
        name, pos = f"snapshots_{len(names):02d}.bin", 0
        with open(os.path.join(out, name), "wb") as fh:
            for f in frames[first:first + per]:
                start, sizes = pos, []
                for p in files_of(f):
                    with open(os.path.join(src, p), "rb") as part:
                        blob = part.read()
                    if p == f.get("mesh"):
                        blob = gzip.compress(blob, 9, mtime=0)
                    fh.write(blob)
                    sizes.append(len(blob))
                    pos += len(blob)
                f["pack"] = [len(names), start, sizes]
        names.append(name)
        total += pos
        print(f"\r{min(first + per, len(frames))} of {len(frames)} snapshots", end="", flush=True)
    data["packs"] = {"url": "{name}", "files": names}
    with open(os.path.join(out, "data.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    for fn in SMALL:
        if os.path.isfile(os.path.join(src, fn)):
            shutil.copyfile(os.path.join(src, fn), os.path.join(out, fn))
    print(f"\nWrote {len(os.listdir(out))} files ({total / 1e6:.0f} MB) to {out}")


def files_of(frame):
    """The files of one snapshot, in the order the page expects: the image parts, then the mesh."""
    mesh = frame.get("mesh")
    return frame["parts"] + ([mesh] if mesh and not mesh.startswith("{") else [])


def publish(record, packed, out):
    """PACKED (from pack) -> OUT: the page's own small files, reading the snapshots from the Zenodo record."""
    with open(os.path.join(packed, "data.json"), encoding="utf-8") as fh:
        data = json.load(fh)
    if not data.get("packs"):
        raise SystemExit(f"{packed} is not a folder written by this tool")
    data["packs"]["url"] = ZENODO.format(record=record)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "data.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    for fn in SMALL:
        if os.path.isfile(os.path.join(packed, fn)):
            shutil.copyfile(os.path.join(packed, fn), os.path.join(out, fn))
    shutil.copyfile(os.path.join(REPO, "astrocanvas", "viewer", "viewer.html"), os.path.join(out, "index.html"))
    print(f"Wrote the page to {out}; it reads the snapshots from https://zenodo.org/records/{record}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--record", type=int, help="number of the published Zenodo record: write the small folder for the website")
    ap.add_argument("source", help="the viewer folder (with --record: the packed folder)")
    ap.add_argument("out", help="the folder to write")
    a = ap.parse_args(argv)
    publish(a.record, a.source, a.out) if a.record else pack(a.source, a.out)


if __name__ == "__main__":
    sys.exit(main())
