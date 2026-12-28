# Module: `market_data/provider/`

## Purpose

The `market_data/provider/` subpackage is the clean read-only integration boundary between `market_data` (Postgres + Nautilus catalog) and the backtesting engine (`mission/`, `runner.py`, `actor/`, `strategy/`, `order/`, `position/`).

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `market_data/provider/calendar.py` | 220 | DST-aware ET↔UTC helpers & `TradingCalendarService` (handles early closes) | `NY_TZ`, `UTC_TZ`, `MarketCalendarReader`, `MarketSessionWindow`, `et_datetime_to_naive_utc()`, `utc_to_ny_time()`, `next_et_time_utc()`, `TradingCalendarService` |
| `market_data/provider/catalog_loader.py` | 238 | Fast catalog bar loader using `nautilus_bar_index` coverage checks & `catalog_codec` fixed-point decode | `NautilusIndexChecker`, `CatalogCoverageError`, `CatalogLoadResult`, `CatalogBarLoader` |
| `market_data/provider/corporate_actions.py` | 65 | Corporate action lookup index for universe filtering | `CorporateActionsReader`, `CorporateActionIndex` |
| `market_data/provider/universe.py` | 157 | `UniverseProvider` protocol with `StaticUniverseProvider` & `PostgresUniverseProvider` | `VALID_CATALOG_STATUSES`, `AssetReader`, `NautilusIndexReader`, `UniverseProvider`, `iter_year_months()`, `StaticUniverseProvider`, `PostgresUniverseProvider` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        MAIN["main.py"]
        RUN["runner.py"]
        MIS["mission/{builder,manager}.py"]
        ENG["actor/{base,intraday}.py | strategy/base.py\norder/{composer,validator}.py\nposition/evaluator.py"]
    end

    subgraph Prov["market_data/provider/"]
        CAL["calendar.py"]
        LOAD["catalog_loader.py"]
        CA["corporate_actions.py"]
        UNI["universe.py"]
    end

    subgraph Repo["Imports From This Repo"]
        SCH["market_data/schemas.py"]
        CC["market_data/catalog_codec.py"]
        TRF["market_data/transformer/transformer.py"]
    end

    MAIN --> CAL
    MAIN --> LOAD
    MAIN --> CA
    MAIN --> UNI
    RUN --> CAL
    MIS --> CAL
    MIS --> LOAD
    MIS --> UNI
    ENG --> CAL

    CAL --> SCH
    CA --> SCH
    UNI --> CA
    UNI --> SCH
    LOAD --> UNI
    LOAD --> SCH
    LOAD --> CC
    LOAD --> TRF
```

---

## Per-File Documentation & Connections

- **`market_data/provider/calendar.py` (220L)** — imports `market_data.schemas.MarketCalendarFields`; exposes `et_datetime_to_naive_utc()`, `utc_to_ny_time()`, `next_et_time_utc()`, and `TradingCalendarService`. Used by `actor/{base,intraday}.py`, `mission/{builder,manager}.py`, `order/{composer,validator}.py`, `position/evaluator.py`, `runner.py` (33), `strategy/base.py` (33).
- **`market_data/provider/catalog_loader.py` (238L)** — imports `market_data.provider.universe.{VALID_CATALOG_STATUSES, iter_year_months}`, `market_data.schemas.NautilusBarIndexRecord`, `market_data.transformer.transformer.{dt_to_epoch_ns, parse_catalog_interval_ns}`, `market_data.catalog_codec.decode_fixed128_column`. Used by `mission/builder.py` (24) and `main.py`.
- **`market_data/provider/corporate_actions.py` (65L)** — imports `market_data.schemas.CorporateActionFields`. Used by `market_data/provider/universe.py` (7) and `main.py`.
- **`market_data/provider/universe.py` (157L)** — imports `market_data.provider.corporate_actions.CorporateActionIndex`, `market_data.schemas.NautilusBarIndexRecord`. Used by `market_data/provider/catalog_loader.py` (18), `mission/manager.py` (14), and `main.py`.

---

## Related Documentation
- Provider overview: [market_data_provider.md](../../market_data_provider.md)
