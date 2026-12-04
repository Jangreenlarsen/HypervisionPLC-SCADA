# Arkitektur: HypervisionPLC SCADA

Baggrund og begrundelser: [docs/RESEARCH_OG_DESIGN.md](docs/RESEARCH_OG_DESIGN.md). Design for symboler: [docs/SYMBOLSTANDARD.md](docs/SYMBOLSTANDARD.md) — gælder for alle symboler og al ny symbolkode; teknisk plan: [docs/SYMBOLSTANDARD_IMPLEMENTERING.md](docs/SYMBOLSTANDARD_IMPLEMENTERING.md).

## Principper

1. **Ingen lag må springe et lag over.**
2. **Kun PLC-klient-laget taler med PLC'er** — via PLC'ens REST API (+ SSE). Browsere taler aldrig direkte med en PLC, og PLC-credentials forlader aldrig serveren.
3. **Alle lag eksponerer kun et veldefineret interface** — interne implementeringsdetaljer er skjulte.
4. **Tegninger binder til tag-navne, aldrig til rå PLC-adresser.** Adressen er en egenskab ved tagget.
5. **Al uploadet/redigeret SVG saneres på serveren** før den gemmes.

---

## Lag-oversigt

```
┌──────────────────────────────────────────────────┐
│ Lag 1 — Frontend (browser / Chromium kiosk)      │
│   Overview-viser · Tegne-editor · Admin          │
└───────────────┬──────────────────────────────────┘
                │ HTTPS REST /api/*  +  WebSocket /ws/live
┌───────────────▼──────────────────────────────────┐
│ Lag 2 — API-lag (FastAPI routers)                │
└───────────────┬──────────────────────────────────┘
                │ Python-kald
┌───────────────▼──────────────────────────────────┐
│ Lag 3 — Service-lag                              │
│   tegninger · bindinger · tags · live-cache ·    │
│   abonnementer · skriv+audit · brugere · alarmer │
│   · trend-opsamling                              │
└───────┬───────────────────────────┬──────────────┘
        │                           │
┌───────▼──────────────┐   ┌────────▼─────────────┐
│ Lag 4a — PLC-klient  │   │ Lag 4b — Lager       │
│ login/token, poll-   │   │ SQLite (WAL), SVG-   │
│ planlægger, SSE,     │   │ filer, secrets-fil   │
│ rate-budget, backoff │   │                      │
└───────┬──────────────┘   └──────────────────────┘
        │ REST (+SSE) over HTTP(S)
┌───────▼──────────────┐
│ HypervisionPLC 1..N  │
└──────────────────────┘
```

**Håndhævet af `backend/tests/test_architecture.py` (QA-5):** lagrækkefølgen (api → services → storage/plc/llm, intet baglæns), udgående HTTP kun i `app/plc/` (plus en begrundet allowlist), `subprocess` kun i en begrundet allowlist, og API-laget uden direkte DB-kald (QA-6: allowlisten er tom; trend-databasen nås via `services/trend_query.py`, PLC-kataloget via `services/manager.py`, helbredstjek via `services/health.py`). Regler, der findes i både backend og frontend, testes mod de samme vektorer i `shared/testvectors/`.

---

## Lag-beskrivelse

