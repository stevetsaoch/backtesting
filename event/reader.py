from __future__ import annotations

import datetime
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import pandas as pd

from event.schemas import (
    EventEnvelope,
    EventType,
    OpportunityDroppedPayload,
    OrderCreatedPayload,
    PositionClosedPayload,
    PositionOpenedPayload,
    PostOrderValidatedPayload,
    PreOrderValidatedPayload,
    WatchlistCreatedPayload,
)
from event.store import EventStore


class EventReader:
    """Read-only analytical helper over any EventStore for funnel and trade inspection."""

    def __init__(self, store: EventStore, run_id: str, mission_id: str) -> None:
        self._store = store
        self._run_id = run_id
        self._mission_id = mission_id

    def load_events(
        self,
        *,
        event_types: Sequence[EventType] | None = None,
        symbol: str | None = None,
    ) -> list[EventEnvelope]:
        return self._store.read_events(
            self._run_id,
            self._mission_id,
            event_types=event_types,
            symbol=symbol,
        )

    def load_universe(self) -> list[str]:
        try:
            df = self._store.read_reference(self._run_id, self._mission_id, "universe")
        except FileNotFoundError:
            return []
        if "symbol" not in df.columns:
            return []
        return [str(s) for s in df["symbol"].tolist()]

    def funnel_summary(self) -> pd.DataFrame:
        events = self.load_events(
            event_types=[
                EventType.WATCHLIST_CREATED,
                EventType.ENTRY_SIGNAL_TRIGGERED,
                EventType.PRE_ORDER_VALIDATED,
                EventType.POST_ORDER_VALIDATED,
                EventType.OPPORTUNITY_DROPPED,
                EventType.ORDER_FILLED,
                EventType.POSITION_OPENED,
                EventType.POSITION_CLOSED,
            ]
        )
        columns = [
            "date",
            "universe_size",
            "watchlist_passed",
            "signals_triggered",
            "pre_validated_passed",
            "pre_validated_rejected",
            "post_validated_passed",
            "post_validated_rejected",
            "opportunities_dropped",
            "orders_filled",
            "positions_opened",
            "positions_closed",
        ]
        if not events:
            return pd.DataFrame(columns=columns)

        by_day: dict[datetime.date, dict[str, Any]] = defaultdict(
            lambda: {
                "universe_size": 0,
                "watchlist_passed": 0,
                "signals_triggered": 0,
                "pre_validated_passed": 0,
                "pre_validated_rejected": 0,
                "post_validated_passed": 0,
                "post_validated_rejected": 0,
                "opportunities_dropped": 0,
                "orders_filled": 0,
                "positions_opened": 0,
                "positions_closed": 0,
            }
        )

        for ev in events:
            day = ev.timestamp_utc.date()
            row = by_day[day]
            if ev.event_type == EventType.WATCHLIST_CREATED and isinstance(
                ev.payload, WatchlistCreatedPayload
            ):
                row["universe_size"] = max(row["universe_size"], ev.payload.universe_size)
                row["watchlist_passed"] = max(
                    row["watchlist_passed"], ev.payload.passed_count
                )
            elif ev.event_type == EventType.ENTRY_SIGNAL_TRIGGERED:
                row["signals_triggered"] += 1
            elif ev.event_type == EventType.PRE_ORDER_VALIDATED and isinstance(
                ev.payload, PreOrderValidatedPayload
            ):
                if ev.payload.passed:
                    row["pre_validated_passed"] += 1
                else:
                    row["pre_validated_rejected"] += 1
            elif ev.event_type == EventType.POST_ORDER_VALIDATED and isinstance(
                ev.payload, PostOrderValidatedPayload
            ):
                if ev.payload.passed:
                    row["post_validated_passed"] += 1
                else:
                    row["post_validated_rejected"] += 1
            elif ev.event_type == EventType.OPPORTUNITY_DROPPED:
                row["opportunities_dropped"] += 1
            elif ev.event_type == EventType.ORDER_FILLED:
                row["orders_filled"] += 1
            elif ev.event_type == EventType.POSITION_OPENED:
                row["positions_opened"] += 1
            elif ev.event_type == EventType.POSITION_CLOSED:
                row["positions_closed"] += 1

        records = [{"date": d, **by_day[d]} for d in sorted(by_day.keys())]
        return pd.DataFrame(records, columns=columns)

    def missed_opportunities(self) -> pd.DataFrame:
        events = self.load_events(event_types=[EventType.OPPORTUNITY_DROPPED])
        columns = [
            "seq",
            "timestamp_utc",
            "bar_timestamp_utc",
            "symbol",
            "stage",
            "reasons",
            "rank",
            "score",
            "trade_id",
            "client_order_id",
        ]
        if not events:
            return pd.DataFrame(columns=columns)

        rows: list[dict[str, Any]] = []
        for ev in events:
            if not isinstance(ev.payload, OpportunityDroppedPayload):
                continue
            rows.append(
                {
                    "seq": ev.seq,
                    "timestamp_utc": ev.timestamp_utc,
                    "bar_timestamp_utc": ev.bar_timestamp_utc,
                    "symbol": ev.symbol,
                    "stage": ev.payload.stage.value,
                    "reasons": list(ev.payload.reasons),
                    "rank": ev.payload.rank,
                    "score": ev.payload.score,
                    "trade_id": ev.trade_id,
                    "client_order_id": ev.client_order_id,
                }
            )
        return pd.DataFrame(rows, columns=columns)

    def trade_ledger(self) -> pd.DataFrame:
        events = self.load_events(
            event_types=[
                EventType.ORDER_CREATED,
                EventType.POSITION_OPENED,
                EventType.POSITION_CLOSED,
            ]
        )
        columns = [
            "trade_id",
            "symbol",
            "side",
            "opening_order_id",
            "closing_order_id",
            "position_id",
            "opened_at_utc",
            "closed_at_utc",
            "entry_px",
            "exit_px",
            "initial_stop_px",
            "quantity",
            "realized_pnl",
            "commission_total",
            "mae",
            "mfe",
            "exit_reason",
            "duration_s",
            "holding_days",
            "status",
        ]
        trades: dict[str, dict[str, Any]] = {}
        created_stop: dict[str, Any] = {}

        for ev in events:
            tid = ev.trade_id or ev.client_order_id
            if tid is None:
                continue

            if ev.event_type == EventType.ORDER_CREATED and isinstance(
                ev.payload, OrderCreatedPayload
            ):
                if ev.payload.trigger_price is not None:
                    created_stop[tid] = ev.payload.trigger_price
                continue

            if ev.event_type == EventType.POSITION_OPENED and isinstance(
                ev.payload, PositionOpenedPayload
            ):
                trades[tid] = {
                    "trade_id": tid,
                    "symbol": ev.symbol,
                    "side": ev.payload.side,
                    "opening_order_id": ev.payload.opening_order_id,
                    "closing_order_id": None,
                    "position_id": ev.position_id,
                    "opened_at_utc": ev.timestamp_utc,
                    "closed_at_utc": None,
                    "entry_px": ev.payload.entry_px,
                    "exit_px": None,
                    "initial_stop_px": (
                        ev.payload.initial_stop_px
                        if ev.payload.initial_stop_px is not None
                        else created_stop.get(tid)
                    ),
                    "quantity": ev.payload.quantity,
                    "realized_pnl": None,
                    "commission_total": None,
                    "mae": None,
                    "mfe": None,
                    "exit_reason": None,
                    "duration_s": None,
                    "holding_days": None,
                    "status": "open",
                }
            elif ev.event_type == EventType.POSITION_CLOSED and isinstance(
                ev.payload, PositionClosedPayload
            ):
                rec = trades.setdefault(
                    tid,
                    {
                        "trade_id": tid,
                        "symbol": ev.symbol,
                        "side": None,
                        "opening_order_id": ev.payload.opening_order_id,
                        "closing_order_id": None,
                        "position_id": ev.position_id,
                        "opened_at_utc": None,
                        "closed_at_utc": None,
                        "entry_px": ev.payload.entry_px,
                        "exit_px": None,
                        "initial_stop_px": created_stop.get(tid),
                        "quantity": ev.payload.quantity,
                        "realized_pnl": None,
                        "commission_total": None,
                        "mae": None,
                        "mfe": None,
                        "exit_reason": None,
                        "duration_s": None,
                        "holding_days": None,
                        "status": "closed",
                    },
                )
                rec["closing_order_id"] = ev.payload.closing_order_id
                rec["closed_at_utc"] = ev.timestamp_utc
                if ev.payload.entry_px is not None:
                    rec["entry_px"] = ev.payload.entry_px
                rec["exit_px"] = ev.payload.exit_px
                if ev.payload.quantity is not None:
                    rec["quantity"] = ev.payload.quantity
                rec["realized_pnl"] = ev.payload.realized_pnl
                rec["commission_total"] = ev.payload.commission_total
                rec["mae"] = ev.payload.mae
                rec["mfe"] = ev.payload.mfe
                rec["exit_reason"] = ev.payload.exit_reason
                rec["duration_s"] = ev.payload.duration_s
                rec["holding_days"] = ev.payload.holding_days
                rec["status"] = "closed"

        if not trades:
            return pd.DataFrame(columns=columns)
        return pd.DataFrame(list(trades.values()), columns=columns)
