# Kjøre Portfolio Terminal på en liten skyserver (kun via Tailscale)

Mål: se ferske kurser fra mobilen uten at Macen er på. Serveren henter kurser selv hvert kvarter.

## Du trenger
- En liten Linux-server (Ubuntu 22.04 eller 24.04, 1 GB minne holder), f.eks. Hetzner CX22, DigitalOcean eller lignende (ca. 50–80 kr/mnd). Velg Europa.
- Tailscale-konto (gratis) og Tailscale på mobilen.

## Steg
1. Opprett serveren og logg inn med SSH som root.
2. Kopier mappen `portfolio-terminal` (uten `data/` og `.venv/`) til serveren, f.eks. fra Macen:
   `rsync -av --exclude data --exclude .venv --exclude .git ~/Downloads/portfolio-terminal/ root@SERVER-IP:/root/pt/`
3. På serveren: `cd /root/pt && bash server/install.sh`. Scriptet installerer Tailscale (åpner en lenke du godkjenner), setter brannmur (kun SSH og Tailscale), lager tjenesten og ber om en PIN.
4. Kopier dataene (ta backup først, og ikke kopier tilbake senere): 
   `scp ~/Downloads/portfolio-terminal/data/portfolio.json root@SERVER-IP:/opt/portfolio-terminal/data/`
   Så på serveren: `systemctl restart portfolio`.
5. På mobilen: slå på Tailscale og åpne adressen scriptet skrev ut (`http://100.x.x.x:8765`). Logg inn med PIN.

## Viktig
- Fra nå er serverens `data/portfolio.json` den ekte kilden. Slutt å registrere på Macen, ellers får du to ulike versjoner. Appen tar daglige sikkerhetskopier i `data/backups/` på serveren. Hent dem hjem av og til: `scp -r root@SERVER-IP:/opt/portfolio-terminal/data/backups ~/`.
- Yahoo kan av og til blokkere skyservere. Da vises KURSFEIL og sist lagrede kurser, merket som gamle.
- Oppdatere appen: kopier nye filer og kjør `systemctl restart portfolio`.
