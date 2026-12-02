# Udgivelsesproces: `dev` og `main` (feature-frys)

Mål (produktionsanalysen, afsnit C): `main` skal være **stabil** og kun få rettelser, når systemet er i pilot/drift. Nye funktioner bygges på `dev`.

## Grene
| Gren | Indhold | Hvem tester |
| --- | --- | --- |
| `dev` | Alt arbejde, hver ændring får version og build (`version.json`) | Claude + Jan i udvikling |
| `main` | Kun det, der er testet og godkendt | Jan (accepttest, pilot) |

Der arbejdes aldrig direkte på `main`. Efter hver commit på `dev` spørges: *"Vil du også merge til `main`?"* — svaret ja merger `dev` → `main` med `--no-ff` (CLAUDE.md, regel 5).

## To faser
**Fase 1 — udvikling (i dag):** `main` følger `dev` efter Jans OK. Testserveren og demoen kører `main` eller `dev`-pakker.

**Fase 2 — pilot/drift (indføres, når Jan siger det):** *feature-frys.*
1. `main` får kun `fix:`-commits (og dokumentation). En ny funktion får `dev` og går først på `main` i en planlagt udgivelse.
2. En rettelse laves på `dev`, testes, og merges som en **fix-udgivelse** (PATCH: `5.7.0 → 5.7.1`). Fælder, der kun findes på `main`, hentes ned i `dev` med en merge, så grenene ikke glider fra hinanden.
3. En udgivelse (MINOR/MAJOR) har: release notes (`RELEASE_NOTES.md`), en OTA-pakke, en backup før opdatering (sker automatisk i OTA), og et tidspunkt aftalt med driften.
4. **Opdatering på anlæg:** hverken mid-dag eller uden en der kan se serveren. Efter opdateringen: `scada-tool status` og `scada-tool check`; ved problemer `scada-tool update rollback` (se manualen, kap. 13).

## Før en udgivelse på `main`
- [ ] Hele backend-suiten og frontend-suiten er grønne; `npm run build` uden fejl.
- [ ] Appen kan genstartes på eksisterende data (testen *starts again on existing data*).
- [ ] Reviewer har gennemgået alt, der rører adgang, PLC-skrivninger, data og backup.
- [ ] Accepttest for de berørte områder er afkrydset (`docs/ACCEPTTEST.md`).
- [ ] Pakken er afprøvet på testserveren (`scada-tool check` uden fejl), før den lægges på et anlæg.
- [ ] `CHANGELOG.md`, `RELEASE_NOTES.md`, `FEATURES.md` og `BUGS.md` er opdateret.

## Hvis en opdatering fejler
1. `scada-tool status` — hvor langt nåede den?
2. `scada-tool check` — hvorfor starter serveren ikke?
3. `scada-tool logs --fejl`.
4. Står opdateringen som "i gang": `scada-tool update reset`; ellers `scada-tool update rollback`.
5. Skriv fejlen i `BUGS.md`, ret på `dev`, byg ny pakke.

## Signerede pakker (SIK-4)
Hver OTA-pakke (`scada-<version>-b<build>.tar`) og hver LLM-pakke (`scada-llm-<arch>-<model>-<llama-build>.tar`) skal være signeret af udgiveren. Anlæggene installerer kun en pakke, hvis signaturen passer med en af de offentlige nøgler i `/etc/hypervisionplc-scada/keys/` (root-ejet). Kontrollen sker i root-hjælperne (`deploy/apply-update.sh`, `deploy/apply-llm.sh`), før noget fra pakken pakkes ud eller køres; tjenesten og `scada-tool` forhåndskontrollerer, så en usigneret pakke afvises straks.

