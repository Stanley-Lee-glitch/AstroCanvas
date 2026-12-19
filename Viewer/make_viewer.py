"""Build interactive WebGL viewers (HTML) for the AstroCanvas examples. No Blender needed.

  python make_viewer.py sf  <athdf files...> --out DIR [--inline] [--lines NAME:lines.npz:R:Bmin:Bmax:radius ...]
                            [--bfield [athdf files with Bcc1-3 ...]]
  python make_viewer.py strom <band .npz from build_stromgren.py> --out DIR [--inline]
  python make_viewer.py camera <built DIR> [--form-value 3.3 --zoom-snapshots 40]
  python make_viewer.py bfield <built sf DIR> <athdf files with Bcc1-3 (+ vel1-3) ...> [--crossfade]
  python make_viewer.py update <built DIR ...>

sf    : Athena++ AMR snapshots (one or many: many = animation with play/scrub). --lines adds magnetic
        field-line sets traced with the field-line tool (points in units of R, R in code units).
        Animations get an automatic camera (on by default in the page): it frames the whole cloud,
        flies in once the peak log10 density reaches --form-value and follows the collapsing core,
        the same path as the Blender example's VIEW=track (backend/calculate/camera_path.py).
camera: recompute that camera path in an already built sf viewer and refresh its page from viewer.html
        (no snapshots needed; peaks are read back from the data PNGs).
bfield: add animated magnetic field lines to an already built sf viewer: Cloud/Core/Disk line sets
        (backend/calculate/field_lines.py). Tracked by default: each line's seed is carried with the gas velocity
        from snapshot to snapshot, so the same lines are followed and the page moves them smoothly in
        between (files need Bcc1-3 and vel1-3; DIR/data/lines_accuracy.json says how well each gap went).
        --crossfade: the older way, independent lines per snapshot cross-faded (Bcc1-3 only).
strom : glass-band ion shells, colours/tone from Example/Stromgren_Ionization_Front/blender.json (objects.shells).
update: copy the current generic viewer.html into built folders (old pages with baked settings are
        converted to data.json + view.json; data files are not touched).
Output: DIR/index.html (a copy of the generic viewer.html, the same page for every dataset)
        DIR/data.json  (what the data is: frames, boxes, quantisation, file names; rebuild, don't edit)
        DIR/view.json  (title, colours, bands, shells, tone, camera; edit and reload, every key optional)
        DIR/data/      (volumes as grayscale PNG mosaics, field lines as JSON)
Open it through any static web server (GitHub Pages, `python -m http.server` in DIR, or Jupyter:
IFrame("DIR/index.html", "100%", 650)), or as viewer.html?data=DIR/. Opened from disk (file://) the page
asks for the folder, because browsers block reading files next to a local page. --inline writes one
self-contained index.html instead (double-click to open)."""
import argparse, base64, gzip, json, os, pathlib, re, sys
import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from backend.calculate.camera_path import auto_camera_path

# Line sets of the Star Formation viewer: name, radius R (code units), centre, flux seeds,
# extra seeds in dense gas (fraction), minimum line separation (x R). Matches the snapshot-100 v2 look.
STAR_FORMATION_SETS = (
    ("Cloud", 0.25, "origin", 35, 0.3, 0.10),
    ("Core", 0.03, "core", 35, 0.3, 0.10),
    ("Disk", 0.006, "core", 30, 0.5, 0.10),
)

