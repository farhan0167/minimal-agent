"""Runs the migrations: on the connection Database.open() passes in, or,
for `alembic revision --autogenerate`, on MINIMAL_AGENT_DATABASE_URL."""

import asyncio
import os

from alembic import context
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from minimal_agent.postgres.database import DEFAULT_SCHEMA
from minimal_agent.postgres.models import Base


def run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_on_url(url: str) -> None:
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": DEFAULT_SCHEMA}}
    )
    async with engine.begin() as connection:
        await connection.run_sync(run)
    await engine.dispose()


connection = context.config.attributes.get("connection")
if connection is not None:
    run(connection)
else:
    asyncio.run(run_on_url(os.environ["MINIMAL_AGENT_DATABASE_URL"]))
