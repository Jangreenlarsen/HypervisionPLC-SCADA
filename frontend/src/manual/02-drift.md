# Drift

Under **Drift** ser og betjener du anlægget. Siderne er **Overview**, **Alarmer**, **Trends**, **Energi** og **Rapporter**.

## Overview

![Overview: en tegning med live-værdier, zoomknapper og status for forbindelsen til PLC'en](../../public/manual/overview.png)

Overview viser en tegning af anlægget med live-værdier. Øverst vælger du **tegning**; en tegning kan være sat som **start-tegning** (se *Tegninger og Tegn*), og den åbner Overview først.

Er tegningerne sat i et **hierarki** (kapitlet *Tegninger › Overordnet tegning*), står vælgerens tegninger indrykket, og under den står en **brødkrumme** (*Anlæg › Område › Detalje*, hvert led er et link) og knapperne **Undertegninger**, der åbner tegningerne under den du står på. Knappen **Gå til tegning** på tegningen skifter også adressen, så browserens **tilbage-knap** fører dig til den forrige tegning. Rækkerne har fast plads, så tegningen ikke flytter sig, når du skifter.

### Hvad du ser

- **Farver og former** ændrer sig efter værdierne: en pumpe er grøn, når den kører; en tank fyldes; en lampe blinker ved alarm; røret kan vise strømningsretning med løbelys.
- **Tal og tekst** viser tagets værdi, med den enhed og det antal decimaler teknikeren har valgt (fx *21,5 °C*).
- **Statuschips** øverst viser, om forbindelsen til serveren er **Live**, og om hver PLC svarer (*HypervisionPLC 10.1.1.30: ok · SSE*). Er forbindelsen væk, vises det tydeligt, og værdierne er ikke friske: **tegningen bliver grå**, og over den står *Ingen forbindelse til SCADA-serveren — data forældet siden hh:mm:ss* (tidspunktet for de sidste data). Serveren sender et livstegn hvert 5. sekund; kommer der intet i 15 sekunder, regnes forbindelsen som tabt, også hvis netværket er faldet ud uden at forbindelsen er lukket (fx bag en proxy). Browseren forbinder selv igen, og tegningen får farver, så snart friske værdier er modtaget. Det samme gælder **driftpanelet**.
- Værdier uden kontakt til PLC'en vises som **—** eller som tegnet, så du aldrig ser en gammel værdi som om den var ny.

### Når værdien ikke er frisk (datakvalitet)

Hver værdi har en **kvalitet**. Er den ikke *god*, tones symbolet **ned** (kun ca. en tredjedel synligt og gråt), så en gammel eller manglende værdi aldrig ligner en gyldig.

| Kvalitet | Hvad der er sket | Værdien |
| --- | --- | --- |
| **God** | Frisk værdi læst fra PLC'en | Vises normalt |
| **Kommunikationsfejl** | Forbindelsen til PLC'en fejlede (netværk, PLC slukket — opdages inden for få sekunder), eller en ekstern enheds værdi er **forældet**: PLC'en har ikke fået et nyt svar fra RS485-slaven/expansion boardet i ca. 10 s (5 aflæsningsintervaller, mindst 10 s) | Den **sidst kendte** værdi — den er ikke ny |
| **Dårlig** | PLC'en svarer, men tagget kan ikke læses: en ST-variabel findes ikke eller programmet er ikke kompileret, eller en ekstern enhed (RS485-slave, expansion board) svarer ikke | Ingen værdi — vises som **—** eller som tegnet |
| **Ukendt** | Der er endnu ikke modtaget nogen værdi (lige efter opstart, eller der ventes på første svar) | Ingen værdi |

Så længe kvaliteten ikke er god, gælder desuden: **alarmer for tagget fastholdes uændret** (en kommunikationsfejl udløser eller rydder ikke tagets alarmer), **betjening afvises** med *Ingen forbindelse … intet er skrevet* (dog ikke trykknapper, se *Sikker betjening* under *Betjening*), og **Trends** får et hul i kurven. Teknikere kan se symbolet i hver tilstand i *Symboltest*.

**Trendgrafer i tegningen:** tryk på en trendgraf for at se den i **stor udgave** (musemarkøren bliver et forstørrelsesglas). Vælg periode øverst (15 min … 7 dage); grafen opdateres af sig selv. **← Tilbage til tegningen**, Esc eller et klik uden for vinduet fører tilbage.

**Beskeder og PLC-fejl:** fejl, advarsler og beskeder (fx *PLC … : kommunikation tabt*, *Tegningen er deaktiveret*, forsvundne bindinger) står i en fast plads yderst til højre i værktøjslinjen over tegningen — som en lille pille med den alvorligste besked og et tal, hvis der er flere (*+2*). Tegningen flytter sig derfor aldrig, når en besked kommer og går. Tryk på pillen for at se alle beskederne; en PLC-fejl kan **kvitteres** (knappen *Kvittér*), og kommer så først frem igen, når PLC'en har været i orden og fejler på ny. Kvitteringen gælder kun din browser; PLC'ens status i værktøjslinjen og alarmerne ændres ikke. På driftpanelet (uden værktøjslinje) ligger pillen øverst til højre oven på tegningen.

### Zoom og flyt

Brug **musehjulet**, **knib** på en touch-skærm eller knapperne **−**, **+** og **Tilpas** (tilpasser tegningen til vinduet). Træk i tegningen for at flytte rundt. Zoomniveauet vises som procent.

### Hover-info på symbolerne

Hold musen over et symbol i et øjeblik (ca. 0,4 sekund), så viser en lille boks **hvad symbolet er**. Øverst står **Symbol:** og symbolets navn (også når musen er over en del af symbolet) samt forklaringen; for et symbol med positioner står **Symbol status:** med den aktuelle position og tilstand (fx *Til · Bekræftet*). I midten står symbolets PLC-tags, som de er sat op, med rollen som etiket: **PLC tag kommando** (det tag der skrives til), **PLC tag kommando tilbagemelding** og **PLC tag fejl tilbagemelding**. Hvert tag vises med **værdi og enhed** og om værdien er frisk (*frisk · for 3 s siden*, ellers fx *kommunikationsfejl*). Har symbolet flere signaler, er tagsene grupperet under signalets navn; andre tags, tegningen viser for symbolet, står sidst under *Øvrige tags*. Tags der ikke er sat op, udelades, og symbolets interne tilstand vises ikke som PLC-tag. Nederst står PLC'ens forbindelsestilstand, de **aktive alarmer** (type, prioritet og om de er kvitteret) og, **om symbolet kan betjenes** — samme afgørelse som et klik — og hvis ikke, hvorfor: kun visning (passivt symbol eller ingen betjening sat op), tegningen er deaktiveret, rollen mangler (*kræver rollen operatør*), forbindelsen til serveren eller PLC'en er væk, tagget kan ikke skrives, eller værdien er ikke frisk. Boksen får altid den højde indholdet kræver, og ingen linjer skjules. Den viser kun det, du i forvejen har adgang til, og ændrer aldrig noget.

Boksen ligger **ved siden af** symbolet (til højre, ellers til venstre, under eller over, efter hvor der er plads) og dækker det aldrig. Den skjules, når musen forlader symbolet, ved klik, zoom/scroll, **Esc**, og når en dialog åbnes. På en touch-skærm vises den ikke. Med tastaturet vises den, når et symbol, der kan betjenes, får fokus med **Tab**.

Hover-info er **slået til som standard for tekniker og admin** og **fra for operatør og viewer** (og på driftpanelet). Skift det med knappen **Hover-info: til/fra** i værktøjslinjen over tegningen, eller med afkrydsningsfeltet **Hover-info på tegningen** på siden **Alarmer** (ved *Lyd ved ny alarm*). Valget gemmes for dit brugernavn i denne browser. Er browserens lokale lagring slået fra, gælder valget kun, til siden genindlæses, og du får besked om det.

### Natvisning (mørk visning)

I **Brugermenuen** (øverst til højre) vælger du under **Visning**, om skærmen skal være i dagvisning eller i en dæmpet **natvisning**: lav lysstyrke, gråtoner, og farve kun hvor noget afviger. Alarmer, advarsler og *ok* har samme betydning som om dagen (rød, orange, grøn), og deres kontrast mod den mørke baggrund er målt og overholder WCAG AA (mindst 4,5:1). Fire valg findes:

- **Dag** — altid lys (standard).
- **Nat** — altid mørk.
- **Automatisk efter tid (22–06)** — mørk om natten, lys om dagen (efter computerens ur).
- **Automatisk efter systemet** — følger enhedens eller browserens *mørk tilstand* (prefers-color-scheme).

Valget gemmes for dit brugernavn i denne browser (som hover-info og alarmlyden). Er browserens lokale lagring slået fra, gælder det kun, til siden genindlæses, og du får besked. Natvisningen virker på alle sider, også i trend-graferne, og på driftpanelet (knappen *Dag/Nat/Auto* øverst til højre).

**Tegningen:** tegninger er typisk lavet med mørke streger og tekst til lys baggrund. Derfor får tegningsfladen i natvisning som standard en **dæmpet lys flade** (selve SVG-tegningen ændres aldrig, kun laget omkring den dæmpes). Er din tegning lavet til mørk baggrund, så slå **Mørk tegningsflade i natvisning** til i Brugermenuen.

### Driftpanelet som kiosk

Til en skærm i produktionen, der kun skal vise tegningen, kan driftpanelet (rollen *driftpanel*) åbnes i **kiosk-tilstand** ved at føje `?kiosk=1` til adressen, fx `https://scada.example/?kiosk=1&theme=auto`. Tilstanden huskes i browseren; `?kiosk=0` slår den fra igen. I kiosk-tilstand vises kun tegningen, **Log ud** (med bekræftelse), **alarmklokken** med antal alarmer, den installerede **version** og AGPL-linket til kildekoden. Knapperne til at skifte tegning og knappen til visning er skjult. Desuden kan teksten ikke markeres, og højreklik/langt tryk åbner ingen kontekstmenu (indtastningsfelter i dialoger virker som normalt), og skærmen **holdes vågen**, hvis browseren understøtter det (*Wake Lock*; findes den ikke, sker der intet). Visningen kan sættes i adressen: `theme=day|night|auto|system` og `dark=1` (mørk tegningsflade). Selve opsætningen af en Chromium-kiosk på Raspberry Pi (autostart) hører til installationen og er ikke en del af programmet endnu.

### Betjening

![Betjeningsdialogen for en omskifter: den låste position har 🔒, og koden skal indtastes, før der skiftes](../../public/manual/drift-dialog.png)

Elementer, der kan betjenes, reagerer på klik/tryk. Hvad der sker, afhænger af opsætningen:

| Betjening | Sådan gør du |
| --- | --- |
| **Til/fra-knap** (start/stop, vippekontakt) | Klik. Tagget skifter, og du ser resultatet, når PLC'en har bekræftet. Mens kommandoen afventer svar, er symbolet **dæmpet** (*sender …*), og yderligere klik på det ignoreres, så et dobbeltklik aldrig skifter to gange |
| **Position** (omskifter Hånd/0/Auto, ventil Åben/Lukket) | Klik symbolet, vælg den ønskede **position** i dialogen |
| **Trykknap** | Tryk. Tagget sættes Til en kort, fast tid og nulstilles igen af serveren — også hvis din browser lukker undervejs. Stopper SCADA-serveren midt i en puls (nedbrud eller strømsvigt), skrives Fra igen, så snart serveren og PLC'en er oppe; indtil da står alarmen *ikke nulstillet*, og genopretningen står i **Log**. Bibliotekets trykknap **lyser grønt i 1 sekund**, så du kan se, at den blev aktiveret. Det er kun en visning hos dig. Pulsen til PLC'en er stadig kort |
| **Setpunkt** | Klik feltet, skriv den nye værdi, bekræft. Serveren afviser værdier uden for tagets min/max og viser præcis hvorfor |
| **Gå til tegning** | Klik og du hopper til en anden tegning |

Er symbolet sat til at kræve **bekræftelse**, får du en dialog, hvor du skal bekræfte. Er en position **låst med kode**, skal du indtaste den firecifrede kode. Efter en skrivning vises en lille besked (*toast*) med resultatet; trykker du **OK** forsvinder den.

**Sikker betjening:** betjeningsdialogen viser værdien **live**, mens den er åben, så du ser, hvis den ændrer sig. Når du trykker **Bekræft** (eller klikker direkte på en til/fra-knap), sender SCADA med, hvilken tilstand du så, og serveren sammenligner med PLC'ens værdi lige før skiftet. Er værdien ændret imens (af PLC-programmet eller en anden operatør), afvises skiftet med *Værdien … er ændret til …, siden du åbnede dialogen — tjek og prøv igen*, og der skrives intet; det samme gælder positionsskift på symboler. Afvisningen står i audit-loggen med både det, du så, og det, PLC'en havde. Er forbindelsen til SCADA-serveren afbrudt, eller har værdien ikke *god* kvalitet (se *Datakvalitet*), er **Bekræft** deaktiveret, og dialogen forklarer hvorfor. **Trykknapper** (puls) kræver kun forbindelsen til serveren, ikke god kvalitet, så en puls som *nulstil fejl* kan gives, også når læsningen af tagget er dårlig. Forbindelsen regnes først som oprettet igen, når de første friske værdier er modtaget (mærket *Live*).

**Ubekræftet skrivning:** svarer PLC'en ikke, efter at skrivningen er sendt (timeout), kan den alligevel være udført — kun svaret gik tabt. SCADA læser så værdien tilbage. Viser PLC'en den nye værdi, er skrivningen gennemført med bemærkningen *PLC'en svarede ikke på skrivningen, men tilbagelæsningen viser den nye værdi*. Ellers får du *… ikke bekræftet; kontrollér værdien* med den værdi, PLC'en viser nu — se efter, før du prøver igen. Kunne SCADA slet ikke få forbindelse til PLC'en, er intet sendt, og beskeden siger *PLC'en svarer ikke*. I audit-loggen står hver skrivning, **før** den sendes til PLC'en, og får udfaldet bagefter: *ok*, *warning* (udført med en bemærkning), *error* (fejlet — beskeden siger, hvad der evt. nåede at blive skrevet) eller *uncertain* (PLC'en svarede ikke, eller skrivningen blev afbrudt — den kan være udført). Stopper serveren midt i en skrivning, markeres den *uncertain* ved næste start.

