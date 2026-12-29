from __future__ import annotations

import datetime
import math
from collections.abc import Sequence
from decimal import Decimal
from statistics import NormalDist
from uuid import UUID

from event.schemas import (
    EventType,
    MissionEndedPayload,
    MissionStartedPayload,
    PositionClosedPayload,
    SessionEndedPayload,
)
from event.store import EventStore
from mission.schemas import MissionRecord
from oos.schemas import EvaluationKind, PresetMetrics

_EULER_MASCHERONI: float = 0.5772156649015329
_STD_NORMAL: NormalDist = NormalDist(0.0, 1.0)
_MAX_CALMAR_CAP: float = 5.0
_MAX_PROFIT_FACTOR_CAP: float = 5.0
_MAX_SORTINO_CAP: float = 10.0
_MAX_ANNUALIZED_RETURN: float = 100.0


def _compute_annualized_return(
    total_return: float,
    trading_days: int,
    annualization_days: int,
) -> float:
    """Compute annualized return with log-space overflow and short-window guards."""
    if trading_days <= 0 or annualization_days <= 0:
        return 0.0
    if total_return <= -1.0:
        return -1.0
    if not math.isfinite(total_return):
        return _MAX_ANNUALIZED_RETURN if total_return > 0.0 else -1.0
    exponent = annualization_days / trading_days
    log_growth = math.log1p(total_return) * exponent
    if log_growth >= math.log1p(_MAX_ANNUALIZED_RETURN):
        return _MAX_ANNUALIZED_RETURN
    try:
        result = math.expm1(log_growth)
    except OverflowError:
        return _MAX_ANNUALIZED_RETURN
    if not math.isfinite(result):
        return _MAX_ANNUALIZED_RETURN if result > 0.0 else -1.0
    return max(result, -1.0)


def _mission_chrono_key(mission: MissionRecord) -> tuple[datetime.datetime, int, str]:
    numeric_id = int(mission.mission_id) if mission.mission_id.isdigit() else 0
    return (mission.data_start_datetime, numeric_id, mission.mission_id)


def _compute_max_drawdown(balances: Sequence[float]) -> float:
    if len(balances) < 2:
        return 0.0
    peak = balances[0]
    max_dd = 0.0
    for bal in balances[1:]:
        if bal > peak:
            peak = bal
        elif peak > 0.0:
            dd = (peak - bal) / peak
            if dd > max_dd:
                max_dd = dd
    return min(max(max_dd, 0.0), 1.0)


def _compute_moments(returns: Sequence[float]) -> tuple[float, float, float, float]:
    """Return ``(mean, sample_std, skewness, pearson_kurtosis)`` for daily returns."""
    n = len(returns)
    if n == 0:
        return (0.0, 0.0, 0.0, 3.0)
    mean_r = sum(returns) / n
    if n < 2:
        return (mean_r, 0.0, 0.0, 3.0)
    diffs = [r - mean_r for r in returns]
    var = sum(d * d for d in diffs) / (n - 1)
    std = math.sqrt(var) if var > 0.0 else 0.0
    if std <= 1e-12 or n < 3:
        return (mean_r, std, 0.0, 3.0)

    # Population central moments for skewness and Pearson kurtosis (normal = 3.0)
    pop_std = math.sqrt(sum(d * d for d in diffs) / n)
    if pop_std <= 1e-12:
        return (mean_r, std, 0.0, 3.0)
    skew = sum((d / pop_std) ** 3 for d in diffs) / n
    kurt = sum((d / pop_std) ** 4 for d in diffs) / n
    return (mean_r, std, skew, kurt)


