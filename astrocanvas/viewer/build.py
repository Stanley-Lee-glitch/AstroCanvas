"""Build the interactive WebGL viewer (HTML) of a pipeline output. No Blender needed.

  astrocanvas viewer OUTPUT_DIR --out DIR [--look BLENDER.json] [--res N] [--every N] [--inline]
  astrocanvas viewer --update DIR ...

Or enable ``"viewer": {"enabled": true, "dir": "Viewer"}`` under ``export`` in ``pipeline.json``
so ``astrocanvas run pipeline.json`` builds the viewer automatically at the end of the run.

OUTPUT_DIR is the folder `astrocanvas run pipeline.json` wrote (Output/): sequence.json plus one folder per export
object. Everything calculated from the data comes from there; this module only encodes it for the browser
(resamples to the viewer's cubes, quantises to 8 bits with the value ranges the pipeline recorded, packs
PNG mosaics). What the viewer shows depends on the export objects:

  volume, AMR "levels" export       nested levels with emission bands (Star Formation); the bands come from
                                    the sidecars (automatic from the data, the volume material in blender.json
                                    overrides) and
                                    the auto camera from sequence.json "camera_track" (blender.json
                                    camera can override form_value / zoom_snapshots / smooth_snapshots,
                                    then the track is computed again here from the stored core positions)
  volume made by a "bands" step     glass shells (Strömgren): shells and levels from the sidecar
  surface, particles                meshes and points of any data, coloured by one of their fields, on top of the
                                    volume or on their own
  volume "vapour", "spray", "logT"  glowing gas with a glowing surface and debris (Planet Impact)
  lines                             field lines on top of a volume (Star Formation's B_lines)

Volumes are read with openvdb; without openvdb, from the .npz copies the pipeline writes when
only ``export.viewer`` is enabled (or when the volume object has ``"npz": true``).

--look: the look (default: blender.json next to OUTPUT_DIR, i.e. Example/<name>/blender.json), the file Blender
        reads too; copied into DIR. What only the page has (title, view buttons, ...) is in its "html" block.
--res:  cells per side of the viewer's cubes (default: 128 for AMR levels, the grid's own size up to 256
        for glass shells, half the grid for Planet Impact).
--update: copy the current viewer.html into built folders (the volumes are not touched; data.json gets the
        Mid and Inner views if it was built before the page had them).

Output: DIR/index.html (a copy of the generic viewer.html, the same page for every dataset)
        DIR/data.json  (what the data is: frames, boxes, quantisation, file names; rebuild, don't edit)
        DIR/blender.json  (the look; edit and reload, every key optional; "Export blender.json" on the page
                       saves one with the current view and settings)
        DIR/data/      (volumes as grayscale PNG mosaics, meshes and field lines as JSON)
Open it through any static web server (GitHub Pages, `python -m http.server` in DIR, or Jupyter:
IFrame("DIR/index.html", "100%", 650)), or as viewer.html?data=DIR/. Opened from disk (file://) the page
asks for the folder, because browsers block reading files next to a local page. --inline writes one
self-contained index.html instead (double-click to open)."""
import base64
import json
import math
import os
import pathlib
import re

import numpy as np
from scipy import ndimage

from .close_views import close_views, gas
from .page import page_html
from .surfaces import add_surfaces, data_box
from ..backend.calculate.camera_path import TRACK_KEYS, read_camera_track
from ..backend.calculate.field_lines import colour_range
from ..backend.export.bands import read_emission_bands
from ..backend.export.h5 import load
from ..backend.export.lines import read_frame
from ..backend.export.manifest import read_sequence_manifest
from ..backend.export.vdb import read_vdb_metadata, read_volume_arrays

b64 = lambda a: base64.b64encode(np.ascontiguousarray(a).tobytes()).decode()


# ---------------------------------------------------------------- encoding

