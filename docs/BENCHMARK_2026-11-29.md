# SCADA-benchmark 2026-11-29 — v6.23.0 b0462

Commit: d094f9b · Kriterie-version: 1 · Forrige rapport: BENCHMARK_2026-11-23.md · UI set: demoen scada.laces.dk — Overview *vandvaerk* ved 1600 og 500 px, Alarmer og Trends ved 1600 px

Selvvurdering mod branchens forventninger (ISA-101, ISA-18.2/EEMUA 191, IEC 62443 m.fl.). Ikke en certificering og ingen sikkerhedsklassificering (SIL).

Denne kørsel er fase 2 af den dybe analyse i `docs/ANALYSE_2026-11-29.md`. Fase 1 (fem skrivebeskyttede kodegennemgange) gav ny viden, der har sænket elleve vurderinger, selv om koden ikke er blevet ringere; de er markeret *ny viden* i afsnit 5 og 6.

## 1. Resumé

| Gruppe | Score | Forrige | Δ | Kritiske (K) opfyldt |
|---|---|---|---|---|
| A. HMI-design | 79 % | 79 % | 0 | 3 af 5 |
| B. Alarmstyring | 82 % | 55 % | +27 | 5 af 5 |
| C. Styring og operatørhandlinger | 81 % | 88 % | −7 | 2 af 3 |
| D. Data, trends og integration | 79 % | 86 % | −7 | 2 af 3 |
| E. Cybersikkerhed | 67 % | 83 % | −16 | 4 af 7 |
| F. Pålidelighed og drift | 61 % | 83 % | −22 | 1 af 3 |
| G. Konfiguration og vedligehold | 86 % | 86 % | 0 | 2 af 2 |
| **Samlet** | **76 %** | 79 % | −3 | **19 af 28** |

Score = sum af vurderinger / (2 × relevante kriterier). U tæller som 0. Samlet: 100 af 132 point, 66 kriterier, ingen markeret – eller U. Uden de elleve *ny viden*-nedjusteringer (samme bedømmelsesgrundlag som forrige rapport) er scoren 111 af 132 = **84 %**.

Koden er blevet bedre (alarmstyring +27 point), men den dybere analyse viser, at sikkerhed (E) og drift (F) har flere reelle huller end nulpunktet fangede.

## 2. Positionering

1. **Klar til nu:** små og mellemstore, ikke-sikkerhedskritiske anlæg (vandværk, varmeanlæg) med få HypervisionPLC'er og en betroet driftsorganisation på et lukket netværk; alarmstyringen dækker nu de centrale ISA-18.2-elementer (prioritet, livscyklus, historik, udsættelse, rationalisering).
2. **Bør endnu ikke bruges til:** anlæg med krav om IEC 62443-niveau sikkerhed (usignerede opdateringer, vej fra webtjeneste til root, omgåelig login-låsning), anlæg hvor en betjeningsfejl er farlig (bekræftelsesdialogens svagheder, C2), og drift uden fast personale (ingen genopretning efter strømsvigt midt i en opdatering, ingen watchdog).
3. **Adskiller sig positivt fra typiske lette web-HMI'er** (vurdering): backend-håndhævede roller og scope på alle endpoints, audit af alle skrivninger, ISA-18.2-alarmstyring med udsættelse og rationalisering, indbygget tegneeditor med symbolstandard og et stort automatisk testsæt.
4. **Skal først til for næste niveau:** lukke vejen til root og signere opdateringer (E5, E8), gøre betjeningen sikker over for forældede værdier (C2, A8, D4), og gøre serveren selvhelende (F1, F2, F8: atomar OTA, watchdog, vedvarende pulstilstand).

## 3. Styrker

