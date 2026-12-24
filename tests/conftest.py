"""
Shared setup of the tests (no Blender; most need no yt):  python -m pytest tests

Makes `import astrocanvas` use this clone, whatever folder the tests run from.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
