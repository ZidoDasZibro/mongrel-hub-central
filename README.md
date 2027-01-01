# Mongrel Hub Central

Slim data hub for the Mongrel Horde Star Citizen organization.  
**Version 0.8.0**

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
| `MONGREL_CENTRAL_DATA` | (unset) | Directory for JSON files (preferred) |
| `MONGREL_DATA` | `data/` | Legacy directory for JSON files, used if `MONGREL_CENTRAL_DATA` is unset |
| `MONGREL_CENTRAL_FLUSH_INTERVAL` | `5` | Seconds between coalesced telemetry writes |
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

## Data files and persistence

All durable state is stored as JSON in one data directory, chosen in this order:
`MONGREL_CENTRAL_DATA`, then the legacy `MONGREL_DATA`, then `data/`.

- `org_inventory.json` (inventory scans)
- `shared_telemetry.json` (latest telemetry snapshot per member)
- `wanted_items.json`
- `ops.json`
- `snare_lanes.json`
- `groups.json` (OP groups)
- `beacons.json` (group beacons)

Writes are atomic (temp file + rename). A corrupt file is moved aside as
`<name>.corrupt-<timestamp>` and that category starts empty, so the hub still starts.
Telemetry pushes are frequent, so their writes are coalesced: the newest snapshot is
saved at most every `MONGREL_CENTRAL_FLUSH_INTERVAL` seconds (default 5) and on clean shutdown.

Kept in memory only (lost on restart, by design): pending Discord logins and
single-use login results (max 5 minutes), and per-IP rate-limit counters.

### Hosted deployment (Fly.io)

The hosted hub at https://mongrel-hub-central.fly.dev mounts a 1 GB Fly volume
`central_data` (region `fra`) at `/data`, with `MONGREL_CENTRAL_DATA=/data` set in `fly.toml`.
Data therefore survives deploys, restarts and machine auto-stop. The app runs on a
single machine because a volume belongs to one machine; do not scale it out.

### Wiping data (intentional reset)

Run on the machine through SSH. Every wipe first copies the current files to
`<data dir>/backups/<UTC timestamp>/`.

```bash
# Show what is stored
fly ssh console -a mongrel-hub-central -C "python -m central_admin status"

# Dry run: without --confirm nothing changes
fly ssh console -a mongrel-hub-central -C "python -m central_admin wipe --category snares"

# Wipe one category: inventory, telemetry, wanted, ops, snares, groups, beacons
fly ssh console -a mongrel-hub-central -C "python -m central_admin wipe --category snares --confirm"

# Wipe everything
fly ssh console -a mongrel-hub-central -C "python -m central_admin wipe --category all --confirm"

# List backups
fly ssh console -a mongrel-hub-central -C "python -m central_admin backups"
```

The running server keeps its data in memory, so restart the machine after a wipe:

```bash
fly machine restart <machine id> -a mongrel-hub-central
```

There is no HTTP endpoint for wiping data.

---

## Notes

- Bind is `0.0.0.0` so other machines can reach it. Put it behind a firewall or reverse proxy if exposed publicly.
- No authentication beyond the optional shared key. Do not put sensitive personal data here.
- Designed to stay slim. Feature work lives in the client: https://github.com/ZidoDasZibro/mongrel-hub
