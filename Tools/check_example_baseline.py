#!/usr/bin/env python3
"""Run small slices of the examples and compare everything they write with a saved baseline.

    python Tools/check_example_baseline.py --update-baseline   # on main: save the results as the baseline
    python Tools/check_example_baseline.py --compare           # on your branch: lists every difference

The slices: Star Formation (2 snapshots, with field lines), Stromgren (1) and Planet Impact (2), with
tests/examples/<name>/pipeline.json, Blender files and web page both on, and grids of at most 128 cells
(--full: the grids of the example). It takes about a minute. The snapshots, and planet_impact.py, are
read from Example/; when one is missing, the script prints the command that downloads it. Needs openvdb.

Compared: every array and attribute of the .h5 files, every array of the .npz files (the same numbers as in
the .vdb files), and the .vdb.json files, sequence.json and all files of the page. Left out: dates, versions
and the copy of the pipeline settings in sequence.json.

--compare also builds the Planet Impact page without Blender files and with 2 workers: it must be the same page.
Exit code: 0 everything is the same, 3 the results differ from the baseline, anything else the run failed.

The baseline is a folder outside the clone: --baseline DIR, or astrocanvas_baseline next to the clone.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

# example folder: (name for get_example_data.py, snapshots of the slice)
EXAMPLES = {
    "Star_Formation": ("star_formation", ["DiskForm.hydro.00005.athdf", "DiskForm.hydro.00010.athdf"]),
    "Stromgren_Ionization_Front": ("stromgren", ["output_7bin_HHeZdust_real_0060.hdf5"]),
    "Planet_Impact": ("planet_impact", ["demo_impact_n50_0150.hdf5", "demo_impact_n50_0151.hdf5"]),
}
SMALL = 128                                # cells per side
LEFT_OUT = ("export", "versions")          # of sequence.json: dates, settings, software versions
MARKER = "astrocanvas_baseline.json"       # names a folder that this script made


def missing_files(name):
    """The commands that download what the slice of an example needs and does not find."""
    key, snapshots = EXAMPLES[name]
    folder = os.path.join(REPO, "Example", name)
    commands = [f"python Tools/get_example_data.py {key} --only '*{s}'"
                for s in snapshots if not os.path.exists(os.path.join(folder, "Data", s))]
    pipeline = json.load(open(os.path.join(REPO, "tests", "examples", name, "pipeline.json"), encoding="utf-8"))
    if any(p.endswith(".py") and not os.path.exists(os.path.join(folder, p)) for p in pipeline.get("plugins", [])):
        commands.append(f"python Tools/get_example_data.py {key} --settings-only")
    return commands


def smaller_grids(node):
    """Lower every "res" of the calculation steps to SMALL, wherever it is in a step."""
    if isinstance(node, dict):
        return {k: min(v, SMALL) if k == "res" and isinstance(v, int) else smaller_grids(v) for k, v in node.items()}
    return [smaller_grids(v) for v in node] if isinstance(node, list) else node


def run_example(name, out, full, page_only=False, workers=1):
    """Run the slice of one example into out/<name>/Output (not with page_only) and out/<name>/Viewer."""
    import astrocanvas
    tests, folder = os.path.join(REPO, "tests", "examples", name), os.path.join(REPO, "Example", name)
    cfg = json.load(open(os.path.join(tests, "pipeline.json"), encoding="utf-8"))
    cfg["snapshot"]["input"]["pattern"] = EXAMPLES[name][1]
    if not full:
        cfg["calculation"] = smaller_grids(cfg["calculation"])
    cfg["export"]["blender"] = {"enabled": not page_only, "dir": os.path.join(out, name, "Output")}
    cfg["export"]["workers"] = workers
    cfg["export"]["viewer"].update(enabled=True, dir=os.path.join(out, name, "Viewer"), every=1)
    for obj in cfg["export"]["objects"]:
        if obj["type"] == "volume":
            obj["npz"] = True
    before = os.getcwd()
    os.chdir(folder)                       # Data/ and planet_impact.py are named from here
    try:
        result = astrocanvas.run(cfg)
    finally:
        os.chdir(before)
    if result["failed_frames"]:
        raise RuntimeError(f"{name}: snapshots failed: {result['failed_frames']}")


def json_differences(a, b, where=""):
    if isinstance(a, dict) and isinstance(b, dict):
        return [d for k in sorted(set(a) | set(b), key=str) for d in
                (json_differences(a[k], b[k], f"{where}/{k}") if k in a and k in b else
                 [f"{where}/{k} is only in the {'baseline' if k in a else 'new result'}"])]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in json_differences(x, y, f"{where}[{i}]")]
    return [] if a == b or (a != a and b != b) else [f"{where}: {str(a)[:60]} -> {str(b)[:60]}"]


def array_differences(a, b, where):
    a, b = np.asarray(a), np.asarray(b)
    if a.shape != b.shape or a.dtype != b.dtype:
        return [f"{where}: {a.dtype} {a.shape} -> {b.dtype} {b.shape}"]
    if np.array_equal(a, b, equal_nan=a.dtype.kind in "fc"):
        return []
    if a.dtype.kind in "fiu":
        with np.errstate(all="ignore"):
            return [f"{where}: values differ by up to {np.nanmax(np.abs(a.astype(float) - b.astype(float))):.3g}"]
    return [f"{where}: values differ"]


def h5_contents(path):
    """Every array and attribute of an HDF5 file, by its place in the file."""
    import h5py
    found = {}

    def add(place, item):
        if isinstance(item, h5py.Dataset):
            found[place] = item[()]
        for k, v in item.attrs.items():
            found[f"{place}@{k}"] = v
    with h5py.File(path, "r") as f:
        add("", f)
        f.visititems(add)
    return found


def file_differences(a, b, name):
    """What differs between two versions of one output file."""
    if open(a, "rb").read() == open(b, "rb").read():
        return []
    if name.endswith(".json"):
        x, y = (json.load(open(p, encoding="utf-8")) for p in (a, b))
        if os.path.basename(name) == "sequence.json":
            x, y = ({k: v for k, v in d.items() if k not in LEFT_OUT} for d in (x, y))
        return json_differences(x, y)
    if name.endswith((".h5", ".npz")):
        x, y = (h5_contents(p) if name.endswith(".h5") else dict(np.load(p)) for p in (a, b))
        only = [f"{k} is only in the {'baseline' if k in x else 'new result'}" for k in sorted(set(x) ^ set(y))]
        return only + [d for k in sorted(set(x) & set(y)) for d in array_differences(x[k], y[k], k)]
    return ["the file differs"]


def output_files(folder):
    """The compared files of a result. The .vdb files are left out: the .npz files hold the same arrays."""
    return {os.path.relpath(os.path.join(d, f), folder).replace(os.sep, "/")
            for d, _, files in os.walk(folder) for f in files if not f.endswith(".vdb")}


def differences(baseline, new):
    """{file: what differs} between two result folders."""
    a, b = output_files(baseline), output_files(new)
    found = {f: [f"the file is only in the {'baseline' if f in a else 'new result'}"] for f in a ^ b}
    for f in a & b:
        diff = file_differences(os.path.join(baseline, f), os.path.join(new, f), f)
        if diff:
            found[f] = diff
    return dict(sorted(found.items()))


def save_baseline(new, baseline, about):
    """Put the new results in place of the old baseline."""
    if os.path.exists(baseline) and os.listdir(baseline) and not os.path.exists(os.path.join(baseline, MARKER)):
        raise SystemExit(f"{baseline} was not made by this script, so it is not replaced. Choose another --baseline.")
    shutil.rmtree(baseline, ignore_errors=True)
    shutil.copytree(new, baseline, ignore=shutil.ignore_patterns("*.vdb"))
    with open(os.path.join(baseline, MARKER), "w", encoding="utf-8") as fh:
        json.dump(about, fh, indent=1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--compare", action="store_true", help="compare the results with the baseline; exit code 3 when they differ")
    mode.add_argument("--update-baseline", action="store_true", help="save the results as the new baseline")
    ap.add_argument("--baseline", metavar="DIR", default=os.path.join(os.path.dirname(REPO), "astrocanvas_baseline"),
                    help="the baseline folder (default: astrocanvas_baseline next to the clone)")
    ap.add_argument("--full", action="store_true", help="the grid sizes of the examples (slower); the baseline must be made with it too")
    a = ap.parse_args(argv)
    baseline = os.path.abspath(a.baseline)
    if os.path.commonpath([REPO, os.path.realpath(baseline)]) == os.path.realpath(REPO):
        ap.error("the baseline must be outside the clone")

    commands = [c for name in EXAMPLES for c in missing_files(name)]
    if commands:
        raise SystemExit("Missing example files. Download them with:\n  " + "\n  ".join(commands))
    if a.compare:
        if not os.path.exists(os.path.join(baseline, MARKER)):
            raise SystemExit(f"No baseline in {baseline}: run --update-baseline on main first.")
        about = json.load(open(os.path.join(baseline, MARKER), encoding="utf-8"))
        if about["full"] != a.full:
            raise SystemExit(f"The baseline was made {'with' if about['full'] else 'without'} --full: use the same here.")

    with tempfile.TemporaryDirectory(prefix="astrocanvas_") as new:
        for name in EXAMPLES:
            run_example(name, new, a.full)
        if a.update_baseline:
            commit = subprocess.run(["git", "-C", REPO, "describe", "--always", "--dirty"], capture_output=True, text=True)
            save_baseline(new, baseline, {"commit": commit.stdout.strip(), "full": a.full})
            print(f"Baseline saved in {baseline}")
            return 0
        run_example("Planet_Impact", os.path.join(new, "page_only"), a.full, page_only=True, workers=2)
        wrong = differences(*(os.path.join(new, d, "Planet_Impact", "Viewer") for d in (".", "page_only")))
        if wrong:
            raise SystemExit(f"Planet Impact: the page made without Blender files and with 2 workers is not the same: {wrong}")
        found = {f"{name}/{f}": d for name in EXAMPLES
                 for f, d in differences(os.path.join(baseline, name), os.path.join(new, name)).items()}
    print("Result:")
    for f, diff in found.items():
        print(f"{f}\n    " + "\n    ".join(diff[:5] + ([f"... and {len(diff) - 5} more"] if len(diff) > 5 else [])))
    print(f"{len(found)} file(s) differ from the baseline (commit {about['commit']})." if found else
          f"Everything is the same as in the baseline (commit {about['commit']}).")
    return 3 if found else 0


if __name__ == "__main__":
    sys.exit(main())
