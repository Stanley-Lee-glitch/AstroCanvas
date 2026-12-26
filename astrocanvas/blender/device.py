"""Which processor Cycles renders on: the "device" of "render" in blender.json."""
import bpy

# "GPU" takes the first of these that this computer has. CUDA comes before OptiX because it works with more drivers,
# and OptiX speeds up surfaces, not the volumes that most scenes here are made of.
KINDS = ("CUDA", "OPTIX", "HIP", "METAL", "ONEAPI")


def _enable(prefs, kind) -> list:
    """Switch the GPUs of one kind on and the rest off; returns their names ([]: this computer has none)."""
    if kind not in [k[0] for k in prefs.get_device_types(bpy.context)]:      # e.g. METAL on Linux
        return []
    prefs.compute_device_type = kind
    prefs.refresh_devices()
    for d in prefs.devices:
        d.use = d.type == kind
    return [d.name for d in prefs.devices if d.use]


def set_device(sc, device="GPU"):
    """
    Render on `device`: "CPU", "GPU" (the one chosen in Blender's preferences, else the first kind found) or one of
    KINDS. Prints what is used. "GPU" without any GPU falls back to the CPU; a missing kind asked for by name is an error.

    Blender only uses a GPU that is switched on in its preferences, and `astrocanvas render` starts it without them.
    """
    device = device.upper()
    if device not in ("CPU", "GPU", *KINDS):
        raise ValueError(f"render.device {device!r}, use CPU, GPU or one of {', '.join(KINDS)}")
    sc.cycles.device = "CPU"
    if device == "CPU":
        print("Cycles renders on the CPU", flush=True)
        return
    prefs = bpy.context.preferences.addons["cycles"].preferences
    before = prefs.compute_device_type
    if device == "GPU" and before != "NONE":
        prefs.refresh_devices()
        names = [d.name for d in prefs.devices if d.use and d.type == before]
        if names:
            sc.cycles.device = "GPU"
            print(f"Cycles renders on the GPU with {before}: {', '.join(names)}", flush=True)
            return
    for kind in KINDS if device == "GPU" else (device,):
        names = _enable(prefs, kind)
        if names:
            sc.cycles.device = "GPU"
            print(f"Cycles renders on the GPU with {kind}: {', '.join(names)}", flush=True)
            return
    prefs.compute_device_type = before
    if device != "GPU":
        raise RuntimeError(f"render.device {device}: Blender finds no such GPU here. Check the graphics driver, or use GPU or CPU")
    print("WARNING: Blender finds no GPU here, so Cycles renders on the CPU, which is much slower", flush=True)
