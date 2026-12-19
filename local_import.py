"""Make `import astrocanvas` work from a clone that is not pip-installed.

The repository folder is the astrocanvas package. Running this file registers it under that
name, whatever the clone's folder is called (git clones it as AstroCanvas/):

    import runpy
    runpy.run_path(r"<path to your clone>/local_import.py")
    import astrocanvas.blender.scene

After `pip install -e .` this is not needed (it then does nothing).
"""
import importlib.util
import os
import sys

if "astrocanvas" not in sys.modules:
    try:
        import astrocanvas  # noqa: F401  (pip-installed)
    except ImportError:
        _root = os.path.dirname(os.path.abspath(__file__))
        _spec = importlib.util.spec_from_file_location(
            "astrocanvas", os.path.join(_root, "__init__.py"), submodule_search_locations=[_root])
        _module = importlib.util.module_from_spec(_spec)
        sys.modules["astrocanvas"] = _module
        _spec.loader.exec_module(_module)
