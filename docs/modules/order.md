# Module: `order/`

## Purpose

The `order/` module manages the entire order ticket lifecycle: pre-order validation (instrument/session/PnL/open-position checks), parent/child ticket composition (entry + stop-loss + forced close), post-order validation (fee/risk floor checks), state/timestamp/MAE/MFE bookkeeping inside `OrderTicketManager`, and emitting order/position/drop events.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `order/order.py` | 706 | State enums, `OrderTicket` Pydantic model, and `OrderTicketManager` bookkeeping (including partial fills, MAE, MFE, and event emission) | `OrderState`, `OrderRole`, `PositionState`, `OrderTicket`, `OrderTicketManager` |
| `order/composer.py` | 435 | Builds parent and child `OrderTicketGroup` objects and forced-close orders (with early-close clamping and account-wide deployed balance) | `OrderTicketGroup`, `OrderTicketComposer`, `ORBOrderTicketComposer`, `ForcedCloseOrderComposer` |
| `order/validator.py` | 378 | Pre-order and post-order checks through the `validation_result` decorator | `OrderValidator`, `ORBLongOrderValidator` |
| `order/helpers.py` | 61 | Shared intraday bar and PnL helpers used by composer and validator | `get_last_bar()`, `get_intraday_realized_profit()`, `get_intraday_unrealized_profit()` |
| `order/registry.py` | 7 | Maps `"orb_order_composer"` and `"orb_long_order_validator"` | `ORDER_COMPOSER_REGISTRY`, `ORDER_VALIDATOR_REGISTRY` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        STR_B["strategy/base.py"]
        STR_I["strategy/intraday.py"]
        RUN["runner.py"]
        TST["tests/backtesting/\ntest_session_alignment.py\ntest_trading_engine_fixes.py"]
    end

    subgraph Ord["order/"]
        REG["registry.py"]
        CMP["composer.py"]
        VAL["validator.py"]
        ORD["order.py"]
    end

    subgraph Repo["Imports From This Repo"]
        WL["watchlist/interfaces.py"]
        PROT["protocols/provider.py"]
        CAL["market_data/provider/calendar.py"]
        TR["trading_rule/schemas.py"]
        EVT["event/{manager,schemas}.py"]
    end

    subgraph Ext["External Libraries"]
        NT["nautilus_trader\nOrder, InstrumentId, ClientOrderId,\nPositionId, Bar, Price, Quantity, Money"]
        PYD["pydantic / pandas"]
    end

    STR_B --> REG
    STR_B --> ORD
    STR_B --> CMP
    STR_I --> ORD
    RUN --> ORD
    TST --> CMP
    TST --> VAL
    TST --> ORD

    REG --> CMP
    REG --> VAL
    CMP --> ORD
    VAL --> ORD

    CMP --> WL
    CMP --> PROT
    CMP --> CAL
    CMP --> TR
    CMP --> EVT
    VAL --> TR
    VAL --> CAL
    VAL --> PROT
    VAL --> EVT
    ORD --> PROT
    ORD --> EVT
    CMP --> NT
    VAL --> NT
    ORD --> NT
    ORD --> PYD
