"""Portfolio Terminal: privat, lokal porteføljeoversikt. Start med `python app.py`.

Datafilen (data/portfolio.json) er produksjonsdatabasen. Den tas automatisk backup av
før endringer (se backup()). Test alltid med PORTFOLIO_DATA pekende til en syntetisk fil.
"""
import http.cookies, json, math, os, re, shutil, threading, time, uuid, webbrowser
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

VERSION = '2.0'
SCHEMA_VERSION = 3
ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get('PORTFOLIO_DATA', ROOT / 'data' / 'portfolio.json'))
BACKUPS = DATA.parent / 'backups'
PRICE_CACHE = DATA.parent / 'price_history.json'   # kan alltid bygges på nytt fra Yahoo; ikke produksjonsdata
META_CACHE = DATA.parent / 'meta_cache.json'       # sektor, land og nettside (logo) fra Yahoo; cache, ikke produksjonsdata
# Indeks for sammenligning: Oslo Børs hovedindeks. Første symbol Yahoo svarer på, brukes.
BENCHMARK_SYMBOLS = [x for x in os.environ.get('PORTFOLIO_BENCHMARK', 'OSEBX.OL,^OSEAX,OBX.OL').split(',') if x]
BENCHMARK_KEY = '__benchmark__'
BENCHMARK_NAME = 'Oslo Børs'
PORT = int(os.environ.get('PORTFOLIO_PORT', '8765'))
LOCK = threading.RLock()
REFRESH_LOCK = threading.Lock()
TZ = ZoneInfo('Europe/Oslo')

KEEP_DAILY_BACKUPS = 60      # én backup per dag (tilstanden før første skriving den dagen)
KEEP_EVENT_BACKUPS = 30      # backup før redigering/sletting/migrering
MANUAL_STALE_DAYS = 7        # manuelle kurser eldre enn dette merkes som gamle
FETCH_ATTEMPTS = 3


# ---------------------------------------------------------------- tid

def now():
    return datetime.now(TZ).isoformat(timespec='seconds')

def today():
    return now()[:10]

def prev_weekday(day):
    """Siste ukedag (man–fre) før `day` (ISO-dato). Helligdager er ikke kjent."""
    d = date.fromisoformat(day) - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()

