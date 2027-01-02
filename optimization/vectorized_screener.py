"""Stage 1 vectorized trial screener with shared indicator batch caching."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

import indicator.builtins  # noqa: F401 - register built-in plugins
from indicator.contract import IndicatorPlugin
from indicator.plugins.registry import get_indicator_plugin
from optimization.search_space import bind_trial_preset
from preset.schemas import PresetSpec
from watchlist.engine import WatchlistEngine


class TrialScreenResult(BaseModel):
    """Ranked output row from ``VectorizedTrialScreener.screen``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trial_index: int = Field(ge=0)
    params: dict[str, object] = Field(default_factory=dict)
    objective_score: float
    metrics: dict[str, float] = Field(default_factory=dict)
    rank: int = Field(ge=1)


def _canonical_params_key(params: Mapping[str, object]) -> str:
    return json.dumps(dict(params), sort_keys=True, default=str)


def _compute_proxy_metrics(returns: np.ndarray) -> dict[str, float]:
    n = int(returns.size)
    if n == 0:
        return {
            "mean_return": 0.0,
            "sharpe": 0.0,
            "dsr": 0.0,
            "calmar": 0.0,
            "plateau_risk": 0.0,
            "composite": 0.0,
            "trade_count": 0.0,
        }
    mean_ret = float(returns.mean())
    std_ret = float(returns.std(ddof=0))
    sharpe = (mean_ret / std_ret) * math.sqrt(n) if std_ret > 0.0 else 0.0
    equity = np.cumprod(1.0 + returns)
    peak = np.maximum.accumulate(equity)
    drawdowns = (peak - equity) / np.where(peak > 0.0, peak, 1.0)
    max_dd = float(drawdowns.max()) if drawdowns.size else 0.0
    calmar = mean_ret / max_dd if max_dd > 0.0 else sharpe
    composite = 0.5 * sharpe + 0.5 * calmar
    return {
        "mean_return": mean_ret,
        "sharpe": sharpe,
        "dsr": sharpe,
        "calmar": calmar,
        "plateau_risk": sharpe,
        "composite": composite,
        "trade_count": float(n),
    }


class VectorizedTrialScreener:
    """Fast Stage 1 screener caching shared ``IndicatorPlugin.compute_batch`` outputs."""

    def __init__(
        self,
        base_preset: PresetSpec,
        panel_df: pd.DataFrame,
        *,
        market_tz: ZoneInfo | None = None,
        indicator_lookup: Callable[[str], IndicatorPlugin[Any]] | None = None,
    ) -> None:
        for req_col in ("timestamp", "instrument_id", "close"):
            if req_col not in panel_df.columns:
                raise ValueError(f"panel_df missing required column {req_col!r}.")
        self._base_preset = base_preset
        self._panel_df = panel_df.sort_values(["instrument_id", "timestamp"]).copy()
        self._market_tz = market_tz or ZoneInfo(base_preset.market_timezone)
        self._ind_lookup = indicator_lookup or get_indicator_plugin
        self._indicator_cache: dict[tuple[str, str], pd.DataFrame] = {}
        self._cache_hits = 0
        self._cache_misses = 0

        # Precompute 1-bar forward close returns per instrument once.
        fwd = self._panel_df.groupby("instrument_id")["close"].pct_change().shift(-1)
        self._panel_df["_fwd_ret"] = fwd.fillna(0.0).to_numpy(dtype=float)

    @property
    def cache_hits(self) -> int:
        return self._cache_hits

    @property
    def cache_misses(self) -> int:
        return self._cache_misses

    def _get_indicator_batch(
        self, plugin_name: str, params: Mapping[str, object]
    ) -> pd.DataFrame:
        key = (plugin_name, _canonical_params_key(params))
        cached = self._indicator_cache.get(key)
        if cached is not None:
            self._cache_hits += 1
            return cached

        self._cache_misses += 1
        plugin = self._ind_lookup(plugin_name)
        compute_batch = getattr(plugin, "compute_batch", None)
        if not callable(compute_batch):
            empty = pd.DataFrame(index=self._panel_df.index)
            self._indicator_cache[key] = empty
            return empty

        validated_params = plugin.params_model.model_validate(dict(params))
        parts: list[pd.DataFrame] = []
        for _, grp in self._panel_df.groupby("instrument_id", sort=False):
            out = compute_batch(grp, None, validated_params, self._market_tz)
            if isinstance(out, pd.DataFrame):
                parts.append(out)
        combined = (
            pd.concat(parts).reindex(self._panel_df.index)
            if parts
            else pd.DataFrame(index=self._panel_df.index)
        )
        self._indicator_cache[key] = combined
        return combined

    def _build_watchlist_panel(self, preset: PresetSpec) -> pd.DataFrame:
        cols: dict[str, object] = {
            "timestamp": self._panel_df["timestamp"],
            "instrument_id": self._panel_df["instrument_id"],
        }
        for binding in preset.indicators:
            batch_df = self._get_indicator_batch(binding.plugin_name, binding.params)
            for cname in batch_df.columns:
                cols[f"{binding.id}.{cname}"] = batch_df[cname]
        return pd.DataFrame(cols, index=self._panel_df.index)

    def screen(
        self,
        trial_params_list: Sequence[Mapping[str, object]],
        *,
        top_m: int | None = None,
        objective_metric: str | None = None,
    ) -> tuple[TrialScreenResult, ...]:
        """Evaluate all candidate parameter vectors and return ranked top-M."""
        metric_name = objective_metric or self._base_preset.optimization.objective_metric
        limit = top_m if top_m is not None else len(trial_params_list)
        if not trial_params_list or limit <= 0:
            return ()

        raw_results: list[tuple[int, dict[str, object], float, dict[str, float]]] = []
        for idx, params in enumerate(trial_params_list):
            trial_preset = bind_trial_preset(self._base_preset, params)
            wl_panel = self._build_watchlist_panel(trial_preset)
            wl_rules_ready = all(
                rule.column in wl_panel.columns for rule in trial_preset.watchlist.rules
            )
            if wl_rules_ready:
                mask = WatchlistEngine(
                    trial_preset.watchlist, market_tz=self._market_tz
                ).evaluate_batch(wl_panel)
                active_returns = (
                    self._panel_df.loc[mask, "_fwd_ret"].to_numpy(dtype=float)
                )
            else:
                active_returns = self._panel_df["_fwd_ret"].to_numpy(dtype=float)
            metrics = _compute_proxy_metrics(active_returns)
            score = float(metrics.get(metric_name, metrics["sharpe"]))
            raw_results.append((idx, dict(params), score, metrics))

        raw_results.sort(key=lambda item: (-item[2], item[0]))
        promoted = raw_results[:limit]
        return tuple(
            TrialScreenResult(
                trial_index=idx,
                params=params,
                objective_score=score,
                metrics=metrics,
                rank=rank_idx + 1,
            )
            for rank_idx, (idx, params, score, metrics) in enumerate(promoted)
        )


__all__ = [
    "TrialScreenResult",
    "VectorizedTrialScreener",
]
