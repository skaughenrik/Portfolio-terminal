# Portfolio Terminal – CLAUDE.md

Privat, lokal webapp for oversikt over eierens aksjer, fond og ETF-er. Rapporteringsvaluta er NOK.
Opprinnelig laget med ChatGPT (v1.0 → v1.2); videreutvikles nå med Claude (v1.3+, transaksjoner fra v1.4). Videreutvikle, ikke skriv om fra bunnen.

Kommuniser med eieren på norsk (bokmål). Brukergrensesnittet er på norsk.

## Arkitektur
- `app.py` – alt på serversiden i én fil: `http.server` (ThreadingHTTPServer) på `127.0.0.1:8765`, validering, Yahoo-henting via `yfinance`, beregninger (`rows()`), historikk (`snapshot()`) og JSON-lagring.
- `static/index.html`, `static/style.css`, `static/app.js` – mørkt dashboard i app-stil (v2.0) uten tredjeparts-JS. Porteføljesummer og daglig P&L på porteføljenivå regnes ut i `app.js` (`render()`).
- `data/portfolio.json` – PRODUKSJONSDATABASEN: `holdings`, `quotes` (kurscache, ~1 mnd daglige sluttkurser), `fx` (`<VAL>NOK=X`), `history` (én observasjon per dag, Oslo-tid), `last_refresh`, `errors`.
- `START.command` – lager `.venv`, installerer `requirements.txt` (yfinance låst til testet versjon), starter `app.py`.
- `DEMO.command` – syntetisk demo-portefølje på port 8766. `TEST.command` – kjører `tests/` (unittest, syntetiske data).
- `data/backups/` – automatisk backup: `daily-*.json` (60), `event-*.json` før redigering/sletting (30), `pre-migration-v*.json` (permanent).
- `schema_version` i datafilen (nå 3; v3 la til `transactions`). `migrate()` i `app.py` er kun additiv og idempotent.
- API: `GET /api/state`, `POST /api/refresh`, `POST /api/holding` (ny/rediger), `POST /api/delete`. POST krever `Content-Type: application/json` og same-origin.
- Miljøvariabler: `PORTFOLIO_DATA` (sti til datafil), `PORTFOLIO_PORT`, `PORTFOLIO_NO_BROWSER`.

## Start og test (macOS)
```bash
cd ~/Downloads/portfolio-terminal   # nåværende plassering
bash START.command                  # ekte data, http://127.0.0.1:8765
bash TEST.command                   # tester, syntetiske data
bash DEMO.command                   # demo, http://127.0.0.1:8766
```
Kjør testene etter hver endring. Nye beregninger skal ha tester i `tests/test_portfolio.py` med håndregnet fasit.

## Absolutte regler
1. `data/portfolio.json` skal aldri overskrives, slettes eller migreres uten at det først er tatt en tidsstemplet kopi, og aldri uten eierens godkjenning.
2. Utvikling og testing skjer ALLTID mot syntetiske data: `PORTFOLIO_DATA=/tmp/pt-test.json PORTFOLIO_PORT=8766 PORTFOLIO_NO_BROWSER=1 python app.py`. Ekte beholdninger skal aldri inn i tester, fixtures, commits eller logger.
3. Git: `data/`, `backup-*/`, `.venv/`, `*.json`-data, `*.xlsx`, og andre personlige finansfiler skal være i `.gitignore`.
4. Bevar kompatibilitet med eksisterende datafil. Skjemaendringer krever `schema_version`, en idempotent migrering og backup før migrering.
5. Finansiell korrekthet går foran visuelle effekter. Hver ny beregning skal ha en test med håndregnet forventet svar.
6. Hold priseffekt, valutaeffekt og effekt av transaksjoner/beholdningsendringer adskilt og tydelig merket.
7. Manglende eller gamle data skal håndteres eksplisitt: vis dato/alder, merk delsummer, og la aldri en gammel kurs se ut som dagens.
8. Design (fra v2.0): mørk, luftig app-stil inspirert av moderne porteføljeapper: svart bakgrunn, runde kort, store tall, grønt/rødt for opp/ned, faner Oversikt/Analyse/Transaksjoner, runde ikoner med firmalogo. Ikke bruk andre appers navn, logo eller merkevare. Datastatus-merkelapper skal alltid vises.
9. Appen skal fortsatt være enkel å starte på macOS (`START.command`), uten ekstern database, konto eller API-nøkkel.