1. **B1-B6, B8** — alarmstyring efter ISA-18.2: tre prioriteter, fuld livscyklus, søgbar historik med CSV, udsættelse med begrundelse og eskaleringsgennembrud, rationalisering pr. tag (`backend/app/services/alarms.py`, `test_alarm_history.py`, `test_alarm_shelf.py`, `test_alarm_rationale.py`).
2. **C1, C3, C5** — roller og scope håndhæves i backend på alle 30 routere; alle skrivninger auditeres med gammel/ny værdi og serialiseres pr. tag (`backend/app/api/auth.py:28-42`, `services/operate.py:244-325`).
3. **A1, A4, A10, A11** — skærmhierarki med brødkrumme, symbolbibliotek med fælles standard og test, zoom/pan, egen tegneeditor (`pages/Overview.svelte`, `lib/symbols.ts`, `test_drawing_hierarchy.py`).
4. **E3, E4, E6, E10** — TLS, skriv-kun hemmeligheder, ingen browservej til PLC, SVG-sanering og Origin-tjek (`deploy/nginx-hypervisionplc-scada.conf`, `storage/secrets.py`, `services/svg_sanitize.py`).
5. **G3, G4, G7** — ca. 1480 backend- og 1120 frontend-tests med mock-PLC, manual i UI med 15 kapitler, ført CHANGELOG/RELEASE_NOTES/BUGS (`backend/tests`, `frontend/src/manual`).

## 4. Huller, rangeret

Sorteret K før V før N, derefter laveste vurdering først, og ved lighed efter ID. Højst 15 rækker; øvrige huller står kun i afsnit 6. Fund-ID'er (S-, P-, F-, D-, Q-) henviser til `docs/ANALYSE_2026-11-29.md`.

| ID | Pri | Hul | Evidens | Forslag | Indsats (S/M/L) |
|---|---|---|---|---|---|
| A6 | K | Fast ramme mangler i driftpanelet; uret skjules under 1060 px | `App.svelte:204-232,394-421` | Ramme (PLC-status, tid) også i panel-tilstand | S |
| A8 | K | Tabt WebSocket: tegningen står med normale værdier; ingen heartbeat | F-08, F-09; `lib/live.ts` | Gråtone/overlay ved tabt forbindelse; heartbeat og watchdog | S-M |
| C2 | K | Enter på *Annullér* sender kommandoen; toggle-dialogen viser frosne værdier og serveren skifter fra den aktuelle | F-01, F-02; `Overview.svelte:142,602-610`, `operate.py:262` | Enter kun i feltet; reaktive værdier; send forventet tilstand | S-M |
| D4 | K | Deaktiveret PLC og forældede RS485-værdier står som *good* | P-03, P-13; `plc_runtime.py:142-155` | Markér tags ved stop; brug `ages_ms` | S |
| E1 | K | Login-låsningen omgås med forfalsket `X-Forwarded-For` | S-04; `__main__.py:10`, nginx-konfiguration | `proxy_headers=False`, nginx sætter XFF | S |
| E2 | K | Glidende session uden absolut levetid; WebSocket fornyer | S-09; `services/auth.py:202-215` | Absolut levetid pr. rolle | S |
| E5 | K | Rod-hjælpere kan misbruges fra `scada`-brugeren (symlinks, usaneret log) | S-02, S-03; `deploy/apply-update.sh:33-39,88`, `tool.py:367-372` | Root-ejede stier, `O_NOFOLLOW`, validering | S |
| F1 | K | Igangværende puls og "ikke nulstillet"-alarm tabes ved nedbrud; korrupt DB giver crash-loop | P-02, D-04; `operate.py:92` | Gem puls i DB, nulstil ved opstart; `quick_check` | M |
| F2 | K | Død PLC opdages først efter op til ca. 75 s | P-04; `plc_runtime.py:365-387` | Afbryd cyklussen ved første forbindelsesfejl | S-M |
| A3 | V | Farveuafhængighed ikke testet | `lib/symbolUi.ts:29` | Test af tilstand uden farve | S |
| A9 | V | To-positioner skifter direkte; ingen faceplate | `Overview.svelte:494-515` | Faceplate-dialog | L |
| A12 | V | Ingen mørk/natvisning; tegning meget lille ved 500 px; kiosk udskudt | set i UI (500 px) | Natvisning, bedre smal visning | M |
| B7 | V | Ingen alarmrate eller top-N | `services/metrics.py:77-81` | Alarm-KPI på Status | M |
| B9 | V | Intet lydsignal | `App.svelte:378-380` | Valgfri lyd og `aria-live` | S |
| B10 | V | Ændring af alarmgrænser auditeres uden gammel værdi | `api/routes.py:222-226` | Gammel og ny værdi i audit | S |

