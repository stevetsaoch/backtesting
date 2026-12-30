from __future__ import annotations

import datetime
from collections.abc import Callable, Sequence
from typing import Protocol

from market_data.provider.calendar import TradingCalendarService
from market_data.provider.corporate_actions import CorporateActionIndex
from market_data.provider.lookback import (
    WarmupDeltaSpec,
    resolve_warmup_start_datetime,
)
from market_data.schemas import NautilusBarIndexRecord

VALID_CATALOG_STATUSES = frozenset({"transformed", "audited_match", "replaced"})


class AssetReader(Protocol):
    def get_symbols(
        self,
        exchanges: Sequence[str] | None = None,
        status: str | None = None,
        statuses: Sequence[str] | None = None,
        asset_class: str | None = None,
    ) -> list[str]: ...


class NautilusIndexReader(Protocol):
    def get_by_symbols(
        self,
        symbols: Sequence[str],
        bar_type_suffix: str | None = None,
    ) -> dict[tuple[str, str, int, int], NautilusBarIndexRecord]: ...


class UniverseProvider(Protocol):
    def get_symbols(
        self,
        start_dt: datetime.datetime | datetime.date,
        end_dt: datetime.datetime | datetime.date,
    ) -> list[str]: ...


def iter_year_months(
    start_dt: datetime.datetime | datetime.date,
    end_dt: datetime.datetime | datetime.date,
) -> list[tuple[int, int]]:
    """Return sorted ``(year, month)`` tuples covering ``[start_dt, end_dt]`` inclusive."""
    start_d = start_dt.date() if isinstance(start_dt, datetime.datetime) else start_dt
    end_d = end_dt.date() if isinstance(end_dt, datetime.datetime) else end_dt
    if start_d > end_d:
        return []

    months: list[tuple[int, int]] = []
    y, m = start_d.year, start_d.month
    while (y, m) <= (end_d.year, end_d.month):
        months.append((y, m))
        if m == 12:
            y += 1
            m = 1
        else:
            m += 1
    return months


class StaticUniverseProvider:
    """UniverseProvider returning a fixed, deduplicated list of symbols."""

    def __init__(self, symbols: Sequence[str]) -> None:
        self._symbols = sorted({s.upper() for s in symbols})

    def get_symbols(
        self,
        start_dt: datetime.datetime | datetime.date,
        end_dt: datetime.datetime | datetime.date,
    ) -> list[str]:
        return list(self._symbols)


class PostgresUniverseProvider:
    """UniverseProvider backed by ``market_data.assets`` and ``market_data.nautilus_bar_index``.

    Optionally excludes symbols that have corporate actions in the requested window.
    """

    def __init__(
        self,
        *,
        asset_repo: AssetReader,
        nautilus_index_repo: NautilusIndexReader,
        venue: str,
        bar_type_suffix: str = "1-MINUTE-LAST-EXTERNAL",
        exchanges: Sequence[str] | None = ("AMEX", "NASDAQ", "NYSE"),
        statuses: Sequence[str] | None = ("active",),
        asset_class: str | None = "us_equity",
        require_complete_months: bool = True,
        corporate_action_index: CorporateActionIndex | None = None,
        exclude_action_types: Sequence[str] | None = None,
        coverage_start_resolver: Callable[
            [datetime.datetime | datetime.date], datetime.datetime | datetime.date
        ]
        | None = None,
        warmup_delta_preset: WarmupDeltaSpec | None = None,
        calendar_service: TradingCalendarService | None = None,
    ) -> None:
        self._asset_repo = asset_repo
        self._nautilus_index_repo = nautilus_index_repo
        self._venue = venue.upper()
        self._bar_type_suffix = bar_type_suffix
        self._exchanges = list(exchanges) if exchanges is not None else None
        self._statuses = list(statuses) if statuses is not None else None
        self._asset_class = asset_class
        self._require_complete_months = require_complete_months
        self._corporate_action_index = corporate_action_index
        self._exclude_action_types = (
            list(exclude_action_types) if exclude_action_types is not None else None
        )
        self._coverage_start_resolver = coverage_start_resolver
        self._warmup_delta_preset = warmup_delta_preset
        self._calendar_service = calendar_service

    def _resolve_coverage_start(
        self,
        start_dt: datetime.datetime | datetime.date,
        coverage_start_dt: datetime.datetime | datetime.date | None,
    ) -> datetime.date:
        start_d = start_dt.date() if isinstance(start_dt, datetime.datetime) else start_dt
        candidate: datetime.datetime | datetime.date | None = coverage_start_dt
        if candidate is None and self._coverage_start_resolver is not None:
            candidate = self._coverage_start_resolver(start_dt)
        elif candidate is None and self._warmup_delta_preset is not None:
            start_as_dt = (
                start_dt
                if isinstance(start_dt, datetime.datetime)
                else datetime.datetime.combine(start_dt, datetime.time.min)
            )
            candidate = resolve_warmup_start_datetime(
                start_as_dt, self._warmup_delta_preset, self._calendar_service
            )
        if candidate is None:
            return start_d
        cand_d = candidate.date() if isinstance(candidate, datetime.datetime) else candidate
        return min(cand_d, start_d)

    def get_symbols(
        self,
        start_dt: datetime.datetime | datetime.date,
        end_dt: datetime.datetime | datetime.date,
        *,
        coverage_start_dt: datetime.datetime | datetime.date | None = None,
    ) -> list[str]:
        candidates = self._asset_repo.get_symbols(
            exchanges=self._exchanges,
            statuses=self._statuses,
            asset_class=self._asset_class,
        )
        if not candidates:
            return []

        coverage_start = self._resolve_coverage_start(start_dt, coverage_start_dt)
        months = iter_year_months(coverage_start, end_dt)
        if not months:
            return []

        index_map = self._nautilus_index_repo.get_by_symbols(
            candidates,
            bar_type_suffix=self._bar_type_suffix,
        )

        selected: list[str] = []
        for sym in candidates:
            bar_type_str = f"{sym.upper()}.{self._venue}-{self._bar_type_suffix}"
            valid_count = 0
            for ym in months:
                rec = index_map.get((sym, bar_type_str, ym[0], ym[1]))
                if rec is not None and rec.status in VALID_CATALOG_STATUSES:
                    valid_count += 1

            if self._require_complete_months:
                if valid_count == len(months):
                    selected.append(sym)
            elif valid_count > 0:
                selected.append(sym)

        if selected and self._corporate_action_index is not None:
            s_date = start_dt.date() if isinstance(start_dt, datetime.datetime) else start_dt
            e_date = end_dt.date() if isinstance(end_dt, datetime.datetime) else end_dt
            excluded = self._corporate_action_index.get_symbols_with_actions(
                symbols=selected,
                start_date=s_date,
                end_date=e_date,
                action_types=self._exclude_action_types,
            )
            if excluded:
                selected = [sym for sym in selected if sym not in excluded]

        return selected
