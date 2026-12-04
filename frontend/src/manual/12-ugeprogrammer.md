# Ugeprogrammer

Et **ugeprogram** skriver automatisk en værdi til et tag på bestemte tidspunkter hver uge — fx *komforttemperatur kl. 6–22 på hverdage, nedsat resten af tiden*, eller *tænd belysningen om aftenen*. Siden **Ugeprogrammer** (rollen tekniker) ligger under **Opsætning**.

## Opret et ugeprogram

![Siden Ugeprogrammer med et ugeprogram, dets status og ugens forløb](../../public/manual/ugeprogrammer.png)

Tryk **+ Nyt ugeprogram** og udfyld:

| Felt | Betydning |
| --- | --- |
| **Navn** | Fx *Komfort stue* |
| **Note** | Fri tekst |
| **Tag (skal være skrivbart)** | Det tag der skrives til. Er det et tal-tag, vises dets tilladte område under feltet |
| **Perioder** | Hver periode har **dage** (mandag–søndag, tryk for at vælge), **Fra** og **Til** (tid, `TT:MM`) og en **Værdi** |
| **Uden for perioderne** | Værdien resten af tiden. **Tom = rør ikke tagget** uden for perioderne |
| **Undtagelser** | Fx ferie og helligdage: **Fra dato** og **Til dato** og en værdi. Gælder hele dage og **erstatter ugeplanen**. Tom værdi = værdien *uden for perioderne* |

Tiderne er **dansk tid**. En periode som `22:00–06:00` går over midnat. Bruger du `24:00` som slut, gælder perioden til midnat. **Overlapper perioder, gælder den nederste.**

**Sommertid:** klokken 02:00-03:00 findes ikke natten til sommertid. Et klokkeslæt i den time flyttes frem med en time, som i kalenderprogrammer: 02:30 gælder kl. 03:30. Det gælder start og slut ens, så en periode `02:15–02:45` udføres 03:15–03:45 (den springes ikke over), og en periode, der starter `02:30` (til `05:00`), starter 03:30. Slutter en periode i den time (fx `01:00–02:30`), slutter den 03:30. (Slutter en periode `03:10`, men starter `02:30`, ville den flyttede start ligge efter slutningen; den udføres så ikke den nat. Det samme gælder `02:00-03:00` og `02:30-03:30`: starten flyttes til eller efter 03:00, der findes, så perioden varer 0 minutter den nat. Skal noget køre den nat, så læg det uden for 02-03.) Natten til vintertid findes 02:00-03:00 to gange; et klokkeslæt gælder første gang, så værdien hverken skifter frem og tilbage eller skrives to gange (en periode, der slutter kl. 03:00 den nat, varer altså to timer i virkeligheden).

Tryk **Vis forhåndsvisning** for at se ugen som en oversigt, og hvad værdien er **lige nu**, før du gemmer.

## Sådan skriver et ugeprogram

Programmet skriver **ved hvert skift** (når en periode starter eller slutter) — og **kun hvis værdien ikke allerede er sat**. Derfor holder en manuel ændring, du selv laver fra Overview, helt til næste skift. Kan PLC'en ikke nås, prøver programmet igen lidt senere, og fejlen vises ved programmet (*Kunne ikke skrive … prøver igen om lidt*). Skrivningerne står i **Log**.

**Efter en genstart:** programmet skriver aldrig blindt. Det venter, til PLC'en har en gyldig værdi (status *Venter på en gyldig værdi fra PLC'en*), og skriver kun, hvis der er brug for det. SCADA husker, hvilket mål programmet sidst har sat, og hvilken værdi PLC'en sidst havde. Står PLC'en med **samme værdi** efter en genstart af SCADA eller en afbrudt forbindelse, røres den ikke — så en manuel ændring, du har lavet fra SCADA, holder. Har værdien **ændret sig** imens (og er den ikke målet), skrives målet igen: det er typisk en PLC, der er genstartet med sin standardværdi, men det gælder også en ændring på PLC'ens eget panel eller fra PLC-programmet i den tid. En PLC-genstart opdages kun, når forbindelsen faktisk blev afbrudt; ellers rettes værdien ved næste skift. Er et skift sket, mens SCADA var stoppet, anvendes det nye mål.

**Serverens ur:** ugeprogrammerne følger serverens ur. Efter en opstart venter de, til uret er synkroniseret med en tidsserver (NTP), dog højst 5 minutter (status *Venter på at serverens ur bliver synkroniseret*); et anlæg uden tidsserver kører derefter på serverens eget ur, og **Status** advarer. **Bemærk:** går det ur forkert (fx en Raspberry Pi uden batteri-ur, hvis ur står på sidste nedlukning), skriver programmerne efter det forkerte ur — sørg for en tidsserver eller et batteri-ur på anlæg med ugeprogrammer. Står uret før den installerede version (fx en Raspberry Pi uden batteri-ur og uden net), er det med sikkerhed forkert: så skriver programmerne ikke, før uret er rettet. Den automatiske oprydning af gammel trendhistorik venter på samme måde.

**Spærret fjernbetjening:** er PLC'en spærret (manuelt eller fordi den betjenes lokalt, se *PLC'er og tags › Fjernbetjening*), **springer** programmet målet over: intet skrives, og det vises ved programmet (*sprunget over*) og står i **Log**. Programmet skriver ikke det sprungne mål, når spærringen hæves — det genoptages ved **næste skift**, så der ikke kommer en samlet skrivning på én gang.

Et ugeprogram kan **slås fra** og **redigeres** uden at slettes. Et tag, der bruges af et ugeprogram, kan ikke slettes.

## Eksempel: komfort på hverdage

| Felt | Værdi |
| --- | --- |
| Tag | `Stue_Setpunkt` (register, 0–30 °C) |
| Periode 1 | Man–Fre, 06:00–22:00, værdi 21 |
| Periode 2 | Lør–Søn, 08:00–23:00, værdi 21 |
| Uden for perioderne | 17 |
| Undtagelse | Fra 20.12 til 02.01, værdi 17 |
