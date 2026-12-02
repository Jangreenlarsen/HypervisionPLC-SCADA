# Plan: Disk og backup (DRI-3) — 2026-12-02 — godkendt af Jan 2026-12-02 (beskæring: behold 50 nyeste + aktiv)

Kilde: `docs/ANALYSE_2026-11-29.md` bølge 4, DRI-3 (fund D-06, D-07; BUGS P1 "Backup kan blive for stor …"). Ingen nye afhængigheder (gzip er stdlib).

## Nuværende tilstand (verificeret, demoen 2026-12-02)

- **Projekt-backuppen er 18,3 MB ukomprimeret JSON.** Den indeholder alle SVG-versioner af alle tegninger, i alt 314 versioner: varme 162, test-ny-editor 119 og vandvaerk 31.
  - Størrelsen voksede fra 11,9 til 18,3 MB på tre uger.
  - Gendannelse via UI afviser filer over 64 MB (`api/backup.py:43`, `MAX_RESTORE_BYTES`), og nginx har samme grænse. Med den nuværende vækst rammes grænsen inden for et halvt år, og så kan backuppen ikke gendannes.
  - Backupmappen fylder omkring 400 MB, fordi der beholdes 7 af hver slags.
- **`save_to_server` (`services/backup.py:181`)** skriver først en `.tmp`-fil, men der er intet pladstjek. Fejler skrivningen, fx fordi disken er fuld, bliver den halve `.tmp` liggende, og intet rydder den op.
- **`write_trend_snapshot` (`backup.py:209`)** laver en ukomprimeret kopi af hele `trends.db` (`.tmp-db`) og gzipper den bagefter. Det kræver mindst trend-databasens størrelse plus den komprimerede fil i fri plads, og den plads tjekkes ikke. Oprydningen sker i `finally`, men ikke efter et strømsvigt.
- **Gentagne fejl logges med fuld stak hver gang**, fx "Trend: kunne ikke gemme samples" ved hver flush (`services/trends.py`) og backup-løkken. Ved fuld disk fyldes journalen.
- `scada-maint` (`app/maint.py`) kan allerede rydde op manuelt (backups, `.moved`, afbrudte opdateringskopier), men intet sker automatisk.

## Design

1. **Komprimeret projekt-backup**
   - Nye server-backups gemmes som `scada-<slags>-<tid>.json.gz`. Det forventes at give 10-15 % af den nuværende størrelse, fordi SVG og JSON komprimerer godt.
   - Liste, beskæring (`_prune`), download, backup-destinationer (`scada-auto-` som præfiks) og `scada-maint backups` håndterer både `.json` og `.json.gz`, så gamle backups fortsat vises og ryddes op.
   - Gendannelse (upload) genkender gzip på de første bytes og accepterer både `.json` og `.json.gz`.
   - Grænser ved gendannelse: 64 MB på selve uploaden (nginx), og en ny grænse på 512 MB udpakket JSON, som udpakkes i bidder, så en "zip-bombe" afvises.
   - Download fra UI'et giver den komprimerede fil.
2. **Pladstjek før backup og trend-snapshot**
   - Før projekt-backup kræves forventet størrelse plus 200 MB fri plads. Den forventede størrelse er den seneste backups størrelse × 1,5, mindst 50 MB.
   - Før trend-snapshot kræves trend-databasens størrelse × 1,2 plus 200 MB fri plads.
   - Er der ikke plads nok, springes skridtet over med en specifik fejl: `ServiceError 507` med tekst om, hvor meget der mangler. Fejlen logges én gang og vises på Status som rød, med koden `backup_space`. Den automatiske backup fortsætter med de dele, der er plads til.
   - Backup før opdatering (`updates.py:299`): mangler der plads, afvises opdateringen med samme tekst. Det er bedre end at opdatere uden backup.
3. **Trend-snapshot uden ukomprimeret kopi af hele databasen**
   - SQLites backup-API skal skrive til en fil, så kopien `.tmp-db` bevares, men pladstjekket i punkt 2 dækker den.
   - Alternativet var `VACUUM INTO` direkte i gzip, men det er ikke muligt. Gevinsten ligger derfor i pladstjekket og i oprydningen i punkt 4.
