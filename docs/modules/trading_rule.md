# Module: `trading_rule/`

## Purpose

The `trading_rule/` module stores all session/portfolio/risk/position/order/fee limits in a typed `TradingRule` Pydantic container and recalculates derived budgets (tradable balance, max order value, intraday loss limit, estimated round-trip fee, cost efficiency floor, remaining trades) at each session start from the live account balance.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `trading_rule/manager.py` | 97 | Computes derived session risk & cost budgets from account balance | `compute_estimated_trade_cost()`, `TradingRuleManager`, `ORBTradingRuleManager` |
| `trading_rule/registry.py` | 3 | Maps `"orb_trading_rule_manager"` to `ORBTradingRuleManager` | `TRADING_RULE_MANAGER_REGISTRY` |
| `trading_rule/schemas.py` | 116 | Pydantic V2 container for all rule groups (incl. `SessionRule.daily_reset_at`) + unified preset schema | `PortfolioInfo`, `FeeModelInfo`, `OrderRule`, `PositionRule`, `RiskRule`, `SessionRule`, `TradingRule`, `TradingRulePreset` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        STR["strategy/base.py"]
        RUN["runner.py"]
        MIS["mission/{builder,manager,schemas}.py"]
        PRE["preset/schemas.py"]
        ORD["order/{composer,validator}.py"]
        POS["position/evaluator.py"]
        TST["tests/backtesting/\ntest_mission_refactor.py\ntest_session_alignment.py\ntest_trading_engine_fixes.py"]
    end

    subgraph TR["trading_rule/"]
        REG["registry.py"]
        MGR["manager.py"]
        SCH["schemas.py"]
    end

    subgraph Repo["Imports From This Repo"]
        PROT["protocols/provider.py\n(AccountInfoProvider)"]
        RSCH["schemas.py (SweepConfig)"]
    end

    subgraph Ext["External Libraries"]
        PYD["pydantic"]
        NT["nautilus_trader.model\n(Venue, Currency)"]
    end

    STR --> REG
    STR --> SCH
    RUN --> SCH
    MIS --> SCH
    PRE --> SCH
    ORD --> SCH
    POS --> SCH
    TST --> MGR
    TST --> SCH

    REG --> MGR
    MGR --> PROT
    MGR --> SCH
    SCH --> RSCH
    SCH --> PYD
    SCH --> NT
```

---

## Per-File Documentation & Connections

### 1. `trading_rule/manager.py` (97 lines)
**Purpose:** `compute_estimated_trade_cost()` (clamped round-trip fee matching `IbkrTieredFeeModel`) and `ORBTradingRuleManager.update()` / `update_remaining_trade()`.
- **Imports From This Repo:**
  - `protocols.provider.AccountInfoProvider` — reads `balance_total(currency)` without coupling to Nautilus portfolio internals.
  - `trading_rule.schemas.TradingRule` — mutated in place with recomputed session limits.
- **External Libraries:** `abc`, `decimal.Decimal`.
- **Used By (Callers):** `trading_rule/registry.py` (line 1), `tests/backtesting/test_trading_engine_fixes.py` (line 41).

### 2. `trading_rule/registry.py` (3 lines)
**Purpose:** Maps `"orb_trading_rule_manager"` to `ORBTradingRuleManager`.
- **Imports From This Repo:** `trading_rule.manager.ORBTradingRuleManager`.
- **Used By (Callers):** `strategy/base.py` (line 26).

### 3. `trading_rule/schemas.py` (116 lines)
**Purpose:** Defines the structured `TradingRule` hierarchy (`PortfolioInfo`, `FeeModelInfo`, `OrderRule`, `PositionRule`, `RiskRule`, `SessionRule` with `daily_reset_at`) and unified `TradingRulePreset` DTO.
- **Imports From This Repo:** `schemas.SweepConfig`.
- **External Libraries:** `datetime`, `decimal.Decimal`, `pydantic.{BaseModel, ConfigDict}`, `nautilus_trader.model.{Venue, Currency}`.
- **Used By (Callers):** `trading_rule/manager.py`, `strategy/base.py`, `runner.py`, `order/{composer,validator}.py`, `position/evaluator.py`, `mission/{builder,manager,schemas}.py`, `preset/schemas.py`, `tests/backtesting/{test_mission_refactor,test_session_alignment,test_trading_engine_fixes}.py`.

---

## Related Documentation
- Subsystem overview: [signals_candidates_rules.md](../signals_candidates_rules.md)
- Fee model mirror: [fee.md](fee.md)
