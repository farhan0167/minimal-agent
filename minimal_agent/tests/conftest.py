"""Shared test fixtures."""

from pathlib import Path

import pytest

from minimal_agent.agent import NullScope, SessionView, Workspace
from minimal_agent.config import settings
from minimal_agent.files import LocalFiles
from minimal_agent.shell import LocalShell


@pytest.fixture(autouse=True)
def _settings_dir(tmp_path, monkeypatch):
    """Settings an App saves land in the test's tmp folder, never the repo's."""
    monkeypatch.setattr(settings, "SETTINGS_DIR", str(tmp_path / "settings"))


def bare_view(folder: Path | None = None) -> SessionView:
    """An unrecorded SessionView for testing a source or tool in isolation.

    Empty transcript, zero-sink emitter, tempdir-backed state_dir — the same
    degraded view a bare Context() builds. With a folder, the session's
    files and shell are LocalFiles and LocalShell on it. Anything exercising
    state or the transcript should build a real session instead.
    """
    if folder is None:
        return SessionView(scope=NullScope())
    workspace = Workspace(files=LocalFiles(folder), shell=LocalShell(folder))
    return SessionView(scope=NullScope(), workspace=workspace)
