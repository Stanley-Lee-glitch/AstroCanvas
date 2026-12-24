"""Start Blender from outside it with blender_scene.py: what `astrocanvas render` does."""
import glob
import os
import re
import shutil
import subprocess

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blender_scene.py")


def find_blender(path=None):
    """The Blender program: ``path``, the BLENDER environment variable, the PATH, or the usual install folder."""
    named = path or os.environ.get("BLENDER")
    if named:
        found = shutil.which(os.path.expanduser(named))
        if not found:
            raise FileNotFoundError(f"{named} is not a program")
        return found
    usual = (glob.glob(os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Blender Foundation", "Blender *", "blender.exe"))
             + glob.glob("/Applications/Blender*.app/Contents/MacOS/Blender"))
    found = shutil.which("blender") or max(usual, default=None, key=lambda p: [int(n) for n in re.findall(r"\d+", p)])
    if not found:
        raise FileNotFoundError("Blender was not found: give its path with --blender PATH, or set the BLENDER environment variable")
    return found


def command(blender, settings=None, sets=(), frames=None, out=None, open_window=False, describe=False):
    """The Blender command line. ``open_window`` builds the scene in Blender's window and renders nothing."""
    cmd = [blender] if open_window else [blender, "-b"]
    cmd += ["--factory-startup", "--python-exit-code", "1", "--python", SCRIPT, "--"]     # exit code 1: a failed script is a failure
    if describe:
        return cmd + ["--describe"]
    cmd.append(os.path.abspath(settings))
    for s in sets:
        cmd += ["--set", s]
    if not open_window:
        cmd.append("--render")
        if frames:
            cmd += ["--frames", frames]
        if out:
            cmd += ["--out", os.path.abspath(out) + (os.sep if out.endswith(("/", os.sep)) else "")]
    return cmd


def render(settings="blender.json", blender=None, **options):
    """Run Blender on a blender.json and wait. Returns Blender's exit code."""
    if not options.get("describe") and not os.path.isfile(settings):
        raise FileNotFoundError(f"{settings} not found: give the path of a blender.json")
    return subprocess.run(command(find_blender(blender), settings, **options)).returncode
