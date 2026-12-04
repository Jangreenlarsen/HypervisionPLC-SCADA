"""Prometheus-eksponering (lag 3): `render()` laver tekstformatet (0.0.4) ud fra `HealthService.details()`.

Håndskrevet (ingen afhængighed). Indeholder KUN systemtal og PLC-nøgler som label — aldrig tag-værdier, tag- eller
tegningsnavne, brugere eller hemmeligheder. Adgang styres af `api/metrics.py` (scrape-token).
"""

from __future__ import annotations

import math
from typing import Any

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
LEVEL_VALUE = {"ok": 0, "warn": 1, "error": 2}


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _num(value: Any) -> str | None:
    """Tal → tekst; bool → 0/1; None/NaN/uendelig/ikke-tal → None (målingen udelades i stedet for at give ugyldig tekst)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return repr(value) if isinstance(value, float) else str(value)
    return None


class _Exposition:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def metric(self, name: str, kind: str, help_: str, samples: list[tuple[dict[str, str], Any]]) -> None:
        rows = []
        for labels, value in samples:
            text = _num(value)
            if text is None:
                continue
            label = "{" + ",".join(f'{k}="{_escape(str(v))}"' for k, v in labels.items()) + "}" if labels else ""
            rows.append(f"{name}{label} {text}")
        if not rows:
            return   # en måling uden værdier (fx CPU-temperatur på en VM) udelades helt
        self.lines += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}", *rows]

    def gauge(self, name: str, help_: str, value: Any, labels: dict[str, str] | None = None) -> None:
        self.metric(name, "gauge", help_, [(labels or {}, value)])

    def counter(self, name: str, help_: str, value: Any, labels: dict[str, str] | None = None) -> None:
        self.metric(name, "counter", help_, [(labels or {}, value)])

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def render(d: dict[str, Any], auth_failures: int = 0) -> str:
    x = _Exposition()
    v = d.get("version", {})
    x.gauge("scada_build_info", "Installeret version (værdien er altid 1)", 1,
            {"version": str(v.get("version", "")), "build": str(v.get("build", ""))})
    x.gauge("scada_up", "SCADA-serveren svarer", 1)
    x.gauge("scada_uptime_seconds", "Sekunder siden serveren startede", d.get("uptime_s"))
    x.gauge("scada_health_level", "Samlet helbred: 0 ok, 1 opmærksomhed, 2 fejl", LEVEL_VALUE.get(d.get("level", "ok")))
    x.metric("scada_health_problems", "gauge", "Antal aktuelle problemer pr. niveau",
             [({"level": lv}, sum(1 for p in d.get("problems", []) if p["level"] == lv)) for lv in ("warn", "error")])

    fl = d.get("flow") or {}
    if fl:        # PERF-5: flowberegningen — tid og grænser
        x.counter("scada_flow_runs_total", "Flowberegninger siden start", fl.get("runs"))
        x.gauge("scada_flow_last_seconds", "Sidste flowberegnings varighed", None if fl.get("last_ms") is None else fl["last_ms"] / 1000)
        x.gauge("scada_flow_max_seconds", "Længste flowberegning siden start", None if fl.get("max_ms") is None else fl["max_ms"] / 1000)
        x.counter("scada_flow_over_limit_total", "Tegninger sprunget over, fordi de er over grænsen for live-flow (elementer/pumper)",
                  fl.get("over_limit"))
        x.counter("scada_flow_over_budget_total", "Flowberegninger afbrudt, fordi de tog længere end tidsgrænsen", fl.get("over_budget"))
        x.gauge("scada_flow_limited_drawings", "Tegninger uden live-flow lige nu pga. grænserne", len(fl.get("limited") or {}))

    loop = d.get("loop", {})
    x.gauge("scada_event_loop_lag_seconds", "Event-loop-lag lige nu (tid serveren var optaget uden at kunne svare)", loop.get("lag_last_s"))
    x.gauge("scada_event_loop_lag_max_seconds", "Største event-loop-lag seneste minut", loop.get("lag_max_s"))
    db = d.get("db", {})
    x.gauge("scada_db_up", "Databasen svarer", db.get("ok"))
    x.gauge("scada_db_latency_seconds", "Svartid for en simpel databaseforespørgsel", db.get("latency_s"))
    x.gauge("scada_ws_clients", "Åbne live-forbindelser (WebSocket)", d.get("ws_clients"))
    x.metric("scada_ws_rejected_total", "counter", "Afviste live-forbindelser siden start (fremmed origin, for mange pr. bruger, for hurtige subscribe)",
             [({"reason": r}, n) for r, n in sorted((d.get("ws_rejected") or {}).items())])
    alarms = d.get("alarms", {})
    x.gauge("scada_alarms_active", "Aktive alarmer", alarms.get("active"))
    x.gauge("scada_alarms_unacked", "Ukvitterede alarmer", alarms.get("unacked"))
    x.gauge("scada_alarms_high", "Aktive alarmer med høj prioritet", alarms.get("high"))
    x.gauge("scada_alarms_shelved", "Udsatte alarme (skjult for operatørerne indtil udsættelsen udløber)", alarms.get("shelved"))
    kpi = d.get("alarm_kpi") or {}
    x.gauge("scada_alarm_rate_10min", "Nye alarmer pr. 10 minutter (gennemsnit seneste time; EEMUA 191: højst ca. 1-2)", kpi.get("rate_1h"))
    x.gauge("scada_alarm_rate_10min_24h", "Nye alarmer pr. 10 minutter (gennemsnit seneste døgn)", kpi.get("rate_24h"))
    x.gauge("scada_alarm_peak_10min_24h", "Flest nye alarmer i ét 10-minutters interval seneste døgn (EEMUA 191: over 10 er overbelastning)",
            kpi.get("peak_10min_24h"))
    x.gauge("scada_alarms_standing", "Stående alarmer (aktive i mere end 24 timer)", kpi.get("standing"))
    ev = d.get("alarm_eval") or {}
    x.gauge("scada_alarm_eval_seconds", "Varighed af den seneste alarmevaluering", ev.get("last_s"))
    x.gauge("scada_alarm_eval_max_seconds", "Største varighed af en alarmevaluering seneste minut", ev.get("max_s"))
    x.counter("scada_alarm_eval_total", "Alarmevalueringer siden start", ev.get("count"))
    x.counter("scada_alarm_eval_slow_total", "Alarmevalueringer over 200 ms siden start", ev.get("slow"))
    x.counter("scada_alarm_eval_rollbacks_total", "Tilbagerullede alarmskrivninger siden start (en alarm eller hele evalueringen)", ev.get("rollbacks"))

    plcs = [p for p in d.get("plcs", []) if p.get("enabled")]
    per = lambda field: [({"plc": p["key"]}, p.get(field)) for p in plcs]  # noqa: E731
    x.metric("scada_plc_up", "gauge", "PLC'en svarer (1) eller er tabt/ikke startet (0)",
             [({"plc": p["key"]}, p["state"] == "ok") for p in plcs])
    x.metric("scada_plc_partial_failures", "gauge", "Antal kald/områder der fejler, mens PLC'en ellers svarer",
             [({"plc": p["key"]}, len(p.get("partial") or [])) for p in plcs])
    x.metric("scada_plc_last_ok_age_seconds", "gauge", "Sekunder siden PLC'en sidst svarede", per("last_ok_age_s"))
    x.metric("scada_plc_request_rate", "gauge", "Kald pr. sekund SCADA sender til PLC'en (seneste minut; loft 5)", per("request_rate"))
    x.metric("scada_plc_requests_total", "counter", "Kald sendt til PLC'en siden start", per("request_count"))
    x.metric("scada_plc_rate_limited_total", "counter", "Gange PLC'en har afvist kald (429) siden start", per("throttled"))
    x.metric("scada_plc_poll_cycles_total", "counter", "Gennemførte poll-runder siden start", per("cycles"))
    x.metric("scada_plc_poll_errors_total", "counter", "Poll-runder med fejl siden start", per("errors"))

    rl = d.get("remote_lock") or {}
    if rl:        # NY-12: lokal/fjern-spærring
        locked = {p["plc"] for p in rl.get("locked_plcs", [])}
        x.metric("scada_remote_lock_active", "gauge", "Fjernbetjening er spærret for PLC'en (1) eller tilladt (0): manuelt, for alle eller via lokal-signal",
                 [({"plc": p["key"]}, p["key"] in locked) for p in plcs])
        x.counter("scada_remote_lock_rejected_total", "Skrivninger afvist, fordi fjernbetjening er spærret (siden start)", rl.get("rejected"))
        x.counter("scada_remote_lock_schedule_skipped_total", "Ugeprogram-mål sprunget over, fordi fjernbetjening er spærret (siden start)",
                  rl.get("schedule_skipped"))

    rp = d.get("reports") or {}
    x.counter("scada_reports_total", "Beregnede rapporter (Rapporter) siden start", rp.get("runs"))
    x.counter("scada_reports_rejected_total", "Afviste rapporter (loft, ugyldigt valg) siden start", rp.get("rejected"))
    x.counter("scada_reports_busy_total", "Rapporter afvist fordi to allerede beregnes, siden start", rp.get("busy"))
    x.gauge("scada_reports_last_seconds", "Regnetid for den seneste rapport", rp.get("last_s"))
    t = d.get("trends", {})
    x.counter("scada_trend_rows_written_total", "Trend-rækker skrevet siden start", t.get("rows"))
    x.counter("scada_trend_flushes_total", "Trend-skrivninger til disk siden start", t.get("flushes"))
    x.gauge("scada_trend_db_bytes", "Trend-databasens størrelse", t.get("db_bytes"))
    ru = t.get("rollup") or {}
    x.gauge("scada_trend_rollup_lag_seconds", "Rå trend-historik, der endnu ikke er rullet op (største rest i sekunder, 0 = à jour)", ru.get("lag_s"))
    x.gauge("scada_trend_rollup_last_ok_timestamp_seconds", "Seneste vellykkede nedsampling (Unix-tid)", ru.get("last_ok"))
    x.counter("scada_trend_rollup_runs_total", "Nedsamplings-kørsler siden start", ru.get("runs"))
    x.counter("scada_trend_rollup_errors_total", "Fejlede nedsamplings-kørsler siden start", ru.get("errors"))
    x.gauge("scada_trend_rollup_max_tx_seconds", "Længste skrivetransaktion under nedsampling siden start", ru.get("max_tx_s"))
    x.metric("scada_trend_rollup_rows", "gauge", "Rækker i rollup-tabellerne",
             [({"tier": "10m"}, ru.get("rows_10m")), ({"tier": "1h"}, ru.get("rows_1h"))])
    x.metric("scada_trend_rollup_bytes", "gauge", "Rollup-tabellernes størrelse på disken",
             [({"tier": "10m"}, ru.get("bytes_10m")), ({"tier": "1h"}, ru.get("bytes_1h"))])
    b = d.get("backup", {})
    x.gauge("scada_last_backup_age_seconds", "Sekunder siden seneste automatiske backup", b.get("last_age_s"))
    x.gauge("scada_backups_stored", "Gemte automatiske backups", b.get("count"))
    x.gauge("scada_last_dr_copy_age_seconds", "Sekunder siden seneste katastrofekopi (database med brugere) på maskinen", b.get("dr_age_s"))
    x.gauge("scada_last_dr_copy_bytes", "Størrelse på den seneste katastrofekopi (komprimeret)", b.get("dr_bytes"))
    dr = d.get("backup_dr") or {}
    x.gauge("scada_dr_backup_targets", "Aktiverede backup-destinationer, der får katastrofekopien", dr.get("targets"))
    x.gauge("scada_dr_backup_sent_age_seconds", "Sekunder siden katastrofekopien sidst blev sendt til en destination (siden opstart, hvis den ikke er sendt endnu)", dr.get("age_s"))

    x.gauge("scada_backup_space_problem", "En backup blev sprunget over, fordi der ikke var plads (1)", 1 if d.get("backup_space") else 0)
    cl = d.get("cleanup") or {}
    x.gauge("scada_cleanup_last_timestamp_seconds", "Seneste oprydning (halvfærdige filer, tegningsversioner) (Unix-tid)", cl.get("at"))
    x.gauge("scada_cleanup_last_freed_bytes", "Plads frigjort ved seneste oprydning", cl.get("freed_bytes"))
    lt = d.get("log_throttle") or {}
    x.counter("scada_repeated_errors_total", "Gentagelige fejl (løkker) siden start", lt.get("errors"))
    x.counter("scada_log_suppressed_total", "Gentagne fejl, der ikke blev skrevet til loggen (begrænset til én pr. 10 min)", lt.get("suppressed"))
    x.gauge("scada_repeated_errors_active", "Fejl der gentager sig lige nu (nøgler i fejl)", lt.get("failing"))

    un = d.get("units") or {}
    sc = un.get("scada") or {}
    x.gauge("scada_service_restarts", "Automatiske genstarter af SCADA-tjenesten siden sidste manuelle start (systemd NRestarts) — et OOM-drab efterfulgt af en automatisk genstart ses her, for systemd nulstiller Result=oom-kill ved næste start", sc.get("restarts"))
    llm = un.get("llm") or {}
    x.gauge("scada_llm_unit_restarts", "Automatiske genstarter af LLM-tjenesten siden sidste manuelle start", llm.get("restarts"))
    x.gauge("scada_llm_memory_bytes", "LLM-tjenestens hukommelse (cgroup)", llm.get("mem_current"))
    x.gauge("scada_llm_memory_peak_bytes", "LLM-tjenestens højeste hukommelsesforbrug (cgroup)", llm.get("mem_peak"))
    x.gauge("scada_llm_memory_max_bytes", "LLM-tjenestens hukommelsesloft (MemoryMax)", llm.get("mem_max"))
    x.gauge("scada_llm_oom_kills", "Processer i LLM-tjenesten dræbt af hukommelsesloftet, siden den startede (nulstilles, når tjenesten starter igen; se scada_llm_unit_restarts)", llm.get("oom_kills"))
    x.gauge("scada_systemd_failed_units", "Fejlede systemd-enheder blandt SCADA's egne (undtagen LLM-tjenesten)",
            None if "failed" not in un else len(un["failed"]))
    pr = d.get("process") or {}
    x.gauge("scada_process_oom_kills", "Processer i SCADA-tjenestens cgroup dræbt af hukommelsesloftet, siden den startede", pr.get("oom_kills"))
    x.metric("scada_mount_free_bytes", "gauge", "Ledig plads pr. disk SCADA skriver til (data undtaget, se scada_disk_free_bytes)",
             [({"mount": m["label"]}, m["free"]) for m in d.get("mounts") or []])
    x.metric("scada_mount_total_bytes", "gauge", "Størrelse pr. disk SCADA skriver til",
             [({"mount": m["label"]}, m["total"]) for m in d.get("mounts") or []])
    dbf = d.get("db_files") or {}
    x.metric("scada_db_file_bytes", "gauge", "Databasefilens størrelse (config = scada.db, trends = trends.db)",
             [({"db": k}, v.get("bytes")) for k, v in dbf.items()])
    x.metric("scada_db_wal_bytes", "gauge", "Størrelsen af databasens skrivelog (WAL); vokser den uden grænse, kan SQLite ikke tømme den",
             [({"db": k}, v.get("wal_bytes")) for k, v in dbf.items()])

    disk = d.get("disk") or {}
    x.gauge("scada_disk_free_bytes", "Ledig plads på datadisken", disk.get("free"))
    x.gauge("scada_disk_total_bytes", "Datadiskens størrelse", disk.get("total"))
    h = d.get("host", {})
    x.gauge("scada_host_mem_available_bytes", "Ledig hukommelse", h.get("mem_available"))
    x.gauge("scada_host_mem_total_bytes", "Hukommelse i alt", h.get("mem_total"))
    x.gauge("scada_host_load1", "Belastning (1 minut)", (h.get("load") or [None])[0])
    x.gauge("scada_host_cpu_temp_celsius", "CPU-temperatur", h.get("cpu_temp_c"))
    thr = h.get("throttled")
    x.gauge("scada_host_throttled", "Raspberry Pi er undervolted/throttlet lige nu", None if thr is None else bool(thr["now"]))
    x.gauge("scada_host_throttled_since_boot", "Raspberry Pi har været undervolted/throttlet siden opstart",
            None if thr is None else bool(thr["past"]))

    tls = d.get("tls") or {}
    x.gauge("scada_tls_cert_expiry_seconds", "Sekunder til nginx' certifikat udløber (negativ = udløbet)",
            None if "not_after_ts" not in tls else tls["not_after_ts"] - d.get("now", 0))
    x.gauge("scada_tls_cert_self_signed", "Certifikatet er selvsigneret (1) eller fra en udsteder (0)", tls.get("self_signed"))
    ig = d.get("integration") or {}
    x.gauge("scada_integration_keys", "Antal API-nøgler til integrationer", ig.get("keys"))
    pk = ig.get("per_key") or {}
    x.metric("scada_integration_requests_total", "counter", "Godkendte kald pr. API-nøgle siden start", [({"key": k}, v["requests"]) for k, v in pk.items()])
    x.metric("scada_integration_errors_total", "counter", "Kald med fejl (4xx) pr. API-nøgle", [({"key": k}, v["errors"]) for k, v in pk.items()])
    x.metric("scada_integration_rate_limited_total", "counter", "Kald afvist af hastighedsgrænsen pr. API-nøgle", [({"key": k}, v["rate_limited"]) for k, v in pk.items()])
    x.gauge("scada_integration_streams", "Åbne SSE-strømme til integrationer", ig.get("streams"))
    x.metric("scada_integration_stream_events_total", "counter", "Hændelser sendt på SSE-strømme pr. API-nøgle", [({"key": k}, v.get("stream_events")) for k, v in pk.items()])
    x.counter("scada_integration_auth_failures_total", "Afviste integrationskald (forkert/manglende/udløbet nøgle, forbudt IP)", ig.get("auth_failures"))
    n = d.get("notifications") or {}
    x.metric("scada_notifications_sent_total", "counter", "Afsendte notifikationer siden start pr. kanal",
             [({"channel": c}, v) for c, v in (n.get("sent") or {}).items()])
    x.metric("scada_notifications_failed_total", "counter", "Notifikationer der ikke kunne sendes (efter forsøg igen) pr. kanal",
             [({"channel": c}, v) for c, v in (n.get("failed") or {}).items()])
    x.counter("scada_notifications_dropped_total", "Notifikationer kasseret, fordi køen var fuld", n.get("dropped"))
    es = d.get("escalation") or {}
    x.counter("scada_escalation_alarms_total", "Ikke-kvitterede alarme eskaleret (alarm x trin) siden start", es.get("alarms"))
    x.counter("scada_escalation_messages_total", "Eskaleringsbeskeder sendt siden start (flere alarme i samme trin = én besked)", es.get("messages"))
    x.counter("scada_escalation_failed_total", "Eskaleringsbeskeder der ikke kunne sendes (efter forsøg igen)", es.get("failed"))
    x.counter("scada_escalation_deferred_total", "Tick hvor loftet pr. time holdt eskaleringer tilbage", es.get("deferred"))
    x.counter("scada_escalation_clears_total", "Ophørt-beskeder efter eskalering sendt siden start", es.get("clears"))
    x.counter("scada_escalation_cancelled_total", "Eskaleringsafsendelser afbrudt af nedlukning (prøves igen efter genstart)", es.get("cancelled"))
    x.gauge("scada_escalation_waiting", "Ukvitterede alarme med et eskaleringstrin tilbage", es.get("waiting"))
    ta = d.get("tls_admin") or {}
    x.metric("scada_tls_operations_total", "counter", "Certifikat-handlinger fra System › Certifikater pr. handling og resultat",
             [({"action": k.split("|")[0], "result": k.split("|")[1]}, v) for k, v in (ta.get("ops") or {}).items()])
    bk = d.get("backup_targets") or {}
    x.metric("scada_backup_runs_total", "counter", "Backup-kørsler siden start pr. resultat (ok/partial/error)",
             [({"result": r}, v) for r, v in (bk.get("runs") or {}).items()])
    x.metric("scada_backup_upload_total", "counter", "Afsendelser til backup-destinationer pr. destination og resultat",
             [({"target": t, "result": r}, v) for t, rv in (bk.get("uploads") or {}).items() for r, v in rv.items()])
    x.metric("scada_backup_last_success_timestamp_seconds", "gauge", "Seneste vellykkede afsendelse pr. backup-destination (Unix-tid)",
             [({"target": t}, v) for t, v in (bk.get("last_success") or {}).items()])
    x.metric("scada_backup_target_failing", "gauge", "Backup-destinationen er fejlet flere gange i træk (1)",
             [({"target": t}, v) for t, v in (bk.get("failing") or {}).items()])
    bc = d.get("bindings_cache") or {}
    if bc:
        x.counter("scada_bindings_cache_hits_total", "Tegningernes effektive bindinger hentet fra den gemte beregning", bc.get("hits"))
        x.counter("scada_bindings_cache_misses_total", "Tegningernes effektive bindinger beregnet forfra (tegning eller opsætning ændret)",
                  bc.get("misses"))
    asst = d.get("assist") or {}
    if asst:
        x.counter("scada_assist_asks_total", "Spørgsmål til LLM-hjælperen (hjælper-panelet) siden start", asst.get("asks"))
        x.counter("scada_assist_requests_total", "Kald til LLM-hjælperen siden start", asst.get("requests"))
        x.counter("scada_assist_errors_total", "Fejlede kald til LLM-hjælperen siden start", asst.get("errors"))
        x.gauge("scada_assist_busy", "LLM-hjælperen arbejder lige nu (1)", asst.get("busy"))
        x.gauge("scada_assist_waiting", "Kald der venter på LLM-hjælperen", asst.get("waiting"))
        x.gauge("scada_assist_warm", "LLM-hjælperens model er varmet op og klar (1)", asst.get("warm"))
        x.counter("scada_assist_warmups_total", "Opvarmninger af LLM-hjælperens model siden start", asst.get("warmups"))
        x.gauge("scada_assist_last_seconds", "Svartid for seneste kald til LLM-hjælperen", (asst.get("last_ms") or 0) / 1000)
    tm = d.get("time") or {}
    ts_ = d.get("time_server") or {}
    fresh = bool(ts_.get("fresh"))
    trk = ts_.get("tracking") or {}
    if fresh:
        x.gauge("scada_time_chrony_synced", "Maskinens tidsserver (chrony) er synkroniseret med en kilde", trk.get("synced"))
        x.gauge("scada_time_chrony_stratum", "Maskinens stratum (chrony)", trk.get("stratum"))
        x.gauge("scada_time_chrony_offset_seconds", "Maskinens uret minus tidskilden (chrony, sekunder; + = uret er foran)", trk.get("offset_s"))
        x.gauge("scada_time_serving", "SCADA tilbyder tid til anlægsnettet (chrony har en allow-regel)", ts_.get("serving"))
        x.gauge("scada_time_clients", "Klienter, der har hentet tid fra SCADA (chrony clients)", ts_.get("clients"))
    clk = tm.get("clock") or {}
    x.gauge("scada_time_synced_once", "Maskinens ur har været synkroniseret siden SCADA startede", clk.get("synced_once"))
    plcs_t = tm.get("plcs") or []
    x.metric("scada_plc_time_synced", "gauge", "PLC'ens ur er synkroniseret (NTP)", [({"plc": p["key"]}, p.get("synced")) for p in plcs_t])
    x.metric("scada_plc_time_offset_seconds", "gauge", "PLC'ens ur minus SCADA'ens (sekunder; + = PLC'en er foran; opløsning ca. 1 s)",
             [({"plc": p["key"]}, p.get("offset_s")) for p in plcs_t])
    x.metric("scada_plc_time_checked_timestamp_seconds", "gauge", "Seneste måling af PLC'ens ur (Unix-tid)", [({"plc": p["key"]}, p.get("checked_at")) for p in plcs_t])
    x.gauge("scada_notification_queue", "Notifikationer der venter på at blive sendt", n.get("queued"))
    x.counter("scada_metrics_auth_failures_total", "Afviste forsøg på at hente /metrics (forkert eller manglende token)", auth_failures)
    return x.text()
