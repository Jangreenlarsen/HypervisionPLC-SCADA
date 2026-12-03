# Plan: TID-3 — tid som kernefunktion (NTP med chrony + System › Konfiguration › Tid) — 2026-12-03 — godkendt af Jan ("yes og få en config del i konfigurationen til NTP"; chrony godkendt)

Kilde: FEATURES.md :16 (TID-3), PLC-API `C:\Projekter\HypervisionPLC\docs\manual\B_REST_API_Reference.md` :219-232 (`GET/POST /api/ntp`: `enabled`, `server`, `timezone`, `sync_interval_min` 1-1440, `synced`, `sync_count`, `error_count`, `local_time`, `iso_time`, `epoch`, `last_sync_age_ms`; POST = CHECK_AUTH_WRITE, anvendes straks). Ny systempakke: **chrony** (GPL-2.0, Debian-pakke — godkendt af Jan; ikke en Python-afhængighed). Ingen nye Python/npm-afhængigheder. Én release (MINOR). Reviewer før commit (root-hjælper, PLC-skrivninger, netværk). Afprøves på scada.laces.dk (rigtigt system) efter deploy.

## 1. Tidsserver på SCADA-maskinen (chrony)
- `install.sh` installerer `chrony` (og fjerner/deaktiverer `systemd-timesyncd`, som ellers kæmper om uret — chrony-pakken i Debian 13 har `Conflicts: systemd-timesyncd`; tjek). Ved OTA (install.sh `--update`): installér hvis mangler, som logrotate i DRI-9 (`apt-get install -y -qq chrony || BEMÆRK …`) — og fortsæt uden NTP-server hvis apt fejler (offline anlæg), med en tydelig Status-advarsel.
- SCADA ejer én drop-in: `/etc/chrony/conf.d/hypervisionplc-scada.conf` (Debian's chrony.conf har `confdir /etc/chrony/conf.d` — tjek) med:
  - `server`/`pool`-linjer for opstrøms tidsservere (standard: Debian's pool, dvs. ingen linjer fra os → behold distributionens `pool` hvis listen er tom), `iburst`.
  - `allow <cidr>` pr. net, der må hente tid (kun når "Tilbyd tid til anlægsnettet" er slået til); ellers ingen `allow` (chrony svarer så ikke klienter).
  - `local stratum 10 orphan` når tidsserveren er slået til (nødkilde på et isoleret anlæg — dokumentér risikoen: et ur uden opstrøms kilde driver).
- Root-hjælper `deploy/apply-time.sh` + `.path`/`.service` som de andre (`apply-config.sh`-mønstret: tjenesten skriver en ønsket opsætning i sin net-state-mappe, hjælperen validerer STRENGT (værtsnavne/IP'er efter regex, CIDR, højst fx 8 servere og 8 net, ingen fri tekst ind i chrony.conf), skriver drop-in atomisk, `chronyd -p`/`chronyc reload sources` eller genstart, og skriver status/resultat tilbage). Tidszone: `timedatectl set-timezone` (valideret mod `/usr/share/zoneinfo`) — påvirker også SCADA'ens `SCADA_TZ`? Undersøg hvordan tjenesten i dag får tidszonen (config.py/miljøfil) og hold ÉN sandhed (vis begge, hvis de er forskellige, og ret den der skal rettes).
- Firewall: chrony lytter på UDP 123 når `allow` findes. Tjek om projektet har nftables-regler (netværkskonfiguration) — åbn kun for de tilladte net, eller dokumentér at en eventuel firewall skal åbne UDP 123.
- Status (læses af tjenesten uden root): `chronyc -n tracking` og `chronyc -n sources` (kører som almindelig bruger via chronyd's socket — tjek; ellers lader hjælperen skrive status til en fil). Felter: kilde, stratum, offset, sidste synkronisering, om der er klienter (`chronyc clients` kræver root — kun via hjælper eller udelad).

## 2. UI: System › Konfiguration › Tid (ny sektion i `pages/SystemConfig.svelte` eller egen side under System, samme stil som Netværk)
- Opstrøms tidsservere (liste, tom = distributionens standard), "Tilbyd tid til anlægsnettet" (til/fra) + tilladte net (CIDR; foreslå PLC'ernes subnet ud fra deres `base_url`), tidszone (liste fra serveren).
- Status: synkroniseret ja/nej, kilde, stratum, offset (ms), sidste synkronisering, og om SCADA aktuelt tilbyder tid.
- Gem → hjælperen; vis resultat/fejl specifikt (QUALITY_CHECKLIST). Kun admin. Audit på ændringer.
- Fast layout (regel 9), skærmbillede ved 1600 og 500 px.

## 3. PLC'ernes ur via REST (kun via `backend/app/plc/` — lagreglen)
- PLC-klienten: `get_ntp()` og `set_ntp(enabled, server, timezone, sync_interval_min)`.
- Pr. PLC (System › Konfiguration › Tid, tabel): `synced`, server, tidszone, afvigelse mod SCADA (PLC'ens `epoch` mod SCADA's tid ved svaret, korrigeret for svartid), `last_sync_age_ms`. Hentes ved visning og periodisk (fx hvert 5. min) — respektér PLC'ens rate limit (`plc/ratelimit.py`).
- Knap pr. PLC og "alle": **Brug SCADA som tidsserver** → POST `/api/ntp` med `server` = SCADA'ens adresse på PLC'ens net (udled af den lokale adresse, der bruges til PLC'en), `enabled: true`, tidszone = SCADA's (POSIX-TZ-streng hvis PLC'en kræver det — tjek PLC-API'ets format for `timezone`), interval fx 60. Bekræftelsesdialog, kræver engineer/admin, audit med gammel → ny værdi, PLC-skrivning logget (regel 7). Kun mulig når SCADA tilbyder tid til det net (ellers forklar hvorfor knappen er grå).
- Alarmer (alarmkilde i AlarmService-provider-mønstret, som `health_alarms`): *PLC-ur ikke synkroniseret* og *PLC-ur afviger mere end N s* (N indstilleligt, standard 5 s; med forsinkelse og hysterese, ingen støj ved PLC-genstart).
- Metrics: offset pr. PLC, synced, SCADA's chrony-offset/stratum.

## 4. Restpunkter fra TID-1 (FEATURES.md :16, punkt 4)
- Login-låse på monotont ur (BUGS/opfølgning "Login lock uses wall clock"): `services/auth.py` låse og tællere bruger `time.monotonic()`, ikke `time.time()`.
- Status kender `_synced_once` (vis om uret har været synkroniseret siden start).

## Tests, kontrol, dokumentation
- pytest: validering i hjælper (shell-test som `test_ifupdown.py`-mønstret med fakes), API (rolle, validering, audit), PLC-klient (mock-PLC: tilføj `/api/ntp` til mock'en), offset-beregning, alarmer (hysterese), monotone låse. vitest for UI-hjælpere. `sh -n`. CI: install-testen installerer chrony (debian:13) — tilføj et trin der skriver en opsætning og tjekker drop-in'en.
- Manual: nyt afsnit i `13-system.md` (Tid), Status-kortet, PLC-kapitlet; `manual_compiler --check`/`--sync`.
- FEATURES.md :16 status; CHANGELOG/RELEASE_NOTES/version tager orkestratoren.

## Risici
- To tidsdæmoner (timesyncd + chrony) → kun én aktiv.
- Offline anlæg: apt kan ikke hente chrony ved OTA → SCADA kører videre, Status advarer, UI forklarer.
- `local stratum 10` kan udbrede forkert tid til PLC'erne, hvis SCADA's ur er forkert fra start (TID-1: ur før installationen) — vis tydeligt i UI og Status, og tilbyd kun tid når uret har været synkroniseret, ELLER når admin aktivt har valgt nødkilde.
- PLC-skrivning af NTP-server kan bryde PLC'ens eksisterende tidskilde → bekræftelse, audit, og vis den gamle værdi så den kan sættes tilbage.
