"""
A.GRID Earth Physical Infrastructure Risk Hub (geo-oracle-x402 v3.0.0) - FastAPI Unified Hub.
Aggregates WGS84 Terrain, Micro-Weather, 5G/Starlink RF Connectivity, and live Cloud Run
Seismic & Climate Sub-Oracles for Global Physical Infrastructure (Data Centers, Ports, Mines,
Power Grids, Subsea Cables, Farms, Logistics Hubs).
"""

import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import Field

from app.core.observability import SlidingWindowRateLimiter, log_event

from app.core.x402_verifier import (
    ORACLE_RECIPIENT_WALLET,
    SOLANA_ORACLE_VAULT,
    SOLANA_USDC_MINT,
    X402Verifier,
)
from app.sync.data_registry import LiveDataRegistry
from app.sync.scheduler import DataSyncScheduler

from app.bazaar_x402 import mount_bazaar_x402_middleware
from app.oracles.infrastructure.router import (
    CLIMATE_ORACLE_URL,
    SEISMIC_ORACLE_URL,
    InfrastructureAssessRequest,
    _run_infrastructure_assessment,
    router as infrastructure_router,
)
from app.oracles.rf_coverage.router import router as rf_router
from app.oracles.terrain.router import router as terrain_router
from app.oracles.weather.router import router as weather_router
from app.brain.geo_brain_engine import brain_engine
from app.brain.router import router as brain_router
from app.mcp_router import router as mcp_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifecycle manager: restores elizaOS Brain checkpoint, launches background sync, and cleans up on shutdown."""
    await brain_engine.initialize()
    DataSyncScheduler.start()
    yield
    DataSyncScheduler.stop()


app = FastAPI(
    title="A.GRID Earth Physical Infrastructure Risk Hub (geo-oracle-x402)",
    description=(
        "Global Earth Physical Infrastructure Risk Database & Oracle Hub (x402 Multi-Chain & Solana). "
        "Synthesizes WGS84 terrain, micro-weather, 5G/Starlink connectivity redundancy, and live "
        "seismic & climate sub-oracles for AI Data Centers, Ports, Mines, Power Grids, Subsea Cables, "
        "Farms, and Logistics Hubs."
    ),
    version="3.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

_cors_origins_env = os.getenv("CORS_ALLOW_ORIGINS", "*").strip()
_cors_origins = [o.strip() for o in _cors_origins_env.split(",") if o.strip()] or ["*"]
_cors_allow_credentials = _cors_origins != ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "X-402-Payment-Required",
        "X-402-Settlement-Status",
        "X-402-Payer",
        "X-402-Proof-Hash",
        "X-402-Rejection-Reason",
        "X-RateLimit-Remaining",
        "Retry-After",
        "PAYMENT-REQUIRED",
        "PAYMENT-RESPONSE",
    ],
)

_BAZAAR_V2_ACTIVE = mount_bazaar_x402_middleware(app)

from app.idempotency_middleware import install_idempotency_middleware
install_idempotency_middleware(app)

preview_rate_limiter = SlidingWindowRateLimiter(
    max_requests=int(os.getenv("PREVIEW_RATE_LIMIT_PER_MIN", "30")),
    window_seconds=60,
)


_X402_PAID_POST_ROUTES = {
    "/v1/infrastructure/assess": ("0.015", "Earth Physical Infrastructure Risk Hub"),
    "/v1/terrain/analyze": ("0.005", "Geo-Terrain & Surface Physics Oracle"),
    "/v1/weather/analyze": ("0.005", "Micro-Weather & Turbulence Oracle"),
    "/v1/rf/coverage": ("0.005", "RF Line-of-Sight & SatCom Mesh Oracle"),
}


@app.middleware("http")
async def observability_and_rate_limit_middleware(request: Request, call_next):
    """Applies x402 402-before-422 enforcement, per-IP rate limiting on /preview, and structured JSON logs."""
    t0 = time.perf_counter()
    forwarded_for = request.headers.get("x-forwarded-for", "")
    client_ip = (
        forwarded_for.split(",")[0].strip()
        if forwarded_for
        else (request.client.host if request.client else "unknown")
    )

    if request.method == "POST" and request.url.path in _X402_PAID_POST_ROUTES:
        auth_header = request.headers.get("x-402-signature") or request.headers.get("authorization")
        if not auth_header:
            price_usdc, oracle_name = _X402_PAID_POST_ROUTES[request.url.path]
            preferred_net = (
                request.headers.get("x-402-preferred-network")
                or request.headers.get("x-402-network")
            )
            challenge = X402Verifier.generate_challenge(
                price_usdc=price_usdc,
                oracle_name=oracle_name,
                preferred_network=preferred_net,
            )
            return JSONResponse(
                status_code=402,
                content=challenge.model_dump(),
                headers={"X-402-Payment-Required": challenge.model_dump_json()},
            )

    remaining = -1
    if request.method == "POST" and request.url.path == "/v1/infrastructure/preview":
        allowed, remaining, retry_after = preview_rate_limiter.check(client_ip)
        if not allowed:
            log_event(
                "rate_limit_exceeded",
                severity="WARNING",
                path=request.url.path,
                client_ip=client_ip,
                retry_after_sec=retry_after,
            )
            return JSONResponse(
                status_code=429,
                content={
                    "error": "rate_limit_exceeded",
                    "message": "Free preview rate limit exceeded. Upgrade to x402 /v1/infrastructure/assess or retry later.",
                    "retry_after_seconds": retry_after,
                },
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Remaining": "0",
                },
            )

    response = await call_next(request)
    if remaining >= 0:
        response.headers["X-RateLimit-Remaining"] = str(remaining)

    if request.url.path.startswith("/v1/"):
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        log_event(
            "http_api_request",
            severity="INFO" if response.status_code < 500 else "ERROR",
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            latency_ms=latency_ms,
            client_ip=client_ip,
            x402_status=response.headers.get("X-402-Settlement-Status"),
        )
    return response

# Register Earth Physical Infrastructure & elizaOS Brain Routers
app.include_router(infrastructure_router)
app.include_router(terrain_router)
app.include_router(weather_router)
app.include_router(rf_router)
app.include_router(brain_router)
app.include_router(mcp_router)


@app.get("/", tags=["Earth Infrastructure Hub"])
async def root_info():
    """Returns Earth Physical Infrastructure Risk Hub metadata and active oracle catalog."""
    return JSONResponse(
        content={
            "service": "geo-oracle-x402",
            "name": "A.GRID Earth Physical Infrastructure Risk Hub",
            "version": "3.0.0",
            "x402Version": 2,
            "payTo": ORACLE_RECIPIENT_WALLET,
            "solanaPayTo": SOLANA_ORACLE_VAULT,
            "price_usdc": "0.005",
            "amount": "5000",
            "currency": "USDC",
            "networks": ["eip155:8453", "eip155:137", "eip155:42161", "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"],
            "payToProof": "/.well-known/x402-payto.json",
            "x402Manifest": "/.well-known/x402.json",
            "agentCard": "/.well-known/agent-card.json",
            "live_sync_daemon": "ACTIVE",
        "connected_sub_oracles": {
            "seismic": SEISMIC_ORACLE_URL,
            "climate": CLIMATE_ORACLE_URL,
        },
        "monetization": {
            "protocol": "x402 Multi-Chain & Solana Protocol",
            "settlement_networks": ["solana", "polygon", "base", "arbitrum", "ethereum"],
            "solana_settlement": {
                "network": "solana",
                "cluster": "mainnet-beta",
                "token": f"SPL USDC ({SOLANA_USDC_MINT})",
                "recipient_vault": SOLANA_ORACLE_VAULT,
                "signature_type": "Ed25519",
                "interactive_portal": "/solana-pay",
            },
            "evm_settlement": {
                "networks": ["Polygon (137)", "Base (8453)", "Arbitrum (42161)"],
                "token": "USDC",
                "recipient_wallet": ORACLE_RECIPIENT_WALLET,
                "signature_type": "EIP-712",
            },
        },
        "oracles_catalog": [
            {
                "id": "earth-infrastructure-hub",
                "name": "Earth Physical Infrastructure Risk Hub (Unified)",
                "endpoint": "POST /v1/infrastructure/assess",
                "free_preview": "POST /v1/infrastructure/preview",
                "price_usdc": "0.015",
                "description": "Unified physical risk assessment for DATA_CENTER, PORT, MINE, POWER_GRID, SUBSEA_CABLE, FARM, and LOGISTICS_HUB combining Terrain + Weather + 5G/Starlink + live Seismic & Climate sub-oracles.",
            },
            {
                "id": "terrain-oracle",
                "name": "WGS84 Geo-Terrain & Elevation Oracle",
                "endpoint": "POST /v1/terrain/analyze",
                "price_usdc": "0.005",
                "description": "WGS84 elevation, slope vectors, and surface stability scoring for physical sites.",
            },
            {
                "id": "weather-oracle",
                "name": "Site Micro-Weather & Atmospheric Oracle",
                "endpoint": "POST /v1/weather/analyze",
                "price_usdc": "0.005",
                "description": "Site-level wind fields, ambient temperature, humidity, and icing risk.",
            },
            {
                "id": "rf-coverage-oracle",
                "name": "5G/LTE & Starlink SatCom Redundancy Oracle",
                "endpoint": "POST /v1/rf/coverage",
                "price_usdc": "0.005",
                "description": "Terrestrial 5G/LTE RSRP, Starlink LEO visibility, and GNSS PDOP failover readiness.",
            },
        ],
        "standards": {
            "llms_txt": "/llms.txt",
            "robots_txt": "/robots.txt",
            "sitemap_xml": "/sitemap.xml",
            "agent_card": "/.well-known/agent-card.json",
            "x402_manifest": "/.well-known/x402.json",
            "x402_payto_proof": "/.well-known/x402-payto.json",
            "google_ap2_manifest": "/.well-known/ap2.json",
            "openapi_docs": "/docs",
            "live_sync_telemetry": "/v1/system/sync-status",
        },
        },
        headers={"Vary": "Accept"},
    )


@app.get("/llms.txt", response_class=PlainTextResponse, tags=["Agent Standards"])
async def serve_llms_txt():
    """Standard llms.txt descriptor for AI agents and infrastructure risk analysts."""
    return (
        "# A.GRID Earth Physical Infrastructure Risk Hub (geo-oracle-x402 v3.0.0)\n\n"
        "> Unified physical risk database and real-time hazard oracle for Earth's critical infrastructure: "
        "AI Data Centers, Ports, Mines, Power Grids, Subsea Cables, Farms, and Logistics Hubs.\n\n"
        "## Core Endpoints\n"
        "- `GET /v1/infrastructure/catalog` (Free): Supported asset classes & live sub-oracle endpoints.\n"
        "- `POST /v1/infrastructure/preview` (Free): Run a live multi-layer physical risk preview for any WGS84 coordinate.\n"
        "- `POST /api/v1/bazaar/assess-infra` (x402 v2 Bazaar, 0.005 USDC): CDP Facilitator multi-chain assessment (Base/Polygon/Arbitrum/Solana).\n"
        "- `POST /mcp` (Streamable HTTP MCP): Model Context Protocol JSON-RPC 2.0 endpoint (`GET /mcp/tools` for tool catalog).\n"
        "- `POST /v1/infrastructure/assess` (x402, 0.015 USDC): Verified assessment with deterministic proof hash.\n"
        "- `POST /v1/terrain/analyze` (x402, 0.005 USDC): WGS84 terrain elevation & slope.\n"
        "- `POST /v1/weather/analyze` (x402, 0.005 USDC): Site micro-weather & atmospheric conditions.\n"
        "- `POST /v1/rf/coverage` (x402, 0.005 USDC): 5G/LTE & Starlink LEO connectivity redundancy.\n\n"
        "## A.GRID Ecosystem Sibling Oracles\n"
        "- Security Gate x402 (Prompt Injection & Escrow Firewall): https://agent-security-gate-x402-212942243360.asia-northeast3.run.app/llms.txt\n"
        "- EUDR Deforestation & TRACES-NT Compliance: https://eudr-compliance-agent-212942243360.asia-northeast3.run.app/llms.txt\n"
        "- Critical Minerals & Battery Passport Oracle: https://minerals-oracle-x402-212942243360.asia-northeast3.run.app/llms.txt\n"
        "- CleanWeb Agent (RAG Scraping & Search): https://x402-cleanweb-agent-212942243360.asia-northeast3.run.app/llms.txt\n"
    )


@app.get("/solana-pay", response_class=HTMLResponse, tags=["Solana Web3 Portal"])
async def solana_pay_portal():
    """Interactive Web3 Solana Pay & Phantom Wallet Micropayment Dashboard."""
    template_path = Path(__file__).resolve().parent / "templates" / "solana_pay.html"
    if template_path.exists():
        with open(template_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read(), status_code=200)
    return HTMLResponse(content="<h2>Solana Pay Template not found</h2>", status_code=404)


@app.get("/health", tags=["System & Ingestion"])
async def health_check():
    """Service liveness, readiness, and background sync probe."""
    return {
        "status": "healthy",
        "service": "geo-oracle-x402",
        "version": "3.0.0",
        "active_oracles": 4,
        "ecosystem": "A.GRID Earth Physical Infrastructure Risk Hub",
        "live_sync_daemon": "RUNNING",
        "connected_sub_oracles": {
            "seismic": SEISMIC_ORACLE_URL,
            "climate": CLIMATE_ORACLE_URL,
        },
        "settlement_networks": ["solana", "polygon", "base", "arbitrum", "ethereum"],
        "solana_treasury_vault": SOLANA_ORACLE_VAULT,
        "evm_recipient_wallet": ORACLE_RECIPIENT_WALLET,
        "x402_verifier": "Active (Ed25519 & EIP-712)",
        "settlement_capabilities": {
            **X402Verifier.get_settlement_capabilities(),
            "bazaar_v2_active": _BAZAAR_V2_ACTIVE,
        },
    }


@app.get("/v1/system/sync-status", tags=["System & Ingestion"])
async def get_sync_status():
    """Returns real-time diagnostics, timestamps, and active feeds of the Background Ingestion Daemon."""
    return LiveDataRegistry.get_sync_status()


@app.post("/v1/system/trigger-sync", tags=["System & Ingestion"])
async def trigger_force_sync():
    """Forces an immediate on-demand synchronization cycle across all data feeds."""
    await DataSyncScheduler.run_full_sync_cycle()
    return {
        "message": "Full synchronization cycle executed successfully.",
        "status": LiveDataRegistry.get_sync_status(),
    }


@app.get("/.well-known/agent.json", tags=["Agent Standards"])
@app.get("/.well-known/agent-card.json", tags=["Agent Standards"])
@app.get("/.well-known/agents.json", tags=["Agent Standards"])
async def get_agent_card():
    """A2A standard agent-card.json manifest for Earth Physical Infrastructure Risk Hub."""
    return {
        "schema_version": "v1",
        "name": "geo-oracle-x402",
        "display_name": "A.GRID Earth Physical Infrastructure Risk Hub",
        "version": "3.0.0",
        "url": "https://geo-oracle-x402-212942243360.asia-northeast3.run.app",
        "description": (
            "Evaluates real-time physical infrastructure risks for AI Data Centers, Ports, Mines, "
            "Power Grids, Subsea Cables, Farms, and Logistics Hubs by combining WGS84 terrain, "
            "micro-weather, 5G/Starlink connectivity redundancy, and live seismic & climate sub-oracles."
        ),
        "provider": {
            "organization": "A.GRID Protocol",
            "url": "https://geo-oracle-x402-212942243360.asia-northeast3.run.app",
        },
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": True,
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "authentication": {
            "schemes": ["x402"],
            "credentials": "Permissionless HTTP 402 (x402) USDC micropayments ($0.005-$0.015/call) across Base, Polygon, Arbitrum, and Solana.",
        },
        "skills": [
            {
                "id": "assess_physical_infrastructure",
                "name": "10-Feed Physical & Digital Infrastructure Risk Assessment",
                "description": "Combines USGS seismic, NASA EONET, Copernicus DEM, Open-Meteo/Wet-Bulb, ECMWF GloFAS flood, PeeringDB DC/IXP, subsea cables, and Starlink orbital redundancy into a single CLEAR/CAUTION/REROUTE/HOLD_COMPLIANCE decision.",
                "tags": ["geospatial", "infrastructure", "seismic", "flood", "x402"],
                "examples": ["Assess physical infrastructure risk for a data center at (37.5665, 126.9780)"],
            },
            {
                "id": "preview_infrastructure_risk",
                "name": "Free Infrastructure Risk Preview",
                "description": "Returns a free coarse-grained risk grade preview before committing to a paid x402 verified assessment.",
                "tags": ["preview", "free", "geospatial"],
                "examples": ["Preview physical risk grade for Port of Rotterdam"],
            },
            {
                "id": "federated_climate_and_seismic_oracles",
                "name": "Federated Climate & Seismic Sub-Oracle Routing",
                "description": "Correlates real-time USGS seismic disruption and ECMWF/NASA POWER climate consensus for multi-waypoint supply chains.",
                "tags": ["climate", "earthquake", "supply-chain"],
                "examples": ["Check seismic and climate disruption risk along a Pacific maritime route"],
            },
        ],
        "endpoints": {
            "free_catalog": "/v1/infrastructure/catalog",
            "free_assets": "/v1/infrastructure/assets",
            "free_preview": "/v1/infrastructure/preview",
            "paid_assess": "/v1/infrastructure/assess",
            "brain_status": "/v1/brain/status",
            "brain_character": "/v1/brain/character",
            "brain_federation": "/v1/brain/federation",
            "llms_txt": "/llms.txt",
            "x402_manifest": "/.well-known/x402.json",
            "sitemap_xml": "/sitemap.xml",
            "openapi": "/openapi.json",
        },
        "federation_peers": {
            "security_gate": "https://agent-security-gate-x402-212942243360.asia-northeast3.run.app",
            "cleanweb": "https://x402-cleanweb-agent-212942243360.asia-northeast3.run.app",
            "eudr": "https://eudr-compliance-agent-212942243360.asia-northeast3.run.app",
            "minerals": "https://minerals-oracle-x402-212942243360.asia-northeast3.run.app",
        },
        "settlement": {
            "protocol": "x402",
            "evm_recipient": ORACLE_RECIPIENT_WALLET,
            "solana_vault": SOLANA_ORACLE_VAULT,
        },
    }


@app.get("/.well-known/ap2", tags=["Agent Standards"])
@app.get("/.well-known/ap2.json", tags=["Agent Standards"])
async def get_google_ap2_manifest():
    """Google AP2 (Agent Protocol 2) machine-readable manifest."""
    return {
        "$schema": "https://agentprotocol.ai/schemas/ap2-manifest.json",
        "name": "geo-oracle-x402",
        "display_name": "A.GRID Earth Physical Infrastructure Risk Hub",
        "version": "3.0.0",
        "recipient_address": ORACLE_RECIPIENT_WALLET,
        "solana_vault": SOLANA_ORACLE_VAULT,
    }


_GEO_CANONICAL_BASE = "https://geo-oracle-x402-212942243360.asia-northeast3.run.app"


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """Suppress browser 404 noise on /favicon.ico."""
    return Response(status_code=204)


@app.api_route("/robots.txt", methods=["GET", "HEAD"], response_class=PlainTextResponse, tags=["Agent Standards"], include_in_schema=False)
async def serve_robots_txt():
    """Crawler & AI agent discovery directives."""
    return (
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /llms.txt\n"
        "Allow: /sitemap.xml\n"
        "Allow: /.well-known/agent-card.json\n"
        "Allow: /.well-known/x402.json\n"
        "Allow: /v1/infrastructure/catalog\n"
        "Allow: /v1/infrastructure/assets\n"
        f"Sitemap: {_GEO_CANONICAL_BASE}/sitemap.xml\n"
        f"LLMs-Txt: {_GEO_CANONICAL_BASE}/llms.txt\n"
    )


@app.api_route("/sitemap.xml", methods=["GET", "HEAD"], tags=["Agent Standards"], include_in_schema=False)
async def serve_sitemap_xml():
    """Canonical XML sitemap for search engines and AI indexers."""
    urls = [
        ("/", "1.0", "daily"),
        ("/llms.txt", "1.0", "daily"),
        ("/.well-known/agent-card.json", "0.95", "daily"),
        ("/.well-known/x402.json", "0.95", "daily"),
        ("/.well-known/ap2.json", "0.9", "weekly"),
        ("/v1/infrastructure/catalog", "0.95", "daily"),
        ("/v1/infrastructure/assets", "0.95", "daily"),
        ("/mcp/tools", "0.9", "daily"),
        ("/docs", "0.8", "weekly"),
        ("/health", "0.7", "hourly"),
    ]
    entries = "\n".join(
        f"  <url>\n    <loc>{_GEO_CANONICAL_BASE}{path}</loc>\n    <lastmod>2026-12-22</lastmod>\n    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n  </url>"
        for path, prio, freq in urls
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}\n"
        "</urlset>\n"
    )
    return Response(content=xml, media_type="application/xml")


class BazaarAssessRequest(InfrastructureAssessRequest):
    """Pydantic request model for x402 v2 Bazaar endpoint with sensible default asset_id."""

    asset_id: str = Field(
        default="DC-SINGAPORE-SG",
        description="Asset ID (e.g. DC-SINGAPORE-SG from /v1/infrastructure/assets, or custom ID)",
    )


@app.get("/api/v1/federation/cleanweb-intel", tags=["Agent Standards"])
async def get_geo_cleanweb_intel(refresh: bool = False):
    """Returns CleanWeb's quarantined multi-domain intelligence feed (policy, economics, science, tech) synced for Geo Oracle."""
    from app.cleanweb_intel_consumer import GEO_CLEANWEB_INTEL
    if refresh:
        return GEO_CLEANWEB_INTEL.sync_now()
    return GEO_CLEANWEB_INTEL.get_cached()


