# Katastrofeøvelse: gendan på en ny maskine

Formål (produktionsanalysen, afsnit C): bevise, at en ny maskine kan overtage fra en backup — tegninger, tags, **brugere** og opsætning. Øvelsen tager cirka en time. Gentag den efter store ændringer og mindst en gang om året. Et automatisk forløb af hele øvelsen (`.github/ci/dr-test.sh`, jobbet *Katastrofeøvelse* i CI) kører ved hver ændring; den manuelle øvelse nedenfor tester resten (netværk, PLC'er, certifikater, dine egne rutiner).

## Hvad der ligger hvor
| Hvad | Hvor | I hvilken backup? |
| --- | --- | --- |
| Tegninger, tags, bindinger, symboler, ugeprogrammer, PLC-forbindelser (uden adgangskoder) | `scada.db` | **Projekt-backup** (`scada-auto-*.json.gz`; System › Backup › *Hent backup* / *Gendan backup*) **og** katastrofekopien |
| **Brugere** (konti, roller, adgangskode-hash), auditlog, alarmhistorik, alarmtilstand, **nøglelåsenes PIN-hash**, **API-nøglernes hash** | `scada.db` | **Kun katastrofekopien** (`scada-db-*.db.gz`). JSON-backuppen har *ikke* disse — med vilje, så en gendannelse aldrig kan låse administratorer ude. Bemærk: PIN-hash'ene (korte koder) kan knækkes hurtigt offline af den, der får filen, og API-nøgle-hash'ene gør, at integrationsnøgler virker uændret på den nye maskine |
| Sessioner (hvem der er logget ind) | `scada.db` | Nej — tømmes i katastrofekopien; alle skal logge ind igen |
| Indstillinger: backup-tidsplan, **backup-destinationer** (uden adgangskoder), netværk, tilpasninger | `data/settings.json` | **Nej — hverken i JSON-backuppen eller katastrofekopien.** Gem den særskilt sammen med `secrets.json`; ellers skal tidsplan, destinationer og netværksopsætning laves igen (også *Katastrofekopi*-afkrydsningen på destinationerne) |
| PLC-adgangskoder, tokens, destinationernes adgangskoder, sessionsnøgle | `data/secrets.json` | **Nej — med vilje, heller ikke i katastrofekopien.** Skal gemmes særskilt (se nedenfor) |
| Trend-historik | `trends.db` | Eget øjebliksbillede (`trends-auto-*.db.gz`; System › Backup › *Flet historik*) |
| Miljøfil, certifikater | `/etc/hypervisionplc-scada.env`, `data/` | Nej — sæt op igen (`install.sh`) |

**Katastrofekopien** er en konsistent kopi af hele databasen (SQLites backup-API, så den er et øjebliksbillede, også mens serveren skriver), gzip-komprimeret, med sessionerne fjernet, filrettigheder `0600`. Den tages ved hver planlagt backup og gemmes på serveren (de seneste 7). **Den sendes kun til en ekstern destination, hvis *Katastrofekopi* er slået til på destinationen** (System › Backup › Destinationer; standard: fra), fordi den indeholder brugernes adgangskode-hash, nøglelåsenes PIN-hash, API-nøglernes hash og hele auditloggen — slå den til på en destination, du stoler på. **Status** advarer, hvis ingen aktiveret destination får den, eller hvis den ikke er sendt i mere end to gange tidsplanens interval.

## Forberedelse (én gang)
- Slå **Katastrofekopi** til på mindst én backup-destination uden for maskinen (System › Backup › Destinationer), og kør *Test forbindelse* og *Kør backup nu*. Tjek, at `scada-db-<tid>.db.gz` ligger på destinationen.
- Gem `secrets.json` **og `settings.json`** et sikkert sted (adgangskodehvælv, ikke i git): `cp /var/lib/hypervisionplc-scada/secrets.json /var/lib/hypervisionplc-scada/settings.json …`. `settings.json` har tidsplan, destinationer og netværk (uden adgangskoder); `secrets.json` har PLC-adgangskoder, tokens og destinationernes adgangskoder — ingen af dem er i en backup.
- Hav den seneste OTA-pakke (`scada-<version>-b<build>.tar`) og dens signatur (`….tar.sig`). En ny installation stoler på nøglerne i pakken (`deploy/keys/`), så de næste opdateringer kontrolleres med dem.
- Hav en sikkerhedskopi af udgiverens **private nøgle** (SIK-4) uden for udviklingsmaskinen. Er den mistet eller lækket, så følg manualen, kap. 13 › *Signerede pakker og udgiverens nøgle* (afsnittene *Hvis den private nøgle er mistet* / *… er lækket*) og `docs/UDGIVELSESPROCES.md` › *Nøgleskift*.

## Øvelsen
1. **Ny maskine** (Raspberry Pi eller VM) med Raspberry Pi OS / Debian 13 *trixie*, 64-bit (Python 3.13 — fra v6.30.0 afviser `install.sh` Debian 12). Giv den adgang til PLC'erne.
2. **Installér:** pak pakken ud, og kør `sudo sh scada/deploy/install.sh` (se `docs/TEST_PI.md`). Brug **samme version** som den tabte maskine, eller en nyere (en ældre kopi migreres ved start; en kopi fra en *nyere* version afvises).
3. **Første login:** `admin` oprettes med adgangskoden fra `SCADA_ADMIN_PASSWORD` (miljøfilen), ellers med en genereret engangsadgangskode i `<data>/initial-admin-password.txt`. Den bliver erstattet af kopiens brugere i næste trin.
4. **Gendan katastrofekopien** (på maskinen, som root): hent `scada-db-<tid>.db.gz` fra backup-destinationen, læg den på maskinen (fx `/root/`), og kør `sudo scada-tool backup restore /root/scada-db-<tid>.db.gz`. Værktøjet pakker kopien ud i bidder (med loft mod komprimeringsbomber), kontrollerer den som tjenestens bruger (`integrity_check`, og at skemaet ikke er nyere end maskinens), spørger, stopper tjenesten, gemmer maskinens egen database som `backups/scada-before-restore-<tid>.db`, skifter, starter tjenesten og venter på, at den svarer. Fejler et trin, er databasen urørt.
   - Har du kun en projekt-backup (JSON): System › Backup › *Gendan* giver tegninger, tags og bindinger, men **ingen brugere** — opret dem igen under System › Brugere.
5. **Hemmeligheder og indstillinger:** læg `secrets.json` **og `settings.json`** tilbage (ejer `scada`, rettigheder `0600`), `scada-tool restart`. Uden `secrets.json` skal PLC-adgangskoder, tokens og destinationernes adgangskoder sættes igen under PLC'er og Backup; uden `settings.json` skal backup-tidsplan, destinationer (og *Katastrofekopi*-afkrydsningen) og netværksopsætning laves igen. Restore sletter den nye installations `initial-admin-password.txt`.
6. **Historik (valgfrit):** System › Backup › *Flet historik* med `trends-auto-*.db.gz`.
7. **Tjek:**
   - [ ] `scada-tool check` — alt OK; `scada-tool update status` viser udgiverens nøgle(r).
   - [ ] Brugerne kan logge ind med deres egne adgangskoder (roller og tegningsadgang er som før); auditloggen (System › Audit) har posterne fra før.
   - [ ] Tags kan læses fra PLC'erne (Status: ingen *kommunikation tabt*).
   - [ ] Overview viser tegningerne med live-værdier.
   - [ ] Alarmer og ugeprogrammer er der; en test-alarm kommer; alarmhistorikken er med.
   - [ ] Trends: historikken er gendannet fra øjebliksbilledet (hvis det er med).
   - [ ] Backup-tidsplan og destinationer er der (System › Backup) — ellers sæt dem op igen (eller læg `settings.json` tilbage) — og Status viser ingen advarsel om manglende katastrofekopi.
8. **Noter:** hvor lang tid det tog, og hvad der manglede. Ret `scada-tool`/manualen, så næste gang er hurtigere.

## Den automatiske øvelse (CI)
`.github/ci/dr-test.sh` (jobbet `dr` i `.github/workflows/ci.yml`, debian:13 som root, `systemctl` simuleret af `systemctl-stub.sh`) gør øvelsen uden mennesker: installér pakken (maskine A) → skift admins adgangskode, opret brugeren `drtest` og en tegning → *Kør backup nu* (`POST /api/backup/run`) → hent katastrofekopien som en admin → slet maskine A helt (program, data, `secrets.json`, miljøfil, brugeren `scada`) → installér pakken forfra (maskine B) → `scada-tool backup restore FIL.db.gz` → kontrollér, at `drtest` kan logge ind med sin adgangskode og er operatør, at tegningen og auditposterne findes, at admin har A's adgangskode (og ikke B's engangsadgangskode), at A's session ikke virker, og at kopien er `0600`, har `integrity_check = ok` og ingen sessioner, at ingen tekstværdi fra A's `secrets.json` står i kopien, at B's `secrets.json` er en anden end A's, at B's `initial-admin-password.txt` er slettet, og at `scada.db` er `0600`. Brugeren skifter selv sin engangsadgangskode på A (som et rigtigt førstegangslogin), og det er den skiftede adgangskode, der skal virke på B. Desuden afvises en kopi med nyere skema, en afkortet fil og en fil, der ikke er en SCADA-database, uden at databasen røres. Resultatet (varighed, trin) står i jobbets opsummering.

