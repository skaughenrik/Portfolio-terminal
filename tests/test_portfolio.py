"""Tester med syntetiske data. Rører aldri data/portfolio.json.

Kjør: python3 -m unittest discover -s tests -v
"""
import json, os, sys, tempfile, unittest
from pathlib import Path

TMP = tempfile.mkdtemp(prefix='pt-test-')
os.environ['PORTFOLIO_DATA'] = os.path.join(TMP, 'portfolio.json')
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402

DAY = '2026-12-04'  # fredag
app.today = lambda: DAY
app.now = lambda: DAY + 'T15:00:00+01:00'


def quote(cur, pts, dividends=(), splits=()):
    return {'price': pts[-1][1], 'date': pts[-1][0], 'currency': cur,
            'previous': {'date': pts[-2][0], 'price': pts[-2][1]} if len(pts) > 1 else None,
            'points': [{'date': d, 'price': p} for d, p in pts], 'dividends': list(dividends),
            'splits': list(splits), 'fetched': 'x'}


def holding(i, sym, qty, cur='NOK', **kw):
    return {'id': i, 'name': i, 'symbol': sym, 'mode': 'yahoo', 'currency': cur, 'type': 'Aksje',
            'account': kw.pop('account', 'ASK'), 'quantity': qty, 'manual_price': None, **kw}


def state(holdings, quotes, fx=None, errors=()):
    s = app.empty_state()
    s.update(holdings=holdings, quotes=quotes, fx=fx or {}, errors=list(errors))
    return s


def row(s, i):
    return next(r for r in app.rows(s, DAY) if r['id'] == i)


EURNOK = quote('NOK', [('2026-12-03', 11.5), ('2026-12-04', 11.7)])


