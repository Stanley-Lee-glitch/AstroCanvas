"""
The plugin registry: which functions pipeline.json can name, and the "astrocanvas" log.

``@register(kind, name)`` adds a loader, a derived field, a calculation step ("op") or an export
object. The built-in ones are in load/loaders.py, calculate/steps.py and export/objects.py;
backend/pipeline.py imports those three, which registers them. This module imports nothing from AstroCanvas.
"""

import logging
from typing import Dict, Optional

logger = logging.getLogger("astrocanvas")


def ensure_handler(level=None) -> None:
    """Print AstroCanvas messages to the console if the application set up no logging."""
    if not logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        if logger.level == logging.NOTSET:
            logger.setLevel(logging.INFO)
    if level is not None:
        logger.setLevel(level)


def set_log_level(level) -> None:
    """"DEBUG", "INFO", "WARNING" or "ERROR" (or a logging constant)."""
    ensure_handler()
    logger.setLevel(level.upper() if isinstance(level, str) else level)


KINDS = ("loader", "derived", "op", "object")
_REGISTRY: Dict[str, Dict[str, object]] = {k: {} for k in KINDS}


def register(kind: str, name: Optional[str] = None):
    """Decorator: ``@register("op", "my_op")`` makes a function usable by name in pipeline.json."""
    if kind not in KINDS:
        raise ValueError(f"Unknown plugin kind {kind!r}; use one of {KINDS}.")

    def deco(obj):
        _REGISTRY[kind][name or obj.__name__] = obj
        return obj
    return deco


def get_plugin(kind: str, name: str):
    try:
        return _REGISTRY[kind][name]
    except KeyError:
        raise KeyError(f"No {kind} plugin named {name!r}. Available: {sorted(_REGISTRY[kind])}. "
                       f"A plugin file listed under \"plugins\" can register more.") from None


def available(kind: Optional[str] = None):
    """Names of the registered plugins ({kind: [names]}, or a list for one kind)."""
    if kind is not None:
        return sorted(_REGISTRY[kind])
    return {k: sorted(v) for k, v in _REGISTRY.items()}
