"""Shared test fixtures."""

from pathlib import Path

import pytest

from minimal_agent.agent import NullScope, SessionView
from minimal_agent.config import settings


@pytest.fixture(autouse=True)
def _settings_dir(tmp_path, monkeypatch):
    """Settings an App saves land in the test's tmp folder, never the repo's."""
    monkeypatch.setattr(settings, "SETTINGS_DIR", str(tmp_path / "settings"))


def bare_view(workspace_root: Path | None = None) -> SessionView:
    """An unrecorded SessionView for testing a source or tool in isolation.

    Empty transcript, zero-sink emitter, tempdir-backed state_dir — the same
    degraded view a bare Context() builds. Sources under test only need the
    workspace root; anything exercising state or the transcript should build
    a real session instead.
    """
    return SessionView(scope=NullScope(), workspace_root=workspace_root)
