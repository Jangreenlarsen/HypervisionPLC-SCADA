# Redundans: afgrænsning og koldt reserve-setup (NY-8)

Målgruppe: driftsansvarlig/integrator og sikkerhedsrevisor. Hver påstand peger på fil/kode eller er markeret som antagelse eller ikke målt.

## 1. Afgrænsning: SCADA er én enhed
SCADA'en er **ikke** hot standby, cluster eller failover. Der er ét program, én SQLite-database (`scada.db`, `trends.db`) og én live-cache pr. maskine (`ARCHITECTURE.md`, lag 3-4b). Begrundelse:

1. **SCADA'en er ikke en del af nogen sikkerheds- eller styrefunktion.** Procesen køres af PLC'en (ST-programmer, tællere, timere, I/O og Modbus ligger i PLC'en; `docs/HYPERVISIONPLC_ANALYSE.md`, afsnit 1). PLC'en er selv ikke redundant eller SIL-certificeret, og dokumentet fastslår, at SCADA'en aldrig må indgå i en sikkerhedsfunktion. Redundans i overblikket løser derfor ikke et problem, som ligger i PLC'en.
2. **Tab af SCADA er tab af overblik og betjening, ikke af proces.** Operatørerne kan ikke se eller skrive, og historik/alarmer opsamles ikke, mens maskinen er nede.
3. **Aktiv/aktiv eller hot standby kræver delt tilstand** (SQLite er en lokal fil, sessioner og live-cache ligger i hukommelsen, og to servere kunne skrive til samme PLC og give dobbelte skrivninger og alarmer). Det er ikke bygget, og at gøre det ville svække PLC'ens rate-budget (≤ 5 req/s pr. PLC, `ARCHITECTURE.md`, lag 4a) og kræve nyt design af skrive-audit (`services/operate.py`).
4. Målgruppen er små og mellemstore anlæg på en Raspberry Pi eller en VM (`docs/PLATFORM_OG_KRAV.md`); en kold reserve er et passende niveau.

**Konsekvens for kunder:** anlæg, der kræver automatisk failover eller en garanteret oppetid for SCADA-visning, er ikke dækket (jf. `docs/BENCHMARK_2026-12-02.md`, F5). Hvis kravet opstår, er næste skridt en separat designopgave, ikke en konfigurationsændring.

## 2. Hvad der sikrer driften alligevel
| Mekanisme | Hvad den gør | Kode/dokument |
| --- | --- | --- |
| PLC'en kører selvstændigt | Processen fortsætter, hvis SCADA'en er nede. SCADA'en er kun REST-klient mod PLC'en | `ARCHITECTURE.md` princip 2; `docs/HYPERVISIONPLC_ANALYSE.md` |
| Automatisk genstart af tjenesten | `Restart=always`, stigende ventetid op til 60 s; exit 78 (ugyldig opsætning/for ny database) genstarter ikke, men står som *failed* med besked | `deploy/hypervisionplc-scada.service:22-28` |
| systemd-watchdog | Tjenesten pinger systemd fra en probe i event-loopet (`WATCHDOG_USEC` 30 s), så en hængende proces genstartes | `deploy/hypervisionplc-scada.service:12`, `backend/app/sdnotify.py` |
| Hukommelsesloft og OOM-prioritet | `MemoryMax=3G`, `OOMScoreAdjust=-200`; hjælperen (LLM) dræbes før SCADA | `hypervisionplc-scada.service:32-33`, `docs/PLATFORM_OG_KRAV.md` |
| Genopretning ved opstart | `recover.sh` (root) skifter til forrige hele version og gendanner databasekopien, hvis en opdatering blev afbrudt | `deploy/recover.sh`, `hypervisionplc-scada-recover.service` (DRI-1) |
| OTA-tilbagerulning | Atomart symlink-skift mellem release-mapper, automatisk tilbage ved fejl i helbredstjek; manuelt `scada-tool update rollback` | `deploy/apply-update.sh`, `backend/app/tool.py:1015`, `docs/UDGIVELSESPROCES.md` |
| Backup før opdatering | Databasekopi før hver OTA, `scada-tool backup create` | `backend/app/tool.py:754,1245` |
| Planlagt backup | Projekt-backup (JSON, 7 stk.), trend-øjebliksbilleder (2 stk.), **katastrofekopi** af hele databasen (`scada-db-*.db.gz`, 7 stk.) | `backend/app/services/backup.py:203`, `docs/KATASTROFEOEVELSE.md` |
| Eksterne destinationer | SFTP, SCP, FTP/FTPS, HTTPS, SMB, NFS; Status advarer, hvis katastrofekopien ikke er sendt | `backend/app/services/backup_targets.py:1-6`, `docs/KATASTROFEOEVELSE.md` |
| Katastrofeøvelse i CI | Jobbet `dr` installerer maskine A, tager kopi, sletter A, installerer B og gendanner; kontrollerer login, tegning, audit, at hemmeligheder ikke er i kopien | `.github/ci/dr-test.sh`, `.github/workflows/ci.yml:417`, `docs/KATASTROFEOEVELSE.md` |
| Netværksvagt | DHCP-vagt kan lægge en fast reserve-IP på efter N fejl | `deploy/net-watchdog.sh` |
| Status og alarmer for SCADA selv | Disk, ur, kommunikation tabt, backup m.m. | `backend/app/services/health.py`, `health_alarms.py` |

**Ikke i koden:** automatisk overvågning af SCADA'en udefra (en anden maskine, der alarmerer, hvis SCADA'en er nede); sådan en skal integratoren selv sætte op, fx via `/api/health` eller `/metrics` (`backend/app/api/health.py`, `metrics.py`).

