# Trusselsmodel og sikkerhedsopdateringer (DOK-4)

Målgruppe: driftsansvarlig/integrator og sikkerhedsrevisor. Hver påstand peger på fil/kode. Alt, der ikke kan peges på, står under *Antagelser* eller *Restrisici* og er ikke en påstand om, at det er løst. Dokumentet er ikke en certificering (SCADA'en er hverken SIL/PL-certificeret eller IEC 62443-vurderet, jf. `docs/HYPERVISIONPLC_ANALYSE.md`: *SCADA'en må aldrig være en del af en sikkerhedsfunktion*).

## 1. Systemet og grænserne
Én systemd-service (`deploy/hypervisionplc-scada.service`, bruger `scada`) på Debian 13 / Pi OS trixie (`docs/PLATFORM_OG_KRAV.md`). Lagene står i `ARCHITECTURE.md`. Grænser, der behandles nedenfor:

| Id | Grænse | Protokol |
| --- | --- | --- |
| G1 | Browser ↔ SCADA | HTTPS (nginx, `deploy/nginx-hypervisionplc-scada.conf`) + REST `/api/*` + WebSocket `/ws/live` |
| G2 | SCADA ↔ PLC | PLC'ens REST API (+ SSE); kun `backend/app/plc/` |
| G3 | SCADA ↔ backup-destinationer | SFTP, SCP, FTP/FTPS, HTTPS PUT, SMB, NFS (`backend/app/services/backup_targets.py`) |
| G4 | OTA-pakker | `.tar` + `.sig` via upload, `scada-tool` eller GitHub Releases (`services/github_releases.py`) |
| G5 | Tjeneste (`scada`) ↔ root-hjælpere | anmodningsfiler + `.path`-enheder (`deploy/apply-*.sh`, `deploy/recover.sh`) |
| G6 | Fysisk adgang til maskinen | tastatur/SD-kort/disk |
| G7 | Udgående kald til alarmmodtagere og lokal LLM | webhook/SMTP (`services/notifier.py`), loopback (`llm/client.py`) |

## 2. Aktiver
| Aktiv | Hvor | Hvorfor det er værd at beskytte |
| --- | --- | --- |
| PLC-skrivninger (setpunkter, kommandoer) | `services/operate.py`, `api/operate.py` | Påvirker fysisk proces |
| PLC-adgangskoder/tokens, backup-destinationers adgangskoder/SSH-nøgler, sessionsnøgle | `data/secrets.json` (0600, `storage/secrets.py`) | Giver adgang til PLC'er og backupmål |
| Brugerkonti (scrypt-hash), PIN-hash, API-nøglehash, audit | `scada.db` | Adgangskontrol og sporbarhed |
| Tegninger, bindinger, tags | `scada.db`, SVG-filer | Integritet af det operatøren ser og betjener |
| Historik (trends, alarmer) | `trends.db`, `scada.db` | Dokumentation af driften |
| Udgiverens private signeringsnøgle | kun hos udgiveren (`docs/UDGIVELSESPROCES.md` › *Nøglerne*) | Den, der har den, kan få kode kørt som root på alle anlæg |
| Tilgængelighed af overblik og alarmer | hele tjenesten | Se `docs/REDUNDANS.md` |

## 3. Aktører
Anonym på nettet; autentificeret bruger med lav rolle (viewer/operator/panel); teknikere (engineer) og admin; ondsindet eller kompromitteret tegningsfil; kompromitteret SCADA-proces (`scada`); kompromitteret GitHub-konto/leverandørkæde; angriber med netværksadgang til PLC'ens net; person med fysisk adgang. Roller: `ROLES`/`ROLE_LEVEL` i `backend/app/services/auth.py:37-41` (`panel` har operatørens rettigheder; viewer/operator/panel kan begrænses til udvalgte tegninger, `SCOPABLE_ROLES`).

## 4. Trusler og modforanstaltninger pr. grænse (STRIDE)

