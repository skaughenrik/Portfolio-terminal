#!/bin/bash
# Starter appen for tilgang fra mobilen via Tailscale (privat, kryptert nett). Krever PIN-kode.
cd "$(dirname "$0")"
TS=""
for c in tailscale /Applications/Tailscale.app/Contents/MacOS/Tailscale; do
  if command -v "$c" >/dev/null 2>&1 || [ -x "$c" ]; then TS="$c"; break; fi
done
IP=""
[ -n "$TS" ] && IP=$("$TS" ip -4 2>/dev/null | head -1)
if [ -z "$IP" ]; then
  echo 'Fant ikke Tailscale-adressen. Installer Tailscale (tailscale.com/download), logg inn og prøv igjen.'
  echo 'Kontroller at Tailscale er på (ikon i menylinjen).'
  exit 1
fi
mkdir -p data
if [ ! -s data/mobil-pin.txt ]; then
  read -s -p 'Velg en PIN-kode for mobilen (minst 6 tegn): ' PIN; echo
  if [ ${#PIN} -lt 6 ]; then echo 'For kort PIN.'; exit 1; fi
  (umask 077; printf '%s' "$PIN" > data/mobil-pin.txt)
fi
if [ ! -d .venv ]; then python3 -m venv .venv; fi
if ! .venv/bin/python -c 'import yfinance' 2>/dev/null; then .venv/bin/python -m pip install -r requirements.txt; fi
echo "Åpne på mobilen (Tailscale må være på): http://$IP:8765"
echo 'Macen må være våken. Stopp med Ctrl+C.'
export PORTFOLIO_HOST="$IP" PORTFOLIO_PIN="$(cat data/mobil-pin.txt)" PORTFOLIO_NO_BROWSER=1
exec caffeinate -i .venv/bin/python app.py
