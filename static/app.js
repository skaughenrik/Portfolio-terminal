'use strict';
const $ = id => document.getElementById(id);
const nf = (v, d = 0) => v == null ? '—' : new Intl.NumberFormat('nb-NO', {minimumFractionDigits: d, maximumFractionDigits: d}).format(v);
const qty = v => new Intl.NumberFormat('nb-NO', {maximumFractionDigits: 8}).format(v);
const signed = (v, d = 0) => v == null ? '—' : `${v > 0 ? '+' : ''}${nf(v, d)}`;
const tone = v => v > 0 ? 'pos' : v < 0 ? 'neg' : '';
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const localDate = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const sum = (xs, f) => xs.reduce((a, x) => a + f(x), 0);

let data = {holdings: [], history: [], errors: [], transactions: []}, period = '1Å', dPeriod = '1Å', busy = false, error = '', txHolding = null, detail = null;
let sortKey = 'value', sortDir = -1, group = 'alle';
const expanded = new Set();
const fmtDate = d => d ? `${d.slice(8, 10)}.${d.slice(5, 7)}.${d.slice(0, 4)}` : '—';
const pct = (v, d = 2) => v == null ? '—' : signed(v, d) + ' %';

async function api(path, body) {
  const r = await fetch('/api/' + path, body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const j = await r.json();
  if (!r.ok) throw Error(j.error || 'Ukjent feil');
  return j;
}

// Merkelapper for datakvalitet. Gamle eller usikre data skal aldri se ut som dagens.
function tags(h) {
  const t = [];
  if (h.status === 'missing') t.push(['MANGLER KURS', 'bad', 'Ingen kurs tilgjengelig']);
  if (h.status === 'stale') t.push(['GAMMEL', 'warn', `Siste kurs ${h.date}, forventet minst ${data.expected_date}`]);
  if (h.status === 'manual') t.push([`MANUELL ${h.manual_age} D`, 'info', 'Manuell kurs registrert ' + h.date]);
  if (h.status === 'manual_stale') t.push([`MANUELL ${h.manual_age ?? '?'} D`, 'warn', 'Manuell kurs er eldre enn 7 dager. Oppdater kursen.']);
  const f = new Set(h.flags || []);
  if (f.has('fetch_failed')) t.push(['HENTING FEILET', 'warn', 'Siste henting feilet. Viser sist lagrede kurs.']);
  if (f.has('fx_missing')) t.push(['FX MANGLER', 'bad', `Ingen ${h.currency}NOK-kurs`]);
  if (f.has('fx_stale')) t.push(['FX GAMMEL', 'warn', `Valutakurs fra ${h.fx_date}`]);
  else if (f.has('fx_fetch_failed')) t.push(['FX FEILET', 'warn', `Henting av ${h.currency}NOK feilet. Bruker lagret kurs fra ${h.fx_date}.`]);
  if (f.has('split')) t.push(['SPLIT', 'warn', 'Aksjesplitt siste 30 dager: ' + (h.splits || []).map(s => `${s.date} ×${s.ratio}`).join(', ') + '. Kontroller at antall er justert.']);
  if (f.has('ex_dividend')) t.push(['EX-UTBYTTE', 'info', `Ex-utbytte ${nf(h.dividend_nok, 0)} kr. Kursfallet skyldes utbyttet; utbyttet er ikke med i endringen.`]);
  if (f.has('quantity_changed')) t.push(['ANTALL ENDRET', 'info', `Dagens endring gjelder ${qty(h.daily_quantity)} stk eid ved forrige sluttkurs. Kjøp/salg i dag er ikke med.`]);
  if (f.has('new_today')) t.push(['NY', 'info', 'Registrert i dag. Endringen forutsetter at posisjonen var eid ved forrige sluttkurs.']);
  return t.map(([label, cls, title]) => `<span class="tag ${cls}" title="${esc(title)}">${esc(label)}</span>`).join('');
}


const PERIOD_ORDER = ['1U', '1M', '3M', 'YTD', '6M', '1Å', '2Å', '3Å', '5Å', 'ALLE'];
// Kolonner i hovedtabellen: nøkkel, overskrift, sorteringsverdi, celle.
const COLS = [
  ['name', 'INSTRUMENT', h => h.name.toLowerCase(), h => `<td><strong>${esc(h.name)}</strong><small>${esc(h.symbol || 'MANUELL')} · ${qty(h.quantity)} stk</small><div class="tags">${tags(h)}${covTag(h)}</div></td>`],
  ['price', 'KURS', h => h.price, h => `<td>${nf(h.price, 2)} <span class="muted">${esc(h.currency)}</span>${h.date && h.date !== data.daily_date ? `<small>${fmtDate(h.date)}</small>` : ''}</td>`],
  ['change', 'I DAG %', h => h.change, h => `<td class="${tone(h.change)}">${pct(h.change)}</td>`],
  ['daily_pnl', 'I DAG NOK', h => h.daily_pnl, h => `<td class="${tone(h.daily_pnl)}" title="${h.daily_pnl == null ? '' : `Kurs ${signed(h.daily_price)} · valuta ${signed(h.daily_fx)}${h.daily_fx_estimate ? ' (estimert FX)' : ''}${h.daily_date !== data.daily_date ? ' · kursdag ' + h.daily_date : ''}`}">${signed(h.daily_pnl)}${h.currency !== 'NOK' && h.daily_fx ? `<small>valuta ${signed(h.daily_fx)}</small>` : ''}</td>`],
  ['value', 'VERDI NOK', h => h.value, h => `<td><strong>${nf(h.value)}</strong></td>`],
  ['weight', 'VEKT', h => h.weight, h => `<td>${h.weight == null ? '—' : nf(h.weight, 1) + ' %'}<div class="wbar"><span style="width:${Math.min(100, (h.weight || 0) * 3)}%"></span></div></td>`],
  ['gain', 'GEVINST NOK', h => h.perf?.total_return, h => `<td class="${tone(h.perf?.total_return)}">${signed(h.perf?.total_return)}${h.perf?.dividends ? `<small>herav utbytte ${nf(h.perf.dividends)}</small>` : ''}</td>`],
  ['gain_pct', 'AVKASTNING', h => h.perf?.total_return_pct, h => `<td class="${tone(h.perf?.total_return_pct)}">${pct(h.perf?.total_return_pct, 1)}</td>`],
  ['irr', 'ÅRLIG', h => h.perf?.irr, h => `<td class="${tone(h.perf?.irr)}" title="${h.perf?.first_date ? 'Internrente siden ' + fmtDate(h.perf.first_date) : ''}">${h.perf?.irr == null ? '—' : signed(h.perf.irr, 1) + ' %'}</td>`],
];
const covTag = h => {
  const p = h.perf;
  if (!p) return h.type === 'Aksje' ? '<span class="tag warn" title="Ingen kjøp registrert. Åpne aksjen for å legge inn.">INGEN KJØP</span>' : '';
  if (p.error) return `<span class="tag bad" title="${esc(p.error)}">FEIL</span>`;
  return p.covered ? '' : `<span class="tag warn" title="Registrerte transaksjoner gir ${qty(p.tx_qty)} stk, beholdningen er ${qty(h.quantity)} stk.">${p.tx_qty < h.quantity ? 'DELVIS' : 'AVVIK'}</span>`;
};

function render() {
  const accounts = [...new Set(data.holdings.map(h => h.account))].sort(), current = $('account').value;
  $('account').innerHTML = '<option value="">Alle kontoer</option>' + accounts.map(a => `<option value="${esc(a)}">${esc(a)}</option>`).join('');
  $('account').value = accounts.includes(current) ? current : '';
  $('account').closest('div').hidden = accounts.length < 2;
  $('accounts').innerHTML = accounts.map(a => `<option value="${esc(a)}"></option>`).join('');

  const account = $('account').value;
  const all = data.holdings.filter(h => !account || h.account === account);
  const priced = all.filter(h => h.value != null), total = sum(priced, h => h.value);
  const complete = all.length === priced.length && all.length > 0;
  for (const h of all) h.weight = h.value == null || !total ? null : h.value / total * 100;

  $('total').textContent = priced.length ? nf(total) + ' kr' : '—';

  // Daglig endring per gruppe: kun instrumenter med samme siste handelsdag summeres.
  const today = data.daily_date || '';
  const stats = list => {
    const eligible = list.filter(h => Number.isFinite(h.daily_base) && h.daily_base > 0 && Number.isFinite(h.daily_pnl) && h.daily_date);
    const date = eligible.some(h => h.daily_date === today) ? today : eligible.map(h => h.daily_date).sort().at(-1) || today;
    const rows = eligible.filter(h => h.daily_date === date);
    return {list, rows, date, value: sum(list.filter(h => h.value != null), h => h.value), base: sum(rows, h => h.daily_base), pnl: sum(rows, h => h.daily_pnl),
      price: sum(rows, h => h.daily_price), fx: sum(rows, h => h.daily_fx), div: sum(rows, h => h.dividend_nok || 0),
      traded: rows.filter(h => h.daily_traded).length, est: rows.some(h => h.daily_fx_estimate), qty: rows.some(h => (h.flags || []).includes('quantity_changed')),
      manual: list.filter(h => h.mode === 'manual').length};
  };
  const dayHtml = (id, st) => {
    $(id).innerHTML = st.base > 0
      ? `<span class="${tone(st.pnl)}">${signed(st.pnl)} kr</span> <span class="${tone(st.pnl)}">${signed(st.pnl / st.base * 100, 2)} %</span><small>${st.date === today ? `i dag fra midnatt${st.traded < st.rows.length ? ` · <span title="Papirer uten kurs i dag regnes med 0 kursendring; bare valuta siden midnatt teller">${st.traded}/${st.rows.length} med kurs i dag</span>` : ''}` : 'siste kursdag ' + fmtDate(st.date)}${st.rows.length < st.list.length ? ` · <span class="warntext" title="Endring finnes bare for ${st.rows.length} av ${st.list.length}${st.manual ? '. Manuelle kurser har ingen dagsendring før kursen er oppdatert minst to ganger.' : ''}">DELSUM ${st.rows.length}/${st.list.length}</span>` : ''}</small>`
      : `<span class="muted">Ingen dagsendring</span><small>${st.manual ? 'manuell kurs' : fmtDate(today)}</small>`;
  };
  const stocks = all.filter(h => h.type === 'Aksje'), funds = all.filter(h => h.type !== 'Aksje');
  const T = stats(all), S = stats(stocks), F = stats(funds);
  dayHtml('tDay', T);
  const fresh = all.filter(h => h.status === 'fresh' && !(h.flags || []).some(f => f.startsWith('fx_') || f === 'fetch_failed')).length;
  const lastTxt = data.last_refresh ? new Date(data.last_refresh).toLocaleString('nb-NO', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}) : '—';
  $('tSub').innerHTML = all.length ? `${all.length} posisjoner${complete ? '' : ` · <span class="warntext">${priced.length} verdsatt</span>`} · oppdatert ${lastTxt}${fresh === all.length ? '' : `<br>${fresh} ferske · ${all.length - fresh} med merknad`}` : 'Ingen beholdninger';
  for (const [k, st, label] of [['s', S, 'AKSJER'], ['f', F, funds.some(h => h.type === 'ETF') ? 'FOND OG ETF' : 'FOND']]) {
    $(k + 'Label').textContent = `${label} · ${st.list.length}`;
    $(k + 'Val').textContent = st.list.length ? nf(st.value) + ' kr' : '—';
    dayHtml(k + 'Day', st);
    $(k + 'Sub').innerHTML = !st.list.length ? '' : `${total ? nf(st.value / total * 100, 1) + ' % av porteføljen' : ''}`
      + (st.base > 0 && st.fx ? `<br>Kurs <span class="${tone(st.price)}">${signed(st.price)}</span> · Valuta <span class="${tone(st.fx)}">${signed(st.fx)}</span>${st.est ? '*' : ''}` : '')
      + (st.div ? `<br>Ex-utbytte ${nf(st.div)} kr (ikke med)` : '') + (st.qty ? '<br>Kjøp/salg i dag holdt utenfor' : '');
  }
  $('fCard').hidden = !funds.length;
  $('findSym').hidden = !all.some(h => h.mode === 'manual' && h.type !== 'Aksje');
  $('status').textContent = busy ? '● HENTER KURSER' : data.errors.length ? '● KURSFEIL' : '● LOKAL';
  $('status').style.color = data.errors.length ? 'var(--amber)' : 'var(--green)';
  $('version').textContent = data.version ? 'V' + data.version : '';

  const failedKeys = data.errors.map(e => e.split(':')[0]);
  const notices = [error, data.errors.length ? `Kursfeil for ${failedKeys.length}: ${failedKeys.join(', ')}. Første feilmelding: ${data.errors[0].split(':').slice(1).join(':').trim().slice(0, 140)}` : ''].filter(Boolean);
  if (data.errors.length) notices.push('Sist lagrede kurser brukes for instrumenter som feilet, og de er merket i tabellen.');
  if (data.snapshot_note) notices.push(data.snapshot_note);
  $('notice').textContent = notices.join('\n');
  $('notice').hidden = !notices.length;

  // Tabell
  const search = $('search').value.toLowerCase();
  const col = COLS.find(c => c[0] === sortKey) || COLS[4];
  const sortRows = list => list.filter(h => [h.name, h.symbol, h.type, h.account].join(' ').toLowerCase().includes(search))
    .sort((a, b) => {
      const x = col[2](a), y = col[2](b);
      if (x == null && y == null) return 0; if (x == null) return 1; if (y == null) return -1;  // tomme alltid nederst
      return (x < y ? -1 : x > y ? 1 : 0) * sortDir;
    });
  const fundLabel = funds.some(h => h.type === 'ETF') ? 'Fond og ETF' : 'Fond';
  $('groups').innerHTML = [['alle', 'Alle', all.length], ['aksjer', 'Aksjer', stocks.length], ['fond', fundLabel, funds.length]]
    .map(([k, l, n]) => `<button type="button" data-g="${k}" class="${group === k ? 'on' : ''}">${l} <span>${n}</span></button>`).join('');
  $('badge').textContent = all.length;
  $('empty').hidden = all.length !== 0;
  $('head').innerHTML = '<tr>' + COLS.map(([k, label]) => `<th data-k="${k}" class="${k === col[0] ? 'sorted' : ''}" title="Sorter">${label}<i>${k === col[0] ? (sortDir > 0 ? '▲' : '▼') : '↕'}</i></th>`).join('') + '</tr>';
  const rowHtml = h => `<tr data-id="${esc(h.id)}" class="${['stale', 'missing', 'manual_stale'].includes(h.status) ? 'stalerow' : ''}" tabindex="0">${COLS.map(c => c[3](h)).join('')}</tr>`;
  // Delsum-rad for en gruppe (eller total). Avkastning % = sum gevinst / sum investert for posisjoner med kjøp.
  const sumRow = (label, st, cls) => {
    const ps = st.list.map(h => h.perf).filter(p => p && p.total_return != null);
    const gain = ps.length ? sum(ps, p => p.total_return) : null, inv = sum(ps, p => p.invested || 0);
    return `<tr class="${cls}"><td><strong>${label}</strong><small>${st.list.length} ${st.list.length === 1 ? 'posisjon' : 'posisjoner'}${ps.length < st.list.length ? ` · ${ps.length} med kjøp registrert` : ''}</small></td><td></td>`
      + `<td class="${tone(st.pnl)}">${st.base > 0 ? pct(st.pnl / st.base * 100) : '—'}</td><td class="${tone(st.pnl)}">${st.base > 0 ? signed(st.pnl) : '—'}</td>`
      + `<td><strong>${nf(st.value)}</strong></td><td>${total ? nf(st.value / total * 100, 1) + ' %' : '—'}</td>`
      + `<td class="${tone(gain)}">${signed(gain)}</td><td class="${tone(gain)}">${gain != null && inv ? pct(gain / inv * 100, 1) : '—'}</td><td></td></tr>`;
  };
  // Beholdninger med samme `group` vises som én samlet linje; klikk åpner underlinjene.
  const groupedRows = list => {
    const hits = sortRows(list), byGroup = {}, items = [];
    for (const h of hits) {
      if (!h.group) { items.push(h); continue; }
      if (!byGroup[h.group]) { byGroup[h.group] = []; items.push({_group: h.group}); }
      byGroup[h.group].push(h);
    }
    const agg = g => {
      const m = byGroup[g], st = stats(m), ps = m.map(h => h.perf).filter(Boolean), inv = sum(ps, p => p.invested || 0);
      const gain = ps.length ? sum(ps, p => p.total_return || 0) : null;
      return {_group: g, name: g, value: st.value, weight: total ? st.value / total * 100 : null, daily_pnl: st.base > 0 ? st.pnl : null,
        change: st.base > 0 ? st.pnl / st.base * 100 : null, perf: {total_return: gain, total_return_pct: gain != null && inv ? gain / inv * 100 : null}, members: m};
    };
    const full = items.map(x => x._group ? agg(x._group) : x);
    // Sorter grupper og enkeltlinjer sammen med samme kolonne
    const all2 = full.sort((a, b) => { const x = col[2](a), y = col[2](b); if (x == null && y == null) return 0; if (x == null) return 1; if (y == null) return -1; return (x < y ? -1 : x > y ? 1 : 0) * sortDir; });
    return all2.map(x => {
      if (!x._group) return rowHtml(x);
      const openG = expanded.has(x._group);
      return `<tr class="parentrow" data-group="${esc(x._group)}" tabindex="0"><td><strong><i class="caret">${openG ? '▾' : '▸'}</i>${esc(x.name)}</strong><small>${x.members.length} klasser · klikk for å ${openG ? 'lukke' : 'åpne'}</small></td><td></td>`
        + `<td class="${tone(x.change)}">${pct(x.change)}</td><td class="${tone(x.daily_pnl)}">${signed(x.daily_pnl)}</td><td><strong>${nf(x.value)}</strong></td>`
        + `<td>${x.weight == null ? '—' : nf(x.weight, 1) + ' %'}<div class="wbar"><span style="width:${Math.min(100, (x.weight || 0) * 3)}%"></span></div></td>`
        + `<td class="${tone(x.perf.total_return)}">${signed(x.perf.total_return)}</td><td class="${tone(x.perf.total_return_pct)}">${pct(x.perf.total_return_pct, 1)}</td><td></td></tr>`
        + (openG ? x.members.map(h => rowHtml(h).replace('<tr ', '<tr data-child="1" ')).join('') : '');
    });
  };
  const sections = [['aksjer', 'Aksjer', S], ['fond', fundLabel, F]].filter(([k, , st]) => st.list.length && (group === 'alle' || group === k));
  let html = '';
  for (const [k, label, st] of sections) {
    if (group === 'alle') html += sumRow(label, st, 'grouprow');
    html += groupedRows(st.list).join('') || `<tr><td colspan="${COLS.length}" class="muted">Ingen treff.</td></tr>`;
    if (group !== 'alle') html += sumRow('Sum ' + label.toLowerCase(), st, 'totalrow');
  }
  if (group === 'alle' && sections.length) html += sumRow('Sum portefølje', T, 'totalrow');
  $('body').innerHTML = html;
  renderGain(all);

  // Graf
  const rec = data.reconstructed, useRec = rec && rec.points && rec.points.length > 1 && !account;
  if (useRec) {
    renderPeriods('chips', 'periodSum', 'chart', rec, period);
    $('chartSub').textContent = 'Daglig verdi fra transaksjoner og Yahoo-kurser · stiplet = netto investert';
    $('chartFoot').textContent = `Avkastning er tidsvektet (TWR), uten effekt av kjøp og salg. Gevinst NOK inkluderer utbytte.${rec.excluded.length ? ` Uten: ${rec.excluded.join(', ')}.` : ''}${rec.estimated_days ? ` ${rec.estimated_days} dager delvis estimert.` : ''}${rec.built ? ` Kurshistorikk hentet ${new Date(rec.built).toLocaleDateString('nb-NO')}.` : ' Trykk Oppdater kurser for å hente kurshistorikk.'}`;
  } else {
    const history = data.history.filter(p => !account || Object.hasOwn(p.accounts, account)).map(p => ({...p, value: account ? p.accounts[account] : p.value}));
    $('chips').innerHTML = ''; $('periodSum').innerHTML = '';
    drawChart('chart', history, false);
    $('chartSub').textContent = account ? `Observerte verdier for ${account} · inkluderer kjøp/salg` : 'Observerte verdier · NOK';
    $('chartFoot').textContent = 'Én verdi per kursoppdatering. Registrer kjøp for å se historikk og avkastning per periode.';
  }
  drawAllocation(priced, total);
}

