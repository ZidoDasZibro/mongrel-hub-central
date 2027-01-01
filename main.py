from fastapi import FastAPI, Body, Header, HTTPException, Request
from typing import Dict, Any, Optional
import json
import os
import secrets
import threading
from pathlib import Path
import time
from collections import defaultdict

VERSION = "0.8.0"
app = FastAPI(title="Mongrel Hub Central", version=VERSION)
import org_auth
app.include_router(org_auth.router)

import storage

# One data dir for all durable state: MONGREL_CENTRAL_DATA, else legacy MONGREL_DATA, else ./data.
# On Fly.io this is the mounted volume at /data.
DATA_DIR = storage.data_dir()
INVENTORY_FILE = DATA_DIR / "org_inventory.json"
TELEMETRY_FILE = DATA_DIR / "shared_telemetry.json"
HUB_KEY = os.getenv("MONGREL_HUB_KEY", "")
RATE_LIMIT = int(os.getenv("MONGREL_HUB_RATE", "30"))

rate_counts = defaultdict(list)

def load_json(path: Path, default):
    return storage.load_json(path, default)

def save_json(path: Path, data):
    storage.atomic_write_json(path, data)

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
    return {"status": "ok", "version": VERSION, "inventory": len(INVENTORY), "telemetry": len(SHARED_TELEMETRY), "wanted": len(WANTED), "ops": len(OPS), "snares": len(SNARES)}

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
    group: Optional[str] = Body(None),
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
    if group:
        snapshot["group"] = str(group).strip().upper()[:12]
    SHARED_TELEMETRY[member_id] = snapshot
    # Telemetry is high-frequency; coalesce writes (latest snapshot wins, flushed on shutdown).
    storage.telemetry_writer.schedule(TELEMETRY_FILE, SHARED_TELEMETRY)
    return {"ok": True, "members": len(SHARED_TELEMETRY)}

def _group_member_keys(group: str):
    """Casefolded member names of a group, or None if the group is unknown."""
    with _groups_lock:
        g = _load_groups().get(str(group or "").strip().upper())
    if g is None:
        return None
    return {str(m).casefold() for m in (g.get("members") or [])}


def _telemetry_members(group: Optional[str] = None):
    members = list(SHARED_TELEMETRY.values())
    if group is None or not str(group).strip():
        return members, None
    keys = _group_member_keys(group)
    if keys is None:
        return [], False
    code = str(group).strip().upper()
    kept = [m for m in members
            if str(m.get("group") or "").upper() == code
            or str(m.get("member_name") or "").casefold() in keys
            or str(m.get("member_id") or "").casefold() in keys]
    return kept, True


@app.get("/api/telemetry")
async def get_telemetry(group: Optional[str] = None):
    members, known = _telemetry_members(group)
    result = {"members": members, "total": len(members)}
    if known is not None:
        result.update({"group": group.strip().upper(), "group_known": known})
    return result


@app.get("/api/live-map/live")
async def live_map(group: Optional[str] = None):
    """Live member positions (same data as /api/telemetry), optionally limited to one OP group."""
    members, known = _telemetry_members(group)
    out = []
    for m in members:
        data = m.get("data") or {}
        loc = data.get("location") or {}
        ship = data.get("ship") or {}
        out.append({
            "id": m.get("member_id"), "name": m.get("member_name"),
            "x": loc.get("x"), "y": loc.get("y"), "z": loc.get("z"),
            "system": loc.get("system"), "body": loc.get("body"),
            "ship": ship.get("name"), "speed": ship.get("speed"),
            "timestamp": m.get("timestamp"), "group": m.get("group"), "source": "hub",
        })
    result = {"members": out, "total_members": len(out), "source": "hub"}
    if known is not None:
        result.update({"group": group.strip().upper(), "group_known": known})
    return result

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
        "version": VERSION,
        "note": "Slim data hub. Inventory + telemetry + wanted + ops + snare lanes. Optional X-Hub-Key. Rate limited.",
        "endpoints": ["/health", "/api/inventory/org", "/api/inventory/search", "/api/telemetry", "/api/wanted", "/api/ops", "/api/snares", "/api/groups", "/api/beacons"]
    }


