from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_geo_discovery_standards():
    r_robots = client.get("/robots.txt")
    assert r_robots.status_code == 200
    assert "Sitemap:" in r_robots.text
    assert "LLMs-Txt:" in r_robots.text

    r_sitemap = client.get("/sitemap.xml")
    assert r_sitemap.status_code == 200
    assert "application/xml" in r_sitemap.headers["content-type"]
    assert "/.well-known/x402.json" in r_sitemap.text
    assert "/mcp/tools" in r_sitemap.text
    assert "2026-12-22" in r_sitemap.text

    r_x402 = client.get("/.well-known/x402.json")
    assert r_x402.status_code == 200
    data = r_x402.json()
    assert data["x402Version"] == 2
    assert data["service"] == "geo-oracle-x402"
    assert data["base_url"] == "https://geo-oracle-x402-212942243360.asia-northeast3.run.app"
    assert len(data["paid_endpoints"]) >= 5

    r_card = client.get("/.well-known/agent-card.json")
    assert r_card.status_code == 200
    assert r_card.json()["endpoints"]["x402_manifest"] == "/.well-known/x402.json"

    r_fav = client.get("/favicon.ico")
    assert r_fav.status_code == 204

    # Bazaar endpoint must validate coordinates cleanly (422, never 500),
    # enforce fail-closed 402 without payment header, and succeed when header is present
    r_bad = client.post("/api/v1/bazaar/assess-infra", json={"asset_id": "BAD", "latitude": 999.0, "longitude": 0.0})
    assert r_bad.status_code == 422

    r_unpaid = client.post("/api/v1/bazaar/assess-infra", json={"asset_id": "DC-SINGAPORE-SG", "use_live_feed": False})
    assert r_unpaid.status_code == 402

    r_ok = client.post(
        "/api/v1/bazaar/assess-infra",
        json={"asset_id": "DC-SINGAPORE-SG", "use_live_feed": False},
        headers={"payment-signature": "test-unit-payment-signature"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["asset"]["asset_id"] == "DC-SINGAPORE-SG"

    r_payto = client.get("/.well-known/x402-payto.json")
    assert r_payto.status_code == 200
    assert r_payto.json()["version"] == "x402payto1"

    r_receipt = client.get("/.well-known/x402-receipt.json")
    assert r_receipt.status_code == 200
    assert r_receipt.json()["protocol"] == "x402-delivery-receipt"

    # /health must expose settlement_capabilities (nonce_store_mode, facilitator_mode, bazaar_v2_active)
    r_health = client.get("/health")
    assert r_health.status_code == 200
    caps = r_health.json()["settlement_capabilities"]
    assert caps["nonce_store_mode"] in ("in_memory", "redis")
    assert caps["facilitator_mode"] in ("local_cryptographic", "cdp", "custom_url")
    assert isinstance(caps["bazaar_v2_active"], bool)


def test_facilitator_hook_dynamic_toggle(monkeypatch):
    from unittest.mock import MagicMock
    from app.core.x402_verifier import X402Verifier

    monkeypatch.setenv("X402_ENABLE_FACILITATOR", "true")
    monkeypatch.setenv("X402_FACILITATOR_URL", "https://facilitator.example/verify")

    ok_resp = MagicMock(status_code=200)
    ok_resp.json.return_value = {"verified": True}
    monkeypatch.setattr("httpx.post", lambda *args, **kwargs: ok_resp)
    ok, msg = X402Verifier._verify_facilitator_settlement({"nonce": "x402_1"}, "base")
    assert ok is True
    assert "verified" in msg.lower()

    fail_resp = MagicMock(status_code=402)
    monkeypatch.setattr("httpx.post", lambda *args, **kwargs: fail_resp)
    ok2, msg2 = X402Verifier._verify_facilitator_settlement({"nonce": "x402_1"}, "base")
    assert ok2 is False
    assert "402" in msg2
