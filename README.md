<div align="center">

# HypervisionPLC SCADA

**Web-baseret SCADA/HMI til PLC'er — tegn anlægget, se det live, betjen det fra browseren.**
*Open-source web SCADA / HMI for PLCs — on a Raspberry Pi or in a Linux VM.*

[![Licens: AGPL v3](https://img.shields.io/badge/licens-AGPL--3.0-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-3.13-success.svg)](CHANGELOG.md)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Svelte](https://img.shields.io/badge/Svelte_5-FF3E00?logo=svelte&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?logo=typescript&logoColor=white)
![Raspberry Pi](https://img.shields.io/badge/Raspberry_Pi_%7C_Linux_VM-A22846?logo=raspberrypi&logoColor=white)

![Overview: anlægget live med værdier og animationer](frontend/public/manual/overview.png)

</div>

## Hvad kan den?

- 🖥️ **Overview** — anlæggets SVG-tegning med **live PLC-værdier**, animationer (farve, niveau, løbelys, tekst) og **betjening** af pumper, ventiler, omskiftere og setpunkter.
- ✏️ **Indbygget tegne-editor** — symbolbibliotek (proces, VVS, el, sol), **forbindelser** (rør og ledninger) der følger symbolerne, T-stykker, bøjningsradius, hjælpelinjer og fang.
- 🧩 **Symbol-guide i 6 trin** — tag, betjening, positioner, animationer, logikblokke, nøglelås og alarmer — uden at skrive kode.
- 🔔 **Alarmer** med prioritet, kvittering og historik · 📈 **Trends** med gemte visninger, middelkurver og dataanalyse · ⚡ **Energi** pr. dag/uge/måned · 🗓️ **Ugeprogrammer**.
- 🔌 **PLC'er og Modbus** — al kommunikation via PLC'ens REST API (+ SSE), også eksternt RS485-udstyr; kun SCADA-serveren taler med PLC'erne.
- 🔐 **Brugere og roller** (viewer, operatør, driftpanel, tekniker, admin) med adgang pr. tegning, audit-log, HTTPS, backup/restore og **OTA-opdatering** fra web-siden.
- 🍓 Kører som én systemd-service på en **Raspberry Pi** (4 eller 5) eller i en **Linux-VM** (anbefalet 16 GB RAM og 30 GB disk); frontend serveres statisk af FastAPI. Krav og profiler: [docs/PLATFORM_OG_KRAV.md](docs/PLATFORM_OG_KRAV.md).

## In English

HypervisionPLC SCADA is an open-source, self-hosted **web SCADA / HMI** for PLCs, built to run on a **Raspberry Pi** (4 or 5) or in a **Linux VM** (recommended: 16 GB RAM, 30 GB disk). Upload or draw an **SVG process diagram**, bind its elements to PLC tags and watch the plant **live** in the browser — with operator controls, **alarm management**, **trends** (historian), energy reports, weekly schedules and **Modbus** (incl. RS485 devices) via the PLC's REST API. It includes a built-in **SVG drawing editor** with a symbol library, pipes/wires that follow the symbols, T-pieces and guide lines, and a no-code symbol wizard for animations and interlocks. Stack: Python 3.13, FastAPI, SQLite, Svelte 5, TypeScript. Licensed under **AGPL-3.0**. The UI and manual are in Danish.

## Dokumentation

- [docs/RESEARCH_OG_DESIGN.md](docs/RESEARCH_OG_DESIGN.md) — research, design og faseplan
- [ARCHITECTURE.md](ARCHITECTURE.md) — lag og projektstruktur
- [FEATURES.md](FEATURES.md) — backlog
- **Brugermanual:** i programmet under **Bruger › Manual** (kilden er markdown i [frontend/src/manual/](frontend/src/manual/)). Skærmbillederne tages automatisk fra en kørende server: `cd frontend && SCADA_URL=https://<server> SCADA_USER=<admin> SCADA_PASS=… npm run manual:screenshots` (kun læsning).
- [docs/TRUSSELSMODEL.md](docs/TRUSSELSMODEL.md) — trusselsmodel, restrisici og procedure for sikkerhedsopdateringer; [docs/SIKKERHED_CI.md](docs/SIKKERHED_CI.md) — sårbarhedsscanning, SBOM og licenstjek
- [docs/REDUNDANS.md](docs/REDUNDANS.md) — hvorfor SCADA er én enhed, og opskrift på koldt reserve-setup; [docs/KATASTROFEOEVELSE.md](docs/KATASTROFEOEVELSE.md) — gendannelse på en ny maskine
- [docs/SYMBOLSTANDARD.md](docs/SYMBOLSTANDARD.md) — designet for symboler (guide, kontaktplaner, animationer) + [interaktiv prototype](docs/prototyper/symbolguide.html)

## Skærmbilleder

Billederne er de samme som i brugermanualen ([frontend/public/manual/](frontend/public/manual/)).

**Tegn** — tegne-editoren med værktøjslinje, tegneflade og panelerne Valgt element, Egenskaber, Objekter og Symboler

![Tegn: tegne-editoren](frontend/public/manual/tegn.png)

| Tegnehjælp og hjælpelinjer | Symbolbiblioteket |
|---|---|
| ![Tegn med gitter og fang](frontend/public/manual/tegn-gitter.png) | ![Symbolbiblioteket i Tegn](frontend/public/manual/tegn-symboler.png) |

**Symbol-guiden** — sæt et symbol op i 6 trin: tag, betjening, positioner, animationer, nøglelås og alarmer

| Animationer (trin 4) | Logikblok |
|---|---|
| ![Guiden trin 4: animationer](frontend/public/manual/guide-4.png) | ![Logikblok i guiden](frontend/public/manual/guide-logik.png) |

**Drift**

| Alarmer | Trends |
|---|---|
| ![Alarmer](frontend/public/manual/alarmer.png) | ![Trends](frontend/public/manual/trends.png) |

| Energi | Ugeprogrammer |
|---|---|
| ![Energi](frontend/public/manual/energi.png) | ![Ugeprogrammer](frontend/public/manual/ugeprogrammer.png) |

**Opsætning og system**

| Tags | Opdatering (OTA) |
|---|---|
| ![Tags](frontend/public/manual/tags.png) | ![System › Opdatering](frontend/public/manual/opdatering.png) |

## Udvikling

```sh
cd backend
py -3.12 -m venv .venv && .venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe -m pytest              # alle tests
.venv/Scripts/python.exe -m mock_plc --port 8081 # mock-PLC (login scada/scada123)
.venv/Scripts/python.exe -m app                  # SCADA-server på http://127.0.0.1:8000 (API-doc: /docs kræver SCADA_API_DOCS=1)
```

Frontend:

```sh
cd frontend
npm install
npm test            # vitest
npm run dev         # http://localhost:5173 (videresender /api og /ws til :8000)
npm run build       # → frontend/dist, som SCADA-serveren serverer (kopierer også SVG-Edit til public/svgedit/)
```

Eksempeltegninger: [docs/examples/](docs/examples/).

## Installation (Debian / Raspberry Pi OS / Linux-VM)

### Ny Raspberry Pi direkte fra GitHub

Installér **Raspberry Pi OS Lite (64-bit, trixie)**, tilslut netværk og kør:

```sh
curl -fsSL https://raw.githubusercontent.com/Jangreenlarsen/HypervisionPLC-SCADA/main/deploy/bootstrap.sh | sudo sh
```

Scriptet henter den nyeste [Release](https://github.com/Jangreenlarsen/HypervisionPLC-SCADA/releases) (færdigbygget pakke — intet Node.js på Pi'en), kontrollerer kontrolsummen og kører `deploy/install.sh`. Som standard sættes nginx med TLS (selvsigneret certifikat) op foran SCADA med Pi'ens hostnavn og IP — siden åbnes på `https://<pi-ens-ip>`. Til sidst vises adressen og engangsadgangskoden til `admin`. Valg sendes videre: `… | sudo sh -s -- --with-nginx scada.local 192.168.1.50` (andet navn/IP i certifikatet), `--with-mock-plc`, eller `--local-only` (ingen nginx; kun adgang fra Pi'en selv). En bestemt version: `… | sudo SCADA_VERSION=v3.13.0 sh`.

Releases bygges automatisk af GitHub Actions ([.github/workflows/release.yml](.github/workflows/release.yml)), når et tag `vX.Y.Z` pushes.

### Linux-VM (Debian 13)

Samme pakke og samme scripts som på en Pi: installér Debian 13 trixie (server, 64-bit), og kør `bootstrap.sh`-kommandoen ovenfor eller `deploy/install.sh`. Anbefalet VM: 4 vCPU, 16 GB RAM og 30 GB disk; hardwareprofilen *vm-16* foreslås automatisk og gør hjælperen (lokal LLM) tilgængelig. Diskbudget, hukommelse og tjekliste: [docs/PLATFORM_OG_KRAV.md](docs/PLATFORM_OG_KRAV.md).

### Fra en udpakket kopi af repoet

```sh
sudo sh deploy/install.sh                 # SCADA som systemd-service
sudo sh deploy/install.sh --with-mock-plc # + mock-PLC til test
```
```sh
sudo sh deploy/install.sh --with-nginx scada.laces.dk 10.1.1.31   # + nginx med TLS (selvsigneret certifikat; Let's Encrypt: docs/TLS_LETSENCRYPT.md)
```
Konfiguration: `/etc/hypervisionplc-scada.env`. Data: `/var/lib/hypervisionplc-scada`. Certifikat: `/etc/hypervisionplc-scada/tls/`.

### Opdatering via web-siden (OTA)

**Fra GitHub:** under **System › Opdatering** søger **Søg efter opdatering på GitHub** efter den nyeste Release; **Hent og klargør** henter og kontrollerer pakken (SHA256), som derefter installeres som nedenfor (trin 3). Kræver internet; slås fra med `SCADA_UPDATE_REPO=` i `/etc/hypervisionplc-scada.env`.

**Upload:**

Efter én installation med `deploy/install.sh` kan en admin opdatere serveren fra **System › Opdatering**:

1. Byg pakken på udviklingsmaskinen: `sh deploy/make-package.sh` → `scada-<version>-b<build>.tar`.
2. Upload den under System › Opdatering. Serveren kontrollerer pakken (sikre stier, version, nødvendige filer) og viser version og kontrolsum.
3. Tryk **Installér og genstart**. Der tages en backup, en lille root-tjeneste (`hypervisionplc-scada-update`) installerer pakken, genstarter og tjekker `/api/health`.
   Svarer den nye version ikke inden for 240 s, **rulles der automatisk tilbage** til forrige version — koden *og* dens Python-biblioteker; har den nye version ændret databasens skema, lægges kopien fra før opdateringen tilbage. Status og log vises på siden og i `/var/lib/hypervisionplc-scada-update/`.

Hver version ligger færdigbygget i sin egen mappe, `/opt/hypervisionplc-scada-releases/<version>-b<build>` (kode, venv, kompileret), og `/opt/hypervisionplc-scada` er et symlink, der skiftes atomisk. Der beholdes to versioner (aktuel og forrige, `previous`). Går strømmen midt i en opdatering, skifter `hypervisionplc-scada-recover.service` ved næste opstart til den forrige godkendte version. Python-bibliotekerne er låst i `backend/requirements.lock` (version og SHA256) og installeres fra hjulene i pakken uden internet. Manuel tilbagerulning: `scada-tool update rollback`; versionerne vises med `scada-tool status`.

Nedgradering understøttes ikke (databasen kan være opgraderet). Kontrolsummen beskytter mod beskadigelse — ikke mod en ondsindet admin, som via opdateringen i praksis kan køre kode som root.

### Opdatering af en server fra Windows

Deploy altid det der er committet — `git archive` giver LF-linjeskift uanset Windows-arbejdsmappen:

```sh
cd frontend && npm run build && cd ..
git archive --format=tar --prefix=scada/ HEAD > scada.tar
tar --force-local -rf scada.tar --transform 's,^,scada/,' frontend/dist
# kopiér scada.tar til serveren, pak ud og kør: sudo sh scada/deploy/install.sh [...]
```

Uden `wheels/` (som her) henter `install.sh` de låste biblioteker fra PyPI (stadig kontrolleret mod SHA256); `sh deploy/make-package.sh` giver en pakke med hjulene, der kan installeres uden internet.

## Licens

Copyright (C) 2026 Jan Green Larsen

HypervisionPLC SCADA er fri software: du kan videredistribuere og/eller ændre den under betingelserne i **GNU Affero General Public License v3.0 eller senere** (AGPL-3.0-or-later), som udgivet af Free Software Foundation. Se [LICENSE](LICENSE) for den fulde tekst.

Kører du en ændret version, som brugere tilgår over netværket (web-UI, REST API), kræver AGPL §13, at du tilbyder dem den tilsvarende kildekode. SCADA'ens web-UI viser derfor et link til kildekoden.

Tredjepartskomponenter beholder deres egne licenser, fx SVG-Edit (MIT), FastAPI (MIT), Svelte (MIT) og DOMPurify (Apache-2.0/MPL-2.0).
