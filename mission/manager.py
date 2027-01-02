from __future__ import annotations

import datetime
import os
from collections.abc import Callable, Iterator, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from loguru import logger

from market_data.provider.calendar import TradingCalendarService
from market_data.provider.lookback import (
    WarmupDeltaSpec,
    resolve_warmup_start_datetime,
)
from market_data.provider.prefilter import (
    CoarsePreFilterUniverseProvider,
    DiagnosticUniverseProvider,
    PreFilterDiagnostics,
)
from market_data.provider.universe import (
    PostgresUniverseProvider,
    UniverseProvider,
)
from mission.builder import MissionConfigBuilder
from mission.schemas import (
    MissionKind,
    MissionOutbound,
    MissionRecord,
    PreFilterAuditReport,
    RunParams,
    RunRecord,
    WindowPreFilterAudit,
)
from mission.store import MissionStore
from oos.schemas import OOSCycleReport, OOSStatus, PresetEvaluation
from preset.expander import expand_preset
from preset.schemas import Preset, UniversePreFilterConfig

Window = tuple[datetime.datetime, datetime.datetime]


def _local_now_naive() -> datetime.datetime:
    return datetime.datetime.now()


class MissionManager:
    """Coordinates run lifecycle, preset expansion, and mission persistence via ``MissionStore``."""

    PREFILTER_AUDIT_FILENAME = "prefilter_audit.json"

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
        embargo_days: int = 0,
        audit_output_dir: Path | None = None,
    ) -> None:
        if embargo_days < 0:
            raise ValueError(f"embargo_days must be >= 0, got {embargo_days}")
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
            embargo_days=embargo_days,
        )
        self._universe_provider = universe_provider
        self._calendar_service = calendar_service
        self._audit_output_dir = audit_output_dir
        self._prefilter_audits: dict[UUID, list[WindowPreFilterAudit]] = {}

    def set_audit_output_dir(self, output_dir: Path) -> None:
        """Set or update the directory where ``prefilter_audit.json`` is persisted."""
        self._audit_output_dir = output_dir

    def set_universe_provider(self, universe_provider: UniverseProvider) -> None:
        """Replace the active universe provider (e.g. when restoring persisted pre-filter on resume/OOS)."""
        self._universe_provider = universe_provider

    def get_prefilter_audit_entries(self, run_id: UUID) -> list[WindowPreFilterAudit]:
        """Return captured ``WindowPreFilterAudit`` entries for ``run_id``."""
        return list(self._prefilter_audits.get(run_id, []))

    def write_prefilter_audit(self, run_id: UUID, output_dir: Path) -> Path:
        """Atomically persist/merge ``prefilter_audit.json`` under ``output_dir``."""
        output_dir.mkdir(parents=True, exist_ok=True)
        target = output_dir / self.PREFILTER_AUDIT_FILENAME
        existing_entries: list[WindowPreFilterAudit] = []
        if target.is_file():
            try:
                loaded = PreFilterAuditReport.model_validate_json(
                    target.read_text(encoding="utf-8")
                )
                if loaded.run_id == run_id:
                    existing_entries = list(loaded.entries)
            except (OSError, ValueError) as exc:
                logger.warning(
                    "Could not merge existing prefilter audit {}: {}", target, exc
                )

        merged_by_key: dict[
            tuple[str, MissionKind, datetime.date, datetime.date],
            WindowPreFilterAudit,
        ] = {}
        for entry in (*existing_entries, *self._prefilter_audits.get(run_id, [])):
            key = (
                entry.cycle,
                entry.kind,
                entry.diagnostics.window_start_date,
                entry.diagnostics.window_end_date,
            )
            merged_by_key[key] = entry

        report = PreFilterAuditReport(
            run_id=run_id,
            preset_name=self._preset_name,
            entries=list(merged_by_key.values()),
        )
        tmp_path = target.with_suffix(".json.tmp")
        tmp_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp_path, target)
        return target

    def prepare_run(
        self,
        preset: Preset | Callable[[], Preset] | None = None,
        *,
        run_id: UUID | None = None,
        new_run: bool = False,
        allow_completed: bool = False,
    ) -> UUID:
        """Resolve an existing run to resume or create and populate a new run.

        When resuming an existing run, ``preset`` is not evaluated so callers
        can pass a lazy loader and skip preset file I/O on resume.
        """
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
            if existing.status == "completed" and not allow_completed:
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

        if preset is None:
            raise ValueError(
                f"No active run found for preset '{self._preset_name}' and no preset was provided to create a new run."
            )
        resolved_preset = preset() if callable(preset) else preset
        return self._create_and_populate_run(resolved_preset)

    def create_new_run(
        self,
        preset_spec: object,
        mode: str = "full",
        *,
        max_symbols: int | None = None,
        max_days: int | None = None,
    ) -> tuple[UUID, dict[str, object]]:
        """Explicitly create a fresh run for a v2 ``PresetSpec`` (never auto-resumes)."""
        from preset.io import validate_preset_integrity
        from preset.schemas import PresetSpec

        if not isinstance(preset_spec, PresetSpec):
            raise TypeError(
                f"Expected PresetSpec, got {type(preset_spec).__name__}."
            )
        if mode not in {"quick", "full", "optimize"}:
            raise ValueError(
                f"Unsupported mode {mode!r}; expected 'quick', 'full', or 'optimize'."
            )
        validate_preset_integrity(preset_spec)

        run_id = uuid4()
        now = _local_now_naive()
        eff_max_symbols = (
            max_symbols
            if max_symbols is not None
            else (
                preset_spec.walk_forward.quick_test.max_symbols
                if mode == "quick"
                else None
            )
        )
        eff_max_days = (
            max_days
            if max_days is not None
            else (
                preset_spec.walk_forward.quick_test.max_days
                if mode == "quick"
                else None
            )
        )
        run_record = RunRecord(
            run_id=run_id,
            preset_name=preset_spec.name,
            params=self._params,
            status="active",
            oos_status="pending",
            created_at=now,
            updated_at=now,
        )
        self._store.create_run(run_record)
        logger.info(
            "Created explicit new run {} for preset '{}' (mode='{}', max_symbols={}, max_days={})",
            run_id,
            preset_spec.name,
            mode,
            eff_max_symbols,
            eff_max_days,
        )
        return run_id, {
            "mode": mode,
            "preset_name": preset_spec.name,
            "max_symbols": eff_max_symbols,
            "max_days": eff_max_days,
        }

    def resume_run(self, run_id: UUID) -> RunRecord:
        """Explicitly resume an active run by ID, failing fast if missing or finished."""
        existing = self._store.get_run(run_id)
        if existing is None:
            raise ValueError(f"Run '{run_id}' not found in MissionStore.")
        if existing.status != "active":
            raise ValueError(
                f"Run '{run_id}' is already finished with status='{existing.status}'."
            )
        recovered = self._store.reset_running_missions(existing.run_id)
        if recovered:
            logger.warning(
                "Recovered {} stranded 'running' mission(s) to 'pending' for run {}",
                recovered,
                existing.run_id,
            )
        logger.info(
            "Resuming explicit active run {} for preset '{}'",
            existing.run_id,
            existing.preset_name,
        )
        return existing

    def _create_and_populate_run(self, preset: Preset) -> UUID:
        now = _local_now_naive()
        run_id = uuid4()
        effective_embargo = (
            self._params.embargo_days
            if self._params.embargo_days > 0
            else preset.oos_selection.embargo_days
        )
        effective_prefilter = self._extract_effective_prefilter_config(preset)
        param_updates: dict[str, object] = {}
        if effective_embargo != self._params.embargo_days:
            param_updates["embargo_days"] = effective_embargo
        if effective_prefilter != self._params.prefilter:
            param_updates["prefilter"] = effective_prefilter
        effective_params = (
            self._params.model_copy(update=param_updates)
            if param_updates
            else self._params
        )
        run_record = RunRecord(
            run_id=run_id,
            preset_name=self._preset_name,
            params=effective_params,
            status="active",
            created_at=now,
            updated_at=now,
        )

        expanded = expand_preset(preset)
        indexed_presets = [(idx, p) for idx, p in enumerate(expanded, start=1)]

        walk_forward_windows = self._generate_walk_forward_windows(
            window_size=effective_params.window_size,
            window_unit=effective_params.window_unit,
            cycle=effective_params.cycle,
            start_date=effective_params.start_date,
            is_window_size=effective_params.is_window_size,
            oos_window_size=effective_params.oos_window_size,
            embargo_days=effective_params.embargo_days,
        )

        warmup_deltas = [p.catalog_preset.warmup_data_delta_preset for _, p in indexed_presets]
        symbols_by_window: dict[Window, list[str]] = {}
        diagnostics_by_window: dict[Window, PreFilterDiagnostics] = {}
        for cycle_key, windows_by_kind in walk_forward_windows.items():
            for pair in windows_by_kind["is"]:
                if pair not in symbols_by_window:
                    coverage_start = self._earliest_warmup_start(pair[0], warmup_deltas)
                    syms, diag = self._resolve_window_symbols_with_diagnostics(
                        pair[0], pair[1], coverage_start_dt=coverage_start
                    )
                    symbols_by_window[pair] = syms
                    if diag is not None:
                        diagnostics_by_window[pair] = diag
                        self._record_prefilter_audit(
                            run_id=run_id,
                            cycle=cycle_key,
                            kind="is",
                            diagnostics=diag,
                        )
                elif pair in diagnostics_by_window:
                    self._record_prefilter_audit(
                        run_id=run_id,
                        cycle=cycle_key,
                        kind="is",
                        diagnostics=diagnostics_by_window[pair],
                    )

        mission_index = 1
        missions: list[MissionRecord] = []
        oos_missions: list[MissionRecord] = []

        for cycle_key, windows_by_kind in walk_forward_windows.items():
            for preset_index, preset_item in indexed_presets:
                for pair in windows_by_kind["is"]:
                    mission_preset = self._attach_window_symbols(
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
                            config=mission_preset,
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
        if self._audit_output_dir is not None and self._prefilter_audits.get(run_id):
            self.write_prefilter_audit(run_id, self._audit_output_dir)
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
        kind: MissionKind = "is",
    ) -> Iterator[MissionOutbound]:
        pending = self._store.list_pending_missions(run_id, kind=kind)
        for record in pending:
            mission_inbound = record.to_mission_inbound()
            yield self._builder.build(mission_inbound, symbol_size=symbol_size)

    def iter_pending_oos_mission_configs(
        self,
        run_id: UUID,
        *,
        symbol_size: int | None = None,
    ) -> Iterator[MissionOutbound]:
        return self.iter_pending_mission_configs(
            run_id, symbol_size=symbol_size, kind="oos"
        )

    def get_run(self, run_id: UUID) -> RunRecord | None:
        return self._store.get_run(run_id)

    def load_presets(self, run_id: UUID) -> dict[int, Preset]:
        return self._store.load_presets(run_id)

    def list_missions(
        self, run_id: UUID, *, kind: MissionKind | None = None
    ) -> list[MissionRecord]:
        return self._store.list_missions(run_id, kind=kind)

    def has_unfinished_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> bool:
        return self._store.has_unfinished_missions(run_id, kind=kind)

    def update_oos_status(self, run_id: UUID, oos_status: OOSStatus) -> None:
        self._store.update_oos_status(run_id, oos_status)

    def save_preset_evaluations(
        self, run_id: UUID, evaluations: list[PresetEvaluation]
    ) -> None:
        self._store.save_preset_evaluations(run_id, evaluations)

    def list_preset_evaluations(
        self,
        run_id: UUID,
        *,
        cycle: str | None = None,
        kind: MissionKind | None = None,
    ) -> list[PresetEvaluation]:
        return self._store.list_preset_evaluations(run_id, cycle=cycle, kind=kind)

    def save_oos_selection(self, report: OOSCycleReport) -> None:
        self._store.save_oos_selection(report)

    def list_oos_selections(self, run_id: UUID) -> list[OOSCycleReport]:
        return self._store.list_oos_selections(run_id)

    def materialize_oos_missions(
        self,
        run_id: UUID,
        cycle: str,
        selected_preset_indices: list[int],
    ) -> list[MissionRecord]:
        """Populate OOS placeholder missions for ``cycle`` with selected presets (Top-K).

        Rank 1 populates existing unmaterialized placeholder rows; ranks 2..K clone
        additional ``kind='oos'`` rows for the same OOS windows. Idempotent on resume
        for already-materialized ``(cycle, rank, preset_index)`` names.
        """
        if not selected_preset_indices:
            return []

        presets = self._store.load_presets(run_id)
        all_missions = self._store.list_missions(run_id)
        cycle_oos = [
            m for m in all_missions if m.kind == "oos" and m.cycle == cycle
        ]
        if not cycle_oos:
            logger.warning(
                "No OOS placeholder missions found for run {} cycle '{}'.",
                run_id,
                cycle,
            )
            return []

        # Unique chronological OOS windows for this cycle
        windows_seen: dict[Window, None] = {}
        for m in sorted(cycle_oos, key=lambda r: r.data_start_datetime):
            windows_seen[(m.data_start_datetime, m.data_end_datetime)] = None
        oos_windows = list(windows_seen.keys())

        selected_warmup_deltas = [
            presets[idx].catalog_preset.warmup_data_delta_preset
            for idx in selected_preset_indices
            if idx in presets
        ]
        symbols_by_window: dict[Window, list[str]] = {}
        for pair in oos_windows:
            coverage_start = self._earliest_warmup_start(
                pair[0], selected_warmup_deltas
            )
            syms, diag = self._resolve_window_symbols_with_diagnostics(
                pair[0], pair[1], coverage_start_dt=coverage_start
            )
            symbols_by_window[pair] = syms
            if diag is not None:
                self._record_prefilter_audit(
                    run_id=run_id,
                    cycle=cycle,
                    kind="oos",
                    diagnostics=diag,
                )

        numeric_ids = [int(m.mission_id) for m in all_missions if m.mission_id.isdigit()]
        next_mission_id = (max(numeric_ids) if numeric_ids else 0) + 1

        existing_by_name: dict[str, list[MissionRecord]] = {}
        placeholders_by_window: dict[Window, MissionRecord] = {}
        for m in cycle_oos:
            existing_by_name.setdefault(m.name, []).append(m)
            if m.config is None:
                placeholders_by_window[(m.data_start_datetime, m.data_end_datetime)] = m

        to_save: list[MissionRecord] = []
        materialized: list[MissionRecord] = []

        for rank, preset_index in enumerate(selected_preset_indices, start=1):
            preset_item = presets.get(preset_index)
            if preset_item is None:
                raise ValueError(
                    f"Preset index {preset_index} not found in run '{run_id}'."
                )
            mission_name = f"c|{cycle}|oos|r|{rank}|prest|{preset_index}"
            already = existing_by_name.get(mission_name)
            if already and all(m.config is not None for m in already):
                materialized.extend(already)
                continue

            for pair in oos_windows:
                mission_preset = self._attach_window_symbols(
                    pair, preset_item, symbols=symbols_by_window[pair]
                )
                placeholder = placeholders_by_window.pop(pair, None) if rank == 1 else None
                if placeholder is not None:
                    updated = placeholder.model_copy(
                        update={
                            "name": mission_name,
                            "preset_index": preset_index,
                            "config": mission_preset,
                            "status": "pending",
                            "error_message": None,
                        }
                    )
                    to_save.append(updated)
                    materialized.append(updated)
                else:
                    created = MissionRecord(
                        run_id=run_id,
                        mission_id=str(next_mission_id),
                        name=mission_name,
                        cycle=cycle,
                        kind="oos",
                        preset_index=preset_index,
                        data_start_datetime=pair[0],
                        data_end_datetime=pair[1],
                        config=mission_preset,
                        status="pending",
                    )
                    next_mission_id += 1
                    to_save.append(created)
                    materialized.append(created)

        if to_save:
            self._store.save_missions(run_id, to_save)
            logger.info(
                "Materialized {} OOS mission(s) for run {} cycle '{}' (presets={}).",
                len(to_save),
                run_id,
                cycle,
                selected_preset_indices,
            )
        if self._audit_output_dir is not None and self._prefilter_audits.get(run_id):
            self.write_prefilter_audit(run_id, self._audit_output_dir)
        return materialized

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

    def finalize_run_if_done(
        self,
        run_id: UUID,
        *,
        require_oos: bool = False,
        mark_oos_skipped: bool = False,
    ) -> bool:
        if self._store.has_unfinished_missions(run_id, kind="is"):
            return False

        if mark_oos_skipped:
            self._store.update_oos_status(run_id, "skipped")
            self._store.update_run_status(run_id, "completed")
            logger.info(
                "Run {} marked completed (all IS missions finished; OOS skipped).",
                run_id,
            )
            return True

        if require_oos:
            run_record = self._store.get_run(run_id)
            if run_record is None or run_record.oos_status not in ("completed", "skipped"):
                return False

        self._store.update_run_status(run_id, "completed")
        logger.info("Run {} marked completed.", run_id)
        return True

    def _earliest_warmup_start(
        self,
        data_start_datetime: datetime.datetime,
        warmup_deltas: Sequence[WarmupDeltaSpec],
    ) -> datetime.datetime:
        earliest = data_start_datetime
        for delta in warmup_deltas:
            candidate = resolve_warmup_start_datetime(
                data_start_datetime, delta, self._calendar_service
            )
            if candidate < earliest:
                earliest = candidate
        return earliest

    def _extract_effective_prefilter_config(
        self, preset: Preset
    ) -> UniversePreFilterConfig | None:
        if isinstance(self._universe_provider, CoarsePreFilterUniverseProvider):
            return UniversePreFilterConfig(
                enabled=True,
                spec=self._universe_provider.spec,
                screener=self._universe_provider.spec.screener_name,
                screener_params=dict(self._universe_provider.spec.screener_params),
                lookback=self._universe_provider.lookback,
                summary_dir=self._universe_provider.summary_dir,
                on_missing_summary=self._universe_provider.on_missing_summary,
            )
        if preset.universe is not None and preset.universe.prefilter is not None:
            if preset.universe.prefilter.enabled:
                return preset.universe.prefilter
        return None

    def _record_prefilter_audit(
        self,
        *,
        run_id: UUID,
        cycle: str,
        kind: MissionKind,
        diagnostics: PreFilterDiagnostics,
    ) -> None:
        entry = WindowPreFilterAudit(
            run_id=run_id,
            cycle=cycle,
            kind=kind,
            diagnostics=diagnostics,
            recorded_at=_local_now_naive(),
        )
        self._prefilter_audits.setdefault(run_id, []).append(entry)
        pass_rate = (
            (diagnostics.passed_count / diagnostics.base_count) * 100.0
            if diagnostics.base_count > 0
            else 0.0
        )
        screener_label = diagnostics.screener_name or "built-in"
        logger.info(
            "Pre-filter [kind={} cycle={}] window={}..{} lookback={}..{} "
            "screener={} symbols={}->{} ({:.1f}%) missing_months={} bypassed={}",
            kind,
            cycle,
            diagnostics.window_start_date.isoformat(),
            diagnostics.window_end_date.isoformat(),
            diagnostics.lookback.start_date.isoformat(),
            diagnostics.lookback.end_date.isoformat(),
            screener_label,
            diagnostics.base_count,
            diagnostics.passed_count,
            pass_rate,
            diagnostics.missing_summary_months,
            diagnostics.bypassed,
        )

    def _resolve_window_symbols_with_diagnostics(
        self,
        start_dt: datetime.datetime,
        end_dt: datetime.datetime,
        *,
        coverage_start_dt: datetime.datetime | None = None,
    ) -> tuple[list[str], PreFilterDiagnostics | None]:
        if isinstance(self._universe_provider, CoarsePreFilterUniverseProvider):
            return self._universe_provider.resolve_with_diagnostics(
                start_dt, end_dt, coverage_start_dt=coverage_start_dt
            )
        if isinstance(self._universe_provider, DiagnosticUniverseProvider):
            return self._universe_provider.resolve_with_diagnostics(start_dt, end_dt)
        return (
            self._resolve_window_symbols(
                start_dt, end_dt, coverage_start_dt=coverage_start_dt
            ),
            None,
        )

    def _resolve_window_symbols(
        self,
        start_dt: datetime.datetime,
        end_dt: datetime.datetime,
        *,
        coverage_start_dt: datetime.datetime | None = None,
    ) -> list[str]:
        if coverage_start_dt is not None and isinstance(
            self._universe_provider,
            (PostgresUniverseProvider, CoarsePreFilterUniverseProvider),
        ):
            return self._universe_provider.get_symbols(
                start_dt, end_dt, coverage_start_dt=coverage_start_dt
            )
        return self._universe_provider.get_symbols(start_dt, end_dt)

    def _attach_window_symbols(
        self,
        window_pair: Window,
        preset: Preset,
        *,
        symbols: list[str] | None = None,
    ) -> Preset:
        start, end = window_pair
        if symbols is not None:
            resolved_symbols = list(symbols)
        else:
            coverage_start = self._earliest_warmup_start(
                start, [preset.catalog_preset.warmup_data_delta_preset]
            )
            resolved_symbols = self._resolve_window_symbols(
                start, end, coverage_start_dt=coverage_start
            )
        mission_preset = preset.model_copy(deep=True)
        mission_preset.catalog_preset.symbols = resolved_symbols
        return mission_preset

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

    def _shift_trading_days(self, base_date: datetime.date, days: int) -> datetime.date:
        if days == 0:
            return base_date
        if self._calendar_service is not None:
            return self._calendar_service.shift_trading_days(base_date, days)
        return base_date + datetime.timedelta(days=days)

    def _generate_walk_forward_windows(
        self,
        window_size: int,
        window_unit: Literal["day", "month"],
        cycle: int,
        start_date: datetime.date,
        is_window_size: int,
        oos_window_size: int,
        embargo_days: int = 0,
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
        if embargo_days < 0:
            raise ValueError(f"embargo_days must be >= 0, got {embargo_days}")

        def _window(index: int) -> Window:
            return self._to_datetime_range(
                *self._window_bounds(start_date, window_size, window_unit, index)
            )

        def _oos_window(index: int, is_first_oos: bool) -> Window:
            w_start, w_end = self._window_bounds(
                start_date, window_size, window_unit, index
            )
            if is_first_oos and embargo_days > 0:
                w_start = self._shift_trading_days(w_start, embargo_days)
                if w_start > w_end:
                    raise ValueError(
                        f"embargo_days={embargo_days} pushed OOS start ({w_start}) past OOS end ({w_end})."
                    )
            return self._to_datetime_range(w_start, w_end)

        result: dict[str, dict[str, list[Window]]] = {}
        for c in range(1, cycle + 1):
            offset = (c - 1) * oos_window_size
            result[str(c)] = {
                "is": [_window(offset + i) for i in range(is_window_size)],
                "oos": [
                    _oos_window(offset + is_window_size + j, is_first_oos=(j == 0))
                    for j in range(oos_window_size)
                ],
            }
        return result