// Periodevalg (chips) + oppsummering + graf for en serie med perioder.
function renderPeriods(chipsId, sumId, chartId, rec, sel) {
  const per = Object.fromEntries((rec.periods || []).map(p => [p.period, p]));
  $(chipsId).innerHTML = PERIOD_ORDER.filter(k => per[k]).map(k => {
    const p = per[k];
    return `<button type="button" data-p="${k}" class="chip ${k === sel ? 'active' : ''}" title="${p.partial ? 'Kortere historikk enn perioden: målt fra første kjøp' : `Fra ${fmtDate(p.from)}`}"><b>${k}${p.partial ? '*' : ''}</b><span class="${tone(p.twr)}">${pct(p.twr, 1)}</span></button>`;
  }).join('');
  const p = per[sel] || per.ALLE;
  if (!p) { $(sumId).innerHTML = ''; drawChart(chartId, rec.points, true); return; }
  $(sumId).innerHTML = `<div><span class="big ${tone(p.twr)}">${pct(p.twr)}</span><small>${p.annualized != null && p.period !== '1Å' ? `${signed(p.annualized, 1)} %/år · ` : ''}${fmtDate(p.from)} – ${fmtDate(p.to)}</small></div>`
    + `<div><span class="big ${tone(p.gain)}">${signed(p.gain)} kr</span><small>${p.dividends ? `inkl. utbytte ${nf(p.dividends)} · ` : ''}${p.net_buys ? `netto kjøp ${signed(p.net_buys)}` : 'ingen kjøp/salg'}${p.estimated ? ' · delvis estimert' : ''}</small></div>`;
  const pts = rec.points.filter(x => x.date >= p.from);
  drawChart(chartId, pts, true);
}

