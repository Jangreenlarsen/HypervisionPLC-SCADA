"""Database-metoder: transaktioner og savepoints (PERF-1, R3). Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from .db_common import log, TransactionLost


class TransactionMixin:
    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Alle skrivninger i blokken i ÉN transaktion (`BEGIN IMMEDIATE` … `COMMIT`; ved en undtagelse `ROLLBACK`). Holder
        skrivelåsen hele vejen, så ingen anden tråd ser en halv tilstand; metoderne på `Database` kan kaldes frit inde i
        blokken (RLock). Indlejret brug går ind i den yderste transaktion. Kalderen skal selv bringe tilstanden i hukommelsen
        i takt med databasen, hvis en undtagelse ruller skrivningerne tilbage."""
        with self._lock:
            if self._tx_depth:
                self._tx_depth += 1
                try:
                    yield
                finally:
                    self._tx_depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield
                self._conn.execute("COMMIT")
            except BaseException:
                self._invalidate()
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            finally:
                self._tx_depth = 0
                self._sp.clear()

    def in_transaction(self) -> bool:
        """Står forbindelsen i en åben transaktion? Falsk midt i `transaction()` betyder, at SQLite selv har rullet den tilbage."""
        return self._conn.in_transaction

    def _lost(self) -> bool:
        return self._tx_depth > 0 and not self._conn.in_transaction

    def _lose(self, why: BaseException | None = None) -> TransactionLost:
        """Den yderste transaktion er væk: glem savepoints, ugyldiggør kataloget og giv den fejl, kalderen skal kaste."""
        self._sp.clear()
        self._invalidate()
        err = TransactionLost("Databasen rullede transaktionen tilbage (fx fuld disk eller I/O-fejl) — skrivningerne i den er tabt")
        err.__cause__ = why
        return err

    def _sp_push(self) -> None:
        if self._lost():     # ellers ville SAVEPOINT starte en ny transaktion, og de følgende RELEASE gemme den straks (autocommit)
            raise self._lose()
        name = f"sp{len(self._sp)}"
        self._conn.execute(f"SAVEPOINT {name}")
        self._sp.append(name)

    def _sp_release(self) -> None:
        self._conn.execute(f"RELEASE {self._sp[-1]}")
        self._sp.pop()

    def _sp_rollback(self) -> None:
        """Rul tilbage til (og frigiv) det yderste åbne savepoint. Kataloget ugyldiggøres: en rullet skrivning kan være læst."""
        name = self._sp[-1]
        self._invalidate()
        try:
            self._conn.execute(f"ROLLBACK TO {name}")
            self._conn.execute(f"RELEASE {name}")
        finally:
            self._sp.pop()

    def _begin(self, cur: sqlite3.Cursor) -> None:
        """Start en skrivning: `BEGIN IMMEDIATE`, eller — hvis tråden allerede er i `transaction()` — et SAVEPOINT (så
        metoden kan kaldes indeni uden at ødelægge den yderste transaktion). Parres med `_commit`/`_rollback`."""
        if self._nested():
            self._sp_push()
        else:
            cur.execute("BEGIN IMMEDIATE")

    def _commit(self, cur: sqlite3.Cursor) -> None:
        if self._nested():
            self._sp_release()
        else:
            cur.execute("COMMIT")

    def _rollback(self, cur: sqlite3.Cursor) -> None:
        if self._nested():
            if self._lost():
                raise self._lose()
            if self._sp:
                self._sp_rollback()
        else:
            self._invalidate()
            cur.execute("ROLLBACK")

    def _tx_open(self) -> bool:
        """Er en `_begin` fra denne tråd endnu ikke afsluttet?"""
        return bool(self._sp) if self._nested() else self._conn.in_transaction

    def _nested(self) -> bool:
        """Er tråden inde i `transaction()` eller `savepoint()`? Så er en skrivning et SAVEPOINT, ikke en ny transaktion."""
        return self._tx_depth > 0 or bool(self._sp)

    @contextmanager
    def savepoint(self) -> Iterator[None]:
        """Skrivningerne i blokken kan rulles tilbage hver for sig (SAVEPOINT) uden at røre resten af den omgivende
        `transaction()` (kun inde i en sådan; ellers RuntimeError): ved en undtagelse rulles blokkens skrivninger tilbage, og
        undtagelsen kastes videre (fejler selve tilbagerulningen, logges den, og den oprindelige fejl kastes). Har SQLite selv
        rullet hele transaktionen tilbage, kastes `TransactionLost` — og intet skrives før kalderen er begyndt forfra."""
        with self._lock:
            if not self._tx_depth:
                raise RuntimeError("savepoint() kan kun bruges inde i transaction()")
            self._sp_push()
            try:
                yield
            except BaseException as exc:
                if self._lost():
                    raise self._lose(exc) from exc
                try:
                    self._sp_rollback()
                except Exception:
                    log.exception("Tilbagerulning af savepoint fejlede — den oprindelige fejl kastes videre")
                raise
            else:
                if self._lost():
                    raise self._lose()
                self._sp_release()
