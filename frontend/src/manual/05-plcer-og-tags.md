# PLC'er og tags

Du skal bruge en **PLC** og nogle **tags**, før en tegning kan vise noget. Begge dele opsættes af en tekniker eller admin under **Opsætning**.

## PLC'er

![Siden PLC'er med de tilsluttede PLC'er og deres status](../../public/manual/plcer.png)

![Tilføj PLC: nøgle, navn, adresse, bruger og adgangskode](../../public/manual/plc-ny.png)

Siden **PLC'er** lister de HypervisionPLC-enheder, SCADA'en henter data fra. Tryk **Tilføj PLC** og udfyld:

| Felt | Betydning |
| --- | --- |
| **Nøgle** | Et kort navn uden mellemrum, fx `plc1`. Bruges i tag-kilder (`plc1:coil:0`) |
| **Navn** | Visningsnavn |
| **Adresse** | PLC'ens adresse, fx `http://10.1.1.30` |
| **Bruger** og **Adgangskode** | PLC'ens API-bruger. Adgangskoden gemmes kun på serveren og vises **aldrig** igen — du kan kun sætte en ny |

**Skifter du en PLC's adresse** (skema, IP/værtsnavn eller port) uden samtidig at indtaste en ny adgangskode, **sletter serveren den gemte adgangskode**. Den hørte til den gamle adresse og må ikke sendes videre til en anden maskine, hvis adressen peger et nyt sted hen. Siden skriver *Adgangskoden … er slettet, fordi adressen er ændret — indtast den igen*; PLC'en forbinder først, når adgangskoden er sat igen. Rettes kun navn, bruger eller indstillinger, bevares adgangskoden. Det samme sker, når du slår certifikatkontrollen (*verify_tls*) fra uden at skrive en ny adgangskode. Det står i auditloggen (`password_cleared`). Det samme gælder, når en backup gendannes med en anden adresse til en PLC end den nuværende.

Statusen (*ok*, *ikke tilgængelig*) vises ud for hver PLC. Er en PLC **deaktiveret** (eller mangler den adgangskode), pollas den ikke, og alle dens tags vises som *ukendt* med årsagen — de sidste værdier bliver aldrig stående, som var de live. Trends og energi registrerer ikke imens. SCADA'en bruger PLC'ens **REST-API** og **SSE** (en push-strøm med ændringer), så værdier opdateres hurtigt uden at belaste PLC'en.

**Eksterne registre** (RS485-slaver og expansion boards) kommer også via SSE, når PLC'ens firmware understøtter det (FEAT-447): en ny værdi i PLC'ens Modbus-cache vises straks. SCADA'en spørger desuden PLC'en hvert 2. sekund, så PLC'en også læser de registre, ST-programmerne ikke selv læser. Under **PLC'er** står der *eksterne registre via SSE: RS485 N, expansion boards M* — antallet af modtagne ændringer fra hver slags.

**PLC'ens ur:** SCADA læser også PLC'ens tidsopsætning (`/api/ntp`) og viser den under **System › Konfiguration › Tid**: er NTP slået til, er uret synkroniseret, og hvor meget afviger det fra SCADA's? Der kommer alarmer, hvis en PLC's ur ikke er synkroniseret eller afviger for meget, og en knap lader PLC'en hente tid fra SCADA (kun admin; auditeret). Se Manual › System › Tid.

### Fjern en PLC

![Fjern PLC: hvad der rammes, og valget mellem at flytte tagsene og at fjerne alt](../../public/manual/plc-fjern.png)

Tryk **Fjern** ud for PLC'en (kun admin). Dialogen viser først, hvad der hører til PLC'en: antal tags, tegninger med bindinger og symbolopsætninger, ugeprogrammer, trendvisninger, API-nøgler og aktive alarmer. Vælg så:

