"""
Tests for the calculation, conversion and sequence layers (no yt, no Blender).

The repository folder is the `astrocanvas` package; it is registered under that name
here, so the tests run from any checkout folder:  python -m pytest tests
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if "astrocanvas" not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        "astrocanvas", os.path.join(ROOT, "__init__.py"), submodule_search_locations=[ROOT])
    module = importlib.util.module_from_spec(spec)
    sys.modules["astrocanvas"] = module
    spec.loader.exec_module(module)
