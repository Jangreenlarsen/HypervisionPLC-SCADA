# System

Under **System** ligger Status, Log, Brugere, Backup, Opdatering, Notifikationer, Integrationer, Certifikater og Konfiguration. **Status** og **Log** kræver rollen tekniker; de øvrige kræver **admin**.

## Status

![Status: samlet billede øverst (her Opmærksomhed), PLC'erne med kald pr. sekund, serverens og maskinens tal](../../public/manual/status.png)

Siden **Status** viser på ét sted, hvordan serveren og PLC'erne har det — og opdaterer sig selv hvert 5. sekund. Øverst står et samlet billede: **Alt i orden** (grøn), **Opmærksomhed** (gul) eller **Fejl** (rød), og under det en liste over det, der er galt, med en forklaring.

- **PLC'er**: forbindelsen pr. PLC (også *delvis fejl*, hvis kun et område eller en ekstern slave svarer dårligt), hvor længe siden PLC'en sidst svarede, hvor mange kald i sekundet SCADA sender (loftet er 5) og hvor mange gange PLC'en har bedt om færre kald (429).
- **Server**: *event-loop-lag* viser, hvor længe serveren sidste minut var optaget uden at kunne svare — normalt få millisekunder; over ¼ sekund giver gul, over 1 sekund rød. Desuden databasens svartid, antal åbne sider (live-forbindelser), alarmer, trend-historikkens størrelse og alderen på seneste backup.
- **Alarmbelastning** (efter EEMUA 191): *nye alarmer pr. 10 minutter* (gennemsnit over den seneste time og over døgnet; kun nye alarmer tælles, ikke kvitteringer), *travleste 10 minutter* det seneste døgn (**rød** over 10 alarmer — mere end en operatør kan nå at tage stilling til), *stående alarmer* (aktive i mere end 24 timer — gul, når der er nogen) og en tabel over de **hyppigste alarmer de seneste 7 døgn**. Brug tabellen til at finde alarmer, der bør rettes (grænse, dødbånd eller forsinkelse) i stedet for at blive ved med at larme. Tallene beregnes af alarmhistorikken og er også i `/metrics` (`scada_alarm_rate_10min`, `scada_alarm_peak_10min_24h`, `scada_alarms_standing`).
- **Maskine**: ledig disk, hukommelse, **SCADA-tjenestens hukommelse** (kortet *SCADA-tjenesten*: forbrug, højeste forbrug for processen og tjenestens loft; gul over 75 % af loftet, og gul hvis systemet har genstartet tjenesten pga. loftet — systemd nulstiller sin egen oom-markering (`Result=oom-kill`) ved næste start, så et OOM-drab efterfulgt af en automatisk genstart ses i stedet som **automatiske genstarter** (gul, når den seneste ligger under et døgn tilbage; nulstilles af en manuel start eller opdatering). Status viser også fejlede systemd-enheder (langtkørende tjenester og timere), lidt plads på ekstra diske (backup, `/var/log`), en for stor skrivelog (WAL) og LLM-tjenestens hukommelse), CPU-temperatur, **uret** (kortet *Ur (NTP)*: er serverens ur synkroniseret med en tidsserver, hvilken kilde følger det, og har det været synkroniseret siden start (se *Tid* under Konfiguration)? Alarmer, trends og audit bygger på serverens tid, så *ikke synkroniseret* giver gul) og — på en Raspberry Pi — om strømforsyningen har været for svag, eller maskinen har sat farten ned pga. varme.

Gul/rød udløses blandt andet af: en backup, der blev sprunget over, fordi disken er for fuld (rød), en PLC der ikke svarer, mindre end 10 % (rød under 5 %) ledig disk, CPU over 75 °C (rød over 85 °C), og en backup der er mere end 1½ gange ældre end intervallet. Siden kun *læser* — den ændrer intet. De samme problemer bliver også til **alarmer** (niveau SYS), så de ikke overses — se kapitlet Alarmer.

### Prometheus og Grafana (`/metrics`)

Samme tal som på siden kan hentes af Prometheus (og vises i Grafana) fra adressen `https://<serverens adresse>/metrics`. Nederst på Status-siden kan en **admin** trykke **Slå til (opret token)**: siden laver et langt, tilfældigt token og viser det *én gang* sammen med et færdigt eksempel til `prometheus.yml`. Serveren gemmer kun en kontrolsum af tokenet, så det kan ikke hentes igen — mistes det, opretter man blot et nyt (det gamle holder så op med at virke). **Slå fra** lukker for `/metrics` igen.

Adgangen sker med headeren `Authorization: Bearer <token>`; en almindelig login-session giver ikke adgang, og tokenet kan ikke sendes i adressen. Der udleveres kun systemtal (fx event-loop-lag, kald i sekundet til hver PLC, om en PLC svarer, alarmantal, disk, hukommelse, temperatur) — aldrig tag-værdier, tag- eller tegningsnavne, brugere eller adgangskoder. Afviste forsøg tælles og logges. Tokenet følger ikke med i en backup og skal sættes igen på en ny server.

### HTTPS-certifikat (Let's Encrypt)

Siden bruger HTTPS. Som standard med et **selvsigneret** certifikat (browsere advarer); et rigtigt **Let's Encrypt-certifikat** sættes op på maskinen med `hypervision-letsencrypt` (certbot + deSEC) — opskriften står i `docs/TLS_LETSENCRYPT.md`. På Status-siden viser kortet *HTTPS-certifikat udløber om* antal dage; **gul under 21 dage og rød under 7** betyder, at den automatiske fornyelse er stoppet og skal ses efter (`hypervision-letsencrypt status`). Det selvsignerede certifikat bliver liggende, hvis udstedelsen fejler, så siden kan altid åbnes. **HSTS** (`Strict-Transport-Security`) er som standard slået fra, fordi en browser, der har set headeren, ikke kan klikke sig forbi en certifikatadvarsel; med et rigtigt certifikat slås det til med én fil på maskinen (se `docs/TLS_LETSENCRYPT.md`). API'ets egne `/docs`, `/redoc` og `/openapi.json` er slået fra (integrations-API'ets beskrivelse er uændret).

## Notifikationer

![Notifikationer: hvilke alarmer, samletid, webhook og e-mail (hemmeligheder vises aldrig)](../../public/manual/notifikationer.png)

Siden **Notifikationer** (admin) lader SCADA sende besked, når en alarm **rejses** eller **ophører** — som **webhook** (JSON til en adresse; virker med Node-RED, Home Assistant, ntfy, Slack/Teams og andre) og/eller **e-mail** (SMTP).

- **Hvilke alarmer:** som standard kun *høj prioritet* (det kan ændres til medium og højere eller alle). *Send også når alarmen ophører* kan slås fra. Kvittering giver aldrig en besked.
- **Samletid:** alarmer inden for samletiden (standard 20 sekunder) sendes som **én** besked, og en besked viser højst 20 alarmer ("… og N flere"), så en alarmstorm ikke fylder indbakken.
- **E-mail kan sendes på to måder:** via en **SMTP-server** eller via **Resend** (deres HTTPS-API; vælg *Udbyder*). Med Resend indsætter du API-nøglen (`re_…`) og bruger en afsender på et domæne, du har verificeret hos Resend.
- **Hemmeligheder er skriv-kun:** webhook-adressen (den kan indeholde en nøgle), et valgfrit Bearer-token, SMTP-adgangskoden og Resend-nøglen gemmes kun på serveren; siden viser kun, *om* de er sat (og webhook-adressens vært). Skriv en ny værdi for at ændre dem, eller vælg *Fjern*. **Skifter du modpart uden at skrive en ny hemmelighed, slettes den gamle:** ændres *SMTP-serveren*, slettes SMTP-adgangskoden; ændres webhook-adressens skema, vært eller port, slettes webhook-tokenet. Det sikrer, at en gemt adgangskode aldrig følger med til en anden server; siden skriver, hvad der blev slettet, og du skriver den igen.
- **Send prøvebesked** sender straks en besked med den gemte opsætning og viser den præcise fejl pr. kanal (fx *HTTP 404* eller et afvist login).
- **Fejl:** en mislykket afsendelse prøves igen (efter 5, 30 og 120 sekunder). Mislykkes flere afsendelser i træk, vises det her, på Status-siden og som en **SYS-alarm**. Tabellen *Status* viser de seneste 50 afsendelser; tællere findes også i `/metrics`. Beskeder, der venter på at blive sendt, ligger i hukommelsen og går tabt, hvis tjenesten genstarter. Adressen kan pege på en maskine på det lokale net (fx Node-RED); kun en admin kan sætte den, og med SMTP-login kræves STARTTLS eller SSL.

**Eskalering af ukvitterede alarmer** (nederst på siden, kun admin): er en alarm stadig **ikke kvitteret** efter en tid, sendes der besked til næste modtager.

- **Trin (højst 3):** hvert trin har en **ventetid** i minutter efter forrige trin (trin 1: efter at alarmen blev rejst), og om det sendes til **webhook** og/eller til **e-mailadresser, der kun gælder for trinnet** (de erstatter de almindelige modtagere). Er ventetiden tom, bruges tagets **svartid** (*Alarm-rationalisering*), og har tagget ingen, den **standardventetid**, du angiver. Under hvert trin står i ord, hvornår og til hvem det sendes.
- **Hvilke alarmer:** de samme som under *Hvilke alarmer* (prioritet), og kun når *Send notifikationer* er slået til.
- **Stopper straks** når alarmen kvitteres, når den går væk, og når den **udsættes**. Stiger alarmen (H til HH), begynder et nyt forløb. Vælg *Send også en besked, når en eskaleret alarm er væk*, hvis de eskalerede skal have besked om, at den er ophørt. (Der findes endnu ingen vedligeholds-/undertrykkelsestilstand for alarmer.)
- **Gentagelse:** sidste trin kan gentages hver N minut, højst 1-10 gange.
- **Genstart og dubletter:** SCADA husker i databasen, hvilke trin der er sendt for hver alarm, så en genstart aldrig sender et trin to gange. Er flere trin eller gentagelser forfaldet på én gang (fx efter nedetid eller en ny opsætning), sendes kun det **højeste**; de lavere springes over. Mislykkes en eskalering (efter forsøg igen efter 5, 30 og 120 sekunder), prøves den igen — højst 3 gange i alt og højst hvert 5. minut, så længe alarmen er ukvitteret. Den tælles, vises under *Eskalering* (og som en gul advarsel på Status ved gentagne fejl) og står i auditloggen.
- **Alarmflod:** trin, der forfalder samtidig, sendes som **én** besked pr. trin (højst 20 alarmer vist), og der sendes højst *loftet* beskeder pr. time (standard 20, tælles på et eget log, så kvittering og flappende alarmer ikke nulstiller det; også *ophørt*-beskeder tæller med); resten venter, til der er plads, og Status viser en advarsel, mens loftet holder beskeder tilbage.
- **Status:** siden viser, hvor mange alarmer der venter på et trin, tællere siden start og de seneste eskaleringer; `/metrics` har `scada_escalation_*`. Hver eskalering står i auditloggen (`alarm.escalation`: trin, alarmer, kanaler samt *antal* og domæner på modtagerne — aldrig adresser eller hemmeligheder). Webhook-kroppen har `"type":"alarm_escalation"` og hændelsen `"escalate"` med `step`, `repeat` og `unacked_min`.

Webhook-kroppen er `{"type":"alarm","instance":…,"version":…,"time":…,"events":[{"event":"raise"|"clear","key":…,"tag":…,"plc":…,"kind":…,"level":…,"priority":…,"message":…,"time":…}],"more":0}`; et Bearer-token sendes som `Authorization: Bearer <token>`.

## Integrationer

![Integrationer: ny API-nøgle med navn og hvilke tags eller præfikser den må se](../../public/manual/integrationer.png)

Siden **Integrationer** (admin) giver andre systemer — **Node-RED**, **Home Assistant**, Excel/Power BI, scripts — **læseadgang** til anlægget med en **API-nøgle**, uden at de skal logge ind som en person.

- **En nøgle** oprettes med et navn (hvem bruger den?) og en **afgrænsning**: *alle tags*, eller kun de tags og/eller **præfikser** (alle tags, der starter med fx `kedel_`), du vælger. Tags kan **krydses af** i listen (med søgning), og ofte brugte præfikser foreslås som knapper; feltet *Nøglen ser …* viser hele tiden præcis hvilke tags afgrænsningen giver, hvor mange hvert præfiks rammer, og advarer om ukendte tags og præfikser uden træffere. Valgfrit kan nøglen låses til bestemte **IP-adresser/netværk** (fx `10.1.1.0/24`) og have en **udløbsdato**.
- **Tags eller præfikser?** Et **tag** er et præcist navn: `Akum` giver kun tagget `Akum`, og navnet skal findes. Et **præfiks** giver alle tags, hvis navn *starter med* teksten: `PLC1_` giver `PLC1_DI1`, `PLC1_DI2` osv. — også tags, der oprettes senere. Nøglen ser et tag, hvis det står i tag-listen **eller** matcher et præfiks. Brug **tags** til få, bestemte punkter (fx én temperatur til Home Assistant), så nye tags aldrig kommer med af sig selv; brug **præfikser**, når navnene følger anlægsdele (`fyrrum_`, `PLC1_`), så nøglen følger med, når anlægget udvides. Der skelnes mellem store og små bogstaver (`plc1_` ≠ `PLC1_`), og et kort præfiks kan fange mere, end det andet system skal se. *Alle tags* kun til betroede systemer.
- **Nøglen vises kun én gang** (lige efter oprettelsen, sammen med færdige eksempler). Den **genereres af serveren** (256 bit) — ikke af browseren. Serveren gemmer kun en kontrolsum og kan ikke give den tilbage — mistes den, tilbagekaldes den og en ny oprettes. Den kan også **deaktiveres** midlertidigt.
- **Hvad en nøgle kan:** kun læse via `/api/v1/integration/…` — punkter, aktuelle værdier, historik og alarmer. Den kan aldrig bruge resten af SCADA (ingen konfiguration, ingen betjening), og en login-session giver heller ikke adgang dér. Der er **ingen styring** (skrivning) i denne version. Værdierne kommer fra SCADA's cache, så integrationer belaster ikke PLC'erne.
- **Hastighedsgrænse:** 20 kald i sekundet pr. nøgle (kortvarigt 40); derefter svares *429* med `Retry-After`. Brug strømmen (nedenfor) til hurtige opdateringer i stedet for at spørge ofte.
- Tabellen viser sidst brugt, fra hvilken IP, antal kald og afviste kald. Oprettelse, ændring og tilbagekaldelse står i auditloggen (aldrig nøglen). Tællere findes i `/metrics`.

**Kald** (alle med headeren `Authorization: Bearer hv_…`):

| Kald | Svar |
|---|---|
| `GET /api/v1/integration/info` | anlæg, version og nøglens afgrænsning og grænser (til at afprøve forbindelsen) |
| `GET /api/v1/integration/points` | de punkter nøglen må se: navn, beskrivelse, enhed, type (`number`/`bool`), område, om der findes historik |
| `GET /api/v1/integration/values?tags=a,b` | `{"time":…, "values": {"a": {"v": 42, "q": "good", "ts": 1760000000.0}}}` — `q` er kvaliteten (`good`, `comm_error`, `bad`, `unknown`) |
| `GET /api/v1/integration/history?tag=a&start=…&end=…&points=600` | nedsamplet historik (`time`, `mean`, `min`, `max`); kræver at historik er slået til for tagget |
| `GET /api/v1/integration/alarms` | aktive og ukvitterede alarmer inden for afgrænsningen |
| `GET /api/v1/integration/stream` | **strøm** (Server-Sent Events): først `snapshot` (alle værdier + aktive alarmer), derefter `values` med kun ændringer (samlet, højst hvert `interval` s, standard 0,5) og `alarm` (`raise`/`clear`/`change`). Valgfrit `tags=…`, `alarms=false`, `max_events=N`. Hjerteslag hvert 15. s; `closed` hvis nøglen deaktiveres/tilbagekaldes; ved genforbindelse sendes et nyt `snapshot`. Højst 5 strømme pr. nøgle. Bag nginx: buffering er slået fra for strømmen |
| `GET /api/v1/integration/openapi.json` | maskinlæsbar beskrivelse (uden nøgle), kan importeres i Postman og andre værktøjer |

**Sådan læses svaret fra `/values`** — eksempel:

```
{"time":"2026-11-04T14:23:00+00:00","values":{"MBX1coil0":{"v":false,"q":"good","ts":1793802180.6}}}
```

| Felt | Betydning |
|---|---|
| `time` | hvornår svaret blev lavet (UTC) |
| `values.<tag>.v` | værdien: tal eller `true`/`false` (en coil/digital = tændt/slukket). `null` = ingen gyldig værdi lige nu |
| `values.<tag>.q` | kvaliteten: `good` = gyldig og frisk; `comm_error` = SCADA har ikke forbindelse til PLC'en; `bad` = PLC'en svarer, men værdien kan ikke bruges (fx svarer en Modbus-slave bag PLC'en ikke, eller variablen findes ikke/er ikke kompileret); `unknown` = endnu ikke læst |
| `values.<tag>.ts` | hvornår værdien sidst blev læst, i Unix-sekunder (UTC) — ikke hvornår svaret blev lavet |

Ved `comm_error` og `bad` er `v` typisk `null`. Når forbindelsen kommer igen, skifter tagget af sig selv tilbage til `good` med en ny værdi — et kort udfald ses altså som et øjeblik med `comm_error`. Brug altid `q` før `v`: en integration bør ignorere eller markere værdier, der ikke er `good`. Sker udfald tit, ses de på **Status** og i **Log**.

**curl:** `curl -k -H "Authorization: Bearer hv_…" https://scada.laces.dk/api/v1/integration/values` (`-k` kun med selvsigneret certifikat).

**Strøm med curl:** `curl -k -N -H "Authorization: Bearer hv_…" https://scada.laces.dk/api/v1/integration/stream`. I Node-RED kan en SSE-node (fx *node-red-contrib-sse-client*) bruges med samme header.

**Node-RED:** brug noden *http request* (GET, returnér et parset JSON-objekt) med headeren `Authorization` = `Bearer hv_…`; kobl den til en *inject*-node med et interval, og læs `msg.payload.values.<tag>.v`. Ved selvsigneret certifikat slås *Verify server certificate* fra i node-ens TLS-opsætning.

**Home Assistant** (`configuration.yaml`):

```yaml
sensor:
  - platform: rest
    name: Kedeltemperatur
    resource: https://scada.laces.dk/api/v1/integration/values?tags=kedel_temp
    headers:
      Authorization: Bearer hv_…
    value_template: "{{ value_json.values.kedel_temp.v }}"
    unit_of_measurement: "°C"
    scan_interval: 30
```

Siden bruger Home Assistant REST-sensorer; en automatisk opdagelse (MQTT) kommer i en senere version.

## Log

![Log: tidspunkt, bruger, handling og resultat — med filter øverst](../../public/manual/log.png)

**Log** er systemets revisionsspor: **alle skrivninger til PLC'erne og alle ændringer af konfigurationen** — også afviste forsøg. Hver linje viser tidspunkt, bruger, handling, hvad den gjaldt og om det lykkedes. Brug filtrene (*Alt*, *Skrivninger*, *Til/fra*, *Pulser* og flere) til at indsnævre, og **Opdatér** for at hente nyt. Loggen kan ikke redigeres. Ændrer nogen et tag (fx en alarmgrænse, prioritet eller forsinkelse), står **gammel og ny værdi** for de felter, der blev ændret, i detaljerne (fx `alarm_h: 80 → 75`); en tom værdi vises som –.

## Brugere

![Brugere: roller, tegningsadgang, aktivér/deaktivér og oprettelse af en ny bruger](../../public/manual/brugere.png)

**Brugere** (admin) styrer, hvem der må hvad.

- **Ny bruger**: **Brugernavn**, **Rolle** og en **Midlertidig adgangskode** (mindst 10 tegn). Brugeren skal vælge sin egen adgangskode ved første login.
- **Ny adgangskode** nulstiller en brugers adgangskode (en ny midlertidig).
- **Deaktivér/aktivér** spærrer eller åbner kontoen uden at slette den.
- **Slet** fjerner brugeren.
- **Tegningsadgang**: for viewer, operatør og driftpanel kan du vælge, hvilke **tegninger** brugeren ser. Så ser brugeren kun de valgte tegninger på Overview, kun de tags der vises i dem (i Trends kun de trends, der er sat op i tegningerne), og kan kun betjene klik-handlinger i dem. Vælges ingen tegninger, ser brugeren ikke noget (systemet advarer). Tekniker og admin ser altid alle tegninger.

**Sessionens levetid**: du logges ud efter 8 timer uden brug (en åben side med live-værdier **tæller ikke som brug** — kun almindelige kald til serveren, som klik og sideskift, forlænger sessionen). Derudover har hver session en **absolut levetid fra login**, som ikke kan forlænges, uanset hvor aktiv du er: **12 timer** for tekniker og admin og **24 timer** for viewer og operatør. Så skal du logge ind igen, og du får beskeden *Sessionen er udløbet — log ind igen*. Rollen **driftpanel** (vægskærme og kiosker, der kun har live-visning) har ingen grænse, og dens åbne live-forbindelse holder sessionen i live. En operatør, der kun ser Overview i mere end 8 timer uden at røre noget, bliver derfor logget ud — brug rollen *driftpanel* til en skærm, der altid skal stå tændt. Grænserne kan ændres af den, der driver serveren, med miljøvariablene `SCADA_SESSION_MAX_HOURS_PRIVILEGED` (tekniker/admin, standard 12) og `SCADA_SESSION_MAX_HOURS` (viewer/operatør, standard 24); `0` betyder ingen grænse, og ugyldige værdier giver standarden.

**Live-forbindelser**: en **session** (ét login på én skærm eller browser) kan have højst **10** åbne live-forbindelser (en browserfane bruger typisk 1-2), så en fælles konto på mange skærme rammes ikke — hver skærm har sit eget login; er der flere i samme session, afvises den nye med *For mange åbne live-forbindelser for din bruger — luk nogle faner*. Live-forbindelsen afvises, hvis den forsøges åbnet fra en anden side end SCADA-serverens egen, og en hurtig række ændringer af hvad en side følger med i (fx i editoren) samles, så forbindelsen ikke lukkes af en normal byge; kun en egentlig oversvømmelse (over 60 beskeder på 10 sekunder) lukker den, og PLC-fejltekster (som kan indeholde interne adresser) vises kun for tekniker og admin; en begrænset bruger ser kun status for de PLC'er, hans egne tegninger bruger. **Status** viser, hvor mange forbindelser der er afvist siden start (`scada_ws_rejected_total` i `/metrics`).

> Systemet tillader **ikke**, at den sidste aktive administrator slettes, nedgraderes eller deaktiveres — så ingen kan låse sig ude. Reglerne håndhæves af serveren.

**Login-låsning**: efter 5 forkerte adgangskoder på 5 minutter fra samme adresse er brugernavnet låst i 60 sekunder fra den adresse. Kommer der 10 forkerte forsøg på samme brugernavn fra forskellige adresser, låses brugernavnet helt, først i 30 sekunder og derefter dobbelt så længe hver gang, højst 15 minutter; låsen nulstilles efter en time uden ny lås. Et forsøg tæller allerede, mens adgangskoden kontrolleres, så mange forsøg på samme tid ikke kan slippe forbi grænsen. Låsningen ryddes også, når tjenesten genstartes (`scada-tool restart`).

**Kendte enheder**: når du har logget ind, husker browseren dig som en kendt enhed i 90 dage (en signeret cookie, `scada_dev`; den kan ikke læses af sider eller scripts, og den er knyttet til dit brugernavn). Er dit brugernavn låst, fordi nogen andre har gættet forkert mange gange fra andre adresser, kan du stadig logge ind fra en kendt enhed. Fejlede forsøg fra en kendt enhed tæller ikke med i den fælles lås for brugernavnet, men låsen pr. adresse og pr. brugernavn og adresse gælder stadig for alle. Skifter eller nulstilles adgangskoden, eller ændres rolle eller deaktivering for brugeren, holder alle kendte enheder op med at virke, og brugeren skal logge ind igen på hver enhed. En ny browser eller en ryddet cookie er en ukendt enhed.

## Backup

![Backup: hent og gendan opsætningen, trend-historik og backup på serveren](../../public/manual/backup.png)

**Backup** (admin) beskytter din opsætning.

- **Hent backup** henter en fil med PLC-forbindelser, tags, alle tegninger (med alle versioner), bindinger, symbolopsætninger og ugeprogrammer. Den indeholder **ikke** PLC-adgangskoder, brugere eller koder til nøglelås — brugerne ligger i **katastrofekopien** (se nedenfor).
- **Gendan backup**: vælg en backupfil (`.json` eller den komprimerede `.json.gz`; formatet kendes på filens indhold, ikke på navnet). Systemet viser først, hvad den indeholder (hvem, hvornår, antal tags/tegninger …). Gendannelse **erstatter** den nuværende opsætning efter en bekræftelse; brugere bevares. Der gemmes automatisk en backup af den nuværende tilstand først. PLC'er uden adgangskode skal have den sat igen under **PLC'er**. Har backuppen en **anden adresse** til en PLC (samme nøgle) end den nuværende, **slettes den gemte adgangskode** til den PLC — den hørte til den gamle adresse. Resultatet viser, hvor mange der blev slettet.
- **Automatisk backup — tidsplan**: vælg *med fast interval* (hver N. time), *dagligt* kl. TT:MM, *bestemte ugedage* eller *slået fra*. Hver kørsel gemmer konfigurationen, et øjebliksbillede af trend-historikken og en **katastrofekopi** af databasen på serveren (de seneste 7, 2 og 7 gemmes) og sender dem til de destinationer, der skal have dem. **Kør backup nu** starter en kørsel med det samme. Er serveren slukket, når en kørsel skulle have været, tages den 5 minutter efter opstart. Der tages også en backup **før en gendannelse** og **før en opdatering**.
- **Komprimerede backups og plads (fra v6.32.0):** backups, der gemmes på serveren, er `scada-<slags>-<tid>.json.gz` (gzip; typisk kun 10-15 % af den gamle størrelse), og de gamle `.json`-filer vises, hentes, gendannes og ryddes op på samme måde. Knappen **Hent backup** giver stadig en almindelig `.json`-fil; filer på serveren hentes, som de ligger. Siden **Gendan backup** pakker en `.json.gz` ud i browseren (loft 256 MB udpakket). Gendannelse accepterer op til 64 MB upload og 256 MB udpakket (en fil, der udpakkes til mere, afvises). **Version v6.31.0 og ældre kan ikke læse `.json.gz`** — skal en backup bruges efter en nedgradering, så pak den ud først (`gunzip`). Før en backup eller et historik-øjebliksbillede tjekkes den ledige plads: der skal være pladsen til filen (mindst 50 MB; historikken: databasens størrelse × 1,2) **plus 200 MB**. Mangler der plads, springes delen over med en tekst om, hvor mange MB der mangler; **Status** viser en rød fejl (*Backup sprunget over*; kun for den automatiske backup og backuppen før en opdatering — den forsvinder, når der er plads igen, og senest efter 24 timer), og en opdatering afvises i stedet for at køre uden backup. Ved opstart ryddes halvfærdige filer (`*.tmp`, `*.tmp-db` ældre end 1 time og `trends.db.moved` ældre end 7 dage) — **Status** viser *Seneste oprydning*.
- **Destinationer** (ekstern/netværk): **SFTP** (anbefalet), **SCP**, **FTPS**, **FTP** (ukrypteret), **HTTPS** (PUT til fx WebDAV/Nextcloud), **SMB** (Windows-share/NAS) og **NFS** (NAS/Linux; monteres af Pi'en selv under `/mnt/hv-backup`, kræver pakken `nfs-common`). For hver vælges hvad der sendes (konfiguration, historik og/eller katastrofekopi), en mappe og *behold de seneste N* (kun SCADA's egne backupfiler ryddes op; HTTPS kan ikke rydde op).
  - **Skifter du modpart** (metode, vært eller port; adressen for HTTPS; share for SMB; eksport for NFS) — eller slår du *Kontrollér serverens certifikat* fra — uden at skrive en ny adgangskode, **slettes den gemte adgangskode** — den må ikke sendes til en anden server. Siden skriver det; indtast den igen under *Rediger*. SSH-nøglen er SCADA'ens egen og bevares, men husk at lægge den offentlige nøgle på den nye server.
  - Adgangskoder og tokens er **skriv-kun**. Til SFTP/SCP kan der i stedet laves en **SSH-nøgle**: kun den offentlige del vises, og den lægges i `~/.ssh/authorized_keys` på serveren.
  - **Test forbindelse** skriver og sletter en lille testfil. Ved SFTP/SCP vises serverens **værtsnøgle** første gang; sammenlign den med serveren og tryk *Godkend*. Ændrer nøglen sig senere, afvises forbindelsen (beskyttelse mod at nogen udgiver sig for serveren).
  - Filerne skrives som `….part` og omdøbes til sidst, så der aldrig ligger en halv backup. Mislykkes en afsendelse, prøves igen to gange. Fejler en destination **to kørsler i træk**, vises det på **Status** og som **systemalarm** (SYS); målinger findes i `/metrics` (`scada_backup_*`).
- **Katastrofekopi** (`scada-db-<tid>.db.gz`): den eneste backup, der kan få en **ny maskine** til at overtage helt. Den er en konsistent kopi af hele databasen — **brugere** (med adgangskodernes hash, ikke selve adgangskoderne), tegninger, tags, bindinger, **auditlog og alarmhistorik** — uden sessioner (ingen er logget ind i kopien) og uden `secrets.json`, så PLC-adgangskoder, tokens og destinationernes adgangskoder **aldrig** er med. Kopien tages ved hver planlagt backup og ligger i listen *Backups på serveren* (type *katastrofekopi*; knappen *Hent*). Den indeholder også **nøglelåsenes PIN-hash** (en PIN er kort og kan knækkes hurtigt offline af den, der får filen) og **API-nøglernes hash** (integrationsnøgler virker uændret på den nye maskine). Fordi den indeholder brugernes adgangskode-hash, PIN- og API-nøgle-hash og hele auditloggen, er **Katastrofekopi** i en destination **slået fra som standard** (også for destinationer, der fandtes før) — slå den til på en destination, du stoler på. **Status** advarer (*Der sendes ingen katastrofekopi …*), hvis ingen aktiveret destination får den, eller hvis den ikke er sendt i mere end to gange tidsplanens interval; `/metrics` har `scada_last_dr_copy_age_seconds`, `scada_last_dr_copy_bytes` og `scada_dr_backup_targets`.
  - **`secrets.json` (PLC-adgangskoder, tokens og destinationernes adgangskoder):** hver gemning skrives holdbart, og den forrige gode version ligger som `secrets.json.bak` (kun læsbar for tjenesten; ikke med i nogen backup). Er filen ødelagt ved opstart, gemmes den som `secrets.json.corrupt-<tid>` (aldrig slettet eller overskrevet), og SCADA bruger `.bak` — **Status** viser da *secrets.json var ødelagt og er gendannet fra .bak* (gul). Er `.bak` heller ikke brugbar, starter SCADA uden hemmeligheder, og **Status** viser en rød fejl: PLC-adgangskoder, notifikations- og backup-adgangskoder skal sættes igen (læg evt. din egen kopi af filen tilbage, eller kig i den sikrede `.corrupt-`-fil).
  - **Gendan en katastrofekopi** sker på maskinen (ikke på siden *Gendan backup*): læg filen på maskinen og kør `sudo scada-tool backup restore scada-db-….db.gz`. Værktøjet pakker kopien ud, tjekker den (`integrity_check`; skemaet må ikke være nyere end maskinens version — en ældre migreres ved start), spørger, stopper tjenesten, gemmer den nuværende database som `scada-before-restore-….db` og skifter. Læg derefter din egen kopi af `secrets.json` tilbage (eller sæt adgangskoderne igen under **PLC'er** og **Backup**). Indstillinger i `data/settings.json` (backup-tidsplan, destinationer, netværk m.m.) er heller ikke med — de skal sættes op igen (eller lægges tilbage fra din egen kopi). Den nye installations engangsadgangskode (`initial-admin-password.txt`) slettes af gendannelsen. Hele forløbet på en ny maskine er beskrevet i `docs/KATASTROFEOEVELSE.md` og køres automatisk i CI.
- **Trend-historik**: **hent historik** giver et øjebliksbillede af alle gemte kurver, og **flet historik** indlæser en historikfil og sætter den ind (eksisterende værdier bevares).

## Opdatering

![Opdatering: installeret version og upload af en ny pakke](../../public/manual/opdatering.png)

**Opdatering** (admin) installerer en ny version af SCADA'en direkte fra websiden — uden SSH.

1. Byg en **opdateringspakke** på udviklingsmaskinen med `sh deploy/make-package.sh` (signeret, når `SCADA_SIGNING_KEY` peger på udgiverens private nøgle) — eller hent den fra GitHub.
2. **Upload** pakken sammen med dens signaturfil (`….tar.sig`). Serveren kontrollerer den (udgiverens signatur, kun sikre filer, gyldigt versionsnummer, de nødvendige filer) og viser **version**, størrelse, **kontrolsum** og hvilken udgivernøgle der har signeret den.
3. Tryk **Installér og genstart** og bekræft. Der tages en **backup** og en kopi af databasen, den nye version bygges færdig ved siden af den kørende (program og Python-biblioteker), og først derefter skiftes der over, og serveren **genstarter**. Siden følger forløbet gennem genstarten.
4. Svarer den nye version ikke inden for 4 minutter, **rulles der automatisk tilbage** til den forrige — med dens egne Python-biblioteker — og du får besked. Har den nye version nået at ændre databasens opbygning (skemaet), lægges kopien fra før opdateringen tilbage; ellers beholdes databasen, så alarmer og audit fra minutterne efter opdateringen ikke går tabt.

**Strømsvigt under en opdatering:** serveren starter altid på en hel version. Går strømmen (eller genstartes maskinen) midt i en opdatering, skifter serveren ved næste opstart selv tilbage til den forrige version, før SCADA'en starter, og siden viser *Opdateringen blev afbrudt (strømsvigt eller genstart) - forrige version er gendannet*. Prøv derefter opdateringen igen.

**Krav:** fra v6.30.0 kræver SCADA'en Debian 13 (trixie) eller Raspberry Pi OS trixie, 64-bit, med Python 3.13. På en ældre maskine (Debian 12) afvises opdateringen, uden at noget ændres — serveren kører videre på sin version, til styresystemet er opgraderet. Der skal være mindst 1 GB ledigt på disken. Bibliotekerne følger med i pakken, så en opdatering kræver ikke internet.

| Pakken er … | Så … |
| --- | --- |
| **Nyere** | kan installeres |
| **Samme version** | kan geninstalleres, hvis du sætter hak |
| **Ældre** | afvises — databasen kan være opgraderet |

**Kassér pakken** fjerner en klargjort pakke. Under en opdatering kan intet andet ændres. Loggen fra den seneste opdatering ligger nederst på siden. Kontrolsummen beskytter mod beskadigelse, og signaturen sikrer, at kun pakker fra udgiveren installeres (se nedenfor). Kun betroede personer bør være admin.

**Fra GitHub**: tryk **Søg efter opdatering på GitHub**. Er der en nyere version, viser siden den med udgivelsesnoter; **Hent og klargør** henter pakken og dens signatur, kontrollerer kontrolsum og signatur og klargør den, præcis som hvis du havde uploadet den. Serveren skal have adgang til internettet. Funktionen kan slås fra med `SCADA_UPDATE_REPO=` i `/etc/hypervisionplc-scada.env`.

### Signerede pakker og udgiverens nøgle

Fra v6.34.0 er hver opdateringspakke (og hver LLM-pakke) **signeret af udgiveren** — også mod en kompromitteret GitHub-konto eller en kompromitteret SCADA-tjeneste. Signaturen ligger i en lille fil ved siden af pakken (`scada-….tar.sig`). Ved upload vælges begge filer; fra GitHub hentes signaturen automatisk. Serveren kontrollerer signaturen med udgiverens **offentlige nøgle** i `/etc/hypervisionplc-scada/keys/` (ejet af root), før noget fra pakken køres. En usigneret eller ændret pakke afvises med *Pakken er ikke signeret af udgiveren* — intet ændres, og serveren kører videre. En pakke med lavere build end den kørende afvises også (gå tilbage med `scada-tool update rollback` i stedet). `scada-tool update status` viser de installerede nøgler.

Den **private nøgle** bruges kun til at signere og ligger hos udgiveren (aldrig på anlægget eller i git). Gem altid en **sikkerhedskopi** af den et sikkert sted uden for udviklingsmaskinen (fx en adgangskodemanager eller en krypteret USB-nøgle i et skab).

#### Hvis den private nøgle er mistet

Ingen kan signere nye pakker, så anlæggene kan ikke opdateres via siden. Ingen har fået adgang til noget — anlæggene kører videre som før.

1. **Lav en ny nøgle** på udviklingsmaskinen (Git Bash):
   `openssl genpkey -algorithm ed25519 -out ~/.config/hypervision/signing.key`
   og den offentlige del: `openssl pkey -in ~/.config/hypervision/signing.key -pubout -out deploy/keys/udgiver-2.pem`. Læg den nye private nøgle som GitHub-secret (`gh secret set SCADA_SIGNING_KEY < ~/.config/hypervision/signing.key`), commit `udgiver-2.pem`, og tag en sikkerhedskopi af den nye private nøgle. (Der er ingen gammel nøgle at signere en overgangspakke med — derfor trin 2.)
2. **Giv hvert anlæg den nye offentlige nøgle** — én af to måder (kræver SSH som root):
   - kopiér filen: `sudo install -o root -g root -m 0644 udgiver-2.pem /etc/hypervisionplc-scada/keys/`, og opdatér derefter som normalt med en pakke signeret med den nye nøgle; **eller**
   - tillad netop én pakke usigneret: læg pakken (med den nye nøgle i) på serveren og kør `sudo scada-tool update allow-unsigned scada-….tar` (tilladelsen er bundet til pakkens SHA256, gælder 1 time og én opdatering, og logges). Kør den lige før installationen: den næste opdatering, der når signaturkontrollen, bruger tilladelsen op — også en anden pakke. Installér den så under System › Opdatering (upload pakken, gerne med dens `.sig`) eller med `sudo scada-tool update apply scada-….tar` — den nye nøgle lægges i nøglemappen, og fremtidige pakker kontrolleres med den.
3. Den gamle offentlige nøgle må gerne blive liggende — den er ikke farlig, når den private del er væk.

#### Hvis den private nøgle er lækket (andre kan have en kopi)

Så kan andre signere pakker, som anlæggene stoler på. Handl straks:

1. Lav en **ny nøgle** som i trin 1 ovenfor, og erstat GitHub-secret'en.
2. **Fjern den gamle nøgle fra `deploy/keys/` i repoet** og commit, så den næste udgivelse (og nye installationer) ikke har den med.
3. På **hvert anlæg** (SSH som root): **tilbagekald den gamle nøgle** ved at omdøbe den — `sudo mv /etc/hypervisionplc-scada/keys/udgiver-1.pem /etc/hypervisionplc-scada/keys/udgiver-1.pem.revoked` — og læg den nye ind (`sudo install -o root -g root -m 0644 udgiver-2.pem /etc/hypervisionplc-scada/keys/`). Den tilbagekaldte nøgle bruges ikke mere, og en opdatering lægger den aldrig ind igen (heller ikke en ældre pakke, der stadig har den med). Kontrollér med `scada-tool update status`, at kun den nye står der.
4. Gennemgå **opdateringsloggen** (`scada-tool update status`, System › Opdatering) og **audit** for opdateringer, ingen kender til, siden nøglen kan være lækket. Er der en ukendt opdatering, så behandl anlægget som kompromitteret: geninstallér fra en kendt pakke og gendan konfigurationen fra en backup fra før.

En opdatering kan ikke selv fjerne en nøgle fra anlæggene — det er bevidst, så en falsk pakke ikke kan udskifte nøglerne. Derfor kræver en lækket nøgle et indgreb som root på hvert anlæg. Et planlagt nøgleskift (den gamle nøgle findes stadig) kræver derimod intet på anlæggene: se `docs/UDGIVELSESPROCES.md` › *Nøgleskift*.

> Første gang installeres serveren på en ny Raspberry Pi (Raspberry Pi OS Lite) eller i en Linux-VM (Debian, anbefalet 4 vCPU, 16 GB RAM og 30 GB disk) med én kommando, der henter den nyeste udgivelse fra GitHub:
> `curl -fsSL https://raw.githubusercontent.com/Jangreenlarsen/HypervisionPLC-SCADA/main/deploy/bootstrap.sh | sudo sh`
> Siden åbnes derefter på `https://<serverens-ip>` (godkend advarslen om det selvsignerede certifikat). Til sidst vises adressen og engangsadgangskoden til `admin`. Derefter kan alle nye versioner komme via siden — pakkerne (`scada-*.tar`) ligger under *Releases* på GitHub.

## Certifikater

![Certifikater: det aktuelle certifikat og valget mellem selvsigneret, CSR til en CA og import](../../public/manual/certifikater.png)

Siden **Certifikater** (admin) styrer det certifikat, nginx bruger til HTTPS. Et nyt certifikat kontrolleres, før det tages i brug: passer den private nøgle til certifikatet, er det gyldigt nu, og accepterer nginx det? Går noget galt, gendannes det forrige automatisk, så man ikke kan låse sig ude. Private nøgler og adgangskoder sendes kun til serveren; de vises aldrig igen og står aldrig i loggen.

- **Aktuelt certifikat:** type (selvsigneret, Let's Encrypt eller udstedt af en CA), navn, de adresser det gælder for, udsteder, gyldighed og SHA-256-fingeraftryk. Står den adresse, du bruger nu, ikke i certifikatet, vises en advarsel. **Hent certifikat (PEM)** giver det offentlige certifikat (fx til at lægge ind som betroet på pc'er). **Gendan forrige** skifter tilbage til certifikatet før det sidste skift, og **Tilbage til selvsigneret** til det selvsignerede fra installationen.
- **Selvsigneret:** navn (CN), adresser (værtsnavne og IP-adresser — den adresse, du bruger nu, er udfyldt), gyldighed (standard 825 dage) og nøgletype (EC P-256 anbefales; RSA 2048/4096 til ældre klienter). Laves og installeres med det samme. Browsere advarer, indtil certifikatet godkendes eller lægges ind som betroet.
- **CSR til en CA:** udfyld navn, adresser og evt. organisation, afdeling, by, region, land og e-mail, og tryk **Opret CSR**. Den private nøgle laves på serveren og forlader den aldrig. **Hent CSR** og send den til din CA (fx virksomhedens interne CA). Når certifikatet kommer tilbage, indsættes eller vælges det (PEM, gerne med mellemcertifikater), og **Installér** kontrollerer, at det passer til den ventende nøgle. **Annullér CSR** sletter den ventende nøgle.
- **Importér:** **PKCS#12** (.p12/.pfx med adgangskode) eller **PEM** (certifikat + kæde og privat nøgle; adgangskode kun hvis nøglen er krypteret). Kæden sorteres automatisk. Et udløbet eller endnu ikke gyldigt certifikat afvises; en kort restlevetid giver en advarsel. Højst 64 KB pr. fil.

- **Let's Encrypt:** gratis certifikat, som alle browsere stoler på, og som fornyes automatisk (certbot, ca. hver 60. dag; fornyelsen installeres med samme kontrol og gendannelse). Kræver et **offentligt DNS-navn** (fx `scada.laces.dk`, ikke en IP-adresse). Vælg metode:
  - **HTTP-01 (port 80):** navnet skal pege på anlæggets offentlige IP, og port 80 skal være åben/viderestillet til Pi'en udefra. nginx svarer selv på Let's Encrypts kontrol (`/.well-known/acme-challenge/`); alt andet på port 80 sendes videre til HTTPS.
  - **DNS-01 (deSEC):** virker uden åbne porte. Opret en konto hos deSEC, og læg en CNAME `_acme-challenge.<navn>` → `<navn i zonen>.<deSEC-zone>` hos din DNS-udbyder. Udfyld zone, navn og token og tryk **Gem deSEC-opsætning** — tokenet kan kun skrives, aldrig læses igen.

  Er certbot ikke installeret, vises **Installér certbot** først (kræver internet). Udfyld værtsnavn og e-mail (Let's Encrypt skriver hertil, hvis fornyelsen svigter), kør **Test (staging)** — hele forløbet mod Let's Encrypts testserver, intet ændres — og derefter **Udsted og installér**. Siden følger med, mens det kører, og **Vis log** viser certbots output. Lykkes det ikke, er det nuværende certifikat urørt. En fornyelse, der går i stå, ses på **Status**, når certifikatet nærmer sig udløb.

Alle skift står i auditloggen (uden nøgler og adgangskoder), og antallet af handlinger pr. resultat findes i `/metrics` (`scada_tls_operations_total`). Udløbsdatoen overvåges som før på **Status**. Installationen sker af en lille root-hjælper (`hypervisionplc-scada-tls.path`), som installeres af `install.sh` og ved opdatering.

## Konfiguration

![System › Konfiguration: lagring, trend-historik, netværk og genstart](../../public/manual/konfiguration.png)

**Konfiguration** (admin) viser, hvor data ligger, hvor meget plads de fylder, og hvor meget der skrives til disken.

- **Lagring**: datamappens placering, størrelsen på databaserne og mapperne, og ledig plads på disken.
- **Trend-historik og skrivning**: antal gemte værdier, hvor længe de opbevares, og hvor mange rækker og skrivninger der er sket siden tjenesten startede (med et overslag pr. døgn efter 10 minutters drift). Det er nyttigt, hvis datamappen ligger på et SD-kort. Under indstillingerne står også **nedsamplingen** af ældre historik: om den er à jour (ellers hvor meget der mangler), antal 10-minuts- og 1-times-rækker og ca. størrelse. Rå målinger slettes først, når de er rullet op; fejler opruldningen, vises det her og på *Status*, og de rå målinger bevares.
- **Netværk**: værtsnavn, netkort med link, MAC og IPv4-adresser, gateway og DNS.
- **Tid**: maskinens ur og tidsserver (chrony), tidszone og PLC'ernes ur — se *Tid* nedenfor.

Under trend-historikken kan du ændre tre **indstillinger**; de gemmes og gælder **straks**, uden genstart:

| Indstilling | Betydning | Grænser |
| --- | --- | --- |
| **Opbevaring af historik** | Hvor mange dage trend-værdier gemmes; ældre slettes hver time | 1–365 dage |
| **Skriveinterval** | Hvor ofte nye værdier skrives samlet til disken. Længere interval = færre skrivninger (skåner SD-kortet), men ved strømsvigt kan op til så mange sekunder gå tabt | 1–300 s |
| **Opbevaring af energi** | Hvor længe energi-tags gemmes (til måneds- og årsrapporter); må ikke være kortere end historikken | 30–3650 dage |
| **Opbevaring af 10-minuts-historik** | Hvor længe de nedsamplede 10-minuts-værdier (min, max, gennemsnit, antal) af ældre historik gemmes (standard 365 dage) | 7–3650 dage |
| **Opbevaring af 1-times-historik** | Hvor længe de nedsamplede 1-times-værdier gemmes (standard 1825 dage = 5 år); må ikke være kortere end 10-minuts-historikken | 30–7300 dage |

Forkerte værdier afvises med en besked. Ændringen skrives i auditloggen.

#### Flyt trend-databasen til en anden disk

For at skåne SD-kortet kan historikken ligge på en **USB-SSD**:

1. Monter disken (fx på `/mnt/ssd`) og opret en mappe til SCADA'en **én gang på maskinen**: `sudo install -d -o scada -g scada -m 0750 /mnt/ssd/scada`.
2. Skriv mappen i feltet **Flyt til mappe** og tryk **Flyt databasen**. Kun mapper under `/mnt` eller `/media` på en **anden disk** end den nuværende kan vælges.
3. Historikken kopieres og **kontrolleres** (samme antal værdier), og først derefter tages den nye database i brug — mens SCADA'en kører. Trends står stille et øjeblik. Fejler noget, er den gamle database uændret.
4. Den gamle fil bliver liggende som `trends.db.moved`, til du selv sletter den.

**Tilbage til datamappen** flytter den den anden vej. Mangler disken ved en genstart, starter SCADA'en alligevel — med en tom database i datamappen og en advarsel på siden; historikken på disken er urørt og kommer tilbage, når disken er monteret og du flytter databasen dertil igen.

### Betroede proxyer (klientens IP-adresse)

Login-låsning, audit-loggen og IP-begrænsede API-nøgler bruger klientens IP-adresse. Serveren læser kun adressen fra headerne `X-Real-IP` og `X-Forwarded-For`, når forbindelsen kommer fra en **betroet proxy**. Ellers kunne alle skrive en falsk adresse. Nginx på selve maskinen (loopback) er altid betroet.

Står der endnu en reverse proxy foran maskinen, fx i en DMZ, skal dens adresse skrives i feltet **Betroede proxyer** (IP-adresser eller net adskilt med komma, fx `10.1.130.1`). Ellers står proxyens adresse i loggen i stedet for klientens. Siden viser, hvad serveren ser for din egen forespørgsel, og advarer, hvis der ser ud til at være en ekstra proxy, der ikke er betroet (headeren `X-Forwarded-For` har mindst to led, og den sidste adresse er en privat adresse, der ikke er betroet). Tomt felt betyder standarden (miljøvariablen `SCADA_TRUSTED_PROXIES`, ellers kun loopback). Ændringen gælder straks og skrives i auditloggen. Skriv kun proxyer, du selv kontrollerer, og ikke brede net (IPv4 mindst /8, IPv6 mindst /32). Den ekstra proxy skal enten **overskrive** `X-Forwarded-For` med klientens adresse (nginx: `proxy_set_header X-Forwarded-For $remote_addr;`) eller **tilføje** til den (`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`). Den må aldrig sende klientens egen header uændret videre, for så kan adressen forfalskes. `X-Real-IP` bruges kun fra nginx på selve maskinen; fra en ekstra proxy læses kun `X-Forwarded-For`.

### Netværksopsætning

![Netværk: netkort, fast IP eller DHCP, gateway, DNS og værtsnavn](../../public/manual/netvaerk.png)

Nederst på siden kan du sætte maskinens netværk. Formularen starter med den tilstand, maskinen kører med nu. Vælg **netkort** og **tilstand**:

| Tilstand | Betydning |
| --- | --- |
| **DHCP** | Adressen kommer fra routeren (kan ændre sig) |
| **Fast IP** | Du angiver **IP-adresse**, **subnet** (præfiks, fx 24 = 255.255.255.0), evt. **gateway**, **DNS** og **værtsnavn** |
| **DHCP + fast IP som sekundær** | Maskinen får en adresse fra routeren **og** altid den faste adresse ved siden af — så kan siden altid nås på den faste adresse |
| **DHCP, fast IP først efter N fejl** | DHCP forsøges hele tiden. Svarer routeren ikke i **N kontroller** (à 30 sekunder, standard 5), tager maskinen den faste **reserve-IP** i brug, og slipper den igen, så snart DHCP svarer. Reserve-IP'en er midlertidig: efter en genstart starter maskinen forfra med ren DHCP |

I tilstandene med DHCP viser siden **DHCP-vagtens** status (*DHCP svarer*, *ingen DHCP-svar — 2 af 5 kontroller*, *kører på reserve-IP*). Er kablet ude, tælles det ikke som en DHCP-fejl.

Alle felter kontrolleres (gyldig adresse, gateway i samme subnet, højst 3 DNS-servere …), og en forkert værdi afvises med en besked, før noget ændres.

**Sådan undgår du at låse dig ude:** Tryk **Anvend**, og bekræft i dialogen. Opsætningen sættes i kraft med det samme, og du har derefter **90 sekunder** til at åbne siden på den **nye adresse** og trykke **Bekræft**. Gør du ikke det — eller trykker du **Fortryd nu** — gendannes den gamle opsætning automatisk. Hele forløbet står i auditloggen.

**Kontrol før du bekræfter:** Når den nye opsætning er sat i kraft, tester maskinen selv det nye netværk, før du skal trykke **Bekræft**, og viser resultatet i boksen: ligger **gatewayen** i subnettet, svarer den på **ARP** (så den faktisk findes på nettet), og kan **PLC'erne** nås (kun en forbindelse, der ikke sender data). Er alt grønt, bekræfter du som før. Fandt kontrollen et problem, står det med rødt, og knappen hedder **Bekræft alligevel** — den kræver, at du først sætter flueben i *Jeg har forstået det*. Er PLC'en blot slukket, kan du bekræfte alligevel; ellers er **Fortryd nu** (eller at lade fristen gå) det sikre valg. En bekræftelse trods et problem skrives i auditloggen med problemerne.

> **Understøttede netværkssystemer:** *NetworkManager* (Raspberry Pi OS) og *ifupdown* (`/etc/network/interfaces` — Debian/Ubuntu-servere og VM'er, fx på en ESXi-server). Installationen (`sh deploy/install.sh`, som en OTA-opdatering også kører) finder selv ud af hvilket, og siden viser det. Mangler begge, eller er installationen ikke kørt, viser siden en besked, der siger **hvad** der mangler, i stedet for formularen.
>
> **ifupdown:** ændringen prøves uden at røre `/etc/network/interfaces`, og filen skrives først, når du har bekræftet (der laves en sikkerhedskopi `interfaces.hypervision-bak-…`; de 3 nyeste beholdes). Kun netkortets egen `iface`-blok i hovedfilen ændres — står den i `interfaces.d`, afvises ændringen. **DHCP** kræver DHCP-klienten **dhcpcd** (`apt install dhcpcd-base`): den prøver uden ende og giver adresserne en levetid, som DHCP-vagten bruger. Mangler den, er kun *Fast IP* valgbar. Med DHCP kommer DNS altid fra DHCP-serveren, og feltet er skjult — vælg *Fast IP* for selv at angive DNS. **Ændrer du kun DNS eller værtsnavn** på en maskine med fast IP, gemmes det med det samme: netkortet afbrydes ikke, og der er intet at bekræfte. Gendannes den gamle opsætning, gendannes DNS også. DNS skrives i `/etc/resolv.conf`, hvis den er en almindelig fil (er den et symlink, styrer systemet den selv, og den røres ikke).

Flytning af hele datamappen (databasen med tags, tegninger og brugere) understøttes ikke; det er trend-databasen, der fylder og skriver mest.

### Tid: tidsserver, tidszone og PLC'ernes ur

![Tid: maskinens ur og tidsserver, opsætning, tidszone og PLC'ernes ur med knappen Brug SCADA som tidsserver](../../public/manual/tid.png)

Alarmer, trends, audit og ugeprogrammer bygger på maskinens ur, og PLC'erne skal have samme tid som SCADA — ellers passer tidspunkterne i PLC'ens alarmer og syslog ikke til dem i SCADA. Sektionen **Tid** (System › Konfiguration, kun admin) samler det hele. Maskinens tidstjeneste er **chrony** (en systempakke, som `install.sh` og en opdatering installerer; den erstatter *systemd-timesyncd*, så der kun kører én tidsdæmon).

**Maskinens ur** viser, om uret er synkroniseret, hvilken **kilde** det følger (og stratum), **afvigelsen** fra kilden i millisekunder, om SCADA **tilbyder tid** (med antal klienter og forespørgsler), og opstrøms kilderne i en tabel. Siden viser også, om uret *har været* synkroniseret, siden tjenesten startede. Mangler chrony, eller kører den ikke, står det med en forklaring og kommandoen til at rette det. Status-siden har de samme tal (kortene *Ur (NTP)*, *Tidsserver (chrony)* og *PLC'ernes ur*).

**Opsætning** (gem og anvend):

| Felt | Betydning |
| --- | --- |
| **Opstrøms tidsservere** | Værtsnavne eller IPv4-adresser, højst 8. De angivne servere **foretrækkes** (`prefer`); Debians pool er reserve. Tom = distributionens standard. Et anlæg uden internet skriver sin interne tidsserver her |
| **Brug kun disse servere** | Kræver mindst én server. Pool-, server- og `sourcedir`-linjerne i `/etc/chrony/chrony.conf` kommenteres ud (`#hv-disabled#`, med sikkerhedskopi) og gendannes, når fluebenet fjernes. **Risiko:** kan ingen af de angivne servere nås, står maskinen uden tidskilde. Servere overført fra *systemd-timesyncd* (se nedenfor) og DHCP-leverede kilder slås også fra. Efter genstarten venter hjælperen op til 25 s på en kilde; nås ingen af de angivne servere, sættes den forrige opsætning tilbage, og ændringen meldes mislykket. Siden viser de kilder, chrony faktisk bruger, og advarer, hvis chrony.conf er sat tilbage (fx af en pakkeopgradering) |
| **Tilbyd tid til anlægsnettet** | SCADA svarer på NTP (UDP 123) til de net, du angiver (CIDR, højst 8; knapperne foreslår PLC'ernes net). Uden et net svarer SCADA ikke andre. Net større end /8 og loopback afvises |
| **Brug SCADA's eget ur som nødkilde** | Kun for isolerede anlæg: uden en rigtig tidskilde bruger chrony maskinens eget ur (stratum 10), så PLC'erne har en tidskilde. **Risiko:** uret kan drive, og er det forkert fra start (en maskine uden batteri-ur), spredes den forkerte tid. Uden nødkilde tilbyder SCADA kun tid, når den selv er synkroniseret |. Mangler maskinen et hardware-ur (RTC) — og altid på en Raspberry Pi, hvor rtc0 også findes uden batteri — kræver siden en kvittering med en konkret advarsel (maskinen kan starte efter strømsvigt med et forkert ur) |
| **Tidszone** | Maskinens tidszone (`timedatectl`) |

Ændringen går via en lille root-hjælper (`hypervisionplc-scada-time.path`), som validerer alt igen (værtsnavne, net, tidszone — der skrives aldrig fri tekst i chrony's opsætning), skriver SCADA's egen drop-in `/etc/chrony/conf.d/hypervisionplc-scada.conf` og genstarter chrony. Før genstarten kontrolleres med `chronyd -p`, at drop-in'ens linjer står i den **samlede** opsætning (ellers afvises ændringen). Fejler kontrollen eller genstarten, gendannes både drop-in og `chrony.conf`, og siden viser fejlen. Tidszonen sættes uafhængigt af chrony-trinnet. Tilbyder SCADA tid, tilføjes `ratelimit`; en advarsel vises, hvis et net ikke er privat. En aktiv firewall skal du selv åbne for UDP 123 fra PLC'ernes net; siden advarer, når den ser en.

**Filer på maskinen:** hjælperen ændrer `/etc/chrony/chrony.conf` (en `confdir`-linje, og ved *Brug kun disse servere* kommenterede linjer) — for dpkg er den derfor en *ændret conffile*, så en senere pakkeopdatering af chrony kan spørge, om du vil beholde din version (vælg *behold*). Sikkerhedskopi: `/var/lib/hypervisionplc-scada-net/chrony.conf.bak`. Ved skiftet fra *systemd-timesyncd* overfører `install.sh` en egen `NTP=`/`FallbackNTP=` til `/etc/chrony/sources.d/hypervisionplc-timesyncd.sources` og melder det, så en intern tidsserver ikke tabes. Har du bevidst slået NTP fra (`timedatectl set-ntp false`), installeres chrony ikke. **Tilbagerulning** til en version uden denne funktion efterlader drop-in'en, `sources.d`-filen og chrony (de er uskadelige) og, hvis *Brug kun disse servere* var slået til, de udkommenterede pool-linjer — gendan dem med `sudo sed -i 's/^#hv-disabled# //' /etc/chrony/chrony.conf && sudo systemctl restart chrony` (eller slå fluebenet fra, før du ruller tilbage).

**Tidszone — én sandhed:** SCADA bruger tidszonen fra miljøvariablen `SCADA_TZ`, ellers den **anvendte** (den, hjælperen har meldt sat på maskinen), ellers *Europe/Copenhagen*. Den ønskede tidszone (det du har gemt) og den anvendte holdes adskilt, så en afvist ændring ikke ændrer SCADA. Siden viser SCADA's, maskinens, den anvendte og den ønskede tidszone og advarer, hvis de er forskellige. En ændret tidszone gælder først for SCADA (ugeprogrammer, rapporter, eksport) efter en **genstart af tjenesten** — siden har en knap til det.

**PLC'ernes ur:** hvert 5. minut læser SCADA PLC'ens `/api/ntp` og viser pr. PLC, om NTP er slået til, om uret er synkroniseret, server og tidszone, og **afvigelsen** (PLC'ens ur minus SCADA's; svartiden er trukket fra). PLC'ens ur har kun sekund-opløsning, så tallet er ca. ±1 s. Knappen **Brug SCADA som tidsserver** (kun admin, med bekræftelse) skriver til PLC'en: NTP til, server = SCADA's adresse på PLC'ens net, SCADA's tidszone (som POSIX-streng, fx `CET-1CEST,M3.5.0,M10.5.0/3`) og et interval på 60 minutter. Dialogen viser den nuværende opsætning, og efter skrivningen står den gamle med en knap **Sæt tilbage**. Knappen er grå med en forklaring, medmindre tidsopsætningen er **anvendt** af hjælperen, chrony kører og har en allow-regel, PLC'ens adresse ligger i et tilladt net, og SCADA's eget ur er til at stole på. Målinger med over 1 s svartid kasseres (og tæller ikke i alarmer). **Gem også varigt på PLC'en** kører PLC'ens *save*, som gemmer hele dens konfiguration (også andre ændringer, der kun ligger i dens hukommelse) — uden den går opsætningen tabt, når PLC'en genstartes. Er opsætningen allerede sat, gemmer den alligevel varigt, hvis fluebenet er sat. Der er også en knap til alle PLC'er på én gang. Hver skrivning står i auditloggen med gammel og ny opsætning.

**Adresse til PLC'erne:** SCADA udleder selv sin adresse på PLC'ens net (den adresse, kernen bruger på vejen til PLC'en) og skriver den som PLC'ens NTP-server. Står SCADA bag **NAT** eller en proxy, ser PLC'erne en anden adresse end SCADA selv (fx SCADA `10.1.130.50`, men PLC'erne ser `192.168.140.50`), og den udledte adresse duer ikke. Skriv da den rigtige adresse i feltet **Adresse til PLC'erne** (valgfri; IPv4-adresse eller værtsnavn på højst 47 tegn; loopback, link-local og multicast afvises) og tryk **Gem** — kun admin. **Brug SCADA som tidsserver** (også *på alle*) bruger så den angivne adresse i stedet for den udledte, og dialogen skriver *angivet adresse* ved siden af serveren. Under feltet står, hvilken adresse der bruges og hvorfra: *angivet* (én fælles adresse til alle PLC'er) eller *udledt* (pr. PLC). Tomt felt = udled som før. Gemningen skriver intet til PLC'erne; den virker først, næste gang en PLC sættes til at bruge SCADA. Ændringen står i auditloggen med gammel og ny adresse. Husk at åbne UDP 123 i firewallen/NAT'en fra PLC'erne til SCADA, og at *Net, der må hente tid* skal rumme PLC'ernes egne adresser, som SCADA ser dem.

**Alarmer:** *PLC-ur ikke synkroniseret* (mindst 10 minutter og to målinger i træk — en PLC, der lige er genstartet, giver ingen alarm) og *PLC-ur afviger mere end N s* (standard 5 s, 2–3600; ses i to målinger i træk, og ophører først under halvdelen af grænsen). Kun PLC'er med NTP slået til vurderes, og afvigelsen vurderes ikke, mens SCADA's eget ur ikke er til at stole på. Tallene er også i `/metrics` (`scada_plc_time_offset_seconds`, `scada_plc_time_synced`, `scada_time_chrony_offset_seconds`).

### Genstart

Nederst på **System › Konfiguration** er sektionen **Genstart** (kun admin):

- **Genstart SCADA-tjenesten**: kun programmet genstartes (fx efter en ændring i opsætningen). Siden er væk i et øjeblik; maskinen og PLC'erne røres ikke.
- **Genstart maskinen**: hele maskinen starter forfra — fx efter et skift til **fast IP-adresse** eller et systemopdatering. Siden er utilgængelig i ca. 1–2 minutter. Har du ændret IP-adressen, skal du åbne den **nye** adresse bagefter.

Du bliver bedt om at bekræfte. Bagefter venter siden på serveren og genindlæser sig selv, når den svarer igen. Tags, tegninger og brugere ligger i databasen og bevares. Bestillingen står i auditloggen.

**Automatisk genstart ved hæng eller fejl:** systemd overvåger tjenesten. Hænger serveren i mere end 30 sekunder (event-loopet svarer ikke), eller dør den, genstarter systemd den af sig selv (med en voksende pause op til 60 sekunder, og uden at give op). Bruger tjenesten over 3 GB hukommelse, stoppes og genstartes kun SCADA-tjenesten, ikke maskinen. Opdateringer godkendes først, når serverens database, trend-database og baggrundsopgaver er sunde (`/api/health?deep=1`; ved fejl svarer den 503 med fejlkoder).

Genstart fra web kræver, at maskinen er opdateret med en version, der har den (installationen sætter en lille hjælper op, ligesom for netværk). Står der *ikke installeret*, så opdatér under **System › Opdatering** — eller genstart fra kommandolinjen med `sudo systemctl restart hypervisionplc-scada` / `sudo reboot`.

### Fuld disk: `scada-maint`

Er disken ved at blive fuld, kan du rydde op **på maskinen** — også selv om websiden ikke kan åbnes. Kør som root (`su -c '…'` eller `sudo`):

| Kommando | Hvad den gør |
| --- | --- |
| `scada-maint status` | Viser ledig plads og hvad der fylder (databaser, backups, logfiler, systemjournal) |
| `scada-maint logs` | Tømmer SCADA'ens logfiler og begrænser systemjournalen (`--journal-size 100M`) |
| `scada-maint backups --keep 2 [--moved]` | Sletter gamle backups (beholder de 2 nyeste af hver slags) og evt. `trends.db.moved` |
| `scada-maint trends --keep-days 14 [--shrink]` | Sletter trend-værdier ældre end 14 dage (energi-tags beholdes længere). `--shrink` gør filen mindre (kræver plads) |
| `scada-maint history --audit-days 90 --alarm-days 90` | Trimmer auditloggen og alarmhistorikken |
| `scada-maint trends-reset [--archive MAPPE]` | Nødløsning: sletter **hele** trend-historikken (evt. først en komprimeret kopi) |
| `scada-maint emergency` | Går trin for trin gennem ovenstående, fra det mindst til det mest indgribende, og **stopper, så snart der er plads nok** |

**Alle kommandoer er tørkørsel** (viser hvad der ville ske og hvor meget plads det giver), indtil du tilføjer **`--yes`**. Tags, brugere, tegninger, bindinger og opsætning slettes **aldrig** — kun logfiler, gamle backups og historik. Hvert skridt skrives i systemloggen.

> Er disken *helt* fuld, kan databasen ikke skrive selv en sletning. Start da med `scada-maint logs --yes` og `scada-maint backups --keep 1 --yes` (de frigør plads uden at skrive i databasen), eller gå direkte til `trends-reset`.

## Server-værktøjskassen: scada-tool

Til vedligeholdelse **på selve serveren** (SSH) findes kommandoen **`scada-tool`**. Den virker også, når web-siden ikke gør, og kræver root: log ind som root med `su -` (så findes kommandoen i stien), eller brug den fulde sti `su -c '/usr/local/sbin/scada-tool status'`. Alt der ændrer noget, spørger først (eller kræv `--yes`) og skrives i systemloggen (`logger -t scada-tool`).

| Kommando | Gør |
| --- | --- |
| `scada-tool status` | Overblik: version, om tjenesten kører, `/api/health`, seneste opdatering, versionerne på disken (aktuel, forrige, godkendt), disk, hukommelse og de seneste fejl |
| `scada-tool check` | **Diagnose af en server, der ikke starter:** er miljøfilen gyldig (tastefejl i navne og værdier), virker Python-miljøet, kan appen importeres med serverens Python, er databaserne i orden og ikke fra en nyere version, ejer tjenestens bruger data-mappen, svarer porten — og de sidste fejllinjer fra loggen |
| `scada-tool repair-venv [--wheels MAPPE] [--force]` | **Genskab Python-miljøet** efter en OS-opgradering, hvor `venv/bin/python` peger på en fortolker, der er væk (kræver Python 3.13). Uden `--wheels` hentes de låste biblioteker fra PyPI (kontrolleret mod SHA256); offline bruges `wheels/` fra en udpakket OTA-pakke. Det nye miljø bygges ved siden af og byttes først ind, når det er afprøvet (det gamle står uændret ved en fejl); virker det nuværende miljø, kræves `--force`, og kommandoen afvises, mens en opdatering kører. En ny OTA-opdatering bygger også et nyt miljø |
| `scada-tool logs [-n 100] [-f] [--fejl] [--tjeneste update\|nginx\|llm]` | Systemloggen (seneste linjer, følg løbende, kun fejl) |
| `scada-tool start` / `stop` / `restart` | Styrer tjenesten og venter på, at den svarer (ellers vises loggen) |
| `scada-tool update status` | Opdateringsstatus og `update.log`, de installerede **udgivernøgler** (navn og kort fingeraftryk) og en evt. tilladelse til en usigneret opdatering |
| `scada-tool update reset` | **Rydder en hængende opdatering** (status står som "applying", fx fordi maskinen blev genstartet midt i en opdatering) |
| `scada-tool update apply FIL.tar [--sig FIL.sig]` | Installerer en OTA-pakke fra en fil på serveren — med samme kontrol, backup og automatiske tilbagerulning som System › Opdatering. Signaturen `FIL.tar.sig` skal ligge ved siden af pakken (eller angives med `--sig`) |
| `sudo scada-tool update allow-unsigned FIL.tar` (eller `--sha256 HEX`, `--off`) | **Nødudgang:** tillader **netop denne pakke** usigneret (eller forkert signeret) inden for 1 time — fx en lokal testbygning eller en pakke signeret med en ny nøgle. Tilladelsen er bundet til pakkens SHA256, kræver root, bruges (og slettes) af den næste opdatering og logges. `--off` fjerner den igen. Gælder ikke LLM-pakker |
| `scada-tool update rollback` | Går tilbage til den forrige version (program og Python-biblioteker). Har den nuværende version ændret databasens skema, lægges kopien fra før opdateringen tilbage (den nuværende gemmes først i backups). Kørt igen skifter den frem igen |
| `scada-tool backup list` / `create` / `restore FIL.db` eller `FIL.db.gz` | Backup af databasen (SQLite-kopi); `restore` stopper tjenesten og gemmer den nuværende database først; `.db.gz` er katastrofekopien (`scada-db-….db.gz`) |
| `scada-tool user list` / `user reset NAVN` | Nulstiller en brugers adgangskode (spørger i terminalen, vises aldrig) — hvis du er låst ude. Brugeren skal vælge en ny ved næste login (`--keep` springer det over) |
| `scada-tool config` | Porte, stier og miljøfilen (hemmeligheder vises kun som "(sat)") |
| `scada-tool maint …` | Diskoprydning (se *Fuld disk* ovenfor) |

**Hvis en opdatering fejler:** `scada-tool status` viser, hvor langt den nåede; `scada-tool check` siger, hvorfor serveren ikke starter; `scada-tool logs --fejl` viser fejlen. Står opdateringen fast som "i gang", ryd den med `scada-tool update reset`, og prøv igen med `scada-tool update apply`. Siden v5.6.0 regner serveren selv en opdatering som hængende efter 2 minutter, hvis opdateringstjenesten ikke kører. **Ugyldig miljøfil:** en tastefejl i `/etc/hypervisionplc-scada.env` ignoreres af systemd uden besked. Derfor kontrollerer serveren alle `SCADA_*`-variabler ved start: en ukendt (fx `SCADA_PROT`) giver en advarsel på **System › Status** med et forslag, og en ugyldig værdi (fx `SCADA_PORT=80a`) stopper tjenesten med en klar besked i loggen (`scada-tool logs --fejl`) i stedet for en genstartsløkke — ret filen og kør `sudo systemctl restart hypervisionplc-scada`. Samme stop gælder, hvis databasen er fra en **nyere** version end programmet (nedgraderingsværn): intet ændres, og `scada-tool update rollback` gendanner også databasen. Siden v6.30.0 ligger hver version i sin egen mappe under `/opt/hypervisionplc-scada-releases/` (to beholdes), og `/opt/hypervisionplc-scada` peger på den aktuelle.

**Beskadiget database:** ved hver opstart tjekker serveren databasen (`quick_check`). Finder den en skade, vises en rød fejl på **Status** (og en systemalarm), og serveren kører videre — gendan da en backup under **Backup** eller med `scada-tool backup restore`.

## Hjælper (LLM)

![System › Hjælper (LLM): hardwareprofil, tjenestens status og valg af model (Hurtig, Standard, Stor)](../../public/manual/system-hjaelper.png)

**Hjælper (LLM)** (kun admin) er en lokal sprogmodel, der kører på selve SCADA-serveren, kun på CPU og uden internet. Den skal hjælpe med at forklare og opsætte anlægget. Siden her styrer hardware, installation, til/fra og afprøvning. Selve hjælperen bruges fra knappen **Hjælper** i topbjælken (se *Drift › Hjælperen*). Hjælperen skriver aldrig til en PLC.

- **Hardware:** siden viser maskinen (kerner, RAM, AVX2) og foreslår en **hardwareprofil**. Profilen afgør, om hjælperen må slås til, hvor mange tråde den får (kerner minus én), og loftet for dens hukommelse. *Raspberry Pi 4* og *Lille VM/PC* (under 8 GB RAM) har ingen hjælper. En **VM med 16 GB RAM** får profilen *vm-16*; her kan kun *Hurtig* og *Standard* vælges (*Stor* og *Test (9B)* overstiger hukommelsesloftet på 9000 MB og kræver profilen *vm-32*); en Raspberry Pi 5 er ikke et krav. Hold mindst 3 GB disk ledig (under 10 % ledig giver en advarsel på *Status*); en 30 GB-disk har plads til at skifte model, men ikke til at have alle modeller liggende. Vælg profil og tryk **Gem profil**. Profilen kan også sættes ved installationen med `install.sh --hw vm-16`.
- **Vælg model:** vælg en variant, og tryk **Hent og installér**. Varianterne er:
  - *Hurtig* (Qwen3.5-2B, 1,3 GB): ca. dobbelt så hurtig, lidt svagere på dansk;
  - *Standard* (Qwen3.5-4B, 2,7 GB): anbefalet;
  - *Stor* (Ministral-3-8B, 5,2 GB): bedst på dansk, men ca. halvt så hurtig, og kræver profilen *vm-32* (32 GB RAM);
  - *Test (9B)* (Qwen3.5-9B, 5,7 GB, kun x86_64 og profilen *vm-32*): til afprøvning. I projektets danske målesæt scorede den 0,90 mod 0,85 for *Stor* og 0,83 for *Standard*, men en 9B-model tager ca. 5 minutter pr. svar på en VM med 4 vCPU og bruger op til 9,4 GB hukommelse. Skift tilbage til *Standard*, hvis svarene bliver for langsomme.

  Serveren henter pakken fra projektets udgivelser på GitHub og kontrollerer den (SHA256) her og igen før installationen. Fremdriften vises, og **Afbryd** stopper hentningen. Hver variant viser sin hukommelsesspids (*skøn*, hvis den ikke er målt). Varianter, der ikke passer til hardwareprofilen eller hvis spids overstiger profilens hukommelsesloft, kan ikke vælges, og siden siger hvorfor (fx *Kræver ca. 10,2 GB — profilen giver 9,0 GB*). Det gælder også en LLM-pakke, du selv uploader. En model, der allerede er installeret og ikke passer, kører videre, men siden og *Status* viser en gul advarsel: vælg en mindre model eller en større profil. Hjælperens tjeneste giver op efter tre nedbrud på 10 minutter (fx for lidt hukommelse) og er så stoppet, indtil du trykker **Slå til**; siden og *Status* siger det. En ny variant erstatter den installerede. Serveren skal kunne nå github.com. Kontrolsummen beskytter mod fejl under hentningen, og udgiverens signatur (`….tar.sig`, hentes med) sikrer, at kun LLM-pakker fra udgiveren installeres — også hvis GitHub-kontoen er kompromitteret. En LLM-pakke, der allerede er installeret (også en usigneret fra før v6.34.0), kører videre; kun nye installationer kontrolleres.
- **LLM-pakke (lukket net):** uden internet installeres hjælperen fra **én samlet fil**, `scada-llm-<arkitektur>-<model>-<build>.tar` (ca. 3–6 GB), med llama.cpp og modellen. Tryk **Vælg LLM-pakke og .sig …**, og vælg både pakken og dens signaturfil (`….tar.sig` fra udgivelsen). Filen kontrolleres (udgiverens signatur, indhold, arkitektur, licenser) og vises som *Klar til installation*; uden gyldig signatur afvises den med *Pakken er ikke signeret af udgiveren* (der er ingen nødudgang for LLM-pakker). Hentning fra GitHub henter signaturen automatisk. **Installér og slå til** installerer den. Kontrollen af SHA256 og udpakningen tager nogle minutter.
- **Slå til / Slå fra:** slået fra bruger hjælperen hverken CPU eller RAM. Brug det på maskiner med få ressourcer. **Fjern** sletter modellen fra maskinen.
- **Afprøv:** stiller et kort spørgsmål og viser svartid og hastighed (tokens/s) på netop denne maskine.
- **Opvarmning:** når tjenesten er startet (efter en genstart, opdatering eller ny model), sender SCADA'en selv et lille spørgsmål, så modellen ligger klar i hukommelsen. Uden det kan det første rigtige spørgsmål tage flere minutter. Imens står der *Hjælperen starter op* i panelet, og spørgsmålet venter. `/metrics` har `scada_assist_warm` (1 = klar) og `scada_assist_warmups_total`.
- **Raspberry Pi 5:** varianterne *Hurtig* og *Standard* findes også til Pi (aarch64). De kræver **Raspberry Pi OS 13 "Trixie"** (Debian 13) eller nyere. På den ældre *Bookworm* kan llama.cpp ikke starte, og siden siger det i stedet for at hente pakken. *Stor* kræver mere RAM, end en Pi har.
- **Hensyn til SCADA'en:** hjælperen kører som sin egen tjeneste med lav prioritet og et fast hukommelsesloft. Live-data, alarmer og betjening går altid først, og kun ét spørgsmål behandles ad gangen.

*Status* viser antal spørgsmål, kald, fejl og seneste svartid, og */metrics* har `scada_assist_*`. Hver bruger kan stille højst 30 spørgsmål i timen.

> VM: sæt CPU-typen til *host* (eller en type med AVX2). Ellers bliver modellen flere gange langsommere, og siden viser en advarsel.

## Bruger

Under **Bruger** i topmenuen ser du dit navn og din rolle, kan **Skifte adgangskode**, åbne **Manual** og **Logge ud**. Den installerede version står yderst til højre i topmenuen (*v4.9.0 · b0359*).

**Skift adgangskode:** skriv den nuværende adgangskode og den nye to gange (mindst 10 tegn), og tryk **Gem**. Har du glemt adgangskoden, kan en administrator nulstille den under *System › Brugere*; så skal du vælge en ny ved næste login.
