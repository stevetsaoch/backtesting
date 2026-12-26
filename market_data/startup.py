from __future__ import annotations

import argparse
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetClass
from loguru import logger

from config import ALPACA_CONFIG, POSTGRES_CONFIG, PROJECT_CONFIG
from market_data.asset.manager import AssetManager
from market_data.asset.repository import AssetRepository
from market_data.data.auditor import run_data_audit
from market_data.db import (
    DEFAULT_COMPOSE_PATH,
    DatabasePool,
    init_schema,
    write_docker_compose,
)
from market_data.db.compose import DEFAULT_INIT_SQL_REL
from market_data.schemas import AssetSyncResult, DataAuditSummary, SystemStartupResult
from schemas import PostgresConfig, ProjectConfig


class StartupError(RuntimeError):
    """Raised when a required system startup precondition or step fails."""


def _default_is_mount(path: Path) -> bool:
    return path.is_mount()


def verify_volume_mounted(
    target_dir: Path,
    *,
    require_exists: bool = True,
    is_mount_fn: Callable[[Path], bool] | None = None,
) -> Path:
    """Verify that the volume backing ``target_dir`` is mounted.

    On macOS, paths under ``/Volumes/<name>`` must have ``/Volumes/<name>`` mounted;
    otherwise creating subdirectories would silently write to the local root disk.
    """
    check_mount = is_mount_fn or _default_is_mount
    expanded = target_dir.expanduser()

    parts = expanded.parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        volume_root = Path("/") / "Volumes" / parts[2]
        if not check_mount(volume_root):
            raise StartupError(
                f"Volume '{volume_root}' is not mounted (required for '{expanded}'). "
                "Please mount the volume and retry."
            )
        mount_point = volume_root
    else:
        probe = expanded
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        mount_point = probe
        while mount_point != mount_point.parent and not check_mount(mount_point):
            mount_point = mount_point.parent

    if require_exists and not expanded.is_dir():
        raise StartupError(
            f"Required directory '{expanded}' does not exist or is not a directory."
        )

    return mount_point


def ensure_pgdata_dir(
    pgdata_dir: Path,
    *,
    is_mount_fn: Callable[[Path], bool] | None = None,
) -> bool:
    """Ensure ``pgdata_dir`` exists on a mounted volume and is valid for Postgres.

    Returns ``True`` if ``pgdata_dir`` was freshly created (or empty) and will be
    initialized by Postgres on startup, or ``False`` if an existing Postgres cluster
    (``PG_VERSION``) was found.
    """
    expanded = pgdata_dir.expanduser()
    verify_volume_mounted(expanded, require_exists=False, is_mount_fn=is_mount_fn)

    if not expanded.exists():
        expanded.mkdir(parents=True, exist_ok=True)
        logger.info("Created pgdata directory for fresh initialization: {}", expanded)
        return True

    if not expanded.is_dir():
        raise StartupError(
            f"pgdata path '{expanded}' exists but is not a directory."
        )

    if (expanded / "PG_VERSION").is_file():
        logger.info("Found existing Postgres data cluster at {}", expanded)
        return False

    entries = list(expanded.iterdir())
    unexpected = [e.name for e in entries if e.name != ".DS_Store"]
    if unexpected:
        sample = ", ".join(sorted(unexpected)[:5])
        raise StartupError(
            f"pgdata directory '{expanded}' is non-empty but missing PG_VERSION "
            f"(found: {sample}). Refusing to overwrite; inspect or clean it manually."
        )

    ds_store = expanded / ".DS_Store"
    if ds_store.exists():
        ds_store.unlink()
        logger.info("Removed stray .DS_Store from empty pgdata directory: {}", expanded)

    logger.info("pgdata directory is empty and ready for Postgres initdb: {}", expanded)
    return True


