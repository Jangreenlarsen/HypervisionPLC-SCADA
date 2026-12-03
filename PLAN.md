# Plan: Bølge 5b ydelse — PERF-1, PERF-2 — 2026-12-03 — godkendt af Jan ("yes og resten af listen")

Kilde: `docs/ANALYSE_2026-11-29.md` (PERF-1 fund Q-03 ✔/P-12, PERF-2 fund P-11/Q-24; benchmark F6/F4). Ingen nye afhængigheder, ingen skemaændring. Én release (PATCH — ingen synlig funktion; MINOR hvis nye målinger på Status). Reviewer før commit (data-integritet: alarmtilstand og DB-transaktioner).

## Nuværende tilstand (verificeret af orkestratoren)
- `backend/app/services/alarms.py:167 run()` kalder `evaluate()` **synkront i event-loopet** ved hver byge af cache-ændringer og mindst hvert `tick_s` (1 s).
- `_evaluate` (:208) læser hver gang `db.list_tags()`, `db.list_plcs()`, `db.list_alarm_shelf()`; `publish()` (:311) læser `list_tags()` igen; `_shelf_visible`/`visible_keys`/`history` (:460, :541, :575) læser `list_tags()` for at finde PLC'er.
- For hvert tag gennemløbes **alle** `self.state.values()` (:216) for at finde tagets aktuelle H/L-niveauer → O(tags × alarmer).
- Hver ændring (`upsert_alarm_state`, events, shelf) er sin egen autocommit (`storage/db.py:353 isolation_level=None`), og hoveddatabasen har **ikke** `PRAGMA synchronous=NORMAL` (kun `trends_db.py:39`) → fsync pr. skrivning på SD-kort.
- `Database` har én forbindelse og én `threading.Lock` (`db.py:351-357`, `_query`/`_execute` :408-415). Tunge læsninger i tråde (alarmhistorik `api/alarms.py:165/190`, `list_alarm_events` :1495, audit-søgning, stats) holder låsen, og ethvert DB-kald fra event-loopet (fx login/`session_user`, alarmevaluering) venter imens.
- `TrendDB` (`trends_db.py:31-35`) har ligeledes én forbindelse + lås: `series`/`raw`/`stats`/`samples_with_prev` (læsning, kan vare sekunder ved store intervaller) blokerer `insert_many` (optagelsen) og `ping` (deep health).
- `Database.config_gen` (`db.py:360`, `_trace` :372) tælles op ved skrivning til CONFIG_TABLES (bl.a. `tags`) — kan bruges til cache-invalidering. `plcs` er ikke i CONFIG_TABLES.
- Event-loop-lag måles allerede (DRI-5: `health.py` loop_lag, `metrics.py:71` `scada_event_loop_lag_seconds`).

## PERF-1 — alarmevaluering
1. **Cache af tags og PLC'er** i `Database` eller AlarmService: genbrug listen så længe en generationstæller er uændret. Tilføj en `plcs_gen` (tælles i `_trace` ved skrivning til `plcs`, eller udvid mønstret) — bevar at en rettelse slår igennem straks (næste evaluering). Returnér ikke den interne liste, så kaldere kan mutere den (kopi eller tuple af dicts der ikke ændres — vælg det sikre).
2. **Indeks pr. tag i hukommelsen**: `tag → {kind: level}` for aktive H/L-alarmer, vedligeholdt hvor `self.state` ændres (eller bygget én gang pr. evaluering i O(alarmer)) — ikke O(tags × alarmer).
3. **Én transaktion pr. evaluering**: alle skrivninger i én `_evaluate` samles i én `BEGIN … COMMIT` (en `Database.transaction()`-kontekst, der holder låsen og ruller tilbage ved undtagelse). Ved rollback må hukommelsens `self.state` ikke afvige fra DB — tænk igennem (fx genindlæs state fra DB ved fejl, eller lav skrivningerne før tilstanden ændres). Test: en fejl midt i evalueringen efterlader DB og hukommelse konsistente.
4. **`PRAGMA synchronous=NORMAL`** på hoveddatabasen (WAL: ingen korruption ved strømsvigt, højst de seneste transaktioner tabes). Notér i `docs/PLATFORM_OG_KRAV.md`/ARCHITECTURE hvis relevant.
5. **Debounce**: højst én evaluering pr. 250 ms (konstant), også ved en strøm af cache-ændringer; tidsbaserede ting (forsinkelser, shelf-udløb) må ikke forsinkes mere end det.
6. `publish`, `_shelf_visible`, `visible_keys`, `history`, `_with_rationale` bruger cachen i stedet for `list_tags()`/`get_tag()`.
7. Mål: varighed pr. evaluering (sidste/maks seneste minut) i health/Status og metrics (`scada_alarm_eval_seconds`), samt log_throttle-warning hvis en evaluering tager > 200 ms.

## PERF-2 — læseforbindelser
1. `Database`: en separat **skrivebeskyttet læseforbindelse** (WAL tillader samtidige læsere; `sqlite3.connect(..., check_same_thread=False)` med egen lås eller en lille pulje pr. tråd) til tunge forespørgsler: alarmhistorik (`list_alarm_events`), audit-søgning/eksport, statistik og andre der kaldes via `asyncio.to_thread`. Find dem med grep på `to_thread` i `app/api` og `app/services`. Hoved-forbindelsen bruges fortsat til alle skrivninger og korte opslag.
2. `TrendDB`: tilsvarende læseforbindelse til `series`, `raw`, `stats`, `samples_with_prev`, `newest_ts`, så optagelsen (`insert_many`) og `ping` ikke venter på en lang læsning. **`relocate()`** og `merge_from`/`close` skal også lukke/genåbne læseforbindelsen (DRI-3/DRI-5-logikken — læs koden omhyggeligt).
3. Restore/`_swap_in_project` og andre steder der lukker/erstatter databasen: læseforbindelsen må ikke pege på en gammel fil. Gennemgå alle steder hvor `_conn` erstattes eller filen flyttes.
4. Test: en lang læsning på læseforbindelsen blokerer ikke en skrivning på hovedforbindelsen (fx en læsning der holdes åben i en tråd, mens hovedtråden skriver med kort timeout); relocate/restore efterlader en fungerende læseforbindelse.

## Tests, kontrol, dokumentation
- pytest (alt), ruff, mypy; frontend `npm test`, `npm run check`, `npm run build` hvis Status ændres.
- Eksisterende alarmtests skal fortsat bestå uændret (adfærd er den samme).
- Manual: kun hvis Status får nye felter (13-system.md). CHANGELOG/version tager orkestratoren.
- BUGS.md/FEATURES.md: sæt PERF-1/PERF-2 og relaterede fund (Q-03, P-11, P-12, Q-24) til løst med "v6.35.1"/"v6.36.0" (skriv `v6.36.0` hvis Status-feltet tilføjes, ellers `v6.35.1`).

## Risici
- Forældet cache → alarm på et slettet/ændret tag. Dækket af generationstælleren; test at en ændret alarmgrænse virker ved næste evaluering.
- Transaktion + hukommelsestilstand ude af takt ved fejl. Dækket af punkt 3.
- `synchronous=NORMAL`: de seneste alarmhændelser kan tabes ved strømsvigt (ikke korruption) — accepteret i analysen.
- Læseforbindelse efter relocate/restore peger på gammel fil — punkt PERF-2.3.
