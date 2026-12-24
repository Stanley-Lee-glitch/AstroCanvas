"""Make `import astrocanvas` work from a clone that is not pip-installed.

    import runpy
    runpy.run_path(r"<path to your clone>/local_import.py")
    import astrocanvas.blender.scene

It adds the clone's folder to Python's search path, so worker processes find the package too.
After `pip install -e .` this is not needed (it then does nothing).
"""
import os
import sys

if "astrocanvas" not in sys.modules:
    try:
        import astrocanvas  # noqa: F401  (pip-installed)
    except ImportError:
        sys.path.append(os.path.dirname(os.path.abspath(__file__)))
