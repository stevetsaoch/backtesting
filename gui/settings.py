"""Defensive settings loader for the GUI (does not require ./env/config.toml)."""

from pathlib import Path
from typing import Literal

import toml
from pydantic import BaseModel

DEFAULT_CATALOG_PATH = Path("/Volumes/backtesting_main/catalog")
DEFAULT_ENV_PATH = Path("./env/config.toml")


class GuiSettings(BaseModel):
    catalog_path: Path = DEFAULT_CATALOG_PATH
    host: str = "127.0.0.1"
    port: int = 8080
    default_session: Literal["rth", "eth"] = "rth"
    timezone: str = "America/New_York"
    env_path: Path | None = None


def load_settings(
    catalog_override: str | Path | None = None,
    env_path: Path = DEFAULT_ENV_PATH,
) -> GuiSettings:
    """Load GUI settings defensively from env TOML, falling back to defaults."""
    catalog_path = DEFAULT_CATALOG_PATH
    loaded_env: Path | None = None

    if env_path is not None:
        env_p = Path(env_path)
        if env_p.is_file():
            try:
                raw = toml.load(env_p)
                loaded_env = env_p
                nautilus_cfg = raw.get("nautilus", {}) if isinstance(raw, dict) else {}
                cfg_catalog = nautilus_cfg.get("catalog_path")
                if cfg_catalog:
                    catalog_path = Path(str(cfg_catalog))
            except (OSError, toml.TomlDecodeError):
                pass

    if catalog_override is not None and str(catalog_override).strip():
        catalog_path = Path(str(catalog_override).strip())

    return GuiSettings(
        catalog_path=catalog_path,
        env_path=loaded_env,
    )