## 5. Ændringer siden forrige

**Forbedret af koden (v6.17.0-v6.22.1):**
- **A1** 1 → 2: tegningshierarki med brødkrumme og undertegninger (6.22.0).
- **B1** 1 → 2: Høj/Medium/Lav og kolonnen Type (6.18.0).
- **B4** 1 → 2: søgning, filtre og CSV i alarmhistorikken (6.17.0).
- **B5** 0 → 2: udsæt alarm med begrundelse, tid, audit og eskaleringsgennembrud (6.19.0).
- **B6** 0 → 2: konsekvens, handling og svartid pr. tag (6.20.0).
- **A6** er uændret på 1 trods topbaren (6.21.0): driftpanelet mangler stadig rammen.

**Sænket på grund af ny viden fra fase 1** (koden er ikke blevet ringere; nulpunktet fangede det ikke):
- **A8** 2 → 1 (F-08, F-09), **C2** 2 → 1 (F-01, F-02), **D4** 2 → 1 (P-03, P-13), **E1** 2 → 1 (S-04), **E2** 2 → 1 (S-09), **E5** 2 → 1 (S-02, S-03), **E8** 2 → 1 (S-01, D-01), **F1** 2 → 1 (P-02, D-04), **F2** 2 → 1 (P-03, P-04, F-09), **F7** 2 → 1 (D-08, P-17), **F8** 2 → 1 (D-01, D-05).

Kriterie-versionen er uændret (1), så alle ID'er kan sammenlignes.

## 6. Detaljer pr. gruppe

Stier uden præfiks ligger under `backend/app/` eller `frontend/src/`. *Ny viden* = sænket efter fase 1.

### A. HMI-design

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| A1 | K | 2 | `pages/Overview.svelte:37-46,721`, `lib/drawingTree.test.ts`, `test_drawing_hierarchy.py` | Overordnet tegning, brødkrumme, undertegninger, 4 niveauer |
| A2 | V | 2 | `app.css:1-19`, `lib/symbols.test.ts:174-182`, set i UI | Grå flader; farve til alarm og afvigelse |
| A3 | V | 1 | `lib/symbolUi.ts:29`, `lib/symbolOverlay.ts:84-89` | Glyffer og tekst findes; ingen test af farveuafhængighed |
| A4 | K | 2 | `lib/symbols.ts`, `lib/symbolSimLibrary.test.ts:12-30` | Bibliotek med fælles standard, afprøvet pr. symbol |
| A5 | V | 2 | `lib/animate.ts:26-42`, `lib/animate.test.ts:18-29`; set i UI | Enhed, decimaler, område og trendgraf |
| A6 | K | 1 | `App.svelte:204-232,394-421`, `lib/topbar.test.ts`; set i UI | PLC-chip, ur, klokke, bruger; driftpanel uden ramme |
| A7 | K | 2 | `lib/symbolUi.ts:29`, `test_symbol_runtime.py:52,63,123` | Position, tilstandsmærke, låst og fejl pr. symbol |
| A8 | K | 1 | `app.css:114-119`, F-08, F-09 | Dårlig kvalitet vises; tabt WS giver kun badge (ny viden) |
| A9 | V | 1 | `Overview.svelte:494-515,757-780` | Dialog ved setpunkt; to-positioner skifter direkte |
| A10 | N | 2 | `lib/viewport.test.ts:21-30`, `Overview.svelte:69-138` | Zoom, pan, knib og hierarki |
| A11 | V | 2 | `pages/DrawEditor.svelte`, `test_drawings_api.py`, `test_svg_sanitize.py` | Upload, tegneeditor, binding uden kode |
| A12 | V | 1 | `Overview.svelte:918`, `FEATURES.md:265`; set i UI (500 px) | Touch og knib; ingen natvisning; kiosk udskudt |

