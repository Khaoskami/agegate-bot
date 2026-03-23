# AgeGate

Discord age verification bot with legally binding consent agreements, cross-server recognition, and a server owner web dashboard.

## Architecture

**Layer 1 — Discord Bot:** Slash commands, persistent button views, DM-based verification with a 10-layer image analysis pipeline.

**Layer 2 — Legal Consent Engine:** Paginated legal document system with double-confirmation signing, SHA-256 hashed agreements stored permanently in SQLite.

**Layer 3 — Web Dashboard:** FastAPI helpdesk for server owners — search members, view signed agreements, audit logs, and a JSON API.

## Quick Start (Local)

```bash
# 1. Clone
git clone https://github.com/Khaoskami/agegate-bot.git
cd agegate-bot

# 2. Configure
cp .env.example .env
# Edit .env — set DISCORD_TOKEN at minimum

# 3. Generate secrets
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Paste output into ENCRYPTION_KEY in .env

python -c "import secrets; print(secrets.token_hex(32))"
# Paste output into WEB_SECRET in .env

# 4. Install deps
pip install -r requirements.txt
sudo apt install tesseract-ocr  # Ubuntu/Debian

# 5. Run
python bot.py
```

Dashboard will be at `http://localhost:8080`. Use `/get-api-key` in Discord to log in.

## Zero-Budget Deployment (Railway)

Railway's free trial gives you $5 credit — enough for weeks of runtime. After that, the Hobby plan is $5/mo with no usage limits for a bot this size.

### Step 1 — Discord Bot Setup

1. Go to [discord.com/developers/applications](https://discord.com/developers/applications)
2. Create a new application → Bot section → copy the **Bot Token**
3. Enable these **Privileged Gateway Intents:**
   - Server Members Intent ✅
   - Message Content Intent ✅
4. Bot Permissions (for the invite link): `Manage Roles`, `Send Messages`, `Use Slash Commands`, `Embed Links`
5. Generate an invite link with those permissions and invite to your server

### Step 2 — Push to GitHub

```bash
cd agegate-bot
git init
git add .
git commit -m "Initial commit"
git remote add origin https://github.com/Khaoskami/agegate-bot.git
git push -u origin main
```

### Step 3 — Deploy on Railway

1. Go to [railway.app](https://railway.app) → sign in with GitHub
2. **New Project → Deploy from GitHub repo** → select `agegate-bot`
3. Railway auto-detects the Dockerfile

#### Add a persistent volume

4. Click the service → **Settings → Volumes → Add Volume**
   - Mount path: `/app/data`
   - This is critical — without it, your SQLite database resets on every deploy

#### Set environment variables

5. Click **Variables** and add these:

| Variable | Value |
|---|---|
| `DISCORD_TOKEN` | Your bot token |
| `ENCRYPTION_KEY` | Generate with: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `WEB_SECRET` | Generate with: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `WEB_BASE_URL` | `https://your-app.up.railway.app` (Railway gives you this after first deploy) |
| `WEB_PORT` | `8080` |
| `ORG_NAME` | Your organization name for legal docs |
| `LEGAL_CONTACT_EMAIL` | Your contact email for legal docs |
| `API_MASTER_KEY` | *(optional)* Generate with: `python -c "import secrets; print('ag_master_' + secrets.token_urlsafe(32))"` |

#### Expose the web dashboard

6. **Settings → Networking → Generate Domain** — this gives you the public HTTPS URL
7. Update `WEB_BASE_URL` to match the generated domain (e.g., `https://agegate-production.up.railway.app`)

#### Deploy

8. Railway auto-deploys on push to `main`. First deploy takes ~2 minutes (building Docker image).
9. Check logs — you should see:
   ```
   Database connected
   Cogs loaded
   Commands synced
   Web dashboard running on https://...
   Logged in as AgeGate#1234
   ```

### Step 4 — First Server Setup

1. In your Discord server, run `/setup-verify` in the channel where you want the verification panel
2. Run `/get-api-key` to get your dashboard API key
3. Visit your Railway URL, paste the API key, and you're in

## Alternative: Fly.io (also zero-budget friendly)

```bash
# Install flyctl
curl -L https://fly.io/install.sh | sh

# From the agegate-bot directory:
fly launch --no-deploy
# Choose a region close to you, say yes to Dockerfile

# Create persistent volume
fly volumes create agegate_data --size 1 --region YOUR_REGION

# Add to fly.toml:
# [mounts]
#   source = "agegate_data"
#   destination = "/app/data"

# Set secrets
fly secrets set DISCORD_TOKEN="your_token"
fly secrets set ENCRYPTION_KEY="your_key"
fly secrets set WEB_SECRET="your_secret"
fly secrets set WEB_BASE_URL="https://your-app.fly.dev"

# Deploy
fly deploy
```

## Security Checklist

- [x] Fernet (AES) encryption for temporary analysis records
- [x] SHA-256 document integrity hashing
- [x] No raw image storage — memory-only analysis
- [x] Auto-purge of temp records every 30 minutes
- [x] HTTPOnly + Secure session cookies
- [x] CORS locked to own domain
- [x] CSP headers (default-src 'self')
- [x] X-Frame-Options: DENY
- [x] Rate limiting on login (5/min) and API endpoints
- [x] Per-guild API key authentication
- [x] Rotatable API keys
- [x] GDPR purge command (`/purge-user`)
- [ ] Set `ENCRYPTION_KEY` (persistent across restarts)
- [ ] Set `WEB_SECRET` (session encryption)
- [ ] Set real `WEB_BASE_URL` (HTTPS)
- [ ] Set `ORG_NAME` and `LEGAL_CONTACT_EMAIL`
- [ ] Database backups (see below)

## Database Backups

The SQLite database at `/app/data/agegate.db` contains all permanent records. Set up backups:

**Option A — Cron on the host (if you have shell access):**
```bash
# Every 6 hours, copy the DB to a backup location
0 */6 * * * cp /app/data/agegate.db /backups/agegate-$(date +\%Y\%m\%d-\%H\%M).db
```

**Option B — Discord channel backup (zero-cost):**
The bot can upload the DB file to a private Discord channel. Add this to a background task if needed — the DB will be small (< 8MB for most deployments, well under Discord's file limit).

## Bot Commands

| Command | Permission | Description |
|---|---|---|
| `/setup-verify` | Administrator | Deploy verification panel |
| `/get-api-key` | Administrator | Get dashboard API key |
| `/regen-api-key` | Administrator | Rotate API key |
| `/verify-status @user` | Moderate Members | Check verification status |
| `/verify-stats` | Moderate Members | Server + global stats |
| `/view-agreement @user` | Moderate Members | View agreement summary |
| `/audit-log` | Administrator | View last 15 audit entries |
| `/purge-user @user` | Administrator | GDPR: delete all user data |
| `/unverify @user` | Administrator | Remove role + revoke agreement |
| `/force-purge` | Administrator | Clean up expired temp records |

## License

MIT
