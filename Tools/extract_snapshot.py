#!/usr/bin/env python
"""
Shrink simulation snapshots down to what AstroVis needs for rendering.

Supports two input formats (detected automatically):

* Athena++ ``.athdf`` (grid / AMR, e.g. the Star_Formation example)
* SWIFT ``.hdf5`` (SPH particles, e.g. the Stromgren example)

The output keeps the original file layout, so it still loads with
``yt.load(...)`` and every AstroVis backend function, but:

* only the fields you ask for are kept (defaults below),
* floating point data is stored as float32 (``--keep-float64`` to disable),
* everything is gzip + shuffle compressed,
* optionally, Athena++ blocks above ``--max-level`` are dropped, and SWIFT
  ``SpeciesFractions`` columns of elements you don't need are zeroed
  (column numbering is preserved, so ``generate_species_fraction_fields``
  still works).

Only needs ``numpy`` and ``h5py``.

Examples
--------
Whole Star_Formation sequence, default fields (density, velocity, Bcc)::

    python Tools/extract_snapshot.py Example/Star_Formation/Data -o Data_small

Density only, and only up to AMR level 4::

    python Tools/extract_snapshot.py run/*.athdf -o small --fields rho --max-level 4

SWIFT snapshot, keep hydrogen and oxygen species only::

    python Tools/extract_snapshot.py output_0060.hdf5 -o small --species H,O

List what is inside a file without writing anything::

    python Tools/extract_snapshot.py snap.athdf --info
"""

import argparse
import glob
import os
import sys
import time

import h5py
import numpy as np


# Fields kept by default -------------------------------------------------------

# Athena++ variable names. Missing ones are skipped silently.
ATHENA_DEFAULT_FIELDS = ["rho", "vel1", "vel2", "vel3", "Bcc1", "Bcc2", "Bcc3"]

# SWIFT datasets per particle type. Missing ones are skipped silently.
SWIFT_DEFAULT_FIELDS = {
    "PartType0": [
        "Coordinates", "Velocities", "Masses", "Densities", "SmoothingLengths",
        "ParticleIDs", "Temperatures", "InternalEnergies", "SpeciesFractions",
        "MagneticFluxDensities", "MagneticFluxDensity",
    ],
    "*": ["Coordinates", "Velocities", "Masses", "SmoothingLengths", "ParticleIDs"],
}

# SWIFT/CHIMES SpeciesFractions columns per element (same table as
# Backend/swift_species_map.py; column 0 is the electron abundance).
SWIFT_ELEMENT_COLUMNS = {
    "elec": (0, 0), "H": (1, 3), "He": (4, 6), "C": (7, 14), "N": (15, 22),
    "O": (23, 32), "Ne": (33, 43), "Mg": (44, 56), "Si": (57, 71),
    "S": (72, 88), "Ca": (89, 109), "Fe": (110, 136), "mol": (137, 156),
}

GZIP_LEVEL = 4


# Helpers ----------------------------------------------------------------------

def _mb(n_bytes):
    return n_bytes / 1024.0 ** 2


def _decode(x):
    return x.decode("ascii", "ignore") if isinstance(x, bytes) else str(x)


def _cast(arr, keep_float64):
    if not keep_float64 and arr.dtype == np.float64:
        return arr.astype(np.float32)
    return arr


def _write(group, name, data, chunks=True, attrs=None):
    if data.ndim == 0 or data.size < 64:
        ds = group.create_dataset(name, data=data)
    else:
        ds = group.create_dataset(name, data=data, chunks=chunks,
                                  compression="gzip", compression_opts=GZIP_LEVEL,
                                  shuffle=True)
    if attrs is not None:
        for k, v in attrs.items():
            ds.attrs[k] = v
    return ds


def detect_format(f):
    if "VariableNames" in f.attrs and "MeshBlockSize" in f.attrs:
        return "athena"
    if "Header" in f and "PartType0" in f:
        return "swift"
    return None


def print_info(path):
    with h5py.File(path, "r") as f:
        fmt = detect_format(f)
        print(f"{path}  [{fmt or 'unknown format'}]  {_mb(os.path.getsize(path)):.1f} MB")
        if fmt == "athena":
            names = [_decode(n) for n in f.attrs["VariableNames"]]
            print("  variables :", ", ".join(names))
            levels = f["Levels"][:]
            for lvl in np.unique(levels):
                print(f"  level {lvl}: {np.sum(levels == lvl)} blocks")
        for name, obj in _walk(f):
            if isinstance(obj, h5py.Dataset) and obj.size > 1000:
                print(f"  {name:55s} {str(obj.shape):22s} {obj.dtype}  "
                      f"{_mb(obj.size * obj.dtype.itemsize):8.1f} MB raw")


