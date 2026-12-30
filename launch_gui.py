"""CLI entry point to launch the NiceGUI + Plotly viewer."""

import argparse

from nicegui import ui

from gui.app import build_ui
from gui.settings import load_settings


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Launch the NiceGUI + Plotly candle, indicator & filter viewer."
    )
    parser.add_argument(
        "--catalog",
        type=str,
        default=None,
        help="Path to the NautilusTrader ParquetDataCatalog.",
    )
    parser.add_argument(
        "--events-dir",
        type=str,
        default=None,
        help="Root directory containing backtest event runs (<preset>/<run_id>/<mission_id>).",
    )
    parser.add_argument(
        "--summary-dir",
        type=str,
        default=None,
        help="Root directory containing market_data summary Parquet files (1Day/, 1Hour/).",
    )
    parser.add_argument(
        "--raw-data-dir",
        type=str,
        default=None,
        help="Root directory containing raw market data Parquet files.",
    )
    parser.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="Host interface to bind (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port to serve on (default: 8080).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    settings = load_settings(
        catalog_override=args.catalog,
        events_dir_override=args.events_dir,
        summary_dir_override=args.summary_dir,
        raw_data_dir_override=args.raw_data_dir,
    )
    settings.host = args.host
    settings.port = args.port
    build_ui(settings)
    ui.run(
        host=settings.host,
        port=settings.port,
        title="Nautilus Plotly Viewer",
        reload=False,
        show=False,
    )


if __name__ == "__main__":
    main()