```

---

## Per-File Documentation & Connections

### 1. `order/order.py` (692 lines)
**Purpose:** Core state enums (`OrderState`, `OrderRole`, `PositionState`), `OrderTicket` DTO with custom `convert_data_type` serializer, and `OrderTicketManager` tracking the shared `order_ticket_book` (timestamps, filled price/qty, costs, realized PnL, MAE/MFE, and lifecycle events).
- **Imports From This Repo:**
  - `protocols.provider.ClockProvider`: stamps event/transition UTC timestamps.
  - `event.manager.EventManager` & `event.schemas.*`: emits all `ORDER_*`, `POSITION_*`, and `OPPORTUNITY_DROPPED` events.
- **External Libraries:** `enum`, `datetime`, `pandas`, `typing.Literal`, `decimal.Decimal`, `collections.defaultdict`, `pydantic`, `nautilus_trader.model` (`Order`, `InstrumentId`, `ClientOrderId`, `PositionId`, `Bar`, `OrderSide`, `OrderType`, `TimeInForce`, `Price`, `Quantity`, `Money`).
- **Used By (Callers):** `order/composer.py` (line 21), `order/validator.py` (line 16), `runner.py` (line 36), `strategy/base.py` (line 30), `strategy/intraday.py` (line 6), `tests/backtesting/test_trading_engine_fixes.py` (line 31).

### 2. `order/composer.py` (442 lines)
**Purpose:** Builds `OrderTicketGroup` (`parent` entry + `child` stop-loss) for the top-ranked candidate (emitting `RANKED_OUT` for `candidates[1:]`), sizes quantity with down-sizing rules, resolves forced-close UTC via `TradingCalendarService`, and creates forced-close market orders.
- **Imports From This Repo:** `watchlist.interfaces.{T_WL_CO, ORBWatchlistManagerInterface}`, `protocols.provider.{ClockProvider, OrderFactoryMethodProvider, CacheInfoProvider}`, `order.order.{OrderTicket, OrderState, OrderRole}`, `market_data.provider.calendar.{NY_TZ, TradingCalendarService, et_datetime_to_naive_utc}`, `trading_rule.schemas.TradingRule`, `event.{manager,schemas}`.
- **External Libraries:** `typing`, `decimal.Decimal`, `pydantic.BaseModel`, `abc`, `nautilus_trader.model` (`InstrumentId`, `BarType`, `Bar`, `Order`, `OrderSide`, `OrderType`, `TimeInForce`, `PositionSide`, `Quantity`), `nautilus_trader.core.datetime.unix_nanos_to_dt`.
- **Used By (Callers):** `order/registry.py` (line 1), `strategy/base.py` (line 31), `tests/backtesting/test_session_alignment.py` (line 12).

### 3. `order/validator.py` (390 lines)
**Purpose:** Executes pre-order checks (trading session, kill switch, available chance, remaining trades, not in open orders/positions, intraday PnL) and post-order checks (cost/risk minimums) using the `validation_result` decorator, emitting `PRE_ORDER_VALIDATED`, `POST_ORDER_VALIDATED`, and `OPPORTUNITY_DROPPED`.
- **Imports From This Repo:** `trading_rule.schemas.TradingRule`, `market_data.provider.calendar.{NY_TZ, TradingCalendarService, utc_to_ny_time}`, `protocols.provider.{ClockProvider, CacheInfoProvider}`, `order.order.OrderTicket`, `event.{manager,schemas}`.
- **External Libraries:** `re`, `decimal.Decimal`, `functools.wraps`, `typing`, `abc`, `collections.defaultdict`, `nautilus_trader.model` (`OrderSide`, `PositionSide`, `InstrumentId`, `ClientOrderId`, `Bar`, `BarType`), `nautilus_trader.core.datetime.unix_nanos_to_dt`.
- **Used By (Callers):** `order/registry.py` (line 2), `tests/backtesting/test_session_alignment.py` (line 13), `tests/backtesting/test_trading_engine_fixes.py` (line 32).

### 4. `order/registry.py` (7 lines)
**Purpose:** Maps `"orb_order_composer"` and `"orb_long_order_validator"` to their concrete classes.
- **Imports From This Repo:** `order.composer.{OrderTicketComposer, ORBOrderTicketComposer}`, `order.validator.ORBLongOrderValidator`.
- **Used By (Callers):** `strategy/base.py` (line 29).

---

### 5. `order/helpers.py` (61 lines)
**Purpose:** Shared helper functions extracted from `order/composer.py` and `order/validator.py` for fetching the most recent bar and summing intraday realized and unrealized PnL (UTC trading date).
- **Imports From This Repo:** `protocols.provider.CacheInfoProvider`, `trading_rule.schemas.TradingRule`.
- **External Libraries:** `datetime`, `decimal.Decimal`, `nautilus_trader.core.datetime.unix_nanos_to_dt`, `nautilus_trader.model.{Bar, BarType, InstrumentId}`, `nautilus_trader.model.enums.PositionSide`.
- **Used By (Callers):** `order/composer.py`, `order/validator.py`.

## Related Documentation
- Subsystem overview: [order_position_lifecycle.md](../order_position_lifecycle.md)
- Position exit checks: [position.md](position.md)