# ---------------------------------------------------------------------------
# OP groups and group beacons (shared by every client in a group)
# ---------------------------------------------------------------------------
GROUPS_FILE = DATA_DIR / "groups.json"
BEACONS_FILE = DATA_DIR / "beacons.json"
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no ambiguous 0/O, 1/I/L
BEACON_KINDS = {"medic", "fuel", "backup", "danger", "custom"}
_groups_lock = threading.RLock()
_beacons_lock = threading.RLock()




def _load_groups() -> Dict[str, dict]:
    data = load_json(GROUPS_FILE, {})
    groups = data.get("groups", data) if isinstance(data, dict) else {}
    return {str(k).upper(): v for k, v in groups.items() if isinstance(v, dict)} if isinstance(groups, dict) else {}


def _save_groups(groups):
    save_json(GROUPS_FILE, {"groups": groups})


def _req_name(value, field):
    name = str(value or "").strip()
    if not name:
        raise HTTPException(400, f"{field} is required")
    return name[:80]


def _new_code(existing):
    for _ in range(1000):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(5))
        if code not in existing:
            return code
    raise HTTPException(503, "Could not allocate a unique group code")


@app.post("/api/groups/create")
async def groups_create(request: Request, payload: Dict[str, Any] = Body(...), x_hub_key: Optional[str] = Header(None)):
    check_rate(request)
    check_key(x_hub_key)
    name = _req_name(payload.get("name"), "name")
    leader = _req_name(payload.get("leader"), "leader")
    with _groups_lock:
        groups = _load_groups()
        code = _new_code(groups)
        group = {"code": code, "name": name, "leader": leader, "members": [leader],
                 "private": True, "created_at": time.time()}
        groups[code] = group
        _save_groups(groups)
    return {"created": True, "code": code, "group": group, "source": "central"}


@app.post("/api/groups/join")
async def groups_join(request: Request, payload: Dict[str, Any] = Body(...), x_hub_key: Optional[str] = Header(None)):
    check_rate(request)
    check_key(x_hub_key)
    code = str(payload.get("code") or "").strip().upper()
    member = _req_name(payload.get("member"), "member")
    with _groups_lock:
        groups = _load_groups()
        group = groups.get(code)
        if group is None:
            raise HTTPException(404, "Group not found")
        members = list(group.get("members") or [])
        if member.casefold() not in {str(m).casefold() for m in members}:
            members.append(member)
        group["members"] = members
        _save_groups(groups)
    return {"joined": True, "code": code, "group": group, "source": "central"}


@app.post("/api/groups/leave")
async def groups_leave(request: Request, payload: Dict[str, Any] = Body(...), x_hub_key: Optional[str] = Header(None)):
    check_rate(request)
    check_key(x_hub_key)
    code = str(payload.get("code") or "").strip().upper()
    member = _req_name(payload.get("member"), "member")
    with _groups_lock:
        groups = _load_groups()
        group = groups.get(code)
        if group is None:
            raise HTTPException(404, "Group not found")
        before = list(group.get("members") or [])
        group["members"] = [m for m in before if str(m).casefold() != member.casefold()]
        _save_groups(groups)
    return {"left": len(group["members"]) != len(before), "code": code, "group": group, "source": "central"}


@app.get("/api/groups/mine/{member}")
async def groups_mine(member: str):
    key = member.strip().casefold()
    with _groups_lock:
        groups = _load_groups()
    mine = [g for g in groups.values() if key in {str(m).casefold() for m in (g.get("members") or [])}]
    mine.sort(key=lambda g: g.get("created_at") or 0, reverse=True)
    return {"member": member, "groups": mine, "count": len(mine), "source": "central"}


