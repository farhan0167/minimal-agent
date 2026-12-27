# Migrations

`Database.open()` applies these to the database's schema on startup, so
users never run them. Each process takes a lock first, so processes that
start together don't race.

To change a table:

1. Edit its model in `../models.py`.
2. Start an empty Postgres and bring it to the current schema:
   `MINIMAL_AGENT_DATABASE_URL=postgresql+asyncpg://... uv run alembic upgrade head`
3. Generate the migration and read it before committing:
   `MINIMAL_AGENT_DATABASE_URL=... uv run alembic revision --autogenerate --rev-id 0002 -m "what changed"`
   (the next number after the newest file in `versions/`).

Run the commands from `minimal_agent/`, where `alembic.ini` is.