def days_between(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


# ---------------------------------------------------------------- lagring

def empty_state():
    return {'schema_version': SCHEMA_VERSION, 'holdings': [], 'quotes': {}, 'fx': {}, 'history': [],
            'transactions': [], 'last_refresh': None, 'errors': [], 'snapshot_note': None}

def migrate(s):
    """Idempotent, kun additiv migrering. Eksisterende felt endres aldri."""
    if s.get('schema_version', 1) < SCHEMA_VERSION and DATA.exists():
        # Permanent kopi av den opprinnelige filen før første lagring i nytt format. Slettes aldri.
        BACKUPS.mkdir(parents=True, exist_ok=True)
        keep = BACKUPS / f'pre-migration-v{s.get("schema_version", 1)}.json'
        if not keep.exists():
            shutil.copy2(DATA, keep)
    for k, v in empty_state().items():
        if k != 'schema_version':
            s.setdefault(k, v)
    s['schema_version'] = max(s.get('schema_version', 1), SCHEMA_VERSION)
    return s

def load():
    if DATA.exists():
        return migrate(json.loads(DATA.read_text(encoding='utf-8')))
    return empty_state()

def _prune(pattern, keep):
    files = sorted(BACKUPS.glob(pattern))
    for f in files[:-keep] if keep else files:
        try:
            f.unlink()
        except OSError:
            pass  # f.eks. når sletting ikke er tillatt; backup er viktigere enn opprydding

def backup(reason=None):
    """Kopier datafilen før den endres. Daglig backup alltid; hendelsesbackup ved `reason`."""
    if not DATA.exists():
        return None
    BACKUPS.mkdir(parents=True, exist_ok=True)
    daily = BACKUPS / f'daily-{today()}.json'
    if not daily.exists():
        shutil.copy2(DATA, daily)
        _prune('daily-*.json', KEEP_DAILY_BACKUPS)
    if reason:
        stamp = datetime.now(TZ).strftime('%Y%m%d-%H%M%S-%f')
        target = BACKUPS / f'event-{stamp}-{re.sub("[^a-z0-9-]", "", reason)}.json'
        shutil.copy2(DATA, target)
        _prune('event-*.json', KEEP_EVENT_BACKUPS)
        return target
    return daily

def save(s, reason=None):
    backup(reason)
    DATA.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(json.dumps(s, ensure_ascii=False, indent=2, allow_nan=False))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(DATA)


# ---------------------------------------------------------------- validering

def number(v, field, optional=False):
    if optional and (v is None or v == ''):
        return None
    try:
        n = float(v)
    except (ValueError, TypeError):
        raise ValueError(f'Ugyldig {field}')
    if not math.isfinite(n) or n <= 0 or n > 1e15:
        raise ValueError(f'Ugyldig {field}: må være positivt')
    return n

def validate(b):
    name = str(b.get('name', '')).strip()[:100]
    symbol = str(b.get('symbol', '')).strip().upper()
    mode = b.get('mode', 'yahoo')
    if not name:
        raise ValueError('Oppgi navn')
    if mode not in ('yahoo', 'manual'):
        raise ValueError('Ugyldig kurskilde')
    if mode == 'yahoo' and not re.fullmatch(r'[A-Z0-9.^=\-]{1,40}', symbol):
        raise ValueError('Oppgi gyldig Yahoo-symbol')
    currency = str(b.get('currency', 'NOK')).upper().strip()
    if not re.fullmatch('[A-Z]{3}', currency):
        raise ValueError('Oppgi valutakode, f.eks. NOK')
    typ = b.get('type', 'Aksje')
    if typ not in ('Aksje', 'Fond', 'ETF'):
        raise ValueError('Ugyldig type')
    return {'name': name, 'symbol': symbol[:40], 'mode': mode, 'currency': currency, 'type': typ,
            'account': str(b.get('account', '')).strip()[:60] or 'Standard',
            'quantity': number(b.get('quantity'), 'antall'),
            'manual_price': number(b.get('manual_price'), 'kurs', True) if mode == 'manual' else None}


# ---------------------------------------------------------------- Yahoo Finance

MINOR_UNITS = {'GBp': ('GBP', .01), 'GBX': ('GBP', .01), 'ZAc': ('ZAR', .01), 'ZAC': ('ZAR', .01),
               'ILA': ('ILS', .01), 'ILa': ('ILS', .01)}

def parse_history(hist, currency, fetched):
    """Gjør en yfinance-DataFrame (daglige stolper) om til lagringsformatet. Testbar uten nett."""
    factor = 1
    if currency in MINOR_UNITS:
        currency, factor = MINOR_UNITS[currency]
    currency = currency.upper()
    points, dividends, splits = [], [], []
    for d, row in hist.iterrows():
        day = d.date().isoformat()
        p = row.get('Close')
        if p is not None and math.isfinite(float(p)) and float(p) > 0:
            points.append({'date': day, 'price': float(p) * factor})
        div = row.get('Dividends', 0) or 0
        if math.isfinite(float(div)) and float(div) > 0:
            dividends.append({'date': day, 'amount': float(div) * factor})
        spl = row.get('Stock Splits', 0) or 0
        if math.isfinite(float(spl)) and float(spl) > 0:
            splits.append({'date': day, 'ratio': float(spl)})
    if not points:
        raise ValueError('Ingen gyldig kurs')
    return {'price': points[-1]['price'], 'date': points[-1]['date'], 'currency': currency,
            'previous': points[-2] if len(points) > 1 else None, 'points': points,
            'dividends': dividends, 'splits': splits, 'fetched': fetched}

def yahoo_quote(symbol):
    import yfinance as yf
    t = yf.Ticker(symbol)
    kw = dict(period='1mo', interval='1d', auto_adjust=False, actions=True, timeout=12)
    debug = getattr(getattr(yf, 'config', None), 'debug', None)
    if debug is not None and hasattr(debug, 'hide_exceptions'):
        debug.hide_exceptions = False      # yfinance ≥1.x: feil skal kastes, ikke gi tom tabell
    else:
        kw['raise_errors'] = True          # eldre yfinance
    # Close fra Yahoo er splittjustert, men ikke utbyttejustert (auto_adjust=False).
    hist = t.history(**kw)
    if hist is None or hist.empty or hist['Close'].dropna().empty:
        raise ValueError('Ingen kursdata')
    meta = t.get_history_metadata() or {}
    currency = meta.get('currency')
    if not currency:
        raise ValueError('Valuta mangler i Yahoo-data')
    intraday = {}
    try:   # timesdata siste 5 dager: viser hvilke handelsdager som finnes, og tetter hull i dagsserien
        hh = t.history(period='5d', interval='60m', auto_adjust=False, timeout=12)
        if hh is not None and not hh.empty:
            closes = hh['Close'].dropna()
            intraday = {d.isoformat(): float(v) for d, v in closes.groupby(closes.index.date).last().items() if float(v) > 0}
    except Exception:
        pass
    return fill_from_meta(parse_history(hist, currency, now()), meta, intraday)

def fill_from_meta(q, meta, intraday=None):
    """Yahoo mangler av og til sluttkursen for en handelsdag i dagsserien (raden er tom eller borte).
    Hullene tettes i denne rekkefølgen, og datoene merkes i q['filled']:
      1. siste kurs (regularMarketPrice) på datoen til regularMarketTime,
      2. previousClose = offisiell sluttkurs dagen før, på forrige handelsdag (ifølge timesdataene),
      3. siste timekurs for andre manglende handelsdager (kan avvike litt fra sluttauksjonen).
    Dager som allerede har en sluttkurs i dagsserien endres aldri."""
    factor = MINOR_UNITS[meta['currency']][1] if meta.get('currency') in MINOR_UNITS else 1
    pts = {p['date']: p['price'] for p in q['points']}
    filled = {}
    limit = today()

    def num(v):
        try:
            v = float(v)
            return v * factor if math.isfinite(v) and v > 0 else None
        except (TypeError, ValueError):
            return None
    mday = None
    try:
        when = meta.get('regularMarketTime')
        if hasattr(when, 'timestamp'):
            when = when.timestamp()
        if when is not None:
            tz = ZoneInfo(meta.get('exchangeTimezoneName') or 'Europe/Oslo')
            mday = datetime.fromtimestamp(float(when), tz).date().isoformat()
    except (TypeError, ValueError, KeyError):
        mday = None
    price, prev_close = num(meta.get('regularMarketPrice')), num(meta.get('previousClose'))
    if mday and mday <= limit and price and mday not in pts:
        filled[mday] = price
    if mday and prev_close:
        days = sorted(d for d in set(intraday or {}) | set(pts) | set(filled) if d < mday)
        if days and days[-1] not in pts:
            filled[days[-1]] = prev_close
    for d, v in (intraday or {}).items():
        if d <= limit and d not in pts and d not in filled:
            filled[d] = v * factor
    if not filled:
        return q
    pts.update(filled)
    points = [{'date': d, 'price': pts[d]} for d in sorted(pts)]
    return {**q, 'price': points[-1]['price'], 'date': points[-1]['date'],
            'previous': points[-2] if len(points) > 1 else None, 'points': points,
            'filled': sorted(filled), 'price_source': 'Yahoo (hull i dagsserien tettet)'}

def yahoo_fx_on(currency, day):
    """NOK per enhet `currency` på `day` (sluttkurs samme dag, ellers siste før). Returnerer (kurs, dato)."""
    import yfinance as yf
    d = date.fromisoformat(day)
    hist = yf.Ticker(f'{currency}NOK=X').history(
        start=(d - timedelta(days=10)).isoformat(), end=(d + timedelta(days=1)).isoformat(),
        interval='1d', auto_adjust=False, actions=False, timeout=12)
    pts = [(i.date().isoformat(), float(p)) for i, p in hist['Close'].dropna().items()
           if i.date().isoformat() <= day and float(p) > 0] if hist is not None and not hist.empty else []
    if not pts:
        raise ValueError(f'Fant ingen {currency}NOK-kurs rundt {day}. Oppgi valutakursen manuelt.')
    return pts[-1][1], pts[-1][0]

def yahoo_close_on(symbol, day):
    """Sluttkurs (instrumentvaluta) på `day`, eller siste handelsdag før. Returnerer (kurs, dato, valuta)."""
    import yfinance as yf
    d = date.fromisoformat(day)
    t = yf.Ticker(symbol)
    hist = t.history(start=(d - timedelta(days=10)).isoformat(), end=(d + timedelta(days=1)).isoformat(),
                     interval='1d', auto_adjust=False, actions=False, timeout=12)
    currency = (t.get_history_metadata() or {}).get('currency') or 'NOK'
    factor = 1
    if currency in MINOR_UNITS:
        currency, factor = MINOR_UNITS[currency]
    pts = [(i.date().isoformat(), float(p) * factor) for i, p in hist['Close'].dropna().items()
           if i.date().isoformat() <= day and float(p) > 0] if hist is not None and not hist.empty else []
    if not pts:
        raise ValueError(f'Fant ingen sluttkurs for {symbol} rundt {day}')
    return pts[-1][1], pts[-1][0], currency.upper()

def yahoo_search(query):
    import yfinance as yf
    return [{'symbol': q.get('symbol'), 'name': q.get('longname') or q.get('shortname') or ''}
            for q in (yf.Search(query, max_results=10, news_count=0).quotes or []) if q.get('symbol')]

FUND_MATCH_PCT = 4.0   # Yahoo-kurs må ligge innenfor ±4 % av dagens manuelle kurs for å foreslås

def find_fund_symbols(s, search=None, close=None, day=None):
    """Søk Yahoo etter symbol for fond med manuell kurs (ISIN først, så navn).
    En kandidat foreslås bare når valuta stemmer og siste kurs ligger nær den manuelle kursen,
    så feil andelsklasse ikke tas i bruk ved et uhell."""
    search, close, day = search or yahoo_search, close or yahoo_close_on, day or today()
    def one(h):
        seen, cands = set(), []
        for q in [h.get('isin'), h['name']]:
            if not q:
                continue
            try:
                hits = search(q)
            except Exception:
                hits = []
            for c in hits:
                if c['symbol'] in seen:
                    continue
                seen.add(c['symbol'])
                try:
                    price, pdate, ccy = close(c['symbol'], day)
                except Exception:
                    continue
                if ccy != h['currency']:
                    continue
                diff = (price / h['manual_price'] - 1) * 100
                cands.append({'symbol': c['symbol'], 'name': c['name'], 'price': price, 'date': pdate, 'diff_pct': diff})
        cands.sort(key=lambda c: abs(c['diff_pct']))
        best = cands[0] if cands and abs(cands[0]['diff_pct']) <= FUND_MATCH_PCT else None
        return {'id': h['id'], 'name': h['name'], 'manual_price': h['manual_price'], 'manual_date': h.get('manual_date'),
                'best': best, 'candidates': cands[:5]}
    todo = [h for h in s['holdings'] if h['mode'] == 'manual' and h.get('manual_price')]
    with ThreadPoolExecutor(max_workers=6) as ex:
        return list(ex.map(one, todo))

def apply_fund_symbols(s, items):
    ids = {h['id']: h for h in s['holdings']}
    n = 0
    for it in items:
        h = ids.get(it.get('id'))
        sym = str(it.get('symbol') or '').strip()
        if not h or not sym or h['mode'] != 'manual':
            raise ValueError('Ugyldig valg')
        upsert_holding(s, {**h, 'mode': 'yahoo', 'symbol': sym})
        n += 1
    return n

def fill_from_yahoo(s, t, close_fetch=None, fx_fetch=None):
    """Fyll inn manglende kurs og/eller valutakurs på en transaksjon. Endrer `t`; kaster ved feil."""
    close_fetch = close_fetch or yahoo_close_on
    fx_fetch = fx_fetch or yahoo_fx_on
    if t.get('price') is None and t['type'] in ('buy', 'sell'):
        h = next(x for x in s['holdings'] if x['id'] == t['holding_id'])
        price, pdate, ccy = close_fetch(h['symbol'], t['date'])
        if ccy != t['currency']:
            raise ValueError(f'Yahoo oppgir {ccy}, transaksjonen er i {t["currency"]}')
        t['price'], t['price_date'], t['price_source'] = price, pdate, 'Yahoo sluttkurs'
    if t['type'] in ('buy', 'sell') and not t.get('fx_rate') and t['currency'] != 'NOK':
        t['fx_rate'], t['fx_date'] = fx_fetch(t['currency'], t['date'])
        t['fx_source'] = 'Yahoo'
    return t

def resolve_pending(s, close_fetch=None, fx_fetch=None):
    """Hent sluttkurs/valutakurs for ventende transaksjoner. Returnerer (oppdaterte, feil). Uten lås: nettverk."""
    done, errors = {}, []
    for t in s.get('transactions', []):
        if t['type'] in ('buy', 'sell') and (t.get('price') is None or (not t.get('fx_rate') and t['currency'] != 'NOK')):
            try:
                done[t['id']] = fill_from_yahoo(s, dict(t), close_fetch, fx_fetch)
            except Exception as e:
                errors.append(f'Transaksjon {t["date"]}: {str(e)[:160]}')
    return done, errors

def with_retry(fetch, key, attempts=FETCH_ATTEMPTS, pause=1.5):
    last = None
    for i in range(attempts):
        try:
            return fetch(key)
        except Exception as e:  # nettverk, rate limit, tomme svar
            last = e
            if i < attempts - 1:
                time.sleep(pause * (i + 1))
    raise last


# ---------------------------------------------------------------- beregninger

def point_on(q, day):
    """Siste observasjon på eller før `day`."""
    pts = [x for x in (q or {}).get('points', []) if x['date'] <= day]
    return max(pts, key=lambda x: x['date']) if pts else None

def rows(s, day=None):
    day = day or today()
    expected = prev_weekday(day)          # en kurs eldre enn dette er gammel
    failed = {e.split(':', 1)[0] for e in s.get('errors', [])}
    out = []
    for h in s['holdings']:
        yahoo = h['mode'] == 'yahoo'
        q = s['quotes'].get(h['symbol']) if yahoo else None
        c = q['currency'] if q else h['currency']
        p = q['price'] if q else (h.get('manual_price') if not yahoo else None)
        fxq = s['fx'].get(c) if c != 'NOK' else None
        rate = 1 if c == 'NOK' else (fxq['price'] if fxq else None)
        value = h['quantity'] * p * rate if p is not None and rate is not None else None
        price_date = q['date'] if q else (h.get('manual_date') if not yahoo else None)
        prev = q.get('previous') if q else None
        flags = []

        # Datastatus: eksplisitt om kurs/valuta er fersk, gammel, manuell eller mangler.
        if p is None:
            status = 'missing'
        elif not yahoo:
            status = 'manual_stale' if not price_date or days_between(price_date, day) > MANUAL_STALE_DAYS else 'manual'
        elif price_date < expected:
            status = 'stale'
        else:
            status = 'fresh'
        if yahoo and h['symbol'] in failed:
            flags.append('fetch_failed')
        if c != 'NOK':
            if not fxq:
                flags.append('fx_missing')
            elif fxq['date'] < expected:
                flags.append('fx_stale')
            if f'{c}NOK=X' in failed:
                flags.append('fx_fetch_failed')

        # «I dag» måles fra midnatt (Oslo-tid): referansen er siste sluttkurs og valutakurs datert før i dag.
        # Før børsen åpner er kursendringen derfor 0, og bare valutaendring siden midnatt slår ut.
        # Total = priseffekt + valutaeffekt:
        #   pris   = antall × (kurs₁ − kurs₀) × FX₀
        #   valuta = antall × kurs₁ × (FX₁ − FX₀)
        # der kurs₀/FX₀ = siste før i dag, kurs₁ = dagens kurs (eller kurs₀ hvis ingen handel i dag), FX₁ = siste FX.
        midnight = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        ref = point_on(q, midnight) if q else None
        traded = bool(q and ref and q['date'] == day)
        p1 = p if traded else (ref['price'] if ref else None)
        change = (p1 / ref['price'] - 1) * 100 if ref and p1 else None

        daily = {'daily_base': None, 'daily_pnl': None, 'daily_price': None, 'daily_fx': None,
                 'daily_pct': None, 'daily_date': None, 'daily_ref_date': None, 'daily_traded': traded,
                 'daily_fx_estimate': False, 'daily_quantity': None, 'dividend_nok': None}
        if ref and p1:
            if c == 'NOK':
                f0 = f1 = {'date': day, 'price': 1}
            else:
                f0 = point_on(fxq, midnight)
                f1 = {'date': fxq['date'], 'price': fxq['price']} if fxq and fxq['date'] == day else f0
            if f0 and f1:
                qty = h['quantity']
                qc = h.get('qty_change')
                if qc and qc['date'] >= day:
                    # Antallet er endret i dag: P&L gjelder kun det som var eid ved midnatt.
                    qty = qc['start_quantity']
                    flags.append('quantity_changed')
                base = qty * ref['price'] * f0['price']
                pnl = qty * p1 * f1['price'] - base
                daily.update(daily_base=base, daily_pnl=pnl,
                             daily_price=qty * (p1 - ref['price']) * f0['price'],
                             daily_fx=qty * p1 * (f1['price'] - f0['price']),
                             daily_pct=pnl / base * 100 if base else None,
                             daily_date=day, daily_ref_date=ref['date'], daily_quantity=qty,
                             # FX₀ eldre enn referansekursen, eller kurs handlet i dag uten dagens FX
                             daily_fx_estimate=c != 'NOK' and (f0['date'] < ref['date'] or (traded and f1['date'] != day)))
                divs = [d for d in q.get('dividends', []) if ref['date'] < d['date'] <= day] if traded else []
                if divs:
                    daily['dividend_nok'] = qty * sum(d['amount'] for d in divs) * f1['price']
                    flags.append('ex_dividend')
        if q:
            recent = [x for x in q.get('splits', []) if days_between(x['date'], day) <= 30]
            if recent:
                flags.append('split')
        created = h.get('created')
        if created and created == day:
            flags.append('new_today')

        out.append({**h, **daily, 'currency': c, 'price': p, 'rate': rate, 'value': value,
                    'change': change, 'date': price_date, 'previous_date': prev['date'] if prev else None,
                    'fx_date': fxq['date'] if fxq else None, 'fetched': q.get('fetched') if q else None,
                    'status': status, 'flags': flags,
                    'splits': q.get('splits', []) if q else [],
                    'manual_age': days_between(price_date, day) if not yahoo and price_date else None})
    return out

def snapshot(s, day=None):
    """Lagre dagens porteføljeverdi i historikken.

    Datoen er siste handelsdag i kursdataene (ikke kalenderdagen), så helger lager ikke egne punkter.
    Gamle kurser (f.eks. når én ticker feiler) brukes, men punktet merkes med antall gamle.
    Mangler en beholdning verdi helt, lagres ikke noe, og årsaken legges i snapshot_note.
    """
    day = day or today()
    r = rows(s, day)
    if not r:
        s['snapshot_note'] = None
        return None
    missing = [x['name'] for x in r if x['value'] is None]
    if missing:
        s['snapshot_note'] = 'Historikk ikke lagret: mangler verdi for ' + ', '.join(missing)
        return None
    dates = [x['date'] for x in r if x['mode'] == 'yahoo' and x['date']]
    point_date = min(max(dates), day) if dates else day
    total = sum(x['value'] for x in r)
    accounts = {}
    for x in r:
        accounts[x['account']] = accounts.get(x['account'], 0) + x['value']
    stale = [x['name'] for x in r if x['status'] in ('stale', 'manual_stale')
             or {'fx_stale', 'fx_fetch_failed', 'fetch_failed'} & set(x['flags'])]
    changed = any((x.get('qty_change') or {}).get('date', '') >= point_date or x.get('created', '') >= point_date
                  for x in r)
    point = {'date': point_date, 'value': total, 'accounts': accounts, 'recorded': now(),
             'positions': len(r), 'stale': len(stale), 'holdings_changed': changed}
    s['history'] = sorted([p for p in s['history'] if p['date'] != point_date] + [point], key=lambda p: p['date'])
    s['snapshot_note'] = ('Historikk lagret med gamle kurser for: ' + ', '.join(stale)) if stale else None
    return point

def state(s):
    r = rows(s)
    meta = load_meta()
    for x in r:
        x['meta'] = holding_meta(x, meta)
    perf = performance(s, r)
    return {'version': VERSION, 'dividends': dividend_summary(s, r), 'daily_date': today(), 'expected_date': prev_weekday(today()),
            'holdings': r, 'performance': perf, 'transactions': s.get('transactions', []),
            'reconstructed': history_view(s),
            'history': s['history'], 'last_refresh': s['last_refresh'],
            'errors': s['errors'], 'snapshot_note': s.get('snapshot_note')}

OFFLINE = bool(os.environ.get('PORTFOLIO_OFFLINE'))   # demo: ingen kall til Yahoo

def keep_newest(old, new):
    """Yahoo leverer av og til en serie som mangler siste handelsdag (f.eks. rundt midnatt).
    Da beholdes de nyere sluttkursene vi allerede har, i stedet for å gå tilbake i tid."""
    if not old or not old.get('points') or old['date'] <= new['date'] or old.get('currency') != new.get('currency'):
        return new
    later = [p for p in old['points'] if p['date'] > new['date']]
    pts = new['points'] + later
    keep = lambda xs, key: xs + [x for x in old.get(key, []) if x['date'] > new['date']]
    return {**new, 'price': pts[-1]['price'], 'date': pts[-1]['date'], 'previous': pts[-2] if len(pts) > 1 else None,
            'points': pts, 'dividends': keep(new.get('dividends', []), 'dividends'),
            'splits': keep(new.get('splits', []), 'splits'), 'kept_newer': True}

def refresh(fetch=yahoo_quote, retry=True):
    if OFFLINE and fetch is yahoo_quote:
        with LOCK:
            return state(load())
    if not REFRESH_LOCK.acquire(blocking=False):
        raise ValueError('Kursoppdatering pågår allerede')
    try:
        with LOCK:
            start = load()

        def get(key):
            try:
                return key, (with_retry(fetch, key) if retry else fetch(key)), None
            except Exception as e:
                return key, None, str(e)[:240] or 'Kurs utilgjengelig'

        symbols = sorted({h['symbol'] for h in start['holdings'] if h['mode'] == 'yahoo'})
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(get, symbols))
        quotes = {k: v for k, v, e in results if v}
        errors = [f'{k}: {e}' for k, v, e in results if e]
        ccy = {(quotes.get(h['symbol']) or start['quotes'].get(h['symbol']) or {}).get('currency', h['currency'])
               if h['mode'] == 'yahoo' else h['currency'] for h in start['holdings']} - {'NOK'}
        with ThreadPoolExecutor(max_workers=4) as pool:
            fxresults = list(pool.map(get, [c + 'NOK=X' for c in sorted(ccy)]))
        fx = {k[:3]: v for k, v, e in fxresults if v}
        errors += [f'{k}: {e}' for k, v, e in fxresults if e]
        resolved, tx_errors = resolve_pending(start) if fetch is yahoo_quote else ({}, [])
        errors += tx_errors
        if fetch is yahoo_quote and meta_due(start, load_meta()):
            meta = refresh_meta(start, load_meta())
            META_CACHE.parent.mkdir(parents=True, exist_ok=True)
            tmp = META_CACHE.with_suffix('.tmp')
            tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')
            tmp.replace(META_CACHE)
        if fetch is yahoo_quote and cache_stale(start, load_cache()):
            # Kurshistorikk for historisk porteføljeverdi: én gang per dag, eller når nye data trengs.
            save_cache(rebuild_cache(start))
        with LOCK:
            s = load()
            for i, t in enumerate(s.get('transactions', [])):
                if t['id'] in resolved and (t.get('price') is None or not t.get('fx_rate')):
                    s['transactions'][i] = resolved[t['id']]
            for k, v in quotes.items():
                s['quotes'][k] = keep_newest(s['quotes'].get(k), v)
            for k, v in fx.items():
                s['fx'][k] = keep_newest(s['fx'].get(k), v)
            held = {h['symbol'] for h in s['holdings'] if h['mode'] == 'yahoo'}
            s['quotes'] = {k: v for k, v in s['quotes'].items() if k in held}
            s['last_refresh'] = now()
            s['errors'] = errors
            if s['holdings'] == start['holdings']:
                snapshot(s)
            save(s)
            return state(s)
    finally:
        REFRESH_LOCK.release()