- **Flyt tagsene til en anden PLC**, fx når PLC'en er skiftet ud. Hvert tag får samme adresse eller variabel på den valgte PLC (`gammel:coil:1` → `ny:coil:1`). Navne, bindinger, symbolopsætninger, ugeprogrammer og historik bevares. Kan et tag ikke flyttes (fx et skrivbart tag til en kilde, der ikke kan skrives), ændres **intet**, og dialogen viser hvilke tags og hvorfor. Er den valgte PLC slået fra eller mangler adgangskode, advarer dialogen.
- **Fjern alt**: Skriv PLC'ens nøgle for at bekræfte. Der tages først en **backup** af opsætningen og af historikken (*System › Backup*, filerne `scada-foer-plc-fjern-…` og `trends-foer-plc-fjern-…`). Derefter fjernes i én handling:
  - PLC'en og dens tags;
  - bindinger, ugeprogrammer og historik for tagsene;
  - tagsene i symbolopsætninger, trendvisninger og API-nøgler.

  Symboler, der brugte tagsene, skal sættes op igen. Alarmhændelserne bevares i alarmhistorikken.

En PLC uden tags fjernes direkte.

### Fjernbetjening: lokal/fjern-spærring

![Fjernbetjening: spær pr. PLC eller for alle, og vælg et lokal-signal](../../public/manual/plc-fjernbetjening.png)

Øverst på siden **PLC'er** (tekniker og admin) kan du **spærre fjernbetjeningen**, når anlægget betjenes lokalt — fx en tekniker ved tavlen. Er en PLC spærret, afviser SCADA **alle** skrivninger til den, og intet sendes: betjening fra Overview (skriv, skift, puls), symbolernes positioner, driftsart, setpunkt og trykknapper, ugeprogrammer og PLC'ens tidsopsætning (NTP). Afvisningen står i **Log** som *rejected* med teksten, og alt kan stadig **læses**. Der er ingen undtagelser for operatører.

Enhver af to kilder spærrer:

