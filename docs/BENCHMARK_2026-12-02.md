# SCADA-benchmark 2026-12-02 — v6.33.0 b0481

Commit: 7b65cd4 · Kriterie-version: 1 · Forrige rapport: BENCHMARK_2026-11-29.md · UI set: demoen scada.laces.dk — Overview *varme* (deaktiveret) og *vandvaerk* ved 1600 px, *vandvaerk* ved 500 px, Alarmer og Trends ved 1600 px; desuden Status, Backup, Tegninger og System › Hjælper ved 1600 px under releases i dag

Selvvurdering mod branchens forventninger (ISA-101, ISA-18.2/EEMUA 191, IEC 62443 m.fl.). Ikke en certificering og ingen sikkerhedsklassificering (SIL).

Kørt efter bølge 1-4 i `docs/ANALYSE_2026-11-29.md` (v6.24.0-v6.33.0). SIK-4 (signerede pakker) er bevidst udskudt.

## 1. Resumé

| Gruppe | Score | Forrige | Δ | Kritiske (K) opfyldt |
|---|---|---|---|---|
| A. HMI-design | 83 % | 79 % | +4 | 4 af 5 |
| B. Alarmstyring | 82 % | 82 % | 0 | 5 af 5 |
| C. Styring og operatørhandlinger | 88 % | 81 % | +7 | 3 af 3 |
| D. Data, trends og integration | 86 % | 79 % | +7 | 3 af 3 |
| E. Cybersikkerhed | 71 % | 67 % | +4 | 5 af 7 |
| F. Pålidelighed og drift | 83 % | 61 % | +22 | 3 af 3 |
| G. Konfiguration og vedligehold | 86 % | 86 % | 0 | 2 af 2 |
| **Samlet** | **82 %** | 76 % | +6 | **25 af 28** |

Score = sum af vurderinger / (2 × relevante kriterier). U tæller som 0. Samlet: 108 af 132 point, 66 kriterier, ingen markeret – eller U.

Bølge 1-4 har løftet otte kriterier, heraf seks kritiske. Kun tre kritiske krav mangler nu: A6, E2 og E5.

## 2. Positionering

1. **Klar til nu:** små og mellemstore, ikke-sikkerhedskritiske anlæg (vandværk, varmeanlæg) med få HypervisionPLC'er på et lukket netværk. Betjeningen er nu sikker over for forældede værdier og dobbeltklik. Serveren genstarter selv, genopretter puls og ugeprogram, og en afbrudt opdatering efterlader aldrig en halv installation.
2. **Bør endnu ikke bruges til:** anlæg med krav om IEC 62443-niveau sikkerhed. Opdateringspakker er ikke signeret, så en kompromitteret webtjeneste kan stadig få kode kørt som root (E5, E8), og sessioner har ingen absolut levetid (E2). Heller ikke til anlæg, der kræver redundans (F5), eller hvor driftpanelet er eneste skærm (A6).
3. **Adskiller sig positivt fra typiske lette web-HMI'er** (vurdering):
   - roller og scope håndhæves i backend
   - audit som "forsøg" før PLC-kaldet, med udfaldet ved timeout
   - ISA-18.2-alarmstyring
   - atomar OTA med tilbagerulning, testet i CI mod den forrige udgivelse
   - systemd-watchdog og dyb health
   - et stort automatisk testsæt i CI
4. **Skal først til for næste niveau:** signerede pakker (SIK-4, løfter E5 og E8), absolut sessionslevetid og WebSocket-grænser (SIK-6, SIK-7), backup til katastrofegendannelse med en øvelse (DRI-2, F9), og ramme i driftpanelet (BET-7, A6).

## 3. Styrker

1. **F1, F2, F8**: selvhelende drift.
   - Pulstilstand og ugeprogrammer genoprettes efter genstart (`services/operate.py:120-201`, `test_restart_safety.py:145,273`).
   - En død PLC opdages på sekunder (`plc_runtime.py:402-440`, `test_data_quality.py:36`).
   - Atomar OTA med symlink, genopretning efter strømsvigt og CI-test af overgangen (`deploy/recover.sh`, `.github/ci/ota-test.sh`, `test_tool_releases.py`).
   - Watchdog og hukommelsesloft (`app/sdnotify.py`, `deploy/hypervisionplc-scada.service`).
