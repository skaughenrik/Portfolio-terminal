"""Bygger den krypterte mobilsiden (kjøres av GitHub Actions, kan også kjøres lokalt).

1. Dekrypterer vault/portfolio.json.enc til en arbeidsmappe (aldri i repoet).
2. Henter ferske kurser fra Yahoo med appens egen refresh() (samme beregninger som på Macen).
3. Lager et øyeblikksbilde med totaler, perioder og per-beholdning tall, krypterer det og skriver site/index.html.
Passord: miljøvariabelen PORTFOLIO_PASSWORD."""
import json, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = Path(os.environ.get('MOBILE_WORK', ROOT / 'work'))
SITE = Path(os.environ.get('MOBILE_SITE', ROOT / 'site'))
VAULT = ROOT / 'vault' / 'portfolio.json.enc'
CACHE_SEED = ROOT / 'vault' / 'price_history.json.enc'   # kurshistorikk fra Macen, brukes når Actions-cachen mangler

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crypto  # noqa: E402

def slim(points, every=5, tail=45):
    out = [p for i, p in enumerate(points) if i % every == 0 or i >= len(points) - tail]
    if points and out[-1] is not points[-1]:
        out.append(points[-1])
    return [[p['date'], round(p['value']), round(p['invested'])] for p in out]

def snapshot(app, st, s):
    H = []
    for h in st['holdings']:
        p = h.get('perf') or {}
        try:
            d = app.history_view(s, only=h['id'])
        except Exception:
            d = {'periods': []}
        H.append({'id': h['id'], 'name': h['name'], 'type': h['type'], 'ac': h.get('asset_class') or ('Aksjer' if h['type'] == 'Aksje' else ''),
                  'group': h.get('group') or '', 'symbol': h.get('symbol') or '', 'ccy': h['currency'], 'qty': h['quantity'],
                  'price': h.get('price'), 'date': h.get('date'), 'change': h.get('change'), 'daily': h.get('daily_pnl'),
                  'dprice': h.get('daily_price'), 'dfx': h.get('daily_fx'), 'base': h.get('daily_base'), 'ddate': h.get('daily_date'),
                  'value': h.get('value'), 'status': h.get('status'),
                  'gain': p.get('total_return'), 'gain_pct': p.get('total_return_pct'), 'irr': p.get('irr'), 'div': p.get('dividends'),
                  'cost': p.get('cost'), 'unreal': p.get('unrealized'), 'pg': p.get('price_gain'), 'fg': p.get('fx_gain'), 'real': p.get('realized'),
                  'invested': p.get('invested'), 'first': p.get('first_date'),
                  'periods': [[q['period'], round(q['twr'], 2), round(q['gain']), q['partial']] for q in d['periods']]})
    r = st['reconstructed']
    return {'asof': st.get('last_refresh'), 'daily_date': st.get('daily_date'), 'holdings': H, 'errors': st.get('errors', []),
            'periods': [[q['period'], round(q['twr'], 2), round(q['gain']), q['from'], q['partial']] for q in r['periods']],
            'points': slim(r['points']), 'irr': (st.get('performance') or {}).get('irr'), 'version': st.get('version'),
            'repo': os.environ.get('GITHUB_REPOSITORY', ''),
            # token som bare kan starte oppdateringen (Actions), ligger kryptert sammen med dataene
            'dispatch': os.environ.get('PORTFOLIO_DISPATCH_TOKEN', '')}

def seed_newer(cache, password):
    """True når Macens kurshistorikk er nyere enn den GitHub har lagret selv."""
    try:
        mine = json.loads(cache.read_text()).get('built') or ''
        seed = json.loads(crypto.decrypt(json.loads(CACHE_SEED.read_text()), password)).get('built') or ''
        return seed > mine
    except Exception:
        return True

def main():
    password = os.environ.get('PORTFOLIO_PASSWORD')
    if not password:
        sys.exit('PORTFOLIO_PASSWORD mangler')
    WORK.mkdir(parents=True, exist_ok=True)
    crypto.decrypt_file(VAULT, WORK / 'portfolio.json', password)
    cache = WORK / 'price_history.json'
    if CACHE_SEED.exists() and (not cache.exists() or seed_newer(cache, password)):
        crypto.decrypt_file(CACHE_SEED, cache, password)
    os.environ['PORTFOLIO_DATA'] = str(WORK / 'portfolio.json')
    sys.path.insert(0, str(ROOT))
    import app
    try:
        st = app.refresh()
    except Exception as e:                      # Yahoo nede: bruk sist lagrede kurser (merket i siden)
        print('Kursoppdatering feilet:', e)
        st = app.state(app.load())
    s = app.load()
    snap = snapshot(app, st, s)
    box = crypto.encrypt(json.dumps(snap, ensure_ascii=False, separators=(',', ':')).encode(), password)
    SITE.mkdir(parents=True, exist_ok=True)
    tpl = (Path(__file__).parent / 'template.html').read_text()
    (SITE / 'index.html').write_text(tpl.replace('__PAYLOAD__', json.dumps(box)))
    (SITE / '.nojekyll').write_text('')
    (SITE / 'manifest.webmanifest').write_text(json.dumps({'name': 'Portefølje', 'short_name': 'Portefølje', 'start_url': '.', 'display': 'standalone',
                                                          'background_color': '#101316', 'theme_color': '#101316'}))
    print(f"Bygget: {len(snap['holdings'])} beholdninger, kurser {snap['asof']}, feil: {len(snap['errors'])}")
    # Kursdatoer per type (uten navn/symboler: loggen er offentlig)
    from collections import Counter
    s2 = app.load()
    print(f"  Yahoo ga eldre serie enn lagret for {sum(1 for q in s2['quotes'].values() if q.get('kept_newer'))} papirer (nyeste kurs beholdt)")
    for t in ('Aksje', 'Fond'):
        hs = [h for h in snap['holdings'] if (h['type'] == 'Aksje') == (t == 'Aksje')]
        print(f"  {t}: kursdato {dict(sorted(Counter(str(h['date']) for h in hs).items()))}, dagsendring {dict(sorted(Counter(str(h['ddate']) for h in hs).items()))}")

if __name__ == '__main__':
    main()
