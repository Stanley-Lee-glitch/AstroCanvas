"""Build (or check) the light .blend file of each example.

Each example ships a small .blend with no data in it, only the shared blender_scene.py (top of
the clone) as a text block in the Scripting tab. A user who has the example folder and its
Output/ opens the .blend and presses Run Script: it builds the scene from blender.json next to
the .blend. Changing blender.json needs no rebuild.

The .blend holds a COPY of blender_scene.py, so after editing that file rebuild the .blend files:

    python Tools/build_example_blends.py            # rebuild every .blend listed in EXAMPLES
    python Tools/build_example_blends.py --check    # only report .blend files that are out of date
    blender -b --factory-startup --python Tools/build_example_blends.py -- --check

It needs Blender's Python module (pip install bpy==4.2.0, Python 3.11) or runs inside Blender.
The Example/ folder comes from Google Drive (python Tools/get_example_data.py all --settings-only);
upload rebuilt .blend files there again. Build with the oldest Blender the examples support (4.2), so 4.2 can open the files.

The text block is also linked to ../../blender_scene.py (relative path), so when the two
differ Blender shows a "modified outside" warning in the Text Editor with a Reload button.
tests/test_example_blends.py runs the --check when bpy is installed.
"""
import os
import sys

import bpy

EXAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Example")

# example folder -> (.blend name, script path relative to the example folder)
SCRIPT = os.path.join("..", "..", "blender_scene.py")
EXAMPLES = {
    "Star_Formation": ("Star_Formation.blend", SCRIPT),
    "Stromgren_Ionization_Front": ("Stromgren_Ionization_Front.blend", SCRIPT),
    "Planet_Impact": ("Planet_Impact.blend", SCRIPT),
}


def _read(path):
    # Blender's text blocks use "\n"; compare and store the script with LF line endings
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read().replace("\r\n", "\n")


def embedded_script(blend_path, script_name):
    """The text of `script_name` stored in `blend_path` (None if it has no such text block)."""
    with bpy.data.libraries.load(blend_path, link=False) as (src, dst):
        dst.texts = [t for t in src.texts if t == script_name]
    if not dst.texts:
        return None
    text = dst.texts[0]
    body = text.as_string()
    bpy.data.texts.remove(text)
    return body.replace("\r\n", "\n")


def out_of_date():
    """Examples whose .blend is missing or whose embedded script differs from the .py."""
    stale = []
    for folder, (blend, script) in EXAMPLES.items():
        blend_path = os.path.join(EXAMPLE, folder, blend)
        script_path = os.path.normpath(os.path.join(EXAMPLE, folder, script))
        if not os.path.isfile(blend_path) or os.path.getsize(blend_path) < 1024:   # missing or an LFS pointer
            stale.append((folder, "missing (or only a git-lfs pointer from an old clone)"))
            continue
        name = os.path.basename(script)
        body = embedded_script(blend_path, name)
        if body is None:
            stale.append((folder, f"has no text block {name}"))
        elif body.rstrip("\n") != _read(script_path).rstrip("\n"):
            stale.append((folder, f"embedded {name} differs from {name}"))
    return stale


def build(folder, blend, script):
    """Write Example/<folder>/<blend>: factory scene emptied, the script in the Scripting tab."""
    script_path = os.path.normpath(os.path.join(EXAMPLE, folder, script))
    blend_path = os.path.join(EXAMPLE, folder, blend)

    bpy.ops.wm.read_factory_settings(use_empty=True)   # no cube/light/camera; the script builds the scene
    # Linked to ../../blender_scene.py (saved as a relative path), so Blender flags differences.
    # The .blend still stores the full text, so it also works when the .py is not next to it.
    text = bpy.data.texts.load(script_path, internal=False)
    text.from_string(_read(script_path))   # LF line endings, as Blender uses them
    text.use_fake_user = True
    text.use_module = False                # never runs on its own when the file is opened

    # Open the file on the Scripting workspace with the script in its Text Editor
    win = bpy.context.window_manager.windows[0] if bpy.context.window_manager.windows else None
    ws = bpy.data.workspaces.get("Scripting")
    if win is not None and ws is not None:
        win.workspace = ws
    if ws is not None:
        for screen in ws.screens:
            for area in screen.areas:
                if area.type == "TEXT_EDITOR":
                    area.spaces.active.text = text

    bpy.ops.wm.save_as_mainfile(filepath=blend_path, compress=True, relative_remap=True)
    # the save above can leave a .blend1 backup when the file existed: don't ship it
    if os.path.exists(blend_path + "1"):
        os.remove(blend_path + "1")
    print(f"wrote {os.path.relpath(blend_path, os.path.dirname(EXAMPLE))} "
          f"({os.path.getsize(blend_path) / 1024:.0f} KB)")


def main(argv):
    if "--check" in argv:
        stale = out_of_date()
        for folder, why in stale:
            print(f"OUT OF DATE: {folder}: {why}")
        if not stale:
            print("All example .blend files match their scripts.")
        return 1 if stale else 0
    for folder, (blend, script) in EXAMPLES.items():
        build(folder, blend, script)
    return 0


if __name__ == "__main__":
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    code = main(args)
    sys.stdout.flush()
    os._exit(code)   # the bpy module can crash on interpreter exit
