# Market data sync pipelines

This reference document describes the three reference-data sync pipelines run by `python startup.py` (and available standalone).

## Overview Flow

```mermaid
flowchart TD
    subgraph Assets["1. Assets (market_data/asset/)"]
        A1["TradingClient.get_all_assets\n(US_EQUITY: ACTIVE + INACTIVE)"] --> A2["Deduplicate by UUID"]
        A2 --> A3["AssetRepository.upsert_many\n(TEMP TABLE COPY + ON CONFLICT id)"]
    end

    subgraph Calendar["2. Market Calendar (market_data/calendar/)"]
        C1["TradingClient(raw_data=True).get_calendar\n(2016-01-01 .. today + 365d)"] --> C2["Parse ET open/close &\nsession_open/session_close"]
        C2 --> C3["Derive open_utc, close_utc,\nsession_open_utc, session_close_utc\n(ZoneInfo America/New_York -> UTC)"]
        C3 --> C4["MarketCalendarRepository.upsert_many\n(TEMP TABLE COPY + ON CONFLICT date)"]
    end

    subgraph CorpActions["3. Corporate Actions (market_data/corporate_actions/)"]
        CA1{"Table has\nmax(process_date)?"}
        CA1 -- "Yes (incremental)" --> CA2["start = max(process_date) - 7 days"]
        CA1 -- "No or --full-backfill" --> CA3["start = 2016-01-01"]
        CA2 --> CA4["90-day chunks, limit=None\n(full pagination, AlpacaRateLimiter)"]
        CA3 --> CA4
        CA4 --> CA5["Expand multi-symbol events\ninto 1 row per involved symbol\n+ full verbatim payload JSONB"]
        CA5 --> CA6["CorporateActionsRepository.upsert_many\n(ON CONFLICT (id, symbol))"]
    end
```

---

## Pipeline Details

### 1. Assets (`market_data.assets`)
- **Modules**: `market_data/asset/manager.py`, `market_data/asset/repository.py`
- **Behavior**: Fetches both `ACTIVE` and `INACTIVE` `US_EQUITY` assets from Alpaca and performs a set-based upsert (`ON CONFLICT (id) DO UPDATE ... WHERE ... IS DISTINCT FROM ...`). `edited_at` is only set when a row actually changes.
- **Query helpers**:
  - `AssetRepository.get_symbols(exchanges=..., status=..., statuses=...)`
  - `AssetRepository.get_symbol_statuses(exchanges=..., statuses=...)` (returns `{symbol: 'active' | 'inactive'}`)

### 2. Market Calendar (`market_data.market_calendar`)
- **Modules**: `market_data/calendar/manager.py`, `market_data/calendar/repository.py`
- **Standalone CLI**: `python -m market_data.calendar.manager`
- **API**: Alpaca v2 `/v2/calendar` (`raw_data=True`), range `2016-01-01` → `today + 365 days`.
- **ET → UTC conversion**:
  - `open`/`close` (`"09:30"`, `"16:00"`) and `session_open`/`session_close` (`"0400"`, `"2000"`) are parsed as naive `America/New_York` timestamps.
  - `et_to_naive_utc()` converts them through `ZoneInfo("America/New_York")` to naive UTC (`open_utc`, `close_utc`, `session_open_utc`, `session_close_utc`). It handles EST (`-05:00`), EDT (`-04:00`), and early-close days (for example, `13:00` ET becomes `18:00` UTC).

### 3. Corporate Actions (`market_data.corporate_actions`)
- **Modules**: `market_data/corporate_actions/manager.py`, `market_data/corporate_actions/repository.py`
- **Standalone CLI**:
  ```bash
  python -m market_data.corporate_actions.manager
  python -m market_data.corporate_actions.manager --full-backfill
  python -m market_data.corporate_actions.manager --start-date 2025-01-01 --end-date 2025-12-31
  ```
- **All 16+ event types**: Uses `raw_data=True` and `limit=None` (bypassing `alpaca-py`'s default `limit=1000` cap so every page is fetched until `next_page_token` is `None`).
- **Composite Primary Key `(id, symbol)`**:
  - `parse_corporate_action_items()` scans all keys matching `key == "symbol" or key.endswith("_symbol")` (`symbol`, `old_symbol`, `new_symbol`, `source_symbol`, `acquiree_symbol`, `acquirer_symbol`) and emits **1 row per involved symbol** sharing the same event `id` and full `payload JSONB`.
  - Example: `GLYC → CBIO` (`name_changes`) produces both `(id, 'GLYC')` and `(id, 'CBIO')`, so `WHERE symbol = 'CBIO'` directly returns all 9 `CBIO` events.
- **Incremental lookback**: On normal runs, starts at `MAX(process_date) - 7 days` to catch new events and late revisions in ~1 to 2 seconds.
