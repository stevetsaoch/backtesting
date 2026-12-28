# Module: `indicator/`

## Purpose

The `indicator/` module defines stateful intraday indicator fields (OHLC, high/low timestamps, trading value, amplitude, ATR), wraps them in NautilusTrader `Indicator` objects, provides Pydantic V2 config/preset schemas, and resolves field/indicator names through registries.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `indicator/field.py` | 275 | Base `IndicatorField` ABC, `TYPE_REGISTRY`, and 8 concrete intraday fields | `TYPE_REGISTRY`, `IndicatorField`, `IntradayOpenField`, `IntradayHighField`, `IntradayLowField`, `IntradayHighUpdatedAtField`, `IntradayLowUpdatedAtField`, `IntradayTradingValueField`, `IntradayAmplitudeField`, `IntradayATRField` |
| `indicator/field_registry.py` | 21 | Maps field names to `IndicatorField` subclasses | `FIELD_REGISTRY` |
| `indicator/indicator.py` | 52 | Wraps a dict of `IndicatorField` objects in a Nautilus `Indicator` | `CustomIndicator`, `IntradayShortPeriodIndicator` |
| `indicator/indicator_registry.py` | 5 | Maps indicator names to `CustomIndicator` subclasses | `INDICATOR_REGISTRY` |
| `indicator/schemas.py` | 65 | Field & indicator metadata + preset inbound/outbound schemas | `IndicatorFieldConfig`, `IndicatorFieldPresetInbound`, `IndicatorFieldPresetOutbound`, `IndicatorMeta`, `IndicatorMetaPresetInbound`, `IndicatorMetaPresetOutbound` |
| `indicator/util.py` | 29 | Topologically builds fields from `IndicatorFieldConfig` list | `build_fields()` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        ACT["actor/base.py"]
        WL["watchlist/manager.py"]
        MIS["mission/{builder,manager,schemas}.py"]
        PRE["preset/schemas.py"]
        TST["tests/backtesting/\ntest_trading_engine_fixes.py\ntest_mission_refactor.py"]
    end

    subgraph Ind["indicator/"]
        IR["indicator_registry.py"]
        IND["indicator.py"]
        UTIL["util.py"]
        FR["field_registry.py"]
        FLD["field.py"]
        SCH["schemas.py"]
    end

    subgraph Repo["Imports From This Repo"]
        RSCH["schemas.py\n(Operator, SweepConfig)"]
    end

    subgraph Ext["External Libraries"]
        NT["nautilus_trader\nIndicator, Bar, BarType, unix_nanos_to_dt"]
    end

    ACT --> IR
    ACT --> SCH
    WL --> FLD
    WL --> SCH
    MIS --> SCH
    PRE --> SCH
    TST --> FLD
    TST --> SCH

    IR --> IND
    IND --> UTIL
    IND --> SCH
    UTIL --> FR
    UTIL --> FLD
    UTIL --> SCH
    FR --> FLD
    SCH --> RSCH
    IND --> NT
    FLD --> NT
```

---

## Per-File Documentation & Connections

### 1. `indicator/field.py` (275 lines)
**Purpose:** Stateful per-bar field calculators and `TYPE_REGISTRY` (maps field-type strings to Python types for DataFrame construction).
- **Imports From This Repo:** None (leaf module).
- **External Libraries:** `datetime`, `math`, `abc`, `collections.deque`, `typing.Any`, `nautilus_trader.core.datetime.unix_nanos_to_dt`, `nautilus_trader.model.Bar`.
- **Used By (Callers):**
  - `indicator/field_registry.py` (line 1) — registers all 8 concrete field classes.
  - `indicator/util.py` (line 3) — type-annotates `IndicatorField` return values.
  - `watchlist/manager.py` (line 15) — imports `TYPE_REGISTRY` to construct typed empty DataFrames.
  - `tests/backtesting/test_trading_engine_fixes.py` (line 23) — regression tests for reset, timestamp source, and zero-open/uninitialized guards.

### 2. `indicator/field_registry.py` (21 lines)
**Purpose:** Maps string field names (`"intraday_open"`, `"intraday_high"`, etc.) to `IndicatorField` subclasses.
- **Imports From This Repo:** `indicator.field` (all 8 concrete field classes) — populates `FIELD_REGISTRY`.
- **Used By (Callers):** `indicator/util.py` (line 5) — resolves field class by config name inside `build_fields()`.

### 3. `indicator/indicator.py` (52 lines)
**Purpose:** Subclasses Nautilus `Indicator` to aggregate multiple `IndicatorField` objects updated on every `handle_bar(bar)` and reset together via `_reset()`.
- **Imports From This Repo:**
  - `indicator.schemas.IndicatorFieldConfig` — configures fields inside `CustomIndicator.__init__`.
  - `indicator.util.build_fields` — constructs `self.fields` in dependency order.
- **External Libraries:** `abc.abstractmethod`, `nautilus_trader.indicators.base.Indicator`, `nautilus_trader.model.data.{Bar, BarType}`.
- **Used By (Callers):** `indicator/indicator_registry.py` (line 1) — registers `IntradayShortPeriodIndicator`.

### 4. `indicator/indicator_registry.py` (5 lines)
**Purpose:** Maps `"intraday_short_period"` to `IntradayShortPeriodIndicator`.
- **Imports From This Repo:** `indicator.indicator.IntradayShortPeriodIndicator`.
- **Used By (Callers):** `actor/base.py` (line 15) — resolves indicator class in `_register_indicator()`.

### 5. `indicator/schemas.py` (65 lines)
**Purpose:** Defines runtime (`IndicatorFieldConfig`, `IndicatorMeta`) and preset sweep inbound/outbound models.
- **Imports From This Repo:** `schemas.{Operator, SweepConfig}` — operator enum for watchlist filters and sweep-axis configs.
- **External Libraries:** `dataclasses.{dataclass, field}`, `pydantic.BaseModel`.
- **Used By (Callers):**
  - `actor/base.py` (line 11) — `IndicatorMeta` drives indicator registration.
  - `indicator/indicator.py` (line 6), `indicator/util.py` (line 4) — `IndicatorFieldConfig`.
  - `watchlist/manager.py` (line 16) — reads operator/threshold rules from `IndicatorMeta` / `IndicatorFieldConfig`.
  - `mission/{builder,manager,schemas}.py` & `preset/schemas.py` — preset loading, sweep expansion, and mission building.
  - `tests/backtesting/test_mission_refactor.py` (line 21) — verifies outbound preset models.

### 6. `indicator/util.py` (29 lines)
**Purpose:** Uses `graphlib.TopologicalSorter` to instantiate `IndicatorField` objects in dependency order.
- **Imports From This Repo:** `indicator.field.IndicatorField`, `indicator.schemas.IndicatorFieldConfig`, `indicator.field_registry.FIELD_REGISTRY`.
- **External Libraries:** `graphlib.{TopologicalSorter, CycleError}`.
- **Used By (Callers):** `indicator/indicator.py` (line 7) — called during `CustomIndicator.__init__`.

---

## Related Documentation
- Subsystem overview: [trading_engine_runtime.md](../trading_engine_runtime.md)
- Main consumers: [actor.md](actor.md), [watchlist.md](watchlist.md)
