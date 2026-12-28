"""Settings changed while the app runs: named JSON values that tell their
listeners when they change.

`SettingsStore` is the interface. `FileSettings` keeps each value in a file,
`MemorySettings` only while the process runs; both tell listeners in this
process. PostgresSettings
(minimal_agent.postgres) is shared by several processes and tells the
listeners in each of them, through the same interface.
"""

import copy
import json
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

Listener = Callable[[Any | None], Awaitable[None]]
"""Called with a setting's new value, or None once it's deleted. An error it
raises is logged; the save it heard about already happened."""


class SettingsStore(Protocol):
    async def get(self, name: str) -> Any | None: ...

    async def set(self, name: str, value: Any) -> None:
        """Save the value, then call every listener of that name."""
        ...

    async def delete(self, name: str) -> None:
        """Remove the value, then call every listener of that name with None."""
        ...

    def subscribe(self, name: str, listener: Listener) -> Callable[[], None]:
        """Call listener whenever the setting changes. Returns unsubscribe."""
        ...


class Listeners:
    """The listeners of each setting, for a SettingsStore to call."""

    def __init__(self) -> None:
        self._by_name: dict[str, list[Listener]] = {}

    def subscribe(self, name: str, listener: Listener) -> Callable[[], None]:
        self._by_name.setdefault(name, []).append(listener)
        return lambda: self._by_name[name].remove(listener)

    def names(self) -> list[str]:
        """Settings with at least one listener."""
        return [name for name, listeners in self._by_name.items() if listeners]

    async def tell(self, name: str, value: Any | None) -> None:
        """Call every listener of the setting, in turn. Never raises."""
        for listener in list(self._by_name.get(name, [])):
            try:
                await listener(value)
            except Exception:
                logger.exception("A listener of the %r setting failed", name)


class MemorySettings:
    """Settings kept in memory, gone when the process ends: for scripts and
    tests that don't want a file."""

    def __init__(self) -> None:
        self._values: dict[str, Any] = {}
        self._listeners = Listeners()

    async def get(self, name: str) -> Any | None:
        return copy.deepcopy(self._values.get(name))

    async def set(self, name: str, value: Any) -> None:
        self._values[name] = copy.deepcopy(value)
        await self._listeners.tell(name, value)

    async def delete(self, name: str) -> None:
        self._values.pop(name, None)
        await self._listeners.tell(name, None)

    def subscribe(self, name: str, listener: Listener) -> Callable[[], None]:
        return self._listeners.subscribe(name, listener)


class FileSettings:
    """One file per setting, <folder>/<name>.json, readable only by its
    owner. A save replaces the file whole, so a reader never sees half of
    one."""

    def __init__(self, folder: str | Path) -> None:
        self._folder = Path(folder)
        self._listeners = Listeners()

    async def get(self, name: str) -> Any | None:
        path = self._path(name)
        if not path.exists():
            return None
        return json.loads(path.read_text())

    async def set(self, name: str, value: Any) -> None:
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(value, f, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
        await self._listeners.tell(name, value)

    async def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)
        await self._listeners.tell(name, None)

    def subscribe(self, name: str, listener: Listener) -> Callable[[], None]:
        return self._listeners.subscribe(name, listener)

    def _path(self, name: str) -> Path:
        return self._folder / f"{name}.json"
