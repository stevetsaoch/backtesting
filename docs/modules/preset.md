# Module: `preset/`

## Purpose

The `preset/` module loads Python preset files from disk, defines the top-level `PresetInbound` / `PresetOutbound` schemas combining every subsystem's preset config, and expands `SweepConfig` parameter axes into a Cartesian product of concrete preset configurations.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `preset/registry.py` | 132 | Discovers & loads preset `.py` files into `RegisteredPreset` entries | `RegisteredPreset`, `_imported_names()`, `PresetRegistry` |
| `preset/repository.py` | 122 | Expands `SweepConfig` axes into concrete presets + legacy Parquet preset repository | `_find_sweeps()`, `_get_at()`, `expand_preset()`, `PresetRepository` |
| `preset/schemas.py` | 47 | Top-level composite Pydantic V2 preset models | `PresetInbound`, `PresetOutbound` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        MAIN["main.py"]
        MIS_M["mission/manager.py"]
        MIS_S["mission/schemas.py"]
        MIS_ST["mission/store.py"]
        TST["tests/backtesting/\ntest_entry_point_and_runner.py\ntest_mission_refactor.py"]
    end

    subgraph Pre["preset/"]
        REG["registry.py"]
        REPO["repository.py"]
        SCH["schemas.py"]
    end

    subgraph Repo["Imports From This Repo"]
        IND["indicator/schemas.py"]
        TS["trading_signal/schemas.py"]
        CAN["candidate/schemas.py"]
        TR["trading_rule/schemas.py"]
        RSCH["schemas.py"]
        MIX["mixin/mixin.py"]
    end

    subgraph Ext["External Libraries"]
        PYD["pydantic / pandas / stdlib"]
    end

    MAIN --> REG
    MIS_M --> REPO
    MIS_M --> SCH
    MIS_S --> SCH
    MIS_ST --> SCH
    TST --> REG
    TST --> REPO
    TST --> SCH

    REG --> SCH
    REPO --> SCH
    REPO --> RSCH
    REPO --> MIX
    SCH --> IND
    SCH --> TS
    SCH --> CAN
    SCH --> TR
    SCH --> RSCH
    REPO --> PYD
    SCH --> PYD
```

---

## Per-File Documentation & Connections

### 1. `preset/registry.py` (132 lines)
**Purpose:** Scans a presets directory via AST/importlib inspection (`_imported_names()`) and loads `PresetOutbound` objects into `PresetRegistry`.
- **Imports From This Repo:** `preset.schemas.PresetOutbound`.
- **External Libraries:** `ast`, `importlib.util`, `sys`, `collections.abc.Iterator`, `dataclasses.dataclass`, `pathlib.Path`, `types.ModuleType`.
- **Used By (Callers):** `main.py` (line 134), `tests/backtesting/test_entry_point_and_runner.py` (line 19).

### 2. `preset/repository.py` (122 lines)
**Purpose:** `expand_preset()` recursively discovers `SweepConfig` fields (`_find_sweeps()`) and generates their Cartesian product (`itertools.product`); `PresetRepository` persists/loads legacy Parquet preset tables.
- **Imports From This Repo:** `mixin.mixin.FileNameMixin`, `preset.schemas.PresetOutbound`, `schemas.SweepConfig`.
- **External Libraries:** `itertools.product`, `pathlib.Path`, `typing.Any`, `pandas`, `pydantic.BaseModel`.
- **Used By (Callers):** `mission/manager.py` (line 23), `tests/backtesting/test_entry_point_and_runner.py` (line 20).

### 3. `preset/schemas.py` (47 lines)
**Purpose:** Composite `PresetInbound` (post-expansion, concrete values) and `PresetOutbound` (pre-expansion, allows `SweepConfig` axes) models aggregating every subsystem's preset schema.
- **Imports From This Repo:** `indicator.schemas`, `trading_signal.schemas`, `candidate.schemas`, `trading_rule.schemas`, `schemas`.
- **External Libraries:** `pydantic.BaseModel`.
- **Used By (Callers):** `preset/{registry,repository}.py`, `mission/{manager,schemas,store}.py`, `tests/backtesting/test_mission_refactor.py` (line 37).

---

## Related Documentation
- End-to-end CLI flow: [backtesting_entrypoint.md](../backtesting_entrypoint.md)
- Consuming orchestrator: [mission.md](mission.md)