def start_database(
    cfg: PostgresConfig,
    *,
    compose_path: Path = DEFAULT_COMPOSE_PATH,
    init_sql_path: str = DEFAULT_INIT_SQL_REL,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Path:
    """Generate docker-compose.yml from config, verify Docker, and start Postgres."""
    written = write_docker_compose(
        cfg,
        output_path=compose_path,
        init_sql_path=init_sql_path,
    )
    logger.info("Generated docker-compose file: {}", written)

    try:
        info = runner(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except FileNotFoundError as exc:
        raise StartupError(
            "Docker CLI ('docker') was not found in PATH."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise StartupError(
            "Timed out waiting for Docker daemon ('docker info'). "
            "Ensure Docker is running and responsive."
        ) from exc

    if info.returncode != 0:
        detail = (info.stderr or info.stdout or "").strip()
        raise StartupError(
            f"Docker daemon is not running or unreachable: {detail}"
        )

    try:
        up = runner(
            ["docker", "compose", "-f", str(written), "up", "-d", "--wait"],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise StartupError(
            "Timed out waiting for Postgres container to become healthy "
            "('docker compose up -d --wait')."
        ) from exc

    if up.returncode != 0:
        detail = (up.stderr or up.stdout or "").strip()
        raise StartupError(f"Failed to start Postgres via docker compose: {detail}")

    logger.info("Postgres container '{}' is up and healthy", cfg.container_name)
    return written


def startup_sync_assets(
    db: DatabasePool | None = None,
    asset_class: AssetClass = AssetClass.US_EQUITY,
) -> AssetSyncResult:
    """Initialize Postgres schema and sync Alpaca assets on system startup."""
    owns_pool = db is None
    pool = db if db is not None else DatabasePool(POSTGRES_CONFIG)
    if owns_pool:
        pool.open()
    try:
        init_schema(pool)
        client = TradingClient(
            api_key=ALPACA_CONFIG.api_key,
            secret_key=ALPACA_CONFIG.secret_key,
            raw_data=True,
        )
        manager = AssetManager(client=client, repository=AssetRepository(pool))
        return manager.sync(asset_class=asset_class)
    finally:
        if owns_pool:
            pool.close()


def system_startup(
    *,
    project_config: ProjectConfig = PROJECT_CONFIG,
    postgres_config: PostgresConfig = POSTGRES_CONFIG,
    compose_path: Path = DEFAULT_COMPOSE_PATH,
    init_sql_path: str = DEFAULT_INIT_SQL_REL,
    sync_assets: bool = True,
    audit_data: bool = False,
    asset_class: AssetClass = AssetClass.US_EQUITY,
    is_mount_fn: Callable[[Path], bool] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    db_factory: Callable[[PostgresConfig], Any] = DatabasePool,
    schema_init_fn: Callable[[Any], None] = init_schema,
    sync_fn: Callable[..., AssetSyncResult] = startup_sync_assets,
    audit_fn: Callable[..., DataAuditSummary] = run_data_audit,
) -> SystemStartupResult:
    """Run all 5 system startup checks and initialization steps in order:

    1. Verify ``data_dir`` volume is mounted and ``data_dir`` exists.
    2. Verify ``pgdata_dir`` is on a mounted volume and check its state.
    3. Initialize ``pgdata_dir`` if it does not exist yet.
    4. Generate ``docker-compose.yml`` in realtime, start Postgres, and init schema.
    5. Download assets from Alpaca and upsert ``market_data.assets``.
    """
    data_dir = Path(project_config.data_dir)
    logger.info("[1/5] Checking data_dir volume mount: {}", data_dir)
    mount_point = verify_volume_mounted(
        data_dir,
        require_exists=True,
        is_mount_fn=is_mount_fn,
    )

    logger.info("[2/5 & 3/5] Checking/initializing pgdata_dir: {}", postgres_config.pgdata_dir)
    pgdata_initialized_now = ensure_pgdata_dir(
        postgres_config.pgdata_dir,
        is_mount_fn=is_mount_fn,
    )

    logger.info("[4/5] Generating docker-compose.yml and starting Postgres database")
    written_compose = start_database(
        postgres_config,
        compose_path=compose_path,
        init_sql_path=init_sql_path,
        runner=runner,
    )

    pool = db_factory(postgres_config)
    pool.open()
    try:
        schema_init_fn(pool)
        asset_result: AssetSyncResult | None = None
        if sync_assets:
            logger.info("[5/5] Downloading Alpaca assets and upserting market_data.assets")
            asset_result = sync_fn(db=pool, asset_class=asset_class)
        else:
            logger.info("[5/5] Skipping Alpaca asset sync (--skip-asset-sync)")

        audit_result: DataAuditSummary | None = None
        if audit_data:
            logger.info("[6/6] Running market data audit & update process")
            audit_result = audit_fn(db=pool)
    finally:
        pool.close()

    return SystemStartupResult(
        data_dir=str(data_dir),
        data_dir_mount_point=str(mount_point),
        pgdata_dir=str(postgres_config.pgdata_dir),
        pgdata_initialized_now=pgdata_initialized_now,
        compose_file=str(written_compose),
        database_started=True,
        schema_initialized=True,
        asset_sync=asset_result,
        data_audit=audit_result,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate docker-compose.yml from env/config.toml and run system startup checks."
    )
    parser.add_argument(
        "--compose-only",
        action="store_true",
        help="Only regenerate docker-compose.yml from env/config.toml and exit.",
    )
    parser.add_argument(
        "--skip-asset-sync",
        action="store_true",
        help="Skip downloading and upserting Alpaca assets (step 5).",
    )
    parser.add_argument(
        "--audit-data",
        action="store_true",
        help="Run the market data auditing and updating process after asset sync.",
    )
    args = parser.parse_args(argv)

    if args.compose_only:
        written = write_docker_compose(POSTGRES_CONFIG)
        print(f"Generated {written}")
        return 0

    result = system_startup(
        sync_assets=not args.skip_asset_sync,
        audit_data=args.audit_data,
    )
    print(result.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