2. **C2, C3, C5, C8**: sikker betjening.
   - Enter kun fra feltet, live-værdi i dialogen og sendespærre (`lib/safeOperate.ts`, `safeOperate.test.ts`).
   - Forventet tilstand afvises ved afvigelse (`services/operate.py:436-450`).
   - Audit som forsøg, og ubekræftet skrivning meldes med tilbagelæsning (`test_write_outcome.py`).
3. **A8, D4**: forældede data og kvalitet.
   - Gråtone med "data forældet siden" og heartbeat (`Overview.svelte`, `live.test.ts:62`, `test_alarms.py:400`).
   - En deaktiveret PLC giver `unknown`, og eksterne værdier markeres forældede (`test_restart_safety.py:76`, `test_data_quality.py:228-295`).
4. **B1-B6, B8**: alarmstyring efter ISA-18.2 (`services/alarms.py`, `test_alarm_history.py`, `test_alarm_shelf.py`, `test_alarm_rationale.py`).
5. **E1, G3**: login-låsen kan ikke omgås med forfalskede headere (`app/clientip.py:100-131`, `test_clientip.py:193`). CI kører pytest, ruff, mypy, vitest, svelte-check, build og OTA-test på hvert push (`.github/workflows/ci.yml`).

## 4. Huller, rangeret

Sorteret K før V før N, derefter laveste vurdering først, og ved lighed efter ID. Højst 15 rækker; øvrige huller står kun i afsnit 6. Opgave-ID'er henviser til `docs/ANALYSE_2026-11-29.md` og `FEATURES.md`.

| ID | Pri | Hul | Evidens | Forslag | Indsats (S/M/L) |
|---|---|---|---|---|---|
| A6 | K | Driftpanelet mangler fast ramme (PLC-status, tid, bruger, alarmklokke) | `App.svelte:172-184` | Ramme i panel-tilstand (BET-7) | S |
| E2 | K | Glidende session uden absolut levetid | `api/auth.py:109-122`, `services/auth.py:358-364` | Absolut levetid pr. rolle (SIK-6) | S |
| E5 | K | Root kører den usignerede pakkes `install.sh` | `deploy/apply-update.sh:297`, BUGS.md:10 | Signerede pakker (SIK-4) | M |
| A3 | V | Farveuafhængighed ikke testet | `lib/symbolUi.ts:29` | Test af tilstand uden farve (UI-6) | S |
| A9 | V | To-positioner skifter direkte; ingen faceplate | `Overview.svelte:400-409` | Faceplate-dialog (NY-7) | L |
| A12 | V | Ingen natvisning; tegningen meget lille ved 500 px | set i UI (500 px) | Natvisning og bedre smal visning (NY-10) | M |
| B7 | V | Ingen alarmrate eller top-N i UI | `services/metrics.py:77-81` | Alarm-KPI på Status (NY-1) | M |
| B9 | V | Intet lydsignal | `App.svelte:214-216` | Valgfri lyd og `aria-live` (NY-2) | S |
| B10 | V | Ændring af alarmgrænser auditeres uden gammel værdi | `api/routes.py:304-309` | Gammel og ny værdi i audit (NY-3) | S |
| B11 | V | Notifikation uden eskalering | `services/notifier.py:262` | Eskalering ved ukvitteret alarm (NY-4) | M |
| C4 | V | Driftsart (manuel/auto) er ikke et eget begreb | `services/symbol_operate.py:84-97` | Fælles driftsart (NY-7) | L |
| D2 | V | Ingen nedsampling i lageret | `storage/trends_db.py:193` | Rollup af gammel historik (NY-5) | M |
| E8 | V | Pakken er ikke signeret | `apply-update.sh:117-122,285-291` | Signering (SIK-4) | M |
| E9 | V | Ingen sårbarhedsscanning eller SBOM | `backend/requirements.lock`, `ci.yml:75` | pip-audit/npm audit og SBOM i CI | S |
| E11 | V | Ingen trusselsmodel eller patch-procedure | `docs/UDGIVELSESPROCES.md:18` | Trusselsmodel og procedure (DOK-4) | S-M |