ASSET_CLASSES = ('Aksjer', 'Renter', 'Alternativ')   # aksjer vs obligasjoner/renter vs hedgefond o.l.

def upsert_holding(s, b):
    h = validate(b)
    existing = next((x for x in s['holdings'] if x['id'] == b.get('id')), None)
    day = today()
    h['id'] = existing['id'] if existing else uuid.uuid4().hex
    h['created'] = existing.get('created') if existing else day
    ac = str(b.get('asset_class') or (existing or {}).get('asset_class') or '').strip()
    if ac and ac not in ASSET_CLASSES:
        raise ValueError('Ugyldig aktivaklasse')
    h['asset_class'] = ac or ('Aksjer' if h['type'] == 'Aksje' else '')
    grp = b.get('group') if 'group' in b else (existing or {}).get('group')
    h['group'] = str(grp or '').strip()[:60]       # samler f.eks. flere andelsklasser av samme fond i én linje
    web = b.get('website') if 'website' in b else (existing or {}).get('website')
    h['website'] = domain_of(web)
    if str(web or '').strip() and not h['website']:
        raise ValueError('Ugyldig nettside. Skriv f.eks. example.com')
    isin = b.get('isin') if 'isin' in b else (existing or {}).get('isin')
    h['isin'] = str(isin or '').strip().upper()[:12]
    if h['mode'] == 'manual':
        unchanged = existing and existing.get('manual_price') == h['manual_price'] and existing.get('currency') == h['currency']
        h['manual_date'] = existing.get('manual_date', day) if unchanged else day
    if existing:
        qc = existing.get('qty_change')
        if existing['quantity'] != h['quantity']:
            # Husk antallet ved dagens start, så dagens P&L ikke blandes med kjøp/salg.
            start_qty = qc['start_quantity'] if qc and qc['date'] == day else existing['quantity']
            h['qty_change'] = {'date': day, 'start_quantity': start_qty}
        elif qc:
            h['qty_change'] = qc
        s['holdings'] = [h if x['id'] == h['id'] else x for x in s['holdings']]
    else:
        s['holdings'].append(h)
    return h


# ---------------------------------------------------------------- transaksjoner og avkastning
#
# Transaksjoner (kjøp/salg) lagres i s['transactions'] og knyttes til en beholdning med holding_id.
# Beholdningens antall er fortsatt fasiten for dagens verdi. Transaksjonene brukes til kostpris og
# avkastning, og appen viser tydelig om de dekker hele beholdningen eller bare en del.
# Kostpris beregnes med gjennomsnittsmetoden i NOK (kurs × valutakurs på handelsdagen + kurtasje).

def validate_tx(s, b, day=None):
    day = day or today()
    h = next((x for x in s['holdings'] if x['id'] == b.get('holding_id')), None)
    if not h:
        raise ValueError('Ukjent beholdning')
    kind = b.get('type')
    if kind not in ('buy', 'sell', 'dividend', 'bonus'):
        raise ValueError('Velg kjøp, salg, utbytte eller bonusaksjer')
    d = str(b.get('date', '')).strip()
    try:
        date.fromisoformat(d)
    except ValueError:
        raise ValueError('Ugyldig dato')
    if d > day:
        raise ValueError('Datoen kan ikke være frem i tid')
    fee = b.get('fee')
    fee = 0.0 if fee in (None, '') else float(fee)
    if not math.isfinite(fee) or fee < 0:
        raise ValueError('Ugyldig kurtasje')
    q = (s['quotes'].get(h['symbol']) if h['mode'] == 'yahoo' else None)
    currency = (q or {}).get('currency') or h['currency']
    if kind == 'dividend':
        # Utbytte: fasiten er beløpet som faktisk kom inn på kontoen, i NOK etter kildeskatt.
        tax = b.get('tax_nok')
        tax = 0.0 if tax in (None, '') else float(tax)
        if not math.isfinite(tax) or tax < 0:
            raise ValueError('Ugyldig kildeskatt')
        return {'id': b.get('id') or uuid.uuid4().hex, 'holding_id': h['id'], 'type': 'dividend', 'date': d,
                'amount_nok': number(b.get('amount_nok'), 'mottatt beløp'), 'tax_nok': tax,
                'quantity': number(b.get('quantity'), 'antall', True), 'price': number(b.get('price'), 'utbytte per aksje', True),
                'currency': currency, 'fx_rate': number(b.get('fx_rate'), 'valutakurs', True),
                'source': 'Yahoo-forslag' if b.get('source') == 'yahoo' else 'manuell',
                'note': str(b.get('note', '')).strip()[:200]}
    if kind == 'bonus':
        # Bonusaksjer/gratisaksjer: mottatt uten betaling. Øker antall, kostprisen er uendret (snittkurs går ned).
        return {'id': b.get('id') or uuid.uuid4().hex, 'holding_id': h['id'], 'type': 'bonus', 'date': d,
                'quantity': number(b.get('quantity'), 'antall'), 'price': 0.0, 'currency': currency,
                'fx_rate': 1.0, 'fx_source': None, 'fx_date': None, 'fee_nok': 0.0,
                'note': str(b.get('note', '')).strip()[:200]}
    fx = number(b.get('fx_rate'), 'valutakurs', True)
    if currency == 'NOK':
        fx = 1.0
    price = number(b.get('price'), 'kurs', True)
    if price is None and h['mode'] != 'yahoo':
        raise ValueError('Oppgi kurs')
    return {'id': b.get('id') or uuid.uuid4().hex, 'holding_id': h['id'], 'type': kind, 'date': d,
            'quantity': number(b.get('quantity'), 'antall'), 'price': price,
            # Tom kurs = sluttkurs fra Yahoo for handelsdagen (hentes nå, ellers ved neste kursoppdatering).
            'price_source': 'manuell' if price is not None else 'venter på Yahoo', 'price_date': d if price is not None else None,
            'currency': currency, 'fx_rate': fx, 'fx_source': 'NOK' if currency == 'NOK' else ('manuell' if fx else None),
            'fx_date': d if fx else None, 'fee_nok': fee, 'note': str(b.get('note', '')).strip()[:200]}

