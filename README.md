# ElectronicDealHunter

Self-hosted, zero-dependency Python application for monitoring U.S. electronics and hardware listings across marketplaces, surplus auctions, RSS feeds, and email alerts.

Built on the Python 3.11+ / 3.12+ standard library with no third-party PyPI packages required (`requirements.txt`). Runs in a lightweight container (`mem_limit: 160m`) with SQLite storage and a local Web UI.

## Key Capabilities

- **Multi-channel ingestion:** Unified webhook endpoint (`POST /api/ingest`) with Bearer token and `HMAC-SHA256` replay protection (`ingest.py`), read-only IMAP-SSL saved-search email collection (`email_collector.py`), FreshRSS bridge (`freshrss_bridge.py`), RSS/surplus feeds (`sources.py`), and HTTP `ETag`/`If-Modified-Since` page monitoring (`page_monitor.py`).
- **Rule-based hardware matching:** Compiled rule engine (`catalog.py`) covering local LLM GPUs (>=24 GB VRAM), unified-memory systems (>=32 GB), U.S. unlocked smartphones, and budget homelab/enterprise surplus hardware, filtering defective units, empty boxes, and carrier-locked devices.
- **Deduplication & four-tier valuation:** Multi-layer listing deduplication, landed-cost calculation (shipping, fees, missing components), four-tier market valuation (`valuation.py`), and 90-day SVG price-history charts (`webui.py`).
- **Automated alerts & AI risk triage:** Optional Telegram notifications and OpenAI-compatible AI screening (`risk_ai.py`) with deterministic fallback when quotas are exhausted.

## Architecture

```mermaid
flowchart LR
    A["Multi-Channel Sources<br/>Webhooks / IMAP / FreshRSS / RSS / Page Monitors"] --> B["Ingestion & Filtering<br/>HMAC Auth / Deduplication / Hardware Rules"]
    B --> C["Valuation Engine<br/>Landed Cost + 4-Tier Market Baseline"]
    C --> D["Storage & Delivery<br/>SQLite + Local Web UI (90-Day SVG) + Telegram"]
```

## Screenshot

![ElectronicDealHunter synthetic demo report](images/dealhunter-demo.png)

## Quick Start (Offline Synthetic Demo)

Requires Python 3.11 or 3.12 (no `pip install` needed):

```bash
git clone https://github.com/daiq-bot/electronic-deal-hunter.git
cd electronic-deal-hunter
python demo_v04.py
```

The demo loads synthetic listings and completed-sales baselines from `config.demo.json` and `demo.json`, filters duplicates and defective items, and writes `demo-report-v04.html` locally without making external network requests.

## Configuration

1. Copy the example configuration and environment template:
   ```bash
   cp .env.example .env
   cp config.example.json config.json
   ```
2. Edit `.env` to add optional credentials (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DEAL_AI_KEY`, or marketplace API keys).
3. Edit `config.json` to enable desired sources, price thresholds, and valuation inputs (`inputs/catalog.example.json`, `inputs/listings.example.json`).

## Running with Python

```bash
# Dry run against configured sources
python hunter.py --config config.json --db data/hunter.sqlite run

# Live run with local Web UI on http://127.0.0.1:8087/
python hunter.py --config config.json --db data/hunter.sqlite --live --serve run
```

## Docker Deployment

```bash
cp .env.example .env
cp config.example.json config.json
docker compose up -d --build
docker exec dealhunter python /app/migrate_db.py --db /app/data/hunter.sqlite
```

The Web UI binds to `127.0.0.1:8087` by default (`/health` for health checks, `/api/status` and `/api/coverage` for JSON telemetry). Set `DEALHUNTER_PUBLIC_URL` in `.env` if you expose the ingest endpoint behind a reverse proxy or private VPN.

## Data Sources

- **Local JSON / Manual feeds:** `inputs/listings.example.json`, `demo.json`
- **Webhook ingestion (`POST /api/ingest`):** Authenticated JSON payloads from browser clippers, bookmarklets, or companion workers
- **Email alerts (`email_collector.py`):** Read-only IMAP-SSL parsing for saved-search notifications
- **RSS & public surplus feeds (`sources.py`, `freshrss_bridge.py`):** Standard RSS/Atom feeds and public surplus auction listings
- **Authorized APIs:** Optional connectors configured via environment variables in `.env.example`

## Automated Tests

```bash
python -m unittest discover -s tests -v
```

## License

MIT License - Copyright (c) 2026 Qichang Dai. See [LICENSE](LICENSE).