**Nøglerne**
| Hvad | Hvor |
| --- | --- |
| Privat nøgle (ed25519) | Kun hos udgiveren: `C:\Users\Jan\.config\hypervision\signing.key` og GitHub-secret `SCADA_SIGNING_KEY` (PEM-indhold). **Aldrig** i git, logs eller på et anlæg. Sikkerhedskopi uden for udviklingsmaskinen (adgangskodemanager eller krypteret USB-nøgle). |
| Offentlig nøgle | `deploy/keys/udgiver-<n>.pem` i repoet. `install.sh` lægger den i `/etc/hypervisionplc-scada/keys/` (0755/0644, root). |
| Kort fingeraftryk | `openssl pkey -pubin -in deploy/keys/udgiver-1.pem -outform DER \| sha256sum \| cut -c1-16` — det samme viser `scada-tool update status` og System › Opdatering. |

**Signering**
- Lokalt: `SCADA_SIGNING_KEY=/c/Users/Jan/.config/hypervision/signing.key sh deploy/make-package.sh` → `scada-….tar` + `scada-….tar.sig`. Uden variablen bygges en usigneret pakke (advarsel) — den kan kun installeres på en ny maskine eller med `sudo scada-tool update allow-unsigned`.
- En enkelt pakke: `SCADA_SIGNING_KEY=… sh deploy/sign-package.sh <pakke> ota|llm`. Værktøjet kontrollerer straks signaturen med samme `openssl pkeyutl -verify`-kommando som anlæggene og afviser en nøgle, der ikke passer med `deploy/keys/*.pem`.
- GitHub: `release.yml` skriver secret'en til en midlertidig fil (umask 077), signerer pakken, sletter filen og lægger `.sig` i udgivelsen.
- LLM: `deploy/publish-llm-release.sh` signerer og lægger `.sig` i udgivelsen. Eksisterende LLM-udgivelser signeres bagefter med `SCADA_SIGNING_KEY=… sh deploy/sign-llm-release.sh --all` (eller `<arch> <model>`) — det skal gøres efter v6.34.0, ellers kan modellerne ikke hentes.

**Den signerede tekst** (ASCII, én linje pr. felt, hver afsluttet med `\n`; signaturen er ed25519 via `openssl pkeyutl -sign -rawin`, gemt base64 på én linje i `<pakke>.sig`). Felterne læses af pakken selv (version.json / manifest.json) og af SHA256 over hele pakken — aldrig af filnavnet eller af en anmodning:
```
HVSCADA-SIG-1
kind=ota
name=scada-<version>-b<build>.tar
sha256=<sha256 af hele pakken, hex>
version=<version>
build=<build>
```
```
HVSCADA-SIG-1
kind=llm
name=scada-llm-<arch>-<model-id>-<llama_build>.tar
sha256=<sha256 af hele pakken, hex>
model=<model-id>
llama_build=<llama_build>
```
`kind` forhindrer, at en LLM-signatur bruges til en OTA-pakke. Signaturen dækker en lille tekst, så en LLM-pakke på flere GB ikke skal læses ind i openssl.

**Regler på anlægget**
- Én gyldig nøgle er nok. Ingen gyldig signatur → *Pakken er ikke signeret af udgiveren*, intet ændres.
- **Nedgraderingsværn (OTA):** en pakke med lavere build end den kørende afvises, også signeret. Tilbage går man med `scada-tool update rollback`. LLM-pakker har intet nedgraderingsværn.
- **Nødudgang (kun OTA):** `sudo scada-tool update allow-unsigned FIL.tar` (eller `--sha256 HEX`) tillader NETOP den pakke usigneret inden for 1 time. Markøren `/var/lib/hypervisionplc-scada-update/allow-unsigned` er root-ejet med rettighederne 0600 og indeholder én linje `<udløb som Unix-tid> <sha256 i små bogstaver>` (udløbet højst 1 time frem); en læsbar kopi `allow-unsigned.info` (0640, gruppen scada) viser den for tjenesten. Hjælperen sletter begge ved den næste anmodning, der når signaturtrinnet — uanset udfaldet — og logger brugen i `update.log` og systemloggen. `--off` fjerner tilladelsen.
- **Nøgler tilføjes, fjernes aldrig:** `install.sh` lægger pakkens nøgler ind ved en ny installation, første gang nøglemappen er tom (overgangen fra v6.33), og når opdateringshjælperen har godkendt pakken. En eksisterende nøgle overskrives aldrig. Nøgleblokken kører, før den nye hjælper installeres.
- **Tilbagekaldt nøgle:** root omdøber den til `<navn>.pem.revoked` i nøglemappen. Så bruges den ikke (kun `*.pem` er nøgler), og `install.sh` lægger den aldrig ind igen, heller ikke fra en pakke, der stadig har den med.
- **Overgangen:** v6.34.0 installeres af den gamle hjælper uden kontrol (sidste gang). Derfra er signatur et krav.