### B. Alarmstyring

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| B1 | K | 2 | `services/alarms.py:41-46`, `test_alarms.py:246-280`; set i UI | Høj/Medium/Lav pr. tag, sorteret |
| B2 | K | 2 | `services/alarms.py:1-20`, `test_alarms.py:94,114,125` | Fire tilstande testet |
| B3 | K | 2 | `services/alarms.py:403-422`, `test_alarms.py:103-105` | Bruger og tid; audit `alarm.ack`; bulk uden filter, se F-11 |
| B4 | K | 2 | `api/alarms.py:147-182`, `test_alarm_history.py:43-200` | Søgning, filtre og CSV testet |
| B5 | V | 2 | `services/alarms.py:472-516`, `test_alarm_shelf.py:144,304`; set i UI | Udsættelse med begrundelse, tid og audit |
| B6 | V | 2 | `services/tags.py:19-45`, `test_alarm_rationale.py:14-144` | Konsekvens, handling, svartid |
| B7 | V | 1 | `services/metrics.py:77-81`, `pages/Status.svelte:91-92` | Tællere; ingen alarmrate eller top-N |
| B8 | K | 2 | `services/alarms.py:71-72,93-110`, `test_alarms.py:41,134` | Dødbånd og forsinkelse testet |
| B9 | V | 1 | `App.svelte:378-380`, `app.css:162-171` | Blink og markering; intet lydsignal |
| B10 | V | 1 | `api/routes.py:222-226` | Audit uden gammel værdi og uden test |
| B11 | V | 1 | `services/notifier.py:1-9,268`, `test_notifier.py:131-264` | Webhook og e-mail; ingen eskalering |

### C. Styring og operatørhandlinger

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| C1 | K | 2 | `api/auth.py:28-42`, `test_auth.py:92`, `test_operate.py:226` | Roller i backend, også scope |
| C2 | K | 1 | `services/operate.py:251-257`, F-01, F-02 | Grænser i backend; bekræftelsen kan omgås (ny viden) |
| C3 | K | 2 | `services/operate.py:244-325`, `test_operate.py:244` | Gammel/ny værdi og resultat; timeout meldes som fejl, se P-10 |
| C4 | V | 1 | `services/symbol_operate.py:82-93` | Interlock; driftsart ikke eget begreb |
| C5 | V | 2 | `services/operate.py:88,279`, `test_operate.py:177` | Serialiseres pr. tag |
| C6 | N | 1 | `services/symbol_operate.py:65-72` | Spærring pr. tegning/symbol |
| C7 | V | 2 | `services/schedules.py`, `api/schedules.py:36-54`, `test_schedules.py:95` | Ugeprogrammer med audit; genskriver ikke efter PLC-genstart, se P-05 |
| C8 | V | 2 | `services/operate.py:38-48`, `test_operate.py:119` | Udført, afvist eller timeout med fejltekst |

### D. Data, trends og integration

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| D1 | K | 2 | `pages/Trends.svelte:365-424`, `test_trends.py` | Flere kurver, zoom, periode, gemte visninger |
| D2 | V | 1 | `services/trends.py:40,148-155` | 30 dages opbevaring; ingen nedsampling i lageret |
| D3 | V | 2 | `api/trends.py:115-135`, `api/alarms.py:156-182`, `api/energy.py:72-86` | CSV; energi-CSV uden formelværn, se S-10 |
| D4 | K | 1 | `services/live_cache.py:1-27`, P-03, P-13 | Kvalitet findes, men står *good* i to tilfælde (ny viden) |
| D5 | N | 1 | `services/energy.py:1-30`, `test_energy.py` | Energi- og tællerrapporter |
| D6 | V | 2 | `api/integration.py:1-30`, `test_integration.py` | Versioneret læse-API med OpenAPI |
| D7 | K | 2 | `services/tags.py:13-35,95-104`, `test_tagsource.py` | Fuld tagmodel |