### G1 Browser ↔ SCADA
| Trussel | Modforanstaltning (kode) |
| --- | --- |
| **S** Gættede/stjålne adgangskoder | scrypt med salt (`services/auth.py:44,79`); login-låsning pr. (bruger, IP), pr. IP og pr. bruger på tværs af IP, forsøg reserveres før scrypt, samtidighedsgrænse på scrypt (`auth.py:46-69,189`); låsen rammer ikke kendte enheder, så admin ikke kan låses ude (BUGS.md, SIK-3) |
| **S** Falsk klient-IP (`X-Forwarded-For`) | Uvicorn uden proxy-headere; IP læses kun i `backend/app/clientip.py` med betroede proxyer (SIK-3) |
| **S** Session-kapring | Tilfældigt token i HttpOnly-cookie, kun SHA-256 gemmes (`auth.py:4`); `Secure` med `SCADA_COOKIE_SECURE` (`config.py:71`, advarsel ved opstart `config.py:142-153`); absolut levetid pr. rolle, 12 t engineer/admin, 24 t viewer/operator (SIK-6, FEATURES.md) |
| **T/E** CSRF | Same-origin-regel for ændrende kald (`backend/app/api/origin.py`), også på `/ws/live` (SIK-7, `api/live_ws.py`, test `tests/test_live_ws_security.py`) |
| **E** Rolleoverskridelse | Rolletjek i API-laget (`api/operate.py`: `Depends(OPERATOR)`); tegnings-scope (`services/scope.py`); sidste-admin-beskyttelse (`ARCHITECTURE.md`, lag 3) |
| **T** Skadelig SVG (XSS, XXE, ekstern ressource) | Serverens hvidliste-sanering og defusedxml (`services/svg_sanitize.py:1-17`, test `tests/test_svg_sanitize.py`); DOMPurify i frontend (`ARCHITECTURE.md`, lag 1); tegningens CSS scopes, så den ikke kan skjule UI (SIK-10, BUGS.md v6.38.1); rå SVG serveres med `default-src 'none'` og `nosniff` (`api/drawings.py:177`) |
| **T** Injektion via UI-svar | CSP, `X-Frame-Options`, `nosniff` i nginx (`deploy/nginx-hypervisionplc-scada.conf:46-51`); HSTS kan slås til med rigtigt certifikat (SIK-11, `docs/TLS_LETSENCRYPT.md`); CSV-eksport neutraliserer formler (`app/csvsafe.py`, SIK-9); `/docs` og `/openapi.json` kun med `SCADA_API_DOCS=1` (SIK-11) |
| **I** Fortrolige data til lav rolle | Hemmeligheder returneres aldrig, kun om de er sat (CLAUDE.md regel 3); begrænsede brugere ser kun egne PLC'er og kun PLC-fejltekst som engineer/admin (SIK-7) |
| **R** Benægtelse | Audit af alle skrivninger, også afviste, med forsøg skrevet før PLC-kaldet (`services/operate.py:11,425`, `services/audit.py`) |
| **D** Byger | Grænser for WebSocket: 10 forbindelser pr. session, subscribe-byger, tællere i `/metrics` (SIK-7); 429 uden at beregne ved IP-grænse (`auth.py:51`) |

### G2 SCADA ↔ PLC
| Trussel | Modforanstaltning (kode) |
| --- | --- |
| **S/I** Aflytning, uautoriseret server | Login → Bearer-token; adgangskoden forlader aldrig serveren (`ARCHITECTURE.md`, princip 2). TLS-verifikation kan slås til/fra pr. PLC (`verify_tls`, `plc/client.py:77-88`, `services/manager.py:94`). **PLC'ens API er i dag ofte ren HTTP** — se *Restrisici* |
| **T** Forkert/ukontrolleret skrivning | min/max håndhæves i backend, `is not None` så 0 er gyldig (`services/operate.py:7,438`); kun rolle `operator` og opefter (`api/operate.py:45`); udfald "ukendt" registreres som `uncertain` (`operate.py:72`) |
| **E** Stjålne PLC-hemmeligheder følger med ved omadressering | Gemt adgangskode/token slettes, når PLC'ens skema/vært/port ændres uden ny værdi (SIK-5, BUGS.md v6.35.0) |
| **D** Oversvømmelse af PLC'en (lille ESP32) | Rate-budget ≤ 5 req/s pr. PLC, backoff (`plc/ratelimit.py`, `ARCHITECTURE.md` lag 4a) |
| **R** Spor | Alle skrivninger i audit-loggen og struktureret log (CLAUDE.md regel 7) |