def pack(arr, N, C=8):
    """uint8 volume (planes of N x N) -> grayscale PNG mosaics (C x rows of N x N slices, <= 4 Mpx each).
    PNG because the artifact host serves images (and they compress better than gzip here)."""
    import io
    from PIL import Image
    pl = np.ascontiguousarray(arr).reshape(-1, N, N)
    per = max(C, (4 << 20) // (N * N) // C * C)
    parts = []
    for k in range(0, pl.shape[0], per):
        sub = pl[k:k + per]; R = -(-len(sub) // C)
        m = np.zeros((R * N, C * N), np.uint8)
        for s, img in enumerate(sub):
            m[(s // C) * N:(s // C + 1) * N, (s % C) * N:(s % C + 1) * N] = img
        b = io.BytesIO(); Image.fromarray(m).save(b, "PNG", compress_level=7); parts.append(b.getvalue())
    return dict(parts=parts, per=per, cols=C, planes=pl.shape[0])


def quantise(a, lo, hi):
    return np.clip(np.round((np.asarray(a, np.float64) - lo) / (hi - lo) * 255), 0, 255).astype(np.uint8)


def sample(A, lo, dx, pts):
    """Trilinear sample of grid A ([x, y, z], cell-centred from lo, cell dx) at pts (..., 3) xyz."""
    idx = (pts - lo) / dx - 0.5
    return ndimage.map_coordinates(A, [idx[..., 0], idx[..., 1], idx[..., 2]], order=1, mode="nearest")


def downsample(a, f, how="mean"):
    """Block mean (or max) by an integer factor f per axis."""
    if f <= 1:
        return a
    n = [s // f for s in a.shape[:3]]
    b = a[:n[0] * f, :n[1] * f, :n[2] * f].reshape(n[0], f, n[1], f, n[2], f)
    return b.max(axis=(1, 3, 5)) if how == "max" else b.mean(axis=(1, 3, 5))


def zyx(a):
    """[x, y, z] arrays -> the page's planar [z, y, x] order."""
    return np.ascontiguousarray(np.asarray(a).transpose(2, 1, 0))


# ---------------------------------------------------------------- reading the pipeline output

def object_files(rec, name):
    """Files of one export object in a sequence.json frame (an AMR levels export has one per level)."""
    return [f for f in rec.get("files", []) if re.fullmatch(re.escape(name) + r"(_level_\d+)?", f.split("/")[0])]


def frame_label(rec, extra=""):
    snap, t = rec.get("snapshot_number"), rec.get("time")
    return " · ".join(x for x in (f"snapshot {snap}" if snap is not None else f"frame {rec['frame']}",
                                  f"t = {t:.4g}" if t is not None else "", extra) if x)


def store(out, frame, name, blob, inline):
    """PNG parts of one frame -> files in DIR/data (or data: URLs for --inline)."""
    frame.update(per=blob["per"], cols=blob["cols"], planes=blob["planes"], parts=[])
    for j, png in enumerate(blob["parts"]):
        if inline:
            frame["parts"].append("data:image/png;base64," + base64.b64encode(png).decode())
        else:
            p = f"data/{name}_{j}.png"; (out / p).write_bytes(png); frame["parts"].append(p)


def join_blocks(blocks):
    """[(array, left edge, cell size)] of one snapshot, any number per cell size -> one array per cell size,
    coarse to fine, as [(array, left edge, cell size)]. Snapshots loaded with layout "blocks" have several
    blocks per level and nothing under refined ones: a cell without a block takes the average of the finer
    level, or else the value of the coarser level there."""
    sizes = []
    for _, _, dx in blocks:
        if not any(math.isclose(dx, s, rel_tol=1e-6) for s in sizes):
            sizes.append(dx)
    if len(blocks) == len(sizes):
        return sorted(blocks, key=lambda b: -b[2])
    out, finer = [], None
    for dx in sorted(sizes):                                   # finest first; a level's box also covers the finer ones
        mine = [(A, le) for A, le, d in blocks if math.isclose(d, dx, rel_tol=1e-6)]
        boxes = [(le, le + np.array(A.shape) * dx) for A, le in mine]
        if finer:
            boxes.append((finer[1], finer[1] + np.array(finer[0].shape) * finer[2]))
        first = mine[0][1]
        lo = first + np.floor((np.min([b[0] for b in boxes], axis=0) - first) / dx + 1e-3) * dx
        n = np.ceil((np.max([b[1] for b in boxes], axis=0) - lo) / dx - 1e-3).astype(int)
        full = np.full(n, np.nan, np.float32)
        if finer:                                              # average of the finer cells in each cell
            A, le, d = finer
            at = [np.floor((le[k] + (np.arange(A.shape[k]) + 0.5) * d - lo[k]) / dx).astype(int) for k in range(3)]
            ok = np.isfinite(A)
            idx = np.ravel_multi_index(np.meshgrid(*at, indexing="ij"), n)[ok]
            count = np.bincount(idx, minlength=full.size)
            total = np.bincount(idx, weights=A[ok], minlength=full.size)
            has = count > 0
            full.ravel()[has] = total[has] / count[has]
        for A, le in mine:
            i = np.round((le - lo) / dx).astype(int)
            full[tuple(slice(i[k], i[k] + A.shape[k]) for k in range(3))] = A
        finer = (full, lo, dx)
        out.insert(0, finer)
    for (coarse, cle, cdx), (A, le, dx) in zip([out[0]] + out, out):
        hole = ~np.isfinite(A)
        if hole.any():
            if A is coarse:                                    # nothing coarser: the nearest value
                A[hole] = A[tuple(ndimage.distance_transform_edt(hole, return_distances=False, return_indices=True))][hole]
            else:
                A[hole] = sample(coarse, cle, cdx, le + (np.argwhere(hole) + 0.5) * dx)
    return out


def amr_frame(out_dir, files, N, lo, hi):
    """The levels of one frame (one .vdb per level, or one .vdb with every block) -> uint8 [levels, N, N, N]
    cubes, coarse to fine, their boxes [cx, cy, cz, half], and the box of the data [[x, y, z], [x, y, z]].
    Each level is resampled onto a cube around its box (box-averaged when the cube is coarser); cube cells
    outside the level's data take the coarser cube's values. The coarsest cube has nothing to take there: it
    repeats its edge values, and the page draws nothing outside the data box."""
    blocks = []
    for f in files:
        meta = read_vdb_metadata(os.path.join(out_dir, f))
        grids = [g for g in meta["grids"] if g["field"] == meta["grids"][0]["field"]]
        arrays = read_volume_arrays(os.path.join(out_dir, f), [g["name"] for g in grids])
        blocks += [(arrays[g["name"]], np.array(g["left_edge"]), float(g["cell_size"][0])) for g in grids]
    levels = join_blocks(blocks)
    cubes = []
    for A, le, dx in levels:
        ext = np.array(A.shape) * dx
        c = le + ext / 2; h = max(ext.max() / 2, N / 2 * dx); dxc = 2 * h / N
        t = (np.arange(N) + 0.5) * dxc - h
        X, Y, Z = np.meshgrid(t + c[0], t + c[1], t + c[2], indexing="ij")
        pts = np.stack([X, Y, Z], -1)
        fac = dxc / dx
        G = sample(ndimage.uniform_filter(A, size=int(round(fac))) if fac > 1.01 else A, le, dx, pts)
        if cubes:
            inside = np.all((pts >= le) & (pts <= le + ext), axis=-1)
            co = cubes[-1]
            G = np.where(inside, G, sample(co["G"], co["c"] - co["h"], co["dx"], pts))
        cubes.append(dict(c=c, h=h, dx=dxc, G=G))
    q = np.stack([zyx(quantise(cu["G"], lo, hi)) for cu in cubes])
    boxes = [[*(round(float(x), 5) for x in cu["c"]), round(float(cu["h"]), 5)] for cu in cubes]
    A, le, dx = levels[0]
    data_box = [[round(float(x), 5) for x in e] for e in (le, le + np.array(A.shape) * dx)]
    return q, boxes, data_box, meta["extra"]


def sig(x, n=5):
    """x with n significant digits (any size of box or field strength)."""
    return float(f"{float(x):.{n}g}")


def line_sets(out_dir, manifest, name, frame_index):
    """The field lines of a "lines" export object as data.json "lines" entries, one per set, each with
    "frames" = {viewer frame index: arrays} (points int16 = x/32767 in units of R about "centre", |B|
    float16; float32 where those are too coarse), centre in world units), and the set's |B| colour range over all frames (blender.json overrides)."""
    traced = {}
    for rec in manifest["frames"]:
        fs = object_files(rec, name)
        if fs and rec["frame"] in frame_index:
            traced[frame_index[rec["frame"]]] = read_frame(os.path.join(out_dir, fs[0]))
    if not traced:
        return []
    first = next(iter(traced.values()))
    data = []
    for sname in first["sets"]:
        lo, hi = colour_range(np.concatenate([t["sets"][sname]["bmag"] for t in traced.values() if sname in t["sets"]]))
        frames = {}
        all_logB, all_rscale = [], []
        scale, R = first["scale"], float(first["sets"][sname]["R"])
        smallest = min((float(np.min(t["sets"][sname]["r_scale"])) for t in traced.values()
                        if len(t["sets"].get(sname, {}).get("r_scale", ()))), default=R)
        fine = smallest / R * 32767 < 50                # int16 steps too coarse for the smallest lines
        tiny_or_huge = lo < 1e-3 or hi > 1e4            # outside what float16 holds well
        for i, t in traced.items():
            d = t["sets"].get(sname)
            if d is None:
                continue
            fr_entry = dict(centre=[sig(x, 9) for x in (np.asarray(d["centre"]) + t["shift"]) * scale],
                            points=b64(np.asarray(d["points"]).astype("<f4") if fine else
                                       np.clip(np.round(d["points"] * 32767), -32767, 32767).astype("<i2")),
                            points_dtype="f4" if fine else "i2",
                            bmag=b64(np.asarray(d["bmag"]).astype("<f4" if tiny_or_huge else "<f2")),
                            bmag_dtype="f4" if tiny_or_huge else "f2", offsets=[int(x) for x in d["offsets"]])
            if "ids" in d:       # tracked: the same id is the same line in other frames
                fr_entry["ids"] = [int(x) for x in d["ids"]]
            if "r_scale" in d:
                rs = np.asarray(d["r_scale"], dtype=np.float64) * scale
                fr_entry["r_scale"] = [sig(x) for x in rs]
                all_rscale.append(rs)
            if "logB" in d:
                lb = np.asarray(d["logB"], dtype=np.float64)
                fr_entry["logB"] = [round(float(x), 3) for x in lb]
                all_logB.append(lb)
            frames[str(i)] = fr_entry
        lid = sname.lower()
        entry = dict(id=lid, R=R * scale,
                     bmin=sig(lo), bmax=sig(hi), radius=0.003,
                     files={k: f"data/lines_{lid}_f{int(k):03d}.json" for k in frames}, _frame_arrays=frames)
        if all_logB and all_rscale:
            rs_cat = np.concatenate(all_rscale)
            lr_cat = np.log10(np.maximum(rs_cat, 1e-30))
            lr_lo, lr_hi = float(np.min(lr_cat)), float(np.max(lr_cat))
            if lr_hi <= lr_lo:
                lr_hi = lr_lo + 1.0
            entry["unified"] = True
            entry["logR_range"] = [round(lr_lo, 3), round(lr_hi, 3)]
            entry["r_scale_range"] = [sig(np.min(rs_cat)), sig(np.max(rs_cat))]
        data.append(entry)
    return data


# ---------------------------------------------------------------- the three kinds of viewer

def build_volume(out_dir, manifest, vol, lines, view, out, res, inline):
    """Nested AMR levels (or one grid) with emission bands, auto camera and field lines."""
    N = res or 128
    recs = [r for r in manifest["frames"] if object_files(r, vol)]
    metas = [read_vdb_metadata(os.path.join(out_dir, f)) for r in recs for f in object_files(r, vol)]
    g0 = metas[0]["grids"][0]                          # the page shows the first field; the others have ranges of their own
    others = {g["name"] for m in metas for g in m["grids"] if g["field"] != g0["field"]}
    rng = [r for n, r in (manifest.get("field_ranges") or {}).get(vol, {}).items() if n not in others] or [[0.0, 1.0]]
    lo, hi = min(r[0] for r in rng), max(r[1] for r in rng)
    bands = read_emission_bands(out_dir, vol)
    log = bool(g0.get("log", False))
    # A few near-zero cells (kernel tails) can stretch the range until one 8-bit step is wider than a band:
    # leave out the bottom then, but never the lowest band or the 1 dex the page's slider can shift it down.
    # A field without log is in its own units: the scale is exactly the range of its values.
    if log:
        lo, hi = math.floor(lo), math.ceil(hi)
        lo = max(lo, math.floor(min(hi - 255 * bands["width"], min(bands["levels"]) - 1)))
    if hi <= lo:                       # every value the same: the 8-bit scale still needs a width
        hi = lo + (1 if log else abs(lo) or 1)
    auto_camera = {int(f): c for f, c in ((manifest.get("auto_camera") or {}).get("frames") or {}).items()}
    has_auto = all(r["frame"] in auto_camera for r in recs)
    frames, index, snapshots = [], {}, []
    for i, rec in enumerate(recs):
        files = sorted(object_files(rec, vol), key=lambda f: int((re.findall(r"_level_(\d+)", f) or ["0"])[0]))
        q, boxes, data_box, extra = amr_frame(out_dir, files, N, lo, hi)
        core = (rec.get("facts") or {}).get(vol, {}).get("core") or extra.get("core")
        f = dict(frame=rec["frame"], boxes=boxes, box=data_box, snap=rec.get("snapshot_number"), label=frame_label(rec, f"{len(boxes)} levels"))
        if core:
            f.update(core=[round(float(x), 5) for x in core["position"]], peak=round(float(core["max"]), 3))
        store(out, f, f"f{i:03d}", pack(q, N), inline)
        if has_auto:                   # hand-set cameras have their own distances
            snapshots.append(gas(q, boxes, data_box, lo, hi, log))
        frames.append(f); index[rec["frame"]] = i
        print(f"frame {rec['frame']}: {len(boxes)} levels", flush=True)
    data = dict(astrocanvas_viewer=2, renderer="volume", mode="amr", N=N, maxLevels=max(len(f["boxes"]) for f in frames),
                half=max(abs(x) for f in frames for e in f["box"] for x in e), lo=lo, hi=hi, log=log, frames=frames,
                start=len(frames) - 1 if len(frames) > 1 else 0, bands=bands)
    if g0.get("units"):
        data["units"] = g0["units"]
    if g0.get("field"):
        data["field"] = g0["field"]
    shared = view.get("camera") or {}                  # Blender's "track" camera takes the same three keys
    auto = {k: shared[k] for k in TRACK_KEYS if k in shared}
    auto.update(((view.get("html") or {}).get("camera") or {}).get("auto") or {})
    track = read_camera_track(out_dir, auto)
    if track and len(frames) > 1:
        data["autocam"] = {k: track[k] for k in ("form_value", "zoom_snapshots", "smooth_snapshots", "auto")}
        # a snapshot without a density peak (e.g. still uniform gas) is not on the track: use the nearest one that is
        near = [track["frames"][min(track["frames"], key=lambda f: abs(f - r["frame"]))] for r in recs]
        data["autocam"]["path"] = [t["target"] + [t["progress"]] for t in near]
    if has_auto:
        data["autoview"] = [auto_camera[r["frame"]]["target"] + [auto_camera[r["frame"]]["view"]] for r in recs]
        views = close_views(snapshots)
        if views:
            data["close_views"] = views
    if lines:
        data["lines"] = line_sets(out_dir, manifest, lines, index)
    return data


def build_meshes(out_dir, recs, objects):
    """Surfaces or particles without a volume: an empty cube around them, so the page needs no other case."""
    box = data_box(out_dir, recs, objects)
    centre = [(a + b) / 2 for a, b in zip(*box)]
    size = max(b - a for a, b in zip(*box)) / 2
    empty = pack(np.zeros((2, 2, 2), np.uint8), 2)
    parts = ["data:image/png;base64," + base64.b64encode(p).decode() for p in empty["parts"]]
    frames = [dict(frame=r["frame"], boxes=[[*centre, size]], box=box, snap=r.get("snapshot_number"), label=frame_label(r),
                   per=empty["per"], cols=empty["cols"], planes=empty["planes"], parts=parts) for r in recs]
    return dict(astrocanvas_viewer=2, renderer="volume", mode="amr", N=2, maxLevels=1, empty=True, lo=0, hi=1, log=False,
                half=max(abs(x) for e in box for x in e), frames=frames, start=len(frames) - 1,
                bands=dict(levels=[0.5], width=0.05, cmap="turbo", cmap_range=[0, 1], amplitude=dict(base=0.003, slope=0)))


def shell_range(form, top):
    """Upper end of the 8-bit scale of a shell field (it starts at 0): a bit above the level of a ridge
    form, else the data's maximum (at most 1 for a fraction)."""
    if form.get("mode") == "ridge":
        return round(min(top, max(1.0, 1.5 * form["level"])), 4)
    return round((min(1.0, top) if form["level"] <= 1 else top) or 1.0, 4)


def build_glass(out_dir, manifest, vol, out, res, inline):
    """Glass shells: one channel per band of the "bands" step, from the sidecar's layer list, then one per
    "other" form (both_modes), which the page downloads only when that shell is switched to it."""
    recs = [r for r in manifest["frames"] if object_files(r, vol)]
    frames, layers = [], None
    for i, rec in enumerate(recs):
        path = os.path.join(out_dir, object_files(rec, vol)[0])
        meta = read_vdb_metadata(path); L = meta["extra"]["layers"]
        grids = {g["name"]: g for g in meta["grids"]}
        arr = read_volume_arrays(path, list({g for l in L for g in (l["grid"], l.get("other", l)["grid"])}))
        n = grids[L[0]["grid"]]["dims"][0]; f = max(1, n // res) if res else max(1, n // 256)
        if layers is None:
            layers, channels = [], []                          # channels: (grid, range), the page's order
            for l in L:
                rng = shell_range(l, grids[l["grid"]]["range"][1])
                ion = l["field"].split("_")[0]
                ly = dict(field=l["field"], label=re.sub(r"^([A-Z][a-z]?)([IVX]+)$", r"\1 \2", ion),
                          mode=l.get("mode", "contour"), level=l["level"], width=l["width"], range=rng, log=bool(grids[l["grid"]].get("log", False)))
                if grids[l["grid"]].get("units"):
                    ly["units"] = grids[l["grid"]]["units"]
                layers.append(ly); channels.append((l["grid"], rng))
            for l, ly in zip(L, layers):
                if "other" in l:
                    o = l["other"]; rng = shell_range(o, grids[o["grid"]]["range"][1])
                    ly["other"] = dict(mode=o["mode"], level=o["level"], width=o["width"], range=rng, channel=len(channels))
                    channels.append((o["grid"], rng))
        q = np.stack([zyx(quantise(downsample(arr[g], f), 0, rng)) for g, rng in channels])
        N = q.shape[1]
        fr = dict(frame=rec["frame"], label=frame_label(rec)); store(out, fr, f"f{i:03d}", pack(q, N), inline); frames.append(fr)
        half = max(abs(x) for x in meta["bounds"]["left_edge"] + meta["bounds"]["right_edge"])
    return dict(astrocanvas_viewer=2, renderer="volume", mode="glass", N=N, half=half, layers=layers, frames=frames)


def build_impact(out_dir, manifest, gas, surface, points, out, res, inline):
    """Surface mesh + vapour/spray volume + debris points; the vapour look over time is in blender.json html.impact."""
    recs = [r for r in manifest["frames"] if object_files(r, gas)]
    rng = (manifest.get("field_ranges") or {}).get(gas, {})
    dmax = {k: float(rng[k][1]) or 1.0 for k in ("vapour", "spray")}
    # optional: "rock" (all condensed matter, for the cut face) in the gas file; "body" (share of the impactor) and "iron"
    # (share of iron) on the surface and the particles, for the colour choice
    rock = "rock" in rng
    if rock:
        dmax["rock"] = float(rng["rock"][1]) or 1.0
    theia = rock and "impactor_iron" in rng          # iron that came from the impactor, on the rock's scale
    bodies = iron = False
    share = lambda x: b64(np.clip(np.round(np.asarray(x, np.float64) * 255), 0, 255).astype(np.uint8))
    frames = []
    for i, rec in enumerate(recs):
        path = os.path.join(out_dir, object_files(rec, gas)[0])
        g = read_volume_arrays(path, ["vapour", "spray", "logT"] + ["rock"] * rock + ["impactor_iron"] * theia)
        n = g["vapour"].shape[0]; f = max(1, n // res) if res else 2
        v, s, T = downsample(g["vapour"], f), downsample(g["spray"], f), downsample(g["logT"], f, "max")
        gasT = T[((v + s) > 0) & (T > 0)]          # temperatures where there is gas set the 8-bit range
        tlo, thi = (float(gasT.min()), float(gasT.max())) if gasT.size else (0.0, 1.0)
        thi = max(thi, tlo + 1e-3)
        vol = np.stack([zyx(quantise(np.sqrt(v / dmax["vapour"]), 0, 1)), zyx(quantise(T, tlo, thi)),
                        zyx(quantise(np.sqrt(s / dmax["spray"]), 0, 1))]
                       + ([zyx(quantise(np.sqrt(downsample(g["rock"], f) / dmax["rock"]), 0, 1))] if rock else [])
                       + ([zyx(quantise(np.sqrt(downsample(g["impactor_iron"], f) / dmax["rock"]), 0, 1))] if theia else []))
        N = vol.shape[1]
        mesh = {}
        sf = object_files(rec, surface) if surface else []
        if sf:
            S = next(iter(load(os.path.join(out_dir, sf[0])).values()))[0]
            a = S.attributes or {}
            vtx = np.asarray(S.vertices, np.float32)
            mesh.update(v=b64(vtx), n=b64(np.clip(np.round(np.asarray(S.normals) * 127), -127, 127).astype(np.int8)),
                        t=b64(np.asarray(a.get("logT", np.zeros(len(vtx))), np.float32)),
                        m=b64(np.asarray(a.get("melt", np.zeros(len(vtx))), np.float32)),
                        f=b64(np.asarray(S.faces).astype(np.uint16 if len(vtx) < 65536 else np.uint32)),
                        nv=len(vtx), nf=len(S.faces), big=len(vtx) >= 65536)
            if "body" in a:
                mesh.update(bd=share(a["body"])); bodies = True
            if "iron" in a:
                mesh.update(fe=share(a["iron"])); iron = True
        else:
            mesh.update(v="", n="", t="", m="", f="", nv=0, nf=0, big=False)
        pf = object_files(rec, points) if points else []
        if pf:
            P = next(iter(load(os.path.join(out_dir, pf[0])).values()))[0]
            fields = P.fields or {}
            logT = np.log10(np.maximum(np.asarray(fields["T_K"], np.float64), 1.0)) if "T_K" in fields else \
                np.asarray(fields["logT"] if "logT" in fields else np.zeros(len(P.coordinates)))
            mesh.update(pts=b64(np.asarray(P.coordinates, np.float32)), pt=b64(logT.astype(np.float32)), np=len(P.coordinates))
            if "body" in fields:
                mesh.update(pb=share(fields["body"])); bodies = True
            if "iron" in fields:
                mesh.update(pfe=share(fields["iron"])); iron = True
        else:
            mesh.update(pts="", pt="", np=0)
        fr = dict(frame=rec["frame"], label=f"{(rec.get('time') or 0) / 3600:.2f} h · snapshot {rec.get('snapshot_number')}",
                  hours=round((rec.get("time") or 0) / 3600, 4), tlo=round(tlo, 4), thi=round(thi, 4))
        store(out, fr, f"p{i:04d}", pack(vol, N), inline)
        if inline:
            fr["mesh"] = json.dumps(mesh)
        else:
            fr["mesh"] = f"data/mesh_{i:04d}.json"; (out / fr["mesh"]).write_text(json.dumps(mesh))
        frames.append(fr)
        print(f"frame {rec['frame']}", flush=True)
    meta = read_vdb_metadata(os.path.join(out_dir, object_files(recs[0], gas)[0]))
    half = max(abs(x) for x in meta["bounds"]["left_edge"] + meta["bounds"]["right_edge"])
    return dict(astrocanvas_viewer=2, renderer="impact", N=N, half=half, dmax=dmax, bodies=bodies, iron=iron, theia=theia, frames=frames)


# ---------------------------------------------------------------- folder

def dump_view(view):
    """blender.json text: indented, but short number lists kept on one line so it is easy to edit."""
    txt = json.dumps(view, indent=2, ensure_ascii=False)
    return re.sub(r"\[\s*([-\d.eE,\s]+?)\s*\]", lambda m: "[" + ", ".join(x.strip() for x in m.group(1).split(",")) + "]", txt) + "\n"


def write_folder(out, data, view, inline=False):
    """DIR/index.html (a copy of the generic viewer.html) + DIR/data.json + DIR/blender.json (+ data/ files).
    inline=True: one self-contained index.html instead (data, settings and PNGs embedded)."""
    out = pathlib.Path(out); out.mkdir(parents=True, exist_ok=True)
    data = json.loads(json.dumps(data))
    for s in data.get("lines", []):
        fa = s.pop("_frame_arrays", None)
        if fa is None:
            continue
        if inline:
            s["frames"] = fa; s.pop("files", None)
        else:
            (out / "data").mkdir(exist_ok=True)
            for k, v in fa.items():
                (out / s["files"][k]).write_text(json.dumps(v))
    html = page_html()
    if inline:
        blob = json.dumps(dict(data=data, view=view)).replace("</", "<\\/")
        html = html.replace("<script>\n'use strict';", f"<script>window.ASTROCANVAS_INLINE = {blob};</script>\n<script>\n'use strict';", 1)
        for f in ("data.json", "blender.json"):
            if (out / f).exists():
                (out / f).unlink()
    else:
        (out / "data.json").write_text(json.dumps(data))
        if view:
            (out / "blender.json").write_text(dump_view(view))
        elif (out / "blender.json").exists():        # the look of an earlier build
            (out / "blender.json").unlink()
    (out / "index.html").write_text(html, encoding="utf-8")
    return out / "index.html"


def build(out_dir, out, look_path=None, res=None, inline=False, every=1):
    """Viewer folder `out` for the pipeline output `out_dir` (see the module docstring), with every
    `every`-th exported snapshot, starting from the first."""
    out_dir, out = str(out_dir), pathlib.Path(out)
    manifest = read_sequence_manifest(out_dir, required=True)
    if look_path and not os.path.exists(look_path):
        raise SystemExit(f"{look_path} not found")
    look_path = look_path or os.path.join(os.path.dirname(os.path.abspath(out_dir)), "blender.json")
    look = json.loads(pathlib.Path(look_path).read_text()) if os.path.exists(look_path) else {}
    if out.exists():                       # old data files of an earlier build
        for f in (out / "data").glob("*") if (out / "data").exists() else []:
            f.unlink()
    (out / "data").mkdir(parents=True, exist_ok=True)
    by_type = {}
    for o in manifest.get("objects") or []:
        by_type.setdefault(o["type"], []).append(o["name"])
    vols, lines = by_type.get("volume", []), by_type.get("lines", [None])[0]
    meshes = [(name, kind) for kind in ("surface", "particles") for name in by_type.get(kind, [])]
    if not vols:
        if not meshes:
            raise SystemExit(f"{out_dir}: the viewer needs a volume, surface or particles export object")
        recs = [r for r in manifest["frames"] if any(object_files(r, name) for name, _ in meshes)][::every]
        if not recs:
            raise SystemExit(f"{out_dir}: no snapshot has a surface or particles")
        data = build_meshes(out_dir, recs, meshes)
        add_surfaces(data, out_dir, recs, meshes, look, out, inline)
        data["title"] = manifest.get("object_name", "AstroCanvas viewer").replace("_", " ")
        return write_folder(out, data, look, inline)
    vol = vols[0]
    manifest = dict(manifest, frames=[r for r in manifest["frames"] if object_files(r, vol)][::every])
    first = next(r for r in manifest["frames"] if object_files(r, vol))
    meta = read_vdb_metadata(os.path.join(out_dir, object_files(first, vol)[0]))
    extra = meta["extra"]
    if meshes and {"vapour", "spray", "logT"} <= {g["name"] for g in meta["grids"]}:
        data = build_impact(out_dir, manifest, vol, (by_type.get("surface") or [None])[0],
                            (by_type.get("particles") or [None])[0], out, res, inline)
    elif extra.get("layout") == "glass_bands":
        data = build_glass(out_dir, manifest, vol, out, res, inline)
        if meshes:
            print("glass shells are drawn without the surface and particles objects")
    else:
        data = build_volume(out_dir, manifest, vol, lines, look, out, res, inline)
        add_surfaces(data, out_dir, manifest["frames"], meshes, look, out, inline)
    data["title"] = manifest.get("object_name", "AstroCanvas viewer").replace("_", " ")   # html.title wins
    return write_folder(out, data, look, inline)


def update_folder(out):
    """Refresh a built viewer folder to the current viewer.html. The data stays as it is."""
    out = pathlib.Path(out)
    (out / "index.html").write_text(page_html(), encoding="utf-8")
    return out / "index.html"
