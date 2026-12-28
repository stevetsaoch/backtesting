# Module: `protocols/`

## Purpose

The `protocols/` module defines structural `typing.Protocol` interfaces that decouple domain managers (`trading_rule/`, `watchlist/`, `candidate/`, `order/`, `position/`) from concrete NautilusTrader `Strategy`, `Clock`, `Cache`, `Portfolio`, and `OrderFactory` objects—enabling lightweight unit tests with simple fakes.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `protocols/provider.py` | 55 | 4 structural protocol interfaces | `AccountInfoProvider`, `ClockProvider`, `OrderFactoryMethodProvider`, `CacheInfoProvider` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        TR["trading_rule/manager.py\n(AccountInfoProvider)"]
        WL["watchlist/manager.py\n(ClockProvider)"]
        CAN["candidate/manager.py\n(ClockProvider)"]
        OO["order/order.py\n(ClockProvider)"]
        OC["order/composer.py\n(Clock, OrderFactory, Cache)"]
        OV["order/validator.py\n(Clock, Cache)"]
        PE["position/evaluator.py\n(Clock, Cache)"]
    end

    subgraph Prot["protocols/"]
        P["provider.py"]
    end

    subgraph Ext["External Libraries"]
        NT["nautilus_trader.model\nBar, BarType, Currency, InstrumentId,\nMoney, Price, Quantity, Order, Position"]
    end

    TR --> P
    WL --> P
    CAN --> P
    OO --> P
    OC --> P
    OV --> P
    PE --> P
    P --> NT
```

---

## Per-File Documentation & Connections

### 1. `protocols/provider.py` (55 lines)
- **Imports From This Repo:** None (leaf interface module).
- **External Libraries:** `datetime`, `typing.Protocol`, `nautilus_trader.model` (`Bar`, `BarType`, `Currency`, `InstrumentId`, `Money`, `Price`, `Quantity`, `OrderSide`, `PositionSide`, `TimeInForce`, `Instrument`, `Order`, `Position`).
- **Used By (Callers):** `candidate/manager.py` (7), `order/composer.py` (16), `order/order.py` (14), `order/validator.py` (15), `position/evaluator.py` (11), `trading_rule/manager.py` (6), `watchlist/manager.py` (17).

---

## Related Documentation
- Foundation overview: [core_infrastructure.md](../core_infrastructure.md)
