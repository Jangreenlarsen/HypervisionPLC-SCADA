# Platforme og krav

Opdateret 2026-12-01. SCADA-serveren er én systemd-service (Python/FastAPI) på **Debian 13 (trixie) eller Raspberry Pi OS trixie (64-bit) med Python 3.13**. Den er **ikke bundet til en Raspberry Pi**: samme pakke og samme `install.sh` bruges på en Pi og i en Linux-VM. Al kommunikation med PLC'en sker fortsat kun via PLC'ens REST API, så serveren kan stå hvor som helst, der har netværk til PLC'en.

## Målplatforme

| Platform | Arkitektur | Hjælper (LLM) | Bemærkning |
|---|---|---|---|
| **Linux-VM, 16 GB RAM, 30 GB disk** (anbefalet) | x86_64 eller arm64 | ja: *Hurtig* og *Standard* anbefales (*Stor* og Qwen3.5-9B kræver profilen *vm-32*: de overstiger loftet på 9000 MB, og kataloget afviser dem på *vm-16*, se nedenfor) | Demoen (scada.laces.dk) er en VM med 15,7 GB RAM; målt 2026-11-23. Profilen *vm-16* |
| VM/PC med 8 GB RAM | x86_64 / arm64 | ja, *Hurtig* og *Standard* | Profilen *vm-8* |
| VM/PC med 32 GB RAM eller mere | x86_64 / arm64 | ja, alle modeller | Profilen *vm-32* |
| Raspberry Pi 5 (8-16 GB) | arm64 | ja, *Hurtig* og *Standard* | Kræver Raspberry Pi OS 13 "Trixie" eller nyere til hjælperen. Profilen *pi5* |
| Raspberry Pi 4 | arm64 | nej | SCADA'en kører fint; hjælperen er slået fra. Profilen *pi4* |
| Lille VM/PC (under 8 GB RAM) | x86_64 / arm64 | nej | Profilen *lille* |

**Styresystem (fra v6.30.0):** Debian 13 *trixie* / Raspberry Pi OS *trixie*, 64-bit (x86_64 eller aarch64), Python 3.13. **Debian 12 (bookworm, Python 3.11) understøttes ikke længere**: `install.sh` afviser med en klar besked, før noget røres, og en OTA-opdatering melder blot fejl, så serveren bliver på sin version, til styresystemet er opgraderet. Grunden er de låste biblioteker (SIK-8): pakken indeholder hjul (`wheels/`) bygget til netop Python 3.13 på x86_64 og aarch64, som installeres uden internet og kontrolleres mod SHA256 i `backend/requirements.lock`.

Pi 5 er altså **ikke et krav**. Profilen foreslås automatisk ud fra maskinen (`backend/app/services/hwprofile.py`) og bekræftes under *System › Konfiguration*, eller sættes ved installation med `install.sh --hw <profil>`.

## VM med 16 GB RAM og 30 GB disk

**Minimum for SCADA'en alene (skøn, ikke målt):** 2 vCPU, 2 GB RAM, 8 GB disk. **Anbefalet med hjælperen:** 4 vCPU (8 til modellen *Stor*), 16 GB RAM, 30 GB disk, NTP, og et netværk med adgang til PLC'en (og til GitHub, hvis opdateringer hentes derfra).

### Hukommelse (profilen *vm-16*)

| Post | Omtrent |
|---|---|
| Loft for hjælperens model (`llm_mem_mb`) | 9.000 MB |
| Loft for SCADA-tjenesten (`MemoryMax=3G`, DRI-5; ingen `MemoryHigh`, som ville bremse på sidecache; `OOMScoreAdjust=-200`) | 3 GB |
| Rest til styresystem og filcache | ca. 3,7 GB |

Målt på demo-VM'en: 15,7 GB samlet og 10,3 GB tilgængelig under drift (2026-11-23).