@app.get("/api/groups/{code}")
async def groups_get(code: str):
    with _groups_lock:
        group = _load_groups().get(code.strip().upper())
    if group is None:
        raise HTTPException(404, "Group not found")
    return {**group, "source": "central"}


def _load_beacons() -> list:
    data = load_json(BEACONS_FILE, [])
    if isinstance(data, dict):
        data = data.get("beacons", [])
    now = time.time()
    return [b for b in data if isinstance(b, dict)
            and (not isinstance(b.get("expires_at"), (int, float)) or b["expires_at"] > now)] if isinstance(data, list) else []


def _num(value, field, default=0.0):
    if value is None:
        return default
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise HTTPException(400, f"{field} must be a number")
    if v != v or v in (float("inf"), float("-inf")):
        raise HTTPException(400, f"{field} must be finite")
    return v


@app.get("/api/beacons/list")
async def beacons_list(system: str = "", group: Optional[str] = None):
    with _beacons_lock:
        live = _load_beacons()
        save_json(BEACONS_FILE, {"beacons": live})
    if system:
        live = [b for b in live if str(b.get("system") or "").casefold() == system.strip().casefold()]
    result = {}
    if group is not None and group.strip():
        keys = _group_member_keys(group)
        code = group.strip().upper()
        if keys is None:
            live = []
        else:
            live = [b for b in live if str(b.get("group") or "").upper() == code
                    or str(b.get("creator") or "").casefold() in keys]
        result.update({"group": code, "group_known": keys is not None})
    live.sort(key=lambda b: b.get("created_at") or 0, reverse=True)
    return {"beacons": live, "count": len(live), "kinds": sorted(BEACON_KINDS), "source": "central", **result}


@app.post("/api/beacons/create")
async def beacons_create(request: Request, payload: Dict[str, Any] = Body(...), x_hub_key: Optional[str] = Header(None)):
    check_rate(request)
    check_key(x_hub_key)
    kind = str(payload.get("kind") or "custom").strip().lower()
    if kind not in BEACON_KINDS:
        raise HTTPException(400, "kind must be one of: " + ", ".join(sorted(BEACON_KINDS)))
    ttl = _num(payload.get("ttl_s"), "ttl_s", 900.0)
    if ttl <= 0 or ttl > 7 * 24 * 3600:
        raise HTTPException(400, "ttl_s must be between 1 and 604800")
    now = time.time()
    beacon = {
        "beacon_id": str(payload.get("beacon_id") or "").strip()[:32] or secrets.token_hex(6),
        "kind": kind,
        "x": _num(payload.get("x"), "x"), "y": _num(payload.get("y"), "y"), "z": _num(payload.get("z"), "z"),
        "label": str(payload.get("label") or "").strip()[:120],
        "system": str(payload.get("system") or "").strip()[:60],
        "creator": (str(payload.get("creator") or payload.get("member") or "").strip()[:80]) or None,
        "group": (str(payload.get("group") or "").strip().upper()[:12]) or None,
        "ttl_s": ttl, "created_at": now, "expires_at": now + ttl,
    }
    with _beacons_lock:
        beacons = [b for b in _load_beacons() if b.get("beacon_id") != beacon["beacon_id"]]
        beacons.append(beacon)
        save_json(BEACONS_FILE, {"beacons": beacons})
    return {"created": True, "beacon": beacon, "source": "central"}


@app.delete("/api/beacons/{beacon_id}")
async def beacons_delete(beacon_id: str, request: Request, x_hub_key: Optional[str] = Header(None)):
    check_rate(request)
    check_key(x_hub_key)
    with _beacons_lock:
        beacons = _load_beacons()
        kept = [b for b in beacons if b.get("beacon_id") != beacon_id]
        if len(kept) == len(beacons):
            raise HTTPException(404, "Beacon not found")
        save_json(BEACONS_FILE, {"beacons": kept})
    return {"deleted": True, "beacon_id": beacon_id, "source": "central"}

@app.on_event("shutdown")
def _flush_pending_writes():
    storage.telemetry_writer.flush()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8001, reload=False)
