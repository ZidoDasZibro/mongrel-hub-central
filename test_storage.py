"""Persistence and wipe tests for Mongrel Hub Central."""
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        os.environ["MONGREL_CENTRAL_DATA"] = str(self.dir)
        import storage
        self.storage = importlib.reload(storage)

    def tearDown(self):
        self.tmp.cleanup()

    def test_data_dir_prefers_central_env(self):
        self.assertEqual(self.storage.data_dir(), self.dir)

    def test_atomic_write_and_load(self):
        p = self.dir / "x.json"
        self.storage.atomic_write_json(p, {"a": [1, 2]})
        self.assertEqual(self.storage.load_json(p, None), {"a": [1, 2]})
        self.assertEqual([f.name for f in self.dir.iterdir() if f.name.endswith(".tmp")], [])

    def test_corrupt_file_is_moved_aside_and_default_used(self):
        p = self.dir / "broken.json"
        p.write_text("{not json")
        self.assertEqual(self.storage.load_json(p, []), [])
        self.assertFalse(p.exists())
        self.assertEqual(len(list(self.dir.glob("broken.json.corrupt-*"))), 1)

    def test_debounce_coalesces_writes(self):
        w = self.storage.DebouncedWriter(interval=0.3)
        p = self.dir / "t.json"
        for i in range(20):
            w.schedule(p, {"n": i})
        w.flush()
        self.assertEqual(self.storage.load_json(p, None), {"n": 19})
        self.assertLessEqual(w.writes, 2)


def _start(port, data_dir):
    env = os.environ.copy()
    env["MONGREL_CENTRAL_DATA"] = str(data_dir)
    env["MONGREL_CENTRAL_FLUSH_INTERVAL"] = "0.2"
    env.pop("MONGREL_HUB_KEY", None)
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    import httpx
    for _ in range(100):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.1)
    proc.kill()
    raise RuntimeError("server did not start")


def _stop(proc, graceful=True):
    if graceful:
        proc.terminate()  # uvicorn graceful shutdown -> flush pending writes
    else:
        proc.kill()
    proc.wait(timeout=15)


class RestartPersistenceTests(unittest.TestCase):
    port = 18021

    def test_records_survive_restart_and_corrupt_file_falls_back(self):
        import httpx
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            base = f"http://127.0.0.1:{self.port}"
            proc = _start(self.port, d)
            try:
                self.assertEqual(httpx.post(base + "/api/inventory/scan", json={
                    "location": "TEST", "items": [{"name": "persist-check"}], "owner_id": "t", "owner_name": "t"}).status_code, 200)
                self.assertEqual(httpx.post(base + "/api/wanted", json={"name": "persist-wanted"}).status_code, 200)
                self.assertEqual(httpx.post(base + "/api/snares", json={"name": "persist-snare", "origins": [], "destination": {}}).status_code, 200)
                self.assertEqual(httpx.post(base + "/api/ops", json={"title": "persist-op"}).status_code, 200)
                self.assertEqual(httpx.post(base + "/api/telemetry", json={
                    "member_id": "persist-member", "member_name": "persist", "data": {"location": {"x": 1}}}).status_code, 200)
                g = httpx.post(base + "/api/groups/create", json={"name": "persist-group", "leader": "persist"})
                self.assertEqual(g.status_code, 200, g.text)
            finally:
                _stop(proc)  # graceful stop flushes debounced telemetry

            for name in ["org_inventory.json", "wanted_items.json", "snare_lanes.json", "ops.json", "shared_telemetry.json", "groups.json"]:
                self.assertTrue((d / name).exists(), f"{name} not written to MONGREL_CENTRAL_DATA")

            proc = _start(self.port, d)
            try:
                h = httpx.get(base + "/health").json()
                self.assertEqual((h["inventory"], h["wanted"], h["snares"], h["ops"], h["telemetry"]), (1, 1, 1, 1, 1))
                self.assertIn("persist-check", httpx.get(base + "/api/inventory/org").text)
                self.assertEqual(httpx.get(base + "/api/groups/mine/persist").status_code, 200)
                self.assertIn("persist-group", httpx.get(base + "/api/groups/mine/persist").text)
            finally:
                _stop(proc)

            # Corrupt one file: server still starts, that category falls back to empty, others survive.
            (d / "wanted_items.json").write_text("{corrupt")
            proc = _start(self.port, d)
            try:
                h = httpx.get(base + "/health").json()
                self.assertEqual(h["status"], "ok")
                self.assertEqual(h["wanted"], 0)
                self.assertEqual(h["inventory"], 1)
            finally:
                _stop(proc)
            self.assertEqual(len(list(d.glob("wanted_items.json.corrupt-*"))), 1)


class WipeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "snare_lanes.json").write_text(json.dumps([{"name": "s1"}]))
        (self.dir / "org_inventory.json").write_text(json.dumps([{"location": "a"}]))
        self.env = os.environ.copy()
        self.env["MONGREL_CENTRAL_DATA"] = str(self.dir)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-m", "central_admin", *args], cwd=str(ROOT), env=self.env,
                              capture_output=True, text=True)

    def test_wipe_requires_confirm(self):
        r = self.run_cli("wipe", "--category", "snares")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads((self.dir / "snare_lanes.json").read_text()), [{"name": "s1"}])
        self.assertFalse((self.dir / "backups").exists())

    def test_wipe_one_category_backs_up_first(self):
        r = self.run_cli("wipe", "--category", "snares", "--confirm")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((self.dir / "snare_lanes.json").read_text()), [])
        self.assertEqual(json.loads((self.dir / "org_inventory.json").read_text()), [{"location": "a"}])
        backups = list((self.dir / "backups").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads((backups[0] / "snare_lanes.json").read_text()), [{"name": "s1"}])

    def test_wipe_all(self):
        r = self.run_cli("wipe", "--category", "all", "--confirm")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((self.dir / "org_inventory.json").read_text()), [])
        self.assertEqual(json.loads((self.dir / "snare_lanes.json").read_text()), [])
        self.assertEqual(self.run_cli("status").returncode, 0)


if __name__ == "__main__":
    unittest.main()