def compute_preset_metrics(
    *,
    run_id: UUID,
    cycle: str,
    kind: EvaluationKind,
    preset_index: int,
    missions: Sequence[MissionRecord],
    event_store: EventStore,
    risk_free_rate: float = 0.0,
    annualization_days: int = 252,
) -> PresetMetrics:
    """Aggregate stitched equity and trade metrics across all missions for one preset."""
    ordered = sorted(missions, key=_mission_chrono_key)
    mission_ids = [m.mission_id for m in ordered]
    run_id_str = str(run_id)

    starting_balance: Decimal | None = None
    ending_balance: Decimal | None = None
    daily_balances: dict[datetime.date, Decimal] = {}
    trade_pnls: list[float] = []

    for mission in ordered:
        events = event_store.read_events(
            run_id_str,
            mission.mission_id,
            event_types=[
                EventType.MISSION_STARTED,
                EventType.MISSION_ENDED,
                EventType.SESSION_ENDED,
                EventType.POSITION_CLOSED,
            ],
        )
        for ev in events:
            if ev.event_type == EventType.MISSION_STARTED and isinstance(
                ev.payload, MissionStartedPayload
            ):
                if starting_balance is None:
                    starting_balance = ev.payload.starting_balance
            elif ev.event_type == EventType.SESSION_ENDED and isinstance(
                ev.payload, SessionEndedPayload
            ):
                daily_balances[ev.payload.trading_date_et] = ev.payload.ending_balance
                ending_balance = ev.payload.ending_balance
            elif ev.event_type == EventType.MISSION_ENDED and isinstance(
                ev.payload, MissionEndedPayload
            ):
                if ev.payload.ending_balance is not None:
                    ending_balance = ev.payload.ending_balance
            elif ev.event_type == EventType.POSITION_CLOSED and isinstance(
                ev.payload, PositionClosedPayload
            ):
                if ev.payload.realized_pnl is not None:
                    trade_pnls.append(float(ev.payload.realized_pnl))

        if mission.ending_balance is not None:
            ending_balance = mission.ending_balance

    if starting_balance is None:
        for mission in ordered:
            if mission.config is not None:
                starting_balance = Decimal(str(mission.config.trading_rule_preset.balance))
                break
    if starting_balance is None:
        starting_balance = Decimal("0")
    if ending_balance is None:
        ending_balance = starting_balance

    # Build chronological equity curve
    sorted_dates = sorted(daily_balances.keys())
    start_f = float(starting_balance)
    end_f = float(ending_balance)
    curve: list[float] = [start_f]
    if sorted_dates:
        for d in sorted_dates:
            curve.append(float(daily_balances[d]))
        # Reconcile terminal equity point when mission/MISSION_ENDED ending_balance
        # differs from the last SESSION_ENDED balance so return/risk metrics stay aligned.
        if abs(curve[-1] - end_f) > 1e-9:
            curve[-1] = end_f
    elif ending_balance != starting_balance:
        curve.append(end_f)

    daily_returns: list[float] = []
    for prev_bal, curr_bal in zip(curve, curve[1:]):
        if prev_bal > 0.0:
            daily_returns.append((curr_bal - prev_bal) / prev_bal)

    trading_days = len(sorted_dates) if sorted_dates else len(daily_returns)
    total_return = (end_f - start_f) / start_f if start_f > 0.0 else 0.0
    annualized_return = _compute_annualized_return(
        total_return, trading_days, annualization_days
    )

    max_drawdown = _compute_max_drawdown(curve)
    mean_r, std_r, skew, kurt = _compute_moments(daily_returns)
    volatility = std_r * math.sqrt(annualization_days) if std_r > 0.0 else 0.0

    rf_daily = risk_free_rate / annualization_days
    excess_mean = mean_r - rf_daily

    if std_r > 1e-12:
        sharpe_ratio = (excess_mean / std_r) * math.sqrt(annualization_days)
    else:
        sharpe_ratio = 0.0

    if daily_returns:
        downside_sq = [min(0.0, r - rf_daily) ** 2 for r in daily_returns]
        downside_dev = math.sqrt(sum(downside_sq) / len(daily_returns))
        if downside_dev > 1e-12:
            sortino_ratio = (excess_mean / downside_dev) * math.sqrt(annualization_days)
        elif excess_mean > 0.0:
            sortino_ratio = _MAX_SORTINO_CAP
        else:
            sortino_ratio = 0.0
    else:
        sortino_ratio = 0.0

    if max_drawdown > 1e-9:
        calmar_ratio = annualized_return / max_drawdown
    elif annualized_return > 0.0:
        calmar_ratio = _MAX_CALMAR_CAP
    else:
        calmar_ratio = 0.0

    trade_count = len(trade_pnls)
    win_count = sum(1 for p in trade_pnls if p > 0.0)
    loss_count = sum(1 for p in trade_pnls if p < 0.0)
    win_rate = win_count / trade_count if trade_count > 0 else 0.0
    gross_profit = sum(p for p in trade_pnls if p > 0.0)
    gross_loss = abs(sum(p for p in trade_pnls if p < 0.0))
    if gross_loss > 1e-12:
        profit_factor = gross_profit / gross_loss
    elif gross_profit > 0.0:
        profit_factor = _MAX_PROFIT_FACTOR_CAP
    else:
        profit_factor = 0.0
    expectancy = sum(trade_pnls) / trade_count if trade_count > 0 else 0.0

    return PresetMetrics(
        run_id=run_id,
        cycle=cycle,
        kind=kind,
        preset_index=preset_index,
        mission_ids=mission_ids,
        starting_balance=starting_balance,
        ending_balance=ending_balance,
        total_return=total_return,
        annualized_return=annualized_return,
        sharpe_ratio=sharpe_ratio,
        sortino_ratio=sortino_ratio,
        calmar_ratio=calmar_ratio,
        max_drawdown=max_drawdown,
        volatility=volatility,
        trade_count=trade_count,
        win_count=win_count,
        loss_count=loss_count,
        win_rate=win_rate,
        profit_factor=profit_factor,
        expectancy=expectancy,
        return_skewness=skew,
        return_kurtosis=kurt,
        trading_days=trading_days,
        deflated_sharpe_ratio=None,
    )


