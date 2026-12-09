import os

import pytest
from fastapi.testclient import TestClient

# Fallback für lokale Unit-Test-Läufe ohne aktive .env
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://fli_app:test_only@localhost:5432/fulfillment_leads",
)

from app.main import create_app  # noqa: E402


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())
