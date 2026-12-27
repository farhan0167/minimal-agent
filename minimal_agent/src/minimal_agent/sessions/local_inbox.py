"""LocalInbox: the Inbox kept in memory and saved next to each transcript."""

import asyncio
import os
import sys
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import IO
from uuid import uuid4

from pydantic import BaseModel

from ..agent.file_storage import DEFAULT_SESSIONS_DIR
from .inbox import StopRequests
from .items import (
    Claim,
    InboxItem,
    InboxKind,
    ItemStatus,
    StoredItem,
    WakeupSlot,
    utc_now,
)

INBOX_FILE = "inbox.json"
LOCK_FILE = ".inbox.lock"

if sys.platform == "win32":
    import msvcrt

    def _try_lock(file: IO) -> None:
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)

else:
    import fcntl

    def _try_lock(file: IO) -> None:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


class FolderInUseError(RuntimeError):
    """Another LocalInbox already holds this sessions folder."""


class _InboxFile(BaseModel):
    items: list[StoredItem] = []
    done_keys: dict[str, str] = {}


class LocalInbox:
    """An Inbox for one process. Items live in memory and in
    <base_dir>/<session_id>/inbox.json, so queued messages and reminders
    survive a restart. Finished items are dropped from the file; the dedupe
    keys of done items are kept.

    Locks base_dir from construction until close(). A second LocalInbox on
    the same folder, in this process or another, raises FolderInUseError.
    """

    def __init__(self, base_dir: Path = DEFAULT_SESSIONS_DIR) -> None:
        self.base_dir = base_dir
        self.stops = StopRequests()
        self._lock_file = self._lock()
        self._doorbell = asyncio.Event()
        self._items: dict[str, list[StoredItem]] = {}
        self._done_keys: dict[str, dict[str, str]] = {}
        self._load()

    def close(self) -> None:
        self._lock_file.close()

    async def put(self, item: InboxItem) -> tuple[str, bool]:
        if item.dedupe_key and (existing := self._find_key(item.dedupe_key)):
            return existing, False
        replaces = item.slot
        if item.kind == InboxKind.USER:
            replaces = WakeupSlot.REPLY_TIMEOUT
        if replaces and (old := self._in_slot(item.session_id, replaces)):
            self._cancel(item.session_id, old)
        if item.event and (
            old := self._waiting(item.session_id, item.event, item.event_key)
        ):
            self._cancel(item.session_id, old)
        stored = StoredItem(**dict(item))
        self._items.setdefault(item.session_id, []).append(stored)
        self._save(item.session_id)
        self.ring()
        return stored.id, True

    async def cancel(self, item_id: str) -> StoredItem | None:
        for session_id, items in self._items.items():
            for item in items:
                if item.id == item_id and item.status == ItemStatus.PENDING:
                    self._cancel(session_id, item)
                    self._save(session_id)
                    return item
        return None

    async def cancel_slot(self, session_id: str, slot: WakeupSlot) -> StoredItem | None:
        item = self._in_slot(session_id, slot)
        if item is None:
            return None
        self._cancel(session_id, item)
        self._save(session_id)
        return item

    async def publish(
        self, event: str, text: str, key: str | None = None
    ) -> list[StoredItem]:
        published = []
        for session_id in list(self._items):
            item = self._waiting(session_id, event, key)
            if item is None:
                continue
            named = event if key is None else f"{event} ({key})"
            item.content = f"{named}: {text}"
            item.event = None
            item.event_key = None
            item.run_at = None
            self._save(session_id)
            published.append(item)
        if published:
            self.ring()
        return published

    async def cancel_wait(
        self, session_id: str, event: str, key: str | None = None
    ) -> StoredItem | None:
        item = self._waiting(session_id, event, key)
        if item is None:
            return None
        self._cancel(session_id, item)
        self._save(session_id)
        return item

    async def pending(self, session_id: str) -> list[StoredItem]:
        items = self._items.get(session_id, [])
        return sorted(
            (i for i in items if i.status == ItemStatus.PENDING),
            key=StoredItem.order,
        )

    async def is_running(self, session_id: str) -> bool:
        return any(
            i.status in (ItemStatus.CLAIMED, ItemStatus.DELIVERED)
            for i in self._items.get(session_id, [])
        )

    async def delete_session(self, session_id: str) -> None:
        self._items.pop(session_id, None)
        self._done_keys.pop(session_id, None)

    async def request_stop(self, session_id: str) -> None:
        self.stops.request(session_id)

    async def claim(self, session_id: str) -> Claim | None:
        items = self._work(session_id)
        if not items:
            return None
        claim = Claim(
            id=uuid4().hex, session_id=session_id, run_id=uuid4().hex, items=items
        )
        for item in items:
            item.claim_id = claim.id
            if item.status == ItemStatus.PENDING:
                item.status = ItemStatus.CLAIMED
        self._save(session_id)
        return claim

    async def has_work(self, session_id: str) -> bool:
        return bool(self._work(session_id))

    async def take(self, claim: Claim, kinds: set[InboxKind]) -> list[StoredItem]:
        now = utc_now()
        taken = sorted(
            (
                i
                for i in self._items.get(claim.session_id, [])
                if i.status == ItemStatus.PENDING and i.kind in kinds and i.is_due(now)
            ),
            key=StoredItem.order,
        )
        for item in taken:
            item.status = ItemStatus.CLAIMED
            item.claim_id = claim.id
        if taken:
            claim.items.extend(taken)
            self._save(claim.session_id)
        return taken

    async def mark_delivered(self, claim: Claim, items: list[StoredItem]) -> None:
        for item in items:
            item.status = ItemStatus.DELIVERED
        self._save(claim.session_id)

    async def complete(self, claim: Claim) -> None:
        for item in claim.items:
            if item.status == ItemStatus.DELIVERED:
                self._finish(claim.session_id, item)
            elif item.status == ItemStatus.CLAIMED:
                item.status = ItemStatus.PENDING
                item.claim_id = None
        self._save(claim.session_id)

    async def mark_failed(self, claim: Claim, error: str) -> None:
        for item in claim.items:
            if item.status == ItemStatus.DELIVERED:
                self._finish(claim.session_id, item)
            elif item.status == ItemStatus.CLAIMED:
                item.status = ItemStatus.FAILED
                item.error = error
        self._save(claim.session_id)

    def ring(self) -> None:
        self._doorbell.set()

    async def wait(self) -> None:
        """Return on the next ring(), or when the next delayed item is due."""
        next_due = self._next_run_at()
        timeout = None
        if next_due is not None:
            timeout = max(0.0, (next_due - utc_now()).total_seconds())
        with suppress(TimeoutError):
            await asyncio.wait_for(self._doorbell.wait(), timeout)
        self._doorbell.clear()

    def sessions_with_work(self) -> list[str]:
        """Sessions with due items or leftovers, oldest work first."""
        oldest = {
            session_id: min(i.order() for i in work)
            for session_id in self._items
            if (work := self._work(session_id))
        }
        return sorted(oldest, key=oldest.__getitem__)

    def _work(self, session_id: str) -> list[StoredItem]:
        now = utc_now()
        return sorted(
            (
                i
                for i in self._items.get(session_id, [])
                if i.status in (ItemStatus.CLAIMED, ItemStatus.DELIVERED)
                or (i.status == ItemStatus.PENDING and i.is_due(now))
            ),
            key=StoredItem.order,
        )

    def _next_run_at(self) -> datetime | None:
        now = utc_now()
        future = [
            i.run_at
            for items in self._items.values()
            for i in items
            if i.status == ItemStatus.PENDING and i.run_at and i.run_at > now
        ]
        return min(future, default=None)

    def _in_slot(self, session_id: str, slot: WakeupSlot) -> StoredItem | None:
        return next(
            (
                i
                for i in self._items.get(session_id, [])
                if i.status == ItemStatus.PENDING and i.slot == slot
            ),
            None,
        )

    def _waiting(
        self, session_id: str, event: str, key: str | None
    ) -> StoredItem | None:
        return next(
            (
                i
                for i in self._items.get(session_id, [])
                if i.status == ItemStatus.PENDING
                and i.event == event
                and i.event_key == key
            ),
            None,
        )

    def _cancel(self, session_id: str, item: StoredItem) -> None:
        item.status = ItemStatus.CANCELLED
        self._items[session_id].remove(item)

    def _find_key(self, key: str) -> str | None:
        for items in self._items.values():
            for item in items:
                if item.dedupe_key == key:
                    return item.id
        for done in self._done_keys.values():
            if key in done:
                return done[key]
        return None

    def _finish(self, session_id: str, item: StoredItem) -> None:
        item.status = ItemStatus.DONE
        self._items[session_id].remove(item)
        if item.dedupe_key:
            self._done_keys.setdefault(session_id, {})[item.dedupe_key] = item.id

    def _lock(self) -> IO:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        file = open(self.base_dir / LOCK_FILE, "a")
        try:
            _try_lock(file)
        except OSError:
            file.close()
            raise FolderInUseError(
                f"{self.base_dir} is used by another LocalInbox. LocalInbox "
                "serves one process; use the Postgres setup for more."
            ) from None
        return file

    def _load(self) -> None:
        for path in self.base_dir.glob(f"*/{INBOX_FILE}"):
            saved = _InboxFile.model_validate_json(path.read_text())
            session_id = path.parent.name
            self._items[session_id] = saved.items
            self._done_keys[session_id] = saved.done_keys

    def _save(self, session_id: str) -> None:
        path = self.base_dir / session_id / INBOX_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        saved = _InboxFile(
            items=self._items.get(session_id, []),
            done_keys=self._done_keys.get(session_id, {}),
        )
        temp = path.with_name(f"{INBOX_FILE}.tmp")
        temp.write_text(saved.model_dump_json())
        os.replace(temp, path)
