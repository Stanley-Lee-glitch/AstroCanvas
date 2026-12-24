"""Build the interactive WebGL viewer (HTML) of a pipeline output. No Blender needed.

  python Viewer/make_viewer.py OUTPUT_DIR --out DIR [--look BLENDER.json] [--res N] [--inline]
  python Viewer/make_viewer.py update DIR ...

Or enable ``"viewer": {"enabled": true, "dir": "Viewer"}`` under ``export`` in ``pipeline.json``
so ``astrocanvas run pipeline.json`` builds the viewer automatically at the end of the run.

OUTPUT_DIR is the folder `astrocanvas run pipeline.json` wrote (Output/, or Viewer_work/ after a viewer-only run): sequence.json plus one folder per export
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
  volume + surface + particles      surface mesh, vapour/spray volume and debris (Planet Impact)
  lines                             field lines on top of a volume (Star Formation's B_lines)

Volumes are read with openvdb; without openvdb, from the .npz copies the pipeline writes when
only ``export.viewer`` is enabled (or when the volume object has ``"npz": true``).

--look: the look (default: blender.json next to OUTPUT_DIR, i.e. Example/<name>/blender.json), the file Blender
        reads too; copied into DIR. What only the page has (title, view buttons, ...) is in its "html" block.
--res:  cells per side of the viewer's cubes (default: 128 for AMR levels, the grid's own size up to 256
        for glass shells, half the grid for Planet Impact).
update: copy the current viewer.html into built folders (the volumes are not touched; data.json gets the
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
import argparse
import base64
import html as _html
import json
import math
import os
import pathlib
import re
import tempfile

import numpy as np
from scipy import ndimage

from .close_views import add_close_views, close_views, gas
from .vdb import (
    data_bounds,
    space_transform,
    prepare_values,
    read_emission_bands,
    read_sequence_manifest,
    log_floor,
    read_vdb_metadata,
    read_volume_arrays,
    write_sequence_manifest,
    write_volume,
)
from ..calculate.auto_camera import sequence_auto_camera, volume_ladder
from ..calculate.camera_path import TRACK_KEYS, read_camera_track

VIEWER_HTML = pathlib.Path(__file__).resolve().parents[2] / "Viewer" / "viewer.html"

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
    from .lines import read_frame, colour_range
    traced = {}
    for rec in manifest["frames"]:
        fs = object_files(rec, name)
        if fs and rec["frame"] in frame_index:
            traced[frame_index[rec["frame"]]] = read_frame(os.path.join(out_dir, fs[0]))
    if not traced:
        return [], []
    first = next(iter(traced.values()))
    data, view = [], []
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
            hist_counts, _ = np.histogram(lr_cat, bins=64, range=(lr_lo, lr_hi))
            entry["unified"] = True
            entry["logR_range"] = [round(lr_lo, 3), round(lr_hi, 3)]
            entry["r_scale_range"] = [sig(np.min(rs_cat)), sig(np.max(rs_cat))]
        data.append(entry)
        view.append(dict(id=lid, name=sname, bmin=sig(lo), bmax=sig(hi), radius=0.003))
    return data, view


# ---------------------------------------------------------------- the three kinds of viewer

def build_volume(out_dir, manifest, vol, lines, view, out, res, inline):
    """Nested AMR levels (or one grid) with emission bands, auto camera and field lines."""
    N = res or 128
    recs = [r for r in manifest["frames"] if object_files(r, vol)]
    rng = list((manifest.get("field_ranges") or {}).get(vol, {}).values()) or [[0.0, 1.0]]
    lo, hi = math.floor(min(r[0] for r in rng)), math.ceil(max(r[1] for r in rng))
    bands = read_emission_bands(out_dir, vol)
    # A few near-zero cells (kernel tails) can stretch the range until one 8-bit step is wider than a band:
    # leave out the bottom then, but never the lowest band or the 1 dex the page's slider can shift it down.
    lo = max(lo, math.floor(min(hi - 255 * bands["width"], min(bands["levels"]) - 1)))
    if hi <= lo:                       # every value the same whole number: the 8-bit scale still needs a width
        hi = lo + 1
    first_meta = read_vdb_metadata(os.path.join(out_dir, object_files(recs[0], vol)[0]))
    g0 = first_meta["grids"][0]
    log = bool(g0.get("log", False))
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
    data = dict(astrovis_viewer=2, renderer="volume", mode="amr", N=N, maxLevels=max(len(f["boxes"]) for f in frames),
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
        data["lines"], defaults = line_sets(out_dir, manifest, lines, index)
        given = {v.get("id"): v for v in view.get("lines", [])}
        view["lines"] = [dict(d, **given.get(d["id"], {})) for d in defaults]
        view.setdefault("lines_visible", True)
    return data


def shell_range(form, top):
    """Upper end of the 8-bit scale of a shell field (it starts at 0): a bit above the level of a ridge
    form, else the data's maximum (at most 1 for a fraction)."""
    if form.get("mode") == "ridge":
        return round(min(top, max(1.0, 1.5 * form["level"])), 4)
    return round((min(1.0, top) if form["level"] <= 1 else top) or 1.0, 4)


