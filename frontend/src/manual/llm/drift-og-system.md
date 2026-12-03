<!--
Tillæg til hjælperens LLM-manual (vises IKKE i Manual-siden) — se llm/tegn.md og manual_compiler.py.
-->
# Tillæg: Drift, tags og system

## Hvordan vedligeholder jeg serveren fra kommandolinjen (scada-tool, serveren starter ikke, opdatering hænger, glemt adgangskode)?
<!-- kilde: 13-system#m-server-vaerktoejskassen-scada-tool sha:4ea198cc -->
På serveren (SSH, root) findes **`scada-tool`**: `status` (overblik), `check` (diagnose: hvorfor starter serveren ikke — også ugyldig miljøfil, dødt Python-miljø og en database fra en nyere version), `repair-venv [--wheels MAPPE] [--force]` (genskab Python-miljøet efter en OS-opgradering), `logs [--fejl] [-f]`, `start|stop|restart`, `update status|reset|apply FIL.tar|rollback|allow-unsigned` (`reset` rydder en opdatering, der står fast som "i gang"; `rollback` skifter til den forrige version; `status` viser versionerne på disken og udgiverens nøgler; `apply` kræver signaturen `FIL.tar.sig` ved siden af pakken; `allow-unsigned FIL.tar` tillader netop den pakke usigneret i 1 time), `backup list|create|restore FIL.db|FIL.db.gz` (`.db.gz` er katastrofekopien med brugere), `user reset NAVN` (nulstil en adgangskode) og `config`. Ændringer spørger først og logges.

## Hvordan kvitterer jeg en alarm (acknowledge, bekræft alarm, klokken blinker)?
<!-- kilde: 03-alarmer#m-kvitt-r-en-alarm sha:6179b5ce -->
Åbn **Alarmer** (klik på alarmklokken) og tryk **Kvittér** ud for alarmen eller **Kvittér alle** (kun de alarmer, der står på listen). Det kræver rollen operatør. En kvitteret alarm står stadig som aktiv, til årsagen er væk.

## Hvordan udsætter jeg en alarm (skjuler midlertidigt, shelve, undertrykker alarm)?
<!-- kilde: 03-alarmer#m-udsaet-en-alarm sha:66b2773f -->
Åbn **Alarmer**, tryk **Udsæt** ud for en aktiv tag- eller symbolalarm, skriv en begrundelse (mindst 3 tegn) og vælg varighed (15 minutter til 24 timer). Det kræver rollen operatør. Alarmen står under fanen **Udsatte**, hvor **Genindsæt** lægger den tilbage. Når tiden er gået, rejses alarmen igen, hvis den stadig er i alarm; stiger den til et højere niveau, ophæves udsættelsen af sig selv. Kommunikations- og systemalarmer kan ikke udsættes.

## Værdien er grå, svag eller tonet ned — hvorfor (dårlig kvalitet, kommunikationsfejl, gammel værdi)?
<!-- kilde: 02-drift#m3-naar-vaerdien-ikke-er-frisk-datakvalitet sha:e0067ce8 -->
Værdien er ikke frisk: der er kommunikationsfejl til PLC'en, en ekstern enheds (RS485/expansion board) værdi er forældet (intet nyt svar i ca. 10 s), tagget kan ikke læses (dårlig), eller der er endnu ingen værdi (ukendt). Symbolet tones ned, og betjening afvises, til værdien er god igen (dog ikke trykknapper/puls, som kun kræver forbindelsen). Tjek PLC'en under **System › Status**.

## Hvordan sletter jeg flere tags på én gang (fjern tags, oprydning)?
<!-- kilde: 05-plcer-og-tags#m-tags sha:167b8961 -->
Under **Tags**: afkryds tagsene (Shift-klik vælger et interval, **Vælg alle** vælger alle viste) og tryk **Slet valgte (N)**. Du ser, hvor tagsene bruges, og bekræfter; der tages backup først. Et enkelt tag slettes med **Slet** i rækken.

