# Portfolio Terminal

Privat lokal webapp for aksjer, fond og ETF-er. Norske kroner som rapporteringsvaluta. Ingen eksempelbeholdninger eller fiktive priser i appen.

## Start på Mac
1. Pakk ut ZIP-filen. Flytt mappen til et sted du ønsker å beholde den, f.eks. Dokumenter.
2. Installer Python 3.10+ fra https://www.python.org/downloads/macos/ hvis du ikke allerede har det.
3. Åpne Terminal. Skriv `cd ` (med mellomrom), dra mappen `portfolio-terminal` inn i Terminal, og trykk Enter.
4. Kjør `bash START.command`. Første gang lastes yfinance og nødvendige biblioteker ned. Nettleseren åpner http://127.0.0.1:8765.
5. La Terminal stå åpen mens du bruker appen. Ctrl+C stopper appen. Neste gang kjører du samme kommando i mappen.

Alternativt kan du åpne START.command direkte hvis macOS tillater det. Ingen appkonto, API-nøkkel eller Nordnet-passord er nødvendig. Internett kreves for kursoppdatering. Lokale data bevares mellom oppstarter.

## Bruk
- Trykk Ny investering. Registrer navn, antall aksjer/andeler, type, konto og Yahoo-symbol, f.eks. `EQNR.OL`, `CLAS-B.ST`, `NOVO-B.CO` eller `AAPL`. Valuta hentes fra Yahoo.
- Finn eksakt symbol for fond og riktig andelsklasse på https://finance.yahoo.com/. Velg Manuell kurs hvis det ikke finnes. Manuelle kurser må oppdateres av deg; kursdatoen er registreringsdatoen.
- Bruk Oppdater kurser. Appen forsøker også oppdatering ved åpning (hvis siste forsøk er mer enn 15 min gammelt) og hvert 15. minutt mens siden er åpen. Yahoos kurser kan være forsinket eller være siste sluttkurs/NAV.
- Rediger eller slett beholdninger med Rediger. Konto-feltet gir mulighet til å filtrere f.eks. ASK, ordinær konto og pensjon.
- Dashboardet viser markedsverdi, allokering, dagens endring i NOK og observert verdiutvikling. Valutakurser hentes fra Yahoo (f.eks. USDNOK=X).
- **Dagens endring** deles i *kurseffekt* (kursendring målt med gårsdagens valutakurs) og *valutaeffekt* (endring i valutakurs). Summen er endringen i NOK. «ENDRING % LOKAL» er kursendringen i instrumentets egen valuta. Bare instrumenter med samme siste handelsdag summeres; ellers vises DELSUM.
- **Kjøp/salg:** Endrer du antall, husker appen antallet ved dagens start. Dagens endring regnes da bare på det du eide ved forrige sluttkurs (merket ANTALL ENDRET).
- **Datakvalitet:** Hver kurs merkes: GAMMEL (eldre enn forrige ukedag), HENTING FEILET (viser sist lagrede kurs), FX GAMMEL/FX FEILET, MANUELL n D (alder på manuell kurs, varsles etter 7 dager), SPLIT (siste 30 dager, kontroller antall) og EX-UTBYTTE (kursfallet skyldes utbytte; utbyttet vises separat og er ikke med i endringen).
- **Historikk:** Én observasjon per handelsdag (helger lager ikke egne punkter), lagret ved kursoppdatering. Feiler én ticker, lagres historikk likevel med sist kjente kurs, og punktet merkes (hul prikk). Bare hvis en beholdning mangler verdi helt, lagres ingenting, og årsaken vises. Dager der beholdningen er endret får blå ring.
- **Aksjevisning (v1.9):** Klikk en rad i beholdningstabellen for å åpne aksjen. Der ser du markedsverdi, dagens endring, kostpris, urealisert gevinst (kurs og valuta), utbytte, totalavkastning og IRR, en graf over posisjonens verdi med periodene 1U–5Å/YTD/ALLE, og alle transaksjoner. Kjøp, salg, utbytte og bonusaksjer legges inn nederst i samme vindu, og *Rediger* endrer selve beholdningen.
- **Sortering:** Klikk en kolonneoverskrift for å sortere (høy til lav), klikk igjen for lav til høy. Tomme verdier havner alltid nederst.
- **Kjøp og salg (avkastning):** Åpne aksjen og legg inn hver handel med dato, antall, kurs i aksjens valuta og kurtasje i NOK. For utenlandske aksjer hentes valutakursen for handelsdagen automatisk fra Yahoo, eller du kan skrive inn kursen fra sluttseddelen. Kostpris følger gjennomsnittsmetoden. Hvis de registrerte handlene ikke summerer til antallet i beholdningen, merkes raden DELVIS eller AVVIK, og du kan rette antallet med ett klikk.
- **Utbytte:** Velg *Utbytte* som type i aksjevisningen og skriv inn beløpet som kom inn på kontoen i NOK (etter kildeskatt). Eller trykk *Foreslå utbytte fra Yahoo*: appen finner utbyttene i perioden du har eid aksjen, regner antall eid dagen før ex-dato × utbytte per aksje × valutakurs, og du velger hvilke som skal lagres og hvor mye kildeskatt som er trukket. Utbytte endrer ikke kostprisen, men inngår i totalavkastning (urealisert + realisert + utbytte) og IRR.
- **Bonusaksjer/gratisaksjer:** Velg typen *Bonusaksjer / gratisaksjer* og legg inn antall og leveringsdato. De øker antallet uten å øke kostprisen.
- **Historisk verdi og avkastning:** Når kjøpene er registrert, regner appen ut porteføljeverdien hver handelsdag bakover i tid med kurshistorikk fra Yahoo (hentes ved første kursoppdatering hver dag og lagres i `data/price_history.json`, som kan slettes og bygges på nytt). Grafen har periodene 1U, 1M, 3M, YTD (fra 31.12 i fjor), 6M, 1Å, 2Å, 3Å, 5Å og ALLE, og den stiplede linjen viser netto investert. Periodeknappene under grafen viser tidsvektet avkastning (kjøp og salg påvirker ikke prosenten, utbytte teller som avkastning), og valgt periode viser resultat i kroner og årlig avkastning for perioder over ett år. Hold musen over grafen for verdien en bestemt dag.
- Verdiendring siden første observasjon inkluderer kjøp/salg og er IKKE investeringsavkastning. Appen registrerer ennå ikke transaksjoner, utbytte som kontantstrøm, innskudd, skatt eller kostpris.

