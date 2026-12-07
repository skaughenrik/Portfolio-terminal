#!/bin/bash
# Kjøres som root på en ny Ubuntu 22.04/24.04-server: bash install.sh
# Setter opp Portfolio Terminal som tjeneste, kun tilgjengelig via Tailscale (ingen åpne porter mot internett).
set -e
[ "$(id -u)" = 0 ] || { echo 'Kjør som root (sudo bash install.sh)'; exit 1; }
APP=/opt/portfolio-terminal
apt-get update -y && apt-get install -y python3 python3-venv curl ufw
# Tailscale
command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh
tailscale up
TSIP=$(tailscale ip -4 | head -1)
# Brannmur: bare SSH og Tailscale inn
ufw default deny incoming; ufw allow OpenSSH; ufw allow in on tailscale0; ufw --force enable
# Appen (forventer at filene ligger i mappen ved siden av denne scriptmappen)
mkdir -p $APP && cp -r "$(dirname "$0")"/../{app.py,static,requirements.txt} $APP/
mkdir -p $APP/data
python3 -m venv $APP/.venv && $APP/.venv/bin/pip install -r $APP/requirements.txt
if [ ! -s $APP/data/mobil-pin.txt ]; then
  read -s -p 'Velg PIN (minst 6 tegn): ' PIN; echo; (umask 077; printf '%s' "$PIN" > $APP/data/mobil-pin.txt)
fi
cat > /etc/systemd/system/portfolio.service <<UNIT
[Unit]
Description=Portfolio Terminal
After=network-online.target tailscaled.service
[Service]
WorkingDirectory=$APP
Environment=PORTFOLIO_HOST=$TSIP PORTFOLIO_NO_BROWSER=1 PORTFOLIO_AUTOREFRESH=1 TZ=Europe/Oslo
ExecStart=/bin/bash -c 'PORTFOLIO_PIN="\$(cat $APP/data/mobil-pin.txt)" exec $APP/.venv/bin/python app.py'
Restart=always
RestartSec=10
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload && systemctl enable --now portfolio
echo "Ferdig. Åpne på mobilen (Tailscale på): http://$TSIP:8765"
echo "Legg inn dataene dine: kopier data/portfolio.json til $APP/data/ og kjør: systemctl restart portfolio"
