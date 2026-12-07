#!/bin/bash
# Kjører testene med syntetiske data. Rører ikke data/portfolio.json.
cd "$(dirname "$0")"
PY=.venv/bin/python; [ -x "$PY" ] || PY=python3
"$PY" -m unittest discover -s tests -v
