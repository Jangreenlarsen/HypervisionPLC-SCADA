# Alarmer

![Alarmer — fanen Aktive med prioritet, tilstand (aktiv/ophørt, kvitteret af hvem) og knapperne Kvittér, Udsæt, Forklar og Kvittér alle](../../public/manual/alarmer.png)

Alarmklokken i topbjælken åbner siden **Alarmer**. Et **driftpanel** (uden topbjælke) åbner den med knappen *Gå til Alarmer* i tegningen og kan kvittere derfra.

## Aktive alarmer

Fanen **Aktive** viser de alarmer, der er i gang lige nu, og dem der er ophørt, men endnu ikke kvitteret. Tallet på fanen, *Aktive (3)*, er antallet. Listen opdateres af sig selv — du skal ikke genindlæse siden.

| Kolonne | Hvad den viser |
| --- | --- |
| **Tid** | Hvornår alarmen opstod |
| **Prioritet** | *Høj*, *Medium* eller *Lav* — altid en af de tre (se *Prioritet og alarmklokken*) |
| **Type** | Hvad alarmen er: grænsen (*LL*, *L*, *H*, *HH*), *Til* (til/fra-alarm), *Kommunikation* (PLC'en svarer ikke; mens en PLC starter eller genindlæses efter Gem, står en kommunikationsalarm uændret, til forbindelsen er afgjort), *System* (serveren selv) eller *Afvigelse* (et symbols afvigelsesalarm) |
| **Alarm** | Alarmteksten og under den tagget, PLC'en, symbolet eller *SCADA-serveren*. Er de opsat på tagget, står der også **Handling** (hvad du skal gøre), **Konsekvens** (hvad der sker, hvis alarmen ignoreres) og **Svar inden N min** |
| **Tilstand** | *Aktiv — ikke kvitteret*, *Aktiv — kvitteret* (med hvem og hvornår) eller *Ophørt — ikke kvitteret* |

En alarm, der ikke er kvitteret, har en **rød streg** i venstre side af rækken. Ude til højre står **Kvittér**, **Udsæt** (for operatører, se *Udsæt en alarm*) og (når hjælperen er slået til) **Forklar**.

## Vælg system

Ved fanerne står forbindelsens tilstand: **Live**, når listen opdateres, og **Forældet hh:mm:ss** (rødt; tidspunktet for de sidste data, og listen grå), når forbindelsen til SCADA-serveren er tabt — så er nye alarmer ikke med, før forbindelsen er tilbage (browseren forbinder selv igen).

Har anlægget flere tegninger (systemer), viser listen en kolonne **System**, og ved siden af fanerne kan du vælge et **System** og kun se dets alarmer, både under *Aktive* og *Historik*. En alarm hører til de tegninger, der bruger dens tag, og til tegningens egne symbolalarmer. Sæt derfor en **lampe** (eller et andet symbol) bundet til alarm-tagget på tegningen, så alarmen hører til systemet. Alarmer, der ikke står på nogen tegning, ses under **Uden system**. Alarmer om SCADA-serveren og PLC-forbindelsen vises altid. Kommer du til Alarmer fra en tegning (klokken eller *Gå til Alarmer*), åbner siden med **den tegnings** alarmer; vælg *Alle systemer* for at se alt. Klokken i topbjælken tæller stadig alle alarmer, og **Kvittér alle** kvitterer altid kun de alarmer, der står på listen (med et system valgt: kun det systems alarmer).

## Kvittér en alarm

Tryk **Kvittér** på en alarm for at sige, at du har set den, eller **Kvittér alle (N)** øverst til højre for alle ukvitterede på én gang. *Kvittér alle* kvitterer præcis de ukvitterede alarmer, du ser på listen, når du trykker — en alarm, der opstår bagefter, forbliver ukvitteret, til du har set den. Kvittering kræver rollen **operatør** (eller højere); en bruger med rollen *viewer* ser teksten *Kvittering kræver rollen operatør*.

Hvad sker der bagefter?

1. En kvitteret alarm er **stadig aktiv**, indtil årsagen er væk. Den står med *Aktiv — kvitteret* og navnet på den, der kvitterede.
2. Når årsagen er væk, ophører alarmen og forsvinder fra *Aktive*. Den står derefter i *Historik*.
3. Ophører en alarm, **før** den er kvitteret, bliver den stående som *Ophørt — ikke kvitteret*, til nogen kvitterer — så ingen alarm går ubemærket hen.

Alarmklokken holder op med at blinke, når alle alarmer er kvitteret. Alle kvitteringer gemmes med bruger og tidspunkt (se *Historik* og *System › Log*).

## Udsæt en alarm

En operatør kan **udsætte** en aktiv alarm i en begrænset tid, fx når en føler er under udskiftning, eller en kendt fejl venter på en reservedel. En udsat alarm forsvinder fra *Aktive*, klokken tæller den ikke med, og lampen på tegningen står som normal, mens udsættelsen gælder. Brug det kun, når alarmen er vurderet.

![Alarmer — dialogen Udsæt alarm med begrundelse og varighed](../../public/manual/alarmer-udsaet.png)

1. Tryk **Udsæt** ud for alarmen. Knappen findes for **tag-alarmer og symbolalarmer**, der er aktive. Kommunikationsalarmer og systemalarmer (*SYS*) kan ikke udsættes, og en ophørt alarm kvitteres i stedet.
2. Skriv en **begrundelse** (3-200 tegn, uden linjeskift) og vælg **varighed**: 15 minutter, 1 time, 4 timer, 8 timer eller 24 timer.
3. Tryk **Udsæt**.

![Alarmer — fanen Udsatte med tidspunkt, hvem, begrundelse og resttid](../../public/manual/alarmer-udsatte.png)

Fanen **Udsatte** viser hver udsat alarm med tidspunkt, hvem der udsatte den, begrundelsen og **resttiden**. **Genindsæt** (operatør) lægger alarmen tilbage med det samme.

- Udløber tiden, vurderes alarmen igen: er tilstanden der stadig, **rejses alarmen som en ny, ukvitteret alarm**.
- Stiger alarmen til et **højere niveau** (fx *H* til *HH*) eller får **højere prioritet**, ophæves udsættelsen af sig selv, og alarmen rejses.
- Slettes tagget eller PLC'en, fjernes udsættelsen.
- Udsættelser overlever en genstart af serveren.
- *Historik* viser hændelserne **Udsat** og **Genindsat**, og hver udsættelse står i loggen (*System › Log*) med begrundelsen. Integrations-API'et melder en udsat alarm som ophørt og en genindsat som ny.
- Du ser kun udsættelser på de tegninger, du har adgang til.

## Forklar en alarm

Er hjælperen slået til, har hver alarm knappen **Forklar**. Hjælperen får alarmen, tagget med dets aktuelle værdi og trenden for den seneste time samt de relevante afsnit af manualen. Den svarer i panelet til højre med, hvad alarmen betyder, og hvad du kan tjekke. Se *Drift › Hjælperen*.

- Svaret er et **forslag**. Hjælperen kvitterer ikke, skriver ikke til PLC'en og ændrer ingen indstillinger.
- Under svaret står **kilderne** (fx *Manual › Alarmer › Hvor kommer alarmer fra?*). Klik på en kilde for at læse afsnittet.
- Hjælperen kører på serveren selv (en lokal sprogmodel), så et svar kan tage 1–2 minutter. Imens kan du bruge SCADA'en som normalt.
- Ser du ikke **Forklar**, er hjælperen slået fra under *System › Hjælper (LLM)*, eller din rolle må ikke spørge.

## Opsummér døgnet

Er hjælperen slået til, står knappen **Opsummér døgnet** ved fanerne. Den åbner hjælperen med en opsummering af alarmerne fra de seneste 24 timer: hvad der skete, hvad der gentog sig, og hvad der bør undersøges.

Tallene beregnes af SCADA'en selv ud fra alarmhistorikken — hvor mange gange hver alarm kom, hvor længe den var aktiv, hvor hurtigt den blev kvitteret, og hvad der stadig er aktivt — og hjælperen skriver dem sammen til en kort tekst. De hyppigste 10 alarmer kommer med. Du ser kun de alarmer, du selv har adgang til. Spørg videre i panelet, fx *"Hvorfor kommer trykalarmen så tit?"*.

## Historik

![Alarmer — fanen Historik: hvornår hver alarm opstod, ophørte og blev kvitteret](../../public/manual/alarmer-historik.png)

Fanen **Historik** viser de seneste hændelser (op til 500), nyeste øverst. Hver række er én hændelse:

- **Opstået** — alarmen kom.
- **Kvitteret** — med navnet på brugeren i kolonnen *Bruger*.
- **Ophørt** — årsagen forsvandt.
- **Ændret niveau** — en grænsealarm gik fx fra *H* til *HH*.

**Søg og filtrér.** Over tabellen kan du søge i tag, PLC og besked (store og små bogstaver er ens), vælge en periode (*Fra* og *Til*, begge dage er med), en hændelse og en prioritet. Filtrene virker sammen med det valgte **System**, og **Nulstil** fjerner dem igen. Tælleren viser, hvor mange hændelser der passer, og siger det, hvis listen er afkortet til de nyeste 500.

**CSV.** Knappen **CSV** henter alle hændelser, der passer til de samme filtre (også dem ud over de 500, op til de 50.000 der gemmes), som en fil til Excel: semikolon mellem felterne, tidspunkt i dansk tid med tidszone, og komma som decimaltegn. Tekst, der ligner en formel, får et `'` foran, så Excel ikke udfører den. Du ser kun hændelser fra de tegninger, du har adgang til, og hver eksport står i loggen (*System › Log*). Er et filter ugyldigt, står fejlen i tælleren, og CSV-knappen er slukket.

Brug historikken til at se, hvor ofte en alarm kommer, og hvor lang tid der går, før den bliver kvitteret. Vil du se værdien omkring tidspunktet, så åbn tagget i **Trends** (kræver at tagget gemmer historik).

## Prioritet og alarmklokken

Alarmer har en **prioritet**: *lav*, *medium* eller *høj*. For et tag følger den som standard niveauet: **HH** og **LL** er *høj*, **H** og **L** er *medium*, og en til/fra-alarm er *høj*. Vil du noget andet, så vælg **Prioritet** på tagget (*Tags → Redigér → Alarmer*, eller *Ret alarm* i symbolguidens trin 6): *Høj*, *Medium* eller *Lav* gælder så alle tagets niveauer. Ændrer du prioriteten, mens alarmen er aktiv, bevares kvitteringen. Kommunikationsalarmer er altid *høj*; serverens egne systemalarmer har hver deres prioritet (se *System › Status*). For et symbols afvigelsesalarm vælges den i guidens trin 4 (*Alarm ved afvigelse/fejl*).

**Alarmklokken** i topbjælken viser antallet af aktive alarmer og hvor mange der er nye (ukvitterede), fx *3 · 3 ny*:

- **rød** — mindst én aktiv alarm har høj prioritet;
- **orange** — den højeste er medium;
- **blinker** — mindst én alarm er ikke kvitteret.

Ud over farven står prioriteten som tekst: er mindst én alarm *høj*, viser klokken **▲ n høj** (på en smal skærm står det i klokkens hjælpetekst og i skærmlæserens oplæsning). Skærmlæsere får en besked, når en **ny** ukvitteret alarm opstår (*Ny alarm, høj prioritet: …*; høj prioritet afbryder oplæsningen).

Klik på klokken for at åbne *Alarmer*.

**Lyd ved ny alarm.** Øverst på siden *Alarmer* kan du sætte hak i **Lyd ved ny alarm**. Så lyder et bip, når en *ny* ukvitteret alarm opstår: tre hurtige bip ved høj prioritet, to ved medium og ét dybt ved lav. Lyden er **slået fra som standard** og gælder kun den browser, du satte hakket i (valget gemmes i browseren); den lyder, mens SCADA er åben i en fane, ikke ved genindlæsning af siden eller når forbindelsen genoprettes, og ikke for alarmer, der allerede var ukvitterede. Browsere kræver, at du har klikket på siden, før den må lave lyd — står der en besked ved hakket, så klik et vilkårligt sted og prøv igen.

## Alarmer om serveren selv (SYS)

Ud over tag-alarmer og kommunikationsalarmer laver SCADA en alarm, når noget er galt med **serveren eller maskinen**: disk næsten fuld, serveren optaget (event-loop-lag), langsom database, lidt hukommelse, varm CPU, **lav spænding fra strømforsyningen**, gammel backup eller et certifikat, der snart udløber. De vises med niveauet **SYS** og teksten *System: …*, kan kvitteres som andre alarmer og står i historikken. En advarsel skal ses to gange i træk (ca. et minut), før den bliver en alarm; en alvorlig fejl udløser straks. Alarmen ophører først to minutter efter, at problemet er væk. Kun problemer, der kræver handling, giver alarm: at strømforsyningen *har været* for svag siden start står kun på Status-siden. Brugere, der er begrænset til udvalgte tegninger, ser ikke SYS-alarmer (de hører ikke til nogen tegning); teknikere og administratorer ser dem. Kan slås fra med `SCADA_HEALTH_ALARMS=0`.

## Hvor kommer alarmer fra?

- **Grænsealarmer** på tal-tags: *LL* (lav-lav), *L* (lav), *H* (høj) og *HH* (høj-høj), med **dødbånd** (så alarmen ikke svinger ved grænsen) og **forsinkelse** (værdien skal have været uden for grænsen så længe, før alarmen kommer).
- **Til/fra-alarm** på et til/fra-tag: alarm når tagget er Til (eller Fra).
- **Kommunikationsalarm**: en PLC har ikke svaret i en periode.
- **Symbolafvigelse**: et symbol, hvor den valgte position ikke svarer til PLC'ens position (vælges i guiden, trin 4).

## Opsæt alarmer

Alarmgrænser opsættes pr. tag under **Tags → Redigér → Alarmer** (se *PLC'er og tags › Alarmer på et tag*) — eller i symbolguidens **trin 6** (*Ret alarm* ud for tagget) for symbolets tags. Her sættes også **dødbånd** og **forsinkelse**; prioriteten følger niveauet. Under **Konsekvens**, **Handling** og **Svartid** kan du skrive, hvad alarmen betyder, hvad operatøren skal gøre, og hvor hurtigt den skal besvares; teksten vises under alarmen på *Alarmer*, og **Forklar** bruger den.

Sådan sætter du en alarm for høj temperatur:

1. Åbn **Tags** og tryk **Redigér** ud for temperatur-tagget.
2. Skriv grænsen i **H**, fx 80 (giver en alarm med prioritet medium). Skriv evt. 90 i **HH** (prioritet høj).
3. Sæt **dødbånd** (fx 2), så alarmen først ophører under 78 — ellers kommer og går den, når værdien ligger lige ved grænsen.
4. Sæt **forsinkelse** (fx 10 s), så korte spidser ikke giver alarm.
5. Tryk **Gem**. Alarmen virker med det samme.

Eksempel: se *Alarm ved høj temperatur — og kurve* i *Eksempler trin for trin*.

## Alarmer i tegningen

De dele af et symbol, der **viser værdien** af et tag i alarm (*Værdi* og *Niveau*), får en rød markering på Overview — den **blinker**, til alarmen er kvitteret, og **lyser fast**, til den er ophørt. Dele, der blot bruger tagget til fx farve, markeres ikke.

Et symbol kan også selv vise alarmen (fx blinke ved en ukvitteret alarm) — se *Symboler og guiden*. Knappen **Gå til Alarmer** i tegningen viser antallet af aktive alarmer (se *Tegn › Symbolbiblioteket*).

> Øverst på **Alarmer**, **Trends** og **Energi** står knappen **← Tilbage til "…"**, der fører tilbage til den tegning, du sidst så i Overview (fx efter et klik på en genvej i tegningen).
