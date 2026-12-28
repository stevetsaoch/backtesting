from __future__ import annotations

import datetime
import math
from abc import ABC, abstractmethod
from collections import deque
from typing import Any

from nautilus_trader.core.datetime import unix_nanos_to_dt
from nautilus_trader.model import Bar

TYPE_REGISTRY: dict[str, type] = {
    "float": float,
    "int": int,
    "str": str,
    "bool": bool,
    "datetime.date": datetime.date,
    "datetime.time": datetime.time,
    "datetime.datetime": datetime.datetime,
}


class IndicatorField(ABC):
    def __init__(
        self, bar_spec_requirement: str, bar_buffer_size: int | None
    ) -> None:
        self.bar_spec_requirement = bar_spec_requirement
        self.bar_buffer_size = bar_buffer_size

    @abstractmethod
    def update(
        self, bar: Bar
    ) -> float | datetime.time | datetime.date | datetime.datetime | None: ...

    @property
    @abstractmethod
    def value(
        self,
    ) -> float | datetime.time | datetime.date | datetime.datetime | None: ...

    @abstractmethod
    def reset(self) -> None: ...

    def _check_bar_spec(self, bar: Bar) -> bool:
        return (
            f"{bar.bar_type.spec.step}-{bar.bar_type.spec.aggregation}"
            == self.bar_spec_requirement
        )


class IntradayOpenField(IndicatorField):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._value_default: float = float("-inf")
        self._value: float = float("-inf")

    def update(self, bar: Bar) -> float | None:
        if not self._check_bar_spec(bar):
            return None
        if self._value == self._value_default:
            self._value = bar.open.as_double()
        return self._value

    @property
    def value(self) -> float:
        return self._value

    def reset(self) -> None:
        self._value = self._value_default


class IntradayHighField(IndicatorField):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._value_default: float = float("-inf")
        self._value: float = float("-inf")

    def update(self, bar: Bar) -> float | None:
        if not self._check_bar_spec(bar):
            return None
        self._value = max(self._value, bar.high.as_double())
        return self._value

    @property
    def value(self) -> float:
        return self._value

    def reset(self) -> None:
        self._value = self._value_default


class IntradayLowField(IndicatorField):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._value_default: float = float("inf")
        self._value: float = float("inf")

    def update(self, bar: Bar) -> float | None:
        if not self._check_bar_spec(bar):
            return None
        self._value = min(self._value, bar.low.as_double())
        return self._value

    @property
    def value(self) -> float:
        return self._value

    def reset(self) -> None:
        self._value = self._value_default


class IntradayHighUpdatedAtField(IndicatorField):
    def __init__(
        self, intraday_high: IndicatorField, *args: Any, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self._intraday_high = intraday_high
        self._last_value: Any = None
        self._value_default: datetime.time | None = None
        self._value: datetime.time | None = None

    def update(self, bar: Bar) -> datetime.time | None:
        if not self._check_bar_spec(bar):
            return None
        current = self._intraday_high.value
        if current != self._last_value:
            self._value = unix_nanos_to_dt(bar.ts_event).time()
            self._last_value = current
        return self._value

    @property
    def value(self) -> datetime.time | None:
        return self._value

    def reset(self) -> None:
        self._value = self._value_default
        self._last_value = None


class IntradayLowUpdatedAtField(IndicatorField):
    def __init__(
        self, intraday_low: IndicatorField, *args: Any, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self._intraday_low = intraday_low
        self._last_value: Any = None
        self._value_default: datetime.time | None = None
        self._value: datetime.time | None = None

    def update(self, bar: Bar) -> datetime.time | None:
        if not self._check_bar_spec(bar):
            return None
        current = self._intraday_low.value
        if current != self._last_value:
            self._value = unix_nanos_to_dt(bar.ts_event).time()
            self._last_value = current
        return self._value

    @property
    def value(self) -> datetime.time | None:
        return self._value

    def reset(self) -> None:
        self._value = self._value_default
        self._last_value = None


class IntradayTradingValueField(IndicatorField):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._value_default: float = 0.0
        self._value: float = 0.0

    def update(self, bar: Bar) -> float | None:
        if not self._check_bar_spec(bar):
            return None
        price = (
            bar.open.as_double()
            + bar.close.as_double()
            + bar.low.as_double()
            + bar.high.as_double()
        ) / 4
        self._value += price * bar.volume.as_double()
        return self._value

    @property
    def value(self) -> float:
        return self._value

    def reset(self) -> None:
        self._value = self._value_default


class IntradayAmplitudeField(IndicatorField):
    def __init__(
        self,
        intraday_high: IndicatorField,
        intraday_open: IndicatorField,
        intraday_low: IndicatorField,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._high = intraday_high
        self._low = intraday_low
        self._open = intraday_open
        self._value_default: float = float("-inf")
        self._value: float = float("-inf")

    def update(self, bar: Bar) -> float | None:
        if not self._check_bar_spec(bar):
            return None
        high = self._high.value
        low = self._low.value
        open_px = self._open.value
        if (
            not isinstance(high, (int, float))
            or not isinstance(low, (int, float))
            or not isinstance(open_px, (int, float))
        ):
            return None
        if (
            not math.isfinite(high)
            or not math.isfinite(low)
            or not math.isfinite(open_px)
            or open_px <= 0.0
        ):
            return None
        self._value = (high - low) / open_px
        return self._value

    @property
    def value(self) -> float:
        return self._value

    def reset(self) -> None:
        self._value = self._value_default


class IntradayATRField(IndicatorField):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._value_default: float = float("-inf")
        self._value: float = float("-inf")
        self.bars: deque[Bar] = deque(maxlen=self.bar_buffer_size)
        self.atr_n: deque[float] = deque(maxlen=self.bar_buffer_size)

    def update(self, bar: Bar) -> float | None:
        if not self._check_bar_spec(bar):
            return None
        self.bars.append(bar)
        self._atr()
        min_required = self.bar_buffer_size if self.bar_buffer_size is not None else 1
        if len(self.atr_n) >= min_required and len(self.atr_n) > 0:
            self._value = sum(self.atr_n) / len(self.atr_n)
        return self._value

    @property
    def value(self) -> float:
        return self._value

    def reset(self) -> None:
        self._value = self._value_default
        self.bars = deque(maxlen=self.bar_buffer_size)
        self.atr_n = deque(maxlen=self.bar_buffer_size)

    def _atr(self) -> None:
        if len(self.bars) < 2:
            return
        tr = max(
            self.bars[-1].high.as_double() - self.bars[-1].low.as_double(),
            abs(self.bars[-1].high.as_double() - self.bars[-2].close.as_double()),
            abs(self.bars[-1].low.as_double() - self.bars[-2].close.as_double()),
        )
        self.atr_n.append(tr)
