from __future__ import annotations

import datetime
from abc import ABC, abstractmethod
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import pandas as pd
from nautilus_trader.indicators.base import Indicator
from nautilus_trader.model import InstrumentId

from event.manager import EventManager
from event.schemas import Event, EventPayload, EventType
from indicator.field import TYPE_REGISTRY
from indicator.schemas import IndicatorFieldConfig, IndicatorMeta
from protocols.provider import ClockProvider


class WatchlistCreatedEvent(Event):
    event_type: EventType = EventType.CREATE_WATCHLIST


@dataclass(frozen=True)
class WatchListManagerMeta:
    watchlist_manager_name: str
    indicator_meta_set: list[IndicatorMeta]
    snapshot_time: datetime.time | None = None


class WatchListManager(ABC):
    COL_INSTRUMENT_ID = "instrument_id"

    def __init__(
        self,
        indicator_meta_set: list[IndicatorMeta],
        snapshot_time: datetime.time | None,
        indicator_instrument_map: dict[str, dict[InstrumentId, Indicator]],
        clock_provider: ClockProvider,
        event_manager: EventManager,
    ) -> None:
        self._field_configs: dict[str, IndicatorFieldConfig] = {
            f.name: f
            for indicator_meta in indicator_meta_set
            for f in indicator_meta.field_configs
        }
        self._indicator_instrument_map: dict[str, dict[InstrumentId, Indicator]] = (
            indicator_instrument_map
        )
        self._snapshot_time = snapshot_time
        self._snapshot_data: pd.DataFrame = pd.DataFrame()
        self._is_watchlist_ready: bool = False
        self._data: pd.DataFrame = pd.DataFrame()
        self._watchlist: list[InstrumentId] = []
        self._clock_provider = clock_provider
        self._event_manager = event_manager

    @property
    @abstractmethod
    def is_watchlist_ready(self) -> bool: ...

    @property
    @abstractmethod
    def data(self) -> pd.DataFrame: ...

    @property
    @abstractmethod
    def snapshot_data(self) -> pd.DataFrame: ...

    @property
    @abstractmethod
    def watchlist(self) -> list[InstrumentId]: ...

    @abstractmethod
    def update(self, time: datetime.time) -> None: ...

    @abstractmethod
    def reset(self) -> None: ...

    @abstractmethod
    def _build_watchlist(self) -> list[InstrumentId]: ...

    @abstractmethod
    def _build_dataframe(self) -> pd.DataFrame: ...

    @abstractmethod
    def _build_empty_dataframe(self) -> pd.DataFrame: ...


class ORBWatchListManager(WatchListManager):
    @property
    def data(self) -> pd.DataFrame:
        self._data = self._build_dataframe()
        return self._data

    @property
    def snapshot_data(self) -> pd.DataFrame:
        return self._snapshot_data

    @property
    def is_watchlist_ready(self) -> bool:
        return self._is_watchlist_ready

    @property
    def watchlist(self) -> list[InstrumentId]:
        return self._watchlist

    def update(self, time: datetime.time) -> None:
        if not self._snapshot_data.empty or self._snapshot_time is None:
            return

        if time >= self._snapshot_time:
            self._watchlist = self._build_watchlist()
            self._snapshot_data = self._build_dataframe()
            self._is_watchlist_ready = True
            event = self._create_watchlist_event(
                self._snapshot_data, is_snapshot=True, result=self._watchlist
            )
            self._event_manager.add(event)

    def reset(self) -> None:
        self._snapshot_data = pd.DataFrame()
        self._is_watchlist_ready = False
        self._data = pd.DataFrame()
        self._watchlist = []

    def _create_watchlist_event(
        self, data: pd.DataFrame, is_snapshot: bool, result: list[InstrumentId]
    ) -> WatchlistCreatedEvent:
        condition = {
            cfg.name: {"operator": cfg.operator, "threshold": cfg.threshold}
            for cfg in self._field_configs.values()
            if cfg.operator is not None and cfg.threshold is not None
        }
        file_name = (
            "snapshot_indicator_data" if is_snapshot else "latest_indicator_data"
        )
        result_strs = [str(r) for r in result]
        payload = EventPayload(
            condition=condition,
            result=result_strs,
            reference_file_name=file_name,
            reference_data=data,
        )
        return WatchlistCreatedEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=payload,
        )

    def _build_watchlist(self) -> list[InstrumentId]:
        wld: dict[InstrumentId, list[bool]] = defaultdict(list)
        for ind_pair in self._indicator_instrument_map.values():
            for iid, ind in ind_pair.items():
                result: list[bool] = []
                ind_any: Any = ind
                for name, value in ind_any.get().items():
                    cfg: IndicatorFieldConfig = self._field_configs[name]
                    if cfg.threshold is None or cfg.operator is None:
                        continue
                    op = cfg.operator.to_operator()
                    if op is None:
                        raise ValueError(f"Unsupported operator: {cfg.operator!r}")
                    result.append(bool(op(value, cfg.threshold)))
                wld[iid].extend(result)

        return [iid for iid, results in wld.items() if results and all(results)]

    def _build_dataframe(self) -> pd.DataFrame:
        edf = self._build_empty_dataframe()
        for v in self._indicator_instrument_map.values():
            for iid, ind in v.items():
                ind_any: Any = ind
                data: dict[str, Any] = ind_any.get()
                iid_str = str(iid)
                if iid_str not in edf[self.COL_INSTRUMENT_ID].values:
                    edf.loc[len(edf), self.COL_INSTRUMENT_ID] = iid_str
                edf.loc[edf[self.COL_INSTRUMENT_ID] == iid_str, list(data.keys())] = (
                    list(data.values())
                )
        return edf

    def _build_empty_dataframe(self) -> pd.DataFrame:
        fields: dict[str, pd.Series] = {
            self.COL_INSTRUMENT_ID: pd.Series(dtype="string")
        }
        for cfg in self._field_configs.values():
            field_type = TYPE_REGISTRY.get(cfg.field_type)
            if field_type in (int, float, bool, str):
                dtype: Any = field_type
            elif field_type is datetime.datetime:
                dtype = "datetime64[ns]"
            elif field_type in (datetime.time, datetime.date):
                dtype = "object"
            else:
                raise ValueError(
                    f"Unsupported indicator field_type {cfg.field_type!r} for field {cfg.name!r}."
                )
            fields[cfg.name] = pd.Series(dtype=dtype)

        return pd.DataFrame(fields)

    def get_snapshot_intraday_high(self, instrument_id: InstrumentId) -> float:
        return float(
            self.snapshot_data.loc[
                self.snapshot_data[self.COL_INSTRUMENT_ID] == str(instrument_id),
                "intraday_high",
            ].item()
        )

    def get_snapshot_intraday_low(self, instrument_id: InstrumentId) -> float:
        return float(
            self.snapshot_data.loc[
                self.snapshot_data[self.COL_INSTRUMENT_ID] == str(instrument_id),
                "intraday_low",
            ].item()
        )
