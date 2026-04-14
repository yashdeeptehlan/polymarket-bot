# Oracle Cloud Migration Guide

> **Status: PAUSED** — Oracle account provisioning in progress. All code is ready and committed (`99e4565`).
> Resume this guide when the Oracle Cloud free tier instance is accessible.

---

## What Was Done (committed 2026-03-25)

All migration code is already in `main`. No further code changes needed — this is a deployment task.

| File | Change |
|------|--------|
| `Dockerfile` | Root Python 3.11-slim image; no CMD (bot and api use same image with different commands); creates `/data` |
| `docker-compose.yml` | 4 services: bot (rw volume), api (ro volume), frontend (nginx), caddy (reverse proxy + TLS) |
| `Caddyfile` | `:80` with `/api/*` → `api:8000` and `/*` → `frontend:80`; swap `:80` to domain for auto-HTTPS |
| `src/paths.py` | Logic unchanged; comments updated from "Railway" to "Docker named volume / Oracle Cloud" |
| `.env.example` | `BOT_INTERNAL_URL` clarified as Railway-only; `SCAN_PAGE_DELAY=0.2`; `COINGECKO_RETRY_DELAY=60` added |

---

## Architecture on Oracle Cloud

```
                    Internet
                       │
                  [Caddy :80/:443]
                  /             \
         /api/* (strip prefix)   /*
                |                 |
          [api :8000]      [frontend :80]
                |
          [bot :internal]
                |
          [app_data volume /data]
           ├── paper_trades.jsonl
           ├── signal_history.jsonl
           ├── session.json
           └── bot.db
```

- **No `BOT_INTERNAL_URL` needed** — bot and api share the `app_data` named Docker volume; api reads JSONL + SQLite directly from `/data`.
- **`BOT_INTERNAL_URL`** is still supported in code for Railway or other split-VM deployments — just don't set it.

---

## Oracle Cloud Instance Spec

**Target: Always-Free tier**
- Shape: VM.Standard.A1.Flex (Ampere ARM) — 2 OCPUs, 12 GB RAM (free forever)
- OS: Ubuntu 22.04 or Oracle Linux 8
- Storage: 50 GB boot volume (free)
- Region: pick closest to you with A1 availability (US East / US West / Canada)

> Note: A1 Flex shapes have high demand. If "Out of capacity" — check back at off-peak hours or try a different region. Alternative: VM.Standard.E2.1.Micro (x86, 1 OCPU, 1 GB RAM) — less RAM but always available. Bot + API together use ~300–500 MB RAM, so E2.1 is tight but workable.

---

## Step-by-Step Deployment

### 1. Provision the instance

1. Oracle Cloud Console → Compute → Instances → Create Instance
2. Shape: VM.Standard.A1.Flex, 2 OCPUs, 12 GB RAM
3. Image: Canonical Ubuntu 22.04
4. Add your SSH public key (`~/.ssh/id_rsa.pub` or generate new)
5. VCN: create new default VCN (or use existing)
6. Public IP: enabled (ephemeral is fine; reserved IP is better)
7. Click Create

### 2. Open firewall ports

Oracle Cloud has two layers of firewall — both must allow ports 80 and 443:

**A. Security List (VCN level):**
- Console → Networking → Virtual Cloud Networks → your VCN → Security Lists → Default
- Add Ingress Rules:
  - Source: `0.0.0.0/0`, Protocol: TCP, Dest Port: `80`
  - Source: `0.0.0.0/0`, Protocol: TCP, Dest Port: `443`

**B. OS firewall (on the instance):**
```bash
sudo iptables -I INPUT -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save    # if installed
# Or for Ubuntu:
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
```

### 3. Install Docker on the instance

```bash
ssh ubuntu@<instance-public-ip>

# Install Docker
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
newgrp docker  # or re-login

# Install docker-compose plugin
sudo apt-get install -y docker-compose-plugin
docker compose version  # should print v2.x
```

### 4. Copy the repo to the instance

**Option A — git clone (recommended):**
```bash
git clone https://github.com/yashdeeptehlan/polymarket-bot.git
cd polymarket-bot
```

