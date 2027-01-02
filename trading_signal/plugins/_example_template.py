"""Template for custom signal plugins.

Files starting with ``_`` are skipped by ``discover_signal_plugins()``.
Copy this file without the leading underscore and decorate your class with
``@register_signal`` to auto-register it.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from trading_signal.contract import (
    SignalContext,
    SignalEvaluationResult,
    SignalRole,
    SignalState,
)


class ExampleSignalParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _ExampleSignalState:
    def evaluate(self, ctx: SignalContext) -> SignalEvaluationResult:
        del ctx
        return SignalEvaluationResult()

    def reset_session(self) -> None:
        return

    def reset(self) -> None:
        return


# @register_signal  # Uncomment in your real plugin file.
class ExampleSignalPlugin:
    name: str = "example_signal"
    description: str = "Minimal template signal plugin."
    role: SignalRole = "entry"
    params_model: type[ExampleSignalParams] = ExampleSignalParams
    required_indicators: tuple[str, ...] = ()
    factor_names: tuple[str, ...] = ()

    def create_state(self, params: ExampleSignalParams) -> SignalState:
        del params
        return _ExampleSignalState()