**Profilerne *pi5* og *vm-8* (8 GB) er overbooket med vilje:** hjælperens loft (6000 MB) plus SCADA-tjenestens loft (3 GB) er mere end maskinens RAM. Lofterne er grænser, ikke reserveret hukommelse: SCADA bruger normalt 0,1-0,3 GB (Status › SCADA-tjenesten), og *Standard* ligger stabilt på 3,9 GB (spidsen på 5,4 GB tæller modelfilens sider, som kernen kan frigøre). Mangler maskinen hukommelse, vælger kernen hjælperen først (`OOMScoreAdjust=500` mod SCADA'ens `-200`), så SCADA kører videre.

**Modellerne mod loftet på 9000 MB** (Linux, kontekst 8192, målt 2026-11-23, se `docs/LLM_ANALYSE.md`, femte måling): *Hurtig* 2,7 GB og *Standard* 5,4 GB i spids holder sig under loftet; *Stor* (Ministral-3-8B) når 10,2 GB og Qwen3.5-9B 9,4 GB og overstiger det, og Gemma 4 12B når 12,6 GB. Loftet er et hårdt `MemoryMax` på tjenesten uden swap, så *Stor* og 9B hører kun hjemme på *vm-32* (loft 20000 MB); kataloget (`peak_mb` i `deploy/llm-models.json`, skøn = filstørrelse × 2,1 for umålte) tillader dem ikke på *vm-16*, og på *pi5*/*vm-8* er loftet 6000 MB (*Hurtig* og *Standard* passer, *Stor* og 9B gør ikke). Hukommelsesloft pr. profil: *pi5*/*vm-8* 6000 MB, *vm-16* 9000 MB, *vm-32* 20000 MB. Tjenesten giver op efter tre nedbrud på 10 minutter (`StartLimitBurst`). På demo-VM'en (4 vCPU) tog et svar fra Ministral 341 s.

### Disk (30 GB)

Målt på demoen: 20,2 GB disk, 7,8 GB brugt (styresystem, SCADA, data og installeret hjælper). Pakkerne er målt på de færdige filer.

| Post | Størrelse | Kilde |
|---|---|---|
| Modellen *Hurtig* (Qwen3.5-2B Q4_K_M) | 1,3 GB | `deploy/llm-models.json` |
| Modellen *Standard* (Qwen3.5-4B Q4_K_M) | 2,7 GB | samme |
| Modellen *Stor* (Ministral-3-8B Q4_K_M), kun *vm-32* | 5,2 GB | samme |
| LLM-pakke til installation (tar) | 1,4 / 2,8 / 5,3 GB | `scada-llm-*.tar` |
| Opdateringspakke (OTA) | ca. 40 MB (inkl. ca. 20 MB hjul til x86_64 og aarch64) | `scada-<version>-b<build>.tar` |
| Programversioner (DRI-1) | 2 versioner à skønsvis 150-250 MB (kode + venv) i `/opt/hypervisionplc-scada-releases`, under en opdatering 3 | `deploy/install.sh` |
| Databasekopi fra før seneste opdatering | som `scada.db` | `/var/lib/hypervisionplc-scada-update/` |
| Sikkerhedskopier | 7 automatiske + 2 trend-kopier, ældre slettes. Projekt-backups er gzip (`.json.gz`, ca. 10-15 % af den ukomprimerede størrelse; fra ca. 400 MB til nogle få MB for 7 stk.); trend-kopierne er `.db.gz`. **Katastrofekopier** (`scada-db-*.db.gz`, hele databasen uden sessioner; 7 gemmes, DRI-2) fylder databasens komprimerede størrelse hver — typisk nogle få MB, men en stor audit/alarmhistorik kan give titals af MB; budgettér ca. 7 × databasen ÷ 3. Pladscheck før kopien: 2 × databasen + WAL + gz-skøn + 200 MB. `scada-maint backups` rydder dem som en egen slags. Før hver backup kræves filens forventede størrelse (mindst 50 MB; trend: databasen × 1,2) **plus 200 MB** ledigt (DRI-3) | `backend/app/services/backup.py` |
| Tegningsversioner | de 50 nyeste pr. tegning + den aktive; ældre slettes automatisk (DRI-3) | `backend/app/services/drawings.py` |
| Trends | 30 dages opbevaring af rå målinger (demo: 34 MB) | `backend/app/services/trends.py` |
| Trends, nedsamplet historik (NY-5) | Se *Trend-budget* nedenfor: 10-minuts-rækker (standard 365 dage) og 1-times-rækker (standard 1825 dage = 5 år) ovenpå de rå målinger | `backend/app/storage/trends_db.py` |

### Trend-budget (NY-5)

Rå målinger opbevares i `retention_days` (30). Kun det, der nærmer sig slutningen af den tid (ældre end afskæringen + 1 døgn), rulles op til 10-minuts- og 1-times-rækker (min, max, tidsvægtet gennemsnit, antal, sidste værdi), og de rå slettes først bagefter. Rå og rollup overlapper altså højst ca. ét døgn.

**Målt** (syntetisk, 500 tags × 1 måling/min, 60 døgn genereret og rå ældre end 30 døgn slettet som i drift; trend-databasen oprettet med `auto_vacuum=INCREMENTAL`): rå 30 døgn = 21,6 mio. rækker, ca. **28 byte pr. række** (613 MB); rollup ca. **59 byte pr. række**. Efter opruldning og sletning af rå: **769 MB** (rå 30 døgn + 31 døgns rollup, 144 10-minuts- og 24 timerækker pr. tag pr. døgn). Opruldning af 31 døgns backlog tog 63 s (15.500 portioner, største skrivetransaktion 110 ms, i snit 4 ms); en times nye data for alle 500 tags tager ca. 0,4 s.

**Regneeksempel, 500 tags ved 1 måling/min, standardopbevaring** (rækker pr. tag pr. døgn × 59 byte; uafhængigt af målefrekvensen, så dyrere end rå kun for tags, der gemmer sjældnere end hvert 10. minut):

| Niveau | Rækker | Disk |
|---|---|---|
| Rå, 30 døgn (1.440 pr. tag pr. døgn) | 21,6 mio. | ca. 0,6 GB |
| 10 minutter, 365 døgn (144 pr. tag pr. døgn) | 26,3 mio. | ca. 1,55 GB |
| 1 time, 1825 døgn (24 pr. tag pr. døgn) | 21,9 mio. | ca. 1,3 GB |
| **I alt** | | **ca. 3,5 GB** (7 MB pr. tag) |

Heraf pr. tag: rå ca. 1,2 MB, 10 minutter ca. 3,1 MB, 1 time ca. 2,6 MB. Færre tags skalerer lineært (100 tags ca. 0,7 GB, 20 tags ca. 0,14 GB). Tags, der kun gemmer ved ændring, fylder mindre som rå, men rollup-rækkerne er højst 168 pr. døgn pr. tag.

**Budget og standarder:** *VM, 30 GB disk* (ca. 19 GB til rådighed efter styresystem, SCADA og hjælper, og mindst 3 GB skal forblive ledige): trend-budget ca. 5 GB, så standarderne (3,5 GB ved 500 tags) har ca. 30 % margin. *Pi med lille SD-kort* (16-32 GB, ca. 1-2 GB til trends): typisk 20-100 tags, dvs. 0,14-0,7 GB med standarderne; ved flere tags eller et 16 GB-kort sænkes 10-minuts-opbevaringen til 90 døgn (0,8 MB pr. tag) og 1-times-opbevaringen til 730 døgn (1 MB pr. tag) under *System › Konfiguration* — så fylder 300 tags ca. 0,9 GB. Fejler opruldningen, bevares de rå (intet slettes uden rollup), og fejlen vises på *Status* — så vokser disken, til fejlen er rettet.

**Sikkerhed for data:** sene eller genlagte rå punkter (flush, "database is locked", et ur der rettes tilbage) sænker tagets vandmærke i samme transaktion og rulles op igen, før de kan slettes; opruldningens mål er højst *nu − 2 timer*; ved konflikt bevares min/max altid. Rå punkter slettes højst til *vandmærket − 6 min* (sidste punkt før vandmærket bevares som udgangspunkt for næste portion). Opbevaring af rå data er mindst **2 dage**. `SCADA_TREND_ROLLUP_10M_DAYS` (7-3650) og `SCADA_TREND_ROLLUP_HOUR_DAYS` (30-7300) uden for grænserne får tjenesten til at nægte start (exit 78) — 0 ville slette al nedsamplet historik. En **kortere** opbevaring i *System › Konfiguration* viser først et skøn over, hvor mange rækker og MB der slettes, og kræver bekræftelse; selve sletningen skrives til audit-loggen (`trend.rollup.purge`, med antal rækker). *Status* advarer ved fejl i opruldningen og når den er mere end 2 døgn bagud.

**Nedgradering** til en version uden nedsampling: de nye tabeller (`rollup_10m`, `rollup_1h`, `rollup_state`) ignoreres og bliver i filen som dødvægt (ca. 59 byte pr. række; slettes ikke automatisk). Ældre versioner sletter rå data efter opbevaringstiden uden at rulle op, så grafer ældre end den tid er tomme igen — den nedsamplede historik er først tilgængelig, når en version med NY-5 køres igen (de gemte rækker bruges da straks). En trend-kopi fra en nyere version kan flettes ind i en ældre (de ekstra tabeller ignoreres); omvendt flettes en gammel kopi uden rollup ind i en ny uden problemer (rå punkter før vandmærket rulles op igen).

**Frigivelse af plads:** en ny trend-database oprettes med `auto_vacuum=INCREMENTAL`, og `reclaim()` returnerer de frie sider til filsystemet efter hver oprydning (i små stykker, lås slippes imellem; målt 25 s for 21,6 mio. slettede rækker, filen gik fra 1381 til 769 MB). En **eksisterende** database ændres ikke (det kræver en fuld VACUUM): den genbruger sine frie sider, men skrumper ikke — `scada-maint trends --shrink` kompakterer. Trend-kopien i backup (`trends-auto-*.db.gz`) indeholder rollup-tabellerne og vokser tilsvarende.

**Installation af en model:** `deploy/apply-llm.sh` kræver, ud over den uploadede pakke, plads til en kopi under udpakning, den gamle model, der først fjernes til sidst, og 1 GB luft. Efter uploadet skal der altså være ca. 11,5 GB fri for *Stor* (5,3 + 5,2 + 1) og ca. 6,5 GB for *Standard* (2,8 + 2,7 + 1); med selve pakken på disken er det samlet op til ca. 17 GB for *Stor* og ca. 9 GB for *Standard*. Med 30 GB disk og ca. 5-8 GB i brug er der plads til at skifte model, men ikke til at have *alle* modeller liggende ved siden af hinanden, hvis den ledige plads skal holde sig over advarselsgrænsen.

**Opdatering:** `install.sh` afviser en ny version, hvis der er under 1 GB ledigt på `/opt` (intet ændres).

**Advarsler:** *Status* melder lav plads ved under 10 % eller 1 GB ledigt og fejl ved under 5 % eller 200 MB. På 30 GB betyder det, at der bør være **mindst 3 GB ledigt** i drift.

### Før en VM tages i brug

1. Installér Debian 13 trixie, 64-bit (server uden grafisk miljø), og kør `deploy/bootstrap.sh` eller `deploy/install.sh` (se README).
2. Kontrollér under *System › Konfiguration*, at profilen er *vm-16*, og under *Status*, at uret er synkroniseret og disken har mindst 3 GB ledigt.
3. Tag en backup (*System › Backup*), og kontrollér at den kan gendannes, før anlægget sættes i drift.
4. Kør en testbetjening og en alarm igennem fra en browser på det rigtige netværk.

## Hvad der ikke ændrer sig

- Kun SCADA-serveren taler med PLC'en; browsere taler kun med SCADA-serveren.
- `pytest` og `npm test` kører på udviklingsmaskinen (Windows 11); produktion er Debian/Linux.
- Selv på en VM skal ændringer, der rører systemd, rettigheder eller filstier, prøves i en systemd-service på en Linux-maskine, ikke kun i en lokal shell.