## Nytt i v2.0
- **Nytt utseende:** mørk app-stil med stort totalbeløp, dagens endring som grønn/rød pille, ren graf og faner: Oversikt, Analyse, Utbytte og Transaksjoner. Hver beholdning har et rundt ikon med firmalogo (fra selskapets nettside via Yahoo) eller initialer. Under *Rediger* kan du skrive inn nettsiden selv, f.eks. for fond.
- **Sammenlign med Oslo Børs:** Grafen viser hva Oslo Børs hovedindeks har gjort i samme periode. Trykk *Sammenlign med Oslo Børs* for å se porteføljens tidsvektede avkastning og indeksen i prosent i samme graf.
- **Analyse:** fordeling etter aktivaklasse, type, valuta, konto, sektor og land (fra Yahoo), største posisjoner og et varmekart (størrelse = verdi, farge = endring i dag eller totalavkastning).
- **Utbytte:** mottatt per år og måned, siste 12 måneder, forventet neste 12 måneder (estimat fra Yahoo), direkteavkastning og kommende ex-datoer.
- **Transaksjoner og import:** alle transaksjoner i én liste med filter. *Importer CSV* leser transaksjonseksporten fra Nordnet (Transaksjoner og notaer → Eksporter) og lignende filer fra andre meglere. Du ser alle linjene før noe lagres, velger beholdning der appen ikke fant den, og linjer som allerede finnes er ikke valgt.

## Utvikling
- Koden er i Git. Personlige data (`data/`, backup-mapper) er utelatt via `.gitignore`.
- `bash TEST.command` kjører testene med syntetiske data.
- `bash DEMO.command` starter appen på http://127.0.0.1:8766 med en syntetisk demo-portefølje (med eksempeltransaksjoner), uten kurshenting. Dine ekte data røres ikke.
- Ikke bruk de gamle `oppdater_portfolio_v11/v12.py`-skriptene lenger; de overskriver programfilene.

## Data og sikkerhet
`data/portfolio.json` inneholder beholdninger, kurscache og historikk. Appen tar automatisk backup i `data/backups/`: én per dag (60 dager) og én før hver redigering/sletting (siste 30). Første gang v1.3 åpner en eldre datafil, lagres en permanent kopi som `pre-migration-v1.json`. Ta likevel gjerne egne kopier, f.eks. via Time Machine. Serveren lytter kun på 127.0.0.1 og er ikke laget for ekstern hosting eller flere brukere. Ingen ekstern database, tredjeparts JavaScript eller telemetri i appen. Yahoo mottar ticker-forespørsler, men ikke antall eller kontonavn. Lokal fil er ikke kryptert; bruk f.eks. FileVault.

Datakilde: yfinance, et uoffisielt bibliotek for Yahoo Finance. Se https://ranaroussi.github.io/yfinance/reference/api/yfinance.Ticker.html. Tilgjengelighet, vilkår, valutadata og fondsdekning kan endre seg. Dette er en personlig lokal app, ikke en sanntids handelsplattform. Ingen kursdata følger med. Live kursinnhenting må testes på din maskin med internettilgang.

## Mobilside uten Mac (GitHub)

Mobilsiden er en kryptert, skrivebeskyttet oversikt på GitHub Pages. GitHub henter kurser selv hver halvtime i børstiden.

1. Kjør `bash PUBLISER.command` på Macen. Første gang velger du et passord for mobilsiden og limer inn en GitHub-token
   (fine-grained, kun dette repoet, Contents og Secrets: Read and write). Passordet settes automatisk som secret `PORTFOLIO_PASSWORD`.
2. Åpne `https://skaughenrik.github.io/Portfolio-terminal/ (stor P, adressen skiller mellom store og små bokstaver)` på mobilen, skriv passordet og legg siden til på Hjem-skjermen.
3. Oppdater nå: trykk «↻ Oppdater nå» på siden og så «Run workflow» (krever innlogging på GitHub).
4. Kjør `PUBLISER.command` igjen når du har endret beholdninger eller transaksjoner i appen.

Porteføljen ligger kun kryptert i `vault/` (AES-256-GCM, nøkkel fra passordet med PBKDF2). Passordet lagres lokalt i `data/` og som GitHub-secret, aldri i koden.