## Beregningsdefinisjoner (v1.3)
- Verdi NOK = antall × siste kurs × siste FX. Minor-valuta (GBp, ZAc, ILA) skaleres til hovedvaluta. Yahoo `Close` med `auto_adjust=False` er splittjustert, ikke utbyttejustert.
- Daglig P&L per instrument (NOK), mellom de to siste handelsdagene t−1 og t i Yahoo-serien, med FX på samme datoer (eller siste før, merket «estimert FX*»):
  - priseffekt = antall × (kurs₁ − kurs₀) × FX₀
  - valutaeffekt = antall × kurs₁ × (FX₁ − FX₀)
  - total = priseffekt + valutaeffekt = antall × kurs₁ × FX₁ − antall × kurs₀ × FX₀
- Antall: hvis antallet er endret (`qty_change.date` ≥ t), brukes `qty_change.start_quantity` (antall ved dagens start), så kjøp/salg ikke blir P&L.
- Ex-utbytte mellom t−1 og t: vises som `dividend_nok`, er IKKE lagt til P&L.
- Porteføljenivå (i `app.js`): Σ P&L / Σ grunnlag, kun instrumenter med samme siste handelsdag; ellers DELSUM.
- Datastatus per rad: `fresh` / `stale` (kursdato < forrige ukedag) / `manual` / `manual_stale` (> 7 dager) / `missing`, pluss flagg `fetch_failed`, `fx_missing`, `fx_stale`, `fx_fetch_failed`, `split`, `ex_dividend`, `quantity_changed`, `new_today`.
- Historikk: punktdato = siste handelsdag i kursdataene (ikke kalenderdag). Lagres kun ved kursoppdatering. Feilende tickere bruker sist lagrede kurs og telles i `stale`. Mangler en beholdning verdi helt, lagres ingenting og `snapshot_note` forklarer hvorfor. `holdings_changed` markerer dager med endret beholdning.
- «Verdiendring siden første observasjon» inkluderer kjøp/salg og er ikke avkastning.
- Transaksjoner (`transactions`: holding_id, type buy/sell, date, quantity, price i instrumentvaluta, currency, fx_rate NOK, fx_source, fee_nok). Beholdningens `quantity` er fortsatt fasit for verdi; transaksjoner brukes til kostpris/avkastning, og `covered` sier om de summerer til beholdningen.
  - Gjennomsnittsmetoden: kostpris NOK = Σ antall × kurs × FX + kurtasje; salg tar forholdsmessig kost; realisert = proveny − kurtasje − andel kost.
  - Urealisert = verdi − kostpris = kursgevinst + valutagevinst − kurtasje, der kursgevinst = antall × (kurs − snittkurs) × snitt-FX og valutagevinst = antall × kurs × (FX nå − snitt-FX).
  - Utbytte (`type: dividend`, `amount_nok` netto mottatt = fasit, `tax_nok` info): positiv kontantstrøm, endrer ikke kostpris. Totalavkastning = urealisert + realisert + utbytte, % av investert (sum kjøp inkl. kurtasje). Forslag (`suggest_dividends`): Yahoo-utbytte per aksje × antall eid dagen før ex-dato × FX på ex-dato; hopper over ex-datoer der et utbytte er registrert samme dag eller innen 45 dager etter.
  - Bonusaksjer/gratisaksjer (`type: bonus`): øker antall uten kostnad og uten kontantstrøm (snittkurs ned).
  - Kjøp/salg uten kurs (`price: null`, kun Yahoo-beholdninger): sluttkurs for handelsdagen (eller siste før) hentes fra Yahoo ved lagring eller neste kursoppdatering (`resolve_pending`), lagres med `price_source: 'Yahoo sluttkurs'` og `price_date`. Valutakurs hentes på samme måte. Til da viser raden «venter på Yahoo».
  - IRR (`xirr`) på kontantstrømmer + dagens verdi, kun når første kjøp er ≥ 1 år gammelt (ellers misvisende annualisering).