## Hvordan sætter jeg en alarmgrænse på et tag (høj temperatur, H, HH, L, LL, hysterese, dødbånd)?
<!-- kilde: 05-plcer-og-tags#m3-alarmer-paa-et-tag sha:12f4bf69 -->
Under **Tags**: tryk **Redigér** ved tagget og udfyld **H**/**HH** (høj) eller **L**/**LL** (lav). **Dødbånd** er alarmens hysterese: hvor langt værdien skal tilbage, før alarmen ophører. **Forsinkelse** er hvor længe grænsen skal være overskredet. Prioriteten følger som standard niveauet (HH/LL høj, H/L medium), men **Prioritet** på tagget kan sættes til Høj, Medium eller Lav. Under **Konsekvens**, **Handling** og **Svartid** kan du beskrive, hvad alarmen betyder og hvad operatøren skal gøre; teksten vises under alarmen.

## Hvordan opretter jeg en ny bruger (ny konto, login til en kollega)?
<!-- kilde: 13-system#m-brugere sha:4a3e4b2f -->
Som admin: **System › Brugere**, udfyld **Brugernavn**, vælg **Rolle** og en **midlertidig adgangskode** (mindst 10 tegn), og opret. Brugeren vælger sin egen adgangskode ved første login. Viewer, operatør og driftpanel kan begrænses til udvalgte tegninger.

## Hvordan skifter jeg min egen adgangskode?
<!-- kilde: 13-system#m-bruger sha:72754ae5 -->
Klik **Bruger** i topmenuen og vælg **Skift adgangskode**. Skriv den nuværende og den nye to gange (mindst 10 tegn) og tryk **Gem**.

## Hvordan tager jeg en backup, og hvordan gendanner jeg?
<!-- kilde: 13-system#m-backup sha:09b8cacc -->
Som admin: **System › Backup**. **Hent backup** gemmer opsætningen som en fil; **Gendan backup** indlæser en fil, `.json` eller `.json.gz` (den nuværende tilstand gemmes først). Servergemte backups er komprimeret, og der tjekkes for ledig plads før hver backup. Automatisk backup og eksterne destinationer (SFTP, SMB, NFS …) sættes op samme sted; **Kør backup nu** starter en med det samme. Brugere er ikke med i den almindelige backup, men i **katastrofekopien** (`scada-db-….db.gz`, uden sessioner og uden `secrets.json`), som tages ved hver planlagt backup og sendes til de destinationer, hvor *Katastrofekopi* er slået til (som standard slået fra). Den gendannes på en ny maskine med `sudo scada-tool backup restore FIL.db.gz`; PLC-adgangskoder skal sættes igen eller lægges tilbage med din egen kopi af `secrets.json`. `secrets.json` har selv en `.bak` (forrige gode version); er filen ødelagt, sikres den som `.corrupt-<tid>`, `.bak` bruges, og **Status** melder det (rød fejl hvis `.bak` heller ikke dur: så skal adgangskoderne sættes igen).

## Hvordan opdaterer jeg SCADA'en til en ny version?
<!-- kilde: 13-system#m-opdatering sha:74fd8445 -->
Som admin: **System › Opdatering**. **Upload** opdateringspakken (`scada-<version>-b<build>.tar`) sammen med dens signaturfil (`….tar.sig`) — eller hent den med **Søg efter opdatering på GitHub** — tjek version og kontrolsum, og tryk **Installér og genstart**. Fra v6.34.0 skal pakken være **signeret af udgiveren**; en usigneret eller ændret pakke afvises med *Pakken er ikke signeret af udgiveren*, og en pakke med lavere build end den kørende afvises også (gå tilbage med `scada-tool update rollback`). `scada-tool update status` viser udgiverens nøgler; `sudo scada-tool update allow-unsigned FIL.tar` tillader netop den pakke usigneret i 1 time. Serveren tager backup og en databasekopi først, bygger den nye version ved siden af den kørende, skifter over og genstarter, og ruller selv tilbage (med den forrige versions biblioteker, og databasekopien, hvis skemaet er ændret), hvis den nye version ikke svarer inden for 4 minutter. Ved strømsvigt midt i en opdatering starter serveren næste gang på den forrige version. Kræver Debian 13 / Raspberry Pi OS trixie (Python 3.13); på Debian 12 afvises opdateringen, uden at noget ændres.

