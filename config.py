from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import toml

from schemas import (
    AlpacaConfig,
    DataAuditConfig,
    IBConnectionPoolInfo,
    MarketDataConfig,
    NautilusConfig,
    PostgresConfig,
    ProjectConfig,
    SummaryConfig,
    SymbolInfo,
    VenueEnvConfig,
)

PROJECT_ROOT = Path(__file__).resolve().parent
ENV_PATH = PROJECT_ROOT / "env" / "config.toml"

if TYPE_CHECKING:
    config: dict[str, Any]
    PROJECT_CONFIG: ProjectConfig
    POSTGRES_CONFIG: PostgresConfig
    IB_CONFIG: IBConnectionPoolInfo | None
    SYMBOL_CONFIG: SymbolInfo
    NAUTILUS_CONFIG: NautilusConfig
    VENUE_ENV_CONFIG: VenueEnvConfig
    ALPACA_CONFIG: AlpacaConfig
    MARKET_DATA_CONFIG: MarketDataConfig
    DATA_AUDIT_CONFIG: DataAuditConfig
    SUMMARY_CONFIG: SummaryConfig


def _load_raw_config(path: Path | None = None) -> dict[str, Any]:
    target = ENV_PATH if path is None else path
    with target.open("r", encoding="utf-8") as f:
        return toml.load(f)


def _build_ib_config(
    raw: dict[str, Any],
    project_cfg: ProjectConfig,
) -> IBConnectionPoolInfo | None:
    ib_section: dict[str, Any] | None = raw.get("IB")
    if ib_section is None:
        return None
    port_key = f"{project_cfg.flag}_{project_cfg.proxy}_port"
    if port_key not in ib_section:
        return None
    return IBConnectionPoolInfo(
        host=ib_section["host"],
        port=ib_section[port_key],
        size=ib_section["size"],
    )


@lru_cache(maxsize=1)
def _load_all_configs(path: Path) -> dict[str, Any]:
    raw = _load_raw_config(path)
    project_cfg = ProjectConfig.model_validate(raw["project"])
    return {
        "config": raw,
        "PROJECT_CONFIG": project_cfg,
        "POSTGRES_CONFIG": PostgresConfig.model_validate(raw["database"]["postgres"]),
        "IB_CONFIG": _build_ib_config(raw, project_cfg),
        "SYMBOL_CONFIG": SymbolInfo.model_validate(raw["symbol"]),
        "NAUTILUS_CONFIG": NautilusConfig.model_validate(raw["nautilus"]),
        "VENUE_ENV_CONFIG": VenueEnvConfig.model_validate(raw["venue"]),
        "ALPACA_CONFIG": AlpacaConfig.model_validate(raw["alpaca"]),
        "MARKET_DATA_CONFIG": MarketDataConfig.model_validate(raw["market-data"]),
        "DATA_AUDIT_CONFIG": DataAuditConfig.model_validate(
            raw.get("market-data", {}).get("audit", {})
        ),
        "SUMMARY_CONFIG": SummaryConfig.model_validate(
            raw.get("market-data", {}).get("summary", {})
        ),
    }


def clear_config_cache() -> None:
    """Clear cached configuration values loaded from ``ENV_PATH``."""
    _load_all_configs.cache_clear()


_LAZY_EXPORTS: frozenset[str] = frozenset(
    {
        "config",
        "PROJECT_CONFIG",
        "POSTGRES_CONFIG",
        "IB_CONFIG",
        "SYMBOL_CONFIG",
        "NAUTILUS_CONFIG",
        "VENUE_ENV_CONFIG",
        "ALPACA_CONFIG",
        "MARKET_DATA_CONFIG",
        "DATA_AUDIT_CONFIG",
        "SUMMARY_CONFIG",
    }
)


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        return _load_all_configs(ENV_PATH)[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | _LAZY_EXPORTS)