def ledger(txs):
    """Gjennomsnittsmetoden. Returnerer beholdning, kostpris (NOK), realisert gevinst og kontantstrømmer."""
    qty = cost_ex = cost_local = fees = realized = invested = dividends = div_tax = 0.0
    flows, errors = [], []
    order = {'buy': 0, 'bonus': 0, 'dividend': 1, 'sell': 2}
    for t in sorted(txs, key=lambda t: (t['date'], order[t['type']])):
        if t['type'] == 'dividend':
            dividends += t['amount_nok']; div_tax += t.get('tax_nok') or 0
            flows.append((t['date'], t['amount_nok']))
            continue
        if t['type'] == 'bonus':
            qty += t['quantity']   # ingen kostnad og ingen kontantstrøm
            continue
        gross_nok = t['quantity'] * (t['price'] or 0) * (t['fx_rate'] or 0)
        if t['type'] == 'buy':
            qty += t['quantity']; cost_ex += gross_nok; cost_local += t['quantity'] * (t['price'] or 0); fees += t['fee_nok']
            invested += gross_nok + t['fee_nok']
            flows.append((t['date'], -(gross_nok + t['fee_nok'])))
        else:
            if t['quantity'] > qty + 1e-9:
                errors.append(f"Salg {t['date']} av {t['quantity']:g} stk er mer enn eid ({qty:g})")
                continue
            share = t['quantity'] / qty
            realized += gross_nok - t['fee_nok'] - (cost_ex + fees) * share
            cost_ex -= cost_ex * share; cost_local -= cost_local * share; fees -= fees * share
            qty -= t['quantity']
            flows.append((t['date'], gross_nok - t['fee_nok']))
    if qty < 1e-9:
        qty = cost_ex = cost_local = fees = 0.0
    return {'qty': qty, 'cost_ex': cost_ex, 'cost_local': cost_local, 'fees': fees, 'realized': realized,
            'invested': invested, 'dividends': dividends, 'div_tax': div_tax, 'flows': flows, 'errors': errors}

def shares_held(txs, before):
    """Antall eid ved slutten av dagen før `before` (dvs. med rett til utbytte på ex-dato `before`)."""
    return ledger([t for t in txs if t['date'] < before and t['type'] != 'dividend'])['qty']

