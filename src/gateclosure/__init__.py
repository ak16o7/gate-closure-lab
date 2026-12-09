"""Gate Closure Lab: tick-replay research engine for continuous intraday power markets."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("gate-closure-lab")
except PackageNotFoundError:  # pragma: no cover - source tree without an install
    __version__ = "0.0.0"

__all__ = ["__version__"]
