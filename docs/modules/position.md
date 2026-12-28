# Module: `position/`

## Purpose

The `position/` module monitors open positions to determine whether either the EOD forced-close time (respecting early-close sessions via `TradingCalendarService`) or an instrument's exit signal has triggered, emitting `FORCED_CLOSE_TRIGGERED` / `EXIT_SIGNAL_TRIGGERED` telemetry so `strategy/` can cancel pending orders and close positions.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `position/evaluator.py` | 194 | Abstract `PositionEvaluator` and concrete `ORBPositionEvaluator` | `PositionEvaluator`, `ORBPositionEvaluator` |
| `position/registry.py` | 3 | Maps `"orb_position_evaluator"` to `ORBPositionEvaluator` | `POSITION_EVALUATOR_REGISTRY` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        STR["strategy/base.py"]
        TST["tests/backtesting/\ntest_session_alignment.py\ntest_trading_engine_fixes.py"]
    end

    subgraph Pos["position/"]
        REG["registry.py"]
        EVAL["evaluator.py"]
    end

    subgraph Repo["Imports From This Repo"]
        TR["trading_rule/schemas.py"]
        CAL["market_data/provider/calendar.py"]
        TS["trading_signal/{signal,manager}.py"]
        PROT["protocols/provider.py"]
        EVT["event/{manager,schemas}.py"]
    end

    subgraph Ext["External Libraries"]
        NT["nautilus_trader.model\nPosition, Order, InstrumentId, ClientOrderId"]
    end

    STR --> REG
    TST --> EVAL
    REG --> EVAL

    EVAL --> TR
    EVAL --> CAL
    EVAL --> TS
    EVAL --> PROT
    EVAL --> EVT
    EVAL --> NT
```

---

## Per-File Documentation & Connections

### 1. `position/evaluator.py` (194 lines)
**Purpose:** Evaluates `evaluate_forced_close_triggered()` (EOD clock check with early-close clamping) and `evaluate_exit_signal_triggered()` (active exit signal check for each open position's opening order), tracking affected `client_order_ids` and emitting events.
- **Imports From This Repo:**
  - `trading_rule.schemas.TradingRule` — reads `session_rule.forced_close_at`.
  - `market_data.provider.calendar.{NY_TZ, TradingCalendarService, utc_to_ny_time}` — aligns forced-close check to US/Eastern and handles early-close dates.
  - `trading_signal.signal.BaseSignal` & `trading_signal.manager.SignalManager` — queries exit signals keyed by opening `ClientOrderId`.
  - `protocols.provider.{ClockProvider, CacheInfoProvider}` — accesses UTC clock, open positions, and open orders.
  - `event.manager.EventManager` & `event.schemas.{EventType, ExitSignalTriggeredPayload, ForcedCloseTriggeredPayload}` — emits close trigger telemetry.
- **External Libraries:** `abc`, `nautilus_trader.model` (`PositionSide`, `OrderSide`, `Position`, `InstrumentId`, `ClientOrderId`, `Order`).
- **Used By (Callers):**
  - `position/registry.py` (line 1).
  - `tests/backtesting/test_session_alignment.py` (line 14) — verifies forced-close clamping on regular & early-close sessions.
  - `tests/backtesting/test_trading_engine_fixes.py` (line 33).

### 2. `position/registry.py` (3 lines)
**Purpose:** Maps `"orb_position_evaluator"` to `ORBPositionEvaluator`.
- **Imports From This Repo:** `position.evaluator.ORBPositionEvaluator`.
- **Used By (Callers):** `strategy/base.py` (line 32).

---

## Related Documentation
- Subsystem overview: [order_position_lifecycle.md](../order_position_lifecycle.md)
- Order execution & closing: [order.md](order.md)
