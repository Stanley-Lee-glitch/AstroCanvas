"""
AstroCanvas logs through Python's logging, under the name "astrocanvas".

    import astrocanvas
    astrocanvas.set_log_level("DEBUG")     # everything: every file written
    astrocanvas.set_log_level("WARNING")   # only problems

run() and the command line print INFO messages (one line per frame) by default.
"""
import logging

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
