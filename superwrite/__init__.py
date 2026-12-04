"""SuperWrite, a terminal word processor."""

from pathlib import Path

__version__ = "1.0.0"


def default_config_dir() -> Path:
    home = Path.home()
    current = home / ".superwrite"
    legacy = home / ".termword"
    return legacy if not current.exists() and legacy.is_dir() else current
