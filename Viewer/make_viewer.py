"""Thin CLI wrapper around backend.export.viewer (kept for `python Viewer/make_viewer.py ...`)."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from backend.export.viewer import build, main, update_folder, write_folder  # noqa: E402,F401

if __name__ == "__main__":
    main()
