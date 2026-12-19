#!/usr/bin/env python3
"""Download the AstroCanvas example data from Google Drive into the right folders.

Run it from anywhere inside your clone:

    python Tools/get_example_data.py stromgren          # 88 MB, renders without the backend
    python Tools/get_example_data.py planet_impact      # 3.9 GB
    python Tools/get_example_data.py star_formation     # 9.4 GB
    python Tools/get_example_data.py all
    python Tools/get_example_data.py --list             # what is available, and what you have

Only the Python standard library is needed. Files that are already in place with the
right size are skipped, so an interrupted download can simply be run again.

The file list (Drive file ids, target paths and sizes) is in example_data.json next
to this script. If files are added to the Drive folder, add them there.
"""

import argparse
import fnmatch
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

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


def download(entry, root, retries=4):
    dest = os.path.join(root, entry["path"])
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
                raise RuntimeError(f"{entry['path']}: {err}") from err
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
    parser.add_argument("--dest", default=REPO, help="root of the clone to fill (default: this clone)")
    parser.add_argument("--dry-run", action="store_true", help="print what would be downloaded and stop")
    args = parser.parse_args(argv)

    def selected(name):
        files = examples[name]["files"]
        if args.only:
            files = [f for f in files if fnmatch.fnmatch(os.path.basename(f["path"]), args.only)]
        return files

    if args.list or not args.names:
        print(f"Example data (from {manifest['drive_folder']}):\n")
        for name, ex in examples.items():
            files = selected(name)
            got = sum(have(f, args.dest) for f in files)
            size = sum(f["size"] for f in files)
            print(f"  {name:<16} {human(size):>9}   {got}/{len(files)} files present")
            print(f"  {'':<16} {ex['description']}")
        if not args.names:
            print("\nDownload with:  python Tools/get_example_data.py <example> [<example> ...]  (or: all)")
        return 0

    names = list(examples) if "all" in args.names else args.names
    unknown = [n for n in names if n not in examples]
    if unknown:
        parser.error(f"unknown example(s): {', '.join(unknown)}. Choose from: {', '.join(examples)}, all")

    todo = [f for n in names for f in selected(n) if not have(f, args.dest)]
    need = sum(f["size"] for f in todo)
    if not todo:
        print("Everything is already in place.")
        return 0
    print(f"{len(todo)} file(s) to download, {human(need)} in total, into {os.path.abspath(args.dest)}")
    free = shutil.disk_usage(args.dest).free
    if free < need:
        print(f"Not enough disk space: {human(free)} free, {human(need)} needed.")
        return 1
    if args.dry_run:
        for f in todo:
            print(f"  {f['path']}  ({human(f['size'])})")
        return 0

    failed = []
    for i, f in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {f['path']}  ({human(f['size'])})", flush=True)
        try:
            download(f, args.dest)
        except (RuntimeError, KeyboardInterrupt) as err:
            if isinstance(err, KeyboardInterrupt):
                print("\nStopped. Run the same command again to continue.")
                return 130
            print(f"    giving up: {err}")
            failed.append(f["path"])
    if failed:
        print(f"\n{len(failed)} file(s) failed. Run the same command again to retry them, or download them "
              f"by hand from {manifest['drive_folder']}:")
        for p in failed:
            print("  " + p)
        return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
