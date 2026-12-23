"""A.GRID Standard x402 Idempotency-Key Middleware (300s TTL, In-Flight 409, Payload Mismatch 422).

Prevents double-charging on lost-reply retries and concurrent duplicate POSTs across
all A.GRID paid oracle endpoints, while enforcing payload-hash binding and validBefore alignment.
"""

from __future__ import annotations

import hashlib
import time
from typing import Dict

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

_IDEMPOTENCY_CACHE: Dict[str, tuple[float, int, str, bytes, str]] = {}
_IDEMPOTENCY_IN_FLIGHT: Dict[str, float] = {}
_IDEMPOTENCY_TTL_SEC = 300.0
_IDEMPOTENCY_RECOMMENDED_MAX_VALID_BEFORE_SEC = 240
_IDEMPOTENCY_IN_FLIGHT_MAX_SEC = 30.0
_IDEMPOTENCY_MAX_ENTRIES = 500


def _prune_idempotency_cache(now: float) -> None:
    expired = [k for k, entry in _IDEMPOTENCY_CACHE.items() if now - entry[0] > _IDEMPOTENCY_TTL_SEC]
    for k in expired:
        _IDEMPOTENCY_CACHE.pop(k, None)
    while len(_IDEMPOTENCY_CACHE) >= _IDEMPOTENCY_MAX_ENTRIES:
        oldest = next(iter(_IDEMPOTENCY_CACHE))
        _IDEMPOTENCY_CACHE.pop(oldest, None)


def install_idempotency_middleware(app: FastAPI) -> None:
    """Mounts outer HTTP idempotency protection (must be called AFTER x402 payment middleware)."""

    @app.middleware("http")
    async def agrid_idempotency_middleware(request: Request, call_next):
        idem_key = (request.headers.get("x-idempotency-key") or request.headers.get("idempotency-key") or "").strip()
        if not idem_key or request.method != "POST":
            return await call_next(request)

        forwarded = request.headers.get("x-forwarded-for", "")
        client_ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "127.0.0.1")
        auth_scope = (
            request.headers.get("x-vault-key")
            or request.headers.get("x-api-key")
            or request.headers.get("authorization")
            or client_ip
        )
        req_body_bytes = await request.body()
        req_hash = hashlib.sha256(req_body_bytes).hexdigest()[:24]
        cache_key = f"{auth_scope}:{request.method}:{request.url.path}:{idem_key}"

        now_ts = time.time()
        _prune_idempotency_cache(now_ts)

        cached = _IDEMPOTENCY_CACHE.get(cache_key)
        if cached is not None:
            c_ts, c_status, c_media, c_body, c_req_hash = cached
            if now_ts - c_ts <= _IDEMPOTENCY_TTL_SEC:
                if c_req_hash and c_req_hash != req_hash:
                    return JSONResponse(
                        status_code=422,
                        content={
                            "error": "Idempotency-Key reuse mismatch: key was already used with a different request payload.",
                            "idempotency_key": idem_key,
                        },
                        headers={
                            "X-Idempotency-Key": idem_key,
                            "X-Idempotency-Mismatch": "true",
                            "X-Content-Type-Options": "nosniff",
                        },
                    )
                return Response(
                    content=c_body,
                    status_code=c_status,
                    media_type=c_media,
                    headers={
                        "X-Idempotency-Key": idem_key,
                        "X-Idempotency-Replayed": "true",
                        "X-Idempotency-TTL-Seconds": str(int(_IDEMPOTENCY_TTL_SEC)),
                        "X-Idempotency-Max-ValidBefore-Seconds": str(_IDEMPOTENCY_RECOMMENDED_MAX_VALID_BEFORE_SEC),
                    },
                )

        in_flight_ts = _IDEMPOTENCY_IN_FLIGHT.get(cache_key)
        if in_flight_ts is not None and (now_ts - in_flight_ts <= _IDEMPOTENCY_IN_FLIGHT_MAX_SEC):
            return JSONResponse(
                status_code=409,
                content={
                    "error": "Conflict: request with this Idempotency-Key is currently in progress. Retry shortly.",
                    "idempotency_key": idem_key,
                },
                headers={
                    "X-Idempotency-Key": idem_key,
                    "X-Idempotency-In-Flight": "true",
                    "Retry-After": "1",
                    "X-Content-Type-Options": "nosniff",
                },
            )

        _IDEMPOTENCY_IN_FLIGHT[cache_key] = now_ts
        try:
            response = await call_next(request)
        except Exception:
            _IDEMPOTENCY_IN_FLIGHT.pop(cache_key, None)
            raise

        if response.status_code == 200:
            try:
                body_chunks = [chunk async for chunk in response.body_iterator]
                body_bytes = b"".join(body_chunks)
                done_ts = time.time()
                _prune_idempotency_cache(done_ts)
                media_type = response.media_type or "application/json"
                _IDEMPOTENCY_CACHE[cache_key] = (done_ts, response.status_code, media_type, body_bytes, req_hash)
            finally:
                _IDEMPOTENCY_IN_FLIGHT.pop(cache_key, None)
            new_headers = dict(response.headers)
            new_headers["X-Idempotency-Key"] = idem_key
            new_headers["X-Idempotency-Replayed"] = "false"
            new_headers["X-Idempotency-TTL-Seconds"] = str(int(_IDEMPOTENCY_TTL_SEC))
            new_headers["X-Idempotency-Max-ValidBefore-Seconds"] = str(_IDEMPOTENCY_RECOMMENDED_MAX_VALID_BEFORE_SEC)
            new_headers.pop("content-length", None)
            return Response(
                content=body_bytes,
                status_code=response.status_code,
                media_type=media_type,
                headers=new_headers,
            )

        _IDEMPOTENCY_IN_FLIGHT.pop(cache_key, None)
        return response
