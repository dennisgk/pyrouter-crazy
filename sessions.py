from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field


@dataclass(slots=True)
class SessionData:
    sid: str
    created_at: float
    expires_at: float
    username: str | None = None
    csrf_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    last_backend_hint: str | None = None
    nav_backend_pin: str | None = None
    nav_backend_pin_expires_at: float = 0.0


class SessionStore:
    def __init__(self, ttl_seconds: int) -> None:
        self._ttl_seconds = ttl_seconds
        self._sessions: dict[str, SessionData] = {}

    def create(self) -> SessionData:
        now = time.time()
        sid = secrets.token_urlsafe(32)
        data = SessionData(sid=sid, created_at=now, expires_at=now + self._ttl_seconds)
        self._sessions[sid] = data
        return data

    def get(self, sid: str | None) -> SessionData | None:
        if not sid:
            return None
        data = self._sessions.get(sid)
        if not data:
            return None
        if data.expires_at < time.time():
            self._sessions.pop(sid, None)
            return None
        data.expires_at = time.time() + self._ttl_seconds
        return data

    def destroy(self, sid: str | None) -> None:
        if sid:
            self._sessions.pop(sid, None)

    def cleanup_expired(self) -> None:
        now = time.time()
        expired = [sid for sid, session in self._sessions.items() if session.expires_at < now]
        for sid in expired:
            self._sessions.pop(sid, None)
