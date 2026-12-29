#!/usr/bin/env python3
"""Threaded HTTP/SSE server for the UK DDR5 RAM Kit Price Radar application.

Endpoints:
    - ``GET /api/health``: Server readiness, configured source count (11 UK sources), and speeds.
    - ``GET /api/listings``: Cached, saved-snapshot, or freshly scanned listings with filter params
      (``kit``, ``speeds``, ``max_price``, ``max_height``, ``color``, ``limit``, ``allow_sodimm``,
      ``saved_only``, ``refresh``).
    - ``GET /api/scan-stream``: Server-Sent Events stream emitting ``started``, ``source_done``,
      ``enriching_timings``, optional ``cooldown``, and ``complete`` payloads.
    - ``GET /api/export.csv`` & ``GET /api/export.md``: Filtered CSV and GFM Markdown downloads.
    - Static file routes served from ``static/`` with traversal protection.

State Persistence & Offline Hydration:
    Scan snapshots are stored atomically in ``data/listings_snapshot.json`` keyed by ``sodimm_0``
    (desktop UDIMM only) and ``sodimm_1`` (including SODIMM/CSODIMM). On startup, cached dict rows
    are re-hydrated offline via :mod:`scraper.dimensions`, :mod:`scraper.timings`, and
    :mod:`scraper.mpn_db` so new badge metadata (heights, colours, MPN links) populates
    immediately without waiting for a fresh network scan.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import mimetypes
import os
import queue
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from scraper.dimensions import enrich_listings_dimensions
from scraper.models import (
    DISPLAY_SPEED_CATALOG,
    SUPPORTED_KITS,
    SUPPORTED_SPEEDS,
    flag_problematic_listings,
    is_excluded_system_or_non_kit,
)
from scraper.mpn_db import enrich_listings_mpn_urls
from scraper.shm_cache import shm_load_json, shm_save_json
from scraper.resolutions import (
    RESOLUTIONS_DB_PATH,
    apply_resolutions_to_snapshot,
    load_resolutions_db,
    make_resolution_key,
    save_resolution_decision,
)
from scraper.sources import (
    SOURCE_REGISTRY,
    _dedupe_ambiguous,
    append_mpn_conflict_ambiguous,
    get_cached_ebay_item_detail,
    get_ebay_cache_ttl_minutes,
    get_ebay_quota_status,
    run_all_scrapers,
    run_source_entry,
    set_ebay_cache_ttl_minutes,
)
from scraper.timings import (
    enrich_klevv_db_timings,
    enrich_listings_timings,
    enrich_teamgroup_db_timings,
    enrich_vcolor_db_timings,
    enrich_xpg_db_timings,
)


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
SNAPSHOT_PATH = BASE_DIR / "data" / "listings_snapshot.json"
CACHE_TTL_SECONDS = 300
SCAN_COOLDOWN_SECONDS = 45

_cache_lock = threading.Lock()
_snapshot_file_lock = threading.Lock()
_cache: Dict[bool, tuple[float, Dict[str, Any]]] = {}
_last_scan_diff: Dict[str, Any] = {}
_source_telemetry: Dict[str, Dict[str, Any]] = {}


def _save_shm_server_cache() -> None:
    """Mirror hydrated ``_cache`` (including eBay RAM listings) to volatile ``/dev/shm``."""
    with _cache_lock:
        payload = {
            ("sodimm_1" if k else "sodimm_0"): {"ts": ts, "data": data}
            for k, (ts, data) in _cache.items()
        }
    shm_save_json("server_cache.json", payload)


def _load_shm_server_cache() -> None:
    """Overlay fresher volatile ``/dev/shm`` cache entries onto ``_cache`` at startup."""
    global _last_scan_diff, _source_telemetry
    raw = shm_load_json("server_cache.json")
    if raw:
        with _cache_lock:
            for key_str, entry in raw.items():
                if not isinstance(entry, dict) or "data" not in entry or "ts" not in entry:
                    continue
                allow_sodimm = key_str == "sodimm_1"
                shm_ts = float(entry["ts"])
                cur = _cache.get(allow_sodimm)
                if not cur or shm_ts > cur[0]:
                    _cache[allow_sodimm] = (shm_ts, entry["data"])
    diff_raw = shm_load_json("scan_diff.json")
    if diff_raw and isinstance(diff_raw.get("summary"), dict):
        _last_scan_diff = diff_raw["summary"]
    tel_raw = shm_load_json("source_telemetry.json")
    if tel_raw and isinstance(tel_raw.get("sources"), dict):
        _source_telemetry = tel_raw["sources"]


def _update_shm_scan_diff(listings: Any, scan_ts: float) -> Dict[str, Any]:
    """Compute scan-to-scan price/listing churn and persist lightweight map to ``/dev/shm``."""
    global _last_scan_diff
    curr_prices: Dict[str, float] = {}
    for item in listings or []:
        if isinstance(item, dict):
            sid = str(item.get("source_id") or "")
            url = str(item.get("url") or "").split("?")[0]
            price = item.get("price_gbp")
        else:
            sid = str(getattr(item, "source_id", "") or "")
            url = str(getattr(item, "url", "") or "").split("?")[0]
            price = getattr(item, "price_gbp", None)
        if sid and url and price is not None:
            try:
                curr_prices[f"{sid}|{url}"] = float(price)
            except (TypeError, ValueError):
                pass

    prev_raw = shm_load_json("scan_diff.json")
    prev_prices = prev_raw.get("prices", {}) if isinstance(prev_raw, dict) else {}
    prev_ts = prev_raw.get("ts") if isinstance(prev_raw, dict) else None

    added = sum(1 for k in curr_prices if k not in prev_prices) if prev_prices else 0
    removed = sum(1 for k in prev_prices if k not in curr_prices) if prev_prices else 0
    drops = 0
    increases = 0
    for k, new_p in curr_prices.items():
        if k in prev_prices:
            try:
                old_p = float(prev_prices[k])
                if new_p < old_p - 0.01:
                    drops += 1
                elif new_p > old_p + 0.01:
                    increases += 1
            except (TypeError, ValueError):
                pass

    summary = {
        "scan_ts": scan_ts,
        "prev_scan_ts": prev_ts,
        "total": len(curr_prices),
        "added": added,
        "removed": removed,
        "price_drops": drops,
        "price_increases": increases,
    }
    _last_scan_diff = summary
    shm_save_json("scan_diff.json", {"ts": scan_ts, "summary": summary, "prices": curr_prices})
    return summary


def _update_shm_source_telemetry(sources_list: Any) -> Dict[str, Dict[str, Any]]:
    """Update per-source timing and error counters in volatile ``/dev/shm``."""
    global _source_telemetry
    tel = dict(_source_telemetry)
    for src in sources_list or []:
        if isinstance(src, dict):
            sid = str(src.get("source_id") or "")
            dur = int(src.get("duration_ms") or 0)
            status = str(src.get("status") or "ok")
            err = src.get("error")
        else:
            sid = str(getattr(src, "source_id", "") or "")
            dur = int(getattr(src, "duration_ms", 0) or 0)
            status = str(getattr(src, "status", "ok") or "ok")
            err = getattr(src, "error", None)
        if not sid:
            continue
        prev = tel.get(sid, {"runs": 0, "errors": 0, "avg_ms": 0})
        runs = int(prev.get("runs", 0)) + 1
        errors = int(prev.get("errors", 0)) + (1 if status == "error" else 0)
        prev_avg = float(prev.get("avg_ms", 0))
        avg_ms = int(round(((prev_avg * (runs - 1)) + dur) / runs))
        tel[sid] = {
            "runs": runs,
            "errors": errors,
            "last_ms": dur,
            "avg_ms": avg_ms,
            "last_status": status,
            "last_error": err if status == "error" else prev.get("last_error"),
        }
    _source_telemetry = tel
    shm_save_json("source_telemetry.json", {"sources": tel})
    return tel


_EPHEMERAL_DISK_SOURCE_IDS = frozenset({"ebay_uk"})


def _strip_ephemeral_sources_for_disk(data: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of scan payload with ephemeral API sources (e.g. eBay UK) omitted from disk."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    if isinstance(data.get("listings"), list):
        filtered = [
            item
            for item in data["listings"]
            if not (isinstance(item, dict) and item.get("source_id") in _EPHEMERAL_DISK_SOURCE_IDS)
        ]
        out["listings"] = filtered
        if "total_listings" in out:
            out["total_listings"] = len(filtered)
    if isinstance(data.get("ambiguous_listings"), list):
        filtered_amb = [
            item
            for item in data["ambiguous_listings"]
            if not (isinstance(item, dict) and item.get("source_id") in _EPHEMERAL_DISK_SOURCE_IDS)
        ]
        out["ambiguous_listings"] = filtered_amb
        if "total_ambiguous" in out:
            out["total_ambiguous"] = len(filtered_amb)
    if isinstance(data.get("sources"), list):
        out["sources"] = [
            ({**src, "count": 0} if isinstance(src, dict) and src.get("id") in _EPHEMERAL_DISK_SOURCE_IDS else src)
            for src in data["sources"]
        ]
    return out


def _load_disk_snapshots() -> None:
    """Hydrate in-memory snapshot cache from ``data/listings_snapshot.json`` at startup."""
    if not SNAPSHOT_PATH.exists():
        return
    try:
        raw = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return
        with _cache_lock:
            for key_str, entry in raw.items():
                if not isinstance(entry, dict) or "data" not in entry or "ts" not in entry:
                    continue
                allow_sodimm = key_str == "sodimm_1"
                data = _strip_ephemeral_sources_for_disk(entry["data"])
                if isinstance(data, dict) and isinstance(data.get("listings"), list):
                    data["listings"] = [
                        item for item in data["listings"] if not is_excluded_system_or_non_kit(item.get("title", ""))
                    ]
                    if isinstance(data.get("ambiguous_listings"), list):
                        data["ambiguous_listings"] = [
                            item
                            for item in data["ambiguous_listings"]
                            if not is_excluded_system_or_non_kit(item.get("title", ""))
                        ]
                        data["total_ambiguous"] = len(data["ambiguous_listings"])
                    data["total_listings"] = len(data["listings"])
                    enrich_listings_dimensions(data["listings"], allow_network=False)
                    enrich_vcolor_db_timings(data["listings"], allow_network=False)
                    enrich_teamgroup_db_timings(data["listings"], allow_network=False)
                    enrich_klevv_db_timings(data["listings"], allow_network=False)
                    enrich_xpg_db_timings(data["listings"], allow_network=False)
                    enrich_listings_mpn_urls(
                        data["listings"],
                        data.get("ambiguous_listings"),
                        allow_network=False,
                    )
                _cache[allow_sodimm] = (float(entry["ts"]), data)
    except Exception:
        pass
    _load_shm_server_cache()


def _save_disk_snapshot(allow_sodimm: bool, ts: float, data: Dict[str, Any]) -> None:
    """Atomically persist scan payload for desktop or SODIMM-enabled mode to disk."""
    try:
        with _snapshot_file_lock:
            SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
            existing: Dict[str, Any] = {}
            if SNAPSHOT_PATH.exists():
                try:
                    loaded = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except Exception:
                    existing = {}
            key = "sodimm_1" if allow_sodimm else "sodimm_0"
            existing[key] = {"ts": ts, "data": _strip_ephemeral_sources_for_disk(data)}
            tmp = SNAPSHOT_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(existing, ensure_ascii=False), encoding="utf-8")
            tmp.replace(SNAPSHOT_PATH)
    except Exception:
        pass


def _attach_cooldown_meta(
    data: Dict[str, Any],
    scan_ts: float,
    now: float,
    *,
    cached: bool,
) -> Dict[str, Any]:
    """Return a payload copy enriched with cache age and active cooldown state."""
    age = max(0.0, now - scan_ts)
    cooldown_active = age < SCAN_COOLDOWN_SECONDS
    remaining = int(max(1, math.ceil(SCAN_COOLDOWN_SECONDS - age))) if cooldown_active else 0
    out = copy.deepcopy(data)
    if isinstance(out.get("ambiguous_listings"), list) and isinstance(out.get("listings"), list):
        pre_len = len(out["listings"])
        apply_resolutions_to_snapshot(out["listings"], out["ambiguous_listings"], db_path=RESOLUTIONS_DB_PATH)
        has_applied = any(
            (a.get("resolution_status") in ("resolved", "excluded"))
            for a in out["ambiguous_listings"]
            if isinstance(a, dict)
        )
        if has_applied or len(out["listings"]) != pre_len:
            enrich_listings_dimensions(out["listings"], allow_network=False)
            enrich_klevv_db_timings(out["listings"], allow_network=False)
            enrich_xpg_db_timings(out["listings"], allow_network=False)
            enrich_listings_mpn_urls(out["listings"], out["ambiguous_listings"], allow_network=False)
            out["kit_baselines"] = flag_problematic_listings(out["listings"])
        out["total_listings"] = len(out["listings"])
        out["total_ambiguous"] = sum(
            1 for a in out["ambiguous_listings"]
            if isinstance(a, dict) and a.get("resolution_status", "pending") == "pending"
        )
    out["cached"] = cached
    out["saved_on_disk"] = SNAPSHOT_PATH.exists() if cached else True
    out["cache_age_s"] = int(age)
    out["cooldown_active"] = cooldown_active
    out["cooldown_remaining_s"] = remaining
    out["cooldown_seconds"] = SCAN_COOLDOWN_SECONDS
    out["ebay_quota"] = get_ebay_quota_status()
    out["ebay_cache_min"] = get_ebay_cache_ttl_minutes()
    if _last_scan_diff:
        out["scan_diff"] = _last_scan_diff
    return out


def get_saved_snapshot(allow_sodimm: bool = False) -> Optional[Dict[str, Any]]:
    """Return the latest in-memory/disk snapshot with live cooldown metadata, or None."""
    now = time.time()
    with _cache_lock:
        entry = _cache.get(allow_sodimm)
        if entry:
            return _attach_cooldown_meta(entry[1], entry[0], now, cached=True)
    return None


def get_cooldown_snapshot(allow_sodimm: bool = False) -> Optional[Dict[str, Any]]:
    """Return cached data with cooldown metadata if a live scan ran within SCAN_COOLDOWN_SECONDS."""
    now = time.time()
    with _cache_lock:
        entry = _cache.get(allow_sodimm)
        if not entry:
            return None
        if (now - entry[0]) >= SCAN_COOLDOWN_SECONDS:
            return None
        return _attach_cooldown_meta(entry[1], entry[0], now, cached=True)


def get_cached_or_scan(
    force_refresh: bool = False,
    allow_sodimm: bool = False,
    prefer_saved: bool = False,
) -> Dict[str, Any]:
    """Serve cached/cooldown snapshot or execute a fresh full scrape respecting cooldowns."""
    now = time.time()
    if force_refresh:
        cooldown_data = get_cooldown_snapshot(allow_sodimm=allow_sodimm)
        if cooldown_data:
            return cooldown_data
    else:
        with _cache_lock:
            entry = _cache.get(allow_sodimm)
            if entry and (prefer_saved or (now - entry[0]) < CACHE_TTL_SECONDS):
                return _attach_cooldown_meta(entry[1], entry[0], now, cached=True)

    data = run_all_scrapers(allow_sodimm=allow_sodimm)
    ts = time.time()
    _update_shm_scan_diff(data.get("listings"), ts)
    _update_shm_source_telemetry(data.get("sources"))
    with _cache_lock:
        _cache[allow_sodimm] = (ts, data)
    _save_shm_server_cache()
    _save_disk_snapshot(allow_sodimm, ts, data)
    return _attach_cooldown_meta(data, ts, ts, cached=False)


def _parse_kits_param(qs: dict) -> Optional[set[str]]:
    """Parse comma-separated ``kit``/``kits`` query parameters into a set of supported kit configs."""
    raw_vals = qs.get("kits", []) + qs.get("kit", [])
    tokens: list[str] = []
    for raw in raw_vals:
        tokens.extend(part.strip() for part in raw.split(",") if part.strip())
    if not tokens or any(tok.lower() == "all" for tok in tokens):
        return None
    kits: set[str] = {tok for tok in tokens if tok in SUPPORTED_KITS}
    return kits or None


def _parse_speeds_param(qs: dict) -> Optional[set[int]]:
    """Parse comma-separated ``speeds``/``speed`` query parameters into a set of MT/s ints."""
    raw_vals = qs.get("speeds", []) + qs.get("speed", [])
    tokens: list[str] = []
    for raw in raw_vals:
        tokens.extend(part.strip() for part in raw.split(",") if part.strip())
    if not tokens or any(tok.lower() == "all" for tok in tokens):
        return None
    speeds: set[int] = set()
    for tok in tokens:
        try:
            spd = int(tok)
            if 3200 <= spd <= 12800:
                speeds.add(spd)
        except ValueError:
            continue
    return speeds or None


def _parse_positive_float(raw: str) -> Optional[float]:
    """Parse a positive float query parameter, returning None on blank or invalid input."""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        val = float(text)
        return val if val > 0 else None
    except ValueError:
        return None


def _apply_query_filters(listings: list[dict], qs: dict) -> tuple[list[dict], str, Optional[float], Optional[int]]:
    """Filter API/export listings by kit, speeds, max GBP price, max module height (Option B), and row limit.

    Always returns the 4-tuple ``(filtered, kit, max_price, limit)`` for caller compatibility.
    """
    kits_set = _parse_kits_param(qs)
    if kits_set is None:
        kit = "all"
    elif len(kits_set) == 1:
        kit = next(iter(kits_set))
    else:
        kit = ",".join(k for k in SUPPORTED_KITS if k in kits_set)

    max_price = _parse_positive_float(qs.get("max_price", [""])[0])
    max_height = _parse_positive_float(qs.get("max_height", [""])[0])
    raw_limit = qs.get("limit", [""])[0].strip()
    color_q = qs.get("color", ["all"])[0].strip()
    stock_q = qs.get("stock", [""])[0].strip()
    speeds = _parse_speeds_param(qs)

    limit: Optional[int] = None
    if raw_limit:
        try:
            val_i = int(raw_limit)
            if val_i > 0:
                limit = val_i
        except ValueError:
            pass

    out = listings
    if kits_set is not None:
        out = [x for x in out if x.get("kit_config") in kits_set]
    if speeds is not None:
        out = [x for x in out if x.get("speed_mt") in speeds]
    if max_price is not None:
        out = [x for x in out if x.get("price_gbp", 0) <= max_price]
    if max_height is not None:
        # Option B: exclude kits known to exceed max_height while retaining unmeasured kits
        out = [x for x in out if x.get("height_mm") is None or float(x["height_mm"]) <= max_height]
    if color_q and color_q.lower() != "all":
        if color_q.lower() in ("__unknown", "unknown"):
            out = [x for x in out if not x.get("color")]
        else:
            low_col = color_q.lower()
            out = [x for x in out if str(x.get("color") or "").lower() == low_col]
    if stock_q and stock_q.lower() != "all":
        allowed_stocks = {s.strip().lower() for s in stock_q.split(",") if s.strip()}
        if "none" in allowed_stocks and len(allowed_stocks) == 1:
            out = []
        elif allowed_stocks:
            out = [x for x in out if str(x.get("stock_status") or "in_stock").lower() in allowed_stocks]
    if limit is not None:
        out = out[:limit]
    return out, kit, max_price, limit


_KIT_LABELS = {
    "1x16GB": "1×16GB Single Module (16GB)",
    "1x24GB": "1×24GB Single Module (24GB)",
    "1x32GB": "1×32GB Single Module (32GB)",
    "2x8GB": "2×8GB (16GB)",
    "2x16GB": "2×16GB (32GB)",
    "2x24GB": "2×24GB (48GB)",
    "2x32GB": "2×32GB (64GB)",
    "2x64GB": "2×64GB (128GB)",
}


def _md_escape_cell(value: Any) -> str:
    """Normalize whitespace and escape pipe characters for GFM table cells."""
    text = " ".join(str(value if value is not None else "").split())
    return text.replace("|", "\\|")


def _md_link(label: str, url: Optional[str]) -> str:
    """Format a GFM-safe Markdown hyperlink with escaped label brackets."""
    safe_label = _md_escape_cell(label).replace("[", "\\[").replace("]", "\\]")
    if not url:
        return safe_label
    safe_url = str(url).strip().replace(" ", "%20").replace("(", "%28").replace(")", "%29")
    return f"[{safe_label}]({safe_url})"


def _render_gfm_table(rows: list[dict]) -> list[str]:
    """Render listing rows as an aligned GitHub-Flavored Markdown table."""
    lines = [
        "| # | Kit | MPN | Speed | Timings | Latency | Retailer | Stock | Offer / Notes | Price (£) |",
        "| ---: | :--- | :--- | :--- | :--- | ---: | :--- | :--- | :--- | ---: |",
    ]
    for idx, item in enumerate(rows, start=1):
        title_md = _md_link(item.get("title") or "Listing", item.get("url"))
        mpn_raw = item.get("mpn")
        mpn_md = f"`{_md_escape_cell(mpn_raw)}`" if mpn_raw else "—"
        speed_md = f"{item['speed_mt']} MT/s" if item.get("speed_mt") else "—"
        timings_raw = item.get("timings") or (f"CL{item['cas_latency']}" if item.get("cas_latency") else "")
        timings_md = _md_escape_cell(timings_raw) if timings_raw else "—"
        latency_md = f"{float(item['latency_ns']):.2f} ns" if item.get("latency_ns") else "—"
        cond = item.get("condition") or "New"
        retailer_str = item.get("retailer") or "Unknown"
        if cond != "New":
            retailer_str = f"{retailer_str} ({cond})"
        retailer_md = _md_escape_cell(retailer_str)
        stock_md = _md_escape_cell(item.get("stock_text") or item.get("stock_status") or "—")

        notes: list[str] = []
        if item.get("height_mm") is not None:
            h_val = float(item["height_mm"])
            prefix = "⚠️ " if item.get("height_warning") else ""
            notes.append(f"{prefix}Height: {h_val:g} mm")
        elif item.get("height_warning"):
            notes.append("⚠️ Height Unconfirmed")
        if item.get("mpn_warning"):
            notes.append("⚠️ MPN Mismatch")
        if item.get("color"):
            c_prefix = "⚠️ " if item.get("color_warning") else ""
            notes.append(f"{c_prefix}Colour: {item['color']}")
        if item.get("is_problematic"):
            reason = item.get("problematic_reason") or "Below direct UK baseline"
            notes.append(f"⚠️ Problematic ({reason})")
        if item.get("sale_badge"):
            notes.append(str(item["sale_badge"]))
        if item.get("voucher_code"):
            notes.append(f"Code: `{item['voucher_code']}`")
        notes_md = _md_escape_cell(" · ".join(notes)) if notes else "—"

        price_val = float(item.get("price_gbp") or 0.0)
        price_md = f"**£{price_val:.2f}**"
        orig_val = item.get("original_price_gbp")
        if orig_val and float(orig_val) > price_val:
            price_md = f"{price_md} ~~£{float(orig_val):.2f}~~"

        lines.append(
            f"| {idx} | {title_md} | {mpn_md} | {speed_md} | {timings_md} | {latency_md} | "
            f"{retailer_md} | {stock_md} | {notes_md} | {price_md} |"
        )
    return lines


def render_gfm_markdown(
    rows: list[dict],
    *,
    kit: str = "all",
    speeds: Optional[set[int]] = None,
    kit_baselines: Optional[dict] = None,
    scanned_at: Optional[str] = None,
) -> str:
    """Format DDR5 listings as GitHub-Flavored Markdown (GFM) tables."""
    baselines = kit_baselines or {}
    speed_desc = ", ".join(f"{s} MT/s" for s in sorted(speeds)) if speeds else "All speeds (4800–9600+ MT/s)"
    selected_kits = [k for k in SUPPORTED_KITS if k in {p.strip() for p in kit.split(",")}] if kit != "all" else []
    if len(selected_kits) == 1:
        title_kit = _KIT_LABELS.get(selected_kits[0], selected_kits[0])
    elif len(selected_kits) > 1:
        title_kit = " + ".join(k.replace("x", "×") for k in selected_kits)
    else:
        title_kit = "All Kit Configurations"
    out: list[str] = [
        f"# UK DDR5 Price Radar — {title_kit}",
        "",
        f"- **Speeds**: {speed_desc}",
        f"- **Total Listings**: {len(rows)}",
    ]
    if scanned_at:
        out.append(f"- **Scanned At (UTC)**: `{scanned_at}`")
    out.append("")

    if len(selected_kits) == 1:
        single_kit = selected_kits[0]
        base = baselines.get(single_kit)
        if base:
            out.append(
                f"> **Direct UK Baseline ({_KIT_LABELS.get(single_kit, single_kit)})**: Lowest purchasable price "
                f"**£{base['direct_uk_min_gbp']:.2f}** ({_md_escape_cell(base['direct_uk_min_retailer'])}). "
                f"Flagged `≤ £{base['threshold_gbp']:.2f}` (−5%+)."
            )
            out.append("")
        if rows:
            out.extend(_render_gfm_table(rows))
        else:
            out.append("_No matching DDR5 listings._")
    else:
        iter_kits = selected_kits or list(SUPPORTED_KITS)
        grouped_any = False
        for k in iter_kits:
            kit_rows = [r for r in rows if r.get("kit_config") == k]
            if not kit_rows:
                continue
            grouped_any = True
            out.append(f"## {_KIT_LABELS.get(k, k)} ({len(kit_rows)})")
            out.append("")
            base = baselines.get(k)
            if base:
                out.append(
                    f"> **Direct UK Baseline**: **£{base['direct_uk_min_gbp']:.2f}** "
                    f"({_md_escape_cell(base['direct_uk_min_retailer'])}), threshold **£{base['threshold_gbp']:.2f}** (−5%+)."
                )
                out.append("")
            out.extend(_render_gfm_table(kit_rows))
            out.append("")
        if not grouped_any:
            out.append("_No matching DDR5 listings._")

    return "\n".join(out).rstrip() + "\n"


class AppHandler(BaseHTTPRequestHandler):
    """HTTP/1.1 request handler for JSON APIs, SSE live scan streams, exports, and static files."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Silence default stderr access logs."""
        return  # Keep console clean

    def _send_json(self, payload: Any, status: int = 200) -> None:
        """Serialize ``payload`` as non-cacheable UTF-8 JSON."""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, file_path: Path) -> None:
        """Serve a static asset with explicit MIME types and ``Cache-Control: no-cache``."""
        if not file_path.exists() or not file_path.is_file():
            self._send_json({"error": "Not found"}, status=404)
            return
        mime, _ = mimetypes.guess_type(str(file_path))
        if file_path.suffix == ".css":
            mime = "text/css"
        elif file_path.suffix == ".js":
            mime = "application/javascript"
        elif file_path.suffix == ".html":
            mime = "text/html"
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        """Dispatch API endpoints, export downloads, and sandboxed static asset paths."""
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json({
                "status": "ok",
                "sources_configured": len(SOURCE_REGISTRY),
                "supported_speeds": list(SUPPORTED_SPEEDS),
                "speed_catalog": list(DISPLAY_SPEED_CATALOG),
                "ebay_quota": get_ebay_quota_status(),
                "ebay_cache_min": get_ebay_cache_ttl_minutes(),
                "scan_diff": _last_scan_diff,
                "source_telemetry": _source_telemetry,
            })
            return

        if path == "/api/ambiguous/resolutions":
            self._send_json(load_resolutions_db(db_path=RESOLUTIONS_DB_PATH))
            return

        if path == "/api/ebay-item":
            item_id = qs.get("item_id", [""])[0].strip()
            if not item_id:
                self._send_json({"error": "Missing item_id parameter"}, status=400)
                return
            detail = get_cached_ebay_item_detail(item_id)
            if not detail:
                self._send_json(
                    {"error": "Item details not in RAM cache — run a Live Rescan UK to populate."},
                    status=404,
                )
                return
            self._send_json({"item_id": item_id, **detail})
            return

        if path == "/api/listings":
            force = qs.get("refresh", ["0"])[0] == "1"
            allow_sodimm = qs.get("allow_sodimm", ["0"])[0] == "1"
            prefer_saved = qs.get("prefer_saved", ["0"])[0] == "1"
            saved_only = qs.get("saved_only", ["0"])[0] == "1"
            ebay_cache_min = _parse_positive_float(qs.get("ebay_cache_min", [""])[0])
            if qs.get("ebay_cache_min", [""])[0] == "0":
                set_ebay_cache_ttl_minutes(0.0)
            elif ebay_cache_min is not None:
                set_ebay_cache_ttl_minutes(ebay_cache_min)
            if saved_only:
                saved = get_saved_snapshot(allow_sodimm=allow_sodimm)
                if not saved:
                    self._send_json({
                        "has_snapshot": False,
                        "listings": [],
                        "sources": [],
                        "ebay_quota": get_ebay_quota_status(),
                        "ebay_cache_min": get_ebay_cache_ttl_minutes(),
                    })
                    return
                data = saved
            else:
                data = get_cached_or_scan(
                    force_refresh=force,
                    allow_sodimm=allow_sodimm,
                    prefer_saved=prefer_saved,
                )
            speeds = _parse_speeds_param(qs)
            max_height = _parse_positive_float(qs.get("max_height", [""])[0])
            filtered, kit, max_price, limit = _apply_query_filters(data["listings"], qs)
            if kit in SUPPORTED_KITS or max_price is not None or max_height is not None or limit is not None or speeds is not None:
                data = dict(data)
                data["listings"] = filtered
                data["total_listings"] = len(filtered)
                if kit in SUPPORTED_KITS:
                    data["kit"] = kit
                elif kit != "all":
                    data["kits"] = kit.split(",")
                if max_height is not None:
                    data["max_height"] = max_height
                if speeds is not None:
                    data["speeds"] = sorted(speeds)
            self._send_json(data)
            return

        if path == "/api/scan-stream":
            allow_sodimm = qs.get("allow_sodimm", ["0"])[0] == "1"
            raw_ecm = qs.get("ebay_cache_min", [""])[0]
            if raw_ecm != "":
                try:
                    set_ebay_cache_ttl_minutes(float(raw_ecm))
                except ValueError:
                    pass
            self._handle_sse_scan(allow_sodimm=allow_sodimm)
            return

        if path == "/api/export.csv":
            allow_sodimm = qs.get("allow_sodimm", ["0"])[0] == "1"
            data = get_cached_or_scan(force_refresh=False, allow_sodimm=allow_sodimm, prefer_saved=True)
            rows, kit, _, _ = _apply_query_filters(data["listings"], qs)
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow([
                "Kit Config",
                "Capacity (GB)",
                "Price (£)",
                "Potentially Problematic",
                "Problematic Reason",
                "Original Price (£)",
                "Discount (%)",
                "Short-Term Sale",
                "Sale Badge",
                "Voucher",
                "Retailer",
                "Speed (MT/s)",
                "CAS Latency",
                "Timings",
                "Timings Source",
                "True Latency (ns)",
                "Brand",
                "MPN",
                "Height (mm)",
                "Height Source",
                "Module Colour",
                "Condition",
                "Stock",
                "Title",
                "URL",
            ])
            for item in rows:
                writer.writerow([
                    item.get("kit_config", "2x16GB"),
                    item.get("capacity_gb", 32),
                    f"{item['price_gbp']:.2f}",
                    "Yes" if item.get("is_problematic") else "No",
                    item.get("problematic_reason") or "",
                    f"{item['original_price_gbp']:.2f}" if item["original_price_gbp"] else "",
                    f"{item['discount_pct']:.1f}" if item["discount_pct"] else "",
                    "Yes" if item["is_short_term_sale"] else "No",
                    item["sale_badge"] or "",
                    item["voucher_code"] or "",
                    item["retailer"],
                    item["speed_mt"],
                    f"CL{item['cas_latency']}" if item["cas_latency"] else "",
                    item["timings"] or "",
                    item.get("timings_source") or "",
                    f"{item['latency_ns']:.2f}" if item["latency_ns"] else "",
                    item["brand"],
                    item["mpn"] or "",
                    f"{float(item['height_mm']):g}" if item.get("height_mm") is not None else "",
                    item.get("height_source") or "",
                    item.get("color") or "",
                    item.get("condition", "New"),
                    item["stock_text"],
                    item["title"],
                    item["url"],
                ])
            csv_bytes = buf.getvalue().encode("utf-8")
            fname = (
                f"uk-ddr5-{kit.lower()}-prices.csv"
                if kit in SUPPORTED_KITS
                else ("uk-ddr5-selected-kits-prices.csv" if kit != "all" else "uk-ddr5-all-kits-prices.csv")
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        if path == "/api/export.md":
            allow_sodimm = qs.get("allow_sodimm", ["0"])[0] == "1"
            data = get_cached_or_scan(force_refresh=False, allow_sodimm=allow_sodimm, prefer_saved=True)
            rows, kit, _, _ = _apply_query_filters(data["listings"], qs)
            speeds = _parse_speeds_param(qs)
            md_text = render_gfm_markdown(
                rows,
                kit=kit,
                speeds=speeds,
                kit_baselines=data.get("kit_baselines"),
                scanned_at=data.get("scanned_at"),
            )
            md_bytes = md_text.encode("utf-8")
            fname = (
                f"uk-ddr5-{kit.lower()}-prices.md"
                if kit in SUPPORTED_KITS
                else ("uk-ddr5-selected-kits-prices.md" if kit != "all" else "uk-ddr5-all-kits-prices.md")
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(md_bytes)))
            self.end_headers()
            self.wfile.write(md_bytes)
            return

        # Static file serving
        if path == "/" or path == "":
            self._send_file(STATIC_DIR / "index.html")
            return

        rel = path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
            self._send_json({"error": "Forbidden"}, status=403)
            return
        self._send_file(target)

    def do_POST(self) -> None:  # noqa: N802
        """Handle stateful mutations such as saving Ambiguous Description notes/resolutions."""
        parsed = urlparse(self.path)
        if parsed.path != "/api/ambiguous/resolve":
            self._send_json({"error": "Not found"}, status=404)
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > 262144:
            self._send_json({"error": "Invalid request body size"}, status=400)
            return
        try:
            raw_body = self.rfile.read(length).decode("utf-8")
            body = json.loads(raw_body)
        except Exception:
            self._send_json({"error": "Malformed JSON payload"}, status=400)
            return
        if not isinstance(body, dict):
            self._send_json({"error": "Expected JSON object"}, status=400)
            return

        source_id = str(body.get("source_id") or "").strip()
        url = str(body.get("url") or "").strip()
        if not source_id or not url:
            self._send_json({"error": "Missing source_id or url"}, status=400)
            return

        allow_sodimm = bool(body.get("allow_sodimm", False))
        mode = str(body.get("mode") or "note").strip().lower()
        note_text = str(body.get("note") or "")
        option_id = body.get("option_id")
        auto_apply = bool(body.get("auto_apply", True))

        with _cache_lock:
            entry = _cache.get(allow_sodimm) or _cache.get(False)
        if not entry:
            self._send_json({"error": "No snapshot loaded yet"}, status=404)
            return

        snap_ts, raw_data = entry
        target_key = make_resolution_key(source_id, url)
        amb_item = next(
            (
                a for a in (raw_data.get("ambiguous_listings") or [])
                if make_resolution_key(a.get("source_id"), a.get("url")) == target_key
            ),
            None,
        )
        if not amb_item:
            self._send_json({"error": "Ambiguous listing not found in active snapshot"}, status=404)
            return
        main_item = next(
            (
                it for it in (raw_data.get("listings") or [])
                if make_resolution_key(it.get("source_id"), it.get("url")) == target_key
            ),
            None,
        )

        res = save_resolution_decision(
            source_id=source_id,
            url=url,
            amb_item=amb_item,
            main_item=main_item,
            mode=mode,
            note_text=note_text,
            option_id=str(option_id) if option_id else None,
            auto_apply=auto_apply,
            db_path=RESOLUTIONS_DB_PATH,
        )
        if "error" in res:
            self._send_json(res, status=400)
            return

        updated_view = _attach_cooldown_meta(raw_data, snap_ts, time.time(), cached=True)
        self._send_json({"ok": True, "result": res, "data": updated_view})

    def _handle_sse_scan(self, allow_sodimm: bool = False) -> None:
        """Stream live multi-source scraping + timings enrichment progress over SSE."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(event: str, payload: Any) -> None:
            """Serialize and flush a single SSE event frame to the connected browser client."""
            msg = f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            self.wfile.write(msg.encode("utf-8"))
            self.wfile.flush()

        cooldown_data = get_cooldown_snapshot(allow_sodimm=allow_sodimm)
        if cooldown_data:
            try:
                emit("cooldown", {
                    "cooldown_remaining_s": cooldown_data["cooldown_remaining_s"],
                    "cooldown_seconds": SCAN_COOLDOWN_SECONDS,
                })
                emit("complete", cooldown_data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        started = time.perf_counter()
        emit("started", {
            "total_sources": len(SOURCE_REGISTRY),
            "sources": [{"source_id": sid, "name": name, "url": url} for sid, name, url, _ in SOURCE_REGISTRY],
        })

        all_listings = []
        all_ambiguous = []
        statuses = []

        try:
            with ThreadPoolExecutor(max_workers=len(SOURCE_REGISTRY)) as pool:
                futures = {}
                for entry in SOURCE_REGISTRY:
                    amb_bucket = []
                    futures[pool.submit(run_source_entry, entry, allow_sodimm, amb_bucket)] = amb_bucket
                for fut in as_completed(futures):
                    items, st = fut.result()
                    all_listings.extend(items)
                    all_ambiguous.extend(futures[fut])
                    statuses.append(st)
                    emit("source_done", {
                        "source": {
                            "source_id": st.source_id,
                            "name": st.name,
                            "url": st.url,
                            "status": st.status,
                            "count": st.count,
                            "duration_ms": st.duration_ms,
                            "error": st.error,
                        },
                        "completed": len(statuses),
                        "total_sources": len(SOURCE_REGISTRY),
                    })

            def _enrich_progress(done: int, total: int) -> None:
                """Throttle SSE progress ticks to start, end, and every 10 completed MPN lookups."""
                if done == 0 or done == total or done % 10 == 0:
                    emit("enriching_timings", {"done": done, "total": total})

            enrich_listings_timings(all_listings, progress_cb=_enrich_progress)
            enrich_listings_dimensions(all_listings)
            append_mpn_conflict_ambiguous(all_listings, all_ambiguous)

            all_listings.sort(key=lambda x: (x.price_gbp, x.cas_latency or 99))
            all_ambiguous = _dedupe_ambiguous(all_ambiguous)
            all_ambiguous.sort(key=lambda a: (a.retailer, a.price_gbp, a.title))
            kit_baselines = flag_problematic_listings(all_listings)
            statuses.sort(key=lambda s: s.name)
            payload = {
                "scanned_at": datetime.now(timezone.utc).isoformat(),
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "total_listings": len(all_listings),
                "total_ambiguous": len(all_ambiguous),
                "kit_baselines": kit_baselines,
                "cached": False,
                "cache_age_s": 0,
                "sources": [
                    {
                        "source_id": s.source_id,
                        "name": s.name,
                        "url": s.url,
                        "status": s.status,
                        "count": s.count,
                        "duration_ms": s.duration_ms,
                        "error": s.error,
                    }
                    for s in statuses
                ],
                "listings": [item.to_dict() for item in all_listings],
                "ambiguous_listings": [a.to_dict() for a in all_ambiguous],
            }
            ts = time.time()
            _update_shm_scan_diff(payload.get("listings"), ts)
            _update_shm_source_telemetry(payload.get("sources"))
            with _cache_lock:
                _cache[allow_sodimm] = (ts, payload)
            _save_shm_server_cache()
            _save_disk_snapshot(allow_sodimm, ts, payload)
            emit("complete", _attach_cooldown_meta(payload, ts, ts, cached=False))
        except (BrokenPipeError, ConnectionResetError):
            return


def _load_dotenv(env_path: Path | None = None) -> None:
    """Load key=value pairs from a local .env file without overriding existing env vars."""
    target = env_path or (BASE_DIR / ".env")
    if not target.is_file():
        return
    try:
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            if key:
                os.environ.setdefault(key, val)
    except OSError as exc:
        print(f"Warning: could not read {target}: {exc}", file=sys.stderr, flush=True)


def main() -> None:
    """CLI entrypoint: hydrate saved snapshots and start the threaded HTTP server."""
    _load_dotenv()
    parser = argparse.ArgumentParser(description="UK DDR5 RAM Kit Price Radar Server")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")), help="Port (default: 8765)")
    args = parser.parse_args()

    _load_disk_snapshots()
    server = ThreadingHTTPServer((args.host, args.port), AppHandler)
    stop_started = threading.Event()

    def _graceful_shutdown(_signum: int, _frame: Any) -> None:
        """Initiate non-blocking server.shutdown() so active requests finish before exit."""
        if not stop_started.is_set():
            stop_started.set()
            print("Shutdown signal received; draining active requests...", flush=True)
            threading.Thread(target=server.shutdown, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _graceful_shutdown)
        signal.signal(signal.SIGINT, _graceful_shutdown)

    print(f"UK DDR5 RAM Kit Price Radar running at http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        print("Server stopped cleanly", flush=True)
        sys.stdout.flush()
        sys.stderr.flush()


if __name__ == "__main__":
    main()