**Tastatur:** **Enter** sender kun, når markøren står i dialogens indtastningsfelt. Står den på **Annullér** eller en anden knap, gør Enter det, knappen siger (Annullér annullerer). **Esc** annullerer. Bekræftelsestrinnet (fx *Skift pumpen fra Fra til Til?*) starter med markøren på **Annullér**, så et enkelt Enter aldrig skriver til PLC'en. **Tab** og **Shift+Tab** bliver i dialogen, og når den lukkes, står markøren igen på det element, du kom fra.

**Betjening med tastaturet:** elementer i tegningen, der kan betjenes (til/fra-knapper, symboler, genveje og trendgrafer), kan nås med **Tab**; et fokuseret element får en blå ramme. **Enter** eller **Mellemrum** gør det samme som et klik på det.

**Ny version af tegningen:** udgiver en tekniker en ny version af tegningen (eller deaktiverer den), henter Overview den automatisk inden for ca. 30 sekunder — uden at du genindlæser siden, og uden at live-forbindelsen afbrydes. Står en betjeningsdialog åben, venter opdateringen til den er lukket. Kan den nye tegning ikke hentes, bliver den nuværende stående, og fejlen vises. **Bemærk:** ændres kun *bindinger* eller et symbols opsætning (uden en ny version af selve tegningen), opdateres Overview **ikke** af sig selv — genindlæs siden (**F5**), eller skift tegning og tilbage.

