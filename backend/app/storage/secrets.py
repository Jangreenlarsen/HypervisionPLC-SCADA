"""Hemmeligheder (PLC-adgangskoder) i en git-ignoreret JSON-fil — CLAUDE.md regel 6.

Værdier logges aldrig og returneres aldrig til en klient; API'et ser kun `has_password`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from pathlib import Path

from .. import safeio


class SecretStore:
    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, dict[str, str]]:
        if not self._path.exists():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # Indholdet citeres bevidst ikke — filen indeholder hemmeligheder.
            raise RuntimeError(f"Kan ikke læse secrets-filen {self._path}: {type(exc).__name__}") from None
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, dict[str, str]]) -> None:
        # Atomisk og holdbar (fsync), 0600 sat før omdøbningen — aldrig en halv eller tom secrets-fil efter strømsvigt (DRI-6)
        safeio.write_text_durable(self._path, json.dumps(data, indent=2), mode=0o600)

    # Scrape-token til /metrics: kun SHA-256-kontrolsummen gemmes (tokenet er langt og tilfældigt, så en hurtig hash er nok),
    # og værdien kan aldrig læses tilbage.

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def has_metrics_token(self) -> bool:
        with self._lock:
            return bool(self._load().get("metrics", {}).get("token_sha256"))

    def set_metrics_token(self, token: str) -> None:
        with self._lock:
            data = self._load()
            data["metrics"] = {"token_sha256": self._digest(token)}
            self._save(data)

    def delete_metrics_token(self) -> None:
        with self._lock:
            data = self._load()
            if data.pop("metrics", None) is not None:
                self._save(data)

    def verify_metrics_token(self, candidate: str) -> bool:
        with self._lock:
            stored = self._load().get("metrics", {}).get("token_sha256")
        return bool(stored) and hmac.compare_digest(stored, self._digest(candidate))

    # Generelle hemmeligheder pr. afsnit (fx notifikationernes webhook-adresse/-token og SMTP-adgangskode): skriv-kun, aldrig i svar.

    def get_secret(self, section: str, name: str) -> str | None:
        with self._lock:
            value = self._load().get(section, {}).get(name)
        return value if isinstance(value, str) and value else None

    def has_secret(self, section: str, name: str) -> bool:
        return self.get_secret(section, name) is not None

    def set_secret(self, section: str, name: str, value: str) -> None:
        with self._lock:
            data = self._load()
            data.setdefault(section, {})[name] = value
            self._save(data)

    def delete_secret(self, section: str, name: str) -> None:
        with self._lock:
            data = self._load()
            if data.get(section, {}).pop(name, None) is not None:
                self._save(data)

    def get_plc_password(self, key: str) -> str | None:
        with self._lock:
            return self._load().get("plc_passwords", {}).get(key)

    def has_plc_password(self, key: str) -> bool:
        return self.get_plc_password(key) is not None

    def set_plc_password(self, key: str, password: str) -> None:
        with self._lock:
            data = self._load()
            data.setdefault("plc_passwords", {})[key] = password
            self._save(data)

    def delete_plc_password(self, key: str) -> None:
        with self._lock:
            data = self._load()
            if data.get("plc_passwords", {}).pop(key, None) is not None:
                self._save(data)