### E. Cybersikkerhed

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| E1 | K | 1 | `services/auth.py:42-70`, `test_auth.py:79,199`, S-04 | scrypt og lockout; omgås via XFF (ny viden) |
| E2 | K | 1 | `api/auth.py:102-111`, `test_auth.py:157`, S-09 | Cookie-flag; ingen absolut levetid (ny viden) |
| E3 | K | 2 | `deploy/nginx-hypervisionplc-scada.conf:21-37`, `services/tls_admin.py` | TLS 1.2/1.3; ingen HSTS, se S-12 |
| E4 | K | 2 | `storage/secrets.py`, `test_api.py:49` | Skriv-kun; følger med ved ny adresse, se S-05 |
| E5 | K | 1 | `deploy/hypervisionplc-scada.service:7-27`, S-02, S-03 | Hærdet tjeneste; vej til root via hjælpere (ny viden) |
| E6 | K | 2 | `ARCHITECTURE.md:8`, httpx kun i `plc/` mod PLC | Ingen browservej til PLC |
| E7 | V | 2 | `api/auth.py:94-168`, `api/system_config.py:77,110` | Login, brugere og konfiguration logges |
| E8 | V | 1 | `deploy/apply-update.sh:27,76-132`, S-01, D-01 | SHA fra samme anmodning; ingen signatur; ikke atomar (ny viden) |
| E9 | V | 1 | CLAUDE.md licensregel, `README.md:161` | Manuel licenskontrol; ingen SBOM/scanning i CI |
| E10 | K | 2 | `main.py:301-306`, `services/svg_sanitize.py`, `test_auth.py:166` | Origin-tjek og sanering; WS uden Origin, se S-06 |
| E11 | V | 1 | `docs/KODEANALYSE_2_2026-10-26.md`, `docs/UDGIVELSESPROCES.md` | Ingen trusselsmodel eller patch-procedure |
| E12 | N | 0 | grep efter totp/mfa/webauthn: ingen | Ingen flerfaktor |

### F. Pålidelighed og drift

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| F1 | K | 1 | `deploy/hypervisionplc-scada.service`, `test_alarms.py`, P-02, D-04 | Selvstart; pulstilstand og DB-integritet ikke sikret (ny viden) |
| F2 | K | 1 | `plc/client.py:54-67,171-197`, P-03, P-04 | Timeout og backoff; sen opdagelse af død PLC (ny viden) |
| F3 | K | 2 | `services/backup.py`, `test_backup.py` | Backup/restore testet; brugere ikke med, se D-03 |
| F4 | V | 2 | `services/health.py`, `api/metrics.py`, `test_health.py` | Health, metrics, lag; mangler NRestarts/OOM, se D-12 |
| F5 | N | 1 | `docs/HYPERVISIONPLC_ANALYSE.md:15` | Enkeltenhed; afgrænsning ikke begrundet for SCADA |
| F6 | V | 1 | `api/live_ws.py:30`, `docs/PLATFORM_OG_KRAV.md` | Grænser; ingen måling af tags/brugere/rate |
| F7 | V | 1 | `services/health.py:79-87`, D-08 | NTP overvåges; ikke sat op, ugeprogram venter ikke (ny viden) |
| F8 | V | 1 | `deploy/apply-update.sh`, `test_updates.py:205`, D-01, D-05 | Versionering og rollback; ikke atomar, ingen lås (ny viden) |
| F9 | V | 1 | `docs/KATASTROFEOEVELSE.md`, `docs/ACCEPTTEST.md` | Procedure dokumenteret; ikke øvet |

### G. Konfiguration og vedligehold