def _walk(f):
    out = []
    f.visititems(lambda n, o: out.append((n, o)))
    return out


# Athena++ ---------------------------------------------------------------------

def extract_athena(src, dst, fields, max_level, keep_float64):
    var_names = [_decode(n) for n in src.attrs["VariableNames"]]
    ds_names = [_decode(n) for n in src.attrs["DatasetNames"]]
    num_vars = list(src.attrs["NumVariables"])
    n_blocks = int(src.attrs["NumMeshBlocks"])

    # Map each variable name to (dataset, index inside dataset).
    location = {}
    offset = 0
    for ds_name, n_attr in zip(ds_names, num_vars):
        n_real = src[ds_name].shape[0]
        if n_real != n_attr:
            print(f"  warning: NumVariables says {n_attr} for '{ds_name}' but it "
                  f"holds {n_real}; using the first {n_real} names")
        for i in range(n_real):
            location[var_names[offset + i]] = (ds_name, i)
        offset += n_attr

    if fields is None:
        wanted = [v for v in ATHENA_DEFAULT_FIELDS if v in location]
    else:
        missing = [v for v in fields if v not in location]
        if missing:
            raise SystemExit(f"  fields not in file: {missing}. Available: {list(location)}")
        wanted = list(fields)
    if not wanted:
        raise SystemExit(f"  none of the default fields found. Available: {list(location)}")

    levels = src["Levels"][:]
    block_mask = np.ones(n_blocks, bool) if max_level is None else levels <= max_level
    n_keep = int(block_mask.sum())
    if n_keep == 0:
        raise SystemExit(f"  no blocks at level <= {max_level}")

    # Root-level attributes, updated for what we keep.
    for k, v in src.attrs.items():
        dst.attrs[k] = v
    new_ds_names, new_num_vars, new_var_names = [], [], []
    for ds_name in ds_names:
        kept = [v for v in wanted if location[v][0] == ds_name]
        if kept:
            new_ds_names.append(ds_name)
            new_num_vars.append(len(kept))
            new_var_names.extend(kept)
    dst.attrs["DatasetNames"] = np.array([n.encode() for n in new_ds_names])
    dst.attrs["NumVariables"] = np.array(new_num_vars, dtype=np.int32)
    dst.attrs["VariableNames"] = np.array([n.encode() for n in new_var_names])
    dst.attrs["NumMeshBlocks"] = np.int32(n_keep)
    dst.attrs["MaxLevel"] = np.int32(levels[block_mask].max())

    # Field datasets: (nvar, nblock, nz, ny, nx), one chunk per block.
    for ds_name, kept in zip(new_ds_names, _split(new_var_names, new_num_vars)):
        d = src[ds_name]
        dtype = np.float32 if (not keep_float64 and d.dtype == np.float64) else d.dtype
        shape = (len(kept), n_keep) + d.shape[2:]
        out = dst.create_dataset(ds_name, shape=shape, dtype=dtype,
                                 chunks=(1, 1) + d.shape[2:],
                                 compression="gzip", compression_opts=GZIP_LEVEL,
                                 shuffle=True)
        for j, var in enumerate(kept):
            out[j] = d[location[var][1]][block_mask].astype(dtype)

    # Per-block metadata (Levels, LogicalLocations, x1f, x1v, ...).
    for name, obj in src.items():
        if name in ds_names or not isinstance(obj, h5py.Dataset):
            continue
        data = obj[()]
        if data.ndim >= 1 and data.shape[0] == n_blocks:
            data = data[block_mask]
        _write(dst, name, data, attrs=obj.attrs)   # coordinates stay float64

    return wanted, n_keep, n_blocks


def _split(items, counts):
    out, i = [], 0
    for c in counts:
        out.append(items[i:i + c])
        i += c
    return out


# SWIFT ------------------------------------------------------------------------

def extract_swift(src, dst, fields, species, keep_float64):
    for k, v in src.attrs.items():
        dst.attrs[k] = v

    kept_report = {}
    for name in src:
        link = src.get(name, getlink=True)
        if isinstance(link, (h5py.SoftLink, h5py.ExternalLink)):
            dst[name] = link                  # e.g. GasParticles -> /PartType0
            continue
        obj = src[name]
        if not name.startswith("PartType"):
            src.copy(obj, dst, name=name)     # Header, Units, Cells, Parameters, ...
            continue

        if fields is not None:
            wanted = fields
        else:
            wanted = SWIFT_DEFAULT_FIELDS.get(name, SWIFT_DEFAULT_FIELDS["*"])
        g = dst.create_group(name)
        for k, v in obj.attrs.items():
            g.attrs[k] = v

        kept = []
        for field in wanted:
            if field not in obj:
                continue
            d = obj[field]
            data = d[()]
            if field != "Coordinates":       # positions stay float64
                data = _cast(data, keep_float64)
            if field == "SpeciesFractions" and species is not None:
                data = _zero_species(data, species)
            chunks = (min(len(data), 65536),) + data.shape[1:] if data.ndim else None
            _write(g, field, data, chunks=chunks if data.size >= 64 else True,
                   attrs=d.attrs)
            kept.append(field)
        g.attrs["NumberOfFields"] = np.array([len(kept)], dtype=np.int32)
        kept_report[name] = kept
    return kept_report


