#!/bin/bash
# Laster opp porteføljen (kryptert) til GitHub, så mobilsiden får dine siste beholdninger og transaksjoner.
# Kjør etter at du har endret beholdninger/transaksjoner i appen. Kursene oppdateres av GitHub selv.
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then python3 -m venv .venv; fi
if ! .venv/bin/python -c 'import yfinance, cryptography, nacl, certifi' 2>/dev/null; then
  .venv/bin/python -m pip install -q -r requirements.txt -r mobile/requirements.txt
fi
.venv/bin/python mobile/publish.py
