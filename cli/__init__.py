"""Unified ``backtest`` CLI package."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cli.main import build_parser, main

__all__ = ["build_parser", "main"]


def __getattr__(name: str) -> object:
    if name in __all__:
        from cli import main as _main

        return getattr(_main, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