## 3. Koldt reserve-setup (opskrift)
Princip: en **anden Pi eller VM** med samme styresystem, som holdes klar, men *ikke* kører mod PLC'erne (to SCADA'er mod samme PLC giver dobbelt polling, dobbelte alarmnotifikationer og risiko for dobbelte skrivninger). Reserven starter først, når hovedmaskinen er tabt.

### 3.1 Løbende (på hovedmaskinen)
1. Slå **Katastrofekopi** til på mindst én destination uden for maskinen (System › Backup › Destinationer), kør *Test forbindelse* og *Kør backup nu*, og kontroller at `scada-db-<tid>.db.gz` ligger på destinationen (`docs/KATASTROFEOEVELSE.md`, *Forberedelse*).
2. Gem `data/secrets.json` **og** `data/settings.json` særskilt (adgangskodehvælv, ikke i git). Ingen af dem er i nogen backup, med vilje.
3. Gem seneste OTA-pakke og `.sig`, samt noter version (`scada-tool update status`).
4. Gem en sikkerhedskopi af udgiverens private nøgle hos udgiveren (ikke hos driften); anlægget har kun de offentlige nøgler.
5. Hav et skriftligt overblik over IP, hostname, DNS/proxy og certifikat, så reserven kan overtage adressen (`scada-tool config`).

### 3.2 Overtagelse (reserve-maskinen)
Maskinen: Debian 13 trixie / Pi OS trixie, 64-bit, Python 3.13 (`docs/PLATFORM_OG_KRAV.md`), med netadgang til PLC'erne.

