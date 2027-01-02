"""Typed SignalPlugin contract, context, StopTargetSpec, and source validator."""

from __future__ import annotations

import ast
import datetime
import importlib.util
import inspect
import os
import tempfile
import threading
import types
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar, overload, runtime_checkable
from zoneinfo import ZoneInfo

from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from pydantic import BaseModel, ConfigDict, Field, field_validator

from indicator.contract import IndicatorEvent
from indicator.runtime import IndicatorView
from indicator.validator import (
    PluginDiagnostic,
    PluginValidationReport,
    _check_ast_safety,  # pyright: ignore[reportPrivateUsage]
)
from watchlist.engine import WatchlistSnapshotView

SignalRole = Literal["entry", "exit", "both"]


class SessionContext(BaseModel):
    """Active market-local trading session metadata passed to signals."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trading_date_local: datetime.date
    market_tz: str = "America/New_York"
    market_open_utc: datetime.datetime | None = None
    market_close_utc: datetime.datetime | None = None
    is_rth: bool = True


class PositionContext(BaseModel):
    """Read-only snapshot of an open position passed to exit/both signals."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    instrument_id: str = Field(min_length=1)
    side: Literal["long", "short"]
    quantity: Decimal
    avg_entry_price: Decimal
    opened_at_utc: datetime.datetime | None = None
    opening_order_id: str | None = None


class StopTargetSpec(BaseModel):
    """Dynamic stop-loss, take-profit, trailing, or exit-reason directive."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stop_price: Decimal | None = None
    take_profit_price: Decimal | None = None
    trailing_offset: Decimal | None = None
    exit_reason: str | None = None


@dataclass(frozen=True)
class SignalContext:
    """Unified live evaluation context exposed to every ``SignalPlugin``."""

    event: IndicatorEvent
    timestamp_utc: datetime.datetime
    local_dt: datetime.datetime
    instrument_id: str
    indicators: IndicatorView
    watchlist: WatchlistSnapshotView
    session: SessionContext
    position: PositionContext | None = None


class SignalEvaluationResult(BaseModel):
    """Output returned by ``SignalState.evaluate(ctx)``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_triggered: bool = False
    exit_triggered: bool = False
    factor_scores: dict[str, float] = Field(default_factory=dict)
    stop_target: StopTargetSpec | None = None


class SignalBindingSpec(BaseModel):
    """Separates signal instance alias ``id`` from registered ``plugin_name``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    plugin_name: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    role_override: SignalRole | None = None
    indicator_bindings: dict[str, str] = Field(default_factory=dict)

    @field_validator("id", "plugin_name")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or stripped != value:
            raise ValueError(
                f"Signal binding identifier {value!r} must be non-empty without outer whitespace."
            )
        return stripped


@runtime_checkable
class SignalState(Protocol):
    """Per-instrument stateful signal evaluator."""

    def evaluate(self, ctx: SignalContext) -> SignalEvaluationResult: ...

    def reset_session(self) -> None: ...

    def reset(self) -> None: ...


P = TypeVar("P", bound=BaseModel)


@runtime_checkable
class SignalPlugin(Protocol[P]):
    """Unified contract for entry, exit, and combined signal plugins."""

    name: str
    description: str
    role: SignalRole
    params_model: type[P]
    required_indicators: tuple[str, ...]
    factor_names: tuple[str, ...]

    def create_state(self, params: P) -> SignalState: ...


class SignalPluginSummary(BaseModel):
    """Read-only metadata descriptor for a registered ``SignalPlugin``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    description: str
    role: SignalRole
    source_path: str | None = None
    required_indicators: tuple[str, ...] = ()
    factor_names: tuple[str, ...] = ()
    params_schema: dict[str, Any] = Field(default_factory=dict)


_SIGNAL_PLUGINS: dict[str, SignalPlugin[Any]] = {}
_SIGNAL_REGISTRY_LOCK = threading.RLock()
TSignal = TypeVar("TSignal", bound=SignalPlugin[Any])


