from __future__ import annotations

import logging

try:
    import pam  # type: ignore
except Exception:  # pragma: no cover
    pam = None


LOGGER = logging.getLogger(__name__)


class PamAuthenticator:
    def __init__(self, service: str = "login") -> None:
        self._service = service
        if pam is None:
            raise RuntimeError("python-pam is not installed; cannot perform PAM auth")
        self._pam = pam.pam()

    def authenticate(self, username: str, password: str) -> bool:
        ok = self._pam.authenticate(username, password, service=self._service)
        return bool(ok)