// Linjegraf med hårkors. `rec`: rekonstruert serie (har investert-linje).
function drawChart(id, h, rec) {
  const el = $(id);
  if (!h.length) { el.innerHTML = '<span class="muted">Grafen vises når kjøp er registrert og kurshistorikk er hentet.</span>'; return; }
  const w = 760, H = 250, l = 70, r = 14, t = 14, b = 28;
  const vals = h.map(p => p.value).concat(rec ? h.map(p => p.invested) : []);
  const min = Math.min(...vals), max = Math.max(...vals);
  const pad = Math.max((max - min) * .12, max * .02, 1), lo = Math.max(0, min - pad), hi = max + pad;
  const ts = h.map(p => Date.parse(p.date)), span = ts.at(-1) - ts[0];
  const X = i => span ? l + (ts[i] - ts[0]) / span * (w - l - r) : l + (w - l - r) / 2, Y = v => t + (hi - v) / (hi - lo) * (H - t - b);
  const color = '#f5a524';
  const line = h.map((p, i) => `${X(i).toFixed(1)},${Y(p.value).toFixed(1)}`).join(' ');
  const gid = 'g' + id;
  let s = `<svg viewBox="0 0 ${w} ${H}" preserveAspectRatio="none" role="img" aria-label="Verdiutvikling"><defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop stop-color="${color}" stop-opacity=".16"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>`;
  for (let i = 0; i < 4; i++) { const v = hi - i * (hi - lo) / 3, y = Y(v); s += `<line x1="${l}" x2="${w - r}" y1="${y}" y2="${y}" stroke="#232b32"/><text x="${l - 8}" y="${y + 4}" text-anchor="end" fill="#6d7a86" font-size="10">${compact(v)}</text>`; }
  if (h.length > 1) {
    s += `<polygon points="${X(0)},${H - b} ${line} ${X(h.length - 1)},${H - b}" fill="url(#${gid})"/>`;
    if (rec) s += `<polyline points="${h.map((p, i) => `${X(i).toFixed(1)},${Y(p.invested).toFixed(1)}`).join(' ')}" fill="none" stroke="#6b9ac4" stroke-width="1.2" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/>`;
    s += `<polyline points="${line}" fill="none" stroke="${color}" stroke-width="1.8" vector-effect="non-scaling-stroke"/>`;
  } else s += `<circle cx="${X(0)}" cy="${Y(h[0].value)}" r="4" fill="${color}"/>`;
  const marks = h.length > 1 ? [0, Math.floor((h.length - 1) / 2), h.length - 1] : [0];
  for (const i of marks) s += `<text x="${X(i)}" y="${H - 8}" text-anchor="${h.length === 1 ? 'middle' : i === 0 ? 'start' : i === h.length - 1 ? 'end' : 'middle'}" fill="#6d7a86" font-size="10">${fmtDate(h[i].date)}</text>`;
  s += `<line class="xh" x1="0" x2="0" y1="${t}" y2="${H - b}" stroke="#83919e" stroke-width="1" vector-effect="non-scaling-stroke" visibility="hidden"/></svg><div class="tip" hidden></div>`;
  el.innerHTML = s;
  const svg = el.querySelector('svg'), xh = svg.querySelector('.xh'), tip = el.querySelector('.tip');
  svg.onmousemove = e => {
    const box = svg.getBoundingClientRect(), vx = (e.clientX - box.left) / box.width * w;
    let i = 0, best = Infinity;
    for (let k = 0; k < h.length; k++) { const d = Math.abs(X(k) - vx); if (d < best) { best = d; i = k; } }
    const p = h[i];
    xh.setAttribute('x1', X(i)); xh.setAttribute('x2', X(i)); xh.setAttribute('visibility', 'visible');
    tip.hidden = false;
    tip.innerHTML = `<b>${fmtDate(p.date)}</b><span>${nf(p.value)} kr</span>${rec ? `<small>investert ${nf(p.invested)}${p.dividends ? ` · utbytte ${nf(p.dividends)}` : ''}</small>` : ''}${p.estimated ? '<small class="warntext">delvis estimert</small>' : ''}${!rec && p.stale ? `<small class="warntext">${p.stale} med gamle kurser</small>` : ''}`;
    const px = X(i) / w * box.width;
    tip.style.left = Math.min(Math.max(px + 12, 0), box.width - tip.offsetWidth) + 'px';
    tip.style.top = (Y(p.value) / H * box.height + 8) + 'px';
  };
  svg.onmouseleave = () => { xh.setAttribute('visibility', 'hidden'); tip.hidden = true; };
}
const compact = v => v >= 1e6 ? nf(v / 1e6, 2) + ' M' : v >= 1e4 ? nf(v / 1e3, 0) + ' k' : nf(v);

