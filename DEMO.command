#!/bin/bash
# Starter Portfolio Terminal med SYNTETISKE data på port 8766, uten kurshenting. Rører ikke data/portfolio.json.
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then echo 'Kjør START.command først (lager .venv).'; exit 1; fi
DEMO_DIR="$(mktemp -d -t portfolio-demo)"
cp tests/fixtures/demo_portfolio.json "$DEMO_DIR/portfolio.json"
echo "Demo-data i $DEMO_DIR (slettes ikke automatisk, men er bare en kopi)."
PORTFOLIO_DATA="$DEMO_DIR/portfolio.json" PORTFOLIO_PORT=8766 PORTFOLIO_OFFLINE=1 exec .venv/bin/python app.py
