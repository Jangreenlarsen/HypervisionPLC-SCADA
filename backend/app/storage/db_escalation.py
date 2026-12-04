"""Database-metoder: eskalering af notifikationer for ikke-kvitterede alarmer (NY-4). Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
from typing import Any



class EscalationMixin:
    # -- eskalering af notifikationer (NY-4): idempotens pr. (alarm-forekomst = key + raised_at, trin). status: sent (reserveret/sendt),
    #    failed (afsendelsen mislykkedes — må prøves igen), skipped (sprunget over, fordi et højere trin forfaldt samtidig).
    def claim_escalation(self, key: str, raised_at: float, step: int, sent_at: float, batch: str, targets: str) -> bool:
        """Reserver (forekomst, trin). True kun første gang — en genstart eller et dobbelt tick sender aldrig trinnet igen."""
        return self._execute("INSERT OR IGNORE INTO alarm_escalations(key, raised_at, step, sent_at, batch, targets) VALUES (?,?,?,?,?,?)",
                             (key, raised_at, step, sent_at, batch, targets)) > 0

    def claim_escalation_retry(self, key: str, raised_at: float, step: int, now: float, batch: str, targets: str,
                               max_attempts: int, min_gap_s: float) -> bool:
        """Tag et mislykket trin igen: kun hvis det har færre end `max_attempts` forsøg og forrige forsøg er mindst `min_gap_s` gammelt."""
        return self._execute(
            "UPDATE alarm_escalations SET status = 'sent', attempts = attempts + 1, sent_at = ?, batch = ?, targets = ? "
            "WHERE key = ? AND raised_at = ? AND step = ? AND status = 'failed' AND attempts < ? AND sent_at <= ?",
            (now, batch, targets, key, raised_at, step, max_attempts, now - min_gap_s)) > 0

    def escalation_done(self, key: str, raised_at: float, step: int) -> list[str]:
        """Kanalerne (webhook/email), trinnet allerede er leveret til — et genforsøg sender kun til de øvrige."""
        rows = self._query("SELECT done FROM alarm_escalations WHERE key = ? AND raised_at = ? AND step = ?", (key, raised_at, step))
        return list(json.loads(rows[0]["done"] or "[]")) if rows else []

    def add_escalation_done(self, key: str, raised_at: float, step: int, channel: str) -> int:
        """Registrér straks, at en kanal har leveret trinnet (uden statusskift) — så en annullering eller et nedbrud midt i afsendelsen
        ikke får kanalen til at sende den igen ved genforsøget."""
        merged = sorted(set(self.escalation_done(key, raised_at, step)) | {channel})
        return self._execute("UPDATE alarm_escalations SET done = ? WHERE key = ? AND raised_at = ? AND step = ? AND status = 'sent'",
                             (json.dumps(merged), key, raised_at, step))

    def finish_escalation(self, key: str, raised_at: float, step: int, done: list[str], status: str) -> int:
        """Afsendelsens udfald: `done` lægges til de leverede kanaler; status sent (alle igennem), failed (mangler, prøves igen) eller
        skipped (alarmen var ikke længere ukvitteret). Rører kun en række, der er reserveret til afsendelse (status sent)."""
        merged = sorted(set(self.escalation_done(key, raised_at, step)) | set(done))
        return self._execute("UPDATE alarm_escalations SET status = ?, done = ? WHERE key = ? AND raised_at = ? AND step = ? AND status = 'sent'",
                             (status, json.dumps(merged), key, raised_at, step))

    def skip_escalation(self, key: str, raised_at: float, step: int, now: float) -> None:
        """Reserver et lavere trin uden afsendelse (et højere trin blev sendt i stedet). Et mislykket trin sættes til sprunget over."""
        self._execute("INSERT INTO alarm_escalations(key, raised_at, step, sent_at, status) VALUES (?,?,?,?, 'skipped') "
                      "ON CONFLICT(key, raised_at, step) DO UPDATE SET status = 'skipped' WHERE status = 'failed'",
                      (key, raised_at, step, now))

    def list_escalations(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM alarm_escalations ORDER BY sent_at")

    def record_escalation_send(self, ts: float, batch: str) -> None:
        """Én udsendt eskaleringsbesked i sendelogget, som loftet pr. time tælles på (uafhængigt af alarmernes rækker)."""
        self._execute("INSERT INTO escalation_sends(ts, batch) VALUES (?, ?)", (ts, batch))

    def count_escalation_sends(self, since: float) -> int:
        rows = self._query("SELECT COUNT(*) AS n FROM escalation_sends WHERE ts >= ?", (since,))
        return int(rows[0]["n"]) if rows else 0

    def prune_escalation_sends(self, before: float) -> int:
        return self._execute("DELETE FROM escalation_sends WHERE ts < ?", (before,))

    def mark_escalation_cleared(self, key: str, raised_at: float, info: str) -> int:
        """Alarmen er ophørt: de sendte trin venter på en "ophørt"-besked (cleared 1). `info`: alarmens tekst som JSON."""
        return self._execute("UPDATE alarm_escalations SET cleared = 1, info = ? WHERE key = ? AND raised_at = ? AND cleared = 0",
                             (info, key, raised_at))

    def claim_escalation_clear(self, key: str, raised_at: float) -> bool:
        return self._execute("UPDATE alarm_escalations SET cleared = 2 WHERE key = ? AND raised_at = ? AND cleared = 1", (key, raised_at)) > 0

    def delete_escalations(self, key: str, raised_at: float) -> int:
        return self._execute("DELETE FROM alarm_escalations WHERE key = ? AND raised_at = ?", (key, raised_at))