def pack(arr, N, C=8):
    """uint8 volume -> list of grayscale PNG mosaics (C x rows of N x N slices, <= 4 Mpx each).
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

VIEW_KEYS_HELP = ("view.json holds the look and camera; every key is optional (automatic defaults in viewer.html). "
                  "Edit it and reload the page. data.json describes the data; rebuild it instead of editing.")


def split_meta(meta, title="", sub="", note="", search="", fov=None):
    """Old single META dict + page texts -> (data, view) for the generic page.
    data.json: what the data is (frames, boxes, quantisation, file names). view.json: how it looks."""
    meta = json.loads(json.dumps(meta)); view = dict(_help=VIEW_KEYS_HELP, title=title, subtitle=sub, note=note, description=search)
    cam = {}
    if fov is not None: cam["fov"] = float(fov)
    if meta.get("renderer") == "impact" or "dmax" in meta:
        data = dict(astrovis_viewer=1, renderer="impact", **{k: meta[k] for k in ("N", "half", "dmax", "tlo", "thi", "frames")})
        view["theme"] = "ember"
        view["impact"] = meta.get("look_defaults", dict(t_range=[3.25, 4.1], point_radius=0.04))
        cam.update(meta.get("camera_defaults", dict(views={"Default": 90, "Close": 45, "Wide": 170}, elevation=55, azimuth=-90,
                                                     distance=90, zoom_limits=[2, 600])))
        view["camera"] = cam
        return data, view
    data = dict(astrovis_viewer=1, renderer="volume")
    for k in ("mode", "N", "maxLevels", "half", "lo", "hi", "frames", "start", "autocam"):
        if k in meta: data[k] = meta[k]
    cam.update(direction=meta["camdir"], views=meta["views"])
    if meta.get("coreViews"): cam["follow_views"] = meta["coreViews"]
    if "autocam" in meta:
        cam["auto"] = dict(form_value=meta["autocam"]["form_value"], zoom_snapshots=meta["autocam"]["zoom_snapshots"],
                           _help="The path itself is precomputed in data.json; change these with `make_viewer.py camera DIR`.")
    view["camera"] = cam
    if meta.get("mode") == "glass":
        data["layers"] = [{k: l[k] for k in ("field", "label", "level", "width", "range") if k in l} for l in meta["layers"]]
        view["shells"] = [{k: l[k] for k in ("field", "label", "color", "gain", "fade_faces") if k in l} for l in meta["layers"]]
        view["tone"] = meta["tone"]; view["fade"] = meta["fade"]
    else:
        b = meta["bands"]
        if "levels" in b:        # emission_bands from the backend sidecar: data, read by viewer.html
            data["bands"] = b
        else:                    # old baked pages
            view["bands"] = dict(centers=b["centers"], cmap_range=[b["vmin"], b["vmax"]], base=b["base"],
                                 width=b.get("width", 0.09), slope=b.get("slope", 0.55))
    if meta.get("lines"):
        data["lines"], view["lines"] = [], []
        for i, s in enumerate(meta["lines"]):
            lid = s.get("id") or re.sub(r"[^a-z0-9]+", "_", s["name"].lower()).strip("_") or f"lines{i}"
            if "frames" in s:        # animated (--bfield): one file per traced frame
                fr = {str(k): v for k, v in s["frames"].items()}
                data["lines"].append(dict(id=lid, R=s["R"], files={k: f"data/lines_{lid}_f{int(k):03d}.json" for k in fr},
                                          _frame_arrays=fr))
            else:
                data["lines"].append(dict(id=lid, R=s["R"], src=f"data/lines_{lid}.json",
                                          _arrays={k: s[k] for k in ("points", "bmag", "offsets")}))
            view["lines"].append(dict(id=lid, name=s["name"], bmin=s["bmin"], bmax=s["bmax"], radius=s["radius"]))
        view["lines_visible"] = True       # page opens with the field lines shown (checkbox / B key / ?bfield=0|1)
    return data, view


def dump_view(view):
    """view.json text: indented, but short number lists kept on one line so it is easy to edit."""
    txt = json.dumps(view, indent=2, ensure_ascii=False)
    return re.sub(r"\[\s*([-\d.eE,\s]+?)\s*\]", lambda m: "[" + ", ".join(x.strip() for x in m.group(1).split(",")) + "]", txt) + "\n"


def write_folder(out, data, view, inline=False):
    """DIR/index.html (a copy of the generic viewer.html) + DIR/data.json + DIR/view.json (+ data/ files).
    inline=True: one self-contained index.html instead (data, settings and PNGs embedded)."""
    out = pathlib.Path(out); out.mkdir(parents=True, exist_ok=True)
    data = json.loads(json.dumps(data))
    for s in data.get("lines", []):
        fa = s.pop("_frame_arrays", None)
        if fa is not None:
            if inline: s["frames"] = fa; s.pop("files", None)
            else:
                (out / "data").mkdir(exist_ok=True)
                for k, v in fa.items(): (out / s["files"][k]).write_text(json.dumps(v))
        arrays = s.pop("_arrays", None)
        if arrays is None: continue
        if inline: s.update(arrays); s.pop("src", None)
        else:
            (out / "data").mkdir(exist_ok=True); (out / s["src"]).write_text(json.dumps(arrays))
    html = (HERE / "viewer.html").read_text()
    if inline:
        blob = json.dumps(dict(data=data, view=view)).replace("</", "<\\/")
        html = html.replace("<script>\n'use strict';", f"<script>window.ASTROVIS_INLINE = {blob};</script>\n<script>\n'use strict';", 1)
        for f in ("data.json", "view.json"):
            if (out / f).exists(): (out / f).unlink()
    else:
        (out / "data.json").write_text(json.dumps(data))
        (out / "view.json").write_text(dump_view(view))
    (out / "index.html").write_text(html)
    return out / "index.html"


def write(meta, blobs, out, inline, title, sub, note, search, fov):
    out = pathlib.Path(out); out.mkdir(parents=True, exist_ok=True)
    for i, (f, b) in enumerate(zip(meta["frames"], blobs)):
        f.update(per=b["per"], cols=b["cols"], planes=b["planes"], parts=[])
        for j, png in enumerate(b["parts"]):
            if inline:
                f["parts"].append("data:image/png;base64," + base64.b64encode(png).decode())
            else:
                (out / "data").mkdir(exist_ok=True)
                name = f"data/f{i:03d}_{j}.png"; (out / name).write_bytes(png); f["parts"].append(name)
        f["bytes"] = sum(len(x) for x in b["parts"])
    data, view = split_meta(meta, title, sub, note, search, fov)
    return write_folder(out, data, view, inline)


def read_folder(out):
    """(data, view) of a built viewer folder: data.json + view.json, or an old page with META baked into
    index.html (built before the generic page), whose settings are split out the same way."""
    out = pathlib.Path(out)
    if (out / "data.json").exists():
        view = json.loads((out / "view.json").read_text()) if (out / "view.json").exists() else {}
        data = json.loads((out / "data.json").read_text())
        for s in data.get("lines", []):
            if "src" in s and "_arrays" not in s and "points" not in s:
                s["_arrays"] = json.loads((out / s["src"]).read_text())
            if "files" in s and "_frame_arrays" not in s:
                s["_frame_arrays"] = {k: json.loads((out / v).read_text()) for k, v in s["files"].items()}
        return data, view
    page = (out / "index.html").read_text()
    m = re.search(r"^const META = (\{.*\});$", page, re.M)
    if not m: raise SystemExit(f"{out}: no data.json and no baked META in index.html")
    meta = json.loads(m.group(1))
    get = lambda pat, d="": (re.search(pat, page, re.S).group(1) if re.search(pat, page, re.S) else d)
    fov = get(r'id="fov" type="range" min="\d+" max="\d+" step="1" value="([\d.]+)"', None)
    return split_meta(meta, get(r"<title>(.*?)</title>"), get(r'<div id="sub">(.*?)</div>'), get(r'<p class="note">(.*?)</p>'),
                      get(r'<meta name="claude:search" content="(.*?)">'), fov)


def update_folder(out):
    """Refresh a built viewer folder to the current generic page: index.html replaced by viewer.html,
    old baked pages converted to data.json + view.json. Data files are not touched."""
    data, view = read_folder(out)
    return write_folder(out, data, view)


def add_auto_camera(meta, form_value=3.3, zoom_snapshots=40.0, smooth_snapshots=2.0):
    """META["autocam"]: per-frame [x, y, z, distance] from the shared core-tracking path, using the same
    settings as Star_Formation_Blender.py (FORM_VALUE, ZOOM_SNAPSHOTS), converted to viewer frames."""
    fr = meta["frames"]
    if len(fr) < 2 or any("peak" not in f or "core" not in f for f in fr):
        meta.pop("autocam", None); return meta
    snaps = [f.get("snap", i) for i, f in enumerate(fr)]
    step = max(1, (snaps[-1] - snaps[0]) / (len(snaps) - 1))       # snapshots per viewer frame
    v = meta["views"]
    path = auto_camera_path({i: dict(position=f["core"], max=f["peak"]) for i, f in enumerate(fr)},
                            far=v["full"], near=v["inner"], form_value=form_value,
                            zoom_frames=max(1, round(zoom_snapshots / step)), smooth=smooth_snapshots / step)
    meta["autocam"] = dict(form_value=form_value, zoom_snapshots=zoom_snapshots,
                           path=[[round(x, 4) for x in path[i]["target"]] + [round(path[i]["distance"], 4)] for i in range(len(fr))])
    return meta

def trace_bfield(files, snaps, track=True, report=None):
    """{viewer frame index: line sets} for the files whose snapshot number is a viewer frame.
    track=True: backend.calculate.field_lines.track_line_sets (same lines followed over time, ids per line);
    report = path to write the per-gap accuracy table (JSON). track=False: trace_line_sets per file."""
    from backend.calculate.field_lines import trace_line_sets, track_line_sets, gap_report
    use = sorted((int(re.findall(r"(\d+)\.athdf", str(fn))[0]), fn) for fn in files)
    use = [(n, fn) for n, fn in use if n in snaps]
    if not use:
        raise SystemExit("--bfield: no file matches a snapshot number of the volume frames")
    if not track:
        traced = {}
        for n, fn in use:
            traced[snaps.index(n)] = trace_line_sets(fn, STAR_FORMATION_SETS); print("lines", fn, flush=True)
        return traced
    frames, gaps = track_line_sets([fn for _, fn in use], STAR_FORMATION_SETS, log=lambda m: print(m, flush=True))
    traced = {}
    for (n, _), fr in zip(use, frames):
        sets = {}
        for name, d in fr["sets"].items():
            L, npts = d["points"].shape[:2]
            sets[name] = dict(points=d["points"].reshape(-1, 3), offsets=np.arange(L + 1) * npts, bmag=d["bmag"].reshape(-1),
                              ids=d["ids"], centre=d["centre"], R=d["R"])
        traced[snaps.index(n)] = dict(time=fr["time"], core=fr["core"], sets=sets)
    if report:
        rows = gap_report(gaps)
        snap_of = {round(fr["time"], 9): n for (n, _), fr in zip(use, frames)}
        for r in rows:
            r["snap0"], r["snap1"] = snap_of[round(r["t0"], 9)], snap_of[round(r["t1"], 9)]
        pathlib.Path(report).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(report).write_text(json.dumps(dict(
            _help="Per gap between tracked snapshots and per line set: lines carried over, how many survived (left = seed "
                  "carried out of the set's sphere, short = retraced line too short, merged = ran into an older line), "
                  "median seed displacement in units of the set radius R (disp_R absolute, rel_R seen from the set's moving "
                  "centre) and in local cells, dv = median relative change of the gas velocity field between the two "
                  "snapshots at the path's midpoint (large = velocity far from linear in time over the gap, so the advection is rough), freeze_R = median distance between the "
                  "advected old line and the line retraced from the advected seed, in R (ideal MHD: 0).",
            gaps=[{k: (round(v, 5) if isinstance(v, float) else v) for k, v in r.items()} for r in rows]), indent=1))
    return traced

def bfield_sets(traced):
    """Animated field lines as META["lines"] entries, one per set (Cloud, Core, Disk), each with "frames" =
    {frame index: arrays}. The page cross-fades between the nearest traced frames, so fewer snapshots than
    the volume is fine. Per-frame arrays: points int16 (x/32767, units of R, about "centre"), |B| float16,
    centre in viewer units. One colour range per set for all times, so the field visibly strengthens."""
    b64 = lambda a: base64.b64encode(np.ascontiguousarray(a).tobytes()).decode()
    width = dict(Cloud=0.004, Core=0.0028, Disk=0.0028)          # ribbon half-width, units of R
    sets = []
    for name, R, *_ in STAR_FORMATION_SETS:
        allb = np.concatenate([t["sets"][name]["bmag"] for t in traced.values()])
        lo, hi = np.percentile(allb, [5, 99]) if len(allb) else (1.0, 10.0)
        frames = {}
        for i, t in sorted(traced.items()):
            d = t["sets"][name]
            frames[i] = dict(centre=[round(float(x) * 128, 5) for x in d["centre"]],
                             points=b64(np.clip(np.round(d["points"] * 32767), -32767, 32767).astype("<i2")), points_dtype="i2",
                             bmag=b64(d["bmag"].astype("<f2")), bmag_dtype="f2", offsets=[int(x) for x in d["offsets"]])
            if "ids" in d:       # tracked: line id per line (same id = same line in other frames, same point count)
                frames[i]["ids"] = [int(x) for x in d["ids"]]
        sets.append(dict(name=name, R=R * 128, bmin=round(float(lo), 4), bmax=round(float(max(hi, lo * 1.5)), 4),
                         radius=width.get(name, 0.003), frames=frames))
    return sets

def bfield_line_sets(meta, bfiles, track=True, report=None):
    meta["lines"] = bfield_sets(trace_bfield(bfiles, [f["snap"] for f in meta["frames"]], track, report))

def add_bfield(out, files=None, traced=None, inline=False, track=True):
    """Add (or replace) animated B lines in an already built sf viewer folder, keeping its volumes and look."""
    data, view = read_folder(out)
    snaps = [f["snap"] for f in data["frames"]]
    for f in pathlib.Path(out, "data").glob("lines_accuracy.json"): f.unlink()
    sets = bfield_sets(traced if traced is not None else
                       trace_bfield(files, snaps, track, pathlib.Path(out, "data", "lines_accuracy.json") if track else None))
    old = {v.get("id"): v for v in view.get("lines", [])}
    data["lines"], view["lines"] = [], []
    for s in sets:
        lid = s["name"].lower()
        fr = {str(k): v for k, v in s["frames"].items()}
        data["lines"].append(dict(id=lid, R=s["R"], files={k: f"data/lines_{lid}_f{int(k):03d}.json" for k in fr}, _frame_arrays=fr))
        v = dict(id=lid, name=s["name"], bmin=s["bmin"], bmax=s["bmax"], radius=s["radius"])
        v.update({k: old[lid][k] for k in ("name", "radius") if lid in old and k in old[lid]})
        view["lines"].append(v)
    view.setdefault("lines_visible", True)
    for f in pathlib.Path(out, "data").glob("lines_*_f*.json"): f.unlink()
    return write_folder(out, data, view, inline)

def sf_bands(bands_from):
    """The emission bands of the backend export (Output/ folder or its sequence.json): automatic from
    the data, or as pipeline.json fixed them. view.json "bands" can override any key, like blender.json."""
    from backend.export.vdb import read_emission_bands
    return read_emission_bands(str(bands_from))


def star_formation(files, out, inline, lines=None, form_value=3.3, zoom_snapshots=40.0, bfield=None,
                   bands_from=HERE.parent / "Example" / "Star_Formation" / "Output"):
    import h5py
    bands = sf_bands(bands_from)
    from amr_levels import build, LO, HI
    frames, blobs = [], []
    for fn in files:
        q, boxes = build(fn)
        fin = q[-1]; k, j, i = np.unravel_index(np.argmax(fin), fin.shape)
        cx, cy, cz, h = boxes[-1]; n = fin.shape[0]
        core = [cx - h + (i + .5) * 2 * h / n, cy - h + (j + .5) * 2 * h / n, cz - h + (k + .5) * 2 * h / n]
        snap = int(re.findall(r"(\d+)\.athdf", fn)[0]); t = float(h5py.File(fn).attrs["Time"])
        frames.append(dict(boxes=[[round(float(x), 5) for x in b] for b in boxes], core=[round(float(c), 4) for c in core],
                           snap=snap, peak=round(LO + float(q.max()) / 255 * (HI - LO), 3),
                           label=f"snapshot {snap} · t = {t:.2f} · {len(boxes)} levels"))
        blobs.append(pack(q, 128)); print(fn, sum(map(len, blobs[-1]['parts'])) / 1e6, "MB")
    meta = dict(mode="amr", N=128, maxLevels=8, half=64.0, lo=LO, hi=HI, frames=frames,
                start=len(frames) - 1 if len(frames) > 1 else 0,
                bands=bands,
                views=dict(full=165, mid=22, inner=2.6), coreViews=["inner"], camdir=[1, 0.75, 0.6])
    add_auto_camera(meta, form_value, zoom_snapshots)
    if lines:
        meta["lines"] = []
        for spec in lines:                     # name:path:R(code units):bmin:bmax:radius(units of R)
            name, path, R, bmin, bmax, rad = spec.split(":")
            L = np.load(path)
            meta["lines"].append(dict(name=name, R=float(R) * 128, bmin=float(bmin), bmax=float(bmax), radius=float(rad),
                                      points=base64.b64encode(L["points"].astype(np.float32).tobytes()).decode(),
                                      bmag=base64.b64encode(L["f_Bmag"].astype(np.float32).tobytes()).decode(),
                                      offsets=[int(x) for x in L["offsets"]]))
    if bfield is not None:
        bfield_line_sets(meta, bfield or files, report=pathlib.Path(out, "data", "lines_accuracy.json"))
    title = "Star formation" if len(files) > 1 else "Star formation, " + frames[0]["label"].split(" ·")[0]
    return write(meta, blobs, out, inline, title,
                 "Athena++ DiskForm · nested AMR levels · log10 density bands",
                 "",
                 "An interactive 3D volume viewer for a star formation simulation, drawn with WebGL ray marching in the browser. "
                 "Play the collapse over time, drag to orbit, scroll to zoom through nested refinement levels and fly with WASD keys. "
                 "Glowing coloured density bands, like a game camera inside a nebula.", 35)

def refresh_camera(out, form_value=3.3, zoom_snapshots=40.0):
    """Recompute the auto camera of a built sf viewer folder (data.json + view.json, or an old baked
    page) and refresh its index.html to the current generic page. Volumes are not touched."""
    import io
    from PIL import Image
    out = pathlib.Path(out); data, view = read_folder(out)
    for f in data["frames"]:
        if "snap" not in f:
            f["snap"] = int(re.match(r"snapshot (\d+)", f["label"]).group(1))
        if "peak" not in f:
            def px(src):
                b = base64.b64decode(src.split(",", 1)[1]) if src.startswith("data:") else (out / src).read_bytes()
                return int(np.asarray(Image.open(io.BytesIO(b))).max())
            f["peak"] = round(data["lo"] + max(px(s) for s in f["parts"]) / 255 * (data["hi"] - data["lo"]), 3)
    cam = view.setdefault("camera", {})
    meta = dict(frames=data["frames"], views=cam["views"])
    add_auto_camera(meta, form_value, zoom_snapshots)
    if "autocam" in meta:
        data["autocam"] = meta["autocam"]
        cam["auto"] = dict(form_value=form_value, zoom_snapshots=zoom_snapshots,
                           _help="The path itself is precomputed in data.json; change these with `make_viewer.py camera DIR`.")
    else:
        data.pop("autocam", None); cam.pop("auto", None)
    view["note"] = view.get("note", "").split(" Auto camera (default)")[0]      # old pages appended AUTO_NOTE here
    return write_folder(out, data, view, inline=not (out / "data").exists() and not (out / "data.json").exists())

def stromgren(npz, out, inline, look_path):
    d = np.load(npz); m = json.load(open(str(npz).replace(".npz", ".json")))
    look = json.load(open(look_path))
    if "objects" in look:            # blender.json: the glass-band object holds layers and tone
        look = next(o for o in look["objects"].values() if o.get("type") == "glass_bands")
    layers, chans = [], []
    for L, name in zip(m["layers"], m["names"]):
        rng = 1.0 if L["mode"] == "contour" else 1.5
        st = look["layers"].get(L["field"], {})
        ion = L["field"].split("_")[0]
        layers.append(dict(field=L["field"], label=f"{ion[0]} {ion[1:]}", level=L["level"], width=L["width"], range=rng,
                           color=st.get("color", [1, 1, 1]), gain=st.get("gain", 1.0), fade_faces=st.get("fade_faces", True)))
        chans.append(np.clip(np.round(d[name] / rng * 255), 0, 255).astype(np.uint8))
    q = np.stack(chans, 0).transpose(0, 3, 2, 1)       # [c,x,y,z] -> planar [c,z,y,x]; the page interleaves to RGBA
    tone = dict(percentile=99.95, soft=0.45, saturation=1.1, exposure=1.3, gamma=1.07, face_keep=0.57, edge_lo=0.25, edge_hi=0.6)
    tone.update(look.get("tone", {}))
    cam = [1.05, -1.45, 0.9]
    meta = dict(mode="glass", N=q.shape[1], half=0.5, frames=[dict(label="snapshot 0060")], layers=layers, tone=tone,
                fade=[0.42, 0.5], views=dict(default=float(np.linalg.norm(cam)), close=1.0, inside=0.3), camdir=cam)
    return write(meta, [pack(q, q.shape[1])], out, inline, "Strömgren ionisation front",
                 "SWIFT/CHIMES snapshot 0060 · nitrogen ion shells · glass-band look",
                 "Shells and colours from pipeline.json and blender.json: NI contour 0.5, NII/NIII ridge 0.9, NIV contour 0.6. "
                 "Each shell is integrated on its own, normalised to its 99.95th percentile, face-on parts dimmed and merged with a per-pixel max, "
                 "like composite_glass_bands.",
                 "An interactive 3D viewer for an ionisation front around a star, drawn with WebGL in the browser. "
                 "Orbit, zoom and fly through glowing glass-like shells of nitrogen ions in cyan, teal, violet and magenta, and switch shells on and off.", 30)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("kind"); ap.add_argument("inputs", nargs="+")
    ap.add_argument("--inline", action="store_true"); ap.add_argument("--lines", nargs="*")
    ap.add_argument("--bfield", nargs="*", help="sf: animated B lines traced per snapshot (from these .athdf files; none = the sf files)")
    ap.add_argument("--form-value", type=float, default=3.3, help="sf: peak log10 rho at which the auto camera starts flying in")
    ap.add_argument("--zoom-snapshots", type=float, default=40.0, help="sf: snapshots the auto camera takes to reach the inner view")
    ap.add_argument("--crossfade", action="store_true", help="bfield: independent lines per snapshot, cross-faded (no velocity needed)")
    ap.add_argument("--look", default=str(HERE.parent / "Example" / "Stromgren_Ionization_Front" / "blender.json"))
    ap.add_argument("--bands", default=str(HERE.parent / "Example" / "Star_Formation" / "Output"),
                    help="sf: backend export folder whose sidecars hold the emission_bands of pipeline.json")
    ap.add_argument("--out")
    a = ap.parse_args()
    if a.kind == "sf":
        p = star_formation(sorted(a.inputs), a.out, a.inline, a.lines, a.form_value, a.zoom_snapshots, a.bfield, a.bands)
    elif a.kind == "bfield":
        p = add_bfield(a.inputs[0], sorted(a.inputs[1:]), track=not a.crossfade)
    elif a.kind == "camera":
        p = refresh_camera(a.inputs[0], a.form_value, a.zoom_snapshots)
    elif a.kind in ("update", "page"):   # "page" (PR 24) is the old name of update
        for d in a.inputs: p = update_folder(d); print("updated", p)
    else:
        p = stromgren(a.inputs[0], a.out, a.inline, a.look)
    print("wrote", p, os.path.getsize(p) / 1e6, "MB")
