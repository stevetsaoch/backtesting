# Event System & Telemetry (`event/`)

This document covers the typed, memory-bounded event recording and reading subsystem that persists backtesting activity as atomic Parquet chunks and powers the `/events` NiceGUI review dashboard.

---

## Event Capture → Storage → Read Pipeline

```mermaid
flowchart LR
    EMIT["Emitters\nRunner | Actor | Strategy | Watchlist\nCandidateManager | OrderValidator\nOrderTicketManager | PositionEvaluator"] --> EM["EventManager\nseq counter + deque buffer\nrecord_level filtering"]
    EM --> REF["save_reference()\n(watchlist / universe tables)"]
    EM --> FLUSH["flush() / save_and_reset()\n(auto-flushes at max_buffer_size=50,000)"]

    FLUSH --> STORE{"EventStore Protocol"}
    STORE --> PQ["ParquetEventStore\natomic snappy Parquet chunks\n<root>/<run_id>/<mission_id>/events/"]
    STORE --> MEM["InMemoryEventStore\n(unit tests)"]

    PQ --> RDR["EventReader\nload_events() | load_universe()\nfunnel_summary()"]
    MEM --> RDR
    RDR --> GUI["gui/event_loader.py\n(/events Dashboard)"]
```

---

## Opportunity Funnel & Drop Stages

```mermaid
flowchart TD
    S0["SESSION_STARTED"] --> W["WATCHLIST_CREATED\n(universe_size -> passed_count)"]
    W --> ES["ENTRY_SIGNAL_TRIGGERED"]
    ES --> CR["CANDIDATES_RANKED"]
    CR --> PV["PRE_ORDER_VALIDATED"]
    PV --> OC["ORDER_CREATED"]
    OC --> POV["POST_ORDER_VALIDATED"]
    POV --> OS["ORDER_SUBMITTED"]
    OS --> OA["ORDER_ACCEPTED"]
    OA --> OF["ORDER_FILLED / ORDER_PARTIALLY_FILLED"]
    OF --> PO["POSITION_OPENED"]
    PO --> PC["POSITION_CLOSED"]

    CR -. "RANKED_OUT" .-> DROP["OPPORTUNITY_DROPPED"]
    PV -. "PRE_VALIDATION" .-> DROP
    POV -. "POST_VALIDATION" .-> DROP
    OC -. "SIZING_ZERO" .-> DROP
    OS -. "ORDER_REJECTED" .-> DROP
    OA -. "ORDER_CANCELED / ORDER_EXPIRED" .-> DROP
```

---

## Module Breakdown

| File | Responsibility | Key Symbols |
|---|---|---|
| `event/schemas.py` | Frozen Pydantic V2 `EventEnvelope` + all typed payload models, `EventType`, `EventRecordLevel`, `OpportunityDropStage`, JSON normalization/parsing | `SCHEMA_VERSION`, `EventRecordLevel`, `EventType`, `OpportunityDropStage`, `BaseEventPayload`, `EventEnvelope`, `should_record_event()`, `serialize_payload_json()`, `parse_payload_json()` |
| `event/manager.py` | Run/mission-scoped buffered recorder assigning monotonic `seq`, filtering by `EventRecordLevel`, saving reference DataFrames, and flushing on buffer limit or daily rollover | `EventManager` |
| `event/store.py` | Storage protocol, atomic PyArrow Parquet implementation (writes `.<name>.<pid>.<uuid>.tmp` then `os.replace`), and in-memory test double | `EVENT_PARQUET_SCHEMA`, `EventStore`, `ParquetEventStore`, `InMemoryEventStore` |
| `event/reader.py` | Read-only analytical helper querying `EventStore` for filtered event lists, universe reference tables, and per-day funnel summaries | `EventReader` |

---

## `EventType` Categories

| Category | Event Types |
|---|---|
| **Lifecycle** | `MISSION_STARTED`, `MISSION_ENDED`, `SESSION_STARTED`, `SESSION_ENDED` |
| **Screening & Funnel** | `WATCHLIST_CREATED`, `ENTRY_SIGNAL_TRIGGERED`, `CANDIDATES_RANKED`, `PRE_ORDER_VALIDATED`, `POST_ORDER_VALIDATED`, `OPPORTUNITY_DROPPED`, `EXIT_SIGNAL_TRIGGERED`, `FORCED_CLOSE_TRIGGERED` |
| **Order Lifecycle** | `ORDER_CREATED`, `ORDER_SUBMITTED`, `ORDER_ACCEPTED`, `ORDER_PARTIALLY_FILLED`, `ORDER_FILLED`, `ORDER_CANCELED`, `ORDER_REJECTED`, `ORDER_EXPIRED` |
| **Position & Account** | `POSITION_OPENED`, `POSITION_CLOSED`, `ACCOUNT_STATE_UPDATED` |

### `EventRecordLevel`
- `SUMMARY`: minimal lifecycle/trade events (skips watchlist reference Parquet table writes).
- `STANDARD` *(default)*: balanced funnel + order/position events (watchlist reference stores passed rows only).
- `FULL`: captures complete diagnostic detail (watchlist reference stores full universe snapshot).

---

## Storage Schema (`EVENT_PARQUET_SCHEMA`)
All event timestamps (`timestamp_utc`, `bar_timestamp_utc`) are stored as `timestamp[us]` in **UTC**. Payloads are serialized into `payload_json` using strict JSON with `Decimal`/`Enum`/`Path`/`UUID`/Nautilus type coercion.

---

## Related Documentation
- Emitters: [trading_engine_runtime.md](trading_engine_runtime.md), [order_position_lifecycle.md](order_position_lifecycle.md)
- Visualization: [gui_viewer.md](gui_viewer.md)