Det automatiske forløb dækker ikke: ægte netværk og PLC'er, systemd (kun en attrap), eksterne destinationer (SFTP/SMB/…) og `secrets.json`-flowet — dem tester den manuelle øvelse.

## Øvelseslog
Én linje pr. øvelse: dato, hvem/hvad, varighed, hvad der manglede.

| Dato | Øvelse | Varighed | Resultat / hvad manglede |
| --- | --- | --- | --- |
| 2026-12-03 | Lokal kontrol af DRI-2 (Windows: pytest, WSL Ubuntu: `scada-tool backup restore` af `.db.gz` på et Linux-filsystem, som ikke-root, med stub af systemctl) | få minutter | Kopiens indhold (brugere ja, sessioner nej), konsistens under skrivning, oprydning, plads, restore af `.db.gz` og afvisning af nyere skema/afkortet/fremmed fil bestået. Den fulde øvelse (to installationer som root) kan ikke køres på Windows — se næste linje |
| *(første CI-kørsel)* | `dr-test.sh` i CI (debian:13) | — | **Afventer første kørsel på GitHub.** Notér her varighed og evt. fejl fra jobbets opsummering |

## Typiske forskelle
- **Forskellig IP/netværk:** ret under System › Konfiguration, eller `scada-tool config` for at se, hvad maskinen lytter på.
- **Backup fra en ældre version:** den gendannes og opgraderes ved første start (backup tages automatisk før opgradering). En kopi fra en nyere version end maskinens afvises med en besked — opdatér maskinen først.
- **En PLC findes ikke mere:** tags til den springes over med en besked; ret under PLC'er.
- **Du har glemt admins adgangskode efter gendannelsen:** `sudo scada-tool user reset admin`.
