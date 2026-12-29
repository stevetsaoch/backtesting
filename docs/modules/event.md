# Module: `event/`

## Purpose

The `event/` module provides typed, memory-bounded, run/mission-scoped event recording over an abstract `EventStore` (`ParquetEventStore` in production, `InMemoryEventStore` in tests) plus a read-only `EventReader` for opportunity-funnel and trade lifecycle analysis in the `/events` GUI.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `event/schemas.py` | 429 | Frozen `EventEnvelope`, `EventType`, `EventRecordLevel`, `OpportunityDropStage`, all 20+ payload models, JSON serialization | `SCHEMA_VERSION`, `EventRecordLevel`, `EventType`, `OpportunityDropStage`, `EventEnvelope`, `PAYLOAD_REGISTRY`, `should_record_event()`, `serialize_payload_json()`, `parse_payload_json()` |
| `event/manager.py` | 148 | Buffered recorder assigning monotonic `seq`, filtering by `EventRecordLevel`, auto-flushing at `max_buffer_size=50,000` | `EventManager` |
| `event/store.py` | 278 | `EventStore` protocol, atomic PyArrow `ParquetEventStore` (PID plus UUID temp filenames), and `InMemoryEventStore` | `EVENT_PARQUET_SCHEMA`, `EventStore`, `ParquetEventStore`, `InMemoryEventStore` |
| `event/reader.py` | 295 | Read-only analytical helper over any `EventStore` | `EventReader` (`load_events`, `load_universe`, `funnel_summary`) |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        RUN["runner.py / main.py"]
        ENG["actor/base.py | strategy/base.py\nwatchlist/manager.py | candidate/manager.py\norder/{order,composer,validator}.py\nposition/evaluator.py"]
        GUI["gui/event_loader.py"]
        TST["tests/backtesting/test_event_*.py\ntests/gui/test_events_gui.py\ntest_session_alignment.py\ntest_trading_engine_fixes.py"]
    end

    subgraph Evt["event/"]
        MGR["manager.py"]
        RDR["reader.py"]
        STO["store.py"]
        SCH["schemas.py"]
    end

    subgraph Ext["External Libraries"]
        PA["pyarrow / pandas / pydantic"]
    end

    RUN --> MGR
    RUN --> STO
    RUN --> SCH
    ENG --> MGR
    ENG --> SCH
    GUI --> RDR
    GUI --> STO
    GUI --> SCH
    TST --> MGR
    TST --> RDR
    TST --> STO
    TST --> SCH

    MGR --> SCH
    MGR --> STO
    RDR --> SCH
    RDR --> STO
    STO --> SCH
    MGR --> PA
    RDR --> PA
    STO --> PA
    SCH --> PA
```

---

## Per-File Documentation & Connections

### 1. `event/schemas.py` (429 lines)
**Purpose:** Pure schema leaf defining every lifecycle, funnel, order, position, and account event payload (`BaseEventPayload` subclasses with `frozen=True, extra="forbid"`), `EventEnvelope`, `EventRecordLevel` filtering (`should_record_event()`), and JSON normalization helpers.
- **Imports From This Repo:** None (leaf module).
- **External Libraries:** `datetime`, `enum`, `json`, `decimal.Decimal`, `pathlib.Path`, `typing`, `uuid.UUID`, `pandas`, `pydantic`.
- **Used By (Callers):** `event/{manager,reader,store}.py`, `candidate/manager.py`, `watchlist/manager.py`, `order/{composer,order,validator}.py`, `position/evaluator.py`, `strategy/base.py`, `runner.py`, `main.py`, `gui/event_loader.py`, `tests/backtesting/{test_event_manager,test_event_reader,test_event_schemas,test_session_alignment}.py`, `tests/gui/test_events_gui.py`.

### 2. `event/manager.py` (148 lines)
**Purpose:** Buffers emitted `EventEnvelope` objects in a `deque`, assigns monotonic `seq`, filters by `EventRecordLevel`, writes reference DataFrames (`save_reference()`), and flushes to `EventStore` on buffer threshold or daily reset.
- **Imports From This Repo:** `event.schemas.*`, `event.store.EventStore`.
- **External Libraries:** `datetime`, `collections.{defaultdict, deque}`, `pandas`.
- **Used By (Callers):** `actor/base.py`, `strategy/base.py`, `watchlist/manager.py`, `candidate/manager.py`, `order/{composer,order,validator}.py`, `position/evaluator.py`, `runner.py`, `tests/backtesting/{test_event_manager,test_event_reader,test_trading_engine_fixes}.py`.

### 3. `event/store.py` (278 lines)
**Purpose:** Defines `EventStore` protocol, `ParquetEventStore` (atomic snappy Parquet chunk writes via `.tmp` + `os.replace`), and `InMemoryEventStore` (for fast unit tests).
- **Imports From This Repo:** `event.schemas.{EventEnvelope, EventType}`.
- **External Libraries:** `datetime`, `enum`, `os`, `collections.defaultdict`, `collections.abc.Sequence`, `decimal.Decimal`, `pathlib.Path`, `typing.{Any, Protocol, runtime_checkable}`, `uuid.UUID`, `pandas`, `pyarrow`, `pyarrow.parquet`.
- **Used By (Callers):** `event/{manager,reader}.py`, `gui/event_loader.py`, `main.py`, `runner.py`, `tests/backtesting/{test_event_manager,test_event_reader,test_event_schemas,test_trading_engine_fixes}.py`, `tests/gui/test_events_gui.py`.

### 4. `event/reader.py` (295 lines)
**Purpose:** Read-only analytical helper querying any `EventStore` for filtered event lists, universe reference tables, and per-day funnel summaries.
- **Imports From This Repo:** `event.schemas.*`, `event.store.EventStore`.
- **External Libraries:** `datetime`, `collections.defaultdict`, `collections.abc.Sequence`, `typing.Any`, `pandas`.
- **Used By (Callers):** `gui/event_loader.py` (line 18), `tests/backtesting/test_event_reader.py` (line 8).

---

## Related Documentation
- Subsystem overview: [event_system.md](../event_system.md)
- Primary UI consumer: [gui.md](gui.md)