function renderGain(all) {
  // Summeres i nettleseren for valgt konto. IRR fra serveren gjelder alle kontoer.
  const ps = all.map(h => h.perf).filter(p => p && p.value != null);
  if (!ps.length) { $('gain').textContent = '—'; $('gain').className = 'big'; $('gainSub').textContent = 'Registrer kjøp for å se avkastning'; return; }
  const invested = sum(ps, p => p.invested || 0), unreal = sum(ps, p => p.unrealized), real = sum(ps, p => p.realized || 0), div = sum(ps, p => p.dividends || 0);
  const totalRet = unreal + real + div, pg = sum(ps, p => p.price_gain), fg = sum(ps, p => p.fx_gain), covered = ps.filter(p => p.covered).length;
  const irr = !$('account').value && data.performance ? data.performance.irr : null;
  $('gain').textContent = signed(totalRet) + ' kr'; $('gain').className = 'big ' + tone(totalRet);
  $('gainSub').innerHTML = `<span class="${tone(totalRet)}">${invested ? signed(totalRet / invested * 100, 1) + ' %' : ''}</span>${irr == null ? '' : ` · IRR ${signed(irr, 1)} %/år`}`
    + `<br>Kurs <span class="${tone(pg)}">${signed(pg)}</span> · Valuta <span class="${tone(fg)}">${signed(fg)}</span> · Utbytte <span class="${tone(div)}">${signed(div)}</span>${real ? ` · Realisert ${signed(real)}` : ''}`
    + (covered === all.length ? '' : `<br><span class="warntext">DELSUM: ${covered}/${all.length} fullt registrert</span>`);
}

