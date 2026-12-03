"""Hemmeligheder (PLC-adgangskoder) i en git-ignoreret JSON-fil — CLAUDE.md regel 6.

Værdier logges aldrig og returneres aldrig til en klient; API'et ser kun `has_password`.

Holdbarhed (DRI-7): hver skrivning er atomisk (tmp + fsync + omdøbning + fsync af mappen), og den forrige gode version gemmes som
`secrets.json.bak`. Er filen ved læsning ødelagt (ikke gyldig JSON, ikke et objekt af afsnit), kopieres den til
`secrets.json.corrupt-<tid>` (aldrig overskrevet eller slettet), og `.bak` bruges hvis den er gyldig; ellers startes med tomme
hemmeligheder. Begge dele meldes via `status()` til System › Status (`secrets_restored` / `secrets_corrupt`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from .. import safeio

log = logging.getLogger(__name__)


class SecretStore:
    def __init__(self, path: Path):
        self._path = path
        self._bak = path.with_name(path.name + ".bak")
        self._lock = threading.Lock()
        self._warned_bad: list[str] = []
        self._problem: dict[str, Any] | None = None     # sat når filen var ødelagt (DRI-7); vises på System › Status
        path.parent.mkdir(parents=True, exist_ok=True)
        try:                    # opdag en ødelagt fil allerede ved opstart (så Status viser den, før nogen beder om en hemmelighed)
            with self._lock:
                self._load()
        except RuntimeError as exc:
            log.error("%s", exc)

    def status(self) -> dict[str, Any] | None:
        """None = i orden. Ellers {"kind": "corrupt" | "restored", "quarantine": filnavn, "at": tid} — aldrig indhold."""
        with self._lock:
            return dict(self._problem) if self._problem else None

    def _parse(self, text: str) -> dict[str, dict[str, str]] | None:
        """Gyldigt indhold = et JSON-objekt. Afsnit, der ikke er objekter, ignoreres med en advarsel (de droppes ved næste gemning)
        i stedet for at hele filen kasseres. Alt andet (tomt, halvt, en liste, en streng) er ødelagt → None."""
        try:
            data = json.loads(text)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        bad = sorted(k for k, v in data.items() if not isinstance(v, dict))
        if bad and bad != self._warned_bad:        # én advarsel pr. ændring, ikke ved hver læsning
            self._warned_bad = bad
            log.warning("secrets.json: afsnit uden objekt ignoreres: %s", ", ".join(repr(k) for k in bad))
        return {k: v for k, v in data.items() if isinstance(v, dict)}

    def _read_bak(self) -> dict[str, dict[str, str]] | None:
        """None = ingen brugbar .bak (mangler eller har ugyldigt indhold). En I/O-fejl (rettigheder, EIO) er ikke det samme som 'mangler':
        den kaster RuntimeError, så intet flyttes eller overskrives."""
        try:
            return self._parse(self._bak.read_text(encoding="utf-8-sig"))
        except (FileNotFoundError, UnicodeDecodeError):
            return None
        except OSError as exc:
            raise RuntimeError(f"Kan ikke læse {self._bak}: {type(exc).__name__}") from None

    def _load(self) -> dict[str, dict[str, str]]:
        try:
            text = self._path.read_text(encoding="utf-8-sig")      # -sig: en UTF-8-BOM (fx fra Notepad) er ikke korruption
        except FileNotFoundError:
            return {}
        except UnicodeDecodeError:
            text = ""                      # ikke UTF-8 = ødelagt (behandles nedenfor)
        except OSError as exc:
            # Ikke-læsbar (rettigheder, I/O-fejl) er ikke det samme som ødelagt: intet flyttes eller overskrives.
            # Indholdet citeres bevidst ikke — filen indeholder hemmeligheder.
            raise RuntimeError(f"Kan ikke læse secrets-filen {self._path}: {type(exc).__name__}") from None
        data = self._parse(text)
        return data if data is not None else self._recover()

    def _quarantine_copy(self, dest: Path) -> None:
        """Den ødelagte fils bytes skrives holdbart (fsync) med 0600 fra start, aldrig over en eksisterende fil og uden at følge symlinks."""
        raw = self._path.read_bytes()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(dest, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            dest.unlink(missing_ok=True)
            raise

    def _recover(self) -> dict[str, dict[str, str]]:
        """Den ødelagte fil bevares som `.corrupt-<tid>` (0600, fsync) FØR hovedfilen overskrives, og erstattes af `.bak` (hvis gyldig)
        eller af tomme hemmeligheder."""
        stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1_000_000_000:09d}"
        quarantine = self._path.with_name(f"{self._path.name}.corrupt-{stamp}")
        restored = self._read_bak()        # kan kaste RuntimeError (I/O-fejl) — før noget røres
        data = restored if restored is not None else {}
        try:
            self._quarantine_copy(quarantine)
            safeio.write_text_durable(self._path, json.dumps(data, indent=2), mode=0o600)
        except OSError as exc:
            # Kan den ødelagte fil ikke sikres, rører vi den ikke (aldrig overskrive den eneste kopi)
            raise RuntimeError(f"Secrets-filen {self._path} er ødelagt og kunne ikke sikres/gendannes: {type(exc).__name__}") from None
        self._problem = {"kind": "restored" if restored is not None else "corrupt", "quarantine": quarantine.name, "at": time.time()}
        if restored is not None:
            log.warning("%s var ødelagt: gendannet fra %s (den ødelagte fil er gemt som %s)", self._path.name, self._bak.name, quarantine.name)
        else:
            log.error("%s var ødelagt og %s er ikke brugbar: starter uden hemmeligheder (PLC-adgangskoder m.m. skal sættes igen); "
                      "den ødelagte fil er gemt som %s", self._path.name, self._bak.name, quarantine.name)
        return data

    def _save(self, data: dict[str, dict[str, str]]) -> None:
        # Den forrige gode version gemmes som .bak først (DRI-7); en fejl dér blokerer ikke selve gemningen
        try:
            prev = self._path.read_text(encoding="utf-8-sig")
            if self._parse(prev) is not None:
                safeio.write_text_durable(self._bak, prev, mode=0o600)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.warning("Kunne ikke opdatere %s: %s", self._bak.name, type(exc).__name__)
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
