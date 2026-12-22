#!/usr/bin/env python3
"""Download the AstroCanvas example data and web viewers from Google Drive into place.

Run it from the root of your clone:

    python Tools/get_example_data.py stromgren          # 90 MB, renders without the backend
    python Tools/get_example_data.py planet_impact      # 3.6 GB
    python Tools/get_example_data.py star_formation     # 8.8 GB
    python Tools/get_example_data.py all
    python Tools/get_example_data.py all --viewer-only  # only the web viewers (106 MB)
    python Tools/get_example_data.py --list             # what is available, and what you have

Each example gets its simulation snapshots (Data/, Output/) and its web viewer
(Example/<name>/Viewer/, stored in Drive as a zip, split in parts under 7 MB).

Only the Python standard library is needed. Files already in place are skipped, so an
interrupted download can simply be run again.

The file list (Drive file ids, target paths, sizes) is in example_data.json next to
this script. When a file in the Drive folder is added or replaced, update it there.
"""

import argparse
import fnmatch
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
MANIFEST = os.path.join(HERE, "example_data.json")
URL = "https://drive.usercontent.google.com/download?id={id}&export=download&confirm=t"
CHUNK = 1 << 20


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


def have(entry, root):
    path = os.path.join(root, entry["path"])
    return os.path.isfile(path) and os.path.getsize(path) == entry["size"]


def viewer_marker(viewer, root):
    return os.path.join(root, viewer["path"], ".download.json")


def have_viewer(viewer, root):
    try:
        with open(viewer_marker(viewer, root), encoding="utf-8") as fh:
            return json.load(fh).get("sha256") == viewer["sha256"]
    except (OSError, ValueError):
        return False


def download_viewer(viewer, root):
    """Download the viewer zip (in parts), check it, and unzip it into the example folder."""
    dest = os.path.join(root, viewer["unzip_to"])
    zpath = os.path.join(dest, os.path.basename(viewer["path"]) + "_download.zip")
    os.makedirs(dest, exist_ok=True)
    try:
        with open(zpath, "wb") as out:
            for i, part in enumerate(viewer["parts"]):
                ppath = zpath + f".{i:02d}"
                download(part, ppath)
                with open(ppath, "rb") as fh:
                    shutil.copyfileobj(fh, out)
                os.remove(ppath)
        digest = hashlib.sha256()
        with open(zpath, "rb") as fh:
            for chunk in iter(lambda: fh.read(CHUNK), b""):
                digest.update(chunk)
        if digest.hexdigest() != viewer["sha256"]:
            raise RuntimeError("the viewer zip does not match its checksum (Drive copy changed?)")
        base = os.path.realpath(dest)
        with zipfile.ZipFile(zpath) as zf:
            for name in zf.namelist():
                target = os.path.realpath(os.path.join(dest, name))
                if os.path.commonpath([base, target]) != base:
                    raise RuntimeError(f"unsafe path in zip: {name}")
            zf.extractall(dest)
        with open(viewer_marker(viewer, root), "w", encoding="utf-8") as fh:
            json.dump({"sha256": viewer["sha256"]}, fh)
    finally:
        for leftover in [zpath] + [zpath + f".{i:02d}" for i in range(len(viewer["parts"]))]:
            if os.path.exists(leftover):
                os.remove(leftover)


