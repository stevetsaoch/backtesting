from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from alpaca.trading.enums import AssetClass

from market_data.db.compose import render_docker_compose, write_docker_compose
from market_data.schemas import AssetSyncResult
from market_data.startup import (
    StartupError,
    ensure_pgdata_dir,
    start_database,
    system_startup,
    verify_volume_mounted,
)
from schemas import PostgresConfig, ProjectConfig


def _make_pg_config(pgdata_dir: Path, **overrides: Any) -> PostgresConfig:
    data: dict[str, Any] = {
        "host": "127.0.0.1",
        "port": 5432,
        "username": "bt_user",
        "password": "s3cr3t:pass#with$quote\"",
        "database": "bt_db",
        "pool_min": 2,
        "pool_max": 10,
        "pgdata_dir": pgdata_dir,
        "container_name": "test-postgres",
        "image": "postgres:17-alpine",
    }
    data.update(overrides)
    return PostgresConfig(**data)


def _make_project_config(data_dir: Path) -> ProjectConfig:
    d = str(data_dir)
    return ProjectConfig(
        data_dir=d,
        mission_filetype=".parquet",
        mission_dir=d,
        task_filetype=".parquet",
        task_dir=d,
        data_filetype=".parquet",
        index_path=str(data_dir / "_index.parquet"),
        universal_equity_dir=d,
        catalog_mission_dir=d,
        catalog_mission_filetype=".parquet",
        cooldown=1,
        flag="paper",
        proxy="tws",
    )


class _FakePool:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    def open(self) -> None:
        self._events.append("pool.open")

    def close(self) -> None:
        self._events.append("pool.close")


class ComposeGeneratorTest(unittest.TestCase):
    def test_render_injects_config_and_escapes_special_chars(self) -> None:
        cfg = _make_pg_config(Path("/Volumes/backtesting_main/pgdata"))
        rendered = render_docker_compose(cfg)

        self.assertIn('image: "postgres:17-alpine"', rendered)
        self.assertIn('container_name: "test-postgres"', rendered)
        self.assertIn('POSTGRES_USER: "bt_user"', rendered)
        # '$' is doubled for docker-compose interpolation, '"' is JSON-escaped
        self.assertIn('POSTGRES_PASSWORD: "s3cr3t:pass#with$$quote\\""', rendered)
        self.assertIn('POSTGRES_DB: "bt_db"', rendered)
        self.assertIn('- "127.0.0.1:5432:5432"', rendered)
        self.assertIn('- "/Volumes/backtesting_main/pgdata:/var/lib/postgresql/data"', rendered)
        self.assertIn('pg_isready -U $$POSTGRES_USER -d $$POSTGRES_DB', rendered)

    def test_write_docker_compose_sets_owner_only_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "docker-compose.yml"
            cfg = _make_pg_config(Path(tmp) / "pgdata")
            written = write_docker_compose(cfg, output_path=out)
            self.assertEqual(written, out)
            self.assertTrue(out.is_file())
            mode = stat.S_IMODE(os.stat(out).st_mode)
            self.assertEqual(mode, 0o600)


class VolumeAndPgdataCheckTest(unittest.TestCase):
    def test_unmounted_macos_volume_fails_fast(self) -> None:
        target = Path("/Volumes/fake_unmounted_vol/data")
        with self.assertRaises(StartupError) as ctx:
            verify_volume_mounted(
                target,
                require_exists=True,
                is_mount_fn=lambda p: False,
            )
        self.assertIn("not mounted", str(ctx.exception))

    def test_unmounted_volume_never_creates_pgdata(self) -> None:
        target = Path("/Volumes/fake_unmounted_vol/pgdata")
        with self.assertRaises(StartupError):
            ensure_pgdata_dir(target, is_mount_fn=lambda p: False)

    def test_pgdata_created_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pgdata = Path(tmp) / "pgdata"
            self.assertFalse(pgdata.exists())
            initialized_now = ensure_pgdata_dir(pgdata, is_mount_fn=lambda p: p == Path(tmp))
            self.assertTrue(initialized_now)
            self.assertTrue(pgdata.is_dir())

    def test_pgdata_reused_when_pg_version_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pgdata = Path(tmp) / "pgdata"
            pgdata.mkdir()
            (pgdata / "PG_VERSION").write_text("17\n", encoding="utf-8")

            initialized_now = ensure_pgdata_dir(pgdata, is_mount_fn=lambda p: p == Path(tmp))
            self.assertFalse(initialized_now)

    def test_pgdata_non_empty_without_pg_version_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pgdata = Path(tmp) / "pgdata"
            pgdata.mkdir()
            (pgdata / "stray_file.txt").write_text("oops", encoding="utf-8")

            with self.assertRaises(StartupError) as ctx:
                ensure_pgdata_dir(pgdata, is_mount_fn=lambda p: p == Path(tmp))
            self.assertIn("missing PG_VERSION", str(ctx.exception))
            self.assertIn("stray_file.txt", str(ctx.exception))

    def test_pgdata_with_only_ds_store_cleans_and_proceeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pgdata = Path(tmp) / "pgdata"
            pgdata.mkdir()
            ds_store = pgdata / ".DS_Store"
            ds_store.write_bytes(b"junk")

            initialized_now = ensure_pgdata_dir(pgdata, is_mount_fn=lambda p: p == Path(tmp))
            self.assertTrue(initialized_now)
            self.assertFalse(ds_store.exists())


