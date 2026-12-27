from __future__ import annotations

from pathlib import Path
from typing import Any

import toml

from schemas import (
    AlpacaConfig,
    DataAuditConfig,
    IBConnectionPoolInfo,
    MarketDataConfig,
    NautilusConfig,
    PostgresConfig,
    ProjectConfig,
    SymbolInfo,
    VenueEnvConfig,
)

PROJECT_ROOT = Path(__file__).resolve().parent
ENV_PATH = PROJECT_ROOT / "env" / "config.toml"


def _load_raw_config(path: Path = ENV_PATH) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return toml.load(f)


config: dict[str, Any] = _load_raw_config()

PROJECT_CONFIG = ProjectConfig.model_validate(config["project"])
POSTGRES_CONFIG = PostgresConfig.model_validate(config["database"]["postgres"])

IB_CONFIG: IBConnectionPoolInfo | None = None
_ib_section: dict[str, Any] | None = config.get("IB")
if _ib_section is not None and PROJECT_CONFIG.flag == "paper":
    if PROJECT_CONFIG.proxy == "gateway" and "paper_gateway_port" in _ib_section:
        IB_CONFIG = IBConnectionPoolInfo(
            host=_ib_section["host"],
            port=_ib_section["paper_gateway_port"],
            size=_ib_section["size"],
        )
    elif PROJECT_CONFIG.proxy == "tws" and "paper_tws_port" in _ib_section:
        IB_CONFIG = IBConnectionPoolInfo(
            host=_ib_section["host"],
            port=_ib_section["paper_tws_port"],
            size=_ib_section["size"],
        )

SYMBOL_CONFIG = SymbolInfo.model_validate(config["symbol"])
NAUTILUS_CONFIG = NautilusConfig.model_validate(config["nautilus"])
VENUE_ENV_CONFIG = VenueEnvConfig.model_validate(config["venue"])
ALPACA_CONFIG = AlpacaConfig.model_validate(config["alpaca"])
MARKET_DATA_CONFIG = MarketDataConfig.model_validate(config["market-data"])
DATA_AUDIT_CONFIG = DataAuditConfig.model_validate(
    config.get("market-data", {}).get("audit", {})
)