**Option B — rsync from local machine:**
```bash
# From your Mac:
rsync -avz --exclude='venv/' --exclude='node_modules/' --exclude='logs/' \
  "/Users/user/Documents/Polymarket Bot/" \
  ubuntu@<instance-ip>:~/polymarket-bot/
```

### 5. Create .env on the instance

```bash
cd ~/polymarket-bot
cp .env.example .env
nano .env  # or vim, or scp from local
```

**Minimum required settings for Oracle Cloud:**
```env
PAPER_TRADE=true
PAPER_BALANCE=100.0
STOP_LOSS_THRESHOLD=0.05
MAX_ENTRY_YES=0.90
SCAN_PAGE_DELAY=0.2
COINGECKO_RETRY_DELAY=60
# Optional Telegram alerts:
# TELEGRAM_BOT_TOKEN=...
# TELEGRAM_CHAT_ID=...
```

> `BOT_INTERNAL_URL` — do NOT set this. Leave it unset. The api reads files from the shared Docker volume directly.

### 6. Build and start

```bash
cd ~/polymarket-bot
docker compose up -d --build

# Verify all 4 containers are running:
docker compose ps
```

Expected output:
```
NAME                    STATUS          PORTS
polymarket-bot-bot-1     Up             (no ports exposed)
polymarket-bot-api-1     Up             (no ports exposed)
polymarket-bot-frontend-1 Up            (no ports exposed)
polymarket-bot-caddy-1   Up             0.0.0.0:80->80/tcp, 0.0.0.0:443->443/tcp
```

### 7. Verify the dashboard

Open `http://<instance-public-ip>` in a browser. You should see the dashboard. The bot will start its first full cycle immediately.

**Tail logs to confirm:**
```bash
docker compose logs -f bot      # bot cycle logs
docker compose logs -f api      # api startup + scan logs
docker compose logs -f caddy    # proxy logs
```

### 8. Enable HTTPS (optional but recommended)

1. Point a domain at the instance IP (A record in your DNS provider)
2. Edit `Caddyfile`:
   ```
   # Change:
   :80 {
   # To:
   yourdomain.com {
   ```
3. Reload Caddy:
   ```bash
   docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
   ```
   Caddy will auto-provision a Let's Encrypt certificate. No other config needed.

---

## Migrating Existing Trade Data

If there is trade history on Railway that should be preserved:

```bash
# On Railway (or local machine with Railway CLI):
railway run python -c "
import sys
with open('logs/paper_trades.jsonl') as f:
    sys.stdout.write(f.read())
" > paper_trades_backup.jsonl

# Copy to Oracle instance:
scp paper_trades_backup.jsonl ubuntu@<instance-ip>:~/

# On Oracle instance — put it in the Docker volume:
docker compose up -d  # volume must exist first
docker run --rm -v polymarket-bot_app_data:/data \
  -v ~/paper_trades_backup.jsonl:/backup.jsonl \
  ubuntu cp /backup.jsonl /data/paper_trades.jsonl
```

---

## Stopping / Updating

```bash
# Stop all containers (data preserved in volume):
docker compose down

# Update code and rebuild:
git pull
docker compose up -d --build

# Full reset (DELETES all trade data):
docker compose down -v   # WARNING: destroys app_data volume
```

---

## Troubleshooting

| Symptom | Check |
|---------|-------|
| `http://<ip>` not loading | Oracle Security List + `ufw` ports 80/443 open? |
| Dashboard shows "scanning…" | Bot still on first cycle (takes ~10 min). Check `docker compose logs -f bot` |
| Caddy HTTPS cert fails | Domain DNS propagated? Port 443 open in Security List? |
| `Out of capacity` for A1.Flex | Try different region or wait for off-peak. E2.1.Micro works as fallback |
| `app_data` volume missing data | Did you `docker compose up` before copying backup files? Volume created on first `up` |
| CoinGecko "using cached prices" | Normal — rate limited on free tier. Cached prices are served instead. |
| Bot container exits immediately | Check `docker compose logs bot` — likely `.env` missing or malformed |

---

## Current Blocker

Oracle account is currently acting up / provisioning taking longer than expected. All code is ready. Resume from **Step 1** above once account access is confirmed.
