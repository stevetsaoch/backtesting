# Module: `mixin/`

## Purpose

The `mixin/` module holds two tiny shared mixins: `DailyResetMixin` (callback registration pattern for daily state resets) and `FileNameMixin` (shared Parquet filename constants).

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `mixin/mixin.py` | 15 | Reset callback helper & Parquet filename constants | `DailyResetMixin`, `FileNameMixin` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        PRE["preset/repository.py\n(FileNameMixin)"]
    end

    subgraph Mix["mixin/"]
        M["mixin.py"]
    end

    PRE --> M
```

---

## Per-File Documentation & Connections

### 1. `mixin/mixin.py` (15 lines)
- **Imports From This Repo:** None (leaf module).
- **External Libraries:** `typing.Callable`.
- **Used By (Callers):** `preset/repository.py` (line 10) — uses `FileNameMixin` constants (`PRESETS_PARQUET`, `MISSIONS_PARQUET`).

---

## Related Documentation
- Foundation overview: [core_infrastructure.md](../core_infrastructure.md)
