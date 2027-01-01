"""Admin CLI for Mongrel Hub Central data on the Fly volume.

Run on the machine, e.g.:
  fly ssh console -a mongrel-hub-central -C "python -m central_admin status"
  fly ssh console -a mongrel-hub-central -C "python -m central_admin wipe --category snares --confirm"
  fly ssh console -a mongrel-hub-central -C "python -m central_admin wipe --category all --confirm"

Every wipe first copies the current data files into <data dir>/backups/<UTC timestamp>/,
then replaces the chosen files with empty defaults. The running server keeps its
in-memory copy, so restart the machine afterwards:
  fly machine restart <machine id> -a mongrel-hub-central
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

import storage

EMPTY = {
    "inventory": [],
    "telemetry": {},
    "wanted": [],
    "ops": [],
    "snares": [],
    "groups": {"groups": {}},
    "beacons": {"beacons": []},
}


def _backup(root: Path, categories: list[str]) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    dest = root / "backups" / stamp
    n = 1
    while dest.exists():
        dest = root / "backups" / f"{stamp}-{n}"
        n += 1
    dest.mkdir(parents=True)
    for cat in categories:
        src = root / storage.CATEGORIES[cat]
        if src.exists():
            shutil.copy2(src, dest / src.name)
    (dest / "manifest.json").write_text(json.dumps({"categories": categories, "created_utc": stamp}, indent=2))
    return dest


def cmd_status(_args) -> int:
    root = storage.data_dir()
    print(f"data dir: {root}")
    for cat, name in storage.CATEGORIES.items():
        p = root / name
        if not p.exists():
            print(f"  {cat:10s} {name:24s} (missing)")
            continue
        data = storage.load_json(p, None)
        if isinstance(data, dict):
            inner = data.get("groups", data.get("beacons", data))
            count = len(inner) if isinstance(inner, (list, dict)) else "?"
        else:
            count = len(data) if isinstance(data, list) else "?"
        print(f"  {cat:10s} {name:24s} {p.stat().st_size:8d} bytes, {count} entries")
    backups = root / "backups"
    if backups.is_dir():
        print("backups:", ", ".join(sorted(b.name for b in backups.iterdir())) or "(none)")
    return 0


def cmd_wipe(args) -> int:
    cats = list(storage.CATEGORIES) if args.category == "all" else [args.category]
    if not args.confirm:
        print("Refusing to wipe without --confirm. Nothing was changed.")
        print("Categories that would be wiped:", ", ".join(cats))
        return 2
    root = storage.data_dir()
    backup = _backup(root, cats)
    for cat in cats:
        storage.atomic_write_json(root / storage.CATEGORIES[cat], EMPTY[cat])
    print(f"Backed up to {backup}")
    print("Wiped:", ", ".join(cats))
    print("Restart the machine so the running server reloads the cleared files:")
    print("  fly machine restart <machine id> -a mongrel-hub-central")
    return 0


def cmd_backups(_args) -> int:
    root = storage.data_dir() / "backups"
    if not root.is_dir():
        print("No backups.")
        return 0
    for b in sorted(root.iterdir()):
        print(b.name, "->", ", ".join(sorted(f.name for f in b.iterdir())))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m central_admin", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="show data dir and stored categories")
    sub.add_parser("backups", help="list wipe backups")
    w = sub.add_parser("wipe", help="back up, then clear chosen data categories")
    w.add_argument("--category", choices=["all", *storage.CATEGORIES], default="all")
    w.add_argument("--confirm", action="store_true", help="required; without it nothing is changed")
    args = parser.parse_args(argv)
    return {"status": cmd_status, "wipe": cmd_wipe, "backups": cmd_backups}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())