### G3 SCADA ↔ backup-destinationer
| Trussel | Modforanstaltning (kode) |
| --- | --- |
| **S** Falsk server | SSH-værtsnøgle pinnes (`backup_targets.py:276-279`) og nulstilles ved ændret vært/metode (`:159`); gemt adgangskode slettes, når host/port/url/share/export ændres (SIK-5) |
| **I** Læk af backupindhold | Katastrofekopien (indeholder hash af adgangskoder/PIN/API-nøgler og audit) sendes kun, hvis den er slået til pr. destination (standard: fra), filrettigheder 0600 (`docs/KATASTROFEOEVELSE.md`); `secrets.json` er aldrig i nogen backup; fejltekster renses for hemmeligheder (`backup_targets.py:1-6`) |
| **T** Halve/forkerte filer | `navn.part` omdøbes til sidst; oprydning rører kun egne filnavne (`backup_targets.py:8-10`); gendannelse kontrollerer `integrity_check`, skema og komprimeringsbombe-loft (`docs/KATASTROFEOEVELSE.md`, øvelse trin 4) |
| **D** Fuld disk | Pladscheck før kopi (`docs/PLATFORM_OG_KRAV.md`, tabellen *Sikkerhedskopier*) |

### G4 OTA-pakker (forsyningskæde)
| Trussel | Modforanstaltning (kode) |
| --- | --- |
| **S/T** Falsk eller manipuleret pakke (kompromitteret tjeneste eller GitHub) | ed25519-signatur over `HVSCADA-SIG-1`-tekst (kind, navn, SHA256, version/build); kontrolleres af root-hjælperen mod `/etc/hypervisionplc-scada/keys/*.pem` før noget udpakkes (`deploy/apply-update.sh:356`, `deploy/apply-llm.sh`, `backend/app/services/signing.py`, `docs/UDGIVELSESPROCES.md` › *Signerede pakker*; test `tests/test_signing.py`) |
| **T** Nedgradering til sårbar version | Nedgraderingsværn på build (`apply-update.sh:333`); tilbage kun med `scada-tool update rollback` |
| **T** Misbrug af nødudgang | `allow-unsigned` er bundet til én pakkes SHA256, udløber efter 1 time, root-ejet 0600 og forbruges ved næste anmodning (`UDGIVELSESPROCES.md`, *Regler på anlægget*) |
| **T** Sårbare eller ukontrollerede afhængigheder | Låst med hashes (`backend/requirements.lock`, SIK-8), hjul i pakken, installation offline med `--no-index --require-hashes` (`deploy/install.sh`, `deploy/fetch-wheels.sh`); CI-jobbet `security` (pip-audit, npm audit, SBOM, licenser — `docs/SIKKERHED_CI.md`, SIK-13) |
| **I** Lækket privat nøgle | Procedurer for nøgleskift og tilbagekaldelse (`UDGIVELSESPROCES.md` › *Nøgleskift*, manual `frontend/src/manual/13-system.md`). Nøglen ligger kun hos udgiveren og i GitHub-secret `SCADA_SIGNING_KEY` (`release.yml`) |
| **E** Hentning fra uventet kilde | `github_releases.py`: kun `api.github.com`/`github.com` i `SCADA_UPDATE_REPO`, kun admin, https, størrelses- og tidsgrænse, SHA256 og `.sig` (`ARCHITECTURE.md`, lag 3) |

### G5 Root-hjælpere (tjeneste → root)
Tjenesten kører uprivilegeret med `NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`, `PrivateDevices` m.fl. og kun datamappen skrivbar (`hypervisionplc-scada.service:36-46`). Root-arbejde sker kun i hjælpere udløst af `.path`-enheder (`deploy/hypervisionplc-scada-*.path`).