## Historisk porteføljeverdi (v1.8)
- `data/price_history.json`: cache med daglige sluttkurser/FX fra Yahoo fra første transaksjon (ikke produksjonsdata, bygges på nytt i `refresh()` når `cache_stale`: daglig eller når nye symboler/datoer trengs).
- `portfolio_series`: ukedager fra første transaksjon; antall per beholdning fra transaksjonene; kurs = siste ≤ dato (cache + live quotes, transaksjonskurs som anker hvis markedsdata mangler → `estimated`). Beholdninger uten transaksjoner er utelatt (`excluded`).
- `period_returns`: TWR med daglig Modified Dietz, kjøp ved dagens start, salg/utbytte ved slutt. `flow` = kjøp − salg − utbytte. Resultat NOK = slutt − start − sum flow. Perioder lenger enn porteføljen merkes `partial` (start fra 0).

## Brukergrensesnitt (v1.9)
- Hovedtabell (`COLS` i app.js): instrument, kurs, i dag %, i dag NOK, verdi, vekt, gevinst NOK, avkastning %, årlig IRR. Alle kolonner sorterbare (`sortKey`/`sortDir`), tomme verdier nederst. Ingen konto- eller knappekolonne: radklikk åpner aksjevisningen (`openDetail`).
- Aksjevisning (`#txDialog`): KPI-er fra `h.perf`, graf og perioder fra `POST /api/holding/detail {id}` (= `history_view(only=id)`), transaksjonsliste og skjema for kjøp/salg/utbytte/bonus. Rediger-knappen åpner beholdningsdialogen.
- YTD = TWR fra fjorårets siste dag (`f'{year-1}-12-31'`, siste punkt ≤ den datoen).

## Kjente begrensninger
Se teknisk vurdering i prosjektet. Viktigst: Splitter oppdages og varsles, men antall må justeres manuelt. Helligdager er ikke kjent (kan gi falsk GAMMEL dagen etter en helligdag). Appen ligger fortsatt i Downloads.

## v2.0: ny stil, analyse og indeks
- Faner: Oversikt (verdi, graf, beholdninger), Analyse (aktivaklasse, type, valuta, konto, sektor, land, største posisjoner, varmekart), Transaksjoner (alle transaksjoner, filter og søk).
- `data/meta_cache.json` (cache, ikke produksjonsdata): sektor, land og nettside per Yahoo-symbol (`refresh_meta`, fornyes etter 30 dager, feil prøves igjen etter 7). `h.meta` i state. Beholdningsfeltet `website` (valgfritt) går foran Yahoo-nettsiden.
- Logo: favicon-tjeneste (Google s2) på domenet; faller tilbake til initialer. Nettleseren sender bare domenet, aldri antall eller verdi.
- Indeks: Oslo Børs (`BENCHMARK_SYMBOLS`, første som virker av OSEBX.OL, ^OSEAX, OBX.OL; `PORTFOLIO_BENCHMARK` overstyrer), lagret i price_history under `__benchmark__`. `history_view` gir `benchmark.periods` (sluttkurs ≤ fra-dato til ≤ til-dato) og `levels`, og hvert punkt får `idx` (kumulativ TWR, `twr_index`). «Sammenlign» viser begge i prosent fra periodens start.
- CSV-import (`import_preview`/`import_save`, `POST /api/import/preview {data: base64}` og `/api/import/save {items}`): Nordnet-eksport (UTF-16, tabulator) og lignende CSV (skilletegn og overskrifter gjenkjennes). Kjøp/salg/utbytte; kildeskatt-linjer trekkes fra utbytte samme dag; makulerte linjer hoppes over. Beholdning finnes på ISIN, så navn; eieren velger resten. FX = (|beløp| ∓ kurtasje) / (antall × kurs) når beløpet er i NOK, ellers vekslingskurs (eller 1/vekslingskurs, det som ligger nærmest dagens kurs). Duplikater (samme `import_id`, eller samme beholdning/type/dato/antall) er ikke valgt. Lagring er alt eller ingenting, med backup, og ISIN lagres på beholdningen.
- Utbytte-fanen (`dividend_summary` i state som `dividends`): mottatt per år/måned og siste 12 mnd fra utbyttetransaksjonene (netto). Forventet neste 12 mnd = antall × Yahoo `dividendRate` × dagens FX (brutto estimat, utelatt hvis utbyttevaluta ≠ kursvaluta); direkteavkastning = forventet / verdi for de samme beholdningene. Kommende ex-datoer fra Yahoo `exDividendDate` (meta, inntil 30 dager gammel).