// ------------------------------------------------------------ Detaljvisning per aksje
function openDetail(id) {
  const h = data.holdings.find(x => x.id === id); if (!h) return;
  txHolding = id; detail = null;
  const f = $('txForm'); f.reset(); $('txError').textContent = '';
  f.elements.holding_id.value = h.id; f.elements.date.max = data.daily_date; f.elements.date.value = data.daily_date;
  $('txCcy').textContent = h.currency; txType(); $('divPanel').hidden = true; $('divError').textContent = '';
  $('divSuggest').hidden = h.mode !== 'yahoo';
  renderDetail(); renderTx();
  if (!$('txDialog').open) $('txDialog').showModal();
  loadDetail();
}

async function loadDetail() {
  if (!txHolding || !$('txDialog').open) return;
  const id = txHolding;
  try { const d = await api('holding/detail', {id}); if (id === txHolding) { detail = d; renderDetail(); } }
  catch (e) { if (id === txHolding) { detail = {error: e.message}; renderDetail(); } }
}

function renderDetail() {
  const h = data.holdings.find(x => x.id === txHolding); if (!h) return;
  const p = h.perf;
  $('dEyebrow').textContent = `${h.type.toUpperCase()} · ${h.mode === 'manual' ? 'MANUELL KURS' : 'YAHOO'}`;
  $('txTitle').textContent = h.name;
  $('dSub').textContent = [h.symbol || 'Manuell', h.account, qty(h.quantity) + ' stk'].filter(Boolean).join(' · ');
  $('dPrice').textContent = h.price == null ? '—' : `${nf(h.price, 2)} ${h.currency}`;
  $('dChange').innerHTML = h.change == null ? (h.date ? 'Kurs ' + fmtDate(h.date) : '') : `<span class="${tone(h.change)}">${pct(h.change)}</span> · ${fmtDate(h.date)}`;
  $('dTags').innerHTML = tags(h) + covTag(h);
  const k = (label, value, sub, cls = '') => `<div class="kpi"><label>${label}</label><div class="${cls}">${value}</div><small>${sub || '&nbsp;'}</small></div>`;
  $('dKpis').innerHTML = [
    k('MARKEDSVERDI', h.value == null ? '—' : nf(h.value) + ' kr', h.weight == null ? '' : nf(h.weight, 1) + ' % av porteføljen'),
    k('I DAG', h.daily_pnl == null ? '—' : signed(h.daily_pnl) + ' kr', h.daily_pnl == null ? '' : `kurs ${signed(h.daily_price)} · valuta ${signed(h.daily_fx)}`, tone(h.daily_pnl)),
    k('KOSTPRIS', p?.cost == null ? '—' : nf(p.cost) + ' kr', p?.avg_price == null ? '' : `snitt ${nf(p.avg_price, 2)} ${esc(h.currency)}${h.currency !== 'NOK' && p.avg_fx ? ` · FX ${nf(p.avg_fx, 4)}` : ''}`),
    k('UREALISERT', p?.unrealized == null ? '—' : signed(p.unrealized) + ' kr', p?.unrealized == null ? '' : `kurs ${signed(p.price_gain)}${h.currency === 'NOK' ? '' : ` · valuta ${signed(p.fx_gain)}`}`, tone(p?.unrealized)),
    k('UTBYTTE', p?.dividends ? nf(p.dividends) + ' kr' : '—', p?.div_count ? `${p.div_count} utbetalinger${p.div_tax ? ` · skatt ${nf(p.div_tax)}` : ''}` : 'netto mottatt', p?.dividends ? 'pos' : ''),
    k('TOTALAVKASTNING', p?.total_return == null ? '—' : signed(p.total_return) + ' kr', `${p?.total_return_pct == null ? '' : pct(p.total_return_pct, 1)}${p?.realized ? ` · realisert ${signed(p.realized)}` : ''}`, tone(p?.total_return)),
    k('ÅRLIG (IRR)', p?.irr == null ? '—' : signed(p.irr, 1) + ' %', p?.first_date ? 'siden ' + fmtDate(p.first_date) : 'vises etter ett år', tone(p?.irr)),
  ].join('');
  if (!detail) { $('dChart').innerHTML = '<span class="muted">Laster …</span>'; $('dChips').innerHTML = ''; $('dPeriodSum').innerHTML = ''; return; }
  if (detail.error) { $('dChart').innerHTML = `<span class="neg">${esc(detail.error)}</span>`; return; }
  if (!detail.points.length) { $('dChart').innerHTML = '<span class="muted">Registrer kjøp under for å se verdiutvikling og avkastning per periode.</span>'; $('dChips').innerHTML = ''; $('dPeriodSum').innerHTML = ''; return; }
  renderPeriods('dChips', 'dPeriodSum', 'dChart', detail, dPeriod);
}
function txType() {
  const f = $('txForm'), kind = f.elements.type.value, dividend = kind === 'dividend', bonus = kind === 'bonus', h = data.holdings.find(x => x.id === txHolding);
  for (const el of f.querySelectorAll('.trade')) el.hidden = dividend || (bonus && !el.contains(f.elements.quantity));
  for (const el of f.querySelectorAll('.div')) el.hidden = !dividend;
  if (h && h.currency === 'NOK') $('txFxField').hidden = true;
  f.elements.quantity.required = !dividend; f.elements.price.required = !dividend && !bonus && h?.mode !== 'yahoo';
  f.elements.price.placeholder = h?.mode === 'yahoo' ? 'Tom = sluttkurs fra Yahoo' : '125.50'; f.elements.amount_nok.required = dividend;
  $('txHelp').textContent = bonus
    ? 'Bonusaksjer og gratisaksjer registreres med antall og leveringsdato. De koster ingenting, så antallet øker mens kostprisen er den samme. Snittkursen går derfor ned og gevinsten øker.'
    : dividend
    ? 'Utbytte registreres med beløpet som kom inn på kontoen i NOK (etter kildeskatt), på utbetalingsdatoen. Kildeskatt er valgfri og bare til informasjon. Utbytte endrer ikke kostprisen, men inngår i totalavkastning og IRR.'
    : 'Kostpris = antall × kurs × valutakurs + kurtasje (gjennomsnittsmetoden). Står kursen tom, brukes sluttkursen fra Yahoo for handelsdagen (merket * i listen). Står valutakursen tom, hentes den fra Yahoo. Fyll inn selv for å bruke tallene fra sluttseddelen.';
}

