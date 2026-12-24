"""The web page of a pipeline output:  python Viewer/make_viewer.py OUTPUT_DIR --out DIR

The page and its builder are in astrocanvas/viewer/ (options: --help).
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from astrocanvas.viewer.build import main  # noqa: E402

if __name__ == "__main__":
    main()