def build_glass(out_dir, manifest, vol, view, out, res, inline):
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
    return dict(astrovis_viewer=2, renderer="volume", mode="glass", N=N, half=half, layers=layers, frames=frames)


def build_impact(out_dir, manifest, gas, surface, points, view, out, res, inline):
    """Surface mesh + vapour/spray volume + debris points; the vapour look over time is in blender.json html.impact."""
    from .h5 import load
    recs = [r for r in manifest["frames"] if object_files(r, gas)]
    rng = (manifest.get("field_ranges") or {}).get(gas, {})
    dmax = {k: float(rng[k][1]) or 1.0 for k in ("vapour", "spray")}
    frames = []
    for i, rec in enumerate(recs):
        path = os.path.join(out_dir, object_files(rec, gas)[0])
        g = read_volume_arrays(path, ["vapour", "spray", "logT"])
        n = g["vapour"].shape[0]; f = max(1, n // res) if res else 2
        v, s, T = downsample(g["vapour"], f), downsample(g["spray"], f), downsample(g["logT"], f, "max")
        gasT = T[((v + s) > 0) & (T > 0)]          # temperatures where there is gas set the 8-bit range
        tlo, thi = (float(gasT.min()), float(gasT.max())) if gasT.size else (0.0, 1.0)
        thi = max(thi, tlo + 1e-3)
        vol = np.stack([zyx(quantise(np.sqrt(v / dmax["vapour"]), 0, 1)), zyx(quantise(T, tlo, thi)),
                        zyx(quantise(np.sqrt(s / dmax["spray"]), 0, 1))])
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
        else:
            mesh.update(v="", n="", t="", m="", f="", nv=0, nf=0, big=False)
        pf = object_files(rec, points) if points else []
        if pf:
            P = next(iter(load(os.path.join(out_dir, pf[0])).values()))[0]
            fields = P.fields or {}
            logT = np.log10(np.maximum(np.asarray(fields["T_K"], np.float64), 1.0)) if "T_K" in fields else \
                np.asarray(fields.get("logT", np.zeros(len(P.coordinates))))
            mesh.update(pts=b64(np.asarray(P.coordinates, np.float32)), pt=b64(logT.astype(np.float32)), np=len(P.coordinates))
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
    return dict(astrovis_viewer=2, renderer="impact", N=N, half=half, dmax=dmax, frames=frames)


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
    html = VIEWER_HTML.read_text()
    if inline:
        blob = json.dumps(dict(data=data, view=view)).replace("</", "<\\/")
        html = html.replace("<script>\n'use strict';", f"<script>window.ASTROVIS_INLINE = {blob};</script>\n<script>\n'use strict';", 1)
        for f in ("data.json", "view.json", "blender.json"):
            if (out / f).exists():
                (out / f).unlink()
    else:
        (out / "data.json").write_text(json.dumps(data))
        for f in ("view.json", "blender.json"):      # the look of an earlier build
            if (out / f).exists():
                (out / f).unlink()
        if view:
            (out / "blender.json").write_text(dump_view(view))
    (out / "index.html").write_text(html)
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
    view = json.loads(json.dumps(look))
    if out.exists():                       # old data files of an earlier build
        for f in (out / "data").glob("*") if (out / "data").exists() else []:
            f.unlink()
    (out / "data").mkdir(parents=True, exist_ok=True)
    by_type = {}
    for o in manifest.get("objects") or []:
        by_type.setdefault(o["type"], []).append(o["name"])
    vols, lines = by_type.get("volume", []), by_type.get("lines", [None])[0]
    if not vols:
        raise SystemExit(f"{out_dir}: the viewer needs a volume export object")
    vol = vols[0]
    manifest = dict(manifest, frames=[r for r in manifest["frames"] if object_files(r, vol)][::every])
    first = next(r for r in manifest["frames"] if object_files(r, vol))
    extra = read_vdb_metadata(os.path.join(out_dir, object_files(first, vol)[0]))["extra"]
    if by_type.get("surface") or by_type.get("particles"):
        data = build_impact(out_dir, manifest, vol, (by_type.get("surface") or [None])[0],
                            (by_type.get("particles") or [None])[0], view, out, res, inline)
    elif extra.get("layout") == "glass_bands":
        data = build_glass(out_dir, manifest, vol, view, out, res, inline)
    else:
        data = build_volume(out_dir, manifest, vol, lines, view, out, res, inline)
    data["title"] = manifest.get("object_name", "AstroCanvas viewer").replace("_", " ")   # html.title wins
    return write_folder(out, data, look, inline)


def update_folder(out):
    """Refresh a built viewer folder to the current viewer.html. The data stays as it is; a folder built before
    the page had automatic Mid and Inner views gets them in data.json."""
    out = pathlib.Path(out)
    if (out / "data.json").is_file():
        add_close_views(out)
    (out / "index.html").write_text(VIEWER_HTML.read_text())
    return out / "index.html"


def _volume_distribution(vol_data, fname, log):
    """Summary distribution (min, max, 1st percentile) of `fname` after optional log10."""
    if hasattr(vol_data, "levels"):
        raw = [b.fields[fname] for lvl in vol_data.levels.values() for b in lvl.blocks if fname in b.fields]
    else:
        raw = [vol_data.fields[fname]]
    floor = log_floor(raw) if log else None
    if log and floor is None:
        raise ValueError(f"{fname!r} has no positive values, so it has no logarithm to show; use log=False.")
    arrays = [prepare_values(a, log=log, floor=floor).ravel() for a in raw]
    vals = np.concatenate(arrays) if len(arrays) > 1 else arrays[0]
    lo, hi = float(vals.min()), float(vals.max())
    return {
        "field": fname,
        "log": bool(log),
        "min": lo,
        "max": hi,
        "percentiles": {"1": float(np.percentile(vals, 1))},
    }


def view(ds, field=None, vtype="gas", ptype="gas", layout="auto", res=128, log=True, height=600, out=None,
         center=None, size=None):
    """
    Build an interactive 3D WebGL viewer for a ``yt`` dataset in one line (no ``openvdb`` needed).

    Auto-detects grid/AMR volume datasets vs SPH/particle datasets, writes a single frame as
    ``.npz`` + ``.vdb.json`` into a temporary directory (centred and scaled to ``[-50, 50]``), and
    compiles a self-contained inline HTML viewer.

    Parameters
    ----------
    ds : yt Dataset
        Loaded ``yt`` dataset (AMR/grid or SPH/particles).
    field : str, optional
        Field to render (default: ``"density"``).
    vtype : str
        Volume field type for grid/AMR datasets (default: ``"gas"``).
    ptype : str
        Particle type for SPH datasets (default: ``"gas"``).
    layout : str
        AMR loading layout passed to ``load_volume`` (default: ``"auto"``).
    res : int
        Resolution per side of the viewer cubes / SPH grid (default: ``128``).
    log : bool
        Apply ``log10`` scaling to field values (default: ``True``).
    height : int
        Iframe height in pixels when displaying inline in Jupyter (default: ``600``).
    out : str or pathlib.Path, optional
        If given, write a self-contained HTML file to this path and return it.
    center : array-like of 3 floats, optional
        Centre of the cropped region in simulation code units (requires ``size``). When ``size`` is
        given without ``center``, defaults to the mass-weighted particle centre (SPH) or domain
        centre (AMR/grid).
    size : float or array-like of 3 floats, optional
        Side length(s) of the cropped box in simulation code units (scalar for SPH).

    Returns
    -------
    pathlib.Path
        When ``out`` is given (the written HTML file path).
    IPython.display.HTML
        When ``out`` is None and ``IPython.display`` is available (an ``<iframe>`` with ``srcdoc``
        and ``.html`` holding the raw self-contained HTML string).
    str
        Otherwise, the raw self-contained HTML string.
    """
    if center is not None and size is None:
        raise ValueError("center requires size to be specified.")

    fname = field or "density"
    is_sph = bool(getattr(ds, "_sph_ptypes", ())) or not hasattr(ds.index, "grids")
    if is_sph:
        from ..load.particle_data import load_particles
        from ..calculate.sph_to_grid import sph_to_grid
        pfields = None if fname == "density" else [fname]
        pdata = load_particles(ds, ptype=ptype, fields=pfields)
        if size is not None:
            from ..calculate.field_ops import crop_particles
            if center is None:
                masses = np.asarray(pdata.masses, dtype=np.float64)
                coords = np.asarray(pdata.coordinates, dtype=np.float64)
                if coords.size and np.any(masses > 0):
                    c = np.average(coords, axis=0, weights=masses)
                elif coords.size:
                    c = coords.mean(axis=0)
                else:
                    c = np.zeros(3, dtype=np.float64)
            else:
                c = np.asarray(center, dtype=np.float64)
            pdata = crop_particles(pdata, {"center": c, "size": float(size)})
        vol_data = sph_to_grid(pdata, fields=[fname], res=res)
    else:
        from ..load.volume_data import load_volume
        region = None
        if size is not None:
            if center is None:
                c = np.asarray(ds.domain_center.v, dtype=np.float64)
            else:
                c = np.asarray(center, dtype=np.float64)
            half = np.broadcast_to(np.asarray(size, dtype=np.float64) / 2.0, (3,))
            region = ds.box(c - half, c + half)
        vol_data = load_volume(ds, vtype=vtype, fields=[fname], layout=layout, region=region)

    dist = _volume_distribution(vol_data, fname, log)
    lo, hi = dist["min"], dist["max"]
    if not hi > lo:
        hi = lo + 1.0
    obj_name = re.sub(r"[^\w-]+", "_", str(getattr(ds, "basename", None) or "volume")).strip("_") or "volume"

    with tempfile.TemporaryDirectory(prefix="astrocanvas_view_") as tmp:
        data_dir = os.path.join(tmp, "Output")
        viewer_dir = os.path.join(tmp, "Viewer")
        sidecars = write_volume(
            vol_data,
            stream=os.path.join(data_dir, obj_name),
            frame=0,
            fields=[fname],
            log=log,
            space={"center": True, "fit": 100.0},
            vdb_file=False,
            npz=True,
            object_name=obj_name,
            extra={"distribution": dist},
        )
        rel_files = [os.path.relpath(s[:-len(".json")], data_dir).replace("\\", "/") for s in sidecars]
        t_val = getattr(ds, "current_time", 0.0)
        try:
            t_val = float(t_val.to_value()) if hasattr(t_val, "to_value") else float(t_val)
        except Exception:
            t_val = 0.0
        manifest = {
            "astrovis_sequence": 2,
            "object_name": obj_name,
            "objects": [{"name": obj_name, "type": "volume", "kind": "volume"}],
            "field_ranges": {obj_name: {fname: [lo, hi]}},
            "frames": [{
                "frame": 0,
                "snapshot_number": 0,
                "time": t_val,
                "files": rel_files,
            }],
        }
        s, shift = space_transform(*data_bounds(vol_data), {"center": True, "fit": 100.0})
        focus = volume_ladder(vol_data, fname, s, shift)
        if focus:
            manifest["frames"][0]["facts"] = {obj_name: {"focus": focus}}
            manifest["auto_camera"] = sequence_auto_camera(manifest)
        write_sequence_manifest(data_dir, manifest)
        index_path = build(data_dir, viewer_dir, res=res, inline=True)
        html_text = index_path.read_text(encoding="utf-8")

    if out is not None:
        out_path = pathlib.Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html_text, encoding="utf-8")
        return out_path

    try:
        from IPython.display import HTML
    except ImportError:
        return html_text

    iframe = (
        f'<iframe srcdoc="{_html.escape(html_text, quote=True)}" '
        f'style="width:100%;height:{int(height)}px;border:0"></iframe>'
    )
    widget = HTML(iframe)
    widget.html = html_text
    return widget


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="OUTPUT_DIR, or: update DIR ...")
    ap.add_argument("--out", help="viewer folder to write")
    ap.add_argument("--look", help="blender.json with the look (default: blender.json next to OUTPUT_DIR)")
    ap.add_argument("--res", type=int, help="cells per side of the viewer's cubes")
    ap.add_argument("--every", type=int, default=1, help="only every N-th snapshot (default 1: all)")
    ap.add_argument("--inline", action="store_true", help="one self-contained index.html")
    a = ap.parse_args(argv)
    if a.every < 1:
        ap.error("--every must be 1 or more")
    if a.inputs[0] == "update":
        for d in a.inputs[1:]:
            print("updated", update_folder(d))
    else:
        if not a.out:
            ap.error("--out DIR is needed")
        p = build(a.inputs[0], a.out, a.look, a.res, a.inline, a.every)
        print("wrote", p, os.path.getsize(p) / 1e6, "MB")