function renderTx() {
  const h = data.holdings.find(x => x.id === txHolding); if (!h) return;
  const txs = (data.transactions || []).filter(t => t.holding_id === h.id).sort((a, b) => b.date.localeCompare(a.date));
  const p = h.perf;
  $('txCoverage').innerHTML = !txs.length ? `Ingen transaksjoner. Beholdning: ${qty(h.quantity)} stk.`
    : p && p.covered ? `Registrert ${qty(p.tx_qty)} stk = beholdningen. Kostpris ${nf(p.cost)} kr.`
    : (p?.tx_qty ?? 0) < h.quantity
      ? `<span class="warntext">Registrert ${qty(p?.tx_qty ?? 0)} av ${qty(h.quantity)} stk.</span> Legg inn resten av kjøpene for full avkastning. <button type="button" class="linkbtn" id="txSync">Sett beholdningen til ${qty(p?.tx_qty ?? 0)} stk</button>`
      : `<span class="warntext">Registrert ${qty(p.tx_qty)} stk, men beholdningen er ${qty(h.quantity)} stk.</span> Sjekk om et salg mangler. <button type="button" class="linkbtn" id="txSync">Sett beholdningen til ${qty(p.tx_qty)} stk</button>`;
  if ($('txSync')) $('txSync').onclick = async () => {
    if (!confirm(`Endre antall i beholdningen fra ${qty(h.quantity)} til ${qty(p.tx_qty)} stk? Det tas backup først.`)) return;
    try {
      const body = {id: h.id, quantity: p.tx_qty};
      for (const k of ['name', 'type', 'account', 'mode', 'symbol', 'manual_price', 'currency', 'asset_class', 'group']) body[k] = h[k] ?? '';
      data = await api('holding', body); render(); renderTx(); loadDetail();
    } catch (err) { $('txError').textContent = err.message; }
  };
  const label = {buy: ['KJØP', 'pos'], sell: ['SALG', 'neg'], dividend: ['UTBYTTE', 'info'], bonus: ['BONUSAKSJER', 'info']};
  $('txBody').innerHTML = txs.map(t => {
    const [lab, cls] = label[t.type], d = t.type === 'dividend';
    const pending = (t.type === 'buy' || t.type === 'sell') && t.price == null;
    const amount = pending ? null : d ? t.amount_nok : t.type === 'bonus' ? 0 : t.quantity * t.price * t.fx_rate + (t.type === 'buy' ? t.fee_nok : -t.fee_nok);
    return `<tr><td>${esc(t.date)}</td><td class="${cls}">${lab}${t.note ? `<span class="sub">${esc(t.note)}</span>` : ''}${d && t.source ? `<span class="sub">${esc(t.source)}</span>` : ''}</td>`
      + `<td>${t.quantity ? qty(t.quantity) : '—'}</td><td>${pending ? '<span class="warntext">venter på Yahoo</span>' : t.type === 'bonus' ? 'gratis' : t.price_source === 'Yahoo sluttkurs' ? `<span title="Yahoo sluttkurs ${esc(t.price_date)}">${nf(t.price, 2)} ${esc(t.currency)}*</span>` : t.price ? nf(t.price, d ? 4 : 2) + ' ' + esc(t.currency) + (d ? '/aksje' : '') : '—'}</td>`
      + `<td title="${esc(t.fx_source ? 'Kilde: ' + t.fx_source + (t.fx_date && t.fx_date !== t.date ? ', kurs fra ' + t.fx_date : '') : '')}">${t.currency === 'NOK' || !t.fx_rate || t.type === 'bonus' ? '—' : nf(t.fx_rate, 4)}</td>`
      + `<td>${d ? (t.tax_nok ? `<span class="muted">skatt ${nf(t.tax_nok, 0)}</span>` : '—') : nf(t.fee_nok, 0)}</td><td>${nf(amount)}</td>`
      + `<td><button class="danger" data-deltx="${esc(t.id)}">Slett</button></td></tr>`;
  }).join('')
    || '<tr><td colspan="8" class="muted" style="text-align:center">Ingen kjøp, salg eller utbytte registrert ennå.</td></tr>';
}

