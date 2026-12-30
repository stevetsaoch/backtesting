"""Reference template for drop-in custom metrics and custom screeners.

Files starting with an underscore (``_``) are ignored by auto-discovery.
To activate your own plugin, copy this file to a non-underscore name in
``market_data/summary/screeners/`` (for example ``momentum_leaders.py``) and
customize the metric/screener classes below.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from market_data.summary.screener_models import (
    ScreenerFunnelStage,
    ScreenerResult,
    ScreenerSymbolRow,
)
from market_data.summary.screeners.protocol import (
    ScreenerContext,
    ScreenerMetricFormatKind,
)
from market_data.summary.screeners.registry import register_metric, register_screener


@register_metric
class DollarVolumePerTradeMetric:
    """Example custom metric: average daily dollar volume per average trade."""

    key: str = "dollar_vol_per_trade"
    label: str = "$ Vol / Trade"
    unit: str = "$"
    format_kind: ScreenerMetricFormatKind = "currency"

    def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:
        out: dict[str, float] = {}
        for row in rows:
            if row.avg_trade_count > 0.0:
                out[row.symbol] = row.avg_daily_dollar_volume / row.avg_trade_count
        return out


@register_screener
class TopLiquidMomentumScreener:
    """Example custom named screener selecting top-N liquid positive-return symbols."""

    name: str = "example_top_liquid_momentum"
    description: str = (
        "Filters symbols by minimum close and positive period return, "
        "then keeps the top-N by average daily dollar volume."
    )
    default_params: dict[str, Any] = {
        "min_close": 5.0,
        "min_return_pct": 0.0,
        "top_n": 50,
    }

    def screen(
        self,
        context: ScreenerContext,
        params: dict[str, Any],
    ) -> ScreenerResult:
        min_close = float(params.get("min_close", 5.0))
        min_return_pct = float(params.get("min_return_pct", 0.0))
        top_n = max(int(params.get("top_n", 50)), 0)

        rows = list(context.rows)
        total = len(rows)
        funnel: list[ScreenerFunnelStage] = [
            ScreenerFunnelStage(label="Universe", remaining=total, eliminated=0)
        ]

        stage1 = [r for r in rows if r.last_close >= min_close]
        funnel.append(
            ScreenerFunnelStage(
                label=f"Last Close >= ${min_close:,.2f}",
                remaining=len(stage1),
                eliminated=total - len(stage1),
            )
        )

        stage2 = [r for r in stage1 if r.return_pct >= min_return_pct]
        funnel.append(
            ScreenerFunnelStage(
                label=f"Period Return % >= {min_return_pct:,.2f}%",
                remaining=len(stage2),
                eliminated=len(stage1) - len(stage2),
            )
        )

        stage2.sort(key=lambda r: (-r.avg_daily_dollar_volume, r.symbol))
        winners = {r.symbol for r in stage2[:top_n]}
        funnel.append(
            ScreenerFunnelStage(
                label=f"Top {top_n} by Avg Daily $ Vol",
                remaining=len(winners),
                eliminated=len(stage2) - len(winners),
            )
        )

        evaluated = [
            r.model_copy(update={"passed": r.symbol in winners}) for r in rows
        ]
        evaluated.sort(
            key=lambda r: (0 if r.passed else 1, -r.avg_daily_dollar_volume, r.symbol)
        )
        return ScreenerResult(
            spec=context.spec,
            total_symbols=total,
            passed_symbols=len(winners),
            rows=evaluated,
            funnel=funnel,
            available_extra_metrics=list(context.available_extra_metrics),
        )