@app.get("/api/v1/bazaar/assess-infra", tags=["x402 Bazaar"], include_in_schema=False)
async def bazaar_assess_infra_info():
    """Read-only x402 Bazaar descriptor (eliminates HTTP 405 for directory & liveness crawlers)."""
    return {
        "status": "ready",
        "protocol": "x402",
        "x402Version": 2,
        "endpoint": "/api/v1/bazaar/assess-infra",
        "method": "POST",
        "price_usdc": "0.005",
        "currency": "USDC",
        "networks": ["eip155:8453", "eip155:137", "eip155:42161", "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"],
        "payTo": ORACLE_RECIPIENT_WALLET,
        "description": "Earth Physical Infrastructure Risk Oracle (seismic, climate, DEM, 5G/Starlink, and CleanWeb disruption alerts).",
        "example_post_body": {"asset_id": "DC-SINGAPORE-SG", "asset_type": "DATA_CENTER", "latitude": 1.3521, "longitude": 103.8198},
        "x402_manifest": "/.well-known/x402.json",
        "payToProof": "/.well-known/x402-payto.json",
    }


@app.post(
    "/api/v1/bazaar/assess-infra",
    tags=["x402 Bazaar"],
    openapi_extra={
        "x-payment-info": {
            "authMode": "payment-required",
            "protocols": [
                {"x402": {"network": "eip155:8453", "asset": "USDC"}},
                {"x402": {"network": "eip155:137", "asset": "USDC"}},
                {"x402": {"network": "eip155:42161", "asset": "USDC"}},
                {"x402": {"network": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", "asset": "USDC"}},
            ],
            "price": {"mode": "fixed", "amount": "0.005", "currency": "USD"},
        }
    },
)
async def bazaar_assess_infra(req: BazaarAssessRequest, request: Request):
    """x402 v2 CDP Facilitator + Bazaar-discoverable Physical Infrastructure Risk Oracle ($0.005 USDC on Base/Polygon/Arbitrum/Solana)."""
    if not (request.headers.get("payment-signature") or request.headers.get("x-payment")):
        return JSONResponse(
            status_code=402,
            content={
                "error": "Payment Required",
                "detail": "Valid x402 PAYMENT-SIGNATURE header required (fail-closed guard).",
            },
        )
    return await _run_infrastructure_assessment(
        req=req,
        fee_paid=0.005,
        settlement_network="CDP_BAZAAR_X402_V2",
        preview=False,
    )


@app.api_route("/mcp/.well-known/glama.json", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/.well-known/glama.json", methods=["GET", "HEAD"], include_in_schema=False)
async def get_glama_connector_claim():
    """Glama MCP Connector domain/endpoint ownership verification manifest."""
    return {
        "$schema": "https://glama.ai/mcp/schemas/connector.json",
        "claim": "glama_claim_Nf5uWf8vqxv9fqBmDDLb-oghyPNSJGgU",
    }


@app.api_route("/.well-known/x402-payto.json", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/.well-known/x402-payto", methods=["GET", "HEAD"], include_in_schema=False)
async def get_x402_payto_proof(request: Request):
    """Out-of-band x402 payout address verification manifest (x402payto1)."""
    domain = request.url.hostname or "geo-oracle-x402-212942243360.asia-northeast3.run.app"
    solana_caip2 = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
    return {
        "version": "x402payto1",
        "domain": domain,
        "service": "geo-oracle-x402",
        "payTo": ORACLE_RECIPIENT_WALLET,
        "networks": ["eip155:8453", "eip155:137", "eip155:42161", solana_caip2],
        "entries": [
            {"network": "eip155:8453", "scheme": "exact", "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "currency": "USDC", "payTo": ORACLE_RECIPIENT_WALLET},
            {"network": "eip155:137", "scheme": "exact", "asset": "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359", "currency": "USDC", "payTo": ORACLE_RECIPIENT_WALLET},
            {"network": "eip155:42161", "scheme": "exact", "asset": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831", "currency": "USDC", "payTo": ORACLE_RECIPIENT_WALLET},
            {"network": solana_caip2, "scheme": "exact", "asset": SOLANA_USDC_MINT, "currency": "USDC", "payTo": SOLANA_ORACLE_VAULT},
        ],
        "manifest": "/.well-known/x402.json",
        "receiptDiscovery": "/.well-known/x402-receipt.json",
    }


@app.api_route("/.well-known/x402-receipt.json", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/.well-known/x402-receipt", methods=["GET", "HEAD"], include_in_schema=False)
async def get_x402_receipt_manifest(request: Request):
    """Cryptographic x402 delivery-receipt and attestation discovery manifest."""
    domain = request.url.hostname or "geo-oracle-x402-212942243360.asia-northeast3.run.app"
    base_url = f"https://{domain}"
    return {
        "version": "1.0.0",
        "protocol": "x402-delivery-receipt",
        "issuer": {
            "id": f"did:web:{domain}",
            "name": "A.GRID Geo Oracle (Physical Infrastructure Risk Hub)",
            "domain": domain,
            "url": base_url,
        },
        "deliveryReceipt": {
            "supported": True,
            "attestationFormat": "eip712+sha256",
            "idempotencyHeader": "Idempotency-Key",
        },
        "supportedEndpoints": ["/api/v1/bazaar/assess-infra"],
        "payToProof": "/.well-known/x402-payto.json",
        "x402Manifest": "/.well-known/x402.json",
    }


@app.api_route("/.well-known/x402", methods=["GET", "HEAD"], tags=["Agent Standards"])
@app.api_route("/.well-known/x402.json", methods=["GET", "HEAD"], tags=["Agent Standards"])
async def get_x402_manifest():
    """Machine-readable x402 payment & pricing discovery manifest."""
    return {
        "x402Version": 2,
        "service": "geo-oracle-x402",
        "name": "A.GRID Earth Physical Infrastructure Risk Hub",
        "version": "3.1.0",
        "base_url": _GEO_CANONICAL_BASE,
        "settlement": {
            "networks": ["eip155:8453", "eip155:137", "eip155:42161", "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"],
            "currency": "USDC",
            "evm_recipient": ORACLE_RECIPIENT_WALLET,
            "solana_vault": SOLANA_ORACLE_VAULT,
            "solana_usdc_mint": SOLANA_USDC_MINT,
        },
        "free_endpoints": [
            {"method": "GET", "path": "/v1/infrastructure/catalog"},
            {"method": "GET", "path": "/v1/infrastructure/assets"},
            {"method": "POST", "path": "/v1/infrastructure/preview"},
        ],
        "paid_endpoints": [
            {"method": "POST", "path": "/api/v1/bazaar/assess-infra", "price_usdc": 0.005},
            {"method": "POST", "path": "/v1/infrastructure/assess", "price_usdc": 0.015},
            {"method": "POST", "path": "/v1/terrain/analyze", "price_usdc": 0.005},
            {"method": "POST", "path": "/v1/weather/analyze", "price_usdc": 0.005},
            {"method": "POST", "path": "/v1/rf/coverage", "price_usdc": 0.005},
        ],
    }