class DailyPnl(unittest.TestCase):
    def test_nok(self):
        r = row(state([holding('a', 'A.OL', 10)], {'A.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 95)])}), 'a')
        self.assertAlmostEqual(r['daily_pnl'], -50)
        self.assertAlmostEqual(r['daily_price'], -50)
        self.assertAlmostEqual(r['daily_fx'], 0)
        self.assertAlmostEqual(r['daily_pct'], -5)
        self.assertEqual(r['status'], 'fresh')

    def test_foreign_currency_split_into_price_and_fx(self):
        s = state([holding('e', 'E.HE', 100, 'EUR')], {'E.HE': quote('EUR', [('2026-12-03', 10), ('2026-12-04', 11)])}, {'EUR': EURNOK})
        r = row(s, 'e')
        # 100×11×11,7 − 100×10×11,5 = 12 870 − 11 500
        self.assertAlmostEqual(r['daily_pnl'], 1370)
        self.assertAlmostEqual(r['daily_price'], 1150)   # 100 × 1 × 11,5
        self.assertAlmostEqual(r['daily_fx'], 220)       # 100 × 11 × 0,2
        self.assertAlmostEqual(r['daily_price'] + r['daily_fx'], r['daily_pnl'])
        self.assertAlmostEqual(r['value'], 12870)
        self.assertAlmostEqual(r['change'], 10)          # lokal valuta
        self.assertAlmostEqual(r['daily_pct'], 1370 / 11500 * 100)
        self.assertFalse(r['daily_fx_estimate'])

    def test_missing_fx_today_is_marked_estimate(self):
        sek = quote('NOK', [('2026-12-02', 1.05), ('2026-12-03', 1.06)])
        s = state([holding('g', 'G.ST', 10, 'SEK')], {'G.ST': quote('SEK', [('2026-12-03', 20), ('2026-12-04', 21)])}, {'SEK': sek})
        r = row(s, 'g')
        self.assertTrue(r['daily_fx_estimate'])
        self.assertAlmostEqual(r['daily_pnl'], 10.6)

    def test_no_fx_gives_no_value(self):
        r = row(state([holding('d', 'D.CO', 10, 'DKK')], {'D.CO': quote('DKK', [('2026-12-03', 20), ('2026-12-04', 21)])}), 'd')
        self.assertIsNone(r['value'])
        self.assertIsNone(r['daily_pnl'])
        self.assertIsNone(r['daily_date'])
        self.assertIn('fx_missing', r['flags'])

    def test_quantity_change_excluded_from_daily(self):
        h = holding('a', 'A.OL', 30, qty_change={'date': DAY, 'start_quantity': 10})
        r = row(state([h], {'A.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 110)])}), 'a')
        self.assertAlmostEqual(r['daily_pnl'], 100)      # bare de 10 som var eid
        self.assertAlmostEqual(r['value'], 3300)         # verdien bruker nytt antall
        self.assertIn('quantity_changed', r['flags'])

    def test_old_quantity_change_ignored(self):
        h = holding('a', 'A.OL', 30, qty_change={'date': '2026-12-01', 'start_quantity': 10})
        r = row(state([h], {'A.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 110)])}), 'a')
        self.assertAlmostEqual(r['daily_pnl'], 300)

    def test_ex_dividend_reported_separately(self):
        q = quote('NOK', [('2026-12-03', 100), ('2026-12-04', 95)], dividends=[{'date': DAY, 'amount': 5}])
        r = row(state([holding('a', 'A.OL', 10)], {'A.OL': q}), 'a')
        self.assertAlmostEqual(r['daily_pnl'], -50)
        self.assertAlmostEqual(r['dividend_nok'], 50)
        self.assertIn('ex_dividend', r['flags'])


class Staleness(unittest.TestCase):
    def test_prev_weekday(self):
        self.assertEqual(app.prev_weekday('2026-12-07'), '2026-12-04')  # mandag → fredag
        self.assertEqual(app.prev_weekday('2026-12-05'), '2026-12-04')  # lørdag → fredag

    def test_stale_and_failed(self):
        s = state([holding('s', 'S.OL', 10)], {'S.OL': quote('NOK', [('2026-11-27', 50), ('2026-12-01', 55)])},
                  errors=['S.OL: timeout'])
        r = row(s, 's')
        self.assertEqual(r['status'], 'stale')
        self.assertIn('fetch_failed', r['flags'])

    def test_yesterday_close_is_fresh(self):
        r = row(state([holding('s', 'S.OL', 10)], {'S.OL': quote('NOK', [('2026-12-02', 50), ('2026-12-03', 55)])}), 's')
        self.assertEqual(r['status'], 'fresh')
        # ingen handel i dag ennå: «i dag» = 0 fra midnatt, med gårsdagens sluttkurs som referanse
        self.assertEqual((r['daily_date'], r['daily_ref_date'], r['daily_traded']), ('2026-12-04', '2026-12-03', False))
        self.assertAlmostEqual(r['daily_pnl'], 0)
        self.assertAlmostEqual(r['change'], 0)

    def test_manual_age(self):
        h = {**holding('m', '', 10), 'mode': 'manual', 'manual_price': 100.0, 'manual_date': '2026-11-01'}
        r = row(state([h], {}), 'm')
        self.assertEqual(r['status'], 'manual_stale')
        self.assertEqual(r['manual_age'], 33)
        self.assertAlmostEqual(r['value'], 1000)


class History(unittest.TestCase):
    def test_one_failing_ticker_does_not_block_history(self):
        s = state([holding('a', 'A.OL', 10), holding('b', 'B.OL', 10)],
                  {'A.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 110)]),
                   'B.OL': quote('NOK', [('2026-11-26', 50), ('2026-11-27', 50)])}, errors=['B.OL: timeout'])
        p = app.snapshot(s, DAY)
        self.assertIsNotNone(p)
        self.assertAlmostEqual(p['value'], 1600)
        self.assertEqual(p['stale'], 1)
        self.assertIn('gamle kurser for: b', s['snapshot_note'])

    def test_missing_value_blocks_with_reason(self):
        s = state([holding('d', 'D.CO', 10, 'DKK')], {'D.CO': quote('DKK', [('2026-12-03', 20), ('2026-12-04', 21)])})
        self.assertIsNone(app.snapshot(s, DAY))
        self.assertIn('mangler verdi', s['snapshot_note'])

    def test_weekend_uses_market_date(self):
        s = state([holding('a', 'A.OL', 10)], {'A.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 110)])})
        p = app.snapshot(s, '2026-12-05')
        self.assertEqual(p['date'], '2026-12-04')
        app.snapshot(s, '2026-12-06')
        self.assertEqual(len(s['history']), 1)


class Storage(unittest.TestCase):
    def test_backup_before_write_and_migration(self):
        old = {'holdings': [], 'quotes': {}, 'fx': {}, 'history': [{'date': '2026-01-01', 'value': 1, 'accounts': {}}],
               'last_refresh': None, 'errors': []}
        app.DATA.write_text(json.dumps(old))
        s = app.load()
        self.assertEqual(s['schema_version'], app.SCHEMA_VERSION)
        self.assertEqual(s['history'], old['history'])
        keep = app.BACKUPS / 'pre-migration-v1.json'
        self.assertEqual(json.loads(keep.read_text()), old)
        app.save(s, 'sletting')
        self.assertTrue(list(app.BACKUPS.glob('event-*-sletting.json')))
        self.assertTrue(list(app.BACKUPS.glob('daily-*.json')))
        self.assertEqual(app.load()['history'], old['history'])

    def test_upsert_tracks_start_quantity(self):
        s = app.empty_state()
        h = app.upsert_holding(s, {'name': 'X', 'symbol': 'x.ol', 'quantity': 10})
        self.assertEqual(h['created'], DAY)
        app.upsert_holding(s, {'id': h['id'], 'name': 'X', 'symbol': 'X.OL', 'quantity': 15})
        app.upsert_holding(s, {'id': h['id'], 'name': 'X', 'symbol': 'X.OL', 'quantity': 20})
        self.assertEqual(s['holdings'][0]['qty_change'], {'date': DAY, 'start_quantity': 10})


class Yahoo(unittest.TestCase):
    def test_parse_pence_dividend_split(self):
        import pandas as pd
        idx = pd.DatetimeIndex(['2026-12-03', '2026-12-04']).tz_localize('Europe/London')
        df = pd.DataFrame({'Close': [250.0, 260.0], 'Dividends': [0, 10.0], 'Stock Splits': [0, 2.0]}, index=idx)
        q = app.parse_history(df, 'GBp', 'x')
        self.assertEqual(q['currency'], 'GBP')
        self.assertAlmostEqual(q['price'], 2.6)
        self.assertEqual(q['dividends'], [{'date': '2026-12-04', 'amount': 0.1}])
        self.assertEqual(q['splits'], [{'date': '2026-12-04', 'ratio': 2.0}])

    def test_retry(self):
        calls = []
        def flaky(k):
            calls.append(k)
            if len(calls) < 3: raise OSError('rate limit')
            return 'ok'
        self.assertEqual(app.with_retry(flaky, 'X', pause=0), 'ok')
        self.assertEqual(len(calls), 3)

    def test_refresh_with_fake_fetch(self):
        app.DATA.unlink(missing_ok=True)
        s = app.empty_state()
        s['holdings'] = [holding('a', 'A.OL', 10), holding('e', 'E.HE', 100, 'EUR'), holding('x', 'GONE.OL', 1)]
        app.save(s)
        data = {'A.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 110)]),
                'E.HE': quote('EUR', [('2026-12-03', 10), ('2026-12-04', 11)]), 'EURNOK=X': EURNOK}
        def fetch(k):
            if k not in data: raise ValueError('Ingen kursdata')
            return data[k]
        st = app.refresh(fetch, retry=False)
        self.assertEqual(st['errors'], ['GONE.OL: Ingen kursdata'])
        self.assertEqual(app.load()['history'], [])
        self.assertIn('mangler verdi', st['snapshot_note'])  # GONE.OL har aldri hatt kurs
        self.assertNotIn('GONE.OL', app.load()['quotes'])
        # Når tickeren har en tidligere kurs, lagres historikk likevel, merket som gammel.
        s = app.load(); s['quotes']['GONE.OL'] = quote('NOK', [('2026-11-20', 5), ('2026-11-21', 5)]); app.save(s)
        st = app.refresh(fetch, retry=False)
        h = app.load()['history']
        self.assertEqual(len(h), 1)
        self.assertAlmostEqual(h[0]['value'], 1100 + 12870 + 5)
        self.assertEqual(h[0]['stale'], 1)
        self.assertEqual(h[0]['date'], DAY)


class Transactions(unittest.TestCase):
    def setUp(self):
        self.s = state([holding('e', 'E.HE', 150, 'EUR'), holding('n', 'N.OL', 100)],
                       {'E.HE': quote('EUR', [('2026-12-03', 10), ('2026-12-04', 12)]),
                        'N.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 120)])},
                       {'EUR': quote('NOK', [('2026-12-03', 11.5), ('2026-12-04', 12.0)])})

    def tx(self, hid, kind, d, q, p, fx=None, fee=0):
        return app.save_transaction(self.s, {'holding_id': hid, 'type': kind, 'date': d, 'quantity': q,
                                             'price': p, 'fx_rate': fx, 'fee': fee})

    def perf(self):
        r = app.rows(self.s, DAY)
        tot = app.performance(self.s, r, DAY)
        return {x['id']: x['perf'] for x in r}, tot

    def test_average_cost_and_price_fx_split(self):
        self.tx('e', 'buy', '2025-01-10', 100, 8, fx=11.0, fee=50)
        self.tx('e', 'buy', '2025-06-10', 100, 10, fx=11.5, fee=50)
        self.tx('e', 'sell', '2025-09-01', 50, 11, fx=11.8, fee=25)
        p, tot = self.perf()
        e = p['e']
        # Kjøp: 100×8×11 = 8 800 og 100×10×11,5 = 11 500 → 20 300 + 100 kurtasje, 200 stk, 1 800 EUR
        # Salg 50 stk (¼): proveny 50×11×11,8 − 25 = 6 465; kost ¼ × 20 400 = 5 100 → realisert 1 365
        self.assertAlmostEqual(e['realized'], 1365)
        self.assertTrue(e['covered'])
        self.assertAlmostEqual(e['cost'], 15300)                 # ¾ × 20 400
        self.assertAlmostEqual(e['avg_price'], 9)                # 1 350 EUR / 150
        self.assertAlmostEqual(e['avg_fx'], 20300 / 1800)
        self.assertAlmostEqual(e['value'], 150 * 12 * 12.0)      # 21 600
        self.assertAlmostEqual(e['unrealized'], 21600 - 15300)
        self.assertAlmostEqual(e['price_gain'] + e['fx_gain'] - e['fees'], e['unrealized'])
        self.assertAlmostEqual(e['price_gain'], 150 * 3 * 20300 / 1800)
        self.assertIsNotNone(e['irr'])
        self.assertAlmostEqual(tot['unrealized'], 6300)

    def test_partial_coverage(self):
        self.tx('n', 'buy', '2026-01-05', 40, 90)
        p, tot = self.perf()
        self.assertFalse(p['n']['covered'])
        self.assertAlmostEqual(p['n']['value'], 40 * 120)
        self.assertAlmostEqual(p['n']['unrealized'], 40 * 30)
        self.assertIsNone(p['n']['irr'])   # under ett år: ingen annualisering
        self.assertEqual(tot['complete'], 0)

    def test_sell_more_than_owned_rejected(self):
        self.tx('n', 'buy', '2026-01-05', 40, 90)
        with self.assertRaises(ValueError):
            self.tx('n', 'sell', '2026-02-05', 41, 100)

    def test_foreign_needs_fx_or_lookup(self):
        with self.assertRaises(ValueError):
            self.tx('e', 'buy', '2025-01-10', 1, 8)
        t = app.save_transaction(self.s, {'holding_id': 'e', 'type': 'buy', 'date': '2025-01-10', 'quantity': 1,
                                          'price': 8}, lambda c, d: (11.2, '2025-01-09'))
        self.assertEqual((t['fx_rate'], t['fx_date'], t['fx_source']), (11.2, '2025-01-09', 'Yahoo'))

    def test_future_date_rejected(self):
        with self.assertRaises(ValueError):
            self.tx('n', 'buy', '2026-12-05', 1, 1)

    def test_xirr_simple(self):
        self.assertAlmostEqual(app.xirr([('2024-01-01', -100), ('2025-01-01', 110)]), 10, delta=0.05)


class Dividends(unittest.TestCase):
    def setUp(self):
        self.s = state([holding('e', 'E.HE', 100, 'EUR')], {'E.HE': quote('EUR', [('2026-12-03', 10), ('2026-12-04', 12)])},
                       {'EUR': quote('NOK', [('2026-12-03', 11.5), ('2026-12-04', 12.0)])})
        T = lambda k, d, q, p, fx: app.save_transaction(self.s, {'holding_id': 'e', 'type': k, 'date': d, 'quantity': q, 'price': p, 'fx_rate': fx})
        T('buy', '2024-01-10', 60, 8, 11.0)
        T('buy', '2024-06-10', 60, 9, 11.5)
        T('sell', '2025-03-01', 20, 10, 11.6)

    def test_suggestions_use_shares_held_before_ex_date(self):
        divs = [{'date': '2023-05-01', 'per_share': 1.0},   # før første kjøp
                {'date': '2024-04-02', 'per_share': 0.5},   # 60 eid
                {'date': '2024-06-10', 'per_share': 0.5},   # ex samme dag som kjøp: kjøpet gir ikke rett → 60
                {'date': '2025-04-01', 'per_share': 0.6}]   # 100 eid etter salg
        fx = [{'date': '2024-03-28', 'price': 11.4}, {'date': '2024-06-07', 'price': 11.45}, {'date': '2025-04-01', 'price': 11.6}]
        sug = app.suggest_dividends(self.s, 'e', lambda sym, start: (divs, 'EUR'), lambda c, start: fx)
        self.assertEqual([(x['date'], x['quantity']) for x in sug], [('2024-04-02', 60), ('2024-06-10', 60), ('2025-04-01', 100)])
        self.assertAlmostEqual(sug[0]['gross_nok'], 60 * 0.5 * 11.4)   # FX siste før ex-dato
        self.assertAlmostEqual(sug[2]['gross_nok'], 100 * 0.6 * 11.6)
        saved = app.save_dividends(self.s, 'e', [{**sug[2], 'tax_pct': 35}])
        self.assertAlmostEqual(saved[0]['amount_nok'], 696 * 0.65)
        self.assertAlmostEqual(saved[0]['tax_nok'], 696 * 0.35)
        sug2 = app.suggest_dividends(self.s, 'e', lambda sym, start: (divs, 'EUR'), lambda c, start: fx)
        self.assertEqual(len(sug2), 2)   # det lagrede hoppes over

    def test_manual_dividend_in_total_return_and_irr(self):
        r = app.rows(self.s, DAY); before = app.performance(self.s, r, DAY)
        app.save_transaction(self.s, {'holding_id': 'e', 'type': 'dividend', 'date': '2025-05-15', 'amount_nok': 500, 'tax_nok': 150})
        r = app.rows(self.s, DAY); after = app.performance(self.s, r, DAY)
        e = r[0]['perf']
        self.assertAlmostEqual(e['dividends'], 500)
        self.assertAlmostEqual(e['total_return'], e['unrealized'] + e['realized'] + 500)
        self.assertAlmostEqual(after['dividends'], 500)
        self.assertAlmostEqual(after['total_return'] - before['total_return'], 500)
        self.assertGreater(after['irr'], before['irr'])
        self.assertAlmostEqual(e['unrealized'], r[0]['perf']['value'] - e['cost'])   # utbytte endrer ikke kostpris
        self.assertTrue(e['covered'])

    def test_manual_dividend_suppresses_suggestion(self):
        app.save_transaction(self.s, {'holding_id': 'e', 'type': 'dividend', 'date': '2025-04-20', 'amount_nok': 500})
        sug = app.suggest_dividends(self.s, 'e', lambda sym, start: ([{'date': '2025-04-01', 'per_share': 0.6}], 'EUR'),
                                    lambda c, start: [{'date': '2025-04-01', 'price': 11.6}])
        self.assertEqual(sug, [])

    def test_dividend_requires_amount(self):
        with self.assertRaises(ValueError):
            app.save_transaction(self.s, {'holding_id': 'e', 'type': 'dividend', 'date': '2025-05-15'})


class Bonus(unittest.TestCase):
    def test_ipo_with_bonus_shares(self):
        s = state([holding('v', 'IPO.OL', 2200)], {'IPO.OL': quote('NOK', [('2026-12-03', 35), ('2026-12-04', 36)])})
        app.save_transaction(s, {'holding_id': 'v', 'type': 'buy', 'date': '2022-02-16', 'quantity': 2000, 'price': 28})
        app.save_transaction(s, {'holding_id': 'v', 'type': 'bonus', 'date': '2023-03-10', 'quantity': 200})
        r = app.rows(s, DAY); tot = app.performance(s, r, DAY); p = r[0]['perf']
        self.assertTrue(p['covered'])
        self.assertAlmostEqual(p['cost'], 2000 * 28)              # bonus koster 0
        self.assertAlmostEqual(p['avg_price'], 2000 * 28 / 2200)  # snittkurs ≈ 25,45
        self.assertAlmostEqual(p['unrealized'], 2200 * 36 - 2000 * 28)
        self.assertAlmostEqual(p['invested'], 2000 * 28)
        self.assertIsNotNone(p['irr'])
        self.assertEqual(app.shares_held(s['transactions'], '2023-03-20'), 2200)
        self.assertEqual(app.shares_held(s['transactions'], '2023-03-10'), 2000)


class PendingPrice(unittest.TestCase):
    def test_pending_resolved_from_yahoo(self):
        s = state([holding('a', 'DEMOA.HE', 300, 'EUR'), holding('b', 'DEMOB.OL', 100)],
                  {'DEMOA.HE': quote('EUR', [('2026-12-03', 3), ('2026-12-04', 3.2)]),
                   'DEMOB.OL': quote('NOK', [('2026-12-03', 15), ('2026-12-04', 16)])},
                  {'EUR': quote('NOK', [('2026-12-03', 11.5), ('2026-12-04', 11.6)])})
        for hid in ('a', 'b'):
            t = app.save_transaction(s, {'holding_id': hid, 'type': 'buy', 'date': '2020-01-01', 'quantity': 300 if hid == 'a' else 100})
            self.assertIsNone(t['price'])
        r = app.rows(s, DAY); app.performance(s, r, DAY)
        self.assertIn('Venter', r[0]['perf']['error'])
        closes = {'DEMOA.HE': (6.1, '2019-12-30', 'EUR'), 'DEMOB.OL': (9.5, '2019-12-30', 'NOK')}
        done, errs = app.resolve_pending(s, lambda sym, d: closes[sym], lambda c, d: (9.86, '2019-12-31'))
        self.assertEqual(errs, [])
        for i, t in enumerate(s['transactions']):
            s['transactions'][i] = done[t['id']]
        r = app.rows(s, DAY); app.performance(s, r, DAY)
        a, b = r[0]['perf'], r[1]['perf']
        self.assertAlmostEqual(a['cost'], 300 * 6.1 * 9.86)
        self.assertAlmostEqual(b['cost'], 950)
        self.assertEqual(s['transactions'][0]['price_date'], '2019-12-30')
        self.assertEqual(s['transactions'][0]['price_source'], 'Yahoo sluttkurs')

    def test_manual_holding_requires_price(self):
        h = {**holding('m', '', 10), 'mode': 'manual', 'manual_price': 100.0}
        s = state([h], {})
        with self.assertRaises(ValueError):
            app.save_transaction(s, {'holding_id': 'm', 'type': 'buy', 'date': '2020-01-01', 'quantity': 10})

    def test_currency_mismatch_reported(self):
        s = state([holding('a', 'X.OL', 10)], {'X.OL': quote('NOK', [('2026-12-03', 3), ('2026-12-04', 3.2)])})
        app.save_transaction(s, {'holding_id': 'a', 'type': 'buy', 'date': '2020-01-01', 'quantity': 10})
        done, errs = app.resolve_pending(s, lambda sym, d: (1.0, d, 'USD'), None)
        self.assertEqual(done, {}); self.assertEqual(len(errs), 1)


class Reconstructed(unittest.TestCase):
    def setUp(self):
        self.s = state([holding('a', 'A.OL', 20)], {'A.OL': quote('NOK', [('2026-11-30', 110), ('2026-12-01', 121)])})
        self.cache = {'built': DAY, 'symbols': {'A.OL': {'currency': 'NOK', 'start': '2026-11-23',
                      'points': [['2026-11-23', 100], ['2026-11-24', 110], ['2026-11-25', 110], ['2026-11-26', 121],
                                 ['2026-11-27', 121]]},
                      app.BENCHMARK_KEY: {'currency': 'NOK', 'start': '2026-11-23', 'symbol': 'IDX.OL',
                                          'points': [['2026-11-23', 1000], ['2026-11-24', 1010], ['2026-11-26', 1050], ['2026-11-27', 1100]]}},
                      'fx': {}, 'errors': []}
        T = lambda **kw: app.save_transaction(self.s, {'holding_id': 'a', **kw})
        T(type='buy', date='2026-11-23', quantity=10, price=100)
        T(type='buy', date='2026-11-25', quantity=10, price=110)

    def test_series_and_twr(self):
        pts = app.portfolio_series(self.s, self.cache, '2026-11-27')['points']
        self.assertEqual([p['value'] for p in pts], [1000, 1100, 2200, 2420, 2420])
        self.assertEqual([p['flow'] for p in pts], [1000, 0, 1100, 0, 0])
        per = {x['period']: x for x in app.period_returns(pts, '2026-11-27')}
        alle = per['ALLE']
        self.assertAlmostEqual(alle['twr'], 21.0)              # 1,1 × 1,0 × 1,1 − 1
        self.assertAlmostEqual(alle['gain'], 2420 - 2100)
        self.assertAlmostEqual(alle['net_buys'], 2100)
        self.assertTrue(per['5Å']['partial'])
        self.assertFalse(per['1U']['partial'] if per['1U']['from'] != '2026-11-23' else False)

    def test_ytd_and_single_holding(self):
        pts = app.portfolio_series(self.s, self.cache, '2026-11-27')['points']
        per = {x['period']: x for x in app.period_returns(pts, '2026-11-27')}
        self.assertTrue(per['YTD']['partial'])        # første kjøp i 2026 → fra start
        self.assertAlmostEqual(per['YTD']['twr'], per['ALLE']['twr'])
        one = app.portfolio_series(self.s, self.cache, '2026-11-27', only='a')['points']
        self.assertEqual([p['value'] for p in one], [p['value'] for p in pts])
        self.assertEqual(app.portfolio_series(self.s, self.cache, '2026-11-27', only='x')['points'], [])

    def test_one_week_window(self):
        pts = app.portfolio_series(self.s, self.cache, '2026-11-27')['points']
        # Fra 24.11 (verdi 1 100): kjøp 1 100 den 25., +10 % den 26.
        per = {x['period']: x for x in app.period_returns(pts, '2026-12-01')}
        w = per['1U']
        self.assertEqual(w['from'], '2026-11-24')
        self.assertAlmostEqual(w['twr'], 10.0)
        self.assertAlmostEqual(w['gain'], 2420 - 1100 - 1100)

    def test_dividend_counts_as_return(self):
        app.save_transaction(self.s, {'holding_id': 'a', 'type': 'dividend', 'date': '2026-11-27', 'amount_nok': 242})
        pts = app.portfolio_series(self.s, self.cache, '2026-11-27')['points']
        self.assertAlmostEqual(pts[-1]['flow'], -242)
        alle = {x['period']: x for x in app.period_returns(pts, '2026-11-27')}['ALLE']
        self.assertAlmostEqual(alle['twr'], (1.21 * 1.1 - 1) * 100)   # 10 % utbytte siste dag
        self.assertAlmostEqual(alle['gain'], 320 + 242)
        self.assertAlmostEqual(alle['dividends'], 242)

    def test_fx_and_live_quotes(self):
        s = state([holding('e', 'E.HE', 10, 'EUR')], {'E.HE': quote('EUR', [('2026-12-03', 10), ('2026-12-04', 11)])},
                  {'EUR': quote('NOK', [('2026-12-03', 11.5), ('2026-12-04', 12.0)])})
        app.save_transaction(s, {'holding_id': 'e', 'type': 'buy', 'date': '2026-12-02', 'quantity': 10, 'price': 9, 'fx_rate': 11.0})
        c = {'symbols': {'E.HE': {'currency': 'EUR', 'start': '2026-12-02', 'points': [['2026-12-02', 9.5]]}},
             'fx': {'EUR': {'currency': 'NOK', 'start': '2026-12-02', 'points': [['2026-12-02', 11.2]]}}}
        pts = app.portfolio_series(s, c, DAY)['points']
        self.assertEqual([p['date'] for p in pts], ['2026-12-02', '2026-12-03', '2026-12-04'])
        self.assertAlmostEqual(pts[0]['value'], 10 * 9.5 * 11.2)
        self.assertAlmostEqual(pts[-1]['value'], 10 * 11 * 12.0)    # live kurs og FX
        self.assertFalse(any(p['estimated'] for p in pts))

    def test_missing_market_data_uses_transaction_price(self):
        s = state([holding('n', 'NEW.OL', 5)], {})
        app.save_transaction(s, {'holding_id': 'n', 'type': 'buy', 'date': '2026-12-01', 'quantity': 5, 'price': 40})
        ser = app.portfolio_series(s, {'symbols': {}, 'fx': {}}, DAY)
        self.assertEqual([p['value'] for p in ser['points']], [200] * 4)
        self.assertEqual(ser['estimated_days'], 4)

    def test_cache_stale(self):
        self.assertFalse(app.cache_stale(self.s, self.cache, DAY))
        self.assertTrue(app.cache_stale(self.s, {**self.cache, 'built': '2026-12-03T10:00'}, DAY))
        app.save_transaction(self.s, {'holding_id': 'a', 'type': 'buy', 'date': '2026-11-01', 'quantity': 1, 'price': 90})
        self.assertTrue(app.cache_stale(self.s, self.cache, DAY))

    def test_rebuild_with_fake_fetch(self):
        c = app.rebuild_cache(self.s, lambda sym, start: ('NOK', [['2026-11-23', 100.0]]))
        self.assertEqual(c['symbols']['A.OL']['start'], '2026-11-23')
        self.assertEqual(c['errors'], [])

    def test_twr_index_matches_periods(self):
        pts = app.portfolio_series(self.s, self.cache, '2026-11-27')['points']
        idx = app.twr_index(pts)
        # Håndregnet: 1 · 1,1 · (2200−1100−1100)/2200=0 → 1,1 · 1,1 → 1,21 · 1,21
        for a, b in zip(idx, [1.0, 1.1, 1.1, 1.21, 1.21]):
            self.assertAlmostEqual(a, b)
        per = {x['period']: x for x in app.period_returns(pts, '2026-12-01')}
        self.assertAlmostEqual((idx[-1] / idx[1] - 1) * 100, per['1U']['twr'])    # fra 24.11

    def test_benchmark_periods(self):
        view = app.history_view(self.s, self.cache, '2026-12-01')
        b = view['benchmark']
        self.assertEqual(b['symbol'], 'IDX.OL')
        self.assertAlmostEqual(b['periods']['ALLE'], 10.0)                      # 1100 / 1000 − 1
        self.assertAlmostEqual(b['periods']['1U'], (1100 / 1010 - 1) * 100)     # fra 24.11
        self.assertEqual(b['levels'], [1000, 1010, 1010, 1050, 1100, 1100, 1100])   # 25.11 bruker 24.11; 30.11 og 1.12 bruker 27.11
        self.assertIsNone(app.history_view(self.s, self.cache, '2026-12-01', only='a')['benchmark'])
        self.assertIsNone(app.history_view(self.s, {**self.cache, 'symbols': {'A.OL': self.cache['symbols']['A.OL']}}, '2026-12-01')['benchmark'])

    def test_benchmark_fallback_and_failure(self):
        def fetch(sym, start):
            if sym == 'OSEBX.OL':
                raise ValueError('ukjent')
            return 'NOK', [['2026-11-23', 5.0]]
        old = app.BENCHMARK_SYMBOLS
        app.BENCHMARK_SYMBOLS = ['OSEBX.OL', 'ALT.OL']
        try:
            c = app.rebuild_cache(self.s, fetch)
            self.assertEqual(c['symbols'][app.BENCHMARK_KEY]['symbol'], 'ALT.OL')
            c = app.rebuild_cache(self.s, lambda sym, start: (_ for _ in ()).throw(ValueError('nei')) if sym != 'A.OL' else ('NOK', [['2026-11-23', 1.0]]))
            self.assertTrue(any(e.startswith('Indeks:') for e in c['errors']))
            c['built'] = DAY
            self.assertFalse(app.cache_stale(self.s, c, DAY))     # ikke bygg på nytt hele dagen fordi indeksen feilet
        finally:
            app.BENCHMARK_SYMBOLS = old


class Import(unittest.TestCase):
    HEAD = ['Id', 'Bokføringsdag', 'Handelsdag', 'Oppgjørsdag', 'Portefølje', 'Transaksjonstype', 'Verdipapir', 'ISIN', 'Antall', 'Kurs',
            'Rente', 'Totale Avgifter', 'Valuta', 'Beløp', 'Valuta', 'Kjøpsverdi', 'Valuta', 'Resultat', 'Valuta', 'Totalt antall',
            'Saldo', 'Vekslingskurs', 'Transaksjonstekst', 'Makuleringsdato']

    def csv(self, rows):
        line = lambda r: '\t'.join(r)
        body = [line(self.HEAD)] + [line([r.get('id', ''), r['d'], r['d'], r['d'], '123', r['t'], r.get('n', ''), r.get('isin', ''), r.get('q', ''),
                r.get('p', ''), '', r.get('fee', ''), 'NOK', r.get('a', ''), 'NOK', '', '', '', '', '', '', r.get('vk', ''), '', r.get('cx', '')]) for r in rows]
        return ('\n'.join(body)).encode('utf-16')    # som Nordnet: UTF-16 med BOM, tabulator

    def setUp(self):
        self.s = state([holding('n', 'N.OL', 10), holding('d', 'D.CO', 100, 'DKK')],
                       {'N.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 100)]), 'D.CO': quote('DKK', [('2026-12-03', 50), ('2026-12-04', 50)])},
                       fx={'DKK': quote('NOK', [('2026-12-03', 1.6), ('2026-12-04', 1.6)])})
        self.s['holdings'][0]['isin'] = 'NO0000000001'
        self.s['holdings'][0]['name'] = 'Norsk ASA'
        self.s['holdings'][1]['name'] = 'Dansk Selskab B A/S'

    def test_numbers_dates_kinds(self):
        self.assertEqual(app.import_number('1 234,56'), 1234.56)
        self.assertEqual(app.import_number('1.234,56'), 1234.56)
        self.assertEqual(app.import_number('-1,234.5'), -1234.5)
        self.assertEqual(app.import_number('12,5'), 12.5)
        self.assertIsNone(app.import_number(''))
        self.assertEqual(app.import_date('03.12.2026'), '2026-12-03')
        self.assertEqual(app.import_date('2026-12-03'), '2026-12-03')
        self.assertEqual([app.import_kind(x) for x in ('KJØPT', 'SOLGT', 'UTBYTTE', 'KUPONGSKATT', 'INNSKUDD', 'TILBAKEBETALING KILDESKATT')],
                         ['buy', 'sell', 'dividend', 'tax', None, None])

    def test_preview_nordnet(self):
        raw = self.csv([
            {'id': '1', 'd': '2026-11-02', 't': 'KJØPT', 'n': 'Norsk ASA', 'isin': 'NO0000000001', 'q': '10', 'p': '95,5', 'fee': '49', 'a': '-1 004,00'},
            # DKK-kjøp: 100 × 50 DKK, beløp 8 099 NOK inkl. 99 kurtasje → FX = (8 099 − 99) / 5 000 = 1,6
            {'id': '2', 'd': '2026-11-03', 't': 'KJØPT', 'n': 'Dansk Selskab B', 'q': '100', 'p': '50', 'fee': '99', 'a': '-8 099', 'vk': '1,6'},
            {'id': '3', 'd': '2026-11-20', 't': 'UTBYTTE', 'n': 'Dansk Selskab B', 'q': '100', 'a': '400'},
            {'id': '4', 'd': '2026-11-20', 't': 'KUPONGSKATT', 'n': 'Dansk Selskab B', 'a': '-108'},
            {'id': '5', 'd': '2026-11-21', 't': 'INNSKUDD', 'a': '5000'},
            {'id': '6', 'd': '2026-11-22', 't': 'SOLGT', 'n': 'Norsk ASA', 'isin': 'NO0000000001', 'q': '1', 'p': '99', 'fee': '1', 'a': '98', 'cx': '2026-11-23'},
        ])
        rows = {r['line']: r for r in app.import_preview(self.s, raw)}
        a = rows[2]
        self.assertEqual((a['type'], a['holding_id'], a['match'], a['quantity'], a['price'], a['fx_rate'], a['fee_nok']), ('buy', 'n', 'isin', 10, 95.5, 1.0, 49))
        b = rows[3]
        self.assertEqual((b['holding_id'], b['match'], b['currency']), ('d', 'navn', 'DKK'))
        self.assertAlmostEqual(b['fx_rate'], 1.6)
        c = rows[4]
        self.assertEqual((c['type'], c['amount_nok'], c['tax_nok']), ('dividend', 292, 108))   # netto = 400 − 108
        self.assertNotIn(5, rows)                       # skattelinjen er slått sammen med utbyttet
        self.assertEqual(rows[6]['skip'], 'Ikke kjøp, salg eller utbytte')
        self.assertEqual(rows[7]['skip'], 'Makulert')

    def test_save_and_duplicates(self):
        raw = self.csv([
            {'id': '9', 'd': '2026-11-02', 't': 'KJØPT', 'n': 'Norsk ASA', 'isin': 'NO0000000001', 'q': '10', 'p': '95,5', 'fee': '49', 'a': '-1 004'},
            {'id': '10', 'd': '2026-11-05', 't': 'SOLGT', 'n': 'Norsk ASA', 'isin': 'NO0000000001', 'q': '4', 'p': '100', 'fee': '10', 'a': '390'},
        ])
        items = [r for r in app.import_preview(self.s, raw) if not r['skip']]
        app.import_save(self.s, list(reversed(items)))      # salg før kjøp i lista: sorteres etter dato
        txs = [t for t in self.s['transactions'] if t['holding_id'] == 'n']
        self.assertEqual([(t['type'], t['quantity'], t['import_id']) for t in txs], [('buy', 10, '9'), ('sell', 4, '10')])
        self.assertEqual(txs[0]['fee_nok'], 49)
        dk = [r for r in app.import_preview(self.s, self.csv([{'d': '2026-11-03', 't': 'KJØPT', 'n': 'Dansk Selskab B', 'isin': 'DK0000000002', 'q': '1', 'p': '50', 'fee': '0', 'a': '-80'}])) if not r['skip']]
        app.import_save(self.s, dk)
        self.assertEqual(self.s['holdings'][1]['isin'], 'DK0000000002')          # ISIN lagres for neste import
        again = app.import_preview(self.s, raw)
        self.assertTrue(all(r['duplicate'] for r in again))
        # Alt eller ingenting: salg av mer enn eid feiler, og ingenting lagres
        n = len(self.s['transactions'])
        bad = self.csv([{'d': '2026-11-06', 't': 'SOLGT', 'n': 'Norsk ASA', 'isin': 'NO0000000001', 'q': '50', 'p': '100', 'a': '5000'}])
        with self.assertRaises(ValueError):
            app.import_save(self.s, [r for r in app.import_preview(self.s, bad) if not r['skip']])
        self.assertEqual(len(self.s['transactions']), n)

    def test_semicolon_utf8_and_bad_file(self):
        txt = 'Handelsdag;Transaksjonstype;Verdipapir;Antall;Kurs;Beløp\n03.11.2026;Kjøp;Norsk ASA;5;100,00;-500\n'
        rows = app.import_preview(self.s, txt.encode('utf-8-sig'))
        self.assertEqual((rows[0]['type'], rows[0]['holding_id'], rows[0]['quantity']), ('buy', 'n', 5))
        unknown = 'Handelsdag;Transaksjonstype;Verdipapir;Antall;Kurs\n03.11.2026;Kjøp;Ukjent;5;1\n'
        self.assertIsNone(app.import_preview(self.s, unknown.encode())[0]['holding_id'])
        with self.assertRaises(ValueError):
            app.import_preview(self.s, 'a,b,c\n1,2,3'.encode())


class DividendSummary(unittest.TestCase):
    def test_summary(self):
        s = state([holding('a', 'A.OL', 100), holding('b', 'B.DE', 10, 'EUR'), holding('c', 'C.OL', 5)],
                  {'A.OL': quote('NOK', [('2026-12-03', 200), ('2026-12-04', 200)]), 'B.DE': quote('EUR', [('2026-12-03', 50), ('2026-12-04', 50)]),
                   'C.OL': quote('NOK', [('2026-12-03', 10), ('2026-12-04', 10)])},
                  fx={'EUR': EURNOK})
        T = lambda **kw: app.save_transaction(s, kw)
        T(holding_id='a', type='buy', date='2024-01-02', quantity=100, price=160)
        T(holding_id='a', type='dividend', date='2025-05-10', amount_nok=500)
        T(holding_id='a', type='dividend', date='2026-05-10', amount_nok=700)
        T(holding_id='a', type='dividend', date='2026-11-10', amount_nok=300)
        r = app.rows(s, DAY)
        meta = {'A.OL': {'div_rate': 12.0, 'div_ccy': 'NOK', 'ex_date': '2026-12-10', 'pay_date': '2026-12-20'},
                'B.DE': {'div_rate': 2.0, 'div_ccy': 'EUR', 'ex_date': '2026-11-01'},
                'C.OL': {'div_rate': 1.0, 'div_ccy': 'USD'}}           # annen valuta enn kursen: utelates
        for x in r:
            x['meta'] = app.holding_meta(x, meta)
        app.performance(s, r, DAY)
        d = app.dividend_summary(s, r, DAY)
        self.assertEqual(d['by_year'], {'2025': 500, '2026': 1000})
        self.assertEqual(d['by_month']['2026-11'], 300)
        self.assertEqual(d['ttm'], 1000)                                  # 10.05.2026 og 10.11.2026 (> 04.12.2025)
        f = {x['id']: x for x in d['forecast']}
        self.assertAlmostEqual(f['a']['annual_nok'], 1200)                # 100 × 12 × 1
        self.assertAlmostEqual(f['b']['annual_nok'], 10 * 2 * 11.7)       # 234
        self.assertNotIn('c', f)
        self.assertAlmostEqual(f['a']['yield'], 6.0)                      # 12 / 200
        self.assertAlmostEqual(f['a']['yield_on_cost'], 1200 / 16000 * 100)
        self.assertAlmostEqual(d['forecast_total'], 1434)
        self.assertAlmostEqual(d['forward_yield'], 1434 / (20000 + 10 * 50 * 11.7) * 100)
        self.assertEqual([u['id'] for u in d['upcoming']], ['a'])          # ex-dato 01.11 er passert
        self.assertAlmostEqual(d['upcoming'][0]['est_nok'], 1200)

    def test_meta_from_info(self):
        m = app.meta_from_info({'website': 'https://www.x.co.uk', 'sector': 'Energy', 'country': 'United Kingdom',
                                'currency': 'GBp', 'dividendRate': 25.0, 'exDividendDate': 1767225600})
        self.assertEqual((m['domain'], m['sector'], m['country'], m['div_ccy']), ('x.co.uk', 'Energi', 'Storbritannia', 'GBP'))
        self.assertAlmostEqual(m['div_rate'], 0.25)                        # pence → pund
        self.assertEqual(m['ex_date'], '2026-01-01')
        self.assertIsNone(app.meta_from_info({})['div_rate'])


class Meta(unittest.TestCase):
    def test_domain_of(self):
        self.assertEqual(app.domain_of('https://www.example.com/om-oss'), 'example.com')
        self.assertEqual(app.domain_of('Example.NO'), 'example.no')
        self.assertEqual(app.domain_of('http://ir.example.co.uk'), 'ir.example.co.uk')
        self.assertEqual(app.domain_of('ikke et domene'), '')
        self.assertEqual(app.domain_of(None), '')

    def test_refresh_meta_and_due(self):
        s = state([holding('a', 'A.OL', 1), holding('b', 'B.OL', 1)], {})
        self.assertEqual(app.meta_due(s, {}, DAY), ['A.OL', 'B.OL'])
        def fetch(sym):
            if sym == 'B.OL':
                raise ValueError('nede')
            return {'domain': 'a.no', 'sector': 'Energi', 'industry': '', 'country': 'Norge'}
        m = app.refresh_meta(s, {}, fetch, DAY)
        self.assertEqual(m['A.OL']['sector'], 'Energi')
        self.assertIn('error', m['B.OL'])
        self.assertEqual(app.meta_due(s, m, DAY), [])
        self.assertEqual(app.meta_due(s, m, '2026-12-20'), ['B.OL'])          # feil prøves igjen etter 7 dager
        self.assertEqual(app.meta_due(s, m, '2027-01-10'), ['A.OL', 'B.OL'])  # info fornyes etter 30 dager
        # Feiler et nytt oppslag, beholdes gammel info
        m2 = app.refresh_meta(s, m, lambda sym: (_ for _ in ()).throw(ValueError('x')), '2027-01-10')
        self.assertEqual(m2['A.OL']['sector'], 'Energi')

    def test_holding_meta_and_website(self):
        meta = {'A.OL': {'domain': 'yahoo-side.no', 'sector': 'Finans', 'country': 'Norge', 'fetched': DAY}}
        h = holding('a', 'A.OL', 1)
        self.assertEqual(app.holding_meta(h, meta), {'domain': 'yahoo-side.no', 'sector': 'Finans', 'country': 'Norge', 'fetched': DAY})
        self.assertEqual(app.holding_meta({**h, 'website': 'egen.no'}, meta)['domain'], 'egen.no')
        s = state([], {})
        x = app.upsert_holding(s, {'name': 'X', 'symbol': 'X.OL', 'quantity': 1, 'website': 'https://www.x-firma.no/'})
        self.assertEqual(x['website'], 'x-firma.no')
        with self.assertRaises(ValueError):
            app.upsert_holding(s, {'name': 'Y', 'symbol': 'Y.OL', 'quantity': 1, 'website': 'tull tull'})


if __name__ == '__main__':
    unittest.main()


class RemoteAccess(unittest.TestCase):
    """PIN-innlogging for fjerntilgang (Tailscale): uten økt skal ingenting leveres."""
    def setUp(self):
        import threading, http.server
        self.old = (app.REMOTE, app.PIN)
        app.REMOTE, app.PIN = True, 'hemmelig1'
        app.SESSIONS.clear(); app.FAILS.clear()
        self.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        app.REMOTE, app.PIN = self.old

    def req(self, path, body=None, cookie=None):
        import urllib.request, urllib.error
        r = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=None if body is None else json.dumps(body).encode(),
                                   headers={'Content-Type': 'application/json', **({'Cookie': cookie} if cookie else {})})
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k): return None
        try:
            return urllib.request.build_opener(NoRedirect).open(r)
        except urllib.error.HTTPError as e:
            return e

    def test_blocked_without_login(self):
        self.assertEqual(self.req('/api/state').code, 401)
        self.assertEqual(self.req('/').code, 302)
        self.assertEqual(self.req('/api/refresh', {}).code, 401)

    def test_wrong_pin_and_lockout(self):
        for _ in range(5):
            self.assertEqual(self.req('/login', {'pin': 'feil'}).code, 401)
        self.assertEqual(self.req('/login', {'pin': 'hemmelig1'}).code, 429)

    def test_login_gives_access(self):
        r = self.req('/login', {'pin': 'hemmelig1'})
        self.assertEqual(r.status, 200)
        cookie = r.headers['Set-Cookie'].split(';')[0]
        self.assertIn('HttpOnly', r.headers['Set-Cookie'])
        self.assertEqual(self.req('/', cookie=cookie).status, 200)


class AssetClass(unittest.TestCase):
    def test_default_and_validation(self):
        s = {'holdings': []}
        h = app.upsert_holding(s, {'name': 'A', 'type': 'Aksje', 'account': 'X', 'quantity': 1, 'mode': 'manual', 'manual_price': 10, 'currency': 'NOK'})
        self.assertEqual(h['asset_class'], 'Aksjer')
        f = app.upsert_holding(s, {'name': 'F', 'type': 'Fond', 'account': 'X', 'quantity': 1, 'mode': 'manual', 'manual_price': 10, 'currency': 'NOK', 'asset_class': 'Renter'})
        self.assertEqual(f['asset_class'], 'Renter')
        kept = app.upsert_holding(s, {'id': f['id'], 'name': 'F', 'type': 'Fond', 'account': 'X', 'quantity': 2, 'mode': 'manual', 'manual_price': 10, 'currency': 'NOK'})
        self.assertEqual(kept['asset_class'], 'Renter')
        with self.assertRaises(ValueError):
            app.upsert_holding(s, {'name': 'G', 'type': 'Fond', 'account': 'X', 'quantity': 1, 'mode': 'manual', 'manual_price': 10, 'currency': 'NOK', 'asset_class': 'Tull'})


class FundSymbols(unittest.TestCase):
    def test_match_only_close_price_same_currency(self):
        s = {'holdings': []}
        f = app.upsert_holding(s, {'name': 'Fond X', 'type': 'Fond', 'account': 'A', 'quantity': 10, 'mode': 'manual',
                                   'manual_price': 100, 'currency': 'NOK', 'isin': 'NO0000000001'})
        hits = {'NO0000000001': [{'symbol': 'WRONG.IR', 'name': 'X klasse B'}, {'symbol': 'RIGHT.IR', 'name': 'X klasse A'}],
                'Fond X': [{'symbol': 'USD.IR', 'name': 'X USD'}]}
        prices = {'WRONG.IR': (130, '2026-12-03', 'NOK'), 'RIGHT.IR': (101.5, '2026-12-03', 'NOK'), 'USD.IR': (100, '2026-12-03', 'USD')}
        r = app.find_fund_symbols(s, search=lambda q: hits.get(q, []), close=lambda sym, d: prices[sym], day='2026-12-04')
        self.assertEqual(r[0]['best']['symbol'], 'RIGHT.IR')
        self.assertEqual([c['symbol'] for c in r[0]['candidates']], ['RIGHT.IR', 'WRONG.IR'])
        prices['RIGHT.IR'] = (120, '2026-12-03', 'NOK')
        r = app.find_fund_symbols(s, search=lambda q: hits.get(q, []), close=lambda sym, d: prices[sym], day='2026-12-04')
        self.assertIsNone(r[0]['best'])
        app.apply_fund_symbols(s, [{'id': f['id'], 'symbol': 'RIGHT.IR'}])
        self.assertEqual((s['holdings'][0]['mode'], s['holdings'][0]['symbol']), ('yahoo', 'RIGHT.IR'))


class MobileCrypto(unittest.TestCase):
    """Mobilsiden: data krypteres med passordet; feil passord gir ingenting, og klartekst lekker ikke."""
    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'mobile'))
        try:
            import crypto
        except ImportError:
            self.skipTest('cryptography ikke installert')
        self.c = crypto

    def test_roundtrip_and_wrong_password(self):
        data = json.dumps({'name': 'Demo Energi', 'qty': 100}).encode()
        box = self.c.encrypt(data, 'riktig-passord-123')
        self.assertNotIn('Demo', json.dumps(box))
        self.assertEqual(self.c.decrypt(box, 'riktig-passord-123'), data)
        with self.assertRaises(Exception):
            self.c.decrypt(box, 'feil-passord-1234')
        self.assertNotEqual(box['salt'], self.c.encrypt(data, 'riktig-passord-123')['salt'])


class KeepNewest(unittest.TestCase):
    """En Yahoo-serie som mangler siste dag skal ikke flytte kursen bakover i tid."""
    def test_older_fetch_keeps_newer_close(self):
        old = quote('NOK', [('2026-12-03', 100), ('2026-12-04', 102), ('2026-12-07', 105)])
        new = quote('NOK', [('2026-12-03', 100), ('2026-12-04', 102.5)])
        m = app.keep_newest(old, new)
        self.assertEqual((m['date'], m['price']), ('2026-12-07', 105))
        self.assertEqual(m['previous'], {'date': '2026-12-04', 'price': 102.5})   # ny data vinner for overlappende dager
        self.assertEqual([p['date'] for p in m['points']], ['2026-12-03', '2026-12-04', '2026-12-07'])

    def test_newer_fetch_replaces(self):
        old = quote('NOK', [('2026-12-03', 100), ('2026-12-04', 102)])
        new = quote('NOK', [('2026-12-04', 102), ('2026-12-07', 104)])
        self.assertIs(app.keep_newest(old, new), new)
        self.assertIs(app.keep_newest(None, new), new)

    def test_currency_change_takes_new(self):
        old = quote('NOK', [('2026-12-04', 1), ('2026-12-07', 2)])
        new = quote('EUR', [('2026-12-03', 1), ('2026-12-04', 1)])
        self.assertIs(app.keep_newest(old, new), new)

    def test_refresh_does_not_go_back(self):
        s = state([holding('a', 'AAA.OL', 10)], {'AAA.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 110)])})
        app.save(s)
        stale = quote('NOK', [('2026-12-02', 95), ('2026-12-03', 100)])
        r = app.refresh(fetch=lambda k: stale, retry=False)
        self.assertEqual(r['holdings'][0]['date'], '2026-12-04')
        self.assertEqual(r['holdings'][0]['price'], 110)


class FillFromMeta(unittest.TestCase):
    """Hull i Yahoos dagsserie tettes med regularMarketPrice, previousClose og timesdata."""
    def meta(self, price, ts, cur='NOK', prev=None):
        return {'currency': cur, 'regularMarketPrice': price, 'regularMarketTime': ts, 'previousClose': prev,
                'exchangeTimezoneName': 'Europe/Oslo'}

    def ts(self, d, h=16):
        return app.datetime.fromisoformat(d).replace(hour=h, tzinfo=app.TZ).timestamp()

    def test_fills_missing_last_day(self):
        q = quote('NOK', [('2026-12-02', 100), ('2026-12-03', 102)])
        r = app.fill_from_meta(q, self.meta(105, self.ts('2026-12-04')))
        self.assertEqual((r['date'], r['price'], r['filled']), ('2026-12-04', 105, ['2026-12-04']))
        self.assertEqual(r['previous'], {'date': '2026-12-03', 'price': 102})

    def test_yesterday_missing_uses_previous_close(self):
        # som Clas Ohlson 08.12: dagsserien har fredag 549,5, mangler mandag; i dag handles det 542, previousClose 547
        q = quote('SEK', [('2026-12-03', 513), ('2026-12-04', 549.5)])
        intraday = {'2026-12-03': 513, '2026-12-04': 549.5, '2026-12-07': 546.5, '2026-12-08': 542}
        app.today = lambda: '2026-12-08'
        try:
            r = app.fill_from_meta(q, self.meta(542, self.ts('2026-12-08', 9), 'SEK', prev=547), intraday)
            self.assertEqual([(p['date'], p['price']) for p in r['points'][-3:]], [('2026-12-04', 549.5), ('2026-12-07', 547), ('2026-12-08', 542)])
            self.assertEqual(r['filled'], ['2026-12-07', '2026-12-08'])
        finally:
            app.today = lambda: DAY

    def test_other_gap_from_intraday_and_existing_close_kept(self):
        q = quote('NOK', [('2026-12-01', 99), ('2026-12-03', 102)])
        # previousClose (offisiell) går foran timekursen for dagen før; dagens sluttkurs i dagsserien beholdes
        r = app.fill_from_meta(q, self.meta(102, self.ts('2026-12-03'), prev=101), {'2026-12-02': 100.5, '2026-12-03': 102.4})
        self.assertEqual([(p['date'], p['price']) for p in r['points']], [('2026-12-01', 99), ('2026-12-02', 101), ('2026-12-03', 102)])
        # uten previousClose brukes timekursen
        r = app.fill_from_meta(q, self.meta(102, self.ts('2026-12-03')), {'2026-12-02': 100.5})
        self.assertEqual(r['points'][1], {'date': '2026-12-02', 'price': 100.5})

    def test_minor_units_scaled(self):
        q = quote('GBP', [('2026-12-03', 2.0)])
        self.assertAlmostEqual(app.fill_from_meta(q, self.meta(210, self.ts('2026-12-04'), 'GBp'))['price'], 2.10)

    def test_no_change_when_complete_or_bad_meta(self):
        q = quote('NOK', [('2026-12-03', 102), ('2026-12-04', 103)])
        self.assertIs(app.fill_from_meta(q, self.meta(105, self.ts('2026-12-04'), prev=102)), q)
        q2 = quote('NOK', [('2026-12-03', 102)])
        self.assertIs(app.fill_from_meta(q2, self.meta(float('nan'), self.ts('2026-12-04'))), q2)
        self.assertIs(app.fill_from_meta(q2, self.meta(105, None)), q2)
        self.assertIs(app.fill_from_meta(q2, self.meta(105, self.ts('2026-12-07'))), q2)   # fram i tid


class MidnightCutoff(unittest.TestCase):
    """«I dag» fra midnatt: før børsen åpner er kursendringen 0, bare valuta siden midnatt slår ut."""
    def test_morning_before_open_only_fx(self):
        # fredag morgen: siste aksjekurs torsdag 10 EUR; EURNOK 11,5 torsdag, 11,7 nå (fredag)
        s = state([holding('e', 'E.HE', 100, 'EUR')], {'E.HE': quote('EUR', [('2026-12-02', 9), ('2026-12-03', 10)])}, {'EUR': EURNOK})
        r = row(s, 'e')
        self.assertAlmostEqual(r['daily_price'], 0)
        self.assertAlmostEqual(r['daily_fx'], 200)          # 100 × 10 × (11,7 − 11,5)
        self.assertAlmostEqual(r['daily_pnl'], 200)
        self.assertAlmostEqual(r['change'], 0)              # lokal valuta uendret
        self.assertEqual(r['daily_date'], DAY)

    def test_weekend_is_zero(self):
        # lørdag: alt fra fredag og tidligere er referanse, ingenting endres
        s = state([holding('e', 'E.HE', 100, 'EUR'), holding('a', 'A.OL', 10)],
                  {'E.HE': quote('EUR', [('2026-12-03', 10), ('2026-12-04', 11)]), 'A.OL': quote('NOK', [('2026-12-03', 100), ('2026-12-04', 95)])},
                  {'EUR': EURNOK})
        for r in app.rows(s, '2026-12-05'):
            self.assertAlmostEqual(r['daily_pnl'], 0)
            self.assertEqual(r['daily_ref_date'], '2026-12-04')

    def test_fund_nav_from_yesterday_not_today(self):
        # fondskurs for torsdag publisert fredag morgen: hører til torsdag, ikke «i dag»
        r = row(state([holding('f', 'F.IR', 10)], {'F.IR': quote('NOK', [('2026-12-02', 100), ('2026-12-03', 103)])}), 'f')
        self.assertAlmostEqual(r['daily_pnl'], 0)
        self.assertFalse(r['daily_traded'])

    def test_quantity_bought_today_not_pnl(self):
        h = holding('a', 'A.OL', 30, qty_change={'date': DAY, 'start_quantity': 10})
        r = row(state([h], {'A.OL': quote('NOK', [('2026-12-03', 100)])}), 'a')
        self.assertAlmostEqual(r['daily_pnl'], 0)
        self.assertEqual(r['daily_quantity'], 10)