const AC = [['Aksjer', '#f5a524'], ['Renter', '#6b9ac4'], ['Alternativ', '#4bd6a0'], ['Ikke satt', '#55606b']];
const assetClass = h => h.asset_class || (h.type === 'Aksje' ? 'Aksjer' : 'Ikke satt');
function drawAllocation(h, total) {
  if (!total) { $('allocation').innerHTML = '<span class="muted">Ingen verdsatte beholdninger.</span>'; return; }
  let start = 0;
  const slices = AC.map(([t, c]) => { const kr = sum(h.filter(x => assetClass(x) === t), x => x.value), v = kr / total * 100, a = start; start += v; return {t, kr, v, a, c}; }).filter(x => x.kr > 0);
  const eq = slices.find(x => x.t === 'Aksjer');
  const single = sum(h.filter(x => x.type === 'Aksje'), x => x.value) / total * 100;
  $('allocation').innerHTML = `<div class="donut" style="background:conic-gradient(${slices.map(x => `${x.c} ${x.a}% ${x.a + x.v}%`).join(',')})"><div class="donutinner">${nf(eq ? eq.v : 0, 0)} %<small>AKSJEANDEL</small></div></div>`
    + `<div class="legend">${slices.map(x => `<div class="legendrow"><span class="dot" style="background:${x.c}"></span>${x.t === 'Renter' ? 'Renter / obligasjoner' : x.t}<span class="muted">${nf(x.kr)} kr</span><span>${nf(x.v, 1)} %</span></div>`).join('')}</div>`
    + `<div class="splitbar" title="Andel i enkeltaksjer vs fond"><div><span style="width:${single}%"></span></div><small>Enkeltaksjer ${nf(single, 1)} % · Fond ${nf(100 - single, 1)} %</small></div>`
    + (slices.some(x => x.t === 'Ikke satt') ? '<small class="warntext">Noen fond mangler aktivaklasse. Velg den under Rediger.</small>' : '');
}

async function refresh() {
  if (busy) return;
  busy = true; error = ''; $('refresh').disabled = true; render();
  try { data = await api('state'); if (data.holdings.length) data = await api('refresh', {}); }
  catch (e) { error = e.message; }
  finally { busy = false; $('refresh').disabled = false; render(); if ($('txDialog').open) { renderTx(); loadDetail(); } }
}

