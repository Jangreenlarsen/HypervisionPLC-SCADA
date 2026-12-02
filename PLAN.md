# Plan: Signerede OTA- og LLM-pakker (SIK-4) — 2026-12-02 — godkendt af Jan 2026-12-02 (privat nøgle: lokal fil uden for repoet + GitHub-secret SCADA_SIGNING_KEY)

Kilde: `docs/ANALYSE_2026-11-29.md` (SIK-4; fund S-01, D-17), benchmark 2026-12-02 (E5, E8 — eneste kritiske sikkerhedshul tilbage). Ingen nye afhængigheder: `openssl` (3.x, ed25519 med `pkeyutl -rawin`) installeres allerede af `install.sh:322`, og signering virker også fra Git Bash på Windows (OpenSSL 3.2, afprøvet).

## Nuværende tilstand (verificeret)

- `apply-update.sh` stoler på den SHA256, der står i anmodningen (`:117-122`), som SCADA-tjenesten skriver. Den kopierer pakken til en root-ejet fil, kontrollerer kopiens SHA (`:285-292`) og kører pakkens `install.sh` som root (`:297`). Kontrolsummen beskytter mod beskadigelse, ikke mod en kompromitteret `scada`-bruger: den kan uploade sin egen pakke og godkende den, og så har den root.
- GitHub-opdateringen henter `scada-*.tar.sha256` fra samme udgivelse (`services/github_releases.py:81,107`) — heller ingen ægthed.
- LLM-pakker (`apply-llm.sh`) kontrollerer modelfilens SHA mod pakkens eget manifest — samme problem, men koden kører som `scada-llm`, ikke root.

## Design

1. **Signatur**: ed25519 over en lille tekst med domæne, navn og kontrolsum:
   `HVSCADA-SIG-1\nkind=ota\nname=scada-6.34.0-b0482.tar\nsha256=<hex>\nversion=6.34.0\nbuild=0482\n`, gemt som `<pakke>.sig` (base64). Lille tekst = LLM-pakker på flere GB skal ikke læses ind i openssl; `kind` (`ota`/`llm`) forhindrer, at en LLM-signatur bruges til OTA.
2. **Kontrol i root-hjælperen** (`apply-update.sh`): beregner selv SHA256 af sin root-ejede kopi, læser version/build fra pakkens `version.json` (udpakket i root-ejet mappe), bygger teksten selv og kører `openssl pkeyutl -verify -pubin -rawin` mod hver nøgle i `/etc/hypervisionplc-scada/keys/*.pem` (root-ejet, 0644). Én gyldig nøgle er nok. Alt sker, før noget i pakken køres. Ingen gyldig signatur → afvist med "Pakken er ikke signeret af udgiveren".
3. **Nedgraderingsværn**: hjælperen afviser en pakke med lavere build end den kørende (en gammel, signeret version med en kendt fejl kan ellers installeres igen). Tilbagerulning sker via de lokale releases (`scada-tool update rollback`), ikke via pakke.
4. **Levering af signaturen**: upload under System › Opdatering tager både `.tar` og `.sig` (to filer, eller `.sig` bagefter; mangler den, afvises pakken allerede i SCADA med klar tekst); GitHub-hentning henter `<pakke>.sig`; `deploy/ota_deploy.py` uploader begge; `release.yml` signerer og lægger `.sig` i udgivelsen.
5. **Nøgler og overgang**: den offentlige nøgle ligger i repoet (`deploy/keys/udgiver-1.pem`) og installeres af `install.sh` i `/etc/hypervisionplc-scada/keys/`. Ved ny installation stoles på pakkens nøgler (man har selv lagt pakken på maskinen). Ved opdatering tilføjes nye nøgler fra pakken først, når pakken er godkendt med en eksisterende nøgle (muliggør nøgleskift); nøgler fjernes aldrig automatisk. Første signerede version (v6.34.0) installeres af den nuværende hjælper uden kontrol; derefter er signatur et krav.
6. **Nødudgang**: `scada-tool update allow-unsigned` (kun root via SSH) skriver en root-ejet markør, der gælder 1 time og én opdatering, og logges. Til lokal testbygning uden nøgle.
7. **LLM-pakker**: samme ordning med `kind=llm`; GitHub-hentning henter `.sig` med delene; manuel upload tager `.sig`; kontrol i `apply-llm.sh` før udpakning. De eksisterende LLM-udgivelser på GitHub signeres efterfølgende med et script (ellers kan modellerne ikke hentes).
8. **Signering**: `deploy/sign-package.sh <pakke> [ota|llm]` med `SCADA_SIGNING_KEY` (sti til den private nøgle); `make-package.sh` kalder den, når variablen er sat. `release.yml` signerer med en GitHub-secret. CI's OTA-test bruger en engangsnøgle og afprøver: signeret → godkendt; usigneret, ændret, forkert nøgle, `kind=llm` og nedgradering → afvist; `allow-unsigned` → godkendt.

## Trin og filer

1. `deploy/sign-package.sh` (ny), `deploy/keys/udgiver-1.pem` (ny, kun offentlig), `deploy/make-package.sh`, `.github/workflows/release.yml`.
2. `deploy/apply-update.sh` (verificering, nedgraderingsværn, nøgletilføjelse), `deploy/install.sh` (nøgler, `/etc/hypervisionplc-scada/keys`).
3. Backend: `services/updates.py` (`.sig` følger pakken; fejltekst), `services/github_releases.py` (hent `.sig`), `api/updates`, `tool.py` (`allow-unsigned`, `status` viser nøgler), `services/assistant.py` + `llm_catalog.py` + `deploy/apply-llm.sh` (LLM).
4. Frontend: System › Opdatering (vælg `.sig`), Hjælper (manuel upload med `.sig`).
5. Tests: backend (upload med/uden `.sig`, GitHub med/uden `.sig`), CI OTA-scenarierne ovenfor i `.github/ci/ota-test.sh`.
6. Doku: FEATURES, BUGS (S-01), CHANGELOG, RELEASE_NOTES, manual `13-system.md` (opdatering, nødudgang), `docs/UDGIVELSESPROCES.md` (nøglehåndtering), `docs/KATASTROFEOEVELSE.md` (mistet nøgle), `.claude/skills/release/SKILL.md` (signering ved deploy).
7. `reviewer` (opus, xhigh — root-hjælper og kryptografi, særlig høj risiko), release MINOR (v6.34.0), deploy til demoen og derefter én build mere, så kontrollen ses med den rigtige hjælper.

## Risici

- **Mistet privat nøgle** = ingen opdatering kan installeres, før man som root bruger `allow-unsigned` (SSH) eller lægger en ny nøgle i `/etc/hypervisionplc-scada/keys/`. Nøglen skal derfor have en sikkerhedskopi.
- **Lækket privat nøgle**: en angriber kan signere egne pakker. Ny nøgle + fjern den gamle som root på hvert anlæg; beskrives i proceduren.
- **Overgangen** køres af den nuværende, usignerede hjælper — sidste gang en pakke installeres uden kontrol.
- **LLM-udgivelser** på GitHub skal signeres efter v6.34.0, ellers kan modellerne ikke hentes.
