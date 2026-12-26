from fastapi import FastAPI, Body, Header, HTTPException, Request
from typing import Dict, Any, Optional
import json
import os
from pathlib import Path
import time
from collections import defaultdict

app = FastAPI(title="Mongrel Hub Central", version="0.5.0")

DATA_DIR = Path(os.getenv("MONGREL_DATA", "data"))
DATA_DIR.mkdir(exist_ok=True)
INVENTORY_FILE = DATA_DIR / "org_inventory.json"
TELEMETRY_FILE = DATA_DIR / "shared_telemetry.json"
HUB_KEY = os.getenv("MONGREL_HUB_KEY", "")
RATE_LIMIT = int(os.getenv("MONGREL_HUB_RATE", "30"))

rate_counts = defaultdict(list)

def load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            pass
    return default

def save_json(path: Path, data):
    path.write_text(json.dumps(data, indent=2))

def check_rate(request: Request):
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    rate_counts[ip] = [t for t in rate_counts[ip] if now - t < 60]
    if len(rate_counts[ip]) >= RATE_LIMIT:
        raise HTTPException(429, "Rate limit exceeded")
    rate_counts[ip].append(now)

def check_key(x_hub_key: Optional[str] = Header(None)):
    if HUB_KEY and x_hub_key != HUB_KEY:
        raise HTTPException(401, "Invalid or missing X-Hub-Key")

WANTED_FILE = DATA_DIR / "wanted_items.json"
OPS_FILE = DATA_DIR / "ops.json"
SNARES_FILE = DATA_DIR / "snare_lanes.json"

INVENTORY = load_json(INVENTORY_FILE, [])
SHARED_TELEMETRY: Dict[str, Dict] = load_json(TELEMETRY_FILE, {})
WANTED = load_json(WANTED_FILE, [])
OPS = load_json(OPS_FILE, [])
SNARES = load_json(SNARES_FILE, [])

@app.get("/health")
async def health():
    return {"status": "ok", "version": "0.5.0", "inventory": len(INVENTORY), "telemetry": len(SHARED_TELEMETRY), "wanted": len(WANTED), "ops": len(OPS), "snares": len(SNARES)}

@app.post("/api/inventory/scan")
async def scan_inventory(
    request: Request,
    location: str = Body(...),
    items: list = Body(...),
    owner_id: str = Body(...),
    owner_name: str = Body(...),
    x_hub_key: Optional[str] = Header(None)
):
    check_rate(request)
    check_key(x_hub_key)
    entry = {
        "location": location,
        "items": items,
        "owner_id": owner_id,
        "owner_name": owner_name,
        "timestamp": time.time()
    }
    INVENTORY.append(entry)
    save_json(INVENTORY_FILE, INVENTORY)
    return {"recorded": True, "total": len(INVENTORY)}

@app.get("/api/inventory/org")
async def get_org():
    return {"entries": INVENTORY, "total": len(INVENTORY)}

@app.get("/api/inventory/search")
async def search(q: str = ""):
    ql = q.lower()
    results = []
    for e in INVENTORY:
        for item in e.get("items", []):
            name = str(item.get("name") or item.get("item") or "")
            if ql in name.lower():
                results.append({
                    "item": name,
                    "quantity": item.get("quantity"),
                    "location": e["location"],
                    "owner_id": e["owner_id"],
                    "owner_name": e["owner_name"],
                })
    return {"query": q, "results": results}

@app.post("/api/telemetry")
async def push_telemetry(
    request: Request,
    member_id: str = Body(...),
    member_name: Optional[str] = Body(None),
    data: Dict[str, Any] = Body(...),
    x_hub_key: Optional[str] = Header(None)
):
    check_rate(request)
    check_key(x_hub_key)
    snapshot = {
        "member_id": member_id,
        "member_name": member_name or member_id,
        "timestamp": time.time(),
        "data": data
    }
    SHARED_TELEMETRY[member_id] = snapshot
    save_json(TELEMETRY_FILE, SHARED_TELEMETRY)
    return {"ok": True, "members": len(SHARED_TELEMETRY)}

@app.get("/api/telemetry")
async def get_telemetry():
    return {"members": list(SHARED_TELEMETRY.values()), "total": len(SHARED_TELEMETRY)}

@app.get("/api/telemetry/{member_id}")
async def get_member_telemetry(member_id: str):
    snap = SHARED_TELEMETRY.get(member_id)
    if not snap:
        return {"error": "not found"}
    return snap

@app.get("/api/wanted")
async def get_wanted():
    return {"wanted": WANTED}

@app.post("/api/wanted")
async def add_wanted(
    request: Request,
    name: str = Body(...),
    notes: str = Body(""),
    added_by: str = Body("unknown"),
    x_hub_key: Optional[str] = Header(None)
):
    check_rate(request)
    check_key(x_hub_key)
    entry = {"name": name, "notes": notes, "added_by": added_by, "timestamp": time.time()}
    WANTED.append(entry)
    save_json(WANTED_FILE, WANTED)
    return {"added": True, "total": len(WANTED)}

@app.get("/api/ops")
async def get_ops():
    return {"ops": OPS}

@app.post("/api/ops")
async def add_op(
    request: Request,
    title: str = Body(...),
    when: str = Body(""),
    location: str = Body(""),
    notes: str = Body(""),
    created_by: str = Body("unknown"),
    x_hub_key: Optional[str] = Header(None)
):
    check_rate(request)
    check_key(x_hub_key)
    entry = {"title": title, "when": when, "location": location, "notes": notes, "created_by": created_by, "timestamp": time.time()}
    OPS.append(entry)
    save_json(OPS_FILE, OPS)
    return {"added": True, "total": len(OPS)}

@app.get("/api/snares")
async def get_snares():
    return {"snares": SNARES}

@app.post("/api/snares")
async def add_snare(
    request: Request,
    name: str = Body(...),
    origins: list = Body(...),
    destination: dict = Body(...),
    added_by: str = Body("unknown"),
    x_hub_key: Optional[str] = Header(None)
):
    check_rate(request)
    check_key(x_hub_key)
    entry = {"name": name, "origins": origins, "destination": destination, "added_by": added_by, "timestamp": time.time()}
    SNARES.append(entry)
    save_json(SNARES_FILE, SNARES)
    return {"added": True, "total": len(SNARES)}

@app.get("/")
async def root():
    return {
        "app": "Mongrel Hub Central",
        "version": "0.5.0",
        "note": "Slim data hub. Inventory + telemetry + wanted + ops + snare lanes. Optional X-Hub-Key. Rate limited.",
        "endpoints": ["/health", "/api/inventory/org", "/api/inventory/search", "/api/telemetry", "/api/wanted", "/api/ops", "/api/snares"]
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8001, reload=False)