4. **Oprydning ved opstart (i en tråd)**
   - Disse filer slettes: `*.tmp`, `*.tmp-db` og `.<navn>.<pid>.tmp` i backupmappen og datamappens `tmp/`, når de er ældre end 1 time.
   - Også `trends.db.moved`, når den er ældre end 7 dage. `failed-restore-*`- og `interrupted-update-*`-kopierne ryddes allerede efter 30 dage af OTA-hjælperen og røres ikke her.
   - Hver sletning logges med navn og størrelse. Samlet frigjort plads vises på Status i "Seneste oprydning".
5. **Beskæring af tegningsversioner** (Jan 2026-12-02: N = 50)
   - Hver tegning beholder de nyeste N versioner plus den aktive version, uanset alder. Ældre versioner slettes, både DB-rækker og SVG-filer, når en ny version gemmes, og én gang ved opstart.
   - Hver beskæring logges i audit-loggen med tegning og versionsnumre.
   - Versionslisten i editoren viser "ældre versioner end N slettes automatisk".
6. **Begrænsning af gentagne fejl i loggen**
   - Ny lille hjælper `app/logthrottle.py` til gentagne fejl. Første fejl logges med stak. Samme fejl logges derefter højst hvert 10. minut, med teksten "(gentaget N gange siden)". Når fejlen holder op, logges "i orden igen".
   - Hjælperen bruges i trend-flush, backup-løkken, alarm- og varsel-løkkerne og PLC-pollerens løkke, kun hvor fejlen ellers ville gentage sig hvert få sekund. Optællingen kommer på `/metrics`.

## Trin og filer

1. `backend/app/services/backup.py` (gzip, pladstjek, oprydning, beskæring), `backend/app/api/backup.py` (upload af gzip og udpakningsgrænse), `backend/app/services/backup_targets.py` (filnavne og 507-fejl på Status), `backend/app/services/updates.py` (afvis ved manglende plads), `backend/app/maint.py` (`*.json.gz`).
2. `backend/app/services/drawings.py`, `backend/app/storage/db.py`, `backend/app/storage/files.py` (beskæring), og `frontend` (tekst i versionslisten og Status).
3. `backend/app/logthrottle.py` (ny) og brugen af den. `services/health.py` får `backup_space` og "seneste oprydning".
4. Tests:
   - gzip-rundtur og gendannelse af gammel `.json`
   - zip-bombe afvises
   - pladstjek med falsk `disk_usage`, og at opdateringen afvises
   - oprydning: alder og mønstre, intet andet røres
   - beskæring: aktiv version bevares, audit, SVG slettet
   - logthrottle
5. Dokumentation:
   - `FEATURES.md` (DRI-3, nyt punkt) og `BUGS.md` (P1-backup løst)
   - `CHANGELOG.md` og `RELEASE_NOTES.md`
   - manual `13-system.md` (backup og Status) og editorens versionsliste
   - `docs/PLATFORM_OG_KRAV.md` (diskbudget)
6. `reviewer` (opus, high, fordi ændringen rører data-integritet og sletning), derefter release som MINOR (v6.32.0) og deploy. På demoen tjekkes backupstørrelsen, gendannelse af den nye `.json.gz` og beskæringen.

## Risici

- **Sletning af tegningsversioner er uigenkaldelig.** Derfor bevares den aktive version altid, sletningen logges i audit, og den første beskæring tager en backup først (`save_to_server("foer-versionsbeskaering")`).
- **Ældre versioner kan ikke gendanne en `.json.gz`.** Går man fra v6.32.0 tilbage til v6.31.0, skal backuppen pakkes ud først. Det beskrives i manualen. Backups fra før opdateringen er ukomprimerede og virker begge veje.
- **Backup-destinationer:** filerne bliver `.json.gz`. Destinationernes beskæring bruger kun præfikset og håndterer dem derfor.
