from __future__ import annotations

import datetime
from abc import ABC, abstractmethod
from typing import Any

from nautilus_trader.model import Bar

from trading_signal.factor import FACTOR_REGISTRY, Factor
from trading_signal.schemas import FactorConfig


def build_factor(
    factor_configs: list[FactorConfig], established_at: datetime.datetime
) -> list[Factor]:
    factors: list[Factor] = []
    for c in factor_configs:
        fc = FACTOR_REGISTRY.get(c.name)
        if fc is None:
            raise ValueError(f"Unknown factor {c.name!r} in FACTOR_REGISTRY.")
        f = fc(
            c.name,
            operator=c.operator,
            threshold=c.threshold,
            bar_buffer_size=c.bar_buffer_size,
            bar_spec_requirement=c.bar_spec_requirement,
            established_at=established_at,
        )
        factors.append(f)
    return factors


class BaseSignal(ABC):
    def __init__(
        self,
        name: str,
        factor_configs: list[FactorConfig],
        is_entry_signal: bool,
        is_exit_signal: bool,
        established_at: datetime.datetime,
    ) -> None:
        self.name = name
        self.factor_configs = factor_configs
        self.factors = build_factor(
            factor_configs=factor_configs, established_at=established_at
        )
        self.is_entry_signal = is_entry_signal
        self.is_exit_signal = is_exit_signal

    @abstractmethod
    def update(self, *args: Any, **kwargs: Any) -> None: ...

    @property
    @abstractmethod
    def signal(self) -> bool: ...

    @property
    @abstractmethod
    def metric(self) -> dict[Any, Any]: ...

    @property
    @abstractmethod
    def condition(self) -> dict[Any, Any]: ...


class ORBEntrySignal(BaseSignal):
    def update(self, bar: Bar) -> None:
        for f in self.factors:
            f.update(bar)

    @property
    def signal(self) -> bool:
        for f in self.factors:
            if not f.signal:
                return False
        return True

    @property
    def metric(self) -> dict[str, Any]:
        return {f.name: f.value for f in self.factors}

    @property
    def condition(self) -> dict[str, dict[str, Any]]:
        return {
            cfg.name: {"operator": cfg.operator, "threshold": cfg.threshold}
            for cfg in self.factor_configs
            if cfg.operator is not None and cfg.threshold is not None
        }


class ORBExitSignal(BaseSignal):
    def update(self, bar: Bar) -> None:
        for f in self.factors:
            f.update(bar)

    @property
    def signal(self) -> bool:
        for f in self.factors:
            if not f.signal:
                return False
        return True

    @property
    def metric(self) -> dict[str, Any]:
        return {f.name: f.value for f in self.factors}

    @property
    def condition(self) -> dict[str, dict[str, Any]]:
        return {
            cfg.name: {"operator": cfg.operator, "threshold": cfg.threshold}
            for cfg in self.factor_configs
            if cfg.operator is not None and cfg.threshold is not None
        }
