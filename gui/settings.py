"""Defensive settings loader for the GUI (does not require ./env/config.toml)."""

from pathlib import Path
from typing import Literal

import toml
from pydantic import BaseModel

DEFAULT_CATALOG_PATH = Path("/Volumes/backtesting_main/catalog")
DEFAULT_SUMMARY_DIR = Path("/Volumes/backtesting_main/summary")
DEFAULT_ENV_PATH = Path("./env/config.toml")


class GuiSettings(BaseModel):
    catalog_path: Path = DEFAULT_CATALOG_PATH
    events_dir: Path | None = None
    summary_dir: Path = DEFAULT_SUMMARY_DIR
    host: str = "127.0.0.1"
    port: int = 8080
    default_session: Literal["rth", "eth"] = "rth"
    timezone: str = "America/New_York"
    env_path: Path | None = None


def load_settings(
    catalog_override: str | Path | None = None,
    events_dir_override: str | Path | None = None,
    summary_dir_override: str | Path | None = None,
    env_path: Path = DEFAULT_ENV_PATH,
) -> GuiSettings:
    """Load GUI settings defensively from env TOML, falling back to defaults."""
    catalog_path = DEFAULT_CATALOG_PATH
    events_dir: Path | None = None
    summary_dir = DEFAULT_SUMMARY_DIR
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
                cfg_record_path = nautilus_cfg.get("record_path")
                if cfg_record_path and str(cfg_record_path).strip():
                    events_dir = Path(str(cfg_record_path).strip())

                market_data_cfg = (
                    raw.get("market-data") or raw.get("market_data") or {}
                    if isinstance(raw, dict)
                    else {}
                )
                if isinstance(market_data_cfg, dict):
                    cfg_summary_dir = market_data_cfg.get("summary_directory")
                    cfg_root_dir = market_data_cfg.get("root_directory")
                    if cfg_summary_dir and str(cfg_summary_dir).strip():
                        summary_dir = Path(str(cfg_summary_dir).strip())
                    elif cfg_root_dir and str(cfg_root_dir).strip():
                        summary_dir = Path(str(cfg_root_dir).strip()).parent / "summary"
            except (OSError, toml.TomlDecodeError):
                pass

    if catalog_override is not None and str(catalog_override).strip():
        catalog_path = Path(str(catalog_override).strip())

    if events_dir_override is not None and str(events_dir_override).strip():
        events_dir = Path(str(events_dir_override).strip())

    if summary_dir_override is not None and str(summary_dir_override).strip():
        summary_dir = Path(str(summary_dir_override).strip())

    return GuiSettings(
        catalog_path=catalog_path,
        events_dir=events_dir,
        summary_dir=summary_dir,
        env_path=loaded_env,
    )
