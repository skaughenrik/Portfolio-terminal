"""Publiser porteføljen fra Macen til GitHub (kryptert), slik at mobilsiden kan oppdateres uten Macen.

Kjøres med PUBLISER.command. Første gang spør skriptet om:
  - et passord for mobilsiden (minst 12 tegn). Lagres i data/mobil-passord.txt (aldri i Git) og settes
    automatisk som GitHub-secret PORTFOLIO_PASSWORD, så du slipper å gjøre det selv.
  - en GitHub-token (fine-grained, kun dette repoet) med rettighetene
    Contents: Read and write  og  Secrets: Read and write. Lagres i data/github-token.txt.
Hver kjøring laster opp kryptert portefølje (vault/portfolio.json.enc) og kurshistorikk
(vault/price_history.json.enc). Opplastingen starter en ny bygging av mobilsiden.
Passordet sendes aldri i klartekst: secreten krypteres med repoets offentlige nøkkel før den sendes."""
import base64, getpass, json, os, ssl, sys, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'data'
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crypto  # noqa: E402

CONFIG = json.loads((Path(__file__).parent / 'config.json').read_text())
REPO = CONFIG['repo']
PW_FILE, TOKEN_FILE, SECRET_SET = 'mobil-passord.txt', 'github-token.txt', 'mobil-secret-satt.txt'

def secret(name, prompt, minlen, confirm=False):
    f = DATA / name
    if f.exists() and f.read_text().strip():
        return f.read_text().strip()
    v = getpass.getpass(prompt).strip()
    if len(v) < minlen:
        sys.exit(f'For kort (minst {minlen} tegn).')
    if confirm and getpass.getpass('Gjenta passordet: ').strip() != v:
        sys.exit('Passordene var ulike. Prøv igjen.')
    write_private(f, v)
    return v

def write_private(f, text):
    old = os.umask(0o077)
    try:
        f.write_text(text)
    finally:
        os.umask(old)

def tls():
    """Python fra python.org på Mac har ingen sertifikater som standard: bruk certifi sine."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()

TLS = tls()

def gh(method, path, token, body=None):
    req = urllib.request.Request(f'https://api.github.com/repos/{REPO}{path}', method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
                                          'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'portfolio-terminal'})
    try:
        with urllib.request.urlopen(req, timeout=60, context=TLS) as r:
            t = r.read()
            return json.loads(t) if t else {}
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == 'GET':
            return None
        msg = e.read().decode()[:300]
        if e.code in (401, 403):
            sys.exit(f'GitHub avviste tokenen ({e.code}). Sjekk at den gjelder {REPO} og har Contents og Secrets: '
                     f'Read and write. Slett data/{TOKEN_FILE} og kjør på nytt for å legge inn en ny.\n{msg}')
        sys.exit(f'GitHub svarte {e.code}: {msg}')

def set_secret(token, name, value):
    from nacl import encoding, public
    k = gh('GET', '/actions/secrets/public-key', token)
    if not k:
        sys.exit('Fant ikke repoets nøkkel for secrets. Har tokenen Secrets: Read and write?')
    sealed = public.SealedBox(public.PublicKey(k['key'].encode(), encoding.Base64Encoder())).encrypt(value.encode())
    gh('PUT', f'/actions/secrets/{name}', token, {'encrypted_value': base64.b64encode(sealed).decode(), 'key_id': k['key_id']})

def upload(token, src, dest, password, message):
    box = crypto.encrypt(src.read_bytes(), password)
    body = {'message': message, 'content': base64.b64encode(json.dumps(box).encode()).decode()}
    cur = gh('GET', f'/contents/{dest}', token)
    if cur and cur.get('sha'):
        body['sha'] = cur['sha']
    gh('PUT', f'/contents/{dest}', token, body)

def main():
    password = secret(PW_FILE, 'Velg passord for mobilsiden (minst 12 tegn): ', 12, confirm=True)
    token = secret(TOKEN_FILE, 'Lim inn GitHub-token (vises ikke): ', 20)
    flag = DATA / SECRET_SET
    if not flag.exists():
        set_secret(token, 'PORTFOLIO_PASSWORD', password)
        write_private(flag, 'PORTFOLIO_PASSWORD satt i GitHub. Slett denne filen hvis passordet endres.\n')
        print('Passordet er lagret som secret i GitHub.')
    flag2 = DATA / 'mobil-oppdater-satt.txt'
    if not flag2.exists():
        # «Oppdater kurser nå» på mobil/PC trenger en egen token som BARE kan starte oppdateringen (Actions).
        print('\nFor knappen «Oppdater kurser nå» trengs en egen, begrenset token (kun Actions). Lag den her:')
        print(f'  https://github.com/settings/personal-access-tokens/new?name=portefolje-oppdater&target_name={REPO.split("/")[0]}&expires_in=365&actions=write')
        print(f'  Velg «Only select repositories» → {REPO.split("/")[1]}, trykk Generate token og kopier den.')
        t2 = getpass.getpass('Lim inn oppdaterings-token (vises ikke, Enter for å hoppe over): ').strip()
        if t2:
            set_secret(token, 'PORTFOLIO_DISPATCH_TOKEN', t2)
            write_private(flag2, 'PORTFOLIO_DISPATCH_TOKEN satt i GitHub. Slett denne filen for å bytte token.\n')
            print('Oppdater-knappen på mobil og PC er aktivert.')
    cache = DATA / 'price_history.json'
    if cache.exists():   # gir GitHub en ferdig kurshistorikk, så første bygging slipper å hente alt fra Yahoo
        upload(token, cache, 'vault/price_history.json.enc', password, 'Oppdater kryptert kurshistorikk')
    upload(token, DATA / 'portfolio.json', 'vault/portfolio.json.enc', password, 'Oppdater kryptert portefølje')
    print(f'Ferdig. Mobilsiden bygges på nytt om 1–3 minutter: https://{REPO.split("/")[0]}.github.io/{REPO.split("/")[1]}/')

if __name__ == '__main__':
    main()
