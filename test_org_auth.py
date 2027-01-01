"""Unit tests for Mongrel Hub Central Discord OAuth (members-only)."""
import os
import time
import unittest
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
import httpx

os.environ["DISCORD_CLIENT_ID"] = "test-client-id"
os.environ["DISCORD_CLIENT_SECRET"] = "test-client-secret"
os.environ["DISCORD_GUILD_ID"] = "1246275219866517615"
os.environ["DISCORD_REDIRECT_URI"] = "https://mongrel-hub-central.fly.dev/api/org/callback"

import main as central_main
import org_auth


def _mock_client(member_status=200, member_roles=None, token_status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/oauth2/token"):
            if token_status != 200:
                return httpx.Response(token_status, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "secret-discord-token-never-leak"})
        if url.endswith("/users/@me"):
            return httpx.Response(200, json={
                "id": "999001",
                "username": "pilot_zibro",
                "global_name": "Zido",
                "avatar": "abc123",
            })
        if "/users/@me/guilds/1246275219866517615/member" in url:
            if member_status != 200:
                return httpx.Response(member_status, json={"message": "Unknown Guild"})
            return httpx.Response(200, json={"roles": member_roles or ["role_member", "role_officer"]})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    return lambda: httpx.AsyncClient(transport=transport)


class CentralOrgAuthTests(unittest.TestCase):
    def setUp(self):
        with org_auth._lock:
            org_auth._pending.clear()
            org_auth._state_to_login.clear()
            org_auth._auth_rate.clear()
        org_auth._http_client_factory = _mock_client()
        self.client = TestClient(central_main.app)

    def tearDown(self):
        org_auth._http_client_factory = None

    def test_member_login_flow_single_use_and_no_token_leak(self):
        r = self.client.post("/api/org/start", json={})
        self.assertEqual(r.status_code, 200)
        start = r.json()
        login_id = start["login_id"]
        poll_secret = start["poll_secret"]

        # Start browser redirect
        r_login = self.client.get(start["login_path"], follow_redirects=False)
        self.assertEqual(r_login.status_code, 302)
        loc = urlparse(r_login.headers["location"])
        qs = parse_qs(loc.query)
        self.assertEqual(qs["client_id"], ["test-client-id"])
        self.assertEqual(qs["scope"], ["identify guilds.members.read"])
        state = qs["state"][0]

        # Still pending before callback
        r_pending = self.client.post("/api/org/claim", json={"login_id": login_id, "poll_secret": poll_secret})
        self.assertEqual(r_pending.status_code, 200)
        self.assertEqual(r_pending.json(), {"status": "pending"})

        # Wrong secret rejected
        r_bad = self.client.post("/api/org/claim", json={"login_id": login_id, "poll_secret": "wrong"})
        self.assertEqual(r_bad.status_code, 403)

        # Discord callback succeeds for guild member
        r_cb = self.client.get(f"/api/org/callback?code=ok-code&state={state}", follow_redirects=False)
        self.assertEqual(r_cb.status_code, 200)
        self.assertIn("Logged in to Mongrel Hub", r_cb.text)
        self.assertNotIn("secret-discord-token-never-leak", r_cb.text)

        # Replay of callback state is rejected
        r_replay = self.client.get(f"/api/org/callback?code=ok-code&state={state}", follow_redirects=False)
        self.assertEqual(r_replay.status_code, 400)

        # Claim returns user profile with roles and NO access token
        r_claim = self.client.post("/api/org/claim", json={"login_id": login_id, "poll_secret": poll_secret})
        self.assertEqual(r_claim.status_code, 200)
        body = r_claim.json()
        self.assertEqual(body["status"], "ready")
        self.assertEqual(body["user"]["id"], "999001")
        self.assertEqual(body["user"]["username"], "pilot_zibro")
        self.assertEqual(body["user"]["global_name"], "Zido")
        self.assertEqual(body["user"]["avatar"], "abc123")
        self.assertEqual(body["user"]["roles"], ["role_member", "role_officer"])
        self.assertNotIn("access_token", str(body))
        self.assertNotIn("secret-discord-token-never-leak", str(body))

        # Second claim fails (single-use)
        r_claim2 = self.client.post("/api/org/claim", json={"login_id": login_id, "poll_secret": poll_secret})
        self.assertEqual(r_claim2.status_code, 404)

    def test_non_member_rejected_with_friendly_html_and_claim_status(self):
        org_auth._http_client_factory = _mock_client(member_status=404)
        start = self.client.post("/api/org/start", json={}).json()
        loc = urlparse(self.client.get(start["login_path"], follow_redirects=False).headers["location"])
        state = parse_qs(loc.query)["state"][0]

        r_cb = self.client.get(f"/api/org/callback?code=outsider&state={state}", follow_redirects=False)
        self.assertEqual(r_cb.status_code, 403)
        self.assertIn("only for members of our Discord server", r_cb.text)

        r_claim = self.client.post("/api/org/claim", json={
            "login_id": start["login_id"],
            "poll_secret": start["poll_secret"],
        })
        self.assertEqual(r_claim.status_code, 200)
        self.assertEqual(r_claim.json()["status"], "not_member")
        self.assertIn("only for members", r_claim.json()["error"])

    def test_ttl_expiry(self):
        start = self.client.post("/api/org/start", json={}).json()
        with org_auth._lock:
            org_auth._pending[start["login_id"]]["expires_at"] = time.time() - 1
        r = self.client.post("/api/org/claim", json={
            "login_id": start["login_id"],
            "poll_secret": start["poll_secret"],
        })
        self.assertEqual(r.status_code, 404)

    def test_return_url_validation_and_web_redirect(self):
        r_bad = self.client.post("/api/org/start", json={"return_url": "https://evil.example/steal"})
        self.assertEqual(r_bad.status_code, 400)

        ret = "http://127.0.0.1:8000/api/org/central-complete?state=abc123"
        start = self.client.post("/api/org/start", json={"return_url": ret}).json()
        loc = urlparse(self.client.get(start["login_path"], follow_redirects=False).headers["location"])
        state = parse_qs(loc.query)["state"][0]

        r_cb = self.client.get(f"/api/org/callback?code=web-ok&state={state}", follow_redirects=False)
        self.assertEqual(r_cb.status_code, 302)
        self.assertEqual(r_cb.headers["location"], ret)


if __name__ == "__main__":
    unittest.main()

