from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal

from protocols.provider import AccountInfoProvider
from trading_rule.schemas import TradingRule


def compute_estimated_trade_cost(
    *,
    order_value_maximum: Decimal,
    target_profit_minimum: Decimal,
    fee_per_share: Decimal,
    minimum_fee_per_order: Decimal,
    maximum_fee_ratio_per_order: Decimal,
) -> Decimal:
    """Compute round-trip estimated trade cost, preserving share fees between min and max."""
    if target_profit_minimum <= Decimal("0"):
        raise ValueError(
            f"target_profit_minimum must be > 0, got {target_profit_minimum}"
        )
    est_share_fee = (order_value_maximum / target_profit_minimum) * fee_per_share
    max_fee = maximum_fee_ratio_per_order * order_value_maximum
    one_way_fee = min(max(minimum_fee_per_order, est_share_fee), max_fee)
    return one_way_fee * Decimal("2")


class TradingRuleManager(ABC):
    def __init__(
        self,
        trading_rule: TradingRule,
        account_info_provider: AccountInfoProvider,
    ) -> None:
        self._trading_rule: TradingRule = trading_rule
        self._account_info_provider: AccountInfoProvider = account_info_provider

    @abstractmethod
    def update(self) -> None: ...

    @abstractmethod
    def update_remaining_trade(self, size: int) -> None: ...


class ORBTradingRuleManager(TradingRuleManager):
    def __init__(
        self,
        trading_rule: TradingRule,
        account_info_provider: AccountInfoProvider,
    ) -> None:
        super().__init__(trading_rule, account_info_provider)
        self._initial_remaining_trade: Decimal = trading_rule.risk_rule.remaining_trade

    def update_remaining_trade(self, size: int) -> None:
        self._trading_rule.risk_rule.remaining_trade -= Decimal(size)

    def update(self) -> None:
        balance_money = self._account_info_provider.balance_total(
            self._trading_rule.portfolio_info.currency
        )
        if balance_money is None:
            return

        last_balance = balance_money.as_decimal()
        self._trading_rule.portfolio_info.balance = last_balance

        tradable_balance = (
            last_balance * self._trading_rule.risk_rule.tradable_balance_ratio
        )
        self._trading_rule.risk_rule.tradable_balance = tradable_balance

        open_pos_max = self._trading_rule.position_rule.open_position_maximum
        if open_pos_max <= Decimal("0"):
            raise ValueError(f"open_position_maximum must be > 0, got {open_pos_max}")
        order_value_maximum = tradable_balance / open_pos_max
        self._trading_rule.order_rule.order_value_maximum = order_value_maximum

        intraday_loss_maximum = (
            last_balance * self._trading_rule.risk_rule.intraday_risk_ratio
        )
        self._trading_rule.risk_rule.intraday_loss_maximum = intraday_loss_maximum
        self._trading_rule.order_rule.order_size_multiplier_trigger_minimum = (
            intraday_loss_maximum
            * self._trading_rule.order_rule.order_size_multiplier_trigger_loss_ratio
        )

        cost_estimated = compute_estimated_trade_cost(
            order_value_maximum=order_value_maximum,
            target_profit_minimum=self._trading_rule.risk_rule.target_profit_minimum,
            fee_per_share=self._trading_rule.fee_model_info.fee_per_share,
            minimum_fee_per_order=self._trading_rule.fee_model_info.minimum_fee_per_order,
            maximum_fee_ratio_per_order=self._trading_rule.fee_model_info.maximum_fee_ratio_per_order,
        )
        self._trading_rule.risk_rule.cost_estimated_per_trade = cost_estimated

        cost_ratio_max = self._trading_rule.risk_rule.cost_ratio_maximum
        if cost_ratio_max <= Decimal("0"):
            raise ValueError(f"cost_ratio_maximum must be > 0, got {cost_ratio_max}")
        self._trading_rule.risk_rule.cost_efficiency_value_minimum = (
            cost_estimated / cost_ratio_max
        )
        self._trading_rule.risk_rule.risk_value_minimum = (
            last_balance * self._trading_rule.risk_rule.risk_value_ratio_minimum
        )
        self._trading_rule.risk_rule.remaining_trade = self._initial_remaining_trade
