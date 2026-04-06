from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass(slots=True)
class DisconnectRecord:
    username: str
    sid: str
    backend_id: str
    disconnected_at: float
    consumed: bool = False
    reason: str = "ws-disconnect"


class DisconnectTracker:
    def __init__(self, window_seconds: float) -> None:
        self._window_seconds = window_seconds
        self._records: list[DisconnectRecord] = []

    def add_disconnect(self, username: str, sid: str, backend_id: str, reason: str = "ws-disconnect") -> None:
        self._records.append(
            DisconnectRecord(
                username=username,
                sid=sid,
                backend_id=backend_id,
                disconnected_at=time.time(),
                consumed=False,
                reason=reason,
            )
        )

    def consume_latest_for_session(self, username: str, sid: str) -> DisconnectRecord | None:
        now = time.time()
        for record in reversed(self._records):
            if record.username != username or record.sid != sid:
                continue
            if record.consumed:
                continue
            if now - record.disconnected_at > self._window_seconds:
                continue
            record.consumed = True
            return record
        return None

    def cleanup(self) -> None:
        now = time.time()
        retention = max(self._window_seconds * 4, 60)
        self._records = [r for r in self._records if now - r.disconnected_at <= retention]