def register_signal_plugin(plugin: SignalPlugin[Any]) -> SignalPlugin[Any]:
    """Register a ``SignalPlugin`` instance, rejecting invalid or duplicate names."""
    name = plugin.name.strip()
    if not name or name != plugin.name:
        raise ValueError(
            f"Signal plugin name {plugin.name!r} must be non-empty without outer whitespace."
        )
    with _SIGNAL_REGISTRY_LOCK:
        if name in _SIGNAL_PLUGINS:
            raise ValueError(
                f"Duplicate signal plugin name {name!r} is already registered."
            )
        _SIGNAL_PLUGINS[name] = plugin
    return plugin


@overload
def register_signal(plugin_or_cls: type[TSignal]) -> type[TSignal]: ...


@overload
def register_signal(plugin_or_cls: TSignal) -> TSignal: ...


def register_signal(
    plugin_or_cls: type[TSignal] | TSignal,
) -> type[TSignal] | TSignal:
    """Decorator or helper to register a ``SignalPlugin`` class or instance."""
    if isinstance(plugin_or_cls, type):
        register_signal_plugin(plugin_or_cls())
        return plugin_or_cls
    register_signal_plugin(plugin_or_cls)
    return plugin_or_cls


def unregister_signal_plugin(name: str) -> None:
    """Remove a registered signal plugin by name if present."""
    with _SIGNAL_REGISTRY_LOCK:
        _SIGNAL_PLUGINS.pop(name, None)


def list_signal_plugin_metadata() -> tuple[SignalPluginSummary, ...]:
    """Return read-only metadata descriptors for all currently registered signals."""
    with _SIGNAL_REGISTRY_LOCK:
        plugins = tuple(_SIGNAL_PLUGINS[name] for name in sorted(_SIGNAL_PLUGINS))
    summaries: list[SignalPluginSummary] = []
    for plugin in plugins:
        source_path: str | None = None
        try:
            source_path = inspect.getsourcefile(type(plugin))
        except (OSError, TypeError):
            source_path = None
        summaries.append(
            SignalPluginSummary(
                name=plugin.name,
                description=plugin.description,
                role=plugin.role,
                source_path=source_path,
                required_indicators=tuple(plugin.required_indicators),
                factor_names=tuple(plugin.factor_names),
                params_schema=plugin.params_model.model_json_schema(),
            )
        )
    return tuple(summaries)