## 5. Ændringer siden forrige

Forbedret (otte ID'er, +8 point):

| ID | Ændring | Hvorfor | Version |
|---|---|---|---|
| A8 | 1 → 2 | Gråtone, "data forældet siden hh:mm:ss", heartbeat og klientvagt (UI-1) | v6.29.0 |
| C2 | 1 → 2 | Enter kun fra feltet, reaktiv dialog med forventet tilstand og sendespærre (BET-1/2/3) | bølge 1b |
| E1 | 1 → 2 | Klient-IP fra betroede proxyer, `proxy_headers=False` og lås pr. brugernavn (SIK-3) | bølge 1a |
| D4 | 1 → 2 | Deaktiveret PLC giver `unknown`, og forældede eksterne værdier markeres (DAT-1, DAT-6) | bølge 1c/3 |
| F1 | 1 → 2 | Puls og ugeprogram genoprettes efter genstart (GEN-1/2), genopretning efter strømsvigt under OTA, `quick_check` og watchdog (DRI-1, DRI-5) | v6.30.0-v6.31.0 |
| F2 | 1 → 2 | Poll-cyklussen afbrydes ved første forbindelsesfejl (DAT-3) | bølge 3 |
| F7 | 1 → 2 | timesyncd installeres, og ugeprogram og trend-oprydning venter på uret (TID-1) | bølge 3 |
| F8 | 1 → 2 | Atomar OTA med tilbagerulning af kode, biblioteker og database, testet i CI (DRI-1, SIK-8) | v6.30.0 |

Uændret trods arbejde: E5 og E8 står på 1. Symlink-hullerne er lukket (SIK-1/2) og OTA'en er atomar, men en usigneret pakke kører stadig som root. Først SIK-4 løfter dem.

Forværret: ingen. Kriterie-versionen er uændret (1), så alle ID'er kan sammenlignes.

## 6. Detaljer pr. gruppe

Stier uden præfiks ligger under `backend/app/` eller `frontend/src/`.

### A. HMI-design

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| A1 | K | 2 | `pages/Overview.svelte:790-812`, `lib/drawingTree.test.ts`, `test_drawing_hierarchy.py` | Brødkrumme og undertegninger |
| A2 | V | 2 | `app.css:1-19`, `lib/symbols.test.ts:174-182`; set i UI | Grå flader; farve til afvigelse |
| A3 | V | 1 | `lib/symbolUi.ts:29`, `lib/symbolOverlay.ts:89` | Glyffer findes; ingen test af farveuafhængighed |
| A4 | K | 2 | `lib/symbols.ts`, `lib/symbolSimLibrary.test.ts:12-30` | Bibliotek med fælles standard |
| A5 | V | 2 | `lib/animate.ts:26-42`, `lib/animate.test.ts:18-29` | Enhed, decimaler, område |
| A6 | K | 1 | `App.svelte:172-184`, `Overview.svelte:757-765` | Topbar OK; driftpanel uden ramme |
| A7 | K | 2 | `lib/symbolUi.ts:29`, `test_symbol_runtime.py:52,63,123` | Tilstand pr. symbol |
| A8 | K | 2 | `lib/live.ts:43`, `Overview.svelte:739,826-828`, `live.test.ts:62`, `test_alarms.py:400`; set i UI | Gråtone, forældet-tidspunkt, heartbeat |
| A9 | V | 1 | `Overview.svelte:400-409` | Dialog ved setpunkt; ingen faceplate |
| A10 | N | 2 | `lib/viewport.test.ts:21-30`, `Overview.svelte:778-781` | Zoom, pan, hierarki |
| A11 | V | 2 | `pages/DrawEditor.svelte`, `test_drawings_api.py`, `test_svg_sanitize.py` | Upload, editor, binding |
| A12 | V | 1 | ingen `prefers-color-scheme`/`data-theme`; set i UI (500 px) | Ingen natvisning; lille ved 500 px |

### B. Alarmstyring

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| B1 | K | 2 | `services/alarms.py:41-46`, `test_alarms.py:246-280`; set i UI | Høj/Medium/Lav |
| B2 | K | 2 | `services/alarms.py:1-20`, `test_alarms.py:94,114,125` | Fire tilstande |
| B3 | K | 2 | `services/alarms.py:403-422`, `test_alarms.py:103-105` | Bruger og tid; bulk kræver `all: true` |
| B4 | K | 2 | `api/alarms.py:147-182`, `test_alarm_history.py:43-200` | Søgning, filtre, CSV |
| B5 | V | 2 | `services/alarms.py:472-516`, `test_alarm_shelf.py:144,304`; set i UI | Udsættelse med audit |
| B6 | V | 2 | `services/tags.py:19-45`, `test_alarm_rationale.py:14-144` | Konsekvens, handling, svartid |
| B7 | V | 1 | `services/metrics.py:77-81`, `pages/Status.svelte:91-92` | Tællere; ingen rate eller top-N |
| B8 | K | 2 | `services/alarms.py:71-72,93-110`, `test_alarms.py:41,134` | Dødbånd og forsinkelse |
| B9 | V | 1 | `App.svelte:214-216`, `app.css:162-171` | Blink; ingen lyd |
| B10 | V | 1 | `api/routes.py:304-309` | Audit uden gammel værdi |
| B11 | V | 1 | `services/notifier.py:1-9,262`, `test_notifier.py:131-264` | Webhook og e-mail; ingen eskalering |

### C. Styring og operatørhandlinger

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| C1 | K | 2 | `api/auth.py:34-44`, `api/operate.py:15`, `test_operate.py:226` | Roller og scope i backend |
| C2 | K | 2 | `services/operate.py:418-424,436-450`, `lib/safeOperate.ts:7`, `safeOperate.test.ts:15-34`, `test_operate.py:97,450` | BET-1/2/3 løst; puls uden bekræftelse som standard |
| C3 | K | 2 | `services/operate.py:467,480,492`, `services/audit.py:16-17,51-69`, `test_write_outcome.py:124,141` | Forsøg, udfald og `uncertain` |
| C4 | V | 1 | `services/symbol_operate.py:84-97,247-248` | Interlock; ingen driftsart |
| C5 | V | 2 | `services/operate.py:472-486`, `test_operate.py:177,450` | Lås pr. tag og forventet værdi |
| C6 | N | 1 | `services/symbol_operate.py:66-74` | Spærring pr. tegning/symbol |
| C7 | V | 2 | `api/schedules.py:39-54`, `services/schedules.py:314`, `test_schedules.py:95,145` | Ugeprogrammer med audit; venter på uret |
| C8 | V | 2 | `services/operate.py:47,60-76`, `test_write_outcome.py:83-116` | Udført, afvist, timeout, ubekræftet |

### D. Data, trends og integration

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| D1 | K | 2 | `pages/Trends.svelte:365-424`, `test_trends.py`; set i UI | Flere kurver, zoom, periode |
| D2 | V | 1 | `services/trends.py:44,193-195`, `storage/trends_db.py:193` | 30 dage; ingen nedsampling i lageret |
| D3 | V | 2 | `api/trends.py:124-135`, `api/alarms.py:177-194`, `api/energy.py:73-91` | CSV; energi uden formelværn (SIK-9) |
| D4 | K | 2 | `services/manager.py:106-115`, `services/plc_runtime.py:581-598`, `test_restart_safety.py:76`, `test_data_quality.py:228,256,295` | P-03 og P-13 lukket med test |
| D5 | N | 1 | `services/energy.py:1-20`, `test_energy.py` | Kun energi- og tællerrapporter |
| D6 | V | 2 | `api/integration.py:1-5,22,165`, `test_integration.py` | Versioneret læse-API |
| D7 | K | 2 | `services/tags.py:15,95-99`, `services/expression.py`, `test_tagsource.py` | Fuld tagmodel, beregnede tags |

### E. Cybersikkerhed

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| E1 | K | 2 | `services/auth.py:42,75,124,180,324-329`, `app/clientip.py:100-131`, `__main__.py:15`, `test_clientip.py:193,207,257` | XFF-omgåelse lukket; lås pr. brugernavn |
| E2 | K | 1 | `api/auth.py:109-122`, `services/auth.py:358-364`, `test_auth.py:130,157` | Cookie-flag; ingen absolut levetid |
| E3 | K | 2 | `deploy/nginx-hypervisionplc-scada.conf:28-35`, `services/tls_admin.py` | TLS 1.2/1.3; HSTS mangler (SIK-11) |
| E4 | K | 2 | `services/plcs.py:56`, `.gitignore:5`, `test_api.py:49` | Skriv-kun; følger ny adresse (SIK-5) |
| E5 | K | 1 | `deploy/hypervisionplc-scada.service:17,33-43`, `apply-update.sh:117-122,297` | Hærdet; usigneret pakke giver root |
| E6 | K | 2 | `ARCHITECTURE.md:8`; PLC-HTTP kun i `app/plc/` (`manager.py` bruger httpx kun som type) | Ingen browservej til PLC |
| E7 | V | 2 | `api/auth.py:105-108,150-177`, `api/system_config.py:79-180` | Login, rettigheder, konfiguration |
| E8 | V | 1 | `apply-update.sh:117-122,285-291`, `deploy/recover.sh`, `.github/ci/ota-test.sh` | Atomar med rollback; ingen signatur |
| E9 | V | 1 | `backend/requirements.lock`, `.github/workflows/ci.yml:44,75` | Låst med hashes; ingen scanning/SBOM |
| E10 | K | 2 | `main.py:106-111,347-350`, `services/svg_sanitize.py`, `test_auth.py:166` | Origin-tjek og sanering; WS uden Origin (SIK-7) |
| E11 | V | 1 | `docs/ANALYSE_2026-11-29.md`, `docs/UDGIVELSESPROCES.md:18` | Ingen trusselsmodel eller patch-procedure |
| E12 | N | 0 | grep totp/mfa/webauthn: ingen | Ingen flerfaktor |

### F. Pålidelighed og drift

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| F1 | K | 2 | `deploy/hypervisionplc-scada.service`, `services/operate.py:120-201`, `test_restart_safety.py:145,273`, `deploy/recover.sh`, `main.py:132-138` | Uåbnelig DB: kritisk log og genstart med voksende pause |
| F2 | K | 2 | `plc/client.py:94-95,179-209`, `services/plc_runtime.py:402-440`, `test_data_quality.py:36,55`, `lib/live.ts:20,43` | Død PLC opdages på sekunder |
| F3 | K | 2 | `services/backup.py:1-12,204-239`, `test_backup.py`, `test_dri3.py:44-100`, `test_tool.py:144` | Testet; brugere ikke i JSON-backup (DRI-2) |
| F4 | V | 2 | `services/health.py:125-140,264-297`, `api/health.py`, `test_selfheal.py`, `test_health.py` | Deep health, cgroup, OOM, metrics; mangler NRestarts |
| F5 | N | 1 | `docs/HYPERVISIONPLC_ANALYSE.md:15` | Enkeltenhed; afgrænsning ikke begrundet (NY-8) |
| F6 | V | 1 | `api/live_ws.py:33`, `docs/PLATFORM_OG_KRAV.md:22-36`, `test_llm_limits.py` | Lofter; tags/brugere/rate ikke målt |
| F7 | V | 2 | `services/clock.py`, `test_clock.py`, `deploy/install.sh:235-245`, `services/health.py:82-95` | NTP sat op; venter på uret |
| F8 | V | 2 | `deploy/apply-update.sh`, `deploy/recover.sh`, `.github/ci/ota-test.sh`, `test_tool_releases.py:95-185` | Atomar, rollback med DB, CI-test |
| F9 | V | 1 | `docs/KATASTROFEOEVELSE.md:5-12`, BUGS.md:23 | Ikke øvet; delvist forkert (brugere) |

### G. Konfiguration og vedligehold

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| G1 | K | 2 | `services/plcs.py:70`, `test_plc_removal.py` | Flere PLC'er adskilt |
| G2 | V | 2 | `services/backup.py:204-239`, `services/drawings.py`, `test_library.py`, `test_dri3.py:237-280` | Eksport/import med format_version |
| G3 | K | 2 | `backend/tests` (ca. 1780 tests), `frontend/src` (103 testfiler), `backend/mock_plc/app.py`, `.github/workflows/ci.yml` | CI på push og PR, grønt for v6.30.0-v6.33.0 |
| G4 | V | 2 | `frontend/src/manual/01-15`, `api/integration.py:165` | Manual, admin, API-reference |
| G5 | V | 1 | `frontend/index.html:2`, `lib/energyData.ts:17` | Kun dansk UI |
| G6 | V | 1 | `frontend/src` (ca. 428 aria/role), svelte-check 0/0 | Ingen kontrast- eller tastaturtest |
| G7 | V | 2 | `CHANGELOG.md`, `RELEASE_NOTES.md`, `BUGS.md`, `FEATURES.md`, `.githooks/pre-commit` | Føres og håndhæves |

## 7. Forbehold og afgrænsning

- **Ikke relevant (–):** ingen. **Ukendt (U):** ingen.
- **Metode:** tre benchmark-agenter har læst kode, tests og dokumenter (A/B sonnet/high, C/E opus/high, D/F/G sonnet/high). UI er set på demoen (se øverst). Intet er kørt på en Pi. Testsuiterne er kørt i dag under releases (backend 1782, frontend 1153), og CI var grøn for v6.30.0-v6.33.0.
- **Verificeret af orkestratoren mod koden:**
  - **C og E (vurdering 2 på K):** C1 (`test_operate.py:226`), C2 (`safeOperate.test.ts`, `operate.py:436-450`), C3 (`test_write_outcome.py`), E1 (`test_clientip.py:193,207`, `__main__.py:15` `proxy_headers=False`), E4 (`test_api.py:49`), E6 (httpx uden for `app/plc/` kun til LLM, GitHub, backup-mål og notifikationer; `manager.py` bruger det kun som type).
  - **Stigninger i A, D og F:** A8 (`live.test.ts:62`, `test_alarms.py:400`), D4 (`test_restart_safety.py:76`), F1 (`main.py:132-138`, `test_restart_safety.py:145,273`), F2 (`test_data_quality.py:36`), F7 (`test_clock.py:52`).
- **Agenternes uverificerede udsagn:** linjenumre for de uændrede vurderinger, som A/B-agenten overtog fra forrige rapport, samt E3, E10 og G2-G7.
- **F3 er grænsetilfælde:** den står på 2, fordi konfiguration og tegninger kan gendannes, og det er testet. Brugere er ikke med i JSON-backuppen, og en gendannelse på en ren maskine er ikke øvet (F9, DRI-2). En streng læsning ville give 1.
- **Tolkning:** vurderingerne er en læsning af principperne i ISA-101, ISA-18.2/EEMUA 191 og IEC 62443, ikke citater fra standarderne.

## 8. Anbefalet næste skridt

1. **Signerede pakker** (E5, E8): SIK-4 er det eneste, der lukker vejen fra en kompromitteret webtjeneste til root.
2. **Sessioner og WebSocket** (E2, E10): absolut levetid pr. rolle (SIK-6), og Origin-tjek og grænser på `/ws/live` (SIK-7). Begge er bølge 5.
3. **Katastrofegendannelse** (F3, F9): en `.db`-kopi med brugere sendes til eksterne mål, og øvelsen køres (DRI-2, bølge 5).
4. **Driftpanelets ramme** (A6): PLC-status, tid og alarmklokke i panel-tilstand (BET-7).
5. **Alarm-KPI, lyd og audit af grænser** (B7, B9, B10): NY-1 til NY-3 i bølge 6, alle små.
