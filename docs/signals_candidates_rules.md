# Signals, Candidate Ranking, Trading Rules & Fees

This document covers the modules that turn watchlist symbols into ranked trade candidates and compute account-level risk and fee budgets:

- `trading_signal/` (`factor.py`, `signal.py`, `manager.py`, `schemas.py`, `signal_registry.py`, `manager_registry.py`)
- `candidate/` (`manager.py`, `ranking.py`, `schemas.py`, `registry.py`)
- `trading_rule/` (`manager.py`, `schemas.py`, `registry.py`)
- `fee/fee.py`

---

## Signal → Ranking → Risk Budget Flow

```mermaid
flowchart TD
    WL["Watchlist\n(list[InstrumentId])"] --> SM["ORBSignalManager\nregister_entry_signal()\nupdate_signals(bars)"]
    SM --> SIG["ORBEntrySignal / ORBExitSignal\n(all factors must return True)"]
    SIG --> FAC["Factors (FACTOR_REGISTRY)\nCLVFactor\nTwoBarHigherCloseFactor\nOneHourNoNewHigh"]

    SM --> CM["ORBCandidateManager\nrank_candidate()"]
    CM --> RNK["PercentileRanking\n(TieBreakingMethod, AggregationMethod)"]
    RNK --> OUT["Ranked candidate list[InstrumentId]"]
    CM --> EVT1["emit(ENTRY_SIGNAL_TRIGGERED)\nemit(CANDIDATES_RANKED)"]

    ACCT["AccountInfoProvider\nbalance_total(currency)"] --> TRM["ORBTradingRuleManager.update()\n(runs per session)"]
    TRM --> COST["compute_estimated_trade_cost()\n(mirrors IbkrTieredFeeModel)"]
    TRM --> RULES["Updated TradingRule\ntradable_balance, order_value_maximum,\nintraday_loss_maximum, remaining_trade,\ncost_efficiency_value_minimum"]
```

---

## Module Breakdown

### `trading_signal/`
| File | Responsibility | Key Symbols |
|---|---|---|
| `trading_signal/factor.py` | Rolling bar-buffer factors producing both numeric `.value` (for ranking) and boolean `.signal` (for trigger checks) | `Factor`, `CLVFactor`, `TwoBarHigherCloseFactor`, `OneHourNoNewHigh`, `FACTOR_REGISTRY` |
| `trading_signal/signal.py` | Bundles a list of `Factor` instances built from `FactorConfig`; fires when every factor's `.signal` is `True` | `build_factor()`, `BaseSignal`, `ORBEntrySignal`, `ORBExitSignal` |
| `trading_signal/manager.py` | Tracks active entry signals (per watchlist instrument) and exit signals (per open order ticket) and updates them as bars arrive | `InstrumentSignal`, `OrderTicketSignal`, `SignalManager`, `ORBSignalManager` |
| `trading_signal/schemas.py` | Pydantic V2 configs and unified preset schemas | `FactorConfig`, `FactorPreset`, `SignalMeta`, `SignalMetaPreset` |
| `trading_signal/signal_registry.py` | Maps `"orb_entry_signal"` / `"orb_exit_signal"` to signal classes | `SIGNAL_REGISTRY` |
| `trading_signal/manager_registry.py` | Maps `"orb_signal_manager"` to `ORBSignalManager` | `SIGNAL_MANAGER_REGISTRY` |

### `candidate/`
| File | Responsibility | Key Symbols |
|---|---|---|
| `candidate/manager.py` | Collects triggered entry signals from `SignalManager`, delegates scoring to `CandidateRankingMethod`, and emits telemetry | `CandidateManager`, `ORBCandidateManager` |
| `candidate/ranking.py` | Flattens signal metrics into rankable tables and computes cross-sectional percentile ranks with configurable tie-breaking and aggregation | `FieldNameMeta`, `SignalResultFlat`, `RankingMetric`, `CandidateRankingMethod`, `PercentileRanking` |
| `candidate/schemas.py` | Ranking config DTOs, tie-breaking and aggregation enums, and unified preset models | `TieBreakingMethod`, `AggregationMethod`, `PercentileRankingConfig`, `ZScoreRankingConfig`, `FactorRankingConfigs`, `RankingConfig`, `*Preset` |
| `candidate/registry.py` | Maps `"orb_candidate_manager"` and `"percentile"` | `CANDIDATE_MANAGER_REGISTRY`, `RANKING_METHOD_REGISTRY` |

### `trading_rule/`
| File | Responsibility | Key Symbols |
|---|---|---|
| `trading_rule/manager.py` | Recomputes session-level risk, position, and order limits from current account balance | `compute_estimated_trade_cost()`, `TradingRuleManager`, `ORBTradingRuleManager` |
| `trading_rule/schemas.py` | Typed rule container (including `SessionRule.daily_reset_at`) and unified preset schema | `PortfolioInfo`, `FeeModelInfo`, `OrderRule`, `PositionRule`, `RiskRule`, `SessionRule`, `TradingRule`, `TradingRulePreset` |
| `trading_rule/registry.py` | Maps `"orb_trading_rule_manager"` to `ORBTradingRuleManager` | `TRADING_RULE_MANAGER_REGISTRY` |

> **Formula (`ORBTradingRuleManager.update`):**
> - `tradable_balance = balance * tradable_balance_ratio`
> - `order_value_maximum = tradable_balance / open_position_maximum`
> - `intraday_loss_maximum = balance * intraday_risk_ratio`
> - `cost_estimated_per_trade = 2 * min(max(min_fee, (order_value_maximum / target_profit_min) * fee_per_share), max_fee_ratio * order_value_maximum)`
> - `cost_efficiency_value_minimum = cost_estimated_per_trade / cost_ratio_maximum`

### `fee/fee.py`
| Symbol | Purpose |
|---|---|
| `IbkrTieredFeeConfig` | Frozen `StrategyConfig` (`fee_per_share=0.005`, `fixed_fee=1.0`, `max_fee_ratio=0.01`) |
| `IbkrTieredFeeModel` | Nautilus `FeeModel` clamping per-order commission: `min(max(qty * fee_per_share, fixed_fee), trade_value * max_fee_ratio)` |

---

## Related Documentation
- Upstream runtime & watchlist: [trading_engine_runtime.md](trading_engine_runtime.md)
- Downstream order creation & validation: [order_position_lifecycle.md](order_position_lifecycle.md)