| Trussel | Modforanstaltning (kode) |
| --- | --- |
| **E** Symlinks/hardlinks/FIFO i mapper, tjenesten ejer | Anmodning og pakke flyttes ind i root-ejet arbejdsmappe, kun almindelige filer, symlinks afvises (`apply-update.sh:7-11,81-88,428`); `backend/app/safeio.py` (dir_fd, `O_NOFOLLOW`, `O_EXCL`) i `scada-tool`/`scada-maint`; databasen åbnes som tjenestebrugeren (SIK-1, SIK-2, BUGS.md v6.24.0; tests `tests/test_safeio.py`) |
| **T** Usanerede felter i anmodninger | Hjælperen bygger den signerede tekst af validerede felter og SHA256 af sin egen kopi (`apply-update.sh:320-356`) |
| **D** Afbrudt opdatering | Atomare release-mapper, symlink-skift, automatisk tilbagerulning, genopretning ved opstart (`deploy/recover.sh`, `hypervisionplc-scada-recover.service`, DRI-1) |

### G6 Fysisk adgang
Der er **ingen diskkryptering og ingen beskyttelse mod en person med fysisk adgang** i løsningen; en person med adgang til SD-kort/disk kan læse `secrets.json` og databasen. Det eneste, koden gør, er at holde filerne `0600` (`storage/secrets.py:90,109,132`) og at undgå hemmeligheder i backups. Se *Restrisici*.

### G7 Udgående kald
`notifier.py`: kun http/https og SMTP til admin-sat adresse, `trust_env=False`, 10/15 s tidsgrænse, adresse/token skriv-kun og aldrig i log (`ARCHITECTURE.md`, lag 3). Accepteret risiko: admin kan pege på interne adresser (`ARCHITECTURE.md`, samme afsnit). LLM: kun loopback, ingen hemmeligheder eller skriveadgang til LLM'en (`ARCHITECTURE.md`, lag 4c).

## 5. Antagelser
1. **Anlægsnettet er isoleret fra internettet** og adskilt fra kontornettet; SCADA'en og PLC'erne står på et net, hvor kun betroede enheder kan nå dem. Der er intet i koden, der håndhæver det.
2. **Browserne kommer via TLS** (nginx, `install.sh --with-nginx`). Uden TLS og `SCADA_COOKIE_SECURE` advarer serveren ved opstart (`config.py:142-153`), men kører.
3. **PLC'ens API kan være uden TLS** (ESP32 med begrænset flash, `docs/HYPERVISIONPLC_ANALYSE.md`). Beskyttelsen er netværksisolation.
4. Root på SCADA-maskinen og udgiverens private nøgle er betroede.
5. Driftsansvarlig følger `docs/UDGIVELSESPROCES.md` og tager de manuelle trin (gem `secrets.json`/`settings.json`, `docs/KATASTROFEOEVELSE.md`).
6. SCADA'en indgår aldrig i en sikkerheds- eller nødstopfunktion.

## 6. Kendte restrisici
| Risiko | Konsekvens | Afbødning/status |
| --- | --- | --- |
| PLC-API uden TLS og med Bearer-token i klartekst på anlægsnettet | Aflytning/afspilning på nettet kan give PLC-adgang | Netværksisolation (antagelse 1); `verify_tls` hvis PLC'en får TLS |
| Ingen diskkryptering; `secrets.json` i klartekst (0600) | Fysisk tyveri afslører PLC-adgang | Fysisk beskyttelse; skift PLC-adgangskoder ved tyveri |
| Ingen to-faktor-login | Stjålen adgangskode er nok | Login-låsning, sessionsloft; kun scrypt-adgangskoder (grep `totp`/`2fa` i `backend/app` giver ingen kode). Accepteret restrisiko: MFA er udskudt efter beslutning 2026-12-04 (FEATURES NY-9) |
| Kompromitteret udgiverkonto + stjålen privat nøgle | Kode som root på alle anlæg | Nøglen er kun hos udgiveren og i GitHub-secret; tilbagekaldelse kræver root på hvert anlæg (`UDGIVELSESPROCES.md`) |
| paramiko 3.5.1 (PYSEC-2026-2858, SHA-1 i RSA) | SCADA bruger kun Ed25519-klientnøgler | Undtaget til 2027-01-31 (`.github/security/pip-audit-ignore.txt`); opgradering planlagt (FEATURES.md, *Opgradér paramiko til 5.x*) |
| Admin kan afprøve interne adresser via webhook-test | SSRF mod LAN | Accepteret, kun admin (`ARCHITECTURE.md`, lag 3) |
| PIN-hash (korte koder) kan knækkes offline af den, der får katastrofekopien | Omgåelse af nøglelås | Katastrofekopi sendes kun til destinationer, der selv slår den til (`KATASTROFEOEVELSE.md`) |
| Én enhed, ingen hot standby | Tab af overblik, ikke af proces | `docs/REDUNDANS.md` |
| Ingen automatisk afhængigheds-opdatering (ingen dependabot-konfiguration i `.github/`) | Sårbarheder opdages kun ved CI-kørsel | CI kører ved hvert push/PR og ved hver udgivelse; en periodisk kørsel er ikke sat op |

