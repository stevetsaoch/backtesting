import toml
from schemas import (
    ProjectConfig,
    PostgresConfig,
    IBConnectionPoolInfo,
    SymbolInfo,
    NautilusConfig,
    VenueEnvConfig,
    AlpacaConfig,
    MarketDataConfig,
    DataAuditConfig,
)

ENV_PATH = "./env/config.toml"

with open(ENV_PATH, "r") as f:
    config = toml.load(f)


PROJECT_CONFIG = ProjectConfig(**config["project"])
POSTGRES_CONFIG = PostgresConfig(**config["database"]["postgres"])

IB_CONFIG: IBConnectionPoolInfo | None = None
_ib_section = config.get("IB")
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

SYMBOL_CONFIG = SymbolInfo(**config["symbol"])
NAUTILUS_CONFIG = NautilusConfig(**config["nautilus"])
VENUE_ENV_CONFIG = VenueEnvConfig(**config["venue"])
ALPACA_CONFIG = AlpacaConfig(**config["alpaca"])
MARKET_DATA_CONFIG = MarketDataConfig(**config["market-data"])
DATA_AUDIT_CONFIG = DataAuditConfig(**config.get("market-data", {}).get("audit", {}))