const form = $('form');
function mode() {
  const manual = form.elements.mode.value === 'manual';
  $('manualFields').hidden = !manual; $('symbolField').hidden = manual;
  form.elements.symbol.required = !manual; form.elements.manual_price.required = manual;
}
function open(h) {
  form.reset(); $('formError').textContent = '';
  $('dialogTitle').textContent = h ? 'Rediger investering' : 'Ny investering';
  $('delete').hidden = !h; form.elements.id.value = h?.id || '';
  if (h) for (const key of ['name', 'type', 'account', 'quantity', 'mode', 'symbol', 'manual_price', 'currency']) form.elements[key].value = h[key] ?? '';
  form.elements.group.value = h?.group || '';
  form.elements.asset_class.value = h?.asset_class || (h && h.type !== 'Aksje' ? 'Renter' : 'Aksjer');
  mode(); $('dialog').showModal();
}
$('add').onclick = () => open(); $('emptyAdd').onclick = () => open(); $('close').onclick = () => $('dialog').close();
form.elements.mode.onchange = mode; $('refresh').onclick = refresh; $('account').onchange = render; $('search').oninput = render;
$('body').onclick = e => { const g = e.target.closest('tr[data-group]'); if (g) { const k = g.dataset.group; expanded.has(k) ? expanded.delete(k) : expanded.add(k); render(); return; } const tr = e.target.closest('tr[data-id]'); if (tr) openDetail(tr.dataset.id); };
$('body').onkeydown = e => { const tr = e.target.closest('tr[data-id]'); if (tr && e.key === 'Enter') openDetail(tr.dataset.id); };
$('groups').onclick = e => { const b = e.target.closest('[data-g]'); if (b) { group = b.dataset.g; render(); } };
let symResults = [];
$('findSym').onclick = async () => {
  const b = $('findSym'); b.disabled = true; b.textContent = 'Søker på Yahoo … (kan ta et minutt)';
  try {
    symResults = (await api('funds/find-symbols', {})).results;
    $('symBody').innerHTML = symResults.map((r, i) => {
      const opts = r.candidates.map(c => `<option value="${esc(c.symbol)}" ${r.best && c.symbol === r.best.symbol ? 'selected' : ''}>${esc(c.symbol)} · ${esc(c.name).slice(0, 40)} · ${nf(c.price, 2)} (${signed(c.diff_pct, 1)} %)</option>`).join('');
      const c = r.best;
      return `<tr><td><input type="checkbox" data-i="${i}" ${c ? 'checked' : ''} ${r.candidates.length ? '' : 'disabled'}></td><td>${esc(r.name)}</td><td>${nf(r.manual_price, 2)}<span class="sub">${fmtDate(r.manual_date)}</span></td>`
        + `<td>${r.candidates.length ? `<select data-s="${i}">${opts}</select>` : '<span class="muted">ikke funnet</span>'}</td>`
        + `<td>${c ? nf(c.price, 2) + `<span class="sub">${fmtDate(c.date)}</span>` : '—'}</td><td class="${c ? '' : 'warntext'}">${c ? signed(c.diff_pct, 1) + ' %' : r.candidates.length ? 'for stort avvik' : '—'}</td></tr>`;
    }).join('') || '<tr><td colspan="6" class="muted">Ingen fond med manuell kurs.</td></tr>';
    $('symError').textContent = ''; $('symDialog').showModal();
  } catch (err) { error = err.message; render(); }
  finally { b.disabled = false; b.textContent = 'Finn fondskurser automatisk'; }
};
$('symClose').onclick = () => $('symDialog').close();
$('symSave').onclick = async () => {
  const items = [...$('symBody').querySelectorAll('input[type=checkbox]:checked')].map(c => {
    const i = +c.dataset.i, sel = $('symBody').querySelector(`select[data-s="${i}"]`);
    return {id: symResults[i].id, symbol: sel ? sel.value : symResults[i].best?.symbol};
  }).filter(x => x.symbol);
  if (!items.length) { $('symError').textContent = 'Velg minst ett fond.'; return; }
  try { data = await api('funds/apply-symbols', {items}); $('symDialog').close(); render(); refresh(); }
  catch (err) { $('symError').textContent = err.message; }
};
$('head').onclick = e => {
  const th = e.target.closest('th[data-k]'); if (!th) return;
  if (sortKey === th.dataset.k) sortDir = -sortDir; else { sortKey = th.dataset.k; sortDir = th.dataset.k === 'name' ? 1 : -1; }
  render();
};
$('chips').onclick = e => { const c = e.target.closest('[data-p]'); if (c) { period = c.dataset.p; render(); } };
$('dChips').onclick = e => { const c = e.target.closest('[data-p]'); if (c) { dPeriod = c.dataset.p; renderDetail(); } };
$('txClose').onclick = () => { $('txDialog').close(); detail = null; };
$('dEdit').onclick = () => open(data.holdings.find(h => h.id === txHolding));
$('txForm').elements.type.onchange = txType;
let suggestions = [];
$('divSuggest').onclick = async () => {
  const b = $('divSuggest'); b.disabled = true; b.textContent = 'Henter utbytte …'; $('divError').textContent = '';
  try {
    suggestions = (await api('dividends/suggest', {holding_id: txHolding})).suggestions;
    $('divBody').innerHTML = suggestions.map((x, i) => `<tr><td><input type="checkbox" data-i="${i}" ${x.gross_nok ? 'checked' : 'disabled'}></td><td>${esc(x.date)}</td><td>${qty(x.quantity)}</td><td>${nf(x.per_share, 4)} ${esc(x.currency)}</td><td>${x.currency === 'NOK' ? '—' : nf(x.fx_rate, 4)}</td><td>${x.gross_nok == null ? 'FX mangler' : nf(x.gross_nok, 2)}</td></tr>`).join('')
      || '<tr><td colspan="6" class="muted" style="text-align:center">Ingen nye utbytter funnet i perioden du har eid aksjen.</td></tr>';
    $('divPanel').hidden = false; $('divSave').hidden = !suggestions.length;
  } catch (err) { $('divError').textContent = err.message; $('divPanel').hidden = false; $('divSave').hidden = true; $('divBody').innerHTML = ''; }
  finally { b.disabled = false; b.textContent = 'Foreslå utbytte fra Yahoo'; }
};
$('divSave').onclick = async () => {
  const picked = [...$('divBody').querySelectorAll('input:checked')].map(c => ({...suggestions[+c.dataset.i], tax_pct: $('divTax').value || 0}));
  if (!picked.length) { $('divError').textContent = 'Velg minst ett utbytte.'; return; }
  try { data = await api('dividends/save', {holding_id: txHolding, items: picked}); $('divPanel').hidden = true; render(); renderTx(); loadDetail(); }
  catch (err) { $('divError').textContent = err.message; }
};
$('txForm').onsubmit = async e => {
  e.preventDefault();
  const button = $('txForm').querySelector('[type=submit]'); button.disabled = true; $('txError').textContent = '';
  try {
    const keep = Object.fromEntries(new FormData($('txForm')));
    data = await api('transaction', keep); render(); renderTx(); loadDetail();
    const f = $('txForm'); for (const k of ['quantity', 'price', 'fee', 'fx_rate', 'note', 'amount_nok', 'tax_nok']) f.elements[k].value = '';
  } catch (err) { $('txError').textContent = err.message; }
  finally { button.disabled = false; }
};
$('txBody').onclick = async e => {
  const id = e.target.dataset.deltx; if (!id) return;
  if (!confirm('Slette denne transaksjonen? Det tas backup først.')) return;
  try { data = await api('transaction/delete', {id}); render(); renderTx(); loadDetail(); }
  catch (err) { $('txError').textContent = err.message; }
};
form.onsubmit = async e => {
  e.preventDefault();
  const button = form.querySelector('[type=submit]'); button.disabled = true;
  try { data = await api('holding', Object.fromEntries(new FormData(form))); $('dialog').close(); render(); if ($('txDialog').open) { renderTx(); renderDetail(); } refresh(); }
  catch (e) { $('formError').textContent = e.message; }
  finally { button.disabled = false; }
};
$('delete').onclick = async () => {
  if (!confirm('Slette denne investeringen fra dagens beholdning? Tidligere observasjoner beholdes, og det tas backup først.')) return;
  try { data = await api('delete', {id: form.elements.id.value}); $('dialog').close(); if ($('txDialog').open) $('txDialog').close(); render(); refresh(); }
  catch (e) { $('formError').textContent = e.message; }
};
(async () => {
  try {
    data = await api('state'); render();
    if (data.holdings.length && (!data.last_refresh || Date.now() - Date.parse(data.last_refresh) > 15 * 60 * 1000)) refresh();
  } catch (e) { error = e.message; render(); }
})();
setInterval(refresh, 15 * 60 * 1000);
