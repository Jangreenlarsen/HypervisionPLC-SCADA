# Plan: LLM-grænser (DRI-4) — 2026-12-02 — godkendt af Jan 2026-12-02 (8-9B kun på vm-32)

Kilde: `docs/ANALYSE_2026-11-29.md` bølge 4, DRI-4 (fund D-02; BUGS P1 "LLM-kataloget siger 'passer' …"). Ingen nye afhængigheder.

## Nuværende tilstand (verificeret)

- `fits` (`services/llm_catalog.py:117`) = kun `profile in profiles` fra `deploy/llm-models.json`; modellens hukommelse sammenlignes ikke med profilens loft (`hwprofile.py:24-29`, `llm_mem_mb`).
- Kataloget har Ministral-3-8B og Qwen3.5-9B på `vm-16` (loft 9000 MB), men målt spids (`docs/LLM_ANALYSE.md`, VmHWM) er 10,2 og 9,4 GB. Demoen (vm-16) kører i dag Ministral-3-8B (svar 341 s).
- Loftet er `MemoryMax` uden swap (drop-in `limits.conf`, `apply-llm.sh:99`); overskrides det, dræbes llama-server (OOM). `Restart=on-failure`, `RestartSec=15` uden `StartLimit*` → genstartløkke (modellen indlæses og dræbes igen og igen; hver gang flere GB fra disken).
- En manuelt uploadet pakke (`assistant.py:385` `request("install")`) kontrolleres ikke mod profilen.

## Design

1. **Målt spids i kataloget**: `peak_mb` pr. model i `llm-models.json` (målt: Qwen3.5-2B 2700, Qwen3.5-4B 5400, Ministral-3-8B 10200, Qwen3.5-9B 9400; umålte, fx qwen3-4b-2507: skøn = filstørrelse × 2,1, den højeste målte faktor, markeret "skøn").
2. **`fits` = profilen tillader modellen OG `peak_mb ≤ llm_mem_mb` OG styresystemet passer.** Kataloget får `peak_mb` og `reason` ("Kræver ca. 10,2 GB — profilen giver 9,0 GB"), som System › Hjælper viser.
3. **Afvis installation der ikke passer**: hentning (`api/assist.py:190`, findes) og manuelt uploadet pakke (`request("install")` slår manifestets model op i kataloget, ellers skøn fra modelfilens størrelse) → 409 med samme tekst.
4. **Den installerede model, der ikke passer** (demoen): kører videre — ingen automatisk afinstallation. Gul advarsel på Status og Hjælper-siden: "Modellen kan overstige hukommelsesloftet — vælg en mindre model eller en større profil".
5. **LLM-tjenesten giver op efter gentagne nedbrud**: `StartLimitIntervalSec=600`, `StartLimitBurst=3`. Root-hjælperen/statussen melder "Hjælperen er stoppet efter gentagne nedbrud (fx for lidt hukommelse)"; "Start" kører `systemctl reset-failed` først. SCADA påvirkes ikke.
6. **Profilerne** (Jan 2026-12-02): Ministral-3-8B og Qwen3.5-9B kun på `vm-32`; vm-16 beholder 9000 MB.

## Trin og filer

1. `deploy/llm-models.json`, `backend/app/services/llm_catalog.py` (fits/reason/peak).
2. `backend/app/services/assistant.py` (kontrol ved install, advarsel), `backend/app/api/assist.py`, `backend/app/services/health.py`.
3. `deploy/hypervisionplc-scada-llm.service` (StartLimit), `deploy/apply-llm.sh` (failed-tilstand i status, `reset-failed` ved start).
4. Frontend: Hjælper-siden (grund, "skøn") og Status.
5. Tests: fits/reason ved grænsen og med skøn, afvist download og upload-install, advarsel for installeret model.
6. Doku: FEATURES, BUGS (P1 løst), CHANGELOG, RELEASE_NOTES, manual (Hjælper), `docs/PLATFORM_OG_KRAV.md`.
7. `reviewer` (opus, high — root-hjælperen apply-llm.sh), release MINOR (v6.33.0), deploy.

## Risici

- Demoen kører en model, der ikke passer: den kører videre med advarslen.
- StartLimit kan stoppe hjælperen, til nogen trykker "Start" — tilsigtet.
- Skønnet for umålte modeller kan være optimistisk (2,1 er den højeste målte faktor).
