"""AstroCanvas: astrophysical simulation data to Blender.

astrocanvas.run("pipeline.json")   export a whole run from one settings file
                                   (same as `astrocanvas run pipeline.json` on the command line)
astrocanvas.view("snapshot")       look at one snapshot, with no settings file (`astrocanvas view snapshot`)
astrocanvas.backend.*              the building blocks (load, calculate, export), by module
astrocanvas.viewer.*               the web page and its builder
astrocanvas.blender.*              inside Blender (needs bpy); launch.py starts Blender (`astrocanvas render`)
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
    from .backend.registry import set_log_level as _set
    _set(level)


def register(kind, name=None):
    """Decorator for plugin functions: ``@register("op", "my_op")`` (see astrocanvas.backend.registry)."""
    from .backend.registry import register as _register
    return _register(kind, name)


def view(ds, field=None, vtype="gas", ptype="gas", layout="auto", res=128, log=None, height=600, out=None,
         center=None, size=None):
    """Interactive 3D WebGL viewer for a snapshot (path or ``yt`` dataset) in Jupyter or standalone HTML (no openvdb needed)."""
    from .viewer.quick_view import view as _view
    return _view(ds, field=field, vtype=vtype, ptype=ptype, layout=layout, res=res, log=log, height=height, out=out,
                 center=center, size=size)