### Lag 1 — Frontend
- **Ansvar**: Overview-board (viser tegning + live-animationer), tegne-editor (SVG-Edits tegnemotor `@svgedit/svgcanvas` direkte i siden med egen brugerflade i `lib/draw/` — motor `engine.ts`, panelerne Egenskaber/Objekter, rør-værktøj; al Tegn-logik i `svgedit-host/scada-core.js` (+ `pipes.js`, `symbolPorts.js`, `snap.js`); binding-panel, tag-browser, symbolbibliotek, symbol-editor `pages/SymbolEditor.svelte`), admin (PLC'er, tags, brugere), Trends (analyse af uregelmæssigheder, rene funktioner i `lib/trendAnalysis.ts`), Symboltest (afprøvning af biblioteksymboler uden PLC, `lib/symbolTest.ts`) og driftpanel (kun drifttegning; Alarmer og Trends via genveje).
- **Filer**: `frontend/src/`
- **Regler**: Kalder kun SCADA-serverens `/api/*` og `/ws/live`. Kender ikke PLC-adresser i tegningen (kun tag-navne). Indsætter aldrig SVG i DOM uden DOMPurify. Viser altid backendens specifikke fejlbesked.

### Lag 2 — API-lag
- **Ansvar**: HTTP/WebSocket-endpoints, request-validering (pydantic), auth/rolle-tjek, oversættelse af service-fejl til `{"error": "..."}`. Trends-adgang: tekniker/admin ser alle synlige tags; viewer, operatør og driftpanel kun tags i trends opsat i deres tegninger (`api/trends.py::_allowed`).
- **Filer**: `backend/app/api/`
- **Regler**: Ingen forretningslogik og ingen direkte DB- eller PLC-kald — alt går gennem service-laget.

### Lag 3 — Service-lag
- **Integrationer** (`services/integration.py`, `api/integration.py`): API-nøgler til maskiner og et afgrænset læse-API; læser kun fra live-cache, trend-DB og alarmmotoren (aldrig PLC'er), godkendes kun med nøgle (aldrig session).
- **Lokal/fjern-spærring** (`services/write_guard.py`, `api/remote_lock.py`, NY-12): én fælles vagt (`PlcManager.write_guard`) for ALLE skrivestier til en PLC — `OperateService._prepare` (skriv, skift, puls, symbolbetjening, ugeprogrammer) og `TimeService.set_plc_ntp` (NTP); en test (`test_remote_lock.py`) fejler, hvis en ny skrivesti dukker op uden for dem. Spærret = manuel spærring (pr. PLC/alle, med begrundelse, tabel `remote_lock`) ELLER valgfrit lokal-signal-tag fra PLC'en; fail-closed ved ukendt/gammelt signal. Afvises med 423 og audit `rejected`; hvileværdien efter en allerede startet puls er undtaget (efter en genstart holdes den dog tilbage, mens lokal-signalet er højt/ukendt). Vagten tjekkes igen UNDER tag-/PLC-låsen. **Ikke et sikkerhedsinterlock**: det egentlige lokal/fjern-interlock ligger i PLC'en; lokal-signalet læses fra live-cachen (friskhedsgrænse max(3×poll, 10 s)), så der er et tidsvindue.
- **Rapporter** (`services/reports.py`, `api/reports.py`, NY-6): driftstid (til/fra-tags: timer, starter, længste/korteste kørsel) og drift (analoge tags: min/gns./maks + alarmer) pr. dag/uge/måned i dansk tid; kun læsning fra trend-historikken (`TrendDatabase.history`: rå punkter, ellers rollup — starter og kørselslængder fra rollup er et minimum med ± én rækkebredde) og alarmhistorikken (`AlarmService.raise_times`); adgang som Trends (`ScopeService.trend_tags`); beregning i tråd med loft på tags, periode, tag-dage, rå rækker, regnetid og samtidige rapporter.
- **Ansvar**: SVG-sanering og versioner, bindinger, tag-model og -skalering, live-cache (værdi + kvalitet + tid), abonnements-sæt, skrive-service (validering min/max, audit), brugere/roller (inkl. sidste-admin-beskyttelse), alarmer, trend-opsamling (ved ændring + keepalive, batch-skrivning, oprydning, nedsampling af gammel historik til 1-min-/1-time-rækker med min/max/gns./antal i små portioner med vandmærke; rå punkter slettes først efter committet rollup — `services/trends.py` + `storage/trends_db.py`).
- **Filer**: `backend/app/services/`
- **Regler**: Kalder PLC-klient-laget og lager-laget; aldrig HTTP direkte til en PLC. Undtagelser for andre udgående kald (aldrig til en PLC): `notifier.py` (alarmnotifikation — HTTP POST til den webhook-adresse og SMTP til den server, en admin har sat op; adresse/token/adgangskode skriv-kun i `secrets.json`, kun http/https, 10 s/15 s tidsgrænse, `httpx`/`httpcore` logger kun advarsler, så adressen aldrig står i loggen, `trust_env=False` (ingen proxy/netrc fra miljøet). Adressen er admin-sat og kan pege på LAN/localhost (fx Node-RED) — kun admin kan sætte den, og prøvebeskedens fejltekst kan derfor bruges til at afprøve interne adresser; det er accepteret) og `github_releases.py` (OTA fra GitHub Releases — kun `api.github.com`/`github.com` i det konfigurerede repo `SCADA_UPDATE_REPO`, kun admin, https, størrelses- og tidsgrænse, SHA256-kontrol).

### Lag 4a — PLC-klient
- **Ansvar**: Én klient pr. PLC: login → Bearer-token, re-login ved 401, bulk-reads planlagt ud fra abonnements-sættet, SSE-lytter, rate-budget (≤ 5 req/s pr. PLC), backoff ved 429/timeout, skrivekald.
- **Filer**: `backend/app/plc/`
- **Regler**: Eneste sted i koden der laver netværkskald til en PLC. Returnerer typede resultater/fejl — aldrig rå httpx-exceptions op til service-laget.

### Lag 4c — LLM-klient (v4.0.0, valgfri)
- **Ansvar**: Kald til den lokale LLM-tjeneste (llama.cpp `llama-server`, OpenAI-kompatibelt API): `health`, `chat`, `chat_json` (svar efter et JSON-skema) og `stream` (strømmet svar, v4.1.0).
- **Filer**: `backend/app/llm/client.py`; tjenesten `deploy/hypervisionplc-scada-llm.service` (bruger `scada-llm`, kun 127.0.0.1, lav CPU-vægt, `MemoryMax` fra hardwareprofilen). Installation og til/fra udføres af root-hjælperen `deploy/apply-llm.sh` (anmodning i `<data>/llm/`, samme mønster som genstart). Hardwareprofil: `services/hwprofile.py`; service-lag: `services/assistant.py`.
- **Regler**: Eneste sted i koden der laver netværkskald til LLM'en. Kun loopback-adresser accepteres; `trust_env=False`; faste tidsgrænser og størrelsesgrænse på svaret; returnerer `Completion` eller `LlmError` (aldrig rå httpx-fejl). Logger aldrig prompt- eller svartekst. LLM'en får aldrig hemmeligheder, PLC-adresser eller skriveadgang — den svarer kun med data, som service-laget validerer.

### Lag 4b — Lager
- **Ansvar**: SQLite-tabeller (plcs, tags, drawings, drawing_versions, bindings, users, audit, alarmer), SVG-filer pr. version, secrets. Trend-historik ligger i en separat `trends.db` (samples uden rowid, PK tag+tid), så store datamængder ikke belaster konfigurationsdatabasen. Begge databaser kører WAL med `synchronous=NORMAL` (ingen korruption ved strømsvigt; højst de seneste transaktioner tabes) og har en skrivebeskyttet læseforbindelse til tunge forespørgsler (alarmhistorik, audit, trend-serier), så skrivelåsen aldrig holdes af en lang læsning. `Database.catalog()` giver et genbrugt, skrivebeskyttet øjebliksbillede af PLC'er og tags til de hurtige løkker, og `Database.transaction()` samler en alarmevaluerings skrivninger i én transaktion.
- **Filer**: `backend/app/storage/`, data i `data/` (git-ignoreret)
- **Opdeling (QA-6)**: `storage/db.py` er facaden `Database` (forbindelse, låse, trace, katalog) med metoderne i mixin-moduler `db_*.py` efter emne (skema/migrering `db_schema`, transaktioner `db_tx`, tags, tegninger, symbolgrupper, brugere, alarmer, eskalering, runtime, projekt-eksport …) og fælles konstanter i `db_common`. Samme mønster i lag 3: `services/symbols.py` (`SymbolService`) med skema, kilde-henvisninger, logik, skriveplan, visning og validering i `symbols_*.py`. Alle navne importeres stadig fra `db`/`symbols`; nye moduler bor i samme lag. Frontend: Tegn-editoren (`pages/DrawEditor.svelte`) er en tynd skal om controllere i `lib/draw/*.svelte.ts` (session, tegning ind/ud, kladder, forbindelser, meddelelser, symbolhandlinger, palet) og komponenter (`DrawToolbar`, menuer, paneler, `DrawDialogs`); symbolguiden (`lib/SymbolGuide.svelte`) bruger `lib/guide/` (`guideSession`, `guideEdit`, `guideLogic` og en komponent pr. trin).
- **Regler**: Opdateringer skriver kun ændrede felter (ingen read-modify-write af hele rækker/dokumenter).

---

## Projektstruktur

```
.
├── CLAUDE.md
├── version.json
├── ARCHITECTURE.md
├── FEATURES.md
├── BUGS.md
├── CHANGELOG.md
├── RELEASE_NOTES.md
├── docs/
│   └── RESEARCH_OG_DESIGN.md   # research, design, faseplan
├── .claude/
│   └── settings.local.json
├── backend/                    # Python/FastAPI (fase 1+)
│   ├── app/
│   │   ├── api/                # Lag 2
│   │   ├── services/           # Lag 3
│   │   ├── plc/                # Lag 4a
│   │   └── storage/            # Lag 4b
│   ├── mock_plc/               # mock af HypervisionPLC REST API til dev/test
│   └── tests/
├── frontend/                   # Vite + TS + Svelte (fase 2+)
│   └── src/
├── deploy/                     # install.sh + systemd-units (SCADA, mock-PLC)
└── data/                       # runtime-data på Pi'en (git-ignoreret)
```

## Signalveje (delt i v4.15.1)

- **Frontend, rene beregninger** (`frontend/src/lib/signalpath/`, samlet af `signalPath.ts`): `graph` (typer, geometri, roller, naboer), `flow` (porte, veje gennem flervejs-symboler, løbelys, retning), `route` (korteste vej og via), `net` (grene og spørgsmål), `answers` (svar → betingelser, valg ved klik). Ingen DOM og ingen netværk; testes uden browser.
- **Guiden** (`SignalPathGuide.svelte`) ejer tilstanden og alle handlinger; trinene vises af `SpStart` (1), `SpConditions` (3), `SpLook` (4) og `SpSaved` (listen) med props og callbacks. Trin 2 (vejen, klik i tegningen) og 5 ligger i guiden, fordi de er tæt knyttet til beregningen.
- **Backend** (`backend/app/services/signal_paths/`, v5.0.0): en signalvej er sit eget objekt — `validate` (form og grænser, `valid_data`), `service` (læs, gem, slet; skriver aldrig i symbolernes opsætning), `runtime` (gren = OG, fælles stykker = ELLER → pseudo-tags `path:<tegning>:<id>:<grene>`, regnet i `SymbolRuntime` hvert tick). `DrawingService._path_bindings` giver Overview vejens animationer som bindinger på pseudo-tagget; `SymbolService.tags_for_drawing` giver adgang til dem.
