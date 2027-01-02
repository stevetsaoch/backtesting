"""Support ``python -m cli`` as an alias for the ``backtest`` CLI."""

from cli.main import main

if __name__ == "__main__":
    raise SystemExit(main())
