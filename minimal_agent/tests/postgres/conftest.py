"""The Postgres tests run when MINIMAL_AGENT_TEST_DATABASE_URL names a
database to run them on. `make test-postgres` starts one in Docker
(compose.yaml) and runs them on it.

Each test gets a schema of its own, dropped when it ends.
"""

import os
from datetime import datetime, timezone
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from minimal_agent.agent import SessionMeta
from minimal_agent.postgres import Database, PostgresStorage

URL = os.environ.get("MINIMAL_AGENT_TEST_DATABASE_URL")


async def drop_schema(schema: str) -> None:
    url = make_url(URL).set(drivername="postgresql")
    connection = await asyncpg.connect(url.render_as_string(hide_password=False))
    try:
        await connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    finally:
        await connection.close()


@pytest.fixture
async def schema():
    if URL is None:
        pytest.skip("set MINIMAL_AGENT_TEST_DATABASE_URL to run the Postgres tests")
    name = f"test_{uuid4().hex[:12]}"
    yield name
    await drop_schema(name)


@pytest.fixture
async def connect(schema):
    """Opens a Database on the test's schema, as another process would."""
    opened: list[Database] = []

    async def connect() -> Database:
        database = Database(URL, schema=schema)
        await database.open()
        opened.append(database)
        return database

    yield connect
    for database in opened:
        await database.close()


@pytest.fixture
async def database(connect) -> Database:
    return await connect()


def meta(session_id: str, updated_at: datetime | None = None) -> SessionMeta:
    now = updated_at or datetime.now(timezone.utc)
    return SessionMeta(
        session_id=session_id,
        model="stub-model",
        backend="openai",
        created_at=now,
        updated_at=now,
        context_cls="Context",
    )


async def add_sessions(database: Database, *session_ids: str) -> None:
    """Rows for sessions the test's inbox items and events belong to."""
    storage = PostgresStorage(database)
    for session_id in session_ids:
        storage.save_session(meta(session_id))
    await storage.close()
