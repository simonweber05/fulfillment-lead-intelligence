import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text


def _derive_test_database_url(raw_url: str) -> str:
    parts = urlsplit(raw_url)
    db_name = parts.path.lstrip("/")
    if not db_name:
        return raw_url
    if db_name.endswith("_test"):
        return raw_url
    test_path = f"/{db_name}_test"
    return urlunsplit((parts.scheme, parts.netloc, test_path, parts.query, parts.fragment))


def _configure_test_database_url() -> tuple[str, bool]:
    """
    Schützt lokale Live-Daten vor TRUNCATE-Fixtures in Integrationstests.
    In CI (APP_ENV=ci) wird die ephemere CI-Datenbank direkt genutzt; lokal
    wechseln Tests automatisch auf TEST_DATABASE_URL bzw. <db>_test.
    """
    app_env = os.environ.get("APP_ENV", "local").strip().lower()
    explicit_test_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if explicit_test_url:
        os.environ["DATABASE_URL"] = explicit_test_url
        return explicit_test_url, True

    current_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg://fli_app:test_only@localhost:5432/fulfillment_leads",
    )
    if app_env == "ci":
        os.environ["DATABASE_URL"] = current_url
        return current_url, False

    test_url = _derive_test_database_url(current_url)
    os.environ["DATABASE_URL"] = test_url
    return test_url, True


_ACTIVE_TEST_DB_URL, _USING_ISOLATED_TEST_DB = _configure_test_database_url()

from app.main import create_app  # noqa: E402


def _ensure_isolated_test_database_ready() -> None:
    if not _USING_ISOLATED_TEST_DB:
        return
    parts = urlsplit(_ACTIVE_TEST_DB_URL)
    db_name = parts.path.lstrip("/")
    if not db_name or not db_name.endswith("_test"):
        return

    admin_url = urlunsplit((parts.scheme, parts.netloc, "/postgres", parts.query, parts.fragment))
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 3})
    try:
        with admin_engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": db_name},
            ).scalar_one_or_none()
            if not exists:
                safe_ident = db_name.replace('"', '""')
                conn.execute(text(f'CREATE DATABASE "{safe_ident}"'))
    finally:
        admin_engine.dispose()

    from alembic import command
    from alembic.config import Config

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", _ACTIVE_TEST_DB_URL)
    command.upgrade(alembic_cfg, "head")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    has_integration = any("integration" in str(item.fspath) for item in items)
    if has_integration:
        _ensure_isolated_test_database_ready()


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())