## Hvordan genstarter jeg serveren eller tjenesten?
<!-- kilde: 13-system#m3-genstart sha:2678aec2 -->
Som admin: nederst på **System › Konfiguration**, sektionen **Genstart**: **Genstart SCADA-tjenesten** (kun programmet) eller **Genstart maskinen** (hele maskinen, 1–2 minutter). Fra kommandolinjen: `sudo systemctl restart hypervisionplc-scada` eller `sudo reboot`. Hænger eller dør tjenesten, genstarter systemd den selv (watchdog efter 30 s; hukommelsesloft 3 GB).

## Disken er fuld — hvad gør jeg?
<!-- kilde: 13-system#m3-fuld-disk-scada-maint sha:5d386e12 -->
Se **System › Status** (ledig disk). Ryd op på maskinen som root med `scada-maint`: `scada-maint status` viser hvad der fylder, `scada-maint emergency` rydder trin for trin, til der er plads nok (logfiler, gamle backups, gammel trend-historik). Trend-databasen kan også flyttes til en anden disk (*System › Konfiguration*).

## Hvordan vælger og installerer jeg en model til hjælperen (LLM)?
<!-- kilde: 13-system#m-hjaelper-llm sha:4de76571 -->
Som admin: **System › Hjælper (LLM)**. Vælg hardwareprofil, og tryk **Hent og installér** ved en variant: *Hurtig*, *Standard* (anbefalet), *Stor* (kræver profilen vm-32) eller *Test (9B)* (Qwen3.5-9B til afprøvning, langsom på 4 vCPU). Uden internet installeres en samlet LLM-pakke med **Vælg LLM-pakke og .sig …** (pakken og dens signaturfil; en usigneret LLM-pakke afvises, men en allerede installeret model kører videre). På en VM med 16 GB RAM (profilen vm-16, anbefalet 30 GB disk) kan kun Hurtig og Standard vælges; Stor og Test (9B) overstiger hukommelsesloftet på 9000 MB og kræver profilen vm-32 (en model, der ikke passer, afvises med en forklaring); giver hjælperen op efter gentagne nedbrud, står det på siden, og du trykker Slå til; hold mindst 3 GB disk ledig. På Raspberry Pi 5 findes Hurtig og Standard; de kræver Raspberry Pi OS 13 "Trixie". Pi 5 er ikke et krav.

## Hvordan ser jeg, hvem der har ændret noget eller skrevet til PLC'en (revisionsspor, audit, hvem gjorde hvad)?
<!-- kilde: 13-system#m-log sha:22048344 -->
Åbn **System › Log** (tekniker og admin). Loggen viser alle skrivninger til PLC'erne og alle ændringer af opsætningen — også afviste forsøg — med tidspunkt, bruger, handling og resultat. Filtrér med *Skrivninger*, *Til/fra*, *Pulser* m.fl. Ændres et tag, står gammel og ny værdi for de rettede felter i detaljerne (fx `alarm_h: 80 → 75`). Alarmkvitteringer står under **Alarmer › Historik**.

## Hvordan importerer eller henter jeg mange tags på én gang (hent tags fra PLC'en)?
<!-- kilde: 05-plcer-og-tags#m-tags sha:167b8961 -->
Under **Tags**: tryk **Foreslå tags fra PLC**. SCADA'en henter PLC'ens variabler som forslag; afkryds dem, du vil have, og tryk **Importér valgte**. En hel opsætning med tags flyttes mellem servere med **System › Backup** (hent og gendan).

## Hvordan begrænser jeg en operatør til én eller få tegninger (tegningsadgang, kun se én tegning)?
<!-- kilde: 13-system#m-brugere sha:4a3e4b2f -->
Som admin: **System › Brugere**, vælg **Tegningsadgang** for brugeren (viewer, operatør eller driftpanel) og sæt hak ved de tegninger, brugeren må se. Brugeren ser så kun de tegninger og deres tags og kan kun betjene dér. Tekniker og admin ser altid alle tegninger.
