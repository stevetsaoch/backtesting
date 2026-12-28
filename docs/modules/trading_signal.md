# Module: `trading_signal/`

## Purpose

The `trading_signal/` module evaluates rolling bar-buffer **factors** (`CLVFactor`, `TwoBarHigherCloseFactor`, `OneHourNoNewHigh`), groups them into entry/exit **signals** (`ORBEntrySignal`, `ORBExitSignal`), and tracks active entry signals (per watchlist instrument) and exit signals (per open order ticket) inside `ORBSignalManager`.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `trading_signal/factor.py` | 169 | Rolling bar-buffer factors + `FACTOR_REGISTRY` | `_to_naive_utc`, `Factor`, `CLVFactor`, `TwoBarHigherCloseFactor`, `OneHourNoNewHigh`, `FACTOR_REGISTRY` |
| `trading_signal/signal.py` | 113 | Bundles factors into boolean/metric entry & exit signals | `build_factor()`, `BaseSignal`, `ORBEntrySignal`, `ORBExitSignal` |
| `trading_signal/signal_registry.py` | 7 | Maps signal names to `BaseSignal` subclasses | `SIGNAL_REGISTRY` |
| `trading_signal/manager.py` | 183 | Tracks active entry/exit signals and updates them on each bar batch | `InstrumentSignal`, `OrderTicketSignal`, `SignalManager`, `SIGNAL_MANAGER`, `ORBSignalManager` |
| `trading_signal/manager_registry.py` | 3 | Maps `"orb_signal_manager"` to `ORBSignalManager` | `SIGNAL_MANAGER_REGISTRY` |
| `trading_signal/schemas.py` | 72 | Factor/signal config & preset inbound/outbound schemas | `FactorConfig`, `FactorPresetInbound`, `FactorPresetOutbound`, `SignalMeta`, `SignalMetaPresetInbound`, `SignalMetaPresetOutbound` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        STR["strategy/base.py"]
        CAN["candidate/{manager,ranking}.py"]
        POS["position/evaluator.py"]
        MIS["mission/{builder,manager,schemas}.py"]
        PRE["preset/schemas.py"]
        TST["tests/backtesting/\ntest_trading_engine_fixes.py\ntest_mission_refactor.py"]
    end

    subgraph TS["trading_signal/"]
        MR["manager_registry.py"]
        MGR["manager.py"]
        SR["signal_registry.py"]
        SIG["signal.py"]
        FAC["factor.py"]
        SCH["schemas.py"]
    end

    subgraph Repo["Imports From This Repo"]
        RSCH["schemas.py (Operator, SweepConfig)"]
        CSCH["candidate/schemas.py\n(FactorRankingConfigs, AggregationMethod)"]
    end

    subgraph Ext["External Libraries"]
        NT["nautilus_trader\nBar, ClientOrderId, InstrumentId, unix_nanos_to_dt"]
        PYD["pydantic"]
    end

    STR --> MR
    STR --> MGR
    STR --> SCH
    CAN --> MGR
    CAN --> SCH
    POS --> MGR
    POS --> SIG
    MIS --> SCH
    PRE --> SCH
    TST --> FAC
    TST --> MGR
    TST --> SIG
    TST --> SCH

    MR --> MGR
    MGR --> SR
    MGR --> SIG
    MGR --> SCH
    SR --> SIG
    SIG --> FAC
    SIG --> SCH
    FAC --> RSCH
    SCH --> RSCH
    SCH --> CSCH
    MGR --> NT
    MGR --> PYD
    FAC --> NT
```

---

## Per-File Documentation & Connections

### 1. `trading_signal/factor.py` (169 lines)
**Purpose:** Abstract `Factor` base class, 3 concrete factors (`CLVFactor`, `TwoBarHigherCloseFactor`, `OneHourNoNewHigh`), `_to_naive_utc()` helper, and `FACTOR_REGISTRY`.
- **Imports From This Repo:** `schemas.Operator` — threshold comparison operator.
- **External Libraries:** `datetime`, `abc`, `collections.deque`, `typing.Any`, `nautilus_trader.core.datetime.unix_nanos_to_dt`, `nautilus_trader.model.Bar`.
- **Used By (Callers):** `trading_signal/signal.py` (line 9), `tests/backtesting/test_trading_engine_fixes.py` (line 42).

### 2. `trading_signal/signal.py` (113 lines)
**Purpose:** `build_factor()` factory plus `BaseSignal`, `ORBEntrySignal`, and `ORBExitSignal`. A signal fires when all of its factors return `True`.
- **Imports From This Repo:** `trading_signal.factor.{FACTOR_REGISTRY, Factor}`, `trading_signal.schemas.FactorConfig`.
- **External Libraries:** `datetime`, `abc`, `typing.Any`, `nautilus_trader.model.Bar`.
- **Used By (Callers):** `trading_signal/signal_registry.py` (line 1), `trading_signal/manager.py` (line 11), `position/evaluator.py` (line 9), `tests/backtesting/test_trading_engine_fixes.py` (line 59).

### 3. `trading_signal/signal_registry.py` (7 lines)
**Purpose:** Maps `"orb_entry_signal"` and `"orb_exit_signal"` to signal classes.
- **Imports From This Repo:** `trading_signal.signal.{ORBEntrySignal, ORBExitSignal}`.
- **Used By (Callers):** `trading_signal/manager.py` (line 12).

### 4. `trading_signal/manager.py` (183 lines)
**Purpose:** `SignalManager` / `ORBSignalManager` maintaining `entry_signal_map` (`InstrumentId` → `InstrumentSignal`) and `exit_signal_map` (`ClientOrderId` → `OrderTicketSignal`), updated on each bar batch.
- **Imports From This Repo:** `trading_signal.schemas.SignalMeta`, `trading_signal.signal.BaseSignal`, `trading_signal.signal_registry.SIGNAL_REGISTRY`.
- **External Libraries:** `datetime`, `abc`, `typing.TypeVar`, `nautilus_trader.model.{Bar, ClientOrderId, InstrumentId}`, `pydantic.{BaseModel, ConfigDict}`.
- **Used By (Callers):**
  - `trading_signal/manager_registry.py` (line 1).
  - `strategy/base.py` (line 23).
  - `candidate/manager.py` (line 8) — reads triggered entry signals for ranking.
  - `position/evaluator.py` (line 10) — reads exit signals for open positions.
  - `tests/backtesting/test_trading_engine_fixes.py` (line 47).

### 5. `trading_signal/manager_registry.py` (3 lines)
**Purpose:** Maps `"orb_signal_manager"` to `ORBSignalManager`.
- **Imports From This Repo:** `trading_signal.manager.ORBSignalManager`.
- **Used By (Callers):** `strategy/base.py` (line 24).

### 6. `trading_signal/schemas.py` (72 lines)
**Purpose:** Runtime and preset sweep schemas for factors and signals.
- **Imports From This Repo:** `candidate.schemas.{FactorRankingConfigs, AggregationMethod, FactorRankingPresetOutbound}`, `schemas.{Operator, SweepConfig}`.
- **External Libraries:** `pydantic.BaseModel`, `dataclasses.dataclass`.
- **Used By (Callers):** `trading_signal/{manager,signal}.py`, `candidate/ranking.py`, `strategy/base.py`, `mission/{builder,manager,schemas}.py`, `preset/schemas.py`, `tests/backtesting/{test_mission_refactor,test_trading_engine_fixes}.py`.

---

## Related Documentation
- Subsystem overview: [signals_candidates_rules.md](../signals_candidates_rules.md)
- Downstream ranking: [candidate.md](candidate.md)
