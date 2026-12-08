// Nettversjon av Portfolio Terminal (GitHub Pages): samme app som på Macen, skrivebeskyttet.
// Erstatter /api/-kallene med data fra den krypterte filen data.json (samme passord som mobilsiden).
(() => {
  const realFetch = window.fetch.bind(window);
  let P = null, PW = null, ready;
  const READY = new Promise(r => { ready = r; });
  const ub = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  const store = {get: k => { try { return localStorage.getItem(k); } catch { return null; } },
                 set: (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch {} }};

  async function load(pw) {
    const box = await (await realFetch('data.json?t=' + Date.now(), {cache: 'no-store'})).json();
    const base = await crypto.subtle.importKey('raw', new TextEncoder().encode(pw), 'PBKDF2', false, ['deriveKey']);
    const key = await crypto.subtle.deriveKey({name: 'PBKDF2', salt: ub(box.salt), iterations: box.iter, hash: 'SHA-256'}, base,
                                              {name: 'AES-GCM', length: 256}, false, ['decrypt']);
    const raw = await crypto.subtle.decrypt({name: 'AES-GCM', iv: ub(box.iv)}, key, ub(box.ct));
    const text = box.gz ? await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream('gzip'))).text()
                        : new TextDecoder().decode(raw);
    return JSON.parse(text);
  }

  const json = (d, status = 200) => new Response(JSON.stringify(d), {status, headers: {'Content-Type': 'application/json'}});
  window.fetch = async (url, opts = {}) => {
    const u = typeof url === 'string' ? url : url.url;
    if (!u.startsWith('/api/')) return realFetch(url, opts);
    await READY;
    const path = u.slice(5), body = opts.body ? JSON.parse(opts.body) : {};
    if (path === 'state' || path === 'refresh') return json(P.state);
    if (path === 'holding/detail') return P.details[body.id] ? json(P.details[body.id]) : json({error: 'Ingen historikk for denne beholdningen'}, 404);
    return json({error: 'Nettversjonen er skrivebeskyttet. Gjør endringer i appen på Macen og kjør PUBLISER.command.'}, 403);
  };

  const css = `#wlock{position:fixed;inset:0;z-index:9999;background:#0b0e10;display:grid;place-items:center}
#wlock form{display:grid;gap:12px;width:min(340px,90vw);font:14px system-ui,sans-serif;color:#e8edf1}
#wlock input[type=password]{padding:12px;border-radius:6px;border:1px solid #29323a;background:#101418;color:#e8edf1;font-size:16px}
#wlock button{padding:12px;border-radius:6px;border:0;background:#f5a524;color:#15120c;font-weight:700;cursor:pointer}
#wlock label{display:flex;gap:8px;align-items:center;color:#83919e;font-size:13px}#wlock b{font:600 11px ui-monospace,Menlo,monospace;letter-spacing:.08em;color:#f5a524}
#add,#emptyAdd,#findSym,#dEdit,#txForm,#txHelp,#divSuggest,#divPanel,[data-deltx]{display:none!important}
#webbar{font:11px ui-monospace,Menlo,monospace;color:#83919e;margin-left:10px}#webbar a{color:#83919e}`;

  function lockScreen(msg) {
    const d = document.createElement('div');
    d.id = 'wlock';
    d.innerHTML = `<form><b>PORTFOLIO TERMINAL · NETT</b><input type="password" placeholder="Passord" autocomplete="current-password" autofocus>
      <label><input type="checkbox" checked> Husk på denne enheten</label><button>Åpne</button><small style="color:#ff747a">${msg || ''}</small></form>`;
    document.body.appendChild(d);
    d.querySelector('form').onsubmit = e => { e.preventDefault(); unlock(d.querySelector('input[type=password]').value, d.querySelector('input[type=checkbox]').checked); };
  }

  async function unlock(pw, remember) {
    try { P = await load(pw); } catch {
      store.set('pt_pw', null); document.getElementById('wlock')?.remove(); lockScreen('Feil passord'); return;
    }
    PW = pw; if (remember) store.set('pt_pw', pw);
    document.getElementById('wlock')?.remove();
    ready();
    setTimeout(webBar, 0);
  }

  // Start kursoppdatering (workflow_dispatch med token som kun har Actions-tilgang)
  const start = async (api, repo, h) => {
    const r = await realFetch(`${api}/workflows/mobil.yml/dispatches`, {method: 'POST', headers: h, body: JSON.stringify({ref: 'main'})});
    if (r.status !== 204) throw new Error(r.status === 401 || r.status === 403 || r.status === 404 ? 'Oppdaterings-tokenen mangler tilgang eller er utløpt' : 'GitHub svarte ' + r.status);
  };
  // «Oppdater kurser»: starter GitHub-jobben, venter til den er ferdig og laster siden på nytt.
  async function refreshNow(e) {
    e.preventDefault(); e.stopImmediatePropagation();
    if (!P.dispatch || !P.repo) { window.open(`https://github.com/${P.repo || ''}/actions/workflows/mobil.yml`, '_blank'); return; }
    const st = document.getElementById('status'), btn = document.getElementById('refresh');
    const say = t => { if (st) { st.textContent = '● ' + t; st.style.color = 'var(--amber)'; } };
    const api = `https://api.github.com/repos/${P.repo}/actions`, h = {Authorization: 'Bearer ' + P.dispatch, Accept: 'application/vnd.github+json'};
    const t0 = Date.now() - 30000, before = P.state.last_refresh;
    btn.disabled = true;
    try {
      say('STARTER');
      await start(api, P.repo, h);
      for (let i = 0; i < 60; i++) {
        await new Promise(ok => setTimeout(ok, 6000));
        say(`HENTER KURSER ${Math.round((Date.now() - t0 - 30000) / 1000)} S`);
        const q = await (await realFetch(`${api}/runs?event=workflow_dispatch&per_page=1`, {headers: h, cache: 'no-store'})).json();
        const run = (q.workflow_runs || [])[0];
        if (!run || Date.parse(run.created_at) < t0 || run.status !== 'completed') continue;
        if (run.conclusion !== 'success') throw new Error('OPPDATERING FEILET');
        say('PUBLISERER');
        for (let j = 0; j < 12; j++) {
          const n = await load(PW).catch(() => null);
          if (n && n.state.last_refresh !== before) { location.reload(); return; }
          await new Promise(ok => setTimeout(ok, 5000));
        }
        throw new Error('NY VERSJON IKKE SYNLIG ENNÅ');
      }
      throw new Error('TOK FOR LANG TID');
    } catch (err) { say(err.message); }
    btn.disabled = false;
  }

  function webBar() {
    const st = document.getElementById('status');
    if (st && !document.getElementById('webbar')) {
      const t = P.state.last_refresh ? new Date(P.state.last_refresh).toLocaleString('nb-NO', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}) : '—';
      st.insertAdjacentHTML('afterend', `<span id="webbar">SKRIVEBESKYTTET · kurser ${t} · <a href="../">mobil</a> · <a href="#" id="wlogout">logg ut</a></span>`);
      document.getElementById('wlogout').onclick = e => { e.preventDefault(); store.set('pt_pw', null); location.reload(); };
    }
    const foot = document.querySelector('footer span');
    if (foot) foot.textContent = 'PT / NETT · Kryptert kopi av porteføljen. Endringer gjøres i appen på Macen.';
    // appen setter «● LOKAL»; vis at dette er nettversjonen
    const fix = () => { if (st && st.textContent === '● LOKAL') st.textContent = '● NETT'; };
    fix(); new MutationObserver(fix).observe(st, {childList: true, characterData: true, subtree: true});
  }

  document.addEventListener('DOMContentLoaded', () => {
    const s = document.createElement('style'); s.textContent = css; document.head.appendChild(s);
    document.getElementById('refresh')?.addEventListener('click', e => P && refreshNow(e), true);
    const saved = store.get('pt_pw');
    if (saved) unlock(saved, true); else lockScreen();
  });
})();