def refresh_viewer(viewer, root, snapshots=()):
    """Bring a downloaded viewer up to date with this clone: index.html is the generic
    Viewer/viewer.html (the same page for every dataset), and the look is Example/<name>/blender.json.
    So a fix to the page or the look reaches the viewers with a git pull, without repacking the zip.

    Zips packed before the look moved into blender.json hold a view.json instead: its field-line
    colour ranges go into data.json and it is removed. They also lack the Blender frame of each
    snapshot, which the page needs to export a blender.json; it is counted from ``snapshots``,
    the example's files (those in Data/ are the snapshots)."""
    folder = os.path.join(root, viewer["path"])
    data_path, old_look = os.path.join(folder, "data.json"), os.path.join(folder, "view.json")
    if not os.path.isfile(data_path):       # nothing there, or a self-contained (inline) page
        return []
    done = ["index.html"]
    shutil.copyfile(os.path.join(REPO, "Viewer", "viewer.html"), os.path.join(folder, "index.html"))
    with open(data_path, encoding="utf-8") as fh:
        data = json.load(fh)
    before = json.dumps(data)
    numbers = sorted(int(m.group(1)) for m in (re.search(r"(\d+)\.[^.]+$", s) for s in snapshots if "/Data/" in s) if m)
    step = math.gcd(*(b - a for a, b in zip(numbers, numbers[1:]))) or 1
    for fr in data.get("frames", []):
        m = re.search(r"snapshot (\d+)", fr.get("label", ""))
        if "frame" not in fr and m and int(m.group(1)) in numbers:
            fr["frame"] = (int(m.group(1)) - numbers[0]) // step      # as the pipeline numbers its frames
    look = os.path.join(REPO, viewer["unzip_to"], "blender.json")
    if os.path.isfile(look):
        if os.path.isfile(old_look):
            with open(old_look, encoding="utf-8") as fh:
                old = {s.get("id"): s for s in json.load(fh).get("lines", [])}
            for s in data.get("lines", []):
                s.update({k: v for k, v in old.get(s.get("id"), {}).items() if k not in s})
            os.remove(old_look)
        shutil.copyfile(look, os.path.join(folder, "blender.json"))
        done.append("blender.json")
    if json.dumps(data) != before:
        with open(data_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        done.append("data.json")
    return done


PART_SIZE = 6_800_000   # the Google Drive connector uploads at most ~7 MB per file


def pack_viewer(name, examples, root, out_dir):
    """Zip an example's Viewer/ folder and split it into parts small enough to upload to Drive."""
    viewer = examples[name]["viewer"]
    src = os.path.join(root, viewer["path"])
    if not os.path.isfile(os.path.join(src, "index.html")):
        raise SystemExit(f"{src} has no index.html: build or download the viewer first")
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.basename(viewer["unzip_to"]) + "_Viewer.zip"
    zpath = os.path.join(out_dir, stem)
    base = os.path.join(root, viewer["unzip_to"])
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames.sort()
            for fn in sorted(filenames):
                if fn == ".download.json":
                    continue
                full = os.path.join(dirpath, fn)
                zf.write(full, os.path.relpath(full, base).replace(os.sep, "/"))
    digest = hashlib.sha256()
    parts = []
    with open(zpath, "rb") as fh:
        while True:
            chunk = fh.read(PART_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            ppath = f"{zpath}.part{len(parts):02d}"
            with open(ppath, "wb") as out:
                out.write(chunk)
            parts.append((os.path.basename(ppath), len(chunk)))
    print(f"Wrote {len(parts)} part(s) of {zpath} ({human(os.path.getsize(zpath))}):")
    for pname, size in parts:
        print(f"  {pname}  ({human(size)})")
    print(f"\nUpload the parts to the {name} folder in Drive (subfolder Viewer_zip_parts), share them like the")
    print(f"rest of the folder, and set examples.{name}.viewer in {os.path.relpath(MANIFEST, root)} to:")
    print(f'  "size": {os.path.getsize(zpath)}, "sha256": "{digest.hexdigest()}",')
    print('  "parts": [' + ", ".join(f'{{"id": "<Drive id of {p}>", "size": {n}}}' for p, n in parts) + "]")


def download_file(entry, root):
    download(entry, os.path.join(root, entry["path"]))


def download(entry, dest, retries=4):
    """Download one Drive file (entry: id, size) to dest, via dest.part, with retries."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    url = URL.format(id=entry["id"])
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "astrocanvas-get-example-data"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as out:
                ctype = resp.headers.get("Content-Type", "")
                if ctype.startswith("text/html"):
                    raise RuntimeError(
                        "Google Drive returned a web page instead of the file "
                        "(the file may no longer be shared, or Drive's download quota was hit)"
                    )
                done, total, t0 = 0, entry["size"], time.time()
                while True:
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if sys.stdout.isatty():
                        rate = done / max(time.time() - t0, 1e-6)
                        print(f"\r    {human(done)} / {human(total)}  ({human(rate)}/s)   ",
                              end="", flush=True)
            if sys.stdout.isatty():
                print("\r" + " " * 60 + "\r", end="")
            size = os.path.getsize(tmp)
            if size != entry["size"]:
                raise RuntimeError(f"got {size} bytes, expected {entry['size']}")
            os.replace(tmp, dest)
            return
        except (urllib.error.URLError, OSError, RuntimeError) as err:
            if os.path.exists(tmp):
                os.remove(tmp)
            if attempt == retries:
                raise RuntimeError(f"{os.path.basename(dest)}: {err}") from err
            wait = 2 ** attempt
            print(f"    failed ({err}), retrying in {wait} s")
            time.sleep(wait)


def main(argv=None):
    with open(MANIFEST, encoding="utf-8") as fh:
        manifest = json.load(fh)
    examples = manifest["examples"]

    parser = argparse.ArgumentParser(
        description="Download AstroCanvas example data from Google Drive into Example/.",
        epilog="Examples: " + ", ".join(examples) + ", all",
    )
    parser.add_argument("names", nargs="*", metavar="example",
                        help="which examples to download (" + ", ".join(examples) + ", or all)")
    parser.add_argument("--list", action="store_true", help="show the examples and what is already downloaded")
    parser.add_argument("--only", metavar="PATTERN",
                        help="only files whose name matches this pattern, e.g. '*0140*' or 'demo_impact_n50_00*'")
    part = parser.add_mutually_exclusive_group()
    part.add_argument("--viewer-only", action="store_true", help="only the web viewers, no snapshots")
    part.add_argument("--data-only", action="store_true", help="only the snapshots, no web viewers")
    parser.add_argument("--dest", default=REPO, help="root of the clone to fill (default: this clone)")
    parser.add_argument("--pack-viewer", metavar="EXAMPLE",
                        help="for maintainers: zip and split Example/<name>/Viewer into parts to upload to Drive")
    parser.add_argument("--dry-run", action="store_true", help="print what would be downloaded and stop")
    args = parser.parse_args(argv)

    def selected(name):
        """(viewer or None, data files) of one example, after --only / --viewer-only / --data-only."""
        ex = examples[name]
        files = [] if args.viewer_only else ex["files"]
        if args.only:
            files = [f for f in files if fnmatch.fnmatch(os.path.basename(f["path"]), args.only)]
        viewer = None if (args.data_only or args.only) else ex.get("viewer")
        return viewer, files

    if args.pack_viewer:
        if args.pack_viewer not in examples:
            parser.error(f"unknown example {args.pack_viewer}. Choose from: {', '.join(examples)}")
        pack_viewer(args.pack_viewer, examples, args.dest, os.path.join(args.dest, "viewer_upload"))
        return 0

    if args.list or not args.names:
        print(f"Example data (from {manifest['drive_folder']}):\n")
        for name, ex in examples.items():
            viewer, files = selected(name)
            print(f"  {name}: {ex['description']}")
            if files:
                got = sum(have(f, args.dest) for f in files)
                size = sum(f["size"] for f in files)
                print(f"    snapshots  {human(size):>9}   {got}/{len(files)} files present")
            if viewer:
                state = "present" if have_viewer(viewer, args.dest) else "not downloaded"
                print(f"    web viewer {human(viewer['size']):>9}   {state}")
        if not args.names:
            print("\nDownload with:  python Tools/get_example_data.py <example> [<example> ...]  (or: all)")
        return 0

    names = list(examples) if "all" in args.names else args.names
    unknown = [n for n in names if n not in examples]
    if unknown:
        parser.error(f"unknown example(s): {', '.join(unknown)}. Choose from: {', '.join(examples)}, all")

    todo = []   # (label, size, function)
    for n in names:
        viewer, files = selected(n)
        if viewer and not have_viewer(viewer, args.dest):
            todo.append((viewer["path"] + "/  (web viewer, unzipped)", viewer["size"],
                         lambda v=viewer: download_viewer(v, args.dest)))
        for f in files:
            if not have(f, args.dest):
                todo.append((f["path"], f["size"], lambda f=f: download_file(f, args.dest)))
    def refresh_all():
        for n in names:
            viewer, _ = selected(n)
            if viewer and have_viewer(viewer, args.dest):
                refresh_viewer(viewer, args.dest, [f["path"] for f in examples[n]["files"]])

    need = sum(size for _, size, _ in todo)
    if not todo:
        refresh_all()
        print("Everything is already in place.")
        return 0
    print(f"{len(todo)} item(s) to download, about {human(need)}, into {os.path.abspath(args.dest)}")
    os.makedirs(args.dest, exist_ok=True)
    free = shutil.disk_usage(args.dest).free
    if free < need * 1.2 + 200e6:   # viewer zips are unpacked next to themselves
        print(f"Not enough disk space: {human(free)} free, {human(need)} needed.")
        return 1
    if args.dry_run:
        for label, size, _ in todo:
            print(f"  {label}  ({human(size)})")
        return 0

    failed = []
    for i, (label, size, fetch) in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {label}  ({human(size)})", flush=True)
        try:
            fetch()
        except (RuntimeError, KeyboardInterrupt) as err:
            if isinstance(err, KeyboardInterrupt):
                print("\nStopped. Run the same command again to continue.")
                return 130
            print(f"    giving up: {err}")
            failed.append(label)
    refresh_all()
    if failed:
        print(f"\n{len(failed)} item(s) failed. Run the same command again to retry them, or download them "
              f"by hand from {manifest['drive_folder']}:")
        for p in failed:
            print("  " + p)
        return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
