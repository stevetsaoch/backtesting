from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from config import POSTGRES_CONFIG
from schemas import PostgresConfig

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
DEFAULT_INIT_SQL_REL = "./market_data/db/init.sql"


def _yaml_quote(value: str, *, escape_dollar: bool = True) -> str:
    """Safely double-quote a YAML scalar string, escaping '$' for Docker Compose."""
    if escape_dollar:
        value = value.replace("$", "$$")
    return json.dumps(value)


def render_docker_compose(
    cfg: PostgresConfig,
    init_sql_path: str = DEFAULT_INIT_SQL_REL,
) -> str:
    """Render docker-compose.yml content in realtime from PostgresConfig."""
    image = _yaml_quote(cfg.image)
    container_name = _yaml_quote(cfg.container_name)
    pg_user = _yaml_quote(cfg.username)
    pg_password = _yaml_quote(cfg.password)
    pg_db = _yaml_quote(cfg.database)
    port_mapping = _yaml_quote(f"{cfg.host}:{cfg.port}:5432")
    pgdata_mount = _yaml_quote(f"{cfg.pgdata_dir}:/var/lib/postgresql/data")
    init_sql_mount = _yaml_quote(
        f"{init_sql_path}:/docker-entrypoint-initdb.d/01_init.sql:ro"
    )

    return (
        "# AUTO-GENERATED from env/config.toml — do not commit or edit manually.\n"
        "services:\n"
        "  postgres:\n"
        f"    image: {image}\n"
        f"    container_name: {container_name}\n"
        "    restart: unless-stopped\n"
        "    environment:\n"
        f"      POSTGRES_USER: {pg_user}\n"
        f"      POSTGRES_PASSWORD: {pg_password}\n"
        f"      POSTGRES_DB: {pg_db}\n"
        "    ports:\n"
        f"      - {port_mapping}\n"
        "    volumes:\n"
        f"      - {pgdata_mount}\n"
        f"      - {init_sql_mount}\n"
        "    healthcheck:\n"
        '      test: ["CMD-SHELL", "pg_isready -U $$POSTGRES_USER -d $$POSTGRES_DB"]\n'
        "      interval: 5s\n"
        "      timeout: 5s\n"
        "      retries: 10\n"
    )


def write_docker_compose(
    cfg: PostgresConfig,
    output_path: Path = DEFAULT_COMPOSE_PATH,
    init_sql_path: str = DEFAULT_INIT_SQL_REL,
) -> Path:
    """Atomically write docker-compose.yml with 0o600 permissions."""
    content = render_docker_compose(cfg, init_sql_path=init_sql_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(
        prefix=".docker-compose.",
        suffix=".tmp",
        dir=str(output_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, output_path)
        os.chmod(output_path, 0o600)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    return output_path


if __name__ == "__main__":
    written = write_docker_compose(POSTGRES_CONFIG)
    print(f"Generated {written}")