## 7. Procedure for sikkerhedsopdateringer
**Opdagelse.** (1) CI-jobbet `security` (`.github/workflows/ci.yml`, `docs/SIKKERHED_CI.md`) kører `pip-audit` mod `backend/requirements.lock` og `npm audit` på hvert push/PR og som del af hver udgivelse (`release.yml` har `needs: ci`); høj/kritisk i produktion eller en kendt Python-sårbarhed uden undtagelse fejler bygningen. (2) Egen analyse/review (`docs/ANALYSE_*.md`, reviewer-agent ved auth/skrivninger/sikkerhed, CLAUDE.md). (3) Meldinger fra brugere/integratorer — registreres i `BUGS.md`.

**Vurdering.** Registrér straks i `BUGS.md` (CLAUDE.md regel 2). Vurdér berørt grænse (afsnit 4), om fejlen er nåbar (fx *SCADA bruger kun Ed25519*, som i undtagelsen for paramiko) og prioritet: P0 = vej til root eller PLC-skrivning uden rettighed; P1 = omgåelse af auth/session; P2 = øvrige (skalaen følger `BUGS.md`/`FEATURES.md`). Kritisk review før commit.

**Rettelse.** På `dev`: ret årsagen og hele fejlklassen, opgradér det låste bibliotek (`deploy/lock_deps.sh --upgrade`, ny låsefil med hashes), tests, `docs/QUALITY_CHECKLIST.md`. PATCH-version for fejl (`deploy/bump_version.py patch`).

**Udgivelse.** Merge til `main` efter Jans accept, tag udløser `release.yml`: hele CI inkl. `security`, pakke med hjul, **signering** med udgiverens nøgle, SHA256, `.sig` og SBOM'er (CycloneDX) lagt på GitHub-udgivelsen (`release.yml:80`). Anlæg opdateres via System › Opdatering eller `scada-tool update apply FIL.tar --sig FIL.sig` (backup og automatisk tilbagerulning), på et aftalt tidspunkt (`docs/UDGIVELSESPROCES.md`, *To faser*).

**Besked til brugere.** `RELEASE_NOTES.md` har en post for versionen (bliver udgivelsesteksten, `release.yml:66-68`) og nævner sikkerhedsrettelser uden at give en opskrift til angreb før udgivelsen er ude. Ved en nøglekompromittering: følg *Mistet eller lækket nøgle* i `UDGIVELSESPROCES.md` og manualen, kap. 13. Der er ingen automatisk varsling til anlæg; driftsansvarlig skal selv læse udgivelsesnoterne (se restrisici).

**Undtagelser i `.github/security/`.**
- `pip-audit-ignore.txt`: `ID | begrundelse | udløbsdato`. Datoen er påkrævet og kort; er den passeret, fejler CI (`deploy/pip_audit_ignores.py`), og en udløb inden for 14 dage giver advarsel. Ved udløb: ret biblioteket eller forny med ny begrundelse og dato. Den nuværende udløber 2027-01-31 og har en åben opgave i `FEATURES.md`.
- `license-exceptions.txt`: `pakke | licens | begrundelse`; gælder kun den præcise licenstekst, så en senere licensændring fejler igen (`deploy/check_licenses.py`). Nye afhængigheder kræver Jans OK (CLAUDE.md).
- npm: ingen undtagelsesfil; ret afhængigheden eller dokumentér i `BUGS.md` og aftal midlertidig lempelse med Jan.
- Hver undtagelse skal have en ejer og en opfølgningsopgave i `FEATURES.md`/`BUGS.md`; gennemgå filerne ved hver MINOR-udgivelse (arbejdsregel, ikke håndhævet af kode).
