"""
CleanWeb Quarantined Intelligence Feed Reader for geo-oracle-x402.
Reads the deduplicated, NFKC-scrubbed & prompt-injection-quarantined RSS ring buffer
written by x402-cleanweb-agent to GCS (gs://{GCS_BRAIN_BUCKET}/cleanweb/cleanweb_brain_learning_state.json),
and matches relevant GDACS / EIA / Port / Power Grid / Subsea Cable disruption alerts
to each of the 14+ global physical infrastructure assets without polluting physical-sensor Brier scores.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

from app.brain.checkpoint_store import BrainCheckpointStore

_CLEANWEB_CACHE_TTL_SEC = float(os.getenv("CLEANWEB_INTEL_CACHE_TTL_SEC", "300.0"))
_CLEANWEB_CACHE: Dict[str, Any] = {"fetched_at": 0.0, "items": [], "last_sync_utc": None, "source": "UNLOADED"}

_ASSET_TYPE_KEYWORDS: Dict[str, List[str]] = {
    "DATA_CENTER": ["data center", "power grid", "electricity", "blackout", "energy", "eia", "substation", "cooling"],
    "POWER_GRID": ["power grid", "electricity", "energy", "eia", "blackout", "outage", "substation", "generation"],
    "PORT": ["port", "congestion", "shipping", "maritime", "canal", "vessel", "freight", "terminal", "strike"],
    "SUBSEA_CABLE": ["subsea", "cable", "fiber", "telecom", "seabed", "cut", "outage", "earthquake"],
    "MINE": ["earthquake", "magnitude", "flood", "cyclone", "storm", "landslide", "mining", "lithium", "cobalt", "nickel", "copper", "tungsten"],
    "FARM": ["flood", "drought", "cyclone", "wildfire", "fire", "storm", "deforestation", "rainfall", "heat"],
    "LOGISTICS_HUB": ["port", "congestion", "freight", "rail", "highway", "storm", "flood", "earthquake"],
}

_REGION_KEYWORDS: Dict[str, List[str]] = {
    "US": ["united states", "u.s.", "virginia", "ashburn", "american"],
    "DE": ["germany", "frankfurt", "europe", "eu"],
    "JP": ["japan", "tokyo", "pacific"],
    "SG": ["singapore", "malacca", "southeast asia"],
    "KR": ["korea", "seoul", "busan", "sangdong"],
    "NL": ["rotterdam", "netherlands", "europe", "north sea"],
    "PA": ["panama", "canal", "central america"],
    "CL": ["chile", "atacama", "andes", "south america"],
    "ID": ["indonesia", "morowali", "sulawesi"],
    "FR": ["france", "marseille", "mediterranean", "europe"],
    "BR": ["brazil", "mato grosso", "amazon", "south america"],
}


async def _load_cleanweb_intel_items() -> tuple[List[Dict[str, Any]], Optional[str], str]:
    now = time.time()
    if _CLEANWEB_CACHE["fetched_at"] > 0 and (now - _CLEANWEB_CACHE["fetched_at"]) < _CLEANWEB_CACHE_TTL_SEC:
        return _CLEANWEB_CACHE["items"], _CLEANWEB_CACHE["last_sync_utc"], _CLEANWEB_CACHE["source"]

    store = BrainCheckpointStore(gcs_prefix="cleanweb")
    try:
        state = await store.load_json("cleanweb_brain_learning_state.json")
        if isinstance(state, dict):
            lgt = state.get("live_ground_truth_metrics") or {}
            items = list(lgt.get("recent_live_intel") or lgt.get("latest_live_items") or [])
            last_sync = lgt.get("last_live_ingest_utc")
            source = f"CLEANWEB_QUARANTINED_GCS ({store.persistence_mode})"
            _CLEANWEB_CACHE.update(fetched_at=now, items=items, last_sync_utc=last_sync, source=source)
            return items, last_sync, source
    except Exception:
        pass

    _CLEANWEB_CACHE.update(fetched_at=now, items=[], last_sync_utc=None, source="CLEANWEB_UNAVAILABLE")
    return [], None, "CLEANWEB_UNAVAILABLE"


async def fetch_cleanweb_disruption_alerts(
    *,
    asset_id: str,
    asset_type: str,
    asset_name: Optional[str] = None,
    commodity: Optional[str] = None,
    max_alerts: int = 5,
) -> Dict[str, Any]:
    """Matches CleanWeb quarantined RSS items against an infrastructure asset."""
    items, last_sync_utc, source = await _load_cleanweb_intel_items()
    if not items:
        return {
            "status": "NO_CLEANWEB_DATA",
            "matched_count": 0,
            "total_pool_size": 0,
            "matched_alerts": [],
            "last_cleanweb_sync_utc": last_sync_utc,
            "source": source,
        }

    type_kws = _ASSET_TYPE_KEYWORDS.get(asset_type.upper(), [])
    # Infer 2-letter region suffix from asset_id (e.g. DC-SINGAPORE-SG -> SG, MINE-CL-ATACAMA -> CL)
    region_kws: List[str] = []
    for part in asset_id.upper().split("-"):
        if part in _REGION_KEYWORDS:
            region_kws.extend(_REGION_KEYWORDS[part])
    if asset_name:
        region_kws.extend([w.lower() for w in asset_name.replace("(", " ").replace(")", " ").split() if len(w) >= 4])
    if commodity:
        region_kws.append(commodity.lower().replace("_", " "))

    scored: List[tuple[int, Dict[str, Any]]] = []
    for item in items:
        title = str(item.get("title") or "")
        feed = str(item.get("feed") or "")
        hay = f"{feed} {title}".lower()

        region_hits = sum(1 for kw in set(region_kws) if kw and kw in hay)
        type_hits = sum(1 for kw in type_kws if kw in hay)
        score = region_hits * 3 + type_hits
        if score > 0:
            scored.append((
                score,
                {
                    "feed": feed,
                    "title": title[:160],
                    "published": item.get("published"),
                    "link": item.get("link"),
                    "content_hash": item.get("content_hash"),
                    "relevance_score": score,
                    "quarantine_verified": True,
                },
            ))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    top_alerts = [entry for _, entry in scored[:max_alerts]]

    return {
        "status": "ALERTS_MATCHED" if top_alerts else "CLEAR",
        "matched_count": len(top_alerts),
        "total_pool_size": len(items),
        "matched_alerts": top_alerts,
        "last_cleanweb_sync_utc": last_sync_utc,
        "source": source,
    }
