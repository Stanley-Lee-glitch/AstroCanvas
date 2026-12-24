"""The `astrocanvas` command for a clone that is not pip-installed:  python <clone>/cli.py run pipeline.json

The command itself is astrocanvas/cli.py.
"""
import sys

from astrocanvas.cli import main     # astrocanvas/ is next to this file

if __name__ == "__main__":
    sys.exit(main())
