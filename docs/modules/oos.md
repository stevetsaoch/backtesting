# Module: `oos/`

## Purpose

The `oos/` module implements post-in-sample (IS) **Out-of-Sample (OOS) preset selection, validation, and orchestration**. After all IS missions in a run finish, it stitches per-preset equity and trade metrics from Parquet events, applies hard quality gates, ranks presets using a pluggable selector (default: **Plateau-Adjusted Risk Score** with sweep-neighborhood stability and **Deflated Sharpe Ratio**), materializes Top-K OOS missions per walk-forward `cycle`, executes OOS with fresh preset starting balances, computes **Walk-Forward Efficiency (WFE)**, and persists results to both PostgreSQL (`backtesting.preset_evaluations`, `backtesting.oos_selections`) and disk (`oos_summary.json`, `preset_evaluations.parquet`).

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `oos/__init__.py` | 23 | Lightweight re-export of `oos.schemas` value objects (avoids circular imports) | `OOSSelectionConfig`, `PresetMetrics`, `PresetEvaluation`, `OOSCycleReport`, `OOSRunSummary`, `OOSStatus` |
| `oos/schemas.py` | 114 | Immutable Pydantic V2 schemas for selection config, metrics, evaluations, and cycle/run summaries | `OOSSelectorName`, `OOSCycleStatus`, `OOSStatus`, `OOSSelectionConfig`, `PresetMetrics`, `PresetEvaluation`, `OOSCycleReport`, `OOSRunSummary` |
| `oos/metrics.py` | 323 | Multi-mission equity and trade metrics aggregator (with overflow guard and terminal equity reconciliation), Deflated Sharpe Ratio (DSR), and Walk-Forward Efficiency (WFE) | `compute_preset_metrics()`, `attach_deflated_sharpe_ratios()`, `compute_wfe()` |
| `oos/selector.py` | 378 | Sweep-grid coordinate inference, hard quality gates, and pluggable `PresetSelector` implementations | `infer_sweep_coordinates()`, `evaluate_quality_gates()`, `PresetSelector`, `PlateauRiskSelector`, `CompositeSelector`, `SharpeSelector`, `SELECTOR_REGISTRY` |
| `oos/orchestrator.py` | 356 | End-to-end per-cycle IS evaluation, OOS mission materialization, OOS execution, incremental cycle evaluation persistence, WFE reporting, and dual persistence | `OOSRunnerProtocol`, `OOSOrchestrator` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        MAIN["main.py"]
        PRE_S["preset/schemas.py"]
        MIS_S["mission/{schemas,store,manager}.py"]
        TST["tests/backtesting/\ntest_oos_selection_and_execution.py"]
    end

    subgraph OOS["oos/"]
        SCH["schemas.py"]
        MET["metrics.py"]
        SEL["selector.py"]
        ORC["orchestrator.py"]
    end

    subgraph Repo["Imports From This Repo"]
        EVT["event/{schemas,store}.py"]
        MIS["mission/{manager,schemas}.py"]
        PRE["preset/schemas.py"]
    end

    subgraph Ext["External Libraries"]
        STD["math / statistics.NormalDist / pydantic / pandas / loguru"]
    end

    MAIN --> ORC
    MAIN --> SCH
    PRE_S --> SCH
    MIS_S --> SCH
    TST --> OOS

    ORC --> MET
    ORC --> SEL
    ORC --> SCH
    ORC --> MIS
    ORC --> EVT
    MET --> SCH
    MET --> MIS
    MET --> EVT
    SEL --> SCH
    SEL --> PRE
    OOS --> STD
```

---

## Selection Pipeline & Best-Practice Design

1. **Hard Quality Gates (`evaluate_quality_gates`):** Filters out presets failing `min_trades`, `max_drawdown`, `min_profit_factor`, `min_win_rate`, or `require_positive_return`. If no preset passes, the cycle records `status="no_qualifying_preset"` and skips OOS unless `allow_fallback=True`.
2. **Deflated Sharpe Ratio (`attach_deflated_sharpe_ratios`):** Applies Bailey & López de Prado (2014) multiple-testing correction across all $N$ sweep presets in a cycle, adjusting for cross-trial Sharpe variance, trading-day sample size, return skewness, and kurtosis.
3. **Plateau-Adjusted Risk Score (`PlateauRiskSelector`, default):**
   - Computes `base_score = 0.50 * sharpe + 0.30 * clamp(calmar, -5, 5) + 0.20 * dsr`.
   - Infers each preset's integer coordinates on the parameter sweep grid via `infer_sweep_coordinates()`, finds immediate Chebyshev-1 neighbors, and blends `final_score = (1 - plateau_weight) * base_score + plateau_weight * median(neighbor_base_scores)`.
   - Alternative built-in selectors: `composite` (multi-objective Sharpe/Calmar/Profit Factor) and `sharpe` (pure Sharpe).
4. **OOS Execution & WFE (`OOSOrchestrator`):**
   - Materializes Top-K OOS missions per cycle (`c|<cycle>|oos|r|<rank>|prest|<preset_index>`) with a **fresh starting balance** from the preset.
   - After OOS completes, computes OOS `PresetMetrics` and **Walk-Forward Efficiency** (`wfe_return_ratio = oos_cagr / is_cagr`, `wfe_sharpe_ratio = oos_sharpe / is_sharpe`).

---

## Related Documentation
- End-to-end CLI & run lifecycle: [backtesting_entrypoint.md](../backtesting_entrypoint.md)
- Mission persistence & SQL schema: [mission.md](mission.md), [architecture.md](../architecture.md)
