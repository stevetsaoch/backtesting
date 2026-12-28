from __future__ import annotations

from decimal import Decimal
from typing import Any

from nautilus_trader.backtest.models import FeeModel
from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.objects import Money


class IbkrTieredFeeConfig(StrategyConfig, frozen=True):
    fee_per_share: Decimal = Decimal("0.005")
    fixed_fee: Decimal = Decimal("1.0")
    max_fee_ratio: Decimal = Decimal("0.01")


class IbkrTieredFeeModel(FeeModel):
    def __init__(self, config: IbkrTieredFeeConfig) -> None:
        super().__init__()
        self.fee_per_share: Decimal = config.fee_per_share
        self.fixed_fee: Decimal = config.fixed_fee
        self.max_fee_ratio: Decimal = config.max_fee_ratio

    def get_commission(
        self,
        order: Any,
        fill_qty: Any,
        fill_px: Any,
        instrument: Any,
    ) -> Money:
        qty = fill_qty.as_decimal() if hasattr(fill_qty, "as_decimal") else Decimal(str(fill_qty))
        px = fill_px.as_decimal() if hasattr(fill_px, "as_decimal") else Decimal(str(fill_px))

        trade_value = qty * px
        init_fee = qty * self.fee_per_share
        max_fee = trade_value * self.max_fee_ratio
        fee = min(max(init_fee, self.fixed_fee), max_fee)

        return Money(fee, instrument.quote_currency)