def attach_deflated_sharpe_ratios(
    metrics_list: Sequence[PresetMetrics],
    *,
    annualization_days: int = 252,
) -> list[PresetMetrics]:
    """Attach Bailey & López de Prado (2014) Deflated Sharpe Ratio across ``N`` trials."""
    n_trials = len(metrics_list)
    if n_trials == 0:
        return []

    scale = math.sqrt(annualization_days)
    per_period_srs = [m.sharpe_ratio / scale for m in metrics_list]

    if n_trials >= 2:
        mean_sr = sum(per_period_srs) / n_trials
        var_sr = sum((sr - mean_sr) ** 2 for sr in per_period_srs) / (n_trials - 1)
        if var_sr > 1e-12:
            p1 = max(1e-12, min(1.0 - 1e-12, 1.0 - 1.0 / n_trials))
            p2 = max(1e-12, min(1.0 - 1e-12, 1.0 - 1.0 / (n_trials * math.e)))
            sr0 = math.sqrt(var_sr) * (
                (1.0 - _EULER_MASCHERONI) * _STD_NORMAL.inv_cdf(p1)
                + _EULER_MASCHERONI * _STD_NORMAL.inv_cdf(p2)
            )
        else:
            sr0 = 0.0
    else:
        sr0 = 0.0

    updated: list[PresetMetrics] = []
    for metrics, sr_hat in zip(metrics_list, per_period_srs):
        t_obs = metrics.trading_days
        if t_obs < 2:
            dsr: float | None = None
        else:
            denom_sq = (
                1.0
                - metrics.return_skewness * sr_hat
                + ((metrics.return_kurtosis - 1.0) / 4.0) * (sr_hat * sr_hat)
            )
            denom = math.sqrt(max(denom_sq, 1e-12))
            z = ((sr_hat - sr0) * math.sqrt(t_obs - 1)) / denom
            dsr = _STD_NORMAL.cdf(z)
        updated.append(metrics.model_copy(update={"deflated_sharpe_ratio": dsr}))
    return updated


def compute_wfe(
    is_metrics: PresetMetrics, oos_metrics: PresetMetrics
) -> tuple[float | None, float | None]:
    """Return ``(wfe_return_ratio, wfe_sharpe_ratio)`` comparing OOS to IS."""
    wfe_return = (
        oos_metrics.annualized_return / is_metrics.annualized_return
        if is_metrics.annualized_return > 1e-9
        else None
    )
    wfe_sharpe = (
        oos_metrics.sharpe_ratio / is_metrics.sharpe_ratio
        if is_metrics.sharpe_ratio > 1e-9
        else None
    )
    return (wfe_return, wfe_sharpe)
