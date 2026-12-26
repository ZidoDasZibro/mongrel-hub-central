# Mongrel Hub Central

Slim data hub for the Mongrel Horde Star Citizen organization.

Stores and shares:
- Inventory scans (who has what, where)
- Shared telemetry snapshots
- Wanted items
- Ops calendar
- Snare / interdiction lanes

No Discord auth. Optional `X-Hub-Key`. Rate limited. JSON on disk.

## Run

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python main.py
```

Listens on `0.0.0.0:8001` by default.

## Optional env

- `MONGREL_HUB_KEY` — require this on write endpoints
- `MONGREL_DATA` — data directory (default `data/`)
- `MONGREL_HUB_RATE` — requests per minute per IP (default 30)

## Endpoints

- `GET /health`
- `POST /api/inventory/scan`
- `GET /api/inventory/org`
- `GET /api/inventory/search?q=`
- `POST /api/telemetry`
- `GET /api/telemetry`
- `GET /api/telemetry/{member_id}`
- `GET|POST /api/wanted`
- `GET|POST /api/ops`
- `GET|POST /api/snares`
