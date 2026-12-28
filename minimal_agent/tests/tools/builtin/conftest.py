"""Fixtures for the built-in tool tests."""

import pytest

from minimal_agent.tools.context import ToolContext

from ...conftest import bare_view


@pytest.fixture
async def ctx(tmp_path):
    """A tool call in a session whose files and shell are on tmp_path."""
    context = ToolContext(session=bare_view(tmp_path))
    yield context
    await context.session.shell.close()
