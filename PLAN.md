# Plan: bølge 6e — PERF-3, PERF-4, QA-3 — 2026-12-04 — Jan: "forsæt" (fortsæt listen)

QA-4b er allerede lavet (v6.27.0). Kilde: docs/ANALYSE_2026-11-29.md :156-166, FEATURES.md :30-32. Ingen nye afhængigheder (Playwright findes allerede i frontend/package.json). Én release (MINOR).

## A. PERF-3 + PERF-4 (én agent, ydelse)
1. **Mål først**: lille benchmark (scratchpad) mod en database med realistisk størrelse (fx 2000 tags, 20 tegninger, 100k alarm_events) for hver hot path — før/efter-tal i CHANGELOG.
2. symbol_runtime: versionstæller (catalog_gen-mønstret fra PERF-1) i stedet for `_current_signature()` med list_drawings + GROUP_CONCAT over meta hver runde.
3. Flow-jobs grupperet pr. tegning (én gennemgang pr. tegning i stedet for pr. job).
4. Live-WS: PLC-status beregnes én gang pr. ændring og deles mellem forbindelser (filtrering pr. rolle/scope fra SIK-7 bevares).
5. `_names_in` med bisect på sorteret liste.
6. Indekser (IF NOT EXISTS, i skema-scriptet): `bindings(tag)`, `alarm_state(tag)`, `alarm_events(tag, ts)`; præfiksopslag på meta via `key >= ? AND key < ?` i stedet for `LIKE 'x.%'`.
7. Alarmhistorik-søgning: lowercased søgekolonne (`search` = pylower(tag||plc||message)) udfyldt ved indsættelse; additiv migrering → SCHEMA_VERSION 24 med backfill; søgning bruger `instr(search, ?)`.

## B. QA-3 (én agent, kun tests)
- Unit-tests: `plc/ratelimit.py`, `PlcManager` (tilføj/fjern/genstart PLC, fejl), afbrudt SSE (forbindelse lukkes midt i en event → genopkobling uden tab/dublet), migrering fra gammel database (fixture med skema v14/v20-lignende database → nuværende, data bevaret).
- `@pytest.mark.realplc` mod demo-PLC'en (kun læsning; springes over uden `SCADA_REALPLC_URL`/token i miljøet; registreret marker; ikke i CI som standard).
- 3-5 Playwright-røgtests (`frontend/e2e/`, `npm run e2e`): login, Overview viser tegning, Alarmer, Trends, logud — mod lokal dev-server + mock-PLC; CI-job hvis det kan køres stabilt.

## Risici
- Skemabump 24 blokerer nedgradering til ≤ 6.39 (downgrade-vagten) — som tidligere additive bump.
- Cache/versionstæller skal tælles op ved ALLE skrivestier (import, gendannelse, sletning) — gennemgå alle grene.
- Delt PLC-status må ikke lække PLC'er uden for brugerens scope.

Reviewer (opus/high) før commit: data-integritet (migrering/backfill) og live-WS-scope.