def xirr(flows):
    """Årlig pengevektet avkastning (IRR) for (dato, beløp)-par. None hvis den ikke kan bestemmes."""
    if len(flows) < 2 or not any(a < 0 for _, a in flows) or not any(a > 0 for _, a in flows):
        return None
    t0 = min(date.fromisoformat(d) for d, _ in flows)
    pts = [((date.fromisoformat(d) - t0).days / 365.25, a) for d, a in flows]
    npv = lambda r: sum(a / (1 + r) ** t for t, a in pts)
    lo, hi = -0.9999, 10.0
    if npv(lo) * npv(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2 * 100

def performance(s, r, day=None):
    """Legger avkastningsfelt til radene fra rows() og returnerer porteføljesummer."""
    day = day or today()
    by = {}
    for t in s.get('transactions', []):
        by.setdefault(t['holding_id'], []).append(t)
    total = {'cost': 0.0, 'value': 0.0, 'unrealized': 0.0, 'price_gain': 0.0, 'fx_gain': 0.0, 'fees': 0.0,
             'realized': 0.0, 'dividends': 0.0, 'div_tax': 0.0, 'invested': 0.0, 'holdings_with_tx': 0, 'complete': 0, 'flows': [], 'first_date': None, 'missing_fx': 0}
    for x in r:
        txs = by.get(x['id'], [])
        x['tx_count'] = len(txs)
        x['perf'] = None
        if not txs:
            continue
        total['holdings_with_tx'] += 1
        if any(t.get('price') is None for t in txs if t['type'] in ('buy', 'sell')):
            x['perf'] = {'error': 'Venter på sluttkurs fra Yahoo. Trykk Oppdater kurser.'}
            total['missing_fx'] += 1
            continue
        if any(not t.get('fx_rate') for t in txs if t['type'] != 'dividend'):
            x['perf'] = {'error': 'Valutakurs mangler for en eller flere transaksjoner'}
            total['missing_fx'] += 1
            continue
        L = ledger(txs)
        covered = abs(L['qty'] - x['quantity']) < 1e-6
        p, rate = x['price'], x['rate']
        perf = {'tx_qty': L['qty'], 'covered': covered, 'realized': L['realized'], 'invested': L['invested'],
                'dividends': L['dividends'], 'div_tax': L['div_tax'], 'div_count': sum(t['type'] == 'dividend' for t in txs),
                'errors': L['errors'], 'first_date': min(t['date'] for t in txs)}
        if L['qty'] > 0 and p is not None and rate is not None:
            value = L['qty'] * p * rate
            avg_local = L['cost_local'] / L['qty']
            avg_fx = L['cost_ex'] / L['cost_local'] if L['cost_local'] else rate
            cost = L['cost_ex'] + L['fees']
            perf.update(avg_price=avg_local, avg_fx=avg_fx, cost=cost, value=value, fees=L['fees'],
                        unrealized=value - cost, unrealized_pct=(value - cost) / cost * 100 if cost else None,
                        price_gain=L['qty'] * (p - avg_local) * avg_fx,
                        fx_gain=L['qty'] * p * (rate - avg_fx))
        elif L['qty'] == 0:
            perf.update(value=0.0, cost=0.0, unrealized=0.0, price_gain=0.0, fx_gain=0.0, fees=0.0)
        if 'value' in perf:
            flows = L['flows'] + ([(day, perf['value'])] if perf['value'] else [])
            years = days_between(perf['first_date'], day) / 365.25
            perf['irr'] = xirr(flows) if years >= 1 else None
            # Totalavkastning = urealisert + realisert + mottatt utbytte (netto etter kildeskatt).
            perf['total_return'] = perf['unrealized'] + L['realized'] + L['dividends']
            perf['total_return_pct'] = perf['total_return'] / L['invested'] * 100 if L['invested'] else None
            for k in ('cost', 'value', 'unrealized', 'price_gain', 'fx_gain', 'fees'):
                total[k] += perf[k]
            total['realized'] += L['realized']
            total['dividends'] += L['dividends']
            total['div_tax'] += L['div_tax']
            total['invested'] += L['invested']
            total['flows'] += flows
            total['complete'] += covered
            total['first_date'] = min(filter(None, [total['first_date'], perf['first_date']]))
        x['perf'] = perf
    years = days_between(total['first_date'], day) / 365.25 if total['first_date'] else 0
    total['irr'] = xirr(total['flows']) if years >= 1 else None
    total['unrealized_pct'] = total['unrealized'] / total['cost'] * 100 if total['cost'] else None
    total['total_return'] = total['unrealized'] + total['realized'] + total['dividends']
    total['total_return_pct'] = total['total_return'] / total['invested'] * 100 if total['invested'] else None
    total['positions'] = len(r)
    del total['flows']
    return total

def yahoo_dividends(symbol, start):
    """Utbytte per aksje (instrumentvaluta) med ex-dato fra og med `start`, samt valuta."""
    import yfinance as yf
    t = yf.Ticker(symbol)
    hist = t.history(start=start, end=(date.fromisoformat(today()) + timedelta(days=1)).isoformat(),
                     interval='1d', auto_adjust=False, actions=True, timeout=15)
    currency = (t.get_history_metadata() or {}).get('currency') or 'NOK'
    factor = 1
    if currency in MINOR_UNITS:
        currency, factor = MINOR_UNITS[currency]
    out = []
    if hist is not None and not hist.empty and 'Dividends' in hist:
        for d, v in hist['Dividends'].items():
            if float(v) > 0:
                out.append({'date': d.date().isoformat(), 'per_share': float(v) * factor})
    return out, currency.upper()

def yahoo_fx_series(currency, start):
    import yfinance as yf
    hist = yf.Ticker(f'{currency}NOK=X').history(
        start=(date.fromisoformat(start) - timedelta(days=10)).isoformat(),
        end=(date.fromisoformat(today()) + timedelta(days=1)).isoformat(), interval='1d', auto_adjust=False,
        actions=False, timeout=15)
    return [{'date': i.date().isoformat(), 'price': float(p)} for i, p in hist['Close'].dropna().items() if float(p) > 0]

def suggest_dividends(s, holding_id, div_fetch=yahoo_dividends, fx_fetch=yahoo_fx_series):
    """Foreslå utbytte ut fra Yahoos utbyttehistorikk og antall eid dagen før hver ex-dato.

    Beløpene er brutto (før kildeskatt) og omregnet med valutakurs på ex-datoen. Utbetalingsdato,
    kildeskatt og eventuelle avvik må kontrolleres mot meglerens oversikt.
    """
    if OFFLINE and div_fetch is yahoo_dividends:
        raise ValueError('Utbytteforslag er ikke tilgjengelig i demomodus (ingen kurshenting).')
    h = next((x for x in s['holdings'] if x['id'] == holding_id), None)
    if not h or h['mode'] != 'yahoo':
        raise ValueError('Utbytteforslag krever en beholdning med Yahoo-symbol')
    txs = [t for t in s['transactions'] if t['holding_id'] == holding_id]
    buys = [t['date'] for t in txs if t['type'] in ('buy', 'bonus')]
    if not buys:
        raise ValueError('Registrer kjøp først. Forslagene bruker antall eid på ex-datoen.')
    divs, currency = div_fetch(h['symbol'], min(buys))
    known = {t.get('ex_date') or t['date'] for t in txs if t['type'] == 'dividend'}
    fx = [] if currency == 'NOK' else None
    out = []
    for d in sorted(divs, key=lambda x: x['date']):
        held = shares_held(txs, d['date'])
        # Hopp over utbytte som alt er registrert: samme ex-dato, eller et manuelt utbytte innen 45 dager etter.
        window = (date.fromisoformat(d['date']) + timedelta(days=45)).isoformat()
        if held <= 0 or d['date'] in known or any(d['date'] <= k <= window for k in known):
            continue
        if fx is None:
            fx = fx_fetch(currency, min(buys))
        rate = 1.0 if currency == 'NOK' else (point_on({'points': fx}, d['date']) or {}).get('price')
        out.append({'date': d['date'], 'per_share': d['per_share'], 'quantity': held, 'currency': currency,
                    'fx_rate': rate, 'gross_nok': held * d['per_share'] * rate if rate else None})
    return out

def save_dividends(s, holding_id, items):
    """Lagre godkjente utbytteforslag. `tax_pct` er kildeskatt i prosent av brutto."""
    saved = []
    for it in items:
        gross = number(it.get('gross_nok'), 'bruttobeløp')
        pct = float(it.get('tax_pct') or 0)
        if not 0 <= pct < 100:
            raise ValueError('Kildeskatt må være mellom 0 og 100 %')
        tax = gross * pct / 100
        t = validate_tx(s, {'holding_id': holding_id, 'type': 'dividend', 'date': it.get('date'),
                            'amount_nok': gross - tax, 'tax_nok': tax, 'quantity': it.get('quantity'),
                            'price': it.get('per_share'), 'fx_rate': it.get('fx_rate'), 'source': 'yahoo',
                            'note': f'Ex-dato, brutto {gross:.2f} NOK, kildeskatt {pct:g} %'})
        t['ex_date'] = t['date']
        saved.append(t)
    s['transactions'] += saved
    return saved

def save_transaction(s, b, fx_lookup=None):
    t = validate_tx(s, b)
    if t['type'] in ('buy', 'sell') and t['currency'] != 'NOK' and not t['fx_rate']:
        if not fx_lookup:
            if t['price'] is None:
                t['fx_source'] = 'venter på Yahoo'   # hentes sammen med sluttkursen
                fx_lookup = None
            else:
                raise ValueError('Oppgi valutakurs')
        if fx_lookup:
            t['fx_rate'], t['fx_date'] = fx_lookup(t['currency'], t['date'])
            t['fx_source'] = 'Yahoo'
    others = [x for x in s['transactions'] if x['id'] != t['id']]
    errs = ledger([x for x in others if x['holding_id'] == t['holding_id']] + [t])['errors']
    if errs:
        raise ValueError(errs[0])
    s['transactions'] = others + [t]
    return t


# ---------------------------------------------------------------- import fra megler (CSV)
#
# Leser transaksjonseksport fra Nordnet (og lignende CSV fra andre meglere) og foreslår kjøp, salg og
# utbytte. Ingenting lagres før eieren har sett gjennom forslagene og valgt hvilke som skal inn.
# Valutakurs for kjøp/salg utledes fra beløpet i NOK når det finnes: (|beløp| − kurtasje) / (antall × kurs)
# for kjøp, (beløp + kurtasje) / (antall × kurs) for salg. Kildeskatt på utbytte (egen linje) trekkes fra.

import base64, csv, io, unicodedata

IMPORT_COLS = {
    'id': ('id',),
    'trade_date': ('handelsdag', 'handelsdato', 'trade date', 'transaksjonsdato', 'transaktionsdag', 'affärsdag'),
    'book_date': ('bokføringsdag', 'bogføringsdag', 'bokföringsdag', 'dato', 'date', 'valørdag', 'oppgjørsdag'),
    'type': ('transaksjonstype', 'transaktionstype', 'transaktionstyp', 'type', 'transaksjon'),
    'name': ('verdipapir', 'værdipapirer', 'værdipapir', 'värdepapper', 'verdipapirnavn', 'instrument', 'navn', 'security', 'name'),
    'isin': ('isin', 'isin-kode', 'isin kode'),
    'qty': ('antall', 'antal', 'quantity', 'mengde'),
    'price': ('kurs', 'pris', 'price', 'kurs per aksje'),
    'amount': ('beløp', 'beløb', 'belopp', 'amount', 'nettobeløp', 'netto beløp'),
    'fee': ('totale avgifter', 'samlede afgifter', 'totala avgifter', 'avgifter', 'kurtasje', 'kurtage', 'courtage', 'fee', 'fees'),
    'fx': ('vekslingskurs', 'valutakurs', 'växelkurs', 'exchange rate'),
    'cancel': ('makuleringsdato', 'makuleringsdag', 'annulleringsdato'),
}

def _norm(v):
    v = unicodedata.normalize('NFC', str(v or '')).strip().lower().replace('﻿', '')
    return re.sub(r'\s+', ' ', v)

def import_decode(raw):
    """Bytes → tekst. Nordnet bruker UTF-16 med BOM; andre UTF-8 eller Windows-1252."""
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
        return raw.decode('utf-16')
    for enc in ('utf-8-sig', 'cp1252'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode('latin-1')

def import_number(v):
    """'1 234,56' / '1.234,56' / '-1234.5' → float. Tom → None."""
    v = str(v or '').strip().replace(' ', '').replace(' ', '').replace(' ', '')
    if not v or v in ('-', '—'):
        return None
    if ',' in v and '.' in v:
        v = v.replace('.', '').replace(',', '.') if v.rfind(',') > v.rfind('.') else v.replace(',', '')
    elif ',' in v:
        v = v.replace(',', '.') if v.count(',') == 1 else v.replace(',', '')
    try:
        x = float(v)
    except ValueError:
        return None
    return x if math.isfinite(x) else None

def import_date(v):
    v = str(v or '').strip()[:10]
    for fmt in ('%Y-%m-%d', '%d.%m.%Y', '%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(v, fmt).date().isoformat()
        except ValueError:
            pass
    return None

def import_kind(t):
    t = _norm(t).upper()
    if not t:
        return None
    if 'SKATT' in t or 'SKAT' in t:
        return None if 'TILBAKE' in t or 'REFUSJON' in t else 'tax'
    if any(k in t for k in ('UTBYTTE', 'UDBYTTE', 'UTDELNING', 'DIVIDEND')):
        return 'dividend'
    if any(k in t for k in ('KJØP', 'KØB', 'KÖP', 'BUY')) or t in ('KJØPT', 'KÖPT'):
        return 'buy'
    if any(k in t for k in ('SOLGT', 'SALG', 'SÅLD', 'SALG', 'SELL', 'SOLD')):
        return 'sell'
    return None

def import_rows(text):
    """Tekst → liste av dict med kolonnenøkler fra IMPORT_COLS. Skilletegn og overskrifter gjenkjennes automatisk."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError('Filen er tom')
    head = lines[0]
    delim = max(('\t', ';', ','), key=head.count)
    rd = list(csv.reader(io.StringIO('\n'.join(lines)), delimiter=delim))
    header = [_norm(h) for h in rd[0]]
    col, after = {}, {}
    for i, h in enumerate(header):
        for key, names in IMPORT_COLS.items():
            if key not in col and h in names:
                col[key] = i
        # «Valuta» rett etter Beløp / Totale avgifter er valutaen for det beløpet (Nordnet-format)
        if h in ('valuta', 'currency', 'valuta.1') and i > 0:
            prev = header[i - 1]
            if prev in IMPORT_COLS['amount']:
                after['amount_ccy'] = i
            elif prev in IMPORT_COLS['fee']:
                after['fee_ccy'] = i
            elif 'price_ccy' not in after and 'currency' not in col:
                col['currency'] = i
    if 'type' not in col or ('trade_date' not in col and 'book_date' not in col):
        raise ValueError('Fant ikke kolonnene for dato og transaksjonstype. Er dette en transaksjonseksport fra megleren?')
    col.update(after)
    out = []
    for n, r in enumerate(rd[1:], start=2):
        g = lambda k: r[col[k]].strip() if k in col and col[k] < len(r) else ''
        out.append({'line': n, **{k: g(k) for k in list(IMPORT_COLS) + ['currency', 'amount_ccy', 'fee_ccy']}})
    return out

def _simple(name):
    n = _norm(name)
    n = re.sub(r'\b(asa|as|ab|a/s|plc|inc|ltd|nv|sa|se|oyj|class|cl|ser|series)\b\.?', ' ', n)
    return re.sub(r'[^a-z0-9æøå]', '', n)

def import_match(s, isin, name):
    """Finn beholdning: først ISIN, så navn. Returnerer (holding_id, hvordan)."""
    if isin:
        for h in s['holdings']:
            if h.get('isin') and h['isin'].upper() == isin.upper():
                return h['id'], 'isin'
    sn = _simple(name)
    if sn:
        hits = [h for h in s['holdings'] if _simple(h['name']) == sn]
        if not hits:
            # Det ene navnet starter med det andre (f.eks. «Dansk Selskab B» og «Dansk Selskab B A/S»); minst 4 tegn.
            hits = [h for h in s['holdings'] if min(len(sn), len(_simple(h['name']))) >= 4
                    and (_simple(h['name']).startswith(sn) or sn.startswith(_simple(h['name'])))]
        if len(hits) == 1:
            return hits[0]['id'], 'navn'
    return None, None

def import_preview(s, raw):
    """Forslag fra en CSV-fil. Ingenting lagres. Hver linje får holding_id (forslag), status og forklaring."""
    rows = import_rows(import_decode(raw))
    hold = {h['id']: h for h in s['holdings']}
    existing_ids = {t.get('import_id') for t in s.get('transactions', []) if t.get('import_id')}
    # Kildeskatt-linjer knyttes til utbytte med samme dato og samme papir
    taxes = {}
    for r in rows:
        if import_kind(r['type']) == 'tax' and not r['cancel']:
            k = (r['trade_date'] or r['book_date'], r['isin'] or _simple(r['name']))
            taxes[k] = taxes.get(k, 0.0) + abs(import_number(r['amount']) or 0.0)
    out = []
    for r in rows:
        kind = import_kind(r['type'])
        d = import_date(r['trade_date']) or import_date(r['book_date'])
        item = {'line': r['line'], 'raw_type': r['type'], 'type': kind, 'date': d, 'name': r['name'], 'isin': r['isin'],
                'import_id': r['id'] or None, 'holding_id': None, 'match': None, 'skip': None, 'duplicate': False, 'warnings': []}
        if kind == 'tax':
            continue                                  # vises som del av utbyttet
        if r['cancel']:
            item['skip'] = 'Makulert'
        elif kind is None:
            item['skip'] = 'Ikke kjøp, salg eller utbytte'
        elif not d:
            item['skip'] = 'Ugyldig dato'
        if item['skip']:
            out.append(item)
            continue
        hid, how = import_match(s, r['isin'], r['name'])
        item['holding_id'], item['match'] = hid, how
        h = hold.get(hid)
        qty, price, amount = import_number(r['qty']), import_number(r['price']), import_number(r['amount'])
        fee = abs(import_number(r['fee']) or 0.0)
        amount_ccy = (r['amount_ccy'] or 'NOK').upper()
        if kind == 'dividend':
            tax = taxes.get((r['trade_date'] or r['book_date'], r['isin'] or _simple(r['name'])), 0.0)
            if amount is None or amount_ccy != 'NOK':
                item['skip'] = 'Utbytte uten beløp i NOK'
            else:
                item.update(amount_nok=round(abs(amount) - tax, 2), tax_nok=round(tax, 2), quantity=abs(qty) if qty else None)
                if tax:
                    item['warnings'].append(f'Kildeskatt {tax:.2f} kr trukket fra')
        else:
            if not qty or not price:
                item['skip'] = 'Mangler antall eller kurs'
            else:
                qty, price = abs(qty), abs(price)
                ccy = ((s['quotes'].get(h['symbol']) or {}).get('currency') if h and h['mode'] == 'yahoo' else None) or (h['currency'] if h else None) or (r['currency'] or 'NOK').upper()
                fx, fee_nok = None, fee if (r['fee_ccy'] or 'NOK').upper() == 'NOK' else None
                if ccy == 'NOK':
                    fx = 1.0
                elif amount is not None and amount_ccy == 'NOK' and fee_nok is not None:
                    gross = abs(amount) - fee_nok if kind == 'buy' else abs(amount) + fee_nok
                    fx = gross / (qty * price) if gross > 0 else None
                if fx is None:
                    vk = import_number(r['fx'])
                    now_fx = (s['fx'].get(ccy) or {}).get('price')
                    if vk and now_fx:
                        fx = min((vk, 1 / vk), key=lambda c: abs(c / now_fx - 1))
                        item['warnings'].append('Valutakurs fra filens vekslingskurs')
                    elif vk:
                        fx = vk
                        item['warnings'].append('Valutakurs fra filen, ikke kontrollert')
                if fee_nok is None:
                    fee_nok = fee * fx if fx else 0.0
                if ccy != 'NOK' and fx:
                    now_fx = (s['fx'].get(ccy) or {}).get('price')
                    if now_fx and not 0.5 < fx / now_fx < 2:
                        item['warnings'].append(f'Uvanlig valutakurs {fx:.4f} mot dagens {now_fx:.4f}. Kontroller.')
                item.update(quantity=qty, price=price, currency=ccy, fx_rate=round(fx, 6) if fx else None, fee_nok=round(fee_nok, 2))
                if amount is not None and amount_ccy == 'NOK':
                    item['amount_nok'] = round(abs(amount), 2)
                if not fx:
                    item['skip'] = 'Mangler valutakurs'
        if not item['skip'] and h:
            item['duplicate'] = bool(item['import_id'] and item['import_id'] in existing_ids) or any(
                t['holding_id'] == hid and t['type'] == kind and t['date'] == d and (
                    abs((t.get('amount_nok') or 0) - item.get('amount_nok', 0)) < 1 if kind == 'dividend'
                    else abs((t.get('quantity') or 0) - item['quantity']) < 1e-9)
                for t in s.get('transactions', []))
        if not item['skip'] and not hid:
            item['warnings'].append('Velg beholdning')
        out.append(item)
    return out

def import_save(s, items):
    """Lagre valgte linjer. Alt eller ingenting: feiler én linje, lagres ingen."""
    order = {'buy': 0, 'bonus': 1, 'dividend': 2, 'sell': 3}
    items = sorted(items, key=lambda x: (str(x.get('date')), order.get(x.get('type'), 9)))
    work = json.loads(json.dumps(s))
    saved = []
    for it in items:
        b = {k: it.get(k) for k in ('holding_id', 'type', 'date', 'quantity', 'price', 'fx_rate', 'amount_nok', 'tax_nok')}
        b['fee'] = it.get('fee_nok')
        b['note'] = 'Importert fra CSV'
        try:
            t = save_transaction(work, b)
        except ValueError as e:
            raise ValueError(f'Linje {it.get("line")} ({it.get("name") or ""} {it.get("date")}): {e}')
        if it.get('import_id'):
            t['import_id'] = str(it['import_id'])[:40]
        if t['type'] in ('buy', 'sell') and t['currency'] != 'NOK':
            t['fx_source'] = 'import'
        h = next(x for x in work['holdings'] if x['id'] == t['holding_id'])
        isin = str(it.get('isin') or '').strip().upper()
        if isin and not h.get('isin') and re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}[0-9]', isin):
            h['isin'] = isin                          # neste import finner beholdningen på ISIN
        saved.append(t)
    s['transactions'] = work['transactions']
    s['holdings'] = work['holdings']
    return saved


# ---------------------------------------------------------------- historisk porteføljeverdi
#
# Porteføljeverdien bakover i tid regnes ut fra transaksjonene (antall per dag) og daglige
# sluttkurser/valutakurser fra Yahoo, lagret i data/price_history.json (cache, kan bygges på nytt).
# Avkastning per periode er tidsvektet (TWR): hver dags avkastning regnes med kjøp/salg som
# kontantstrøm ved dagens start (Modified Dietz per dag), og dagene kjedes sammen. Utbytte er
# negativ kontantstrøm (penger ut av porteføljen) og teller derfor som avkastning.

import bisect

PERIODS = [('1U', 7), ('1M', 30), ('3M', 91), ('YTD', 'ytd'), ('6M', 182), ('1Å', 365), ('2Å', 730), ('3Å', 1095), ('5Å', 1826)]

def load_cache():
    if PRICE_CACHE.exists():
        try:
            return json.loads(PRICE_CACHE.read_text(encoding='utf-8'))
        except ValueError:
            pass
    return {'built': None, 'symbols': {}, 'fx': {}, 'errors': []}

def save_cache(c):
    PRICE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PRICE_CACHE.with_suffix('.tmp')
    tmp.write_text(json.dumps(c, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    tmp.replace(PRICE_CACHE)

def yahoo_series(symbol, start):
    """Daglige sluttkurser (splittjustert) fra `start` til i dag. Returnerer (valuta, [[dato, kurs], …])."""
    import yfinance as yf
    t = yf.Ticker(symbol)
    hist = t.history(start=(date.fromisoformat(start) - timedelta(days=10)).isoformat(),
                     end=(date.fromisoformat(today()) + timedelta(days=1)).isoformat(),
                     interval='1d', auto_adjust=False, actions=False, timeout=20)
    if hist is None or hist.empty:
        raise ValueError('Ingen kurshistorikk')
    currency = (t.get_history_metadata() or {}).get('currency') or 'NOK'
    factor = 1
    if currency in MINOR_UNITS:
        currency, factor = MINOR_UNITS[currency]
    pts = [[i.date().isoformat(), float(p) * factor] for i, p in hist['Close'].dropna().items() if float(p) > 0]
    return currency.upper(), pts

def history_needs(s):
    """Hvilke symboler og valutaer som trengs, og fra hvilken dato."""
    by = {}
    for t in s.get('transactions', []):
        by.setdefault(t['holding_id'], []).append(t['date'])
    syms, fx = {}, {}
    for h in s['holdings']:
        if h['id'] in by and h['mode'] == 'yahoo':
            start = min(by[h['id']])
            syms[h['symbol']] = min(start, syms.get(h['symbol'], start))
            q = s['quotes'].get(h['symbol']) or {}
            c = q.get('currency') or h['currency']
            if c != 'NOK':
                fx[c] = min(start, fx.get(c, start))
    if syms:
        syms[BENCHMARK_KEY] = min(syms.values())    # indeksen hentes fra første kjøp
    return syms, fx

def cache_stale(s, c, day=None):
    day = day or today()
    if not c.get('built') or c['built'][:10] < day:
        return True
    syms, fx = history_needs(s)
    have = lambda d, k, start: k in d and d[k].get('start', '9999') <= start
    if any(e.startswith('Indeks:') for e in c.get('errors', [])):
        syms.pop(BENCHMARK_KEY, None)    # indeksen feilet i dag: prøv igjen ved neste daglige oppbygging
    return not all(have(c['symbols'], k, v) for k, v in syms.items()) or not all(have(c['fx'], k, v) for k, v in fx.items())

def rebuild_cache(s, series_fetch=None):
    """Hent kurs- og valutahistorikk for alt som trengs. Uten lås: nettverk."""
    series_fetch = series_fetch or yahoo_series
    syms, fx = history_needs(s)
    c = {'built': now(), 'symbols': {}, 'fx': {}, 'errors': []}
    jobs = [('s', k, v) for k, v in syms.items()] + [('f', k, v) for k, v in fx.items()]

    def get(job):
        kind, key, start = job
        if key == BENCHMARK_KEY:
            err = None
            for sym in BENCHMARK_SYMBOLS:
                try:
                    ccy, pts = series_fetch(sym, start)
                    return job, {'currency': ccy, 'start': start, 'points': pts, 'symbol': sym}, None
                except Exception as e:
                    err = f'{sym}: {str(e)[:120]}'
            return job, None, err
        try:
            ccy, pts = with_retry(lambda k: series_fetch(k, start), key if kind == 's' else f'{key}NOK=X', attempts=2)
            return job, {'currency': ccy, 'start': start, 'points': pts}, None
        except Exception as e:
            return job, None, str(e)[:200]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for (kind, key, start), res, err in pool.map(get, jobs):
            if err:
                c['errors'].append(f'{"Indeks" if key == BENCHMARK_KEY else key}: {err}')
            else:
                c['symbols' if kind == 's' else 'fx'][key] = res
    return c

class Lookup:
    """Siste verdi på eller før en dato, fra flere kilder (markedsdata går foran ankerpunkter)."""
    def __init__(self, market, anchors=()):
        d = {a: p for a, p in anchors}
        d.update({a: p for a, p in market})
        self.dates = sorted(d)
        self.vals = [d[x] for x in self.dates]
        self.market = {a for a, _ in market}

    def at(self, day):
        i = bisect.bisect_right(self.dates, day) - 1
        return (self.vals[i], self.dates[i] in self.market) if i >= 0 else (None, False)

def weekdays(start, end):
    d, e = date.fromisoformat(start), date.fromisoformat(end)
    while d <= e:
        if d.weekday() < 5:
            yield d.isoformat()
        d += timedelta(days=1)

def portfolio_series(s, c, day=None, only=None):
    """Daglig porteføljeverdi (ukedager) fra første transaksjon til i dag. `only`: kun én beholdning."""
    day = day or today()
    hold = {h['id']: h for h in s['holdings'] if not only or h['id'] == only}
    txs = sorted([t for t in s.get('transactions', []) if t['holding_id'] in hold
                  and not (t['type'] in ('buy', 'sell') and (t.get('price') is None or not t.get('fx_rate')))],
                 key=lambda t: t['date'])
    if not txs:
        return {'points': [], 'excluded': [], 'estimated_days': 0}
    used = {t['holding_id'] for t in txs}
    px, fxl, ccy = {}, {}, {}
    for hid in used:
        h = hold[hid]
        q = s['quotes'].get(h['symbol']) or {}
        cached = (c.get('symbols') or {}).get(h['symbol']) or {}
        ccy[hid] = q.get('currency') or cached.get('currency') or h['currency']
        market = [tuple(p) for p in cached.get('points', [])] + [(p['date'], p['price']) for p in q.get('points', [])]
        if h['mode'] == 'manual' and h.get('manual_price'):
            market.append((h.get('manual_date') or day, h['manual_price']))
        anchors = [(t['date'], t['price']) for t in txs if t['holding_id'] == hid and t['type'] in ('buy', 'sell')]
        px[hid] = Lookup(market, anchors)
    for cur in set(ccy.values()) - {'NOK'}:
        cached = (c.get('fx') or {}).get(cur) or {}
        live = (s['fx'].get(cur) or {}).get('points', [])
        anchors = [(t['date'], t['fx_rate']) for t in txs if ccy.get(t['holding_id']) == cur and t['type'] in ('buy', 'sell')]
        fxl[cur] = Lookup([tuple(p) for p in cached.get('points', [])] + [(p['date'], p['price']) for p in live], anchors)
    qty = {hid: 0.0 for hid in used}
    points, i, cum_in, cum_div, est_days = [], 0, 0.0, 0.0, 0
    for d in weekdays(txs[0]['date'] if date.fromisoformat(txs[0]['date']).weekday() < 5 else txs[0]['date'], day):
        flow = div = 0.0
        while i < len(txs) and txs[i]['date'] <= d:
            t = txs[i]; i += 1
            if t['type'] == 'buy':
                qty[t['holding_id']] += t['quantity']; flow += t['quantity'] * t['price'] * t['fx_rate'] + t['fee_nok']
            elif t['type'] == 'bonus':
                qty[t['holding_id']] += t['quantity']
            elif t['type'] == 'sell':
                qty[t['holding_id']] -= t['quantity']; flow -= t['quantity'] * t['price'] * t['fx_rate'] - t['fee_nok']
            elif t['type'] == 'dividend':
                div += t['amount_nok']
        value, estimated = 0.0, False
        for hid, n in qty.items():
            if n <= 1e-9:
                continue
            p, real = px[hid].at(d)
            r, real_fx = (1.0, True) if ccy[hid] == 'NOK' else fxl[ccy[hid]].at(d)
            if p is None or r is None:
                estimated = True
                continue
            estimated = estimated or not real or not real_fx
            value += n * p * r
        cum_in += flow; cum_div += div
        est_days += estimated
        points.append({'date': d, 'value': value, 'flow': flow - div, 'invested': cum_in, 'dividends': cum_div,
                       'estimated': estimated})
    excluded = [h['name'] for h in hold.values() if h['id'] not in used]
    return {'points': points, 'excluded': excluded, 'estimated_days': est_days}

def period_returns(points, day=None):
    """Tidsvektet avkastning og kroneresultat per periode.

    `flow` er netto penger inn i porteføljen per dag (kjøp − salg − utbytte). Kjøp regnes ved dagens start,
    salg og utbytte ved dagens slutt: dagsavkastning = (V − V_forrige − flow) / (V_forrige + maks(flow, 0)).
    Perioden er produktet av dagene.
    Kroneresultat = sluttverdi − startverdi − netto flow (inkluderer utbytte).
    """
    day = day or today()
    if not points:
        return []
    dates = [p['date'] for p in points]
    end = points[-1]
    out = []
    for label, days in PERIODS + [('ALLE', None)]:
        if days == 'ytd':
            start = f'{int(day[:4]) - 1}-12-31'        # siste dag i fjor: YTD måles fra fjorårets sluttverdi
        else:
            start = (date.fromisoformat(day) - timedelta(days=days)).isoformat() if days else None
        i0 = bisect.bisect_right(dates, start) - 1 if start else -1
        partial = i0 < 0          # perioden starter før første transaksjon: start fra 0 kr
        first = points[0] if partial else points[i0]
        v_prev = 0.0 if partial else first['value']
        growth, flows = 1.0, 0.0
        for p in points[(0 if partial else i0 + 1):]:
            denom = v_prev + max(p['flow'], 0.0)   # innskudd ved dagens start, uttak (salg/utbytte) ved slutt
            if denom > 0:
                growth *= 1 + (p['value'] - v_prev - p['flow']) / denom
            flows += p['flow']
            v_prev = p['value']
        divs = end['dividends'] - (0.0 if partial else first['dividends'])
        span = (date.fromisoformat(end['date']) - date.fromisoformat(first['date'])).days
        out.append({'period': label, 'from': first['date'], 'to': end['date'], 'partial': partial and days is not None,
                    'start_value': 0.0 if partial else first['value'], 'end_value': end['value'],
                    'net_buys': flows + divs, 'dividends': divs, 'gain': end['value'] - (0.0 if partial else first['value']) - flows,
                    'twr': (growth - 1) * 100,
                    'annualized': (growth ** (365.25 / span) - 1) * 100 if span >= 365 and growth > 0 else None,
                    'estimated': any(p['estimated'] for p in points[max(i0, 0):])})
    return out

def twr_index(points):
    """Kumulativ tidsvektet vekstfaktor per punkt (samme dagsformel som period_returns).
    Avkastning fra punkt i til j = idx[j] / idx[i] − 1. Brukes til sammenligning med indeks i grafen."""
    out, g, v_prev = [], 1.0, 0.0
    for p in points:
        denom = v_prev + max(p['flow'], 0.0)
        if denom > 0:
            g *= 1 + (p['value'] - v_prev - p['flow']) / denom
        out.append(g)
        v_prev = p['value']
    return out

def benchmark_view(c, points, periods):
    """Indeksens utvikling i de samme periodene som porteføljen: siste sluttkurs ≤ fra-dato til siste ≤ til-dato."""
    b = (c or {}).get('symbols', {}).get(BENCHMARK_KEY)
    if not b or not b.get('points') or not points:
        return None
    look = Lookup(b['points'])
    lvl = lambda d: look.at(d)[0]
    out = {'symbol': b.get('symbol'), 'name': BENCHMARK_NAME, 'periods': {}, 'levels': []}
    for p in periods:
        b0, b1 = lvl(p['from']), lvl(p['to'])
        if b0 and b1:
            out['periods'][p['period']] = (b1 / b0 - 1) * 100
    out['levels'] = [None if lvl(p['date']) is None else round(lvl(p['date']), 2) for p in points]
    return out

def history_view(s, c=None, day=None, only=None):
    c = c if c is not None else load_cache()
    ser = portfolio_series(s, c, day, only)
    pts = ser['points']
    periods = period_returns(pts, day)
    idx = twr_index(pts)
    return {'points': [{**{k: (round(v, 2) if isinstance(v, float) else v) for k, v in p.items()}, 'idx': round(g, 6)} for p, g in zip(pts, idx)],
            'periods': periods, 'excluded': ser['excluded'], 'estimated_days': ser['estimated_days'],
            'benchmark': None if only else benchmark_view(c, pts, periods),
            'built': c.get('built'), 'errors': c.get('errors', [])}

# ---------------------------------------------------------------- sektor, land og logo (Yahoo-info)

SECTORS_NO = {'Technology': 'Teknologi', 'Healthcare': 'Helse', 'Financial Services': 'Finans', 'Energy': 'Energi',
              'Industrials': 'Industri', 'Consumer Cyclical': 'Forbruk (syklisk)', 'Consumer Defensive': 'Forbruk (defensiv)',
              'Basic Materials': 'Råvarer', 'Communication Services': 'Kommunikasjon', 'Utilities': 'Forsyning',
              'Real Estate': 'Eiendom'}
COUNTRIES_NO = {'Norway': 'Norge', 'Sweden': 'Sverige', 'Denmark': 'Danmark', 'Finland': 'Finland', 'Iceland': 'Island',
                'United States': 'USA', 'United Kingdom': 'Storbritannia', 'Germany': 'Tyskland', 'France': 'Frankrike',
                'Netherlands': 'Nederland', 'Switzerland': 'Sveits', 'Belgium': 'Belgia', 'Ireland': 'Irland',
                'Luxembourg': 'Luxembourg', 'Cyprus': 'Kypros', 'Bermuda': 'Bermuda', 'Canada': 'Canada', 'Japan': 'Japan',
                'China': 'Kina', 'Spain': 'Spania', 'Italy': 'Italia', 'Austria': 'Østerrike', 'Poland': 'Polen'}
META_MAX_AGE = 30       # dager før sektor/land/nettside hentes på nytt
META_RETRY_AGE = 7      # dager før et mislykket oppslag prøves igjen

def domain_of(url):
    """'https://www.example.com/om' → 'example.com'. Tom streng hvis det ikke ser ut som et domene."""
    url = str(url or '').strip().lower()
    if not url:
        return ''
    host = urlparse(url if '//' in url else '//' + url).hostname or ''
    host = host[4:] if host.startswith('www.') else host
    return host if re.fullmatch(r'[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}', host) else ''

def yahoo_meta(symbol):
    import yfinance as yf
    info = yf.Ticker(symbol).get_info() or {}
    return meta_from_info(info)

def meta_from_info(info):
    """Yahoo `info` → det appen bruker. Utbytte per aksje (årlig, fremover) i hovedvaluta; datoer som ISO."""
    ccy, factor = info.get('currency') or '', 1
    if ccy in MINOR_UNITS:
        ccy, factor = MINOR_UNITS[ccy]
    iso = lambda ts: datetime.fromtimestamp(ts, TZ).date().isoformat() if isinstance(ts, (int, float)) and ts > 0 else None
    rate = info.get('dividendRate')
    return {'domain': domain_of(info.get('website')), 'sector': SECTORS_NO.get(info.get('sector'), info.get('sector') or ''),
            'industry': info.get('industry') or '', 'country': COUNTRIES_NO.get(info.get('country'), info.get('country') or ''),
            'div_rate': rate * factor if isinstance(rate, (int, float)) and rate > 0 else None, 'div_ccy': ccy.upper() or None,
            'ex_date': iso(info.get('exDividendDate')), 'pay_date': iso(info.get('dividendDate'))}

def load_meta():
    if META_CACHE.exists():
        try:
            return json.loads(META_CACHE.read_text(encoding='utf-8'))
        except ValueError:
            pass
    return {}

def meta_due(s, meta, day=None):
    """Yahoo-symboler som mangler info, eller har for gammel info."""
    day = day or today()
    due = []
    for sym in sorted({h['symbol'] for h in s['holdings'] if h['mode'] == 'yahoo'}):
        m = meta.get(sym)
        age = days_between(m['fetched'], day) if m and m.get('fetched') else None
        if age is None or age > (META_RETRY_AGE if m.get('error') else META_MAX_AGE):
            due.append(sym)
    return due

def refresh_meta(s, meta, fetch=yahoo_meta, day=None):
    """Oppdaterer meta for symbolene som trenger det. Feil lagres, så de ikke prøves på hver oppdatering."""
    day = day or today()
    meta = dict(meta)

    def one(sym):
        try:
            return sym, {**fetch(sym), 'fetched': day}
        except Exception as e:
            return sym, {'error': str(e)[:120], 'fetched': day}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for sym, m in pool.map(one, meta_due(s, meta, day)):
            if m.get('error') and sym in meta and not meta[sym].get('error'):
                meta[sym] = {**meta[sym], 'fetched': day}     # behold gammel info hvis nytt oppslag feiler
            else:
                meta[sym] = m
    return meta

META_KEYS = ('domain', 'sector', 'industry', 'country', 'div_rate', 'div_ccy', 'ex_date', 'pay_date', 'fetched')

def dividend_summary(s, r, day=None):
    """Utbytte: mottatt (fra transaksjonene, netto NOK) og forventet (Yahoo, estimat).

    Mottatt per år og måned = Σ amount_nok. Siste 12 mnd = utbetalinger med dato > dag − 365.
    Forventet neste 12 mnd per beholdning = antall × årlig utbytte per aksje (Yahoo `dividendRate`) × dagens valutakurs.
    Det er et brutto estimat før kildeskatt. Direkteavkastning = forventet / markedsverdi for beholdningene med estimat."""
    day = day or today()
    hold = {h['id']: h for h in s['holdings']}
    divs = [t for t in s.get('transactions', []) if t['type'] == 'dividend' and t['holding_id'] in hold]
    by_year, by_month = {}, {}
    for t in divs:
        by_year[t['date'][:4]] = by_year.get(t['date'][:4], 0.0) + t['amount_nok']
        by_month[t['date'][:7]] = by_month.get(t['date'][:7], 0.0) + t['amount_nok']
    cut = (date.fromisoformat(day) - timedelta(days=365)).isoformat()
    ttm = sum(t['amount_nok'] for t in divs if cut < t['date'] <= day)
    forecast, upcoming = [], []
    for x in r:
        m = x.get('meta') or {}
        if m.get('div_rate') and x.get('value') is not None:
            # Utbyttet må være i samme valuta som kursen for å kunne bruke beholdningens valutakurs.
            if m.get('div_ccy') and m['div_ccy'] != x['currency']:
                continue
            annual = x['quantity'] * m['div_rate'] * x['rate']
            forecast.append({'id': x['id'], 'per_share': m['div_rate'], 'currency': x['currency'], 'annual_nok': annual,
                             'yield': m['div_rate'] / x['price'] * 100 if x.get('price') else None,
                             'yield_on_cost': annual / x['perf']['cost'] * 100 if (x.get('perf') or {}).get('cost') else None})
        if m.get('ex_date') and m['ex_date'] >= day:
            upcoming.append({'id': x['id'], 'ex_date': m['ex_date'], 'pay_date': m.get('pay_date'),
                             'est_nok': x['quantity'] * m['div_rate'] * x['rate'] if m.get('div_rate') and x.get('rate') else None})
    fsum = sum(f['annual_nok'] for f in forecast)
    val = {x['id']: x['value'] for x in r}
    fval = sum(val[f['id']] for f in forecast)
    return {'by_year': by_year, 'by_month': by_month, 'ttm': ttm, 'this_year': by_year.get(day[:4], 0.0), 'count': len(divs),
            'forecast': sorted(forecast, key=lambda f: -f['annual_nok']), 'forecast_total': fsum,
            'forward_yield': fsum / fval * 100 if fval else None, 'covered_value': fval,
            'upcoming': sorted(upcoming, key=lambda u: u['ex_date'])}

def holding_meta(h, meta):
    """Info for visning: Yahoo-info, men nettside satt på beholdningen går foran (for logo)."""
    m = {k: v for k, v in (meta.get(h['symbol']) or {}).items() if k in META_KEYS} if h['mode'] == 'yahoo' else {}
    if h.get('website'):
        m['domain'] = h['website']
    return m


# ---------------------------------------------------------------- HTTP

ALLOWED_HOSTS = {f'127.0.0.1:{PORT}', f'localhost:{PORT}'}
HOST = os.environ.get('PORTFOLIO_HOST', '127.0.0.1')
PIN = os.environ.get('PORTFOLIO_PIN', '')
REMOTE = HOST not in ('127.0.0.1', 'localhost')      # tilgang utenfra Macen (f.eks. Tailscale): krever PIN
SESSIONS, FAILS = set(), []                           # innloggede økter og tidspunkt for feil PIN (i minnet)
LOGIN_HTML = """<!doctype html><html lang="nb"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Portfolio Terminal</title>
<style>body{margin:0;background:#101316;color:#e8edf1;font-family:system-ui;display:grid;place-items:center;min-height:100vh}form{display:grid;gap:14px;width:min(320px,88vw)}
h1{font:700 14px ui-monospace,monospace;letter-spacing:.08em}input,button{font:inherit;padding:13px;border-radius:5px;border:1px solid #29323a;background:#10161a;color:inherit}button{background:#f5a524;color:#15120c;font-weight:700;border-color:#f5a524}p{color:#ff747a;margin:0;min-height:1em;font-size:13px}</style></head>
<body><form id="f"><h1>PORTFOLIO TERMINAL</h1><input id="pin" type="password" inputmode="numeric" autocomplete="current-password" placeholder="PIN-kode" autofocus><button>Logg inn</button><p id="e"></p></form>
<script>f.onsubmit=async e=>{e.preventDefault();const r=await fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pin:pin.value})});
if(r.ok)location.href='/';else e.textContent=(await r.json()).error;};</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def respond(self, obj, status=200):
        b = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def host_ok(self):
        # Lokalt: beskytter mot DNS-rebinding (kun forespørsler adressert til denne maskinen).
        # Fjerntilgang (PORTFOLIO_HOST + PORTFOLIO_PIN): hver forespørsel må ha en innlogget økt.
        if not REMOTE:
            if self.headers.get('Host') not in ALLOWED_HOSTS:
                self.send_error(403)
                return False
            return True
        if not PIN:
            self.send_error(403)
            return False
        path = urlparse(self.path).path
        if path == '/login':
            return True
        cookie = http.cookies.SimpleCookie(self.headers.get('Cookie', ''))
        if cookie.get('pt_session') and cookie['pt_session'].value in SESSIONS:
            return True
        if path.startswith('/api/'):
            self.respond({'error': 'Ikke innlogget'}, 401)
        else:
            self.send_response(302); self.send_header('Location', '/login'); self.send_header('Content-Length', '0'); self.end_headers()
        return False

    def login(self):
        import hmac, secrets
        now_t = time.time()
        FAILS[:] = [t for t in FAILS if now_t - t < 300]
        if len(FAILS) >= 5:
            self.respond({'error': 'For mange forsøk. Vent noen minutter.'}, 429)
            return
        try:
            b = json.loads(self.rfile.read(min(int(self.headers.get('Content-Length', '0')), 1000)))
            ok = hmac.compare_digest(str(b.get('pin', '')).encode(), PIN.encode())
        except Exception:
            ok = False
        if not ok:
            FAILS.append(now_t)
            self.respond({'error': 'Feil PIN'}, 401)
            return
        token = secrets.token_urlsafe(32)
        SESSIONS.add(token)
        b = b'{"ok":true}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Set-Cookie', f'pt_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000')
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if not self.host_ok():
            return
        path = urlparse(self.path).path
        if path == '/login':
            b = LOGIN_HTML.encode()
            self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(b))); self.send_header('Cache-Control', 'no-store'); self.end_headers(); self.wfile.write(b)
            return
        if path == '/api/state':
            with LOCK:
                self.respond(state(load()))
            return
        mapping = {'/': ('index.html', 'text/html'), '/style.css': ('style.css', 'text/css'),
                   '/app.js': ('app.js', 'application/javascript')}
        if path not in mapping:
            self.send_error(404)
            return
        f, m = mapping[path]
        b = (ROOT / 'static' / f).read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', m + '; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        if not self.host_ok():
            return
        if urlparse(self.path).path == '/login':
            self.login()
            return
        origin = self.headers.get('Origin')
        host = self.headers.get('Host')
        if origin and origin != f'http://{host}':
            self.respond({'error': 'Ugyldig origin'}, 403)
            return
        if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            self.respond({'error': 'JSON kreves'}, 415)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            path = urlparse(self.path).path
            if length > (8_000_000 if path == '/api/import/preview' else 100000):
                raise ValueError('For stor forespørsel')
            b = json.loads(self.rfile.read(length))
            if path == '/api/refresh':
                self.respond(refresh())
                return
            if path == '/api/holding/detail':
                with LOCK:
                    snap = load()
                if not any(h['id'] == b.get('id') for h in snap['holdings']):
                    raise ValueError('Ukjent beholdning')
                self.respond(history_view(snap, only=b.get('id')))
                return
            if path == '/api/funds/find-symbols':
                if OFFLINE:
                    raise ValueError('Ikke tilgjengelig i demo-modus')
                with LOCK:
                    snap = load()
                self.respond({'results': find_fund_symbols(snap)})
                return
            if path == '/api/import/preview':
                raw = base64.b64decode(str(b.get('data') or ''), validate=True)
                with LOCK:
                    snap = load()
                self.respond({'rows': import_preview(snap, raw)})
                return
            if path == '/api/dividends/suggest':
                with LOCK:
                    snap = load()
                self.respond({'suggestions': suggest_dividends(snap, b.get('holding_id'))})
                return
            fx_lookup = None
            filled = None
            if path == '/api/transaction':
                with LOCK:
                    snap = load()
                    t = validate_tx(snap, b)
                if t['type'] in ('buy', 'sell') and (t['price'] is None or (t['currency'] != 'NOK' and not t['fx_rate'])):
                    # Hent sluttkurs og/eller historisk valutakurs før låsen tas (nettverkskall).
                    filled = fill_from_yahoo(snap, t)
                    b = {**b, 'price': t['price'], 'fx_rate': t['fx_rate']}
            with LOCK:
                s = load()
                if path == '/api/transaction':
                    saved = save_transaction(s, b, fx_lookup)
                    if filled:
                        for k in ('price_source', 'price_date', 'fx_source', 'fx_date'):
                            if filled.get(k):
                                saved[k] = filled[k]
                    save(s, 'transaksjon')
                elif path == '/api/funds/apply-symbols':
                    apply_fund_symbols(s, b.get('items') or [])
                    save(s, 'fond-yahoo-symboler')
                elif path == '/api/import/save':
                    if not b.get('items'):
                        raise ValueError('Velg minst én linje')
                    import_save(s, b['items'])
                    save(s, 'import')
                elif path == '/api/dividends/save':
                    save_dividends(s, b.get('holding_id'), b.get('items') or [])
                    save(s, 'utbytte')
                elif path == '/api/transaction/delete':
                    before = len(s['transactions'])
                    s['transactions'] = [t for t in s['transactions'] if t['id'] != b.get('id')]
                    if len(s['transactions']) == before:
                        raise ValueError('Fant ikke transaksjonen')
                    save(s, 'transaksjon-slettet')
                elif path == '/api/holding':
                    upsert_holding(s, b)
                    save(s, 'endring')
                elif path == '/api/delete':
                    s['holdings'] = [h for h in s['holdings'] if h['id'] != b.get('id')]
                    save(s, 'sletting')
                else:
                    self.respond({'error': 'Ukjent handling'}, 404)
                    return
                # Historikk oppdateres ved neste kursoppdatering, ikke med bufrede kurser her.
                self.respond(state(s))
        except (ValueError, TypeError, AttributeError) as e:
            self.respond({'error': str(e)}, 400)
        except Exception as e:
            self.respond({'error': str(e)}, 500)

    def log_message(self, *args):
        pass


if __name__ == '__main__':
    if REMOTE and len(PIN) < 6:
        raise SystemExit('Fjerntilgang krever PORTFOLIO_PIN med minst 6 tegn.')
    url = f'http://{HOST}:{PORT}'
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f'Portfolio Terminal {VERSION}: {url}\nStopp med Ctrl+C. Data: {DATA}\nBackup: {BACKUPS}', flush=True)
    if os.environ.get('PORTFOLIO_AUTOREFRESH'):
        # Server uten nettleser: hent kurser automatisk (hvert kvarter). Feil logges, serveren fortsetter.
        def autorefresh():
            while True:
                try:
                    refresh()
                except Exception as e:
                    print('Auto-oppdatering feilet:', e, flush=True)
                time.sleep(15 * 60)
        threading.Thread(target=autorefresh, daemon=True).start()
    if not os.environ.get('PORTFOLIO_NO_BROWSER'):
        threading.Timer(.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
