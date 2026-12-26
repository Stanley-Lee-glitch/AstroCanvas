#!/usr/bin/env python3
"""Download the AstroCanvas examples (settings, snapshots, web viewers) into Example/.

The Example/ folder is not in git: it lives in the AstroCanvas Google Drive folder. Run this
from the root of your clone:

    python Tools/get_example_data.py --list             # the examples, their sizes, what you have
    python Tools/get_example_data.py stromgren          # one example: everything needed to run it
    python Tools/get_example_data.py all --settings-only  # only the JSON files, notebooks and scripts (4 MB)
    python Tools/get_example_data.py all --viewer-only  # only the web viewers

Each example is a folder Example/<Name>/ with its settings (pipeline.json, blender.json, notebook,
.blend, run.sh) and four folders, the same in Drive, after a download and after a run: Data/ (snapshots),
Output/ (backend output for Blender), Viewer/ (web page) and Images/ (pictures and renders). In Drive,
Viewer/ and most Output/ folders hold a zip, split in parts under 7 MB. Snapshots of public datasets
made by other people are downloaded from their original site, not from Drive ("archive" in the list).

Only the Python standard library is needed. Files already in place are skipped, so an interrupted
download can simply be run again, and a settings file you changed is never overwritten
(--reset-settings puts the original back).

The file list (Drive file ids, target paths, sizes) is in example_data.json next to this script.
When a file in the Drive folder is added or replaced, update it there.
"""

import argparse
import fnmatch
import html
import hashlib
import json
import os
import shutil
import sys
import tarfile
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
    """Is the file in place? A settings file counts at any size: it may have been edited."""
    path = os.path.join(root, entry["path"])
    return os.path.isfile(path) and (bool(entry.get("settings")) or os.path.getsize(path) == entry["size"])


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def archive_marker(archive, root):
    return os.path.join(root, archive["unzip_to"], ".download.json")


def have_archive(archive, root):
    try:
        with open(archive_marker(archive, root), encoding="utf-8") as fh:
            return json.load(fh).get("sha256") == archive["sha256"]
    except (OSError, ValueError):
        return False


def download_archive(archive, root):
    """Download a public dataset (.tar.gz) from its own site, check it, and unpack the files under
    archive["folder"] into the example's Data/ (only those matching archive["members"], if given)."""
    dest = os.path.join(root, archive["unzip_to"])
    tpath = os.path.join(dest, "_download.tar.gz")
    os.makedirs(dest, exist_ok=True)
    try:
        download(archive, tpath, retries=8)
        if sha256(tpath) != archive["sha256"]:
            raise RuntimeError("the archive does not match its checksum (did the original change?)")
        base, prefix = os.path.realpath(dest), archive["folder"].strip("/") + "/" if archive.get("folder") else ""
        with tarfile.open(tpath) as tf:
            for m in tf:
                name = m.name[2:] if m.name.startswith("./") else m.name
                if not m.isfile() or not name.startswith(prefix):
                    continue
                name = name[len(prefix):]
                if os.path.basename(name).startswith("._") or not any(
                        fnmatch.fnmatch(name, p) for p in archive.get("members", ["*"])):
                    continue
                target = os.path.realpath(os.path.join(dest, name))
                if os.path.commonpath([base, target]) != base:
                    raise RuntimeError(f"unsafe path in archive: {m.name}")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with tf.extractfile(m) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
        with open(archive_marker(archive, root), "w", encoding="utf-8") as fh:
            json.dump({"sha256": archive["sha256"], "url": archive["url"]}, fh)
    finally:
        if os.path.exists(tpath):
            os.remove(tpath)


def viewer_marker(viewer, root):
    return os.path.join(root, viewer["path"], ".download.json")


def have_viewer(viewer, root):
    try:
        with open(viewer_marker(viewer, root), encoding="utf-8") as fh:
            return json.load(fh).get("sha256") == viewer["sha256"]
    except (OSError, ValueError):
        return False


