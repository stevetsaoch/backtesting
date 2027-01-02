"""Unified ``backtest`` CLI entry point: ``gui``, ``run``, and ``data``."""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast
from uuid import UUID

from preset.io import load_preset_spec, validate_preset_integrity

_DATA_SUBCOMMANDS: dict[str, str] = {
    "startup": "market_data.startup",
    "audit": "market_data.data.auditor",
    "transform": "market_data.transformer.runner",
    "summary": "market_data.summary.runner",
    "repair": "market_data.repair",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="backtest",
        description="Unified backtesting CLI (gui, run, data).",
    )
    sub = parser.add_subparsers(dest="command")

    gui_parser = sub.add_parser("gui", help="Launch the NiceGUI web workbench.")
    gui_parser.add_argument("--catalog", default=None, help="Nautilus catalog path.")
    gui_parser.add_argument("--events-dir", default=None, help="Run events root dir.")
    gui_parser.add_argument("--summary-dir", default=None, help="Summary Parquet dir.")
    gui_parser.add_argument("--raw-data-dir", default=None, help="Raw data Parquet dir.")
    gui_parser.add_argument("--host", default="127.0.0.1", help="Bind host.")
    gui_parser.add_argument("--port", type=int, default=8080, help="Bind port.")

    run_parser = sub.add_parser(
        "run", help="Validate or execute a v2 TOML PresetSpec."
    )
    run_parser.add_argument(
        "--preset", required=True, help="Preset name or path to a v2 TOML file."
    )
    run_parser.add_argument(
        "--mode",
        choices=("quick", "full", "optimize"),
        default="full",
        help="Execution mode (quick, full, or optimize).",
    )
    lifecycle = run_parser.add_mutually_exclusive_group()
    lifecycle.add_argument(
        "--new-run", action="store_true", help="Explicitly create a new run."
    )
    lifecycle.add_argument(
        "--resume", metavar="RUN_ID", default=None, help="Resume an explicit active run UUID."
    )
    run_parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate PresetSpec schema and plugin integrity without running.",
    )
    run_parser.add_argument(
        "--max-symbols", type=int, default=None, help="Quick-mode symbol cap override."
    )
    run_parser.add_argument(
        "--max-days", type=int, default=None, help="Quick-mode day cap override."
    )
    run_parser.add_argument(
        "--output-dir", type=Path, default=None, help="Output directory override."
    )

    data_parser = sub.add_parser(
        "data", help="Market data operations (startup, audit, transform, summary, repair)."
    )
    data_parser.add_argument(
        "data_command",
        choices=tuple(_DATA_SUBCOMMANDS.keys()),
        help="Market data subcommand to invoke.",
    )
    data_parser.add_argument(
        "data_args",
        nargs=argparse.REMAINDER,
        help="Arguments forwarded to the market_data subcommand.",
    )

    return parser


def _dispatch_data(data_command: str, data_args: Sequence[str]) -> int:
    module_path = _DATA_SUBCOMMANDS[data_command]
    mod = importlib.import_module(module_path)
    entry = getattr(mod, "main", None)
    if not callable(entry):
        print(f"Error: {module_path}.main() is not callable.", file=sys.stderr)
        return 1
    prev_argv = sys.argv
    sys.argv = [f"backtest data {data_command}", *data_args]
    try:
        result = entry()
        return int(result) if isinstance(result, int) else 0
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else (0 if code is None else 1)
    finally:
        sys.argv = prev_argv


def _dispatch_run(args: argparse.Namespace) -> int:
    preset_ref = cast(str, args.preset)
    validate_only = cast(bool, args.validate_only)
    new_run = cast(bool, args.new_run)
    resume_raw = cast(str | None, args.resume)

    try:
        spec = load_preset_spec(preset_ref)
        validate_preset_integrity(spec)
    except Exception as exc:  # noqa: BLE001 - surface clear CLI validation diagnostics
        print(f"Preset validation failed for '{preset_ref}': {exc}", file=sys.stderr)
        return 1

    if validate_only:
        print(
            f"OK: Preset '{spec.name}' (schema_version={spec.schema_version}) is valid."
        )
        return 0

    if not new_run and resume_raw is None:
        print(
            "Error: specify either --new-run or --resume <run_id> (or --validate-only).",
            file=sys.stderr,
        )
        return 2

    if resume_raw is not None:
        try:
            UUID(resume_raw)
        except ValueError:
            print(f"Error: invalid --resume UUID '{resume_raw}'.", file=sys.stderr)
            return 2

    print(
        f"Ready: preset='{spec.name}' mode='{args.mode}' "
        f"lifecycle={'new_run' if new_run else f'resume:{resume_raw}'}"
    )
    return 0


def _dispatch_gui(args: argparse.Namespace) -> int:
    from nicegui import ui

    from gui.app import build_ui
    from gui.settings import load_settings

    settings = load_settings(
        catalog_override=cast(str | None, args.catalog),
        events_dir_override=cast(str | None, args.events_dir),
        summary_dir_override=cast(str | None, args.summary_dir),
        raw_data_dir_override=cast(str | None, args.raw_data_dir),
    )
    settings.host = cast(str, args.host)
    settings.port = cast(int, args.port)
    build_ui(settings)
    ui.run(
        host=settings.host,
        port=settings.port,
        title="Nautilus Plotly Viewer",
        reload=False,
        show=False,
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Handle `backtest data <subcmd> --help` directly so forwarded --help reaches subcmd.
    if len(raw_argv) >= 2 and raw_argv[0] == "data" and raw_argv[1] in _DATA_SUBCOMMANDS:
        return _dispatch_data(raw_argv[1], raw_argv[2:])

    parser = build_parser()
    if not raw_argv:
        args = parser.parse_args(["gui"])
    else:
        args = parser.parse_args(raw_argv)

    command = cast(str | None, args.command) or "gui"
    if command == "gui":
        return _dispatch_gui(args)
    if command == "run":
        return _dispatch_run(args)
    if command == "data":
        return _dispatch_data(cast(str, args.data_command), cast(list[str], args.data_args))
    parser.error(f"Unknown command: {command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
