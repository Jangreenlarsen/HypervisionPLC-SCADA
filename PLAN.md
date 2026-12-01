# Plan: Atomar OTA (DRI-1) med låste afhængigheder (SIK-8) — 2026-12-01 — afventer Jans OK

Kilde: `docs/ANALYSE_2026-11-29.md`, bølge 4 (fund D-01, D-04, D-05, D-13, S-08). Jans beslutninger 2026-12-01: SIK-4 (signering) venter; pip-tools godkendt (BSD-3, kun udvikling/CI); målet er **Python 3.13** (Debian 13 trixie / Raspberry Pi OS trixie).

## Mål

1. En opdatering kan afbrydes hvor som helst (strømsvigt, fuld disk, fejl i install.sh), og serveren starter bagefter på en hel version — enten den gamle eller den nye, aldrig en blanding.
2. Tilbagerulning tager koden, Python-bibliotekerne og (ved skemaændring) databasen med tilbage.
3. Python-bibliotekerne er præcis dem, der er testet: låst version + SHA256, installeret offline fra hjul i OTA-pakken.

## Nuværende tilstand (verificeret i koden)

- `install.sh:101-114` bygger `$APP.new`, flytter det gamle venv ind, `rm -rf $APP`, `mv $APP.new $APP` — strømsvigt mellem `rm` og `mv` efterlader ingen kode. `pip install -r requirements.txt` (`:120`) henter fra PyPI med intervaller (`>=…,<…`) og kører *efter* den gamle kode er væk.
- `apply-update.sh:179-183` kopierer `backend`/`frontend`/`version.json` til `$APP.prev` — **ikke venv'et**, så en tilbagerulning kører gammel kode med nye biblioteker. Ingen kopi af databasen; en migrering (`SCHEMA_VERSION` 23) bliver stående efter tilbagerulning.
- `scada-tool update rollback` (`tool.py:515`) bruger samme `.prev`.
- Ingen genopretning ved opstart: dør maskinen midt i `apply-update.sh`, står status på "applying" og koden kan være halv.
- Tidsgrænse for ny version: 90 s (`apply-update.sh:196`) — knapt på en Pi 4 med migrering.

## Design

**Mappestruktur** (al eksisterende kode, units og hjælpere bruger `/opt/hypervisionplc-scada/...` uændret):

```
/opt/hypervisionplc-scada            → symlink til releases/<ver>-b<build>   (skiftes atomisk: ln -sfn tmp + mv -T)
/opt/hypervisionplc-scada-releases/
    6.29.0-b0473/   backend frontend version.json LICENSE llm-models.json venv/  .ok
    6.30.0-b0474/   …
    previous        → symlink til den forrige release
```

- Ny version bygges **færdig i sin egen mappe** (kode, venv, `compileall`) mens den gamle kører; først derefter skiftes symlinket og tjenesten genstartes. Fejler noget før skiftet, er intet rørt.
- `.ok` skrives i release-mappen, når `/api/health` har meldt versionen — en release uden `.ok` er aldrig gået godt.
- Der beholdes **2 releases** (aktuel + forrige); ældre slettes efter en vellykket opdatering. Anslået 150–250 MB pr. release.
- **Overgang fra i dag:** første gang den nye `install.sh` kører, og `/opt/hypervisionplc-scada` er en almindelig mappe, flyttes den til `releases/<gammel version>` (`mv` på samme filsystem) og erstattes af symlinket. Det korte vindue mellem de to trin dækkes af genopretningen ved opstart. Den gamle `apply-update.sh`, der kører denne ene overgang, kan stadig rulle tilbage (dens kopi i `.prev` virker gennem symlinket); fra næste opdatering bruges den nye.

**Afhængigheder (SIK-8):**

- `backend/requirements.in` = de nuværende runtime-intervaller; `backend/requirements.lock` = `pip-compile --generate-hashes` (nøjagtige versioner, alle transitive, SHA256 for alle hjul). Låsefilen genereres på **Linux + Python 3.13** (CI-job `lock`, manuelt startet, lægger filen som artefakt), fordi lokalt venv er Windows/3.12; et CI-tjek fejler, hvis `requirements.in` og låsefilen er ude af trit.
- `make-package.sh` henter hjulene med `pip download --require-hashes --only-binary=:all: --python-version 3.13 --platform manylinux…` for **x86_64 og aarch64** til `wheels/` i pakken (virker fra Windows). Pakken vokser anslået 15–30 MB.
- `install.sh`: `pip install --no-index --find-links wheels/ --require-hashes -r requirements.lock` i den nye release-mappes venv — offline, og en ændret fil afvises.
- **Platformtjek først**: `install.sh` afviser med tydelig besked, hvis `python3` ikke er 3.13 (Debian 12/bookworm understøttes ikke længere) — *før* noget røres, så OTA'en blot melder fejl.
- CI: unit-tests på 3.13; installationstesten kun `debian:13`, og den installerer fra hjulene uden net (`--network none` er ikke muligt i job-containeren, så `--no-index` er beviset). `PLATFORM_OG_KRAV.md`, README og CLAUDE.md' stack-linje rettes til 3.13 / Debian 13.