def have_output(output, root):
    """The sample backend output is in place, or the example has been run here (then that is kept)."""
    return os.path.isfile(os.path.join(root, output["path"], "sequence.json"))


def download_zip(viewer, root):
    """Download a zip (the viewer or the sample output, in parts), check it, and unzip it into the example folder."""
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
        if sha256(zpath) != viewer["sha256"]:
            raise RuntimeError("the zip does not match its checksum (Drive copy changed?)")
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


def refresh_viewer(viewer, root):
    """Bring a downloaded viewer up to date with this clone: index.html is the generic
    astrocanvas/viewer/viewer.html (the same page for every dataset), so a fix to the page reaches the viewers
    with a git pull. The look is Example/<Name>/blender.json when that is there, else the copy in the zip."""
    folder = os.path.join(root, viewer["path"])
    if not os.path.isfile(os.path.join(folder, "data.json")):       # nothing there, or a self-contained (inline) page
        return []
    done = ["index.html"]
    if REPO not in sys.path:
        sys.path.insert(0, REPO)
    from astrocanvas.viewer.page import page_html
    with open(os.path.join(folder, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(page_html())
    look = os.path.join(root, viewer["unzip_to"], "blender.json")
    if os.path.isfile(look):
        shutil.copyfile(look, os.path.join(folder, "blender.json"))
        done.append("blender.json")
    if add_views(folder):
        done.append("data.json")
    return done


def add_views(folder):
    """Viewers packed before the page had automatic Mid and Inner views get them here, from their own pictures
    (astrocanvas/viewer/close_views.py; needs numpy and Pillow, without them the buttons are Mid and Close as before)."""
    try:
        with open(os.path.join(folder, "blender.json"), encoding="utf-8") as fh:
            look = json.load(fh)
        if any((b.get("camera") or {}).get("views") for b in (look, look.get("html") or {})):       # set by hand
            return False
    except OSError:
        pass
    try:
        sys.path.insert(0, REPO)
        from astrocanvas.viewer.close_views import add_close_views
        return add_close_views(folder)
    except ImportError as err:
        print(f"{folder}: no automatic Mid and Inner views ({err})")
        return False
    finally:
        sys.path.remove(REPO)


MARK = "<!-- example viewers: filled in from Tools/example_data.json when the site is built -->"


def build_site(docs, examples, root):
    """Copy every downloaded viewer to <docs>/viewer/<name>/ and list the examples that have a "title"
    in the list, with picture and credit, at the marker in <docs>/Viewers.md. So a new example shows up
    on the site from its entry in example_data.json alone."""
    cards = []
    for name, ex in examples.items():
        viewer, slug = ex.get("viewer"), name.replace("_", "-")
        if not viewer:
            continue
        src, dest = os.path.join(root, viewer["path"]), os.path.join(docs, "viewer", slug)
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns(".download.json"))
        if ex.get("title"):
            credit = f"<br>*{ex['credit']}*" if ex.get("credit") else ""
            t, link = html.escape(ex["title"]), f"viewer/{slug}/index.html"
            pic = f"[![{t}](viewer/{slug}/preview.jpg)]({link})" if os.path.isfile(os.path.join(dest, "preview.jpg")) else ""
            cards.append(f"| {pic} | **[{t}]({link})**<br>{ex['description']}{credit} |")
    page = os.path.join(docs, "Viewers.md")
    with open(page, encoding="utf-8") as fh:
        text = fh.read()
    if cards:
        text = text.replace(MARK, "\n".join(["| | |", "|---|---|"] + cards))
    with open(page, "w", encoding="utf-8") as fh:
        fh.write(text)
    return len(cards)


PAGE_FILES = ("index.html", "data.json", "blender.json", "preview.jpg", "data" + os.sep)
PART_SIZE = 6_800_000   # the Google Drive connector uploads at most ~7 MB per file


def pack(what, name, examples, root, out_dir):
    """Zip an example's Viewer/ (what="viewer") or Output/ ("output") folder and split it into parts
    small enough to upload to Drive."""
    viewer = examples[name][what]
    src = os.path.join(root, viewer["path"])
    need = {"viewer": "index.html", "output": "sequence.json"}[what]
    if not os.path.isfile(os.path.join(src, need)):
        raise SystemExit(f"{src} has no {need}: build or download it first")
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.basename(viewer["unzip_to"]) + f"_{what.capitalize()}.zip"
    zpath = os.path.join(out_dir, stem)
    base = os.path.join(root, viewer["unzip_to"])
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames.sort()
            for fn in sorted(filenames):
                if fn == ".download.json":
                    continue
                full = os.path.join(dirpath, fn)
                if what == "viewer" and not os.path.relpath(full, src).startswith(PAGE_FILES):      # .npz files of an html-only run
                    continue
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
    print(f"\nUpload the parts to the {what.capitalize()} folder of {name} in Drive, share them like the")
    print(f"rest of the folder, and set examples.{name}.{what} in {os.path.relpath(MANIFEST, root)} to:")
    print(f'  "size": {os.path.getsize(zpath)}, "sha256": "{digest.hexdigest()}",')
    print('  "parts": [' + ", ".join(f'{{"id": "<Drive id of {p}>", "size": {n}}}' for p, n in parts) + "]")


def download_file(entry, root):
    dest = os.path.join(root, entry["path"])
    download(entry, dest)
    if dest.endswith(".sh"):
        os.chmod(dest, 0o755)


def download(entry, dest, retries=4):
    """Download one file (entry: size, and a Drive id or a url) to dest, via dest.part, with retries."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    url = entry.get("url") or URL.format(id=entry["id"])
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "astrocanvas-get-example-data"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as out:
                ctype = resp.headers.get("Content-Type", "")
                if ctype.startswith("text/html"):
                    raise RuntimeError(
                        "the server returned a web page instead of the file "
                        "(on Drive: the file may no longer be shared, or its download quota was hit)"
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
        description="Download the AstroCanvas examples into Example/.",
        epilog="Examples: " + ", ".join(examples) + ", all",
    )
    parser.add_argument("names", nargs="*", metavar="example",
                        help="which examples to download (" + ", ".join(examples) + ", or all)")
    parser.add_argument("--list", action="store_true", help="show the examples and what is already downloaded")
    parser.add_argument("--only", metavar="PATTERN",
                        help="only files whose name matches this pattern, e.g. '*0140*' or 'demo_impact_n50_00*'")
    part = parser.add_mutually_exclusive_group()
    part.add_argument("--viewer-only", action="store_true", help="only the web viewers, no snapshots")
    part.add_argument("--data-only", action="store_true", help="settings and snapshots, no web viewers")
    part.add_argument("--settings-only", action="store_true", help="only the JSON files, notebooks, .blend and scripts")
    parser.add_argument("--reset-settings", action="store_true",
                        help="overwrite settings files you changed with the originals")
    parser.add_argument("--site", metavar="DOCS",
                        help="for the docs build: put the viewers into DOCS/viewer/ and list them in DOCS/Viewers.md")
    parser.add_argument("--dest", default=REPO, help="root of the clone to fill (default: this clone)")
    parser.add_argument("--pack-viewer", metavar="EXAMPLE",
                        help="for maintainers: zip and split Example/<name>/Viewer into parts to upload to Drive")
    parser.add_argument("--pack-output", metavar="EXAMPLE", help="the same for Example/<name>/Output")
    parser.add_argument("--dry-run", action="store_true", help="print what would be downloaded and stop")
    args = parser.parse_args(argv)

    def selected(name):
        """(viewer, archive, files) of one example, after --only / --viewer-only / --data-only / --settings-only."""
        ex = examples[name]
        files = ex["files"]
        if args.viewer_only:                      # the look of the page is the example's blender.json
            files = [f for f in files if f.get("settings") and os.path.basename(f["path"]) == "blender.json"]
        if (args.only or args.settings_only) and not args.viewer_only:       # the settings always come along: they are small, and nothing runs without them
            files = [f for f in files if f.get("settings")
                     or (args.only and fnmatch.fnmatch(os.path.basename(f["path"]), args.only))]
        viewer = None if (args.data_only or args.settings_only or args.only) else ex.get("viewer")
        archive = None if (args.viewer_only or args.settings_only or args.only) else ex.get("archive")
        return viewer, archive, files

    for what, name in (("viewer", args.pack_viewer), ("output", args.pack_output)):
        if name:
            if what not in examples.get(name, {}):
                parser.error(f"no example {name} with a {what} in the list. Choose from: {', '.join(examples)}")
            pack(what, name, examples, args.dest, os.path.join(args.dest, "viewer_upload"))
    if args.pack_viewer or args.pack_output:
        return 0

    if args.list or not args.names:
        print(f"Example data (from {manifest['drive_folder']}):\n")
        for name, ex in examples.items():
            viewer, archive, files = selected(name)
            print(f"  {name}: {ex['description']}")
            if ex.get("credit"):
                print(f"    {ex['credit']}")
            for what, part in (("settings", [f for f in files if f.get("settings")]),
                               ("snapshots", [f for f in files if not f.get("settings")])):
                if part:
                    got = sum(have(f, args.dest) for f in part)
                    print(f"    {what:<10} {human(sum(f['size'] for f in part)):>9}   {got}/{len(part)} files present")
            if ex.get("output") and not args.viewer_only:
                state = "present" if have_output(ex["output"], args.dest) else "not downloaded"
                print(f"    output     {human(ex['output']['size']):>9}   {state} (backend output of one snapshot)")
            if archive:
                state = "present" if have_archive(archive, args.dest) else "not downloaded"
                print(f"    snapshots  {human(archive['size']):>9}   {state} (from {archive['url']})")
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

    failed = []
    unpacked = 0        # room for the contents of .tar.gz archives (at most ~5 times their size)
    todo = []   # (label, size, function)
    for n in names:
        viewer, archive, files = selected(n)
        if viewer and not have_viewer(viewer, args.dest):
            todo.append((viewer["path"] + "/  (web viewer, unzipped)", viewer["size"],
                         lambda v=viewer: download_zip(v, args.dest)))
        output = None if (viewer is None and not args.data_only) or args.viewer_only else examples[n].get("output")
        if output and not have_output(output, args.dest):
            todo.append((output["path"] + "/  (sample backend output, unzipped)", output["size"],
                         lambda o=output: download_zip(o, args.dest)))
        if archive and not have_archive(archive, args.dest):
            todo.append((f"{archive['unzip_to']}/  (from {archive['url']}, unpacked)", archive["size"],
                         lambda a=archive: download_archive(a, args.dest)))
            unpacked += 5 * archive["size"]
        for f in files:
            if not have(f, args.dest) or (args.reset_settings and f.get("settings")):
                todo.append((f["path"], f["size"], lambda f=f: download_file(f, args.dest)))
    def refresh_all():
        for n in names:
            viewer = selected(n)[0]
            if viewer and have_viewer(viewer, args.dest):
                refresh_viewer(viewer, args.dest)
        if args.site and not failed:
            print(f"Site: {build_site(args.site, {n: examples[n] for n in names}, args.dest)} viewer(s) listed in Viewers.md")

    need = sum(size for _, size, _ in todo)
    if not todo:
        refresh_all()
        print("Everything is already in place.")
        return 0
    print(f"{len(todo)} item(s) to download, about {human(need)}, into {os.path.abspath(args.dest)}")
    os.makedirs(args.dest, exist_ok=True)
    free = shutil.disk_usage(args.dest).free
    if free < need * 1.2 + 200e6 + unpacked:   # viewer zips are unpacked next to themselves
        print(f"Not enough disk space: {human(free)} free, {human(need)} needed.")
        return 1
    if args.dry_run:
        for label, size, _ in todo:
            print(f"  {label}  ({human(size)})")
        return 0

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
