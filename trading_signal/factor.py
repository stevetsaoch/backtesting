from __future__ import annotations

import datetime
from abc import ABC, abstractmethod
from collections import deque
from typing import Any

from nautilus_trader.core.datetime import unix_nanos_to_dt
from nautilus_trader.model import Bar

from schemas import Operator


def _to_naive_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(datetime.UTC).replace(tzinfo=None)


class Factor(ABC):
    def __init__(
        self,
        name: str,
        operator: Operator,
        threshold: float,
        bar_buffer_size: int,
        bar_spec_requirement: str,
        established_at: datetime.datetime,
    ) -> None:
        self.name = name
        self.operator = operator
        self.threshold = threshold
        self.bar_buffer_size = bar_buffer_size
        self.bar_spec_requirement = bar_spec_requirement
        self._established_at = _to_naive_utc(established_at)

    @abstractmethod
    def update(self, *args: Any, **kwargs: Any) -> None: ...

    @property
    @abstractmethod
    def signal(self) -> bool: ...

    @property
    @abstractmethod
    def value(self) -> float | int | dict[str, Any]: ...

    def _check_bar_spec(self, bar: Bar) -> bool:
        return (
            f"{bar.bar_type.spec.step}-{bar.bar_type.spec.aggregation}"
            == self.bar_spec_requirement
        )


class CLVFactor(Factor):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.clv: float = 0.0
        self.stage: int = 0
        self.bars: deque[Bar] = deque(maxlen=max(1, self.bar_buffer_size))

    @property
    def signal(self) -> bool:
        if len(self.bars) < self.bar_buffer_size:
            return False
        return self.stage == 1

    @property
    def value(self) -> float:
        return self.clv

    def update(self, bar: Bar) -> None:
        if not self._check_bar_spec(bar):
            return

        self.bars.append(bar)
        if len(self.bars) >= self.bar_buffer_size:
            latest = self.bars[-1]
            high = latest.high.as_double()
            low = latest.low.as_double()
            close = latest.close.as_double()
            if high == low:
                clv = 0.0
            else:
                clv = ((close - low) - (high - close)) / (high - low)

            self.clv = clv
            op = self.operator.to_operator()
            if op is None:
                raise ValueError(f"Unsupported operator: {self.operator!r}")
            self.stage = 1 if op(clv, self.threshold) else 0


class TwoBarHigherCloseFactor(Factor):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.stage: int = 0
        self.bars: deque[Bar] = deque(maxlen=max(2, self.bar_buffer_size))
        self.spread: float = float("-inf")

    @property
    def signal(self) -> bool:
        if len(self.bars) < max(2, self.bar_buffer_size):
            return False
        return self.stage == 1

    @property
    def value(self) -> float:
        return self.spread

    def update(self, bar: Bar) -> None:
        if not self._check_bar_spec(bar):
            return

        self.bars.append(bar)
        if len(self.bars) >= 2:
            v = self.bars[-1].close.as_double() - self.bars[-2].close.as_double()
            self.spread = v
            op = self.operator.to_operator()
            if op is None:
                raise ValueError(f"Unsupported operator: {self.operator!r}")
            self.stage = 1 if op(v, self.threshold) else 0


class OneHourNoNewHigh(Factor):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.stage: int = 0
        self.bars: deque[Bar] = deque(maxlen=max(1, self.bar_buffer_size))
        self._highest_price: float = float("-inf")
        self._updated_at: datetime.datetime = self._established_at
        self._current_datetime: datetime.datetime | None = None

    @property
    def signal(self) -> bool:
        if self._current_datetime is None:
            return False
        return (self._current_datetime - self._updated_at) > datetime.timedelta(
            hours=1
        )

    @property
    def value(self) -> dict[str, str | None]:
        return {
            "updated_at": str(self._updated_at),
            "current_datetime": (
                str(self._current_datetime)
                if self._current_datetime is not None
                else None
            ),
        }

    def update(self, bar: Bar) -> None:
        if not self._check_bar_spec(bar):
            return

        self.bars.append(bar)
        bar_dt = _to_naive_utc(unix_nanos_to_dt(bar.ts_event))
        self._current_datetime = bar_dt
        if bar.high.as_double() > self._highest_price:
            self._highest_price = bar.high.as_double()
            self._updated_at = bar_dt


FACTOR_REGISTRY: dict[str, type[Factor]] = {
    "clv": CLVFactor,
    "two_bar_higher_close": TwoBarHigherCloseFactor,
    "one_hour_no_new_high": OneHourNoNewHigh,
}
