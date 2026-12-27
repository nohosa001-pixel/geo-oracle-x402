"""Coinbase x402 Bazaar (Agentic Market / x402.new) discovery middleware for Geo Oracle."""

import logging
import os
from fastapi import FastAPI

logger = logging.getLogger("geo_oracle.bazaar_x402")


def mount_bazaar_x402_middleware(app: FastAPI) -> bool:
    """Mount official x402 v2 CDP Facilitator + Bazaar discovery middleware on /api/v1/bazaar/assess-infra."""
    if not (os.getenv("CDP_API_KEY_ID") and os.getenv("CDP_API_KEY_SECRET")):
        return False

    try:
        from cdp.x402 import create_facilitator_config
        from x402.extensions.bazaar import (
            OutputConfig,
            bazaar_resource_server_extension,
            declare_discovery_extension,
        )
        from x402.http import HTTPFacilitatorClient, PaymentOption
        from x402.http.middleware.fastapi import PaymentMiddlewareASGI
        from x402.http.types import RouteConfig
        from x402.mechanisms.evm.exact import ExactEvmServerScheme
        from x402.mechanisms.svm.exact import ExactSvmServerScheme
        from x402.server import x402ResourceServer

        pay_to = os.getenv(
            "ORACLE_RECIPIENT_WALLET",
            "0xEbA2821B8E37eb5a231c074345c991Cb1F139920",
        )
        solana_pay_to = os.getenv(
            "SOLANA_ORACLE_VAULT",
            "G7doJyFj1tw2mTpApCoyeCPqA3QzyuuKwKNAZvzLErsT",
        )
        server = x402ResourceServer(HTTPFacilitatorClient(create_facilitator_config()))
        for evm_net in ("eip155:8453", "eip155:137", "eip155:42161"):
            server.register(evm_net, ExactEvmServerScheme())
        server.register("solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", ExactSvmServerScheme())
        server.register_extension(bazaar_resource_server_extension)

        routes = {
            "POST /api/v1/bazaar/assess-infra": RouteConfig(
                accepts=[
                    PaymentOption(scheme="exact", price="$0.005", network="eip155:8453", pay_to=pay_to, max_timeout_seconds=240),
                    PaymentOption(scheme="exact", price="$0.005", network="eip155:137", pay_to=pay_to, max_timeout_seconds=240),
                    PaymentOption(scheme="exact", price="$0.005", network="eip155:42161", pay_to=pay_to, max_timeout_seconds=240),
                    PaymentOption(
                        scheme="exact",
                        price="$0.005",
                        network="solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
                        pay_to=solana_pay_to,
                        max_timeout_seconds=240,
                    ),
                ],
                description=(
                    "Earth Physical Infrastructure Risk Oracle: real-time seismic, climate, terrain, "
                    "5G/Starlink connectivity, and CleanWeb-quarantined GDACS/EIA/port/subsea disruption alerts "
                    "for global Data Centers, Ports, Mines, Subsea Cables, and Farms."
                ),
                mime_type="application/json",
                extensions=declare_discovery_extension(
                    input={
                        "asset_id": "DC-SINGAPORE-SG",
                        "asset_type": "DATA_CENTER",
                        "latitude": 1.3521,
                        "longitude": 103.8198,
                        "use_live_feed": True,
                    },
                    body_type="json",
                    output=OutputConfig(
                        example={
                            "asset_id": "DC-SINGAPORE-SG",
                            "combined_risk_score": 40.6,
                            "risk_grade": "ELEVATED",
                            "cleanweb_news_disruption_alerts": {"status": "ALERTS_MATCHED", "matched_count": 2},
                        }
                    ),
                ),
            )
        }
        app.add_middleware(PaymentMiddlewareASGI, routes=routes, server=server)
        _mount_x402_cors_expose(app)
        return True
    except Exception as exc:
        logger.warning("Skipping Bazaar x402 middleware setup: %s", exc)
        return False


def _mount_x402_cors_expose(app: FastAPI) -> None:
    """Ensure browser/extension x402 agents can read PAYMENT-REQUIRED and Idempotency headers on 402/200."""
    _expose = (
        b"PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-REQUIRED, X-PAYMENT-RESPONSE, "
        b"X-Idempotency-Key, X-Idempotency-Replayed, X-Idempotency-TTL-Seconds, "
        b"X-Idempotency-Max-ValidBefore-Seconds, X-Idempotency-Store"
    )

    class _X402CorsExposeMiddleware:
        def __init__(self, asgi_app):
            self.asgi_app = asgi_app

        async def __call__(self, scope, receive, send):
            if scope.get("type") != "http":
                await self.asgi_app(scope, receive, send)
                return

            async def _send(message):
                if message.get("type") == "http.response.start":
                    headers = list(message.get("headers") or [])
                    names = {k.lower() for k, _ in headers}
                    if b"access-control-allow-origin" not in names:
                        headers.append((b"access-control-allow-origin", b"*"))
                    if b"access-control-expose-headers" not in names:
                        headers.append((b"access-control-expose-headers", _expose))
                    message = {**message, "headers": headers}
                await send(message)

            await self.asgi_app(scope, receive, _send)

    app.add_middleware(_X402CorsExposeMiddleware)
