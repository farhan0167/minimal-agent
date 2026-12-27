"""Sessions, the inbox, the feed and settings in Postgres, so the agents can
run in more than one process. Needs the postgres extra:
pip install "mini-agent-kit[postgres]".

Most apps only pass the database's URL: App(agents=..., database=url) runs
the agents, run_worker(agents, database=url) runs more of them in a process
without the web server, and SessionClient(agents, database=url) talks to
them from code that runs none. The classes here are what those build.
"""

try:
    import pgqueuer  # noqa: F401
    import sqlalchemy  # noqa: F401
except ImportError as e:
    raise ImportError(
        "Postgres support needs the postgres extra: "
        'pip install "mini-agent-kit[postgres]"'
    ) from e

from .database import DEFAULT_SCHEMA, Database, DatabaseConnectionError
from .feed import PostgresFeed
from .inbox import PostgresInbox
from .settings import PostgresSettings
from .setup import PostgresSetup
from .storage import PostgresStorage
from .worker import PostgresWorker, run_worker

__all__ = [
    "DEFAULT_SCHEMA",
    "Database",
    "DatabaseConnectionError",
    "PostgresFeed",
    "PostgresInbox",
    "PostgresSettings",
    "PostgresSetup",
    "PostgresStorage",
    "PostgresWorker",
    "run_worker",
]
