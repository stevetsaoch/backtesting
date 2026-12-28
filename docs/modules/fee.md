# Module: `fee/`

## Purpose

The `fee/` module provides the NautilusTrader `FeeModel` simulating Interactive Brokers tiered equity commissions (`fee_per_share`, `fixed_fee` minimum, and `max_fee_ratio` cap).

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `fee/fee.py` | 39 | Frozen fee config and Nautilus `FeeModel` implementation | `IbkrTieredFeeConfig`, `IbkrTieredFeeModel` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        MIS["mission/builder.py"]
        TST["tests/backtesting/\ntest_trading_engine_fixes.py"]
    end

    subgraph Fee["fee/"]
        FEE["fee.py\nIbkrTieredFeeConfig\nIbkrTieredFeeModel"]
    end

    subgraph Ext["External Libraries"]
        NT["nautilus_trader\nFeeModel, StrategyConfig, Money"]
    end

    MIS --> FEE
    TST --> FEE
    FEE --> NT
```

---

## Per-File Documentation & Connections

### 1. `fee/fee.py` (39 lines)
**Purpose:** Computes per-order commission as `min(max(qty * fee_per_share, fixed_fee), trade_value * max_fee_ratio)` and returns `Money(fee, instrument.quote_currency)`.
- **Imports From This Repo:** None (leaf module).
- **External Libraries:** `decimal.Decimal`, `typing.Any`, `nautilus_trader.backtest.models.FeeModel`, `nautilus_trader.config.StrategyConfig`, `nautilus_trader.model.objects.Money`.
- **Used By (Callers):**
  - `mission/builder.py` (line 57) — wires the fee model into the Nautilus `BacktestVenueConfig` when building missions.
  - `tests/backtesting/test_trading_engine_fixes.py` (line 22) — verifies min/max clamping and decimal handling.

---

## Related Documentation
- Subsystem overview: [signals_candidates_rules.md](../signals_candidates_rules.md)
- Cost-estimation mirror: [trading_rule.md](trading_rule.md)