def _zero_species(data, species):
    keep = np.zeros(data.shape[1], bool)
    keep[0] = True  # electrons
    for el in species:
        if el not in SWIFT_ELEMENT_COLUMNS:
            raise SystemExit(f"  unknown element '{el}'. Use: {list(SWIFT_ELEMENT_COLUMNS)}")
        lo, hi = SWIFT_ELEMENT_COLUMNS[el]
        keep[lo:hi + 1] = True
    data = data.copy()
    data[:, ~keep] = 0
    return data


# Driver -----------------------------------------------------------------------

def collect_inputs(paths, stride):
    files = []
    for p in paths:
        if os.path.isdir(p):
            found = sorted(glob.glob(os.path.join(p, "*.athdf")) +
                           glob.glob(os.path.join(p, "*.hdf5")))
            files.extend(found)
        else:
            files.extend(sorted(glob.glob(p)) or [p])
    return files[::stride]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="snapshot files, globs or directories")
    ap.add_argument("-o", "--out-dir", help="where to write the reduced files")
    ap.add_argument("--fields", help="comma-separated fields to keep (Athena++ "
                    "variable names such as rho,Bcc1 or SWIFT dataset names). "
                    "Default: " + ",".join(ATHENA_DEFAULT_FIELDS) + " for Athena++; "
                    "positions, velocities, masses, densities, smoothing lengths, "
                    "temperatures, species for SWIFT")
    ap.add_argument("--max-level", type=int, help="Athena++: drop blocks finer than this level")
    ap.add_argument("--species", help="SWIFT: comma-separated elements whose "
                    "SpeciesFractions columns are kept, e.g. H,He,O (others "
                    "zeroed). Choices: " + ",".join(SWIFT_ELEMENT_COLUMNS))
    ap.add_argument("--keep-float64", action="store_true", help="don't downcast to float32")
    ap.add_argument("--stride", type=int, default=1, help="keep every Nth snapshot")
    ap.add_argument("--overwrite", action="store_true", help="redo files that already exist")
    ap.add_argument("--info", action="store_true", help="only print what the files contain")
    args = ap.parse_args(argv)

    files = collect_inputs(args.inputs, args.stride)
    if not files:
        raise SystemExit("no input files found")

    if args.info:
        for p in files:
            print_info(p)
        return

    if not args.out_dir:
        raise SystemExit("--out-dir is required (or use --info)")
    os.makedirs(args.out_dir, exist_ok=True)
    fields = args.fields.split(",") if args.fields else None
    species = args.species.split(",") if args.species else None

    total_in = total_out = 0
    for path in files:
        out_path = os.path.join(args.out_dir, os.path.basename(path))
        if os.path.abspath(out_path) == os.path.abspath(path):
            raise SystemExit("--out-dir must differ from the input directory")
        if os.path.exists(out_path) and not args.overwrite:
            print(f"skip {out_path} (exists)")
            continue
        t0 = time.time()
        tmp_path = out_path + ".part"
        with h5py.File(path, "r") as src, h5py.File(tmp_path, "w") as dst:
            fmt = detect_format(src)
            if fmt == "athena":
                kept, n_keep, n_all = extract_athena(src, dst, fields, args.max_level,
                                                     args.keep_float64)
                what = f"{','.join(kept)}; {n_keep}/{n_all} blocks"
            elif fmt == "swift":
                kept = extract_swift(src, dst, fields, species, args.keep_float64)
                what = "; ".join(f"{k}: {len(v)} fields" for k, v in kept.items())
            else:
                os.remove(tmp_path)
                print(f"skip {path}: not an Athena++ or SWIFT snapshot")
                continue
        os.replace(tmp_path, out_path)
        s_in, s_out = os.path.getsize(path), os.path.getsize(out_path)
        total_in += s_in
        total_out += s_out
        print(f"{os.path.basename(path)}: {_mb(s_in):.1f} MB -> {_mb(s_out):.1f} MB "
              f"({s_in / max(s_out, 1):.1f}x) [{what}] {time.time() - t0:.1f}s")

    if total_out:
        print(f"total: {_mb(total_in):.1f} MB -> {_mb(total_out):.1f} MB "
              f"({total_in / total_out:.1f}x smaller)")


if __name__ == "__main__":
    sys.exit(main())
