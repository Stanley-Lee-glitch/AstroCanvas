"""Planet Impact viewer: surface mesh + vapour/spray volume + debris, as in the Planet Impact render (v4 look).

    python build_impact.py FRAMES_DIR OUT_DIR [SNAP ...]      (default: every FRAMES_DIR/<snap>/ that has gas.npz)
FRAMES_DIR/<snap>/ holds surface.npz, debris.npz, frame.json (from the Planet Impact build_frame step) and
gas.npz = the gas.vdb grids as numpy arrays (python vdb_to_npz.py FRAMES_DIR/<snap>, needs pyopenvdb).
Build every snapshot with the same CENTER (build_frame.py env) so the bodies do not jump between frames.
Writes OUT_DIR/index.html (the generic viewer page) + data.json + view.json + data/ (time slider and Play)."""
import sys, json, base64, io, pathlib, numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from make_viewer import pack
FR = pathlib.Path(sys.argv[1])
OUT = pathlib.Path(sys.argv[2]); (OUT / "data").mkdir(parents=True, exist_ok=True)
SNAPS = sys.argv[3:] or sorted(d.name for d in FR.iterdir() if (d / "gas.npz").exists())


def look(t_h):
    """Vapour density / emission of the approved v4 renders (3/12 up to 2.9 h, 1.5/3 at 5.8 h), linear in time between."""
    k = min(1.0, max(0.0, (t_h - 2.9) / (5.8 - 2.9)))
    return dict(vap_d=round(3 - 1.5 * k, 3), vap_e=round(12 - 9 * k, 3))


LOOK = {s: look(json.load(open(FR / s / "frame.json"))["time"] / 3600) for s in SNAPS}
SPR_D = 4.0
b64 = lambda a: base64.b64encode(np.ascontiguousarray(a).tobytes()).decode()
frames = []
dens = {}
for s in SNAPS:
    g = np.load(FR / s / "gas.npz"); vd = LOOK[s]["vap_d"]
    d = g["vapour"] + g["spray"] * SPR_D / vd                        # same mix as render_frame.py
    d = d.reshape(192, 2, 192, 2, 192, 2).mean(axis=(1, 3, 5))
    T = g["logT"].reshape(192, 2, 192, 2, 192, 2).max(axis=(1, 3, 5))
    dens[s] = (d, T)
dmax = max(float(d.max()) for d, _ in dens.values())
TLO, THI = 3.0, 4.4
for i, s in enumerate(SNAPS):
    d, T = dens[s]
    qd = np.clip(np.round(np.sqrt(d / dmax) * 255), 0, 255).astype(np.uint8)
    qT = np.clip(np.round((T - TLO) / (THI - TLO) * 255), 0, 255).astype(np.uint8)
    vol = np.stack([qd, qT]).transpose(0, 3, 2, 1)                   # [c, x, y, z] -> planar [c, z, y, x]
    p = pack(vol, 192)
    parts = []
    for j, png in enumerate(p["parts"]):
        n = f"data/p{s}_{j}.png"; (OUT / n).write_bytes(png); parts.append(n)
    meta = json.load(open(FR / s / "frame.json")); C = np.array(meta["center"])
    sf = np.load(FR / s / "surface.npz"); db = np.load(FR / s / "debris.npz")
    v = (sf["vertices"] - C).astype(np.float32)
    nrm = np.clip(np.round(sf["normals"] * 127), -127, 127).astype(np.int8)
    mesh = dict(v=b64(v), n=b64(nrm), t=b64(sf["logT_in"].astype(np.float32)), m=b64(sf["melt"].astype(np.float32)),
                f=b64(sf["faces"][:, ::-1].astype(np.uint16 if len(v) < 65536 else np.uint32)), nv=len(v), nf=len(sf["faces"]),
                big=len(v) >= 65536,
                pts=b64((db["pos"] - C).astype(np.float32)), pt=b64(db["logT"].astype(np.float32)), np=len(db["pos"]))
    (OUT / f"data/mesh_{s}.json").write_text(json.dumps(mesh))
    frames.append(dict(label=f"{meta['time']/3600:.2f} h · snapshot {s}", parts=parts, per=p["per"], cols=p["cols"], planes=p["planes"],
                       mesh=f"data/mesh_{s}.json", **LOOK[s]))
    print(s, sum((OUT / x).stat().st_size for x in parts) / 1e6, "MB vol", (OUT / f"data/mesh_{s}.json").stat().st_size / 1e6, "MB mesh")
from make_viewer import split_meta, write_folder
data, view = split_meta(dict(N=192, half=55.0, dmax=dmax, tlo=TLO, thi=THI, frames=frames), "Planet impact",
                        "SWIFT + ANEOS · condensed surface, vapour and spray, debris · coloured by temperature",
                        "Same look as render_frame.py (v4): amber palette over log10 T 3.25–4.1, surface emission T²·(4·melt + 1.5) "
                        "with noise speckle, vapour + 4× spray density with T² glow, debris glowing by T, warm sun from the upper left.",
                        "An interactive 3D viewer of a giant planetary impact simulation, drawn with WebGL in the browser.", 25)
print("wrote", write_folder(OUT, data, view))
