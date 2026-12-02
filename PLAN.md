# Plan: Selvhelende SCADA-tjeneste (DRI-5) — 2026-12-02 — godkendt af Jan 2026-12-02 (Pi 4 ikke afgørende: målet er VM med rigeligt RAM)

Kilde: `docs/ANALYSE_2026-11-29.md` bølge 4, DRI-5 (fund D-09, D-18, P-22; kriterier F1, F4). Ingen nye afhængigheder.

## Nuværende tilstand (verificeret)

- `deploy/hypervisionplc-scada.service`: `Type=simple`, `Restart=always`, `RestartSec=3`. Der er ingen watchdog, intet hukommelsesloft og ingen `TimeoutStopSec`. En event-loop, der hænger (fx i et blokerende kald), bliver aldrig genstartet. Tjenesten svarer så ikke, men systemd ser den som kørende.
- `app/__main__.py`: `uvicorn.run(...)` kører uden `timeout_graceful_shutdown`. Åbne WebSockets kan få nedlukningen til at vente, til systemd sender SIGKILL efter 90 s, og så risikerer trend-flush og `db.close()` i lifespan at blive afbrudt.
- `HealthService.run_lag_probe` (`services/health.py:282`) måler loop-lag hvert 0,5 s. Det er det naturlige sted til et livstegn.
- `/api/health` (`api/routes.py:116`) melder altid "ok". Den tjekker hverken databasen eller loopet. OTA-hjælperens `.ok` hviler på den.
- LLM-tjenesten har `MemoryMax=6G` og `OOMScoreAdjust=500`. SCADA har ingen af delene, så OOM-killeren kan ramme SCADA før LLM'en.

## Design

1. **Watchdog** (`Type=notify`, `NotifyAccess=main`, `WatchdogSec=30`, `TimeoutStartSec=300`):
   - Ny lille modul `app/sdnotify.py` (stdlib `socket`, AF_UNIX datagram, også abstrakt `@`-adresse). Uden `NOTIFY_SOCKET` gør den ingenting, så tests, CI og dev er uændrede.
   - `READY=1` sendes, når lifespan-opstarten er færdig. `STOPPING=1` sendes ved nedlukning.
   - `WATCHDOG=1` sendes fra lag-proben højst hvert 10. sekund. Når loopet hænger, stopper pingene, og systemd genstarter tjenesten efter 30 s.
   - En død baggrundsopgave (trends, alarmer) giver **ikke** en genstart. Den logges og vises på Status. Det undgår genstart-løkker på grund af én fejlende del.
2. **Hukommelse**:
   - `MemoryHigh=1536M` (systemd begynder at presse hukommelsen tilbage), `MemoryMax=2G` (hårdt loft, så tjenesten bliver dræbt og genstartet), `OOMScoreAdjust=-200`. Ved mangel på RAM rammes LLM'en (+500) først.
   - Processens RSS (fra `/proc/self/status`) tilføjes til `/api/health/details` og Status, så loftet kan efterprøves på demoen. Værdien måles efter første deploy, og loftet justeres i en senere build, hvis det er nødvendigt.
3. **Genstart uden at give op**:
   - `StartLimitIntervalSec=0` (systemd opgiver aldrig).
   - Voksende ventetid mellem forsøg: `RestartSec=3`, `RestartSteps=5`, `RestartMaxDelaySec=60` (systemd ≥ 254; Debian 13 har 257).
   - En SCADA skal blive ved med at forsøge. Ventetiden forhindrer, at en fejlløkke fylder journalen.
4. **Pæn nedlukning**:
   - `timeout_graceful_shutdown=10` i uvicorn: åbne forbindelser lukkes efter 10 s.
   - `TimeoutStopSec=45`: lifespan kan bruge op til 20 s på at afbryde en LLM-hentning og skal derefter nå at gemme trends og lukke databasen.
5. **Dyb health**: `GET /api/health?deep=1` (offentlig ligesom i dag, men uden detaljer i svaret):
   - Tjekker `SELECT 1` på `scada.db` og `trends.db`, at loop-laget er under 1 s, og at de kritiske baggrundsopgaver (trends, alarmer, lag-probe) lever.
   - Er alt i orden, svarer den 200 `{"status":"ok", …}`. Ellers svarer den 503 `{"status":"degraded","failed":["db",…]}` med kun koder, ingen fejltekster.
   - Uden `deep` er svaret uændret.
   - En PLC, der ikke svarer, tæller **ikke** med. Det er ikke serverens fejl og må ikke udløse tilbagerulning.
   - `apply-update.sh` og `install.sh` bruger `?deep=1` i godkendelsen. Den gamle version ignorerer parameteren, så tilbagerulning til den virker stadig.

## Trin og filer

1. `backend/app/sdnotify.py` (ny), `backend/app/__main__.py`, `backend/app/main.py` (READY/STOPPING, opgavehåndtag til deep-tjek), `backend/app/services/health.py` (watchdog-ping i proben, RSS, `deep_check`), `backend/app/api/routes.py` (`?deep=1`).
2. `deploy/hypervisionplc-scada.service` (punkt 1–4), `deploy/apply-update.sh` og `deploy/install.sh` (`?deep=1`). Unit-filen installeres allerede af `install.sh` ved hver opdatering; det tjekkes.
3. Tests:
   - sdnotify mod en rigtig AF_UNIX-socket (på Linux i CI; springes over på Windows).
   - Ping-interval og at ping stopper, når loopet står.
   - `deep` med død opgave og databasefejl giver 503.
   - Svaret uden `deep` er uændret.
4. Doku: FEATURES (DRI-5), CHANGELOG, RELEASE_NOTES, manual `13-system.md` (Status: hukommelse; genstart), `PLATFORM_OG_KRAV.md` (hukommelsesloft), `docs/KATASTROFEOEVELSE.md` hvis relevant.
5. `reviewer` (opus, high: driftssikkerhed og OTA-godkendelse), derefter release som MINOR (v6.31.0) og deploy til demoen. På demoen verificeres `systemctl show` (Type, WatchdogUSec, MemoryMax) via OTA-loggen eller status. Dette bliver også første opdatering, som den nye hjælper fra v6.30.0 kører.

## Risici

- **`Type=notify` uden READY** (fx et undtagelsesspor før `yield`): systemd dræber tjenesten efter `TimeoutStartSec=300` og genstarter den. Det er det samme som i dag, bare langsommere opdaget. En lang migrering på en Pi 4 skal nå at blive færdig inden for 300 s; OTA-hjælperen venter 240 s.
- **Falsk watchdog-genstart**: et legitimt blokerende kald over 30 s på loopet, fx en stor backup. Det ville allerede i dag være en fejl (P-22), men nu bliver det synligt som en genstart. Det mindskes ved at loggen ved genstart viser seneste lag, og ved at loop-lag over 5 s logges som fejl.
- **MemoryMax uden måling**: 2 GB er et skøn. Hvis tjenesten bruger mere, bliver den dræbt i en løkke. Derfor kommer RSS med på Status, og demoen tjekkes efter deploy.
- **OTA-testen i CI** kører uden systemd (stub). Watchdog og notify kan derfor først efterprøves på demoen.
