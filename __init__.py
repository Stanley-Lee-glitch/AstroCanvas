"""AstroCanvas: astrophysical simulation data to Blender.

astrocanvas.run("pipeline.json")   export a whole run from one settings file
                                   (same as `astrocanvas run pipeline.json` on the command line)
astrocanvas.backend.*              the building blocks (load, calculate, export), by module
astrocanvas.blender.*              inside Blender (needs bpy); blender_scene.py runs blender.json
"""

__version__ = "0.2.0"


def run(config, **overrides):
    """Run a pipeline.json (see astrocanvas.backend.pipeline)."""
    from .backend.pipeline import run as _run
    return _run(config, **overrides)


def check(config):
    """Problems in a pipeline.json, as a list of sentences (empty = fine)."""
    from .backend.pipeline import check as _check
    return _check(config)


def set_log_level(level):
    """"DEBUG", "INFO", "WARNING" or "ERROR"."""
    from .backend.pipeline import set_log_level as _set
    _set(level)


def register(kind, name=None):
    """Decorator for plugin functions: ``@register("op", "my_op")`` (see astrocanvas.backend.pipeline)."""
    from .backend.pipeline import register as _register
    return _register(kind, name)