**Hvis overgangen fra v6.33.0 fejler** (fx den nye version svarer ikke og install.sh skifter tilbage): den nye hjælper (`/usr/local/lib/hypervisionplc-scada/apply-update.sh`) er da allerede installeret, men v6.33.0's side og `scada-tool` kender ikke `.sig`, så næste forsøg afvises som usigneret. Vejen ud (SSH som root), én af to:
1. **Med signaturen:** upload `scada-6.34.0-bNNNN.tar` på v6.33.0's side (System › Opdatering), men tryk ikke Installér endnu. Kopiér signaturen ind ved siden af den klargjorte pakke, ejet af tjenesten:
   `sudo install -o scada -g scada -m 0644 scada-6.34.0-bNNNN.tar.sig /var/lib/hypervisionplc-scada/updates/staged.tar.sig`
   (stien er `<SCADA_DATA_DIR>/updates/staged.tar.sig`; standard `/var/lib/hypervisionplc-scada`). Tryk derefter **Installér og genstart**.
2. **Med en tilladelse skrevet i hånden** (v6.33.0's `scada-tool` har ikke `allow-unsigned`) — samme format som `scada-tool` skriver, bundet til pakkens SHA256:
   `sudo sh -c 'umask 077; printf "%s %s\n" "$(( $(date +%s) + 3600 ))" "$(sha256sum scada-6.34.0-bNNNN.tar | cut -c1-64)" > /var/lib/hypervisionplc-scada-update/allow-unsigned'`
   og upload/installér pakken som normalt inden for en time.

**Nøgleskift** — planlagt (den gamle nøgle findes stadig; intet indgreb på anlæggene):
1. `openssl genpkey -algorithm ed25519 -out ~/.config/hypervision/signing-2.key` og `openssl pkey -in ~/.config/hypervision/signing-2.key -pubout -out deploy/keys/udgiver-2.pem`; sikkerhedskopi af den nye private nøgle.
2. Commit `udgiver-2.pem` og udgiv en **overgangsversion**, mens GitHub-secret'en (og `SCADA_SIGNING_KEY` lokalt) STADIG er den gamle nøgle: pakken er signeret med den gamle nøgle, som anlæggene kender, og den har `udgiver-2.pem` med, som install.sh så lægger ind.
3. Først når overgangsversionen er installeret på anlæggene: skift GitHub-secret'en (`gh secret set SCADA_SIGNING_KEY < ~/.config/hypervision/signing-2.key`) og den lokale nøglefil. Næste udgivelse signeres med den nye nøgle.
4. Den gamle offentlige nøgle kan derefter fjernes fra `deploy/keys/` (anlæggene beholder den; tilbagekald den som root, hvis den ikke skal gælde mere).

**Mistet eller lækket nøgle:** der er ingen (betroet) gammel nøgle at signere en overgangsversion med, så hvert anlæg kræver root: den nye nøgle lægges ind i hånden, eller en pakke med den tillades med `allow-unsigned FIL.tar`. Ved lækage tilbagekaldes den gamle nøgle (`.revoked`) på hvert anlæg og fjernes fra `deploy/keys/` FØR den næste udgivelse. Se manualen, kap. 13 › *Signerede pakker og udgiverens nøgle*.
