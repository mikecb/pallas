from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from pallas.embedding import HashingEmbedder
from pallas.model import Principal
from pallas.service import Service
from pallas.store import Store

TEST_DSN = os.environ.get(
    "PALLAS_TEST_DATABASE_URL", "postgresql://pallas:pallas@localhost/pallas_test"
)

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class Clock:
    """A clock that moves one minute forward each time it is read."""

    def __init__(self):
        self.now = T0

    def __call__(self) -> datetime:
        self.now += timedelta(minutes=1)
        return self.now


def fresh_store(clock=None) -> Store:
    """An empty database with the tables in place."""
    try:
        with psycopg.connect(TEST_DSN, connect_timeout=3) as conn:
            conn.execute("DROP SCHEMA public CASCADE")
            conn.execute("CREATE SCHEMA public")
    except psycopg.OperationalError as e:
        if os.environ.get("PALLAS_REQUIRE_POSTGRES"):
            raise
        pytest.skip(f"no test database at {TEST_DSN}: {e}")
    store = Store(TEST_DSN, clock or Clock())
    store.migrate()
    return store


@pytest.fixture
def store() -> Store:
    return fresh_store()


def agent(who: str) -> Principal:
    return Principal(id=who)


def person(who: str) -> Principal:
    return Principal(id=who, human=True)


@pytest.fixture
def service(store) -> Service:
    """Pallas set up with gia in the governance function."""
    s = Service(store, embedder=HashingEmbedder())
    s.bootstrap(person("gia"), "gia")
    return s
