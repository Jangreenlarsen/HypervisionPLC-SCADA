# Plan: Bølge 6a (alarmer og data) og 6b (sikkerhedssmåting, secrets) — 2026-12-03 — godkendt af Jan ("yes og resten af listen")

Kilde: `docs/ANALYSE_2026-11-29.md` (tabellerne afsnit 4), BUGS.md og FEATURES.md (P2-poster med opgave-ID). Fundene er **ikke efterprøvet** af orkestratoren: verificér hvert fund i koden FØR rettelsen (fil:linje), og meld hvis et fund ikke holder (så rettes det ikke). Ingen nye afhængigheder (SIK-12 er en opdatering af en eksisterende). To agenter arbejder parallelt i samme træ: **rør kun filer i din egen pakke**; manual kun egne kapitler. Orkestratoren tager version, CHANGELOG, RELEASE_NOTES, BUGS.md og FEATURES.md. Reviewer bagefter (6b altid; 6a for NY-3/audit og DAT-8/data).

## 6a — alarmer og data (én release, MINOR)
- **NY-1** Alarm-KPI på Status (EEMUA 191): alarmrate pr. 10 min (seneste time/døgn), antal stående alarmer (aktive > fx 24 t), top-N hyppigste alarmer (seneste 7 dage). Beregnes fra `alarm_events` via læseforbindelsen (PERF-2, `Database._query_ro`) i en tråd; cache et kort øjeblik. Status-kort (fast layout, regel 9) + metrics. Manual: Status/alarmkapitlet. Skærmbillede påkrævet.
- **NY-2** Valgfri lyd ved ny ukvitteret alarm (slået fra som standard; pr. browser i localStorage; kun ved *ny* ukvitteret, ikke gentaget ved genindlæsning; respektér browserens autoplay-regler) og `aria-live` for nye alarmer; prioritet vises ikke kun som farve i klokken (tekst/ikon). Lyden genereres med Web Audio API (ingen nye filer udefra).
- **NY-3** Gammel og ny værdi i audit ved ændring af alarmgrænser/prioritet/forsinkelse på tags (find tag-opdateringen i `backend/app/api/routes.py`/`services/`), med test.
- **DAT-8** Trend-opsamleren bruger værdien fra delta-hændelsen, ikke cachens nu-værdi, så korte pulser ikke tabes (fund P-16; opsamleren i `backend/app/services/trends.py`). Test med en puls kortere end opsamlingsintervallet.
- **DAT-9** Energi: tælleromløb (fx 65535→0) håndteres efter registerbredde (fund P-19; `backend/app/services/energy.py`). Test omkring omløb og ægte nulstilling.
- **TID-2** Sommertid i ugeprogrammer: perioder i 02-03 ved begge skift (fund P-18, Q-21; `services/schedules*`). Tests omkring forårs- og efterårsskift (Europe/Copenhagen).

## 6b — sikkerhedssmåting og secrets (én release, PATCH)
- **SIK-9** Fælles `_cell()` (formel-neutralisering af `= + - @` og tab/CR) i alle CSV-eksporter — energi mangler (`backend/app/api/energy.py:78`, BUGS.md :31). Grep alle CSV-eksporter; én delt hjælper.
- **SIK-11** `/docs`, `/redoc`, `/openapi.json` slået fra i produktion (bevar evt. bag env-flag); HSTS i `deploy/nginx-*.conf` (kun når TLS); gemte trend-visninger filtreret efter brugerens scope; hjælper-samtalen ryddes ved logout; API-nøgler genereres på serveren (ikke af klienten); `PRAGMA trusted_schema=OFF` på forbindelsen ved trend-merge. Hver del: verificér at fundet holder.
- **SIK-12** Opdatér DOMPurify i `frontend/package.json`/lock til seneste patch/minor uden breaking change (`npm audit` før/efter); kør alle frontend-tests.
- **DRI-7** `secrets.json`: skriv med tmp + fsync + rename + fsync af mappen, behold `.bak` af forrige gode version; ved korrupt fil ved start: brug `.bak` hvis gyldig (log warning), ellers start uden hemmeligheder med en tydelig Status-fejl (`secrets_corrupt`) i stedet for at alle PLC'er stille mister adgangskoden; overskriv aldrig den korrupte fil (gem den som `.corrupt-<ts>`). Tests. **Rør ikke `pages/Status.svelte`** (6a ejer den) — problemet vises via de eksisterende health-problemer.

## Fælles
- Kør før færdigmelding: backend pytest/ruff/mypy; frontend `npm test`, `npm run check`, `npm run build`; `manual_compiler --check` (`--sync` ved behov). Fejler en suite pga. den anden agents ufærdige filer, meld det og ret ikke deres filer.
- Layout-ændringer: skærmbillede med `frontend/tools/shot.mjs` (se `.claude/skills/screenshot/SKILL.md`) mod lokal build; meld om det er *set*.
