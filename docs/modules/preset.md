# Module: `preset/`

## Purpose

The `preset/` module loads declarative `.toml` preset files on demand (merging environment defaults from `env/config.toml`), defines the unified top-level `Preset` schema combining every subsystem's preset config, and expands `SweepConfig` parameter axes into a Cartesian product of concrete preset copies.

See [docs/examples/consolidation_and_breakout_example.toml](../examples/consolidation_and_breakout_example.toml) for a complete declarative preset example.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `preset/loader.py` | 87 | Resolves and lazily loads `.toml` presets via `tomllib`, applying `VenueEnvConfig` & `NautilusConfig` defaults | `list_preset_names()`, `resolve_preset_path()`, `_apply_env_defaults()`, `load_preset()` |
| `preset/expander.py` | 105 | Recursively discovers `SweepConfig` axes and expands them into concrete `Preset` copies | `FieldPath`, `SweepEntry`, `_find_sweeps()`, `_get_at()`, `expand_preset()` |
| `preset/schemas.py` | 29 | Unified top-level composite Pydantic V2 `Preset` model (including optional `oos_selection: OOSSelectionConfig`) | `Preset` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        MAIN["main.py"]
        MIS_M["mission/manager.py"]
        MIS_S["mission/schemas.py"]
        MIS_ST["mission/store.py"]
        TST["tests/backtesting/\ntest_preset_loader_and_expander.py\ntest_entry_point_and_runner.py\ntest_mission_refactor.py"]
    end

    subgraph Pre["preset/"]
        LDR["loader.py"]
        EXP["expander.py"]
        SCH["schemas.py"]
    end

    subgraph Repo["Imports From This Repo"]
        IND["indicator/schemas.py"]
        TS["trading_signal/schemas.py"]
        CAN["candidate/schemas.py"]
        TR["trading_rule/schemas.py"]
        RSCH["schemas.py"]
    end

    subgraph Ext["External Libraries"]
        PYD["pydantic / tomllib / stdlib"]
    end

    MAIN --> LDR
    MIS_M --> EXP
    MIS_M --> SCH
    MIS_S --> SCH
    MIS_ST --> SCH
    TST --> LDR
    TST --> EXP
    TST --> SCH

    LDR --> SCH
    LDR --> RSCH
    EXP --> SCH
    EXP --> RSCH
    SCH --> IND
    SCH --> TS
    SCH --> CAN
    SCH --> TR
    SCH --> RSCH
    LDR --> PYD
    EXP --> PYD
    SCH --> PYD
```

---

## Per-File Documentation & Connections

### 1. `preset/loader.py` (87 lines)
**Purpose:** Lazily resolves a preset name (in `preset/presets/<name>.toml`, skipping `_*.toml`) or explicit `.toml` file path, parses it with `tomllib`, merges omitted `venue_preset`, `catalog_preset.catalog_path`, and `trading_rule_preset.{venue,currency,balance}` defaults from `env/config.toml`, and validates into `Preset`.
- **Imports From This Repo:** `preset.schemas.Preset`, `schemas.{NautilusConfig, VenueEnvConfig}`.
- **External Libraries:** `tomllib`, `pathlib.Path`, `typing.Any`.
- **Used By (Callers):** `main.py`, `tests/backtesting/{test_preset_loader_and_expander,test_entry_point_and_runner}.py`.

### 2. `preset/expander.py` (105 lines)
**Purpose:** `expand_preset()` recursively discovers `SweepConfig` fields (`_find_sweeps()`, supporting both single `SweepConfig` and `list[SweepConfig]`), validates target fields and non-empty values, generates their Cartesian product (`itertools.product`), and clears `sweep = None` on each concrete `Preset` copy.
- **Imports From This Repo:** `preset.schemas.Preset`, `schemas.SweepConfig`.
- **External Libraries:** `itertools.product`, `typing.Any`, `pydantic.BaseModel`.
- **Used By (Callers):** `mission/manager.py`, `tests/backtesting/{test_preset_loader_and_expander,test_entry_point_and_runner}.py`.

### 3. `preset/schemas.py` (29 lines)
**Purpose:** Unified composite `Preset` model aggregating every subsystem's preset schema (indicators, trading signals, candidate ranking, trading rules, catalog, managers, venue, backtesting, and optional `oos_selection: OOSSelectionConfig`).
- **Imports From This Repo:** `indicator.schemas`, `oos.schemas.OOSSelectionConfig`, `trading_signal.schemas`, `candidate.schemas`, `trading_rule.schemas`, `schemas`.
- **External Libraries:** `pydantic.{BaseModel, Field}`.
- **Used By (Callers):** `preset/{loader,expander}.py`, `mission/{manager,schemas,store}.py`, `oos/selector.py`, `tests/backtesting/{test_preset_loader_and_expander,test_mission_refactor,test_oos_selection_and_execution}.py`.

---

## Related Documentation
- End-to-end CLI flow: [backtesting_entrypoint.md](../backtesting_entrypoint.md)
- Consuming orchestrator: [mission.md](mission.md)
