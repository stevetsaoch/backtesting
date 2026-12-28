from __future__ import annotations

import datetime
from collections.abc import Iterator
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from loguru import logger

from candidate.schemas import RankingPresetInbound
from indicator.schemas import IndicatorFieldPresetInbound, IndicatorMetaPresetInbound
from market_data.provider.calendar import TradingCalendarService
from market_data.provider.universe import UniverseProvider
from mission.builder import MissionConfigBuilder
from mission.schemas import (
    MissionOutbound,
    MissionRecord,
    RunParams,
    RunRecord,
)
from mission.store import MissionStore
from preset.repository import expand_preset
from preset.schemas import PresetInbound, PresetOutbound
from schemas import (
    BacktestingPresetInbound,
    BarPresetInbound,
    CatalogPresetInbound,
    ManagerPresetInbound,
    VenuePresetInbound,
    WarmupDataDatetimeDeltaPresetInbound,
)
from trading_rule.schemas import TradingRulePresetInbound
from trading_signal.schemas import FactorPresetInbound, SignalMetaPresetInbound

Window = tuple[datetime.datetime, datetime.datetime]


def _utc_now_naive() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


class MissionManager:
    """Coordinates run lifecycle, preset expansion, and mission persistence via ``MissionStore``."""

    def __init__(
        self,
        *,
        store: MissionStore,
        builder: MissionConfigBuilder,
        preset_name: str,
        window_size: int,
        window_unit: Literal["day", "month"],
        is_window_size: int,
        oos_window_size: int,
        cycle: int,
        start_date: datetime.date,
        universe_provider: UniverseProvider,
        calendar_service: TradingCalendarService | None = None,
    ) -> None:
        self._store = store
        self._builder = builder
        self._preset_name = preset_name
        self._params = RunParams(
            window_size=window_size,
            window_unit=window_unit,
            is_window_size=is_window_size,
            oos_window_size=oos_window_size,
            cycle=cycle,
            start_date=start_date,
        )
        self._universe_provider = universe_provider
        self._calendar_service = calendar_service

    def prepare_run(
        self,
        preset: PresetOutbound,
        *,
        run_id: UUID | None = None,
        new_run: bool = False,
    ) -> UUID:
        """Resolve an existing run to resume or create and populate a new run."""
        if run_id is not None and new_run:
            raise ValueError("Cannot specify both run_id and new_run=True.")

        if run_id is not None:
            existing = self._store.get_run(run_id)
            if existing is None:
                raise ValueError(f"Run '{run_id}' not found in MissionStore.")
            if existing.preset_name != self._preset_name:
                raise ValueError(
                    f"Run '{run_id}' belongs to preset '{existing.preset_name}', "
                    f"not '{self._preset_name}'."
                )
            if existing.status == "completed":
                raise ValueError(
                    f"Run '{run_id}' is already completed. Pass --new-run to start a new run."
                )
            recovered = self._store.reset_running_missions(existing.run_id)
            if recovered:
                logger.warning(
                    "Recovered {} stranded 'running' mission(s) to 'pending' for run {}",
                    recovered,
                    existing.run_id,
                )
            logger.info(
                "Resuming explicit run {} for preset '{}'",
                run_id,
                existing.preset_name,
            )
            return existing.run_id

        if not new_run:
            latest = self._store.get_latest_active_run(self._preset_name)
            if latest is not None:
                if latest.params != self._params:
                    logger.warning(
                        "Resuming active run {} with stored params {} (CLI params {} differ).",
                        latest.run_id,
                        latest.params,
                        self._params,
                    )
                recovered = self._store.reset_running_missions(latest.run_id)
                if recovered:
                    logger.warning(
                        "Recovered {} stranded 'running' mission(s) to 'pending' for run {}",
                        recovered,
                        latest.run_id,
                    )
                logger.info(
                    "Resuming latest active run {} for preset '{}'",
                    latest.run_id,
                    self._preset_name,
                )
                return latest.run_id

        return self._create_and_populate_run(preset)

    def _create_and_populate_run(self, preset: PresetOutbound) -> UUID:
        now = _utc_now_naive()
        run_id = uuid4()
        run_record = RunRecord(
            run_id=run_id,
            preset_name=self._preset_name,
            params=self._params,
            status="active",
            created_at=now,
            updated_at=now,
        )

        expanded = expand_preset(preset)
        indexed_presets = [(idx, p) for idx, p in enumerate(expanded, start=1)]

        walk_forward_windows = self._generate_walk_forward_windows(
            window_size=self._params.window_size,
            window_unit=self._params.window_unit,
            cycle=self._params.cycle,
            start_date=self._params.start_date,
            is_window_size=self._params.is_window_size,
            oos_window_size=self._params.oos_window_size,
        )

        symbols_by_window: dict[Window, list[str]] = {}
        for windows_by_kind in walk_forward_windows.values():
            for pair in windows_by_kind["is"]:
                if pair not in symbols_by_window:
                    symbols_by_window[pair] = self._universe_provider.get_symbols(
                        pair[0], pair[1]
                    )

        mission_index = 1
        missions: list[MissionRecord] = []
        oos_missions: list[MissionRecord] = []

        for cycle_key, windows_by_kind in walk_forward_windows.items():
            for preset_index, preset_item in indexed_presets:
                for pair in windows_by_kind["is"]:
                    inbound = self._outbound_preset_to_inbound_preset(
                        pair, preset_item, symbols=symbols_by_window[pair]
                    )
                    missions.append(
                        MissionRecord(
                            run_id=run_id,
                            mission_id=str(mission_index),
                            name=f"c|{cycle_key}|is|prest|{preset_index}",
                            cycle=cycle_key,
                            kind="is",
                            preset_index=preset_index,
                            data_start_datetime=pair[0],
                            data_end_datetime=pair[1],
                            config=inbound,
                            status="pending",
                        )
                    )
                    mission_index += 1

            for pair in windows_by_kind["oos"]:
                oos_missions.append(
                    MissionRecord(
                        run_id=run_id,
                        mission_id=str(mission_index),
                        name=f"c|{cycle_key}|oos",
                        cycle=cycle_key,
                        kind="oos",
                        preset_index=None,
                        data_start_datetime=pair[0],
                        data_end_datetime=pair[1],
                        config=None,
                        status="pending",
                    )
                )
                mission_index += 1

        self._store.create_run_with_missions(
            run_record, indexed_presets, missions + oos_missions
        )
        logger.info(
            "Created run {} for preset '{}' with {} presets, {} IS missions, {} OOS missions",
            run_id,
            self._preset_name,
            len(indexed_presets),
            len(missions),
            len(oos_missions),
        )
        return run_id

    def iter_pending_mission_configs(
        self,
        run_id: UUID,
        *,
        symbol_size: int | None = None,
    ) -> Iterator[MissionOutbound]:
        pending = self._store.list_pending_missions(run_id, kind="is")
        for record in pending:
            mission_inbound = record.to_mission_inbound()
            yield self._builder.build(mission_inbound, symbol_size=symbol_size)

    def mark_pending(self, run_id: UUID, mission_id: str) -> None:
        self._store.mark_mission_pending(run_id, mission_id)

    def mark_running(self, run_id: UUID, mission_id: str) -> None:
        self._store.mark_mission_running(run_id, mission_id)

    def mark_completed(
        self,
        run_id: UUID,
        mission_id: str,
        *,
        ending_balance: Decimal | None = None,
    ) -> None:
        self._store.mark_mission_completed(
            run_id, mission_id, ending_balance=ending_balance
        )

    def mark_failed(self, run_id: UUID, mission_id: str, error_message: str) -> None:
        self._store.mark_mission_failed(run_id, mission_id, error_message)

    def get_last_completed_balance(self, run_id: UUID, name: str) -> Decimal | None:
        return self._store.get_last_completed_balance(run_id, name)

    def finalize_run_if_done(self, run_id: UUID) -> bool:
        if not self._store.has_unfinished_missions(run_id, kind="is"):
            self._store.update_run_status(run_id, "completed")
            logger.info("Run {} marked completed (all IS missions finished).", run_id)
            return True
        return False

    def _outbound_preset_to_inbound_preset(
        self,
        window_pair: Window,
        preset: PresetOutbound,
        *,
        symbols: list[str] | None = None,
    ) -> PresetInbound:
        catalog_preset = preset.catalog_preset
        warmup_data_delta_preset = WarmupDataDatetimeDeltaPresetInbound.model_validate(
            catalog_preset.warmup_data_delta_preset.model_dump()
        )

        start, end = window_pair
        resolved_symbols = (
            symbols
            if symbols is not None
            else self._universe_provider.get_symbols(start, end)
        )
        in_catalog_preset = CatalogPresetInbound(
            warmup_data_delta_preset=warmup_data_delta_preset,
            symbols=resolved_symbols,
            catalog_path=catalog_preset.catalog_path,
            bar_presets=[
                BarPresetInbound.model_validate(bpo.model_dump())
                for bpo in catalog_preset.bar_presets
            ],
        )

        return PresetInbound(
            indicator_field_presets=[
                IndicatorFieldPresetInbound.model_validate(ifpo.model_dump())
                for ifpo in preset.indicator_field_presets
            ],
            indicator_meta_presets=[
                IndicatorMetaPresetInbound.model_validate(impo.model_dump())
                for impo in preset.indicator_meta_presets
            ],
            trading_signal_factor_presets=[
                FactorPresetInbound.model_validate(sfpo.model_dump())
                for sfpo in preset.trading_signal_factor_presets
            ],
            trading_signal_meta_presets=[
                SignalMetaPresetInbound.model_validate(smpo.model_dump())
                for smpo in preset.trading_signal_meta_presets
            ],
            candidate_ranking_preset=RankingPresetInbound.model_validate(
                preset.candidate_ranking_preset.model_dump()
            ),
            trading_rule_preset=TradingRulePresetInbound.model_validate(
                preset.trading_rule_preset.model_dump()
            ),
            manager_preset=ManagerPresetInbound.model_validate(
                preset.manager_preset.model_dump()
            ),
            venue_preset=VenuePresetInbound.model_validate(
                preset.venue_preset.model_dump()
            ),
            catalog_preset=in_catalog_preset,
            backtesting_preset=BacktestingPresetInbound.model_validate(
                preset.backtesting_preset.model_dump()
            ),
        )

    @staticmethod
    def _add_months(first_of_month: datetime.date, n: int) -> datetime.date:
        """Return the first day of the month n months after first_of_month."""
        total = first_of_month.year * 12 + (first_of_month.month - 1) + n
        return datetime.date(total // 12, total % 12 + 1, 1)

    def _window_bounds(
        self,
        start_date: datetime.date,
        window_size: int,
        window_unit: Literal["day", "month"],
        index: int,
    ) -> tuple[datetime.date, datetime.date]:
        if window_unit == "day":
            start = start_date + datetime.timedelta(days=index * window_size)
            end = start + datetime.timedelta(days=window_size - 1)
            return start, end

        month_start = self._add_months(start_date.replace(day=1), index * window_size)
        start = max(month_start, start_date)
        end = self._add_months(month_start, window_size) - datetime.timedelta(days=1)
        return start, end

    def _to_datetime_range(self, start: datetime.date, end: datetime.date) -> Window:
        if self._calendar_service is not None:
            return self._calendar_service.resolve_trading_window_utc(start, end)
        return (
            datetime.datetime.combine(start, datetime.time.min),
            datetime.datetime.combine(end, datetime.time(23, 59, 59)),
        )

    def _generate_walk_forward_windows(
        self,
        window_size: int,
        window_unit: Literal["day", "month"],
        cycle: int,
        start_date: datetime.date,
        is_window_size: int,
        oos_window_size: int,
    ) -> dict[str, dict[str, list[Window]]]:
        if window_unit not in ("day", "month"):
            raise ValueError(
                f"window_unit must be 'day' or 'month', got {window_unit!r}"
            )
        for name, value in (
            ("window_size", window_size),
            ("cycle", cycle),
            ("is_window_size", is_window_size),
            ("oos_window_size", oos_window_size),
        ):
            if value < 1:
                raise ValueError(f"{name} must be >= 1, got {value}")

        def _window(index: int) -> Window:
            return self._to_datetime_range(
                *self._window_bounds(start_date, window_size, window_unit, index)
            )

        result: dict[str, dict[str, list[Window]]] = {}
        for c in range(1, cycle + 1):
            offset = (c - 1) * oos_window_size
            result[str(c)] = {
                "is": [_window(offset + i) for i in range(is_window_size)],
                "oos": [
                    _window(offset + is_window_size + j) for j in range(oos_window_size)
                ],
            }
        return result
