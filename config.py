from __future__ import annotations

import configparser
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class AppConfig:
    host: str
    port: int
    ports_file: Path
    session_cookie_name: str
    session_secure_cookie: bool
    session_samesite: str
    session_ttl_seconds: int
    disconnect_window_seconds: float
    cleanup_interval_seconds: float
    upstream_timeout_seconds: float
    max_upload_size: int
    login_csrf_ttl_seconds: int


class PortsConfig:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._mtime: float | None = None
        self._ports: dict[str, int] = {}

    def get_ports(self) -> Mapping[str, int]:
        self._reload_if_needed()
        return dict(self._ports)

    def get_port(self, backend_id: str) -> int | None:
        self._reload_if_needed()
        return self._ports.get(backend_id)

    def _reload_if_needed(self) -> None:
        try:
            stat = self._path.stat()
        except FileNotFoundError:
            if self._ports:
                LOGGER.warning("ports file missing: %s", self._path)
            self._ports = {}
            self._mtime = None
            return

        if self._mtime is not None and stat.st_mtime <= self._mtime:
            return

        parser = configparser.ConfigParser()
        parser.read(self._path)
        if "ports" not in parser:
            raise RuntimeError(f"Missing [ports] section in {self._path}")

        new_ports: dict[str, int] = {}
        for backend_id, value in parser["ports"].items():
            backend = backend_id.strip()
            if not backend:
                continue
            try:
                port = int(value.strip())
            except ValueError as exc:
                raise RuntimeError(f"Invalid port for backend {backend!r}: {value!r}") from exc
            if port < 1 or port > 65535:
                raise RuntimeError(f"Port out of range for backend {backend!r}: {port}")
            new_ports[backend] = port

        self._ports = new_ports
        self._mtime = stat.st_mtime
        LOGGER.info("Reloaded ports config from %s: %s", self._path, self._ports)


def load_config() -> AppConfig:
    return AppConfig(
        host=os.getenv("PYROUTER_HOST", "0.0.0.0"),
        port=int(os.getenv("PYROUTER_PORT", "5900")),
        ports_file=Path(os.getenv("PYROUTER_PORTS_FILE", "ports.ini")),
        session_cookie_name=os.getenv("PYROUTER_SESSION_COOKIE", "pyrouter_session"),
        session_secure_cookie=os.getenv("PYROUTER_COOKIE_SECURE", "false").lower() == "true",
        session_samesite=os.getenv("PYROUTER_COOKIE_SAMESITE", "Lax"),
        session_ttl_seconds=int(os.getenv("PYROUTER_SESSION_TTL_SECONDS", str(12 * 3600))),
        disconnect_window_seconds=float(os.getenv("PYROUTER_DISCONNECT_WINDOW_SECONDS", "10")),
        cleanup_interval_seconds=float(os.getenv("PYROUTER_CLEANUP_INTERVAL_SECONDS", "30")),
        upstream_timeout_seconds=float(os.getenv("PYROUTER_UPSTREAM_TIMEOUT_SECONDS", "120")),
        max_upload_size=int(os.getenv("PYROUTER_MAX_UPLOAD_SIZE", str(128 * 1024 * 1024))),
        login_csrf_ttl_seconds=int(os.getenv("PYROUTER_LOGIN_CSRF_TTL_SECONDS", "900")),
    )
