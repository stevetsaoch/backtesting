"""AST contract validator and atomic plugin reloader for indicator authoring."""

from __future__ import annotations

import ast
import datetime
import importlib.util
import os
import tempfile
import types
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from nautilus_trader.model.data import Bar, BarType, QuoteTick, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from pydantic import BaseModel, ConfigDict, Field

from indicator.contract import (
    IndicatorPlugin,
    IndicatorState,
    _INDICATOR_PLUGINS,  # pyright: ignore[reportPrivateUsage]
    _INDICATOR_REGISTRY_LOCK,  # pyright: ignore[reportPrivateUsage]
)

_FORBIDDEN_IMPORTS: frozenset[str] = frozenset(
    {
        "ctypes",
        "http",
        "pickle",
        "psycopg",
        "requests",
        "shutil",
        "socket",
        "subprocess",
        "urllib",
    }
)
_FORBIDDEN_CALLS: frozenset[str] = frozenset({"eval", "exec", "__import__", "compile"})


class PluginDiagnostic(BaseModel):
    """Single line-numbered validation diagnostic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    level: Literal["error", "warning"]
    line: int | None = None
    message: str


class PluginValidationReport(BaseModel):
    """Structured result returned by ``validate_indicator_source``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    plugin_names: tuple[str, ...] = ()
    diagnostics: tuple[PluginDiagnostic, ...] = Field(default_factory=tuple)


def _check_ast_safety(tree: ast.AST) -> list[PluginDiagnostic]:
    diagnostics: list[PluginDiagnostic] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _FORBIDDEN_IMPORTS:
                    diagnostics.append(
                        PluginDiagnostic(
                            level="error",
                            line=node.lineno,
                            message=f"Forbidden import {alias.name!r}.",
                        )
                    )
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            root = node.module.split(".", 1)[0]
            if root in _FORBIDDEN_IMPORTS:
                diagnostics.append(
                    PluginDiagnostic(
                        level="error",
                        line=node.lineno,
                        message=f"Forbidden import from {node.module!r}.",
                    )
                )
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _FORBIDDEN_CALLS:
                diagnostics.append(
                    PluginDiagnostic(
                        level="error",
                        line=node.lineno,
                        message=f"Forbidden call to {node.func.id!r}.",
                    )
                )
    return diagnostics


