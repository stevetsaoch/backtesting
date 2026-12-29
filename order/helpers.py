from __future__ import annotations

import datetime
from decimal import Decimal

from nautilus_trader.core.datetime import unix_nanos_to_dt
from nautilus_trader.model import Bar, BarType, InstrumentId
from nautilus_trader.model.enums import PositionSide

from protocols.provider import CacheInfoProvider
from trading_rule.schemas import TradingRule


def get_last_bar(
    cache_info_provider: CacheInfoProvider,
    trading_rule: TradingRule,
    instrument_id: InstrumentId,
) -> Bar | None:
    """Return the most recent bar for ``instrument_id``, or ``None`` if unavailable."""
    bar_type = BarType.from_str(
        f"{str(instrument_id)}-{trading_rule.order_rule.trading_bar_type}"
    )
    bars = cache_info_provider.bars(bar_type)
    if not bars:
        return None
    return bars[0]


def get_intraday_realized_profit(
    cache_info_provider: CacheInfoProvider,
    trading_date: datetime.date,
) -> Decimal:
    """Sum realized PnL for positions closed on ``trading_date`` (UTC)."""
    total = Decimal("0")
    for position in cache_info_provider.positions_closed():
        if position.ts_closed is not None:
            closed_dt = unix_nanos_to_dt(position.ts_closed)
            if closed_dt.date() == trading_date:
                total += position.realized_pnl.as_decimal()
    return total


def get_intraday_unrealized_profit(
    cache_info_provider: CacheInfoProvider,
    trading_rule: TradingRule,
    position_side: PositionSide,
    trading_date: datetime.date,
) -> Decimal:
    """Sum unrealized PnL (marked at bar low) for positions opened on ``trading_date`` (UTC)."""
    total = Decimal("0")
    open_positions = cache_info_provider.positions_open(side=position_side)
    for position in open_positions:
        if unix_nanos_to_dt(position.ts_opened).date() == trading_date:
            latest_bar = get_last_bar(
                cache_info_provider, trading_rule, position.instrument_id
            )
            if latest_bar is None:
                continue
            pnl = position.unrealized_pnl(latest_bar.low)
            total += pnl.as_decimal()
    return total