1. Installér pakken i **samme version som den tabte maskine eller nyere**: pak ud og kør `sudo sh scada/deploy/install.sh` (`docs/TEST_PI.md`, README › *Installation*; med nginx/TLS: `--with-nginx <navn> <ip>`).
2. Hent `scada-db-<tid>.db.gz` fra destinationen og kør `sudo scada-tool backup restore /root/scada-db-<tid>.db.gz`. Værktøjet kontrollerer kopien (`integrity_check`, skema ikke nyere end maskinens), gemmer maskinens egen database som `backups/scada-before-restore-<tid>.db`, skifter og starter tjenesten (`backend/app/tool.py:1233ff`).
3. Læg `secrets.json` og `settings.json` tilbage (ejer `scada`, 0600) og kør `scada-tool restart`.
4. Valgfrit: System › Backup › *Flet historik* med `trends-auto-*.db.gz`.
5. Flyt adressen: sæt IP/DNS/proxy til reserven (System › Konfiguration; proxyens upstream; certifikat, jf. `docs/TLS_LETSENCRYPT.md`).
6. Kontroller: `scada-tool check`; brugere kan logge ind; Status viser ingen *kommunikation tabt*; Overview viser live-værdier; en testalarm; backup-tidsplan og destinationer er på plads (listen i `docs/KATASTROFEOEVELSE.md`, trin 7).
7. Er kun JSON-backup til rådighed: System › Backup › *Gendan* giver tegninger, tags og bindinger, men **ingen brugere** (opret dem igen, eller `sudo scada-tool user reset admin`).

### 3.3 Tilbage til normal
Sluk den tabte maskine eller sørg for, at den ikke starter mod PLC'erne, og tag straks en ny backup på reserven. Den tabte maskines data er ikke slået sammen med reservens.

### 3.4 Forventet genetableringstid
- **Manuel øvelse:** *cirka en time* er angivet i `docs/KATASTROFEOEVELSE.md` (formål-afsnittet) som skøn.
- **Målt:** der er **ingen målt tid**. Øvelseslogen i `docs/KATASTROFEOEVELSE.md` har kun en lokal kontrol (få minutter, kun gendannelsen) og en CI-linje, der står som *afventer første kørsel*. Brug ikke en tid over for kunder, før den er målt og noteret i logen.
- Mængden af tabte data er højst tiden siden sidste planlagte backup (tidsplanen i System › Backup), plus ændringer i `settings.json`/`secrets.json` siden de blev gemt.

### 3.5 Hvad der skal øves
| Øvelse | Hvor ofte | Dokument |
| --- | --- | --- |
| Fuld manuel katastrofeøvelse på en ny maskine, tid noteres i øvelseslogen | Efter store ændringer og mindst én gang om året | `docs/KATASTROFEOEVELSE.md` |
| Kontrol af, at katastrofekopien faktisk når destinationen (Status-advarsel) | Løbende, jævnligt manuelt | System › Backup, Status |
| Gendannelse af `secrets.json`/`settings.json` fra hvælvet | Ved øvelsen | `docs/KATASTROFEOEVELSE.md`, trin 5 |
| Overtagelse af IP/DNS/certifikat | Ved øvelsen | `docs/TLS_LETSENCRYPT.md` |
| Tilbagerulning af en opdatering | Ved en test-opdatering | `scada-tool update rollback`, `docs/UDGIVELSESPROCES.md` |
| Oprettelse af en ny OTA-pakkes signatur på reserven (nye nøgler i pakken) | Ved udgiverens nøgleskift | `docs/UDGIVELSESPROCES.md` › *Nøgleskift* |
| CI-jobbet `dr` er grønt | Ved hver ændring (automatisk) | `.github/ci/dr-test.sh` |

## 4. Kendte begrænsninger
- Reserven er kold: tid til overtagelse afhænger af et menneske (se 3.4).
- Katastrofekopien er et øjebliksbillede; alt siden sidste backup er tabt.
- `secrets.json`/`settings.json` er ikke i nogen backup. Mister du dem, skal PLC-adgangskoder, tokens, destinationernes adgangskoder, tidsplan og netværksopsætning laves igen (`docs/KATASTROFEOEVELSE.md`).
- Det automatiske CI-forløb dækker ikke ægte netværk, PLC'er, systemd (kun en attrap), eksterne destinationer eller `secrets.json`-flowet (`docs/KATASTROFEOEVELSE.md`, *Den automatiske øvelse*).