class DatabaseAndSystemStartupTest(unittest.TestCase):
    def test_start_database_fails_when_docker_daemon_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            compose_path = Path(tmp) / "docker-compose.yml"
            cfg = _make_pg_config(Path(tmp) / "pgdata")

            def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(
                    args=cmd, returncode=1, stdout="", stderr="Cannot connect to Docker daemon"
                )

            with self.assertRaises(StartupError) as ctx:
                start_database(cfg, compose_path=compose_path, runner=fake_runner)
            self.assertIn("Docker daemon is not running", str(ctx.exception))

    def test_system_startup_runs_all_five_steps_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            data_dir.mkdir()
            pgdata = root / "pgdata"
            compose_path = root / "docker-compose.yml"

            events: list[str] = []

            def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                events.append(" ".join(cmd[:3]))
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ok", stderr="")

            def fake_schema_init(pool: Any) -> None:
                events.append("init_schema")

            def fake_sync(db: Any = None, asset_class: AssetClass = AssetClass.US_EQUITY) -> AssetSyncResult:
                events.append(f"sync:{asset_class.value}")
                return AssetSyncResult(total_fetched=10, inserted=10, updated=0, unchanged=0)

            res = system_startup(
                project_config=_make_project_config(data_dir),
                postgres_config=_make_pg_config(pgdata),
                compose_path=compose_path,
                sync_assets=True,
                sync_calendar=False,
                sync_corporate_actions=False,
                is_mount_fn=lambda p: p == root,
                runner=fake_runner,
                db_factory=lambda _cfg: _FakePool(events),
                schema_init_fn=fake_schema_init,
                sync_fn=fake_sync,
            )

            self.assertTrue(pgdata.is_dir())
            self.assertTrue(compose_path.is_file())
            self.assertTrue(res.pgdata_initialized_now)
            self.assertTrue(res.database_started)
            self.assertTrue(res.schema_initialized)
            assert res.asset_sync is not None
            self.assertEqual(res.asset_sync.inserted, 10)
            self.assertEqual(
                events,
                [
                    "docker info",
                    "docker compose -f",
                    "pool.open",
                    "init_schema",
                    "sync:us_equity",
                    "pool.close",
                ],
            )

    def test_system_startup_skip_asset_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            data_dir.mkdir()
            pgdata = root / "pgdata"
            pgdata.mkdir()
            (pgdata / "PG_VERSION").write_text("17\n", encoding="utf-8")
            compose_path = root / "docker-compose.yml"

            events: list[str] = []

            def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ok", stderr="")

            def fail_if_called(**kwargs: Any) -> AssetSyncResult:
                raise AssertionError("sync_fn should not be called when sync_assets=False")

            res = system_startup(
                project_config=_make_project_config(data_dir),
                postgres_config=_make_pg_config(pgdata),
                compose_path=compose_path,
                sync_assets=False,
                sync_calendar=False,
                sync_corporate_actions=False,
                is_mount_fn=lambda p: p == root,
                runner=fake_runner,
                db_factory=lambda _cfg: _FakePool(events),
                schema_init_fn=lambda _pool: events.append("init_schema"),
                sync_fn=fail_if_called,
            )

            self.assertFalse(res.pgdata_initialized_now)
            self.assertIsNone(res.asset_sync)
            self.assertEqual(events, ["pool.open", "init_schema", "pool.close"])


if __name__ == "__main__":
    unittest.main()