Et symbol kan vise tre tilstande efter en positionsændring: **bekræftet** (PLC'en har samme position), **afventer** (valideringstiden løber) og **afvigelse** (PLC'en viser noget andet — der kan komme en alarm).

> Betjening kræver rollen **Operatør** eller højere, og at tegningen er sat op til det af en tekniker. Ser du ingen dialog, når du klikker, er elementet kun til visning.

### Faceplate: alt om ét udstyr i én dialog

![Faceplate for en pumpe i auto: driftsart øverst, signaler, alarm med Kvittér, trend og positionsknapperne grå med forklaring](../../public/manual/drift-faceplate.png)

Dialogen, der åbnes af et klik på et symbol (position, trykknap, setpunkt), er en **faceplate** med samme opbygning for alt udstyr. Fra toppen:

- **Navn og status** — symbolets navn og, for positioner, den viste position og tilstand (*Bekræftet*, *Venter*, *Afvigelse*).
- **Driftsart** (kun hvis en tekniker har sat den op, se *Symboler og guiden*) — **Auto** eller **Manuel** i en neutral boks øverst. Er værdien ikke frisk, står der **Ukendt**. Med knapperne **Auto** og **Manuel** skifter du driftsart: vælg, og bekræft med **Skift til auto/manuel** nederst (markøren står på **Annullér**). Dialogen bliver åben, så du kan fortsætte, når skiftet er sket.
- **Signaler** — symbolets kommando-, tilbagemeldings- og fejl-tags med **værdi**, **kvalitet** og **alder** (*frisk · for 3 s siden*). Værdierne følger live, mens dialogen er åben.
- **Alarmer** — de aktive alarmer på udstyrets tags (type, prioritet, om de er kvitteret). En ukvitteret alarm har **Kvittér**, hvis du er operatør; den kvitterer netop den alarm.
- **Trend, seneste time** — en lille kurve for de vigtigste tags (først tilbagemeldingerne). Kun tags, du har adgang til at se trend for, vises; ellers står *ingen adgang til trend*.
- **Betjening** — positionerne, indtastningsfeltet eller *Send puls*, med al den sikkerhed, der er beskrevet ovenfor (bekræftelse, kode, *du så …*-kontrol, audit). Indholdet ruller, hvis vinduet er lavt; knapperne står fast nederst.

