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

    # Bazaar endpoint must validate coordinates cleanly (422, never 500) and accept valid payloads
    r_bad = client.post("/api/v1/bazaar/assess-infra", json={"asset_id": "BAD", "latitude": 999.0, "longitude": 0.0})
    assert r_bad.status_code == 422

    r_ok = client.post("/api/v1/bazaar/assess-infra", json={"asset_id": "DC-SINGAPORE-SG", "use_live_feed": False})
    assert r_ok.status_code == 200
    assert r_ok.json()["asset"]["asset_id"] == "DC-SINGAPORE-SG"