| ID | Pri | Vurdering | Evidens | Note |
|---|---|---|---|---|
| G1 | K | 2 | `services/plcs.py:70`, `test_plc_removal.py` | Flere PLC'er adskilt |
| G2 | V | 2 | `storage/db.py:61`, `services/backup.py`, `test_library.py` | Backup, tegningsversioner, pakker |
| G3 | K | 2 | `backend/tests` (ca. 1480), `frontend/src/**/*.test.ts` (99 filer), `backend/mock_plc` | Bred dækning; ikke kørt i CI, se Q-01 |
| G4 | V | 2 | `frontend/src/manual/01-15`, `/api/v1/integration/openapi.json` | Manual, admin, API-reference |
| G5 | V | 1 | `frontend/index.html:2`, `lib/energyData.ts:17` | Kun dansk UI |
| G6 | V | 1 | `frontend/src` (ca. 381 aria-attributter) | Ingen kontrastkontrol eller test |
| G7 | V | 2 | `CHANGELOG.md`, `RELEASE_NOTES.md`, `BUGS.md`, `.githooks/pre-commit` | Føres og håndhæves; FEATURES-status forældet, se Q-17 |

## 7. Forbehold og afgrænsning

- **Ikke relevant (–):** ingen. **Ukendt (U):** ingen.
- **Metode:** kode, tests og dokumenter er læst af tre benchmark-agenter (A/B og D/F/G sonnet/high, C/E opus/high) og fem fase 1-agenter; UI er set på demoen (afsnittet øverst). Intet er kørt på en Pi, og testsuiterne er ikke kørt i denne analyse.
- **Rettelser ved verifikation:** B9 og B11 står på 1 og D2 og F5 på 1 som i forrige rapport (agenterne havde ændret fortolkningen uden ny kode). Elleve vurderinger er sænket på grund af fase 1-fund, som orkestratoren har verificeret mod koden: F-01 og F-02 (`Overview.svelte:142,602-610`, `operate.py:262`), F-11 (`Alarms.svelte:200`), S-02 og S-03 (`apply-update.sh:14-39,88`, `install.sh:118`, `tool.py:367-372`), S-04 (`__main__.py:10`, nginx uden `X-Forwarded-For`, `api/auth.py:22-27`), P-02 (`operate.py:92`), P-03 (`plc_runtime.py:142-155`, `manager.py:126-132`), P-05 (`schedules.py:206-210`), D-01 (`install.sh:71-79`), D-03 (`db.py:1560-1564`), D-10 (`sysconfig.py:177-191`).
- **Agenternes uverificerede udsagn:** resten, herunder P-04, S-09, D-08 og D-05 (som indgår i nedjusteringerne af F2, E2, F7 og F8), og evidensen bag de uændrede vurderinger.
- **Set i UI:** topbaren viser PLC-status, ur og bruger; Alarmer har Prioritet, Type, Udsatte og Udsæt; demoen har en systemalarm om event-loop-lag (1,9 s) fra 28.11, som understøtter fase 1-fundene om blokering af event-loopet. Ved 500 px er tegningen meget lille.
- **Tolkning:** vurderingerne er en læsning af principperne i ISA-101, ISA-18.2/EEMUA 191 og IEC 62443, ikke citater fra standarderne.

## 8. Anbefalet næste skridt

1. **Luk vejen til root og signér opdateringer** (E5, E8, E1): S-02, S-03, S-04 er små rettelser; signering af OTA-pakken (S-01) er det store skridt.
2. **Gør betjeningen sikker over for forældede værdier** (C2, A8, D4): Enter-fejlen, reaktive dialogværdier med forventet tilstand, gråtone ved tabt forbindelse, kvalitet ved deaktiveret PLC.
3. **Gør serveren selvhelende** (F1, F2, F8): vedvarende pulstilstand, hurtig opdagelse af død PLC, atomar OTA med genopretning efter strømsvigt, watchdog.
4. **Tid og ugeprogrammer** (F7, C7): vent på NTP, genskriv efter PLC-genstart, overskriv ikke manuel overstyring ved opstart.
5. **Driftpanelets ramme og alarm-KPI** (A6, B7, B9): PLC-status og tid i panel-tilstand, alarmrate/top-N, valgfri lyd.