Et almindeligt klik på et symbol med to positioner uden bekræftelse skifter som før direkte. Hold **Shift** nede, når du klikker, for at åbne faceplaten i stedet. Symboler med en driftsart åbner altid faceplaten.

**Manuel og auto (ISA-101):** står udstyret i **auto**, er **positionsknapperne grå**, og teksten *Udstyret kører i auto — skift til manuel først* står under dem. Det er ikke kun visning: **serveren afviser** et positionsskift i auto med samme tekst (409), før koden tjekkes og før noget skrives, og afvisningen står i audit-loggen. Er driftsarten **ukendt** (tagget har ikke en frisk værdi), er positioner også spærret, til den kendes. **Skift af driftsart** er aldrig spærret af driftsarten eller af et fejl/låst-signal, så udstyret aldrig kan sidde fast i auto; det kræver rollen operatør og adgang til tegningen. **Nøglelåsen gælder dog:** har symbolet *kode for at forlade*, og den **viste position er låst** (eller ukendt, mens en position er låst), skal du også indtaste koden for at skifte driftsart (ellers kunne et driftsskift omgå den låste position); koden tæller og spærrer som ved et positionsskift. Beder serveren om koden, selv om dialogen ikke viste feltet, dukker det op med fejlen. Når du skifter, sender SCADA den driftsart, du så; er den ændret imens, afvises skiftet (*Driftsarten er ændret til … — tjek og prøv igen*), og der skrives intet. Skiftet står i audit-loggen som *symbol.mode* (tegning#element, fra og til; selve tag-skrivningen som *symbol.mode_write*). Setpunkter og trykknapper (fx *nulstil fejl*) påvirkes ikke af driftsarten.

**Driftsarten er friskt aflæst:** er tagget ikke hentet inden for de seneste sekunder (ca. 3 gange pollingen, mindst 5 s) eller har ikke god kvalitet, står der *Ukendt*, og positioner er spærret, til den kendes — et tag, der holder op med at blive læst, bliver aldrig stående som *Manuel*. **Bemærk:** spærringen i SCADA er et **ekstra lag**; det egentlige interlock mod, at udstyret styres i den forkerte driftsart, skal ligge i **PLC'en**.

## Alarmer og Trends

Alarmer og kurver har hver sit kapitel: se *Alarmer* og *Trends*.

## Hjælperen

![Hjælper-panelet i højre side: forslag til spørgsmål, feltet til dit eget spørgsmål og knappen Spørg](../../public/manual/hjaelper-panel.png)

Er hjælperen slået til (*System › Hjælper (LLM)*), står knappen **Hjælper** i topbjælken for operatører, teknikere og administratorer. Den åbner et panel i højre side, hvor du kan spørge med dine egne ord, fx *"Hvad viser denne tegning?"*, *"Hvordan har temperaturen været det seneste døgn?"* eller *"Hvordan kvitterer jeg en alarm?"*.

- **Hvad hjælperen ved:** manualen og det, du selv har adgang til: aktive alarmer, tag-værdier (nævn tagget ved navn), et resumé af trenden (min, max, middel) og symbolerne i den tegning, du står i. Brugere, der er begrænset til udvalgte tegninger, får kun svar ud fra dem.
- **Kun læsning og forslag:** hjælperen ændrer aldrig noget og skriver aldrig til en PLC. Den fortæller, hvilken side og knap du selv kan bruge.
- **Kilder:** under svaret står de afsnit af manualen, svaret bygger på, som links.
- **Svartid:** modellen kører på serverens CPU. Et svar tager typisk 1–2 minutter (lidt mere ved det første spørgsmål) og skrives frem efterhånden. Kun ét spørgsmål behandles ad gangen; andre venter i kø. **Stop** afbryder.
- **Samtalen** gemmes kun i browserfanen (ikke på serveren) og forsvinder, når fanen lukkes. **Ryd** starter forfra. Loggen registrerer kun, *at* der er spurgt (side og svartid), aldrig spørgsmålet eller svaret.

**Sådan får du gode svar:**

- Stil **ét spørgsmål ad gangen**, og brug ordene fra skærmen: *"Hvordan sletter jeg flere tags på én gang?"* rammer bedre end *"oprydning"*.
- **Nævn tagget eller symbolet ved navn**, når du spørger om anlægget: *"Hvad er TANK_TEMP_1 lige nu?"*.
- Stå på den **tegning**, du spørger om — hjælperen ser symbolerne i den tegning, du har åben i Overview.
- Spørg videre i samme samtale: *"Og hvordan gør jeg det i Tegn?"*. Hjælperen husker de seneste spørgsmål i fanen.
- Kan hjælperen ikke finde svaret i manualen, siger den det. Brug så **Bruger › Manual** og søg selv.

Hjælperen kan tage fejl. Tjek vigtige oplysninger på anlægget eller i manualen, før du handler.

## Energi

![Energi: forbrug pr. dag for et energi-tag, med tabel under søjlerne](../../public/manual/energi.png)

**Energi** viser forbrug og produktion for tags, der er markeret som **energi-tags** under **Tags → Redigér → Energi**:

- **Tæller** (fx en kWh-måler, hvis værdi bare stiger): rapporten viser forskellen mellem start og slut af perioden. Løber et 16- eller 32-bit register rundt (fx 65535 → 0), regner rapporten efter registerets bredde, så forbruget ved omløbet tæller med — men kun når stigningen passer til tællerens takt (højst 5 gange den største af de seneste stigninger, og højst 10 % af registerets rækkevidde). Et fald fra et tal tæt på toppen, som ikke passer til takten (fx 60000 → 3), regnes som en nulstilling eller udskiftning af måleren og tælles op fra 0 (aldrig negativt); det samme gælder, når tælleren endnu ikke har haft nogen stigninger at måle takten på. Et enkelt fald, som tælleren vender tilbage fra, er en fejlmåling og springes over. (Omløb genkendes kun for registre (`hr`/`ir`) af typen uint, int, dint og dword — ikke for real eller variabler fra programmet.)
- **Effekt** (fx kW): rapporten integrerer effekten over tid.
- Feltet **Omregning til kWh** ganges på værdien, hvis måleren leverer en anden enhed.

Vælg **Dag**, **Uge** eller **Måned** (seneste 12 måneder). Den igangværende periode er markeret og ikke afsluttet. Energidata gemmes i et antal dage; tidszonen er dansk tid.

## Rapporter

![Rapporter: driftstidsrapport for en pumpe pr. dag, med tag-valg, periode og tabel](../../public/manual/rapporter.png)

**Rapporter** samler **driftstid** og **drift** pr. dag, uge eller måned i dansk tid — til driftsmøder, vedligehold og dokumentation. Rapporterne beregnes ud fra trendhistorikken (og alarmhistorikken), så et tag skal have **historik** slået til (*Tags › Redigér*). Siden kun læser; den ændrer aldrig noget og skriver aldrig til en PLC.

**Sådan gør du:**

1. Vælg **Driftstid** (til/fra-tags, fx *pumpe kører*) eller **Drift** (analoge tags, fx temperatur og niveau).
2. Vælg **Dag**, **Uge** eller **Måned**. Lad **Fra** og **Til** stå tomme for de seneste perioder (14 dage, 12 uger, 12 måneder), eller vælg datoer — *Til* er med i rapporten.
3. Sæt hak ved tags til venstre (højst 20; søgefeltet filtrerer på navn og beskrivelse) og tryk **Beregn**.
4. **CSV** henter tabellerne til Excel (semikolon og decimalkomma); **Udskriv** åbner browserens udskrift, hvor kun rapporten er med (menu og tagvalg skjules).

**Driftstid** viser pr. periode og tag:

- **Driftstimer**: tiden tagget stod til. En kørsel, der løber over midnat, deler sine timer mellem dagene.
- **Starter**: overgange fra stoppet til kørende, hvor stoppet er set. Kører tagget allerede, når perioden begynder, eller er der et hul i målingerne lige før, tæller det ikke som en start.
- **Længste** og **Korteste kørsel**: en kørsel hører til den periode, den *startede* i, og måles til den stopper (en igangværende til den seneste måling).
- **Data**: hvor stor en del af perioden, der er målinger for. Et hul i målingerne (fx mens SCADA'en var stoppet) tæller hverken som kørende eller stoppet — er dækningen lav, er tallene det også.

**Nøjagtighed:** er historikken helt ny (rå målinger, standard 30 dage), er tallene præcise. Ældre historik er **nedsamplet** til 10-minuts- og timeværdier (se *Trends › Lange perioder*). Driftstimerne er stadig præcise, men **starter** og **kørselslængder** udledes af hver 10-minutters (eller timeværdis) min, max og sidste værdi og er derfor et **minimum** med en usikkerhed på op til **± 10 minutter** (± 1 time for de ældste, timeværdierne) pr. start og stop: to starter inden for samme 10 minutter kan tælles som én, og en kort stop-start inden for rækken ses ikke. Sådanne celler er markeret med **≈**, og noten under tabellen siger, hvilken nøjagtighed der gælder.

**Drift** viser pr. periode og tag **min**, **gennemsnit** og **maks** (gennemsnittet er tidsvægtet, så en værdi, der stod i en time, vejer mere end en, der stod i ti sekunder) samt **antal alarmer**: hvor mange gange en alarm på tagget er gået (*raise* i alarmhistorikken) i perioden. Min og maks er de samme, uanset om historikken er rå eller nedsamplet.

**Hvem ser hvad:** som i Trends. Tekniker og admin kan vælge alle tags, de må se; viewer og operatør kun de tags, der er sat op i trends i deres tegninger. **Loft:** for at holde serveren kørende er rapporten begrænset til 20 tags, højst 400 dage, i alt 3000 tag-dage (fx 20 tags i 150 dage) og et antal målinger pr. tag; kun to rapporter beregnes ad gangen. Overskrides et loft, står årsagen og hvad du kan gøre.