def _synthetic_bar() -> Bar:
    ts_ns = int(
        datetime.datetime(
            2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc
        ).timestamp()
        * 1_000_000_000
    )
    return Bar(
        bar_type=BarType.from_str("AAPL.SIM-1-MINUTE-LAST-EXTERNAL"),
        open=Price.from_str("100.0000"),
        high=Price.from_str("101.0000"),
        low=Price.from_str("99.5000"),
        close=Price.from_str("100.5000"),
        volume=Quantity.from_str("1000"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _synthetic_quote() -> QuoteTick:
    ts_ns = int(
        datetime.datetime(
            2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc
        ).timestamp()
        * 1_000_000_000
    )
    return QuoteTick(
        instrument_id=InstrumentId.from_str("AAPL.SIM"),
        bid_price=Price.from_str("100.0000"),
        ask_price=Price.from_str("100.1000"),
        bid_size=Quantity.from_str("10"),
        ask_size=Quantity.from_str("10"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _synthetic_trade() -> TradeTick:
    ts_ns = int(
        datetime.datetime(
            2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc
        ).timestamp()
        * 1_000_000_000
    )
    return TradeTick(
        instrument_id=InstrumentId.from_str("AAPL.SIM"),
        price=Price.from_str("100.0500"),
        size=Quantity.from_str("25"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId("1"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _smoke_test_plugin(plugin: IndicatorPlugin[Any]) -> list[PluginDiagnostic]:
    diagnostics: list[PluginDiagnostic] = []
    name = getattr(plugin, "name", "<unnamed>")
    if not isinstance(plugin, IndicatorPlugin):
        diagnostics.append(
            PluginDiagnostic(
                level="error",
                message=f"Plugin {name!r} does not satisfy the IndicatorPlugin protocol.",
            )
        )
        return diagnostics

    try:
        params = plugin.params_model()
    except Exception as exc:  # noqa: BLE001 - report arbitrary author schema errors
        diagnostics.append(
            PluginDiagnostic(
                level="error",
                message=f"Plugin {name!r} params_model default construction failed: {exc}",
            )
        )
        return diagnostics

    try:
        outputs = plugin.outputs_for(params)
        if not outputs:
            diagnostics.append(
                PluginDiagnostic(
                    level="error",
                    message=f"Plugin {name!r} outputs_for() returned an empty tuple.",
                )
            )
        warmup = plugin.warmup_bars(params)
        if not isinstance(warmup, int) or warmup < 0:
            diagnostics.append(
                PluginDiagnostic(
                    level="error",
                    message=f"Plugin {name!r} warmup_bars() must return a non-negative int, got {warmup!r}.",
                )
            )
        state = plugin.create_state(params, ZoneInfo("America/New_York"))
        if not isinstance(state, IndicatorState):
            diagnostics.append(
                PluginDiagnostic(
                    level="error",
                    message=f"Plugin {name!r} create_state() did not return an IndicatorState.",
                )
            )
            return diagnostics

        upstream: dict[str, float] = {slot: 100.0 for slot in plugin.upstream_slots}
        bar_out = state.on_event(_synthetic_bar(), upstream)
        if not isinstance(bar_out, Mapping):
            diagnostics.append(
                PluginDiagnostic(
                    level="error",
                    message=f"Plugin {name!r} on_event() must return a Mapping.",
                )
            )
        feed_kinds = {feed.kind for feed in plugin.input_feeds}
        if "quote_tick" in feed_kinds:
            state.on_event(_synthetic_quote(), upstream)
        if "trade_tick" in feed_kinds:
            state.on_event(_synthetic_trade(), upstream)
        state.reset_session()
        state.reset()
    except Exception as exc:  # noqa: BLE001 - report author runtime errors cleanly
        diagnostics.append(
            PluginDiagnostic(
                level="error",
                message=f"Plugin {name!r} smoke test failed: {exc}",
            )
        )
    return diagnostics


def validate_indicator_source(
    source: str,
    *,
    filename: str = "<plugin>",
) -> PluginValidationReport:
    """Validate indicator plugin Python source without mutating the live registry."""
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return PluginValidationReport(
            ok=False,
            diagnostics=(
                PluginDiagnostic(
                    level="error",
                    line=exc.lineno,
                    message=f"SyntaxError: {exc.msg}",
                ),
            ),
        )

    diagnostics = _check_ast_safety(tree)
    if diagnostics:
        return PluginValidationReport(ok=False, diagnostics=tuple(diagnostics))

    registered_new: dict[str, IndicatorPlugin[Any]] = {}
    with _INDICATOR_REGISTRY_LOCK:
        snapshot = dict(_INDICATOR_PLUGINS)
        try:
            # Clear colliding names only during isolated validation so re-validating
            # an existing plugin name does not falsely fail as duplicate.
            _INDICATOR_PLUGINS.clear()
            compiled = compile(tree, filename=filename, mode="exec")
            module = types.ModuleType("_indicator_validation_sandbox")
            module.__file__ = filename
            exec(compiled, module.__dict__)  # noqa: S102 - guarded by AST allowlist above
            registered_new = dict(_INDICATOR_PLUGINS)
        except Exception as exc:  # noqa: BLE001 - surface author execution errors
            tb = exc.__traceback__
            line: int | None = None
            while tb is not None:
                if tb.tb_frame.f_code.co_filename == filename:
                    line = tb.tb_lineno
                tb = tb.tb_next
            diagnostics.append(
                PluginDiagnostic(
                    level="error",
                    line=line,
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
            return PluginValidationReport(ok=False, diagnostics=tuple(diagnostics))
        finally:
            _INDICATOR_PLUGINS.clear()
            _INDICATOR_PLUGINS.update(snapshot)

    if not registered_new:
        return PluginValidationReport(
            ok=False,
            diagnostics=(
                PluginDiagnostic(
                    level="error",
                    message="No indicator plugins were registered via @register_indicator.",
                ),
            ),
        )

    for plugin in registered_new.values():
        diagnostics.extend(_smoke_test_plugin(plugin))

    has_error = any(d.level == "error" for d in diagnostics)
    return PluginValidationReport(
        ok=not has_error,
        plugin_names=tuple(sorted(registered_new.keys())),
        diagnostics=tuple(diagnostics),
    )


def save_and_reload_indicator_module(
    source: str,
    target_path: Path,
    *,
    module_name: str | None = None,
) -> PluginValidationReport:
    """Validate, atomically write, and reload an indicator plugin ``.py`` module."""
    report = validate_indicator_source(source, filename=str(target_path))
    if not report.ok:
        return report

    target_path.parent.mkdir(parents=True, exist_ok=True)
    previous_bytes: bytes | None = (
        target_path.read_bytes() if target_path.exists() else None
    )
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_path.parent,
            prefix=f".{target_path.stem}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(source)
        os.replace(tmp_path, target_path)
        tmp_path = None
    except OSError as exc:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        return PluginValidationReport(
            ok=False,
            diagnostics=(
                PluginDiagnostic(
                    level="error",
                    message=f"Failed to write {target_path}: {exc}",
                ),
            ),
        )

    resolved_module_name = module_name or f"_indicator_plugin_{target_path.stem}"
    with _INDICATOR_REGISTRY_LOCK:
        previous_registry = dict(_INDICATOR_PLUGINS)
        try:
            for plugin_name in report.plugin_names:
                _INDICATOR_PLUGINS.pop(plugin_name, None)
            spec = importlib.util.spec_from_file_location(resolved_module_name, target_path)
            if spec is None or spec.loader is None:
                raise ImportError(f"Could not create import spec for {target_path}.")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001 - roll back file and registry on failure
            _INDICATOR_PLUGINS.clear()
            _INDICATOR_PLUGINS.update(previous_registry)
            if previous_bytes is None:
                target_path.unlink(missing_ok=True)
            else:
                target_path.write_bytes(previous_bytes)
            return PluginValidationReport(
                ok=False,
                diagnostics=(
                    PluginDiagnostic(
                        level="error",
                        message=f"Failed to reload {target_path}: {type(exc).__name__}: {exc}",
                    ),
                ),
            )

    return report


__all__ = [
    "PluginDiagnostic",
    "PluginValidationReport",
    "save_and_reload_indicator_module",
    "validate_indicator_source",
]
