from __future__ import annotations

import sys
from importlib.metadata import PackageNotFoundError, version

from slidge import entrypoint

from . import command, config, contact, gateway, group, session

try:
    __version__ = version("slidge-instagram")
except PackageNotFoundError:
    __version__ = "dev"


def main() -> None:
    if len(sys.argv) == 2 and sys.argv[1] == "--version":
        print("slidge-instagram version", __version__)
        raise SystemExit(0)
    entrypoint("slidge_instagram")


__all__ = (
    "__version__",
    "command",
    "config",
    "contact",
    "gateway",
    "group",
    "main",
    "session",
)
