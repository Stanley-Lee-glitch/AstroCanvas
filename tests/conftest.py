"""
Shared setup of the tests (no Blender; most need no yt):  python -m pytest tests

Makes `import astrocanvas` use this clone, whatever folder the tests run from.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def keep_work_folder(monkeypatch):
    """A run without Blender files keeps <viewer.dir>_work, as after a failure, so a test can read it."""
    from astrocanvas.backend import pipeline
    monkeypatch.setattr(pipeline, "_is_work_folder", lambda path: False)
