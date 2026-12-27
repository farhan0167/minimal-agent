"""A worker: runs sessions, with no web server. Start as many as you like."""

import asyncio
import logging

from app import DATABASE_URL, agent

from minimal_agent.postgres import run_worker

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    asyncio.run(run_worker(agent, database=DATABASE_URL))