def _synthetic_signal_context(plugin: SignalPlugin[Any]) -> SignalContext:
    ts_utc = datetime.datetime(2026, 1, 5, 14, 35, tzinfo=datetime.timezone.utc)
    ts_ns = int(ts_utc.timestamp() * 1_000_000_000)
    bar = Bar(
        bar_type=BarType.from_str("AAPL.SIM-1-MINUTE-LAST-EXTERNAL"),
        open=Price.from_str("100.0000"),
        high=Price.from_str("102.0000"),
        low=Price.from_str("99.5000"),
        close=Price.from_str("101.5000"),
        volume=Quantity.from_str("1000"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )
    ind_values = {key: 100.0 for key in plugin.required_indicators}
    position = PositionContext(
        instrument_id="AAPL.SIM",
        side="long",
        quantity=Decimal("10"),
        avg_entry_price=Decimal("100.00"),
        opened_at_utc=ts_utc,
    )
    return SignalContext(
        event=bar,
        timestamp_utc=ts_utc,
        local_dt=ts_utc.astimezone(ZoneInfo("America/New_York")),
        instrument_id="AAPL.SIM",
        indicators=IndicatorView(ind_values),
        watchlist=WatchlistSnapshotView(
            ranked_symbols=("AAPL.SIM",),
            snapshot_time_utc=ts_utc,
            rows={"AAPL.SIM": ind_values},
        ),
        session=SessionContext(trading_date_local=datetime.date(2026, 1, 5)),
        position=position if plugin.role in {"exit", "both"} else None,
    )


def _smoke_test_signal(plugin: SignalPlugin[Any]) -> list[PluginDiagnostic]:
    diagnostics: list[PluginDiagnostic] = []
    name = getattr(plugin, "name", "<unnamed>")
    if not isinstance(plugin, SignalPlugin):
        diagnostics.append(
            PluginDiagnostic(
                level="error",
                message=f"Plugin {name!r} does not satisfy the SignalPlugin protocol.",
            )
        )
        return diagnostics
    try:
        params = plugin.params_model()
    except Exception as exc:  # noqa: BLE001 - report author schema errors
        diagnostics.append(
            PluginDiagnostic(
                level="error",
                message=f"Signal {name!r} params_model default construction failed: {exc}",
            )
        )
        return diagnostics
    try:
        state = plugin.create_state(params)
        if not isinstance(state, SignalState):
            diagnostics.append(
                PluginDiagnostic(
                    level="error",
                    message=f"Signal {name!r} create_state() did not return a SignalState.",
                )
            )
            return diagnostics
        result = state.evaluate(_synthetic_signal_context(plugin))
        if not isinstance(result, SignalEvaluationResult):
            diagnostics.append(
                PluginDiagnostic(
                    level="error",
                    message=f"Signal {name!r} evaluate() must return SignalEvaluationResult.",
                )
            )
        state.reset_session()
        state.reset()
    except Exception as exc:  # noqa: BLE001 - surface author runtime errors
        diagnostics.append(
            PluginDiagnostic(
                level="error",
                message=f"Signal {name!r} smoke test failed: {exc}",
            )
        )
    return diagnostics


def validate_signal_source(
    source: str,
    *,
    filename: str = "<signal>",
) -> PluginValidationReport:
    """Validate signal plugin Python source without mutating the live registry."""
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

    registered_new: dict[str, SignalPlugin[Any]] = {}
    with _SIGNAL_REGISTRY_LOCK:
        snapshot = dict(_SIGNAL_PLUGINS)
        try:
            _SIGNAL_PLUGINS.clear()
            compiled = compile(tree, filename=filename, mode="exec")
            module = types.ModuleType("_signal_validation_sandbox")
            module.__file__ = filename
            exec(compiled, module.__dict__)  # noqa: S102 - guarded by AST safety check
            registered_new = dict(_SIGNAL_PLUGINS)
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
            _SIGNAL_PLUGINS.clear()
            _SIGNAL_PLUGINS.update(snapshot)

    if not registered_new:
        return PluginValidationReport(
            ok=False,
            diagnostics=(
                PluginDiagnostic(
                    level="error",
                    message="No signal plugins were registered via @register_signal.",
                ),
            ),
        )

    for plugin in registered_new.values():
        diagnostics.extend(_smoke_test_signal(plugin))

    has_error = any(d.level == "error" for d in diagnostics)
    return PluginValidationReport(
        ok=not has_error,
        plugin_names=tuple(sorted(registered_new.keys())),
        diagnostics=tuple(diagnostics),
    )


def save_and_reload_signal_module(
    source: str,
    target_path: Path,
    *,
    module_name: str | None = None,
) -> PluginValidationReport:
    """Validate, atomically write, and reload a signal plugin ``.py`` module."""
    report = validate_signal_source(source, filename=str(target_path))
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

    resolved_module_name = module_name or f"_signal_plugin_{target_path.stem}"
    with _SIGNAL_REGISTRY_LOCK:
        previous_registry = dict(_SIGNAL_PLUGINS)
        try:
            for plugin_name in report.plugin_names:
                _SIGNAL_PLUGINS.pop(plugin_name, None)
            spec = importlib.util.spec_from_file_location(resolved_module_name, target_path)
            if spec is None or spec.loader is None:
                raise ImportError(f"Could not create import spec for {target_path}.")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001 - roll back file and registry on failure
            _SIGNAL_PLUGINS.clear()
            _SIGNAL_PLUGINS.update(previous_registry)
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
    "PositionContext",
    "SessionContext",
    "SignalBindingSpec",
    "SignalContext",
    "SignalEvaluationResult",
    "SignalPlugin",
    "SignalPluginSummary",
    "SignalRole",
    "SignalState",
    "StopTargetSpec",
    "list_signal_plugin_metadata",
    "register_signal",
    "register_signal_plugin",
    "save_and_reload_signal_module",
    "unregister_signal_plugin",
    "validate_signal_source",
]
