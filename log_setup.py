"""
log_setup.py — one place to turn on logging for the whole app.

The Streamlit app (app.py) never configured logging, so every log.warning /
log.error scattered through the codebase used to vanish into nowhere. Calling
setup_logging() once at startup routes them to the console AND a rotating file
at logs/jarvis.log — so failures (failed price fetches, scoring errors, API
problems) get recorded instead of silently swallowed.
"""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_CONFIGURED = False


def setup_logging(level: int = logging.INFO) -> Path:
    """Configure root logging once (idempotent). Returns the log file path."""
    global _CONFIGURED
    log_dir = Path(__file__).parent / "logs"
    log_dir.mkdir(exist_ok=True)
    log_file = log_dir / "jarvis.log"
    if _CONFIGURED:
        return log_file

    root = logging.getLogger()
    root.setLevel(level)
    fmt = logging.Formatter(
        "%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # Rotating file (1 MB x 3 backups) so the log never grows unbounded.
    fh = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(ch)

    _CONFIGURED = True
    logging.getLogger(__name__).info("Logging initialised -> %s", log_file)
    return log_file
