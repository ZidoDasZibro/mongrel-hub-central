# Mongrel Hub Central

Slim data hub for the Mongrel Horde Star Citizen organization.  
**Version 0.5.0**

Stores and shares:
- Inventory scans (who has what, where)
- Shared telemetry snapshots
- Wanted items
- Ops calendar
- Snare / interdiction lanes

No Discord auth. Optional `X-Hub-Key` on writes. Rate limited. JSON on disk.

Clients connect by URL only — no code change on either side when you host this.

---

## Install

Requires Python 3.10+.

### Linux

```bash
git clone https://github.com/ZidoDasZibro/mongrel-hub-central.git
cd mongrel-hub-central
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python main.py
```

Listens on `0.0.0.0:8001`.

### Windows

```powershell
git clone https://github.com/ZidoDasZibro/mongrel-hub-central.git
cd mongrel-hub-central
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Listens on `0.0.0.0:8001`.

---

## Optional environment

| Variable | Default | Purpose |
|----------|---------|---------|
| `MONGREL_HUB_KEY` | (empty) | Require this value on all write endpoints via `X-Hub-Key` header |
| `MONGREL_DATA` | `data/` | Directory for JSON files |
| `MONGREL_HUB_RATE` | `30` | Requests per minute per IP |

**Linux**
```bash
export MONGREL_HUB_KEY="your-shared-secret"
export MONGREL_DATA="/var/lib/mongrel-hub"
python main.py
```

**Windows (PowerShell)**
```powershell
$env:MONGREL_HUB_KEY = "your-shared-secret"
$env:MONGREL_DATA = "C:\mongrel-hub-data"
python main.py
```

---

## How clients connect

The hosted central hub runs at **`https://mongrel-hub-central.fly.dev`** and is built directly into the Mongrel Hub client—users do not need to enter a URL manually.

- If `MONGREL_HUB_KEY` is set on the server, configure the matching Hub key on the client (or via `MONGREL_HUB_KEY`).
- To point a client at a self-hosted instance instead, override it with the `MONGREL_CENTRAL_HUB` environment variable.

Clients fall back to local data if this hub is unreachable.

---

## Endpoints

| Method | Path | Notes |
|--------|------|-------|
| GET | `/health` | Status + counts |
| GET | `/` | Service info |
| POST | `/api/inventory/scan` | Write (key required if set) |
| GET | `/api/inventory/org` | All scans |
| GET | `/api/inventory/search?q=` | Search by item name |
| POST | `/api/telemetry` | Write snapshot |
| GET | `/api/telemetry` | All members |
| GET | `/api/telemetry/{member_id}` | One member |
| GET | `/api/wanted` | List |
| POST | `/api/wanted` | Add |
| GET | `/api/ops` | List |
| POST | `/api/ops` | Add |
| GET | `/api/snares` | List |
| POST | `/api/snares` | Add |

Write endpoints check rate limit and optional `X-Hub-Key`.

---

## Data files

Stored under `MONGREL_DATA` (default `data/`):

- `org_inventory.json`
- `shared_telemetry.json`
- `wanted_items.json`
- `ops.json`
- `snare_lanes.json`

Back these up if you care about persistence.

---

## Notes

- Bind is `0.0.0.0` so other machines can reach it. Put it behind a firewall or reverse proxy if exposed publicly.
- No authentication beyond the optional shared key. Do not put sensitive personal data here.
- Designed to stay slim. Feature work lives in the client: https://github.com/ZidoDasZibro/mongrel-hub