**Database (D-04):**

- Før skiftet tager root-hjælperen en konsistent kopi af `scada.db` med `sqlite3.backup` via `scada-tool backup` (findes, kører som tjenestens bruger) og noterer `schema_version`.
- Ved tilbagerulning: er `schema_version` i databasen nu højere end i kopien (den nye version har migreret), stoppes tjenesten, og kopien gendannes før den gamle version startes. Er skemaet uændret, beholdes databasen (ingen tab af alarmer/audit fra minutterne efter opdateringen). `trends.db` røres ikke (eget skema, stor fil).
- Opstart: `PRAGMA quick_check` på `scada.db`; fejl logges kritisk og vises på Status (tjenesten starter alligevel — et automatisk restore er farligere end at melde det).

**Genopretning ved opstart (strømsvigt):**

- Ny oneshot `hypervisionplc-scada-recover.service` (`Before=hypervisionplc-scada.service`, root): står opdateringen som "applying" i `$W/status.json`, peger symlinket på en release uden `.ok`, eller er symlinket væk/brudt → skift til seneste release med `.ok`, gendan databasekopien efter reglen ovenfor, status `rolled_back` "Opdateringen blev afbrudt (strømsvigt eller genstart) — forrige version er gendannet". Logger altid hvad den gjorde.

**Øvrigt fra DRI-1:** tidsgrænsen for ny version 90 → 240 s; LLM-tjenesten genstartes kun, når dens filer er ændret (`install.sh:276`); `scada-tool update rollback` skifter symlinket til `previous` i stedet for at kopiere.

## Trin og filer

1. **SIK-8 grundlag**: `requirements.in`, `requirements.lock`, `requirements-dev.txt` (pip-tools), CI-job `lock` + tjek, CI på 3.13, `make-package.sh` (hjul). — `backend/requirements.*`, `.github/workflows/ci.yml`, `deploy/make-package.sh`
2. **Release-mapper og atomart skift**: `install.sh` (platformtjek, byg i release-mappe, venv fra hjul, compileall, symlink, overgang, oprydning til 2), `apply-update.sh` (DB-kopi, ingen `.prev`, `.ok`, tilbagerulning med symlink + DB-regel, 240 s), `tool.py` (rollback, `status` viser releases). — `deploy/install.sh`, `deploy/apply-update.sh`, `backend/app/tool.py`
3. **Genopretning**: `deploy/recover.sh` + `hypervisionplc-scada-recover.service`, installeret af `install.sh`; `quick_check` ved opstart → Status. — `deploy/`, `backend/app/main.py` (eller `services/health.py`)
4. **Test**: CI-installationstest udvidet: installér version A, opdatér til B, simulér fejl (health svarer ikke) → tilbage på A med A's venv; simulér strømsvigt (dræb `apply-update.sh` efter skiftet) → `recover.sh` → A; DB-regel med højere `schema_version`. Backend-tests for `tool.py` rollback og `quick_check`-fejl. Til sidst rigtig OTA på demoen (overgangen) og en opdatering mere (første med den nye hjælper).
5. **Dokumentation**: FEATURES (DRI-1, SIK-8), BUGS (D-01/D-04/D-05 løst), CHANGELOG, RELEASE_NOTES, manual `13-system.md` (opdatering/tilbagerulning), `PLATFORM_OG_KRAV.md`, `KATASTROFEOEVELSE` hvis den nævner `.prev`.
6. **reviewer** (opus, high — root-hjælper, data-integritet) før commit. Release som MINOR (v6.30.0).

## Risici

- **Demoens OS er ukendt** (SSH-login virkede ikke); 10.1.1.31 kører Debian 13 / Python 3.13.5. Står demoen på Debian 12, afviser platformtjekket opdateringen, og demoen bliver på v6.29.0, indtil den er opgraderet. Tjekkes via OTA-loggen ved første deploy.
- **Overgangen køres af den gamle hjælper** — testes i CI (A = v6.29.0-pakken, B = ny) før demoen.
- **Hjul der ikke findes til aarch64/3.13** (fx et bibliotek kun som sdist) får `pip download` til at fejle ved bygning — det opdages på udviklingsmaskinen, ikke på anlægget.
- Låsefilen kræver CI til at blive genereret; en biblioteksopdatering er derfor et bevidst skridt (sårbarheder fanges af QA-1).
- Diskplads: to releases + DB-kopi; pladstjek før opdatering (afvis under 1 GB fri) — rører DRI-3.
