---
name: release
description: Afslut en kodeændring — versionsbump, CHANGELOG/RELEASE_NOTES, commit, push til dev, OTA-pakke, deploy til scada.laces.dk og kontrol af tegningerne. Brug når en ændring er implementeret og testet og skal ud (/release [bug|feature|build]).
---

Kør trinnene i rækkefølge og stop ved første fejl. Forudsætning: arbejdet er på `dev`, tests/build er kørt (CLAUDE.md regel 8 og 10), og FEATURES.md/BUGS.md er opdateret. Doku-only commits: spring trin 1, 5, 6 og 7 over.

1. **Type**: `bug` → `patch`, `feature` → `minor`, ellers `build` (se regel 1; `major` kun ved skema-migration). Kør `python deploy/bump_version.py <type>` og notér den nye version.
2. **Dokumentation** efter ændringens størrelse:
   - Altid: entry øverst i `CHANGELOG.md` (`## [version build NNNN] — YYYY-MM-DD — beskrivelse`, berørte filer).
   - `RELEASE_NOTES.md` når brugeren kan mærke ændringen (feature, synlig fejlrettelse). Rent interne ændringer kan springe den over.
   - Feature: sæt status i `FEATURES.md`. Bug: løsning i `BUGS.md`. Ændret UI: manualtekst og berørte skærmbilleder i samme commit.
   - Er `frontend/src/manual/*.md` rørt (også kun med et billede): kør `cd backend && .venv/Scripts/python.exe -m app.services.manual_compiler --check`, og `--sync` hvis den klager (hjælperens tillæg i `manual/llm/`); `make-package.sh` afviser ellers, og så skal der en ekstra build til.
   - Layout: forhåndsvis den lokale build mod demoens data FØR deploy (se skillen `/screenshot`), så fejl findes uden en ekstra release.
3. **Commit** kun de berørte filer (aldrig `git add -A`): `vX.Y.Z-bNNNN: beskrivelse`. `.githooks/pre-commit` afviser commit på `main`, nøgler i indekset, manglende versionsbump og manglende CHANGELOG-entry; ret årsagen i stedet for at omgå den.
4. **Push** `origin dev` uden at spørge.
5. **OTA-pakke**: `sh deploy/make-package.sh` → `scada-<version>-b<build>.tar` i projektets rod. Kontrollér at navnet matcher `version.json`.
6. **Deploy til demoen** (altid, uden at spørge): hent login til scada.laces.dk fra memory `demo-plc-access`, og sæt det kun som miljøvariabler på selve kommandoen (aldrig i filer, logs eller svar):
   `SCADA_USER=… SCADA_PASS=… PYTHONIOENCODING=utf-8 python deploy/ota_deploy.py https://scada.laces.dk`
   Scriptet logger ind, uploader, anvender, venter på ny version i `/api/health` og kører `audit_drawings.py` (kun læsning). Returkode 3 = auditten fandt problemer.
7. **Afrapportér kort**: version og build, pakkens filnavn/størrelse/SHA256, om deployen lykkedes (og backupnavn fra apply-svaret), og audit-resultatet sammenlignet med forrige kørsel. Nye flow-beskeder, bindinger uden element eller manglende tags tages alvorligt før næste opgave.
8. **Spørg**: *"Vil du også merge til `main`?"* — ja/"main" = merge `dev` → `main` med `--no-ff` og push `origin main`. Har Jan sagt "merge automatisk i denne session", spring spørgsmålet over, og meld at det er sket.
9. **Tag og GitHub-release** (kun efter merge til `main`; doku-only springes over): `git tag -a vX.Y.Z -m "vX.Y.Z-bNNNN" main` og `git push origin vX.Y.Z`. Findes tagget allerede (samme version, ny build), sættes intet nyt tag. Tagget starter `.github/workflows/release.yml`: hele CI kører (tests, ruff, mypy, svelte-check, build, installationstest på Debian 13, platformtjek på Debian 12, OTA-overgangstest), og den testede pakke udgives som GitHub-release. Følg kørslen med `gh run watch` / `gh run list --workflow=Release -L1`, og meld resultatet. Fejler den, rettes årsagen på `dev`; tagget flyttes aldrig.
