# Plan: NY-14 — hover-info på tegningens symboler — 2026-12-04 — Jan: "gogo"

Kilde: FEATURES.md :51. Kun frontend; ingen nye afhængigheder; ingen backend-ændring (boksen bruger kun data, Overview allerede har — dermed respekteres scope automatisk). Én release (MINOR).

## Beslutninger (afklaringspunkterne i FEATURES)
- **Indhold**: symbolets navn/forklaring; pr. bundet tag: navn, beskrivelse, live-værdi med enhed, kvalitet/alder; PLC (navn + forbindelsestilstand); aktive alarmer på taggene (niveau, prioritet, kvitteret); om symbolet kan betjenes, og ellers hvorfor ikke (passiv visning, manglende rettighed, PLC offline, deaktiveret tag). Kun læsning.
- **Forsinkelse** 400 ms; skjules ved mouseleave, scroll, klik, Escape og når en dialog åbnes.
- **Placering**: ved siden af symbolets bounding box (højre, ellers venstre/under/over efter plads), aldrig over det udpegede; holdes inden for viewporten; `pointer-events: none`; max-bredde ~320 px; fast layout (regel 9).
- **Til/fra**: standard til for engineer/admin, fra for operator/viewer, fra for panel-rollen og ved touch (`pointerType === 'touch'` ignoreres). Gemmes pr. bruger i browseren (localStorage, nøgle med brugernavn; try/catch som alarmSound). Hurtigknap i Overview (fast bredde) + samme valg der, hvor alarmlyden slås til/fra.
- Tilgængelighed: boksen har `role="tooltip"`; tastaturfokus på et betjenbart symbol viser også boksen.

## Trin
1. Ren funktion `lib/hoverInfo.ts` (bygger indholdet ud fra symbol + bindinger + live-cache + alarmer + rettigheder) + `lib/hoverInfoPref.ts` (standard pr. rolle, gem/læs) — vitest.
2. `lib/HoverInfo.svelte` (boksen, placering) og kobling i `pages/Overview.svelte`.
3. Manual (Overview-kapitlet) + skærmbillede; `manual_compiler --check/--sync`.

## Risici
- Ydelse: hover-håndtering må ikke køre pr. live-opdatering — én delegeret pointer-lytter på tegningen.
- Må ikke forstyrre klik-betjening eller SIK-10's scopede stylesheet.
