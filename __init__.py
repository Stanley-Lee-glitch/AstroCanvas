"""AstroCanvas: astrophysical simulation data to Blender.

astrocanvas.run("pipeline.json")   export a whole run from one settings file
                                   (same as `astrocanvas run pipeline.json` on the command line)
import astrocanvas.backend         the building blocks (load, calculate, write volumes)
import astrocanvas.api             inside Blender (needs bpy)
"""

__version__ = "0.2.0"


def run(config, **overrides):
    """Run a pipeline.json (see astrocanvas.Backend.pipeline)."""
    from .Backend.pipeline import run as _run
    return _run(config, **overrides)


def check(config):
    """Problems in a pipeline.json, as a list of sentences (empty = fine)."""
    from .Backend.pipeline import check as _check
    return _check(config)


def set_log_level(level):
    """"DEBUG", "INFO", "WARNING" or "ERROR"."""
    from .Backend.log import set_log_level as _set
    _set(level)
