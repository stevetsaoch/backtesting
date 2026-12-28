# Module: `candidate/`

## Purpose

The `candidate/` module takes instruments whose entry signals have triggered, flattens their factor metrics into tabular form, ranks them cross-sectionally (percentile ranking with configurable tie-breaking and aggregation), and emits `ENTRY_SIGNAL_TRIGGERED` and `CANDIDATES_RANKED` events.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `candidate/manager.py` | 169 | Selects triggered instruments, invokes ranking method, emits telemetry | `CandidateManager`, `ORBCandidateManager` |
| `candidate/ranking.py` | 185 | Flattens signal metrics and computes percentile ranks & aggregations | `FieldNameMeta`, `SignalResultFlat`, `RankingMetric`, `CandidateRankingMethod`, `CANDIDATE_RANKING_METHOD`, `PercentileRanking` |
| `candidate/registry.py` | 5 | Maps `"orb_candidate_manager"` and `"percentile"` | `CANDIDATE_MANAGER_REGISTRY`, `RANKING_METHOD_REGISTRY` |
| `candidate/schemas.py` | 65 | Tie-breaking/aggregation enums, ranking configs, unified preset schemas | `TieBreakingMethod`, `AggregationMethod`, `PercentileRankingConfig`, `ZScoreRankingConfig`, `FactorRankingConfigs`, `RankingConfig`, `PercentileRankingPreset`, `ZScoreRankingPreset`, `FactorRankingPreset`, `RankingPreset` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        STR["strategy/base.py"]
        TS_S["trading_signal/schemas.py"]
        MIS["mission/{builder,manager,schemas}.py"]
        PRE["preset/schemas.py"]
        TST["tests/backtesting/\ntest_mission_refactor.py\ntest_trading_engine_fixes.py"]
    end

    subgraph Can["candidate/"]
        REG["registry.py"]
        MGR["manager.py"]
        RNK["ranking.py"]
        SCH["schemas.py"]
    end

    subgraph Repo["Imports From This Repo"]
        PROT["protocols/provider.py (ClockProvider)"]
        TS_M["trading_signal/manager.py"]
        TS_SCH["trading_signal/schemas.py"]
        EVT["event/{manager,schemas}.py"]
        UTIL["util.py (enum_value_factory)"]
    end

    subgraph Ext["External Libraries"]
        PD["pandas"]
        PYD["pydantic"]
        NT["nautilus_trader.model.InstrumentId"]
    end

    STR --> REG
    STR --> RNK
    TS_S --> SCH
    MIS --> SCH
    PRE --> SCH
    TST --> SCH

    REG --> MGR
    REG --> RNK
    MGR --> PROT
    MGR --> TS_M
    MGR --> RNK
    MGR --> EVT
    RNK --> TS_SCH
    SCH --> UTIL
    MGR --> PD
    MGR --> NT
    RNK --> PD
    RNK --> PYD
```

---

## Per-File Documentation & Connections

### 1. `candidate/manager.py` (169 lines)
**Purpose:** Reads triggered `InstrumentSignal` entries from `SignalManager`, flattens metrics into `SignalResultFlat`, ranks via `CandidateRankingMethod`, and emits `ENTRY_SIGNAL_TRIGGERED` / `CANDIDATES_RANKED`.
- **Imports From This Repo:** `protocols.provider.ClockProvider`, `trading_signal.manager.{InstrumentSignal, SIGNAL_MANAGER}`, `candidate.ranking.{CANDIDATE_RANKING_METHOD, SignalResultFlat, RankingMetric}`, `event.manager.EventManager`, `event.schemas.{CandidatesRankedPayload, EntrySignalTriggeredPayload, EventType}`.
- **External Libraries:** `pandas`, `typing.{Generic, Literal}`, `abc`, `nautilus_trader.model.InstrumentId`.
- **Used By (Callers):** `candidate/registry.py` (line 1).

### 2. `candidate/ranking.py` (185 lines)
**Purpose:** Computes cross-sectional percentile ranks per factor, aggregates within each signal, and aggregates across signals into final scores.
- **Imports From This Repo:** `trading_signal.schemas.{SignalMeta, AggregationMethod}`.
- **External Libraries:** `pandas`, `typing.TypeVar`, `collections.defaultdict`, `abc`, `pydantic.{BaseModel, field_serializer, ConfigDict}`, `nautilus_trader.model.InstrumentId`.
- **Used By (Callers):** `candidate/manager.py` (line 9), `candidate/registry.py` (line 2), `strategy/base.py` (line 27).

### 3. `candidate/registry.py` (5 lines)
**Purpose:** Maps `"orb_candidate_manager"` → `ORBCandidateManager` and `"percentile"` → `PercentileRanking`.
- **Imports From This Repo:** `candidate.manager.ORBCandidateManager`, `candidate.ranking.PercentileRanking`.
- **Used By (Callers):** `strategy/base.py` (line 28).

### 4. `candidate/schemas.py` (65 lines)
**Purpose:** Defines ranking enums (`TieBreakingMethod`, `AggregationMethod`), runtime configs, and unified preset schemas (`PercentileRankingPreset`, `ZScoreRankingPreset`, `FactorRankingPreset`, `RankingPreset`).
- **Imports From This Repo:** `util.enum_value_factory` (unwraps enum values when converting dataclasses to dicts).
- **External Libraries:** `enum`, `pydantic.BaseModel`, `dataclasses.{dataclass, asdict}`.
- **Used By (Callers):** `trading_signal/schemas.py` (line 3), `mission/{builder,manager,schemas}.py`, `preset/schemas.py`, `tests/backtesting/{test_mission_refactor,test_trading_engine_fixes}.py`.

---

## Related Documentation
- Subsystem overview: [signals_candidates_rules.md](../signals_candidates_rules.md)
- Upstream signals: [trading_signal.md](trading_signal.md)
