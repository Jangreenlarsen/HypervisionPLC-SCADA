# Plan: Bølge 5a sikkerhed — SIK-5, SIK-6, SIK-7 — 2026-12-02 — godkendt af Jan ("yes og resten af listen")

Kilde: `docs/ANALYSE_2026-11-29.md` (SIK-5 fund S-05, SIK-6 fund S-09, SIK-7 fund S-06/S-07), BUGS.md linje 28-30. Ingen nye afhængigheder. Én release (MINOR, nye indstillinger), reviewer før commit.

## SIK-6 — absolut sessionslevetid (verificeret: `backend/app/services/auth.py:352-365` fornyer glidende uden loft; `api/auth.py:63` WebSocket bruger samme `session_user`, så en åben fane holder sessionen i live for evigt)
- `sessions.created_at` findes allerede (`storage/db.py:89`) — ingen skemaændring.
- Nye indstillinger i `config.py`: `SCADA_SESSION_MAX_HOURS_PRIVILEGED` (standard 12, gælder `engineer`/`admin`) og `SCADA_SESSION_MAX_HOURS` (standard 24, gælder `viewer`/`operator`). `panel` (driftpanel) har intet loft. 0 = intet loft. Ugyldige/negative værdier → standard.
- `session_user(token, *, renew=True)`: afvis (og slet) sessionen, når `now - created_at` ≥ rollens loft; log info én gang med bruger/rolle. Fornyelsen må aldrig skubbe `expires_at` forbi `created_at + loft`.
- `websocket_user` kalder `session_user(..., renew=False)` — undtagen for rollen `panel` (kiosken har kun WebSocket-trafik og skal ikke logges ud efter 8 t).
- Den 401, `require()` giver, skal sige "Sessionen er udløbet — log ind igen", når årsagen er det absolutte loft (skeln i service, fx en returværdi/undtagelse; ellers den eksisterende tekst).

## SIK-7 — `/ws/live` (verificeret: `api/live_ws.py:66` accepterer før nogen kontrol; `_plc_summary` :37 sender navn + fejltekst for alle PLC'er til alle)
- Origin-tjek FØR `accept()`: samme regel som HTTP-middlewaren `same_origin_writes` (`main.py:106 origin_matches_host`, :349). Flyt funktionen til et modul begge kan importere uden cyklus (fx `app/api/origin.py` eller `app/clientip.py`). Manglende Origin (ikke-browser) tillades som i dag ved HTTP. Afvist → `ws.close(code=4403)` før accept + log warning med origin/ip.
- Loft over samtidige forbindelser pr. bruger: `MAX_WS_PER_USER = 10` (tæller på `app.state`, ned i `finally`). Over loftet: accept, send `{"type":"error","error":"For mange åbne live-forbindelser for din bruger (højst 10) — luk nogle faner"}`, luk med 4429.
- Hastighedsgrænse på `subscribe`: højst 10 pr. 10 s pr. forbindelse; ellers error-besked og luk 1008.
- `plcs`-beskeden: under `engineer` sendes ingen `message` (fejltekst kan indeholde interne adresser) — brug tom streng; begrænsede (scoped) brugere får kun PLC'er, der har tags i deres synlige tags (`scope.visible_tags(user)`; kortlæg tag→plc via db/cache). Genberegnes ved revalidering.
- Frontend `lib/live.ts`: 4403 og 4429 → vis fejlen (fx via eksisterende status/console + `onStatus`), og genforbind med lang backoff (ikke hurtig løkke). Tjek hvor PLC-`message` vises i UI'et og at en tom besked ser pæn ud.
- Tællere til Status/metrics: afviste WebSocket-forbindelser (origin, loft, rate).

## SIK-5 — gemt adgangskode ved skiftet modpart (verificeret: `services/plcs.py:93-112` beholder PLC-adgangskoden ved ny `base_url`; `backup_targets.py:663` nulstiller kun `host_key`; `notifier.py:170` beholder `smtp_password`)
- PLC: ændres `base_url`s skema, vært eller port, og sendes der ikke ny adgangskode i samme kald → slet den gemte adgangskode (`secrets.delete_plc_password`). Log warning + audit-detalje `password_cleared: true`. Svaret skal vise `has_password: false`, og UI'et (PLC-formularen) viser "Adgangskoden er slettet, fordi adressen er ændret — indtast den igen" (eller advarer før gem).
- Backupmål: ændres `host`/`port` (eller `url`/`share`/`export` for metoder uden host) uden ny adgangskode → slet `password`-secret'en (behold klientens egen nøgle `private_key`/`public_key`). UI-besked tilsvarende.
- SMTP: ændres `email.host` uden ny `smtp_password` → slet den. Webhook: ændres `webhook_url`s vært uden nyt token → slet `webhook_token`.
- Restore (`services/backup.py`): gendannes en PLC/backupmål/SMTP-opsætning med en anden modpart end den nuværende for samme nøgle, slettes den gemte hemmelighed tilsvarende (secrets følger ikke med i backup — kontrollér). Log + resultatet viser hvor mange der er slettet.
- Bevar "skriv-kun"-reglen: ingen værdier i svar eller logs.

## Tests (pytest + vitest)
- SIK-6: loft pr. rolle (engineer udløber efter 12 t selv med fornyelse; panel aldrig; 0 = intet loft), WebSocket fornyer ikke (undtagen panel), fornyelse går ikke forbi loftet, 401-teksten.
- SIK-7: fremmed Origin afvises før accept (4403), samme origin + uden Origin accepteres, 11. forbindelse → 4429 og tælleren falder ved lukning, subscribe-flood → 1008, `plcs` uden message under engineer og filtreret for scoped bruger, uændret for engineer.
- SIK-5: hver af de fire modparter + restore; adgangskoden bevares når kun navn/andet ændres, og når ny adgangskode sendes samtidig.
- live.ts: 4403/4429 → ingen hurtig genforbindelse.

## Dokumentation (orkestratoren tager CHANGELOG/RELEASE_NOTES/version)
- Manual: sessionslevetid og indstillingerne (brugerkapitlet / `13-system.md`), hvorfor adgangskoden slettes ved ny adresse (PLC- og backup-/notifikationskapitlerne). Kør `python -m app.services.manual_compiler --check` / `--sync`.
- `BUGS.md` linje 28-30: løsning. `FEATURES.md`: SIK-5/6/7 status.

## Risici
- Driftpanel skal ikke logges ud: dækket af `panel`-undtagelsen (både loft og WS-fornyelse).
- Operatør der kun ser Overview i 8 t uden klik logges ud (WS fornyer ikke længere) — tilsigtet; brug rollen `panel` til vægskærme. Nævnes i manualen.
- Origin bag proxy: Host-headeren er den samme som HTTP-middlewaren allerede bruger (virker på demoen bag nginx).