- **Manuel spærring**: skriv en begrundelse (påkrævet) og tryk **Spær** — for hele anlægget (*Alle PLC'er*) eller for én PLC. Spærringen overlever en genstart af serveren. Tekniker og admin kan altid hæve den igen med **Ophæv spærring**, så ingen kan blive låst ude.
- **Lokal-signal fra PLC'en**: vælg et til/fra-tag på PLC'en (høj = lokal betjening, fx en vælgekontakt Lokal/Fjern). Så længe signalet er højt, er PLC'en spærret, og det kan ikke hæves fra SCADA — det er PLC'ens valg. Kan signalet ikke aflæses (tagget slettet, forbindelsen tabt eller værdien for gammel), regnes PLC'en for **lokal** (sikker side). Tagget kan ikke slettes, så længe det er lokal-signal.

Det ses sådan: en neutral indikator i topbjælken (*Fjern spærret* eller *Lokal betjening*) og en besked i Overview; betjening er grå med forklaringen i dialogen og i faceplaten; ugeprogrammer viser *sprunget over*. **System › Status** viser spærrede PLC'er og antal afviste skrivninger.

**Undtagelser (hvileværdi efter en puls):** er en puls allerede startet, skrives dens hvileværdi alligevel (ellers kunne en udgang blive stående tændt). Er SCADA genstartet midt i en puls, skrives hvileværdien efter genstarten **ikke**, mens PLC'ens lokal-signal er højt eller ukendt (en tekniker ved tavlen kan have overtaget udgangen): alarmen *ikke nulstillet* står, afgørelsen står i **Log**, og hvileværdien skrives, når PLC'en igen er i fjernbetjening. En manuel spærring i SCADA holder ikke en tændt udgang tændt. Ugeprogrammer springer kun et mål over ved en **endelig** spærring (manuel, alle, eller lokal-signal højt og friskt); kan signalet ikke aflæses, venter programmet og prøver igen.

**Dette er ikke et sikkerhedsinterlock.** Spærringen i SCADA er en ekstra beskyttelse mod fjernbetjening, ikke en sikkerhedsfunktion: det egentlige lokal/fjern-interlock skal ligge i PLC'en (og i anlæggets hardware). Lokal-signalet læses fra SCADA's seneste opdatering, så der er et vindue på nogle sekunder (op til ca. 10 s eller tre pollinger), før en ændring af signalet slår igennem — en skrivning, der allerede er sendt til PLC'en, kan ikke tilbagekaldes. Bag en spærring står PLC'ens egen logik stadig for, hvad der må ske.

**Nedgradering:** den ældre SCADA-version kender ikke spærringen (tabellen `remote_lock` ignoreres), så en nedgradering **ophæver alle spærringer** — noter dem, og kontrollér lokal/fjern-valget på PLC'en, før du nedgraderer.

## Tags

![Siden Tags: alle tags med kilde, værdi og knapper til at redigere](../../public/manual/tags.png)

Et **tag** er en navngivet værdi. Siden **Tags** viser dem alle. **Nyt tag** opretter et; **Redigér** ændrer det; **Slet** fjerner det. Bruges tagget (bindinger i tegninger, symbolopsætninger, ugeprogrammer, trendvisninger, API-nøgler), viser bekræftelsen hvor. Sletter du alligevel, fjernes tagget alle disse steder i én handling: bindingerne slettes, tagget tages ud af symbolopsætningerne (symbolerne skal sættes op igen), ugeprogrammer for tagget slettes, og aktive alarmer ryddes. Der tages først en **backup** (*System › Backup*, filen `scada-foer-tag-slet-…`), som også tages, når tagget har historik.

**Mange tags:** over 150 tags vises listen i udsnit — kun rækkerne omkring det synlige er tegnet (og får live-værdier), så siden er hurtig, selv med tusindvis af tags; lange beskrivelser afkortes med … (hold musen over for hele teksten). Afvises live-abonnementet af serveren, står dens egen forklaring øverst på siden.

**Slet flere på én gang:** afkryds tagsene i venstre kolonne (**Vælg alle** øverst; **Shift**+klik vælger alle mellem det forrige og dette), og tryk **Slet valgte (n)**. Bekræftelsen viser samlet, hvad de valgte tags bruges til. Sletningen sker i én handling med backup først — lykkes den ikke, slettes intet.

![Tags med fire tags valgt med afkrydsning og Shift-klik; Slet valgte står over listen](../../public/manual/tags-flere.png)

### Kilde

Feltet **Kilde** peger på værdien i PLC'en: `plc1:<type>:<adresse>`.

| Type | Betydning | Eksempel |
| --- | --- | --- |
| `coil` | Udgang (til/fra, kan skrives) | `plc1:coil:0` |
| `di` | Indgang (til/fra, kun læsning) | `plc1:di:7` |
| `hr` | Holdingregister (tal, kan skrives) | `plc1:hr:10` |
| `ir` | Inputregister (tal, kun læsning) | `plc1:ir:3` |
| `logic` | Variabel i PLC'ens program (ST) | vælges med **Hent ST-variabler** |
| `rtu` | Eksternt Modbus-udstyr på PLC'ens RS485 | `plc1:rtu:<slave>:<type>:<adresse>` |
| `mbx` | Expansion board med kanaler A–H | `plc1:mbx:<board>:<kanal>:<slave>:<type>:<adresse>` |

Et tal kan have en **datatype** til sidst (fx `:float`) hvis det fylder mere end ét register. Knappen **Foreslå tags fra PLC** henter forslag fra PLC'en, og du vælger, hvilke der skal oprettes med **Importér valgte**.

**Beskriv med hjælperen:** er hjælperen slået til, står knappen **✦ Beskriv med hjælperen** ved forslagene. Hjælperen læser variablernes navne (fx `T_FREMLOEB`) og foreslår en dansk **beskrivelse** (*Fremløbstemperatur*) og en **enhed** (°C). Den beskriver de variabler, du har sat hak ved — eller, hvis ingen er valgt, de første 30 nye. Forslagene er mærket ✦ og kan rettes direkte i tabellen; intet oprettes, før du trykker **Importér valgte**. Hjælperen får kun navnene og typerne — aldrig PLC'ens adresse eller værdier. Det tager typisk 1–3 minutter.

> Eksternt udstyr (rtu/mbx) læses via PLC'en. Læsning og skrivning kan tage et øjeblik længere end PLC'ens egne registre.

### Felter

![Redigér tag: kilde, skala, betjening, historik, energi og alarmer](../../public/manual/tag-redigeer.png)

| Felt | Hvad det gør |
| --- | --- |
| **Navn** | Tagets navn, fx `Pumpe1_Drift`. Bogstaver, tal og `_`; må ikke begynde med et tal; højst 64 tegn. Er et element i en tegning navngivet som et tag, bindes det automatisk |
| **Kilde** | Se ovenfor |
| **Enhed** | Vises efter værdien (°C, %, bar …) |
| **Skala** og **Offset** | Værdien omregnes `råværdi × skala + offset`. Fx et register med 215 for 21,5 °C → skala 0,1 |
| **Decimaler** | Antal decimaler der vises (tom = automatisk) |
| **Min** og **Max** (teknisk enhed) | Det tilladte område. Setpunkter uden for området afvises af serveren |
| **Skrivbar fra Overview** (under *Betjening*) | Sæt hak for at tagget må **skrives** fra Overview. Coil, hr og ST-variabler (`logic`/`global`) kan skrives — ST-variabler kræver PLC-firmware v7.9.68.141 eller nyere. Er variablen i PLC'en **bundet som input** (Input/Begge) til et register, skriver SCADA automatisk det register (HR eller coil), variablen læser fra — kun en binding til et digitalt input (DI) kan ikke skrives. En variabel, som programmet selv tildeler hver cyklus, kan ikke holdes udefra. ir og di er indgange og kan kun læses |
| **Kræv bekræftelse ved skrivning** | Operatøren skal bekræfte i en dialog, før der skrives |
| **Beskrivelse** | Fri tekst |

### Alarmer på et tag

Under **Alarmer** bestemmer du, hvornår tagget giver en alarm. Et tag har **enten grænser** (tal) **eller en til/fra-alarm** (til/fra-værdier) — ikke begge.

| Felt | Betydning |
|---|---|
| **HH (høj-høj)** | Alarm når værdien er **≥ HH**. Prioritet **høj** |
| **H (høj)** | Alarm når værdien er **≥ H**. Prioritet **medium** |
| **L (lav)** | Alarm når værdien er **≤ L**. Prioritet **medium** |
| **LL (lav-lav)** | Alarm når værdien er **≤ LL**. Prioritet **høj** |
| **Dødbånd** | Hvor langt værdien skal tilbage, før en grænsealarm **ophører** — så alarmen ikke svinger til og fra, når værdien ligger og vipper ved grænsen |
| **Forsinkelse (s)** | Hvor længe betingelsen skal holde, før alarmen **udløses** (0 = med det samme). Korte udsving giver så ingen alarm |
| **Til/fra-alarm** | Kun for til/fra-tags: alarm **når sand** (Til) eller **når falsk** (Fra). Prioritet **høj** |
| **Prioritet** | *Som niveau* (standard), *Høj*, *Medium* eller *Lav*; gælder alle tagets niveauer |
| **Konsekvens** | Hvad der sker, hvis alarmen ignoreres (højst 200 tegn). Valgfri; vises under alarmteksten på *Alarmer* |
| **Handling** | Hvad operatøren skal gøre (højst 200 tegn). Valgfri; vises under alarmteksten |
| **Svartid (min)** | Hvor hurtigt alarmen skal besvares, 0-1440 minutter. Valgfri; vises som *Svar inden N min* |

**Konsekvens**, **Handling** og **Svartid** er en kort beskrivelse af alarmen (en *rationalisering*): hvorfor den findes, hvad den betyder, og hvad der skal gøres. De er valgfrie, men anbefales til alle alarmer, der kræver en handling; operatøren ser dem under alarmen, og **Forklar**-hjælperen bruger dem i sit svar.

Grænserne er i tagets **tekniske enhed** (efter skalering), og tomt felt betyder "ingen grænse". De skal stige: LL ≤ L ≤ H ≤ HH. Du behøver ikke udfylde alle — fx kun **H** og **HH**.

**Sådan opfører en grænsealarm sig** (eksempel: H = 90, HH = 100, dødbånd 2, forsinkelse 5 s):

- Værdien når **90** og bliver der i mindst 5 s → alarm **H** (medium).
- Den stiger til **100** → alarmen skifter til **HH** (høj) og bliver **ukvitteret igen**, også hvis H var kvitteret.
- Den falder til 99 → stadig **HH** (den skal under 100 − 2 = **98**, før den går tilbage til H).
- Den falder til 89 → stadig **H**; først under **88** ophører alarmen.
- Én alarm pr. retning: høj (H/HH) og lav (L/LL) er hver sin alarm.

Prioriteten følger som standard niveauet (HH/LL høj, H/L medium, til/fra høj), men du kan vælge **Prioritet** på tagget (*Høj*, *Medium*, *Lav*); valget gælder alle tagets niveauer. Mister PLC'en forbindelsen, bevares tagets alarmer som de er (en kommunikationsfejl rydder ikke en alarm — den giver sin egen kommunikationsalarm). Alarmer vises og kvitteres under *Drift › Alarmer*; i symbolguiden kan alarmen også sættes op (trin 6) og styre en animation (fx blinke ved en ukvitteret alarm), se *Symboler og guiden › Alarmer i guiden*.

### Prioritet (eksterne Modbus-tags)

![Et eksternt Modbus-tag (kilde rtu) med feltet Prioritet i PLC'ens Modbus-kø](../../public/manual/tag-ekstern.png)

Tags med kilden *Extern (RS485)* eller *Expansion board* læses af PLC'en fra en Modbus-slave. I PLC'ens kø står SCADA's læsninger bag PLC'ens egne programmer, så SCADA ikke forsinker dem. Et tag kan sættes til **Prioritet: Høj** (Tags › Redigér), og så læses det, som var det PLC'ens eget. Høje og normale tags hentes altid i hver sit kald, og de høje hentes først. Brug det kun til få, vigtige tags, fx nødstop-tilbagemelding: står mange på høj, forsvinder effekten. Listen viser mærket *høj prioritet*. Valget er låst for interne tags (de læses direkte fra PLC'ens hukommelse) og kræver PLC-firmware med understøttelse; ældre firmware ignorerer det. Skrivninger har altid højeste prioritet.

### Historik (trends)

Hak i **Historik (trends)** gemmer tagets værdi over tid. **Højst én værdi pr. (s)** begrænser, hvor ofte der gemmes (en ændring gemmes altid, plus en periodisk "stadig i live"). Se *Drift › Trends*.

### Energi

Hak i **Energi (til energirapporten)** og vælg **Tæller** eller **Effekt**. **Omregning til kWh** er faktoren, der ganges på. Se *Drift › Energi*.

## Eksempel: opret tags til en pumpe

| Navn | Kilde | Betjening | Bemærkning |
| --- | --- | --- | --- |
| `Pumpe1_Start` | `plc1:coil:0` | ja (skrivbar) | Kommando start/stop |
| `Pumpe1_Drift` | `plc1:di:0` | nej | Tilbagemelding: kører |
| `Pumpe1_Fejl` | `plc1:di:1` | nej | Fejl — kan have en til/fra-alarm |
| `Tank_Temp` | `plc1:hr:10` | nej | Skala 0,1, enhed °C, alarm H = 70 |
