"""Post-scrape timing, MPN, and official manufacturer specification DB enrichment.

Quality hierarchy enforced when merging timing discoveries into :class:`RamListing`:
    4-part tuple (``30-38-38-76``, quality 3) > 3-part tuple (quality 2) > CAS-only (quality 1) > None (0).

Sources consulted (cached atomically in ``data/timings_cache.json``):
    - Retailer product pages (skipping aggregators and Shopify storefronts guarded behind ``429``).
    - Official Kingston PDF datasheets via Poppler ``pdftotext`` (``https://www.kingston.com/datasheets/{MPN}.pdf``).
    - Official V-Color SKU specification asset (``vcolor-specifications-data.js``) with truncated-SKU matching.
    - Official TeamGroup DDR5 Memory Module Decoder matrix (``CxxY`` -> full 4-part sub-timings).
    - Official KLEVV DDR5 product-detail ordering tables (``Klevv_FITV``, ``Klevv_BoltV``,
      ``Klevv_UrbaneVRGB``, ``Klevv_CrasVRGB`` -> per-SKU timings and discrepancy checks).
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from bs4 import BeautifulSoup

from .dimensions import XPG_SERIES_REFS, parse_kingston_datasheet_height
from .http_client import DEFAULT_HEADERS, polite_get
from .models import (
    RamListing,
    compute_latency_ns,
    decode_adata_mpn,
    decode_klevv_mpn,
    decode_teamgroup_mpn,
    detect_mpn_warning,
    extract_full_timings_from_text,
    extract_labeled_mpn,
    extract_mpn,
    extract_mpn_cas,
    extract_mpn_from_url,
    extract_timings,
)


CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "timings_cache.json"
_CACHE_LOCK = threading.Lock()
HEADERS = DEFAULT_HEADERS
VCOLOR_SPEC_DB_URL = "https://v-color.com/cdn/shop/t/139/assets/vcolor-specifications-data.js"
VCOLOR_PRODUCT_DB_PAGE_URL = "https://v-color.com/pages/product-database"
TEAMGROUP_DECODER_URL = "https://www.teamgroupinc.com/community/en/questions-and-answers-detail/memory-module-decoder/"
KLEVV_PRODUCT_PAGES: tuple[tuple[str, str], ...] = (
    ("https://www.klevv.com/ken/products_details/memory/Klevv_FITV", "FIT V"),
    ("https://www.klevv.com/ken/products_details/memory/Klevv_BoltV", "BOLT V"),
    ("https://www.klevv.com/ken/products_details/memory/Klevv_UrbaneVRGB", "URBANE V RGB"),
    ("https://www.klevv.com/ken/products_details/memory/Klevv_CrasVRGB", "CRAS V RGB"),
)
MFG_DB_TTL_S = 7 * 86400
VCOLOR_DB_TTL_S = MFG_DB_TTL_S
_MFG_DB_LOCK = threading.Lock()
_MFG_DB_MEM: Dict[str, Dict[str, Any]] = {}

# Verified 52 official DDR5 CxxY sub-timing codes from TeamGroup's Memory Module Decoder
# (Last Updated: June 13, 2025): https://www.teamgroupinc.com/community/en/questions-and-answers-detail/memory-module-decoder/
_DEFAULT_TEAMGROUP_CL_MAP: Dict[str, str] = {
    "C28": "28-34-34-76",
    "C28A": "28-36-36-76",
    "C30": "30-36-36-76",
    "C30A": "30-38-38-84",
    "C30B": "30-42-42-84",
    "C30C": "30-39-39-76",
    "C32": "32-36-36-76",
    "C32A": "32-39-39-84",
    "C32B": "32-39-39-76",
    "C32C": "32-42-42-84",
    "C32D": "32-36-36-84",
    "C34": "34-40-40-84",
    "C34A": "34-42-42-84",
    "C34B": "34-44-44-84",
    "C34C": "34-36-36-76",
    "C34D": "34-39-39-76",
    "C34E": "34-46-46-84",
    "C36": "36-36-36-77",
    "C36A": "36-36-36-75",
    "C36B": "36-36-36-76",
    "C36C": "36-44-44-84",
    "C36D": "36-46-46-84",
    "C36E": "36-47-47-84",
    "C36F": "36-45-45-84",
    "C36G": "36-46-46-76",
    "C36H": "36-38-38-78",
    "C38": "38-38-38-84",
    "C38A": "38-38-38-78",
    "C38B": "38-44-44-76",
    "C38C": "38-40-40-84",
    "C38D": "38-48-48-84",
    "C38E": "38-49-49-84",
    "C38F": "38-38-38-70",
    "C38G": "38-46-46-76",
    "C38H": "38-52-52-84",
    "C38J": "38-46-46-84",
    "C40": "40-40-40-77",
    "C40A": "40-40-40-80",
    "C40B": "40-40-40-84",
    "C40C": "40-40-40-76",
    "C40D": "40-39-39-77",
    "C40E": "40-52-52-84",
    "C42": "42-42-42-84",
    "C42A": "42-54-54-96",
    "C42B": "42-54-54-84",
    "C44": "44-54-54-96",
    "C46": "46-46-46-90",
    "C46A": "46-45-45-90",
    "C46B": "46-52-52-84",
    "C48": "48-48-48-96",
    "C52": "52-52-52-103",
    "C54": "54-53-53-96",
}


def _timing_quality(timings: Optional[str]) -> int:
    """Rank timing precision: 4-part=3, 3-part=2, CAS-only=1, None=0."""
    if not timings:
        return 0
    dashes = timings.count("-")
    if dashes >= 3:
        return 3
    if dashes == 2:
        return 2
    return 1


def _load_cache() -> Dict[str, Dict[str, Any]]:
    """Load persisted URL/MPN timing mappings and manufacturer DBs from ``data/timings_cache.json``."""
    keys = ("mpn", "url", "vcolor_db", "teamgroup_db", "klevv_db", "xpg_db")
    with _CACHE_LOCK:
        if not CACHE_PATH.exists():
            return {k: {} for k in keys}
        try:
            data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {k: data.get(k, {}) for k in keys}
        except Exception:
            pass
        return {k: {} for k in keys}


def _save_cache(cache: Dict[str, Dict[str, Any]]) -> None:
    """Atomically write URL/MPN timing cache to disk via a temporary sibling file."""
    with _CACHE_LOCK:
        try:
            CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = CACHE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(CACHE_PATH)
        except Exception:
            pass


def _lookup_kingston_datasheet(mpn: str, speed_mt: int, expected_cas: Optional[int]) -> Optional[dict]:
    """Fetch official Kingston PDF datasheet and extract DDR5 profile timings and module height."""
    if not mpn or not mpn.upper().startswith("KF5"):
        return None
    auth_cas = expected_cas or extract_mpn_cas(mpn)
    url = f"https://www.kingston.com/datasheets/{mpn.upper()}.pdf"
    try:
        resp = polite_get(url, headers=HEADERS, timeout=8)
        if resp.status_code != 200 or "pdf" not in (resp.headers.get("Content-Type") or "").lower():
            return None
        proc = subprocess.run(
            ["pdftotext", "-", "-"],
            input=resp.content,
            capture_output=True,
            timeout=6,
            check=False,
        )
        txt = proc.stdout.decode("utf-8", "ignore")
    except Exception:
        return None

    height_mm = parse_kingston_datasheet_height(txt)

    # Prefer line matching kit's rated speed and CAS latency (e.g. "DDR5-6000 CL30-36-36")
    pat = rf"DDR5-{speed_mt}\s+CL(\d{{2}}-\d{{2}}-\d{{2}}(?:-\d{{2,3}})?)"
    for m in re.finditer(pat, txt, flags=re.I):
        candidate = extract_full_timings_from_text(m.group(1), expected_cas=auth_cas)
        if candidate:
            cas = int(candidate.split("-")[0])
            return {
                "cas_latency": cas,
                "timings": candidate,
                "source": "Manufacturer Spec (Kingston)",
                "height_mm": height_mm,
                "height_source": "Kingston PDF" if height_mm is not None else None,
            }

    # Fallback: any valid full timing matching authoritative CL
    candidate = extract_full_timings_from_text(txt, expected_cas=auth_cas)
    if candidate:
        cas = int(candidate.split("-")[0])
        return {
            "cas_latency": cas,
            "timings": candidate,
            "source": "Manufacturer Spec (Kingston)",
            "height_mm": height_mm,
            "height_source": "Kingston PDF" if height_mm is not None else None,
        }
    if height_mm is not None:
        return {
            "cas_latency": auth_cas,
            "timings": None,
            "source": None,
            "height_mm": height_mm,
            "height_source": "Kingston PDF",
        }
    return None


def _extract_jsonld_mpn(soup: BeautifulSoup) -> Optional[str]:
    """Extract a validated DDR5 MPN from Product JSON-LD ``mpn`` / ``sku`` fields before stripping scripts."""
    def _iter_product_nodes(obj: Any):
        if isinstance(obj, list):
            for entry in obj:
                yield from _iter_product_nodes(entry)
        elif isinstance(obj, dict):
            raw_type = obj.get("@type")
            types = raw_type if isinstance(raw_type, list) else ([raw_type] if raw_type else [])
            if any(str(t).lower() == "product" for t in types):
                yield obj
            if isinstance(obj.get("@graph"), list):
                yield from _iter_product_nodes(obj["@graph"])
            if isinstance(obj.get("mainEntity"), (dict, list)):
                yield from _iter_product_nodes(obj["mainEntity"])

    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        for node in _iter_product_nodes(data):
            for field in ("mpn", "sku", "model"):
                val = node.get(field)
                if not val:
                    continue
                found = extract_mpn(str(val))
                if found:
                    return found
    return None


def _lookup_retailer_product_page(item: RamListing) -> Optional[dict]:
    """Fetch retailer product page to extract MPN and full timings.

    Workaround:
        Skips ``hotukdeals`` (external aggregator), Shop MCP storefronts (``computerorbit``,
        ``siliconpower_uk``), and ``backtotheoffice`` (Storefront GraphQL already supplies
        full Icepim specs, and direct HTML product pages return HTTP ``429``).
    """
    if not item.url or item.source_id in ("hotukdeals", "computerorbit", "siliconpower_uk", "backtotheoffice"):
        return None
    try:
        resp = polite_get(item.url, headers=HEADERS, timeout=7)
        if resp.status_code != 200:
            return None
    except Exception:
        return None

    html = resp.text
    soup = BeautifulSoup(html, "lxml")
    jsonld_mpn = _extract_jsonld_mpn(soup)
    url_mpn = extract_mpn_from_url(item.url)
    # Remove scripts/styles and related/upsell/carousel blocks so unrelated SKUs never leak into MPN extraction
    for tag in soup([
        "script",
        "style",
        "noscript",
        "svg",
        "aside",
        "footer",
        "nav",
    ]):
        tag.decompose()
    for rel in soup.select(".related, .upsell, .crosssell, [class*='related'], [class*='upsell'], [class*='crosssell']"):
        rel.decompose()
    main_el = soup.select_one("main, #maincontent, .product-info-main") or soup
    vis_text = main_el.get_text(" ", strip=True)

    discovered_mpn = (
        item.mpn
        or jsonld_mpn
        or extract_labeled_mpn(vis_text)
        or url_mpn
        or extract_mpn(vis_text)
    )
    expected_cas = extract_mpn_cas(discovered_mpn) or item.cas_latency
    full_tim = extract_full_timings_from_text(vis_text, expected_cas=expected_cas)
    cas = expected_cas

    # Fallback: check explicit CLxx-xx-xx-xx in raw HTML (e.g. Corsair Next.js JSON)
    if not full_tim:
        cl_raw = re.findall(r"\bCL([2-5]\d-[2-5]\d-[2-5]\d(?:-\d{2,3})?)\b", html, flags=re.I)
        for cand in cl_raw:
            valid = extract_full_timings_from_text(cand, expected_cas=expected_cas)
            if valid:
                full_tim = valid
                break

    if not full_tim and cas is None:
        cas_found, tim_found = extract_timings(vis_text, discovered_mpn)
        if cas_found is not None:
            cas = cas_found
        if tim_found and "-" in tim_found:
            full_tim = tim_found

    if full_tim:
        cas = int(full_tim.split("-")[0])

    if not discovered_mpn and not full_tim and cas is None:
        return None

    return {
        "mpn": discovered_mpn,
        "cas_latency": cas,
        "timings": full_tim,
        "source": "Retailer Spec" if full_tim else None,
    }


def _apply_spec(item: RamListing, spec: dict) -> None:
    """Upgrade ``item`` with MPN, verified CL-matching timings, and PDF height from ``spec``."""
    if spec.get("mpn") and not item.mpn:
        cand_mpn = str(spec["mpn"]).strip()
        # Guard against applying mismatched third-party MPNs onto Origin Storage / brand-known listings
        if item.brand == "Origin Storage" and not (
            cand_mpn.upper().endswith("-OS") or cand_mpn.upper().startswith("OM")
        ):
            cand_mpn = ""
        # Normalize corrupted slug suffixes (e.g. TeamGroup '-MEMORY-MODULE')
        clean_cand = extract_mpn(cand_mpn)
        if clean_cand and clean_cand != cand_mpn:
            cand_mpn = clean_cand
        # On Corsair UK, the canonical /p/memory/<sku>/ URL always identifies the exact SKU
        if item.source_id == "corsair_uk":
            url_mpn = extract_mpn_from_url(item.url)
            if url_mpn and cand_mpn and url_mpn.upper() != cand_mpn.upper():
                cand_mpn = url_mpn
        if cand_mpn:
            item.mpn = cand_mpn

    auth_cas = extract_mpn_cas(item.mpn)
    # Workaround: Some Kingston/retailer datasheets (e.g. KF564C32) print a secondary JEDEC/XMP
    # CL30 profile above CL32 or retailers mislabel timings; discard anything disagreeing with MPN CL.
    if auth_cas is not None and item.cas_latency is not None and item.cas_latency != auth_cas:
        item.cas_latency = auth_cas
        item.timings = f"CL{auth_cas}"
        item.timings_source = "MPN Decode"
        item.latency_ns = compute_latency_ns(item.speed_mt, auth_cas)

    new_tim = spec.get("timings")
    new_cas = spec.get("cas_latency")
    if new_tim:
        lead_cas = int(new_tim.split("-")[0])
        if auth_cas is not None and lead_cas != auth_cas:
            new_tim = None
    if new_tim and _timing_quality(new_tim) > _timing_quality(item.timings):
        item.timings = new_tim
        item.cas_latency = int(new_tim.split("-")[0])
        item.timings_source = spec.get("source") or "Retailer Spec"
        item.latency_ns = compute_latency_ns(item.speed_mt, item.cas_latency)
    elif new_cas and item.cas_latency is None and (auth_cas is None or int(new_cas) == auth_cas):
        item.cas_latency = int(new_cas)
        if not item.timings:
            item.timings = f"CL{item.cas_latency}"
            item.timings_source = "CAS Only"
        item.latency_ns = compute_latency_ns(item.speed_mt, item.cas_latency)

    if spec.get("height_mm") is not None and item.height_mm is None:
        item.height_mm = float(spec["height_mm"])
        if spec.get("height_source"):
            item.height_source = spec["height_source"]

    if item.mpn:
        item.mpn_warning = detect_mpn_warning(
            title=item.title,
            mpn=item.mpn,
            reported_speed_mt=item.speed_mt,
            reported_cas=item.cas_latency,
            reported_timings=item.timings,
            reported_capacity_gb=item.capacity_gb,
        )


def _propagate_by_mpn(listings: List[RamListing], cache: Dict[str, Dict[str, Any]]) -> None:
    """Share the highest-precision known timings across all listings sharing the same MPN."""
    best_by_mpn: Dict[str, dict] = {}
    for mpn in list(cache.get("mpn", {}).keys()):
        spec = cache["mpn"][mpn]
        auth_cas = extract_mpn_cas(mpn)
        tim = spec.get("timings")
        if tim and auth_cas is not None and int(tim.split("-")[0]) != auth_cas:
            cache["mpn"].pop(mpn, None)
            continue
        if _timing_quality(tim) >= 2 or spec.get("height_mm") is not None:
            best_by_mpn[mpn] = spec

    for item in listings:
        if not item.mpn:
            continue
        auth_cas = extract_mpn_cas(item.mpn)
        q = _timing_quality(item.timings)
        if q >= 2 and (auth_cas is None or (item.cas_latency == auth_cas)):
            prev = best_by_mpn.get(item.mpn)
            if not prev or q > _timing_quality(prev.get("timings")):
                best_by_mpn[item.mpn] = {
                    "timings": item.timings,
                    "cas_latency": item.cas_latency,
                    "source": item.timings_source or "Listing",
                    "height_mm": prev.get("height_mm") if prev else item.height_mm,
                    "height_source": prev.get("height_source") if prev else item.height_source,
                }

    for item in listings:
        if item.mpn and item.mpn in best_by_mpn:
            _apply_spec(item, best_by_mpn[item.mpn])


def enrich_listings_timings(
    listings: List[RamListing],
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> None:
    """Enrich listings with full timings from persistent cache, retailer pages, and manufacturer datasheets."""
    if not listings:
        return

    cache = _load_cache()
    url_cache = cache.setdefault("url", {})
    mpn_cache = cache.setdefault("mpn", {})

    # 1. Apply cached URL specs first, then propagate known MPN specs across listings
    for item in listings:
        if item.url in url_cache:
            _apply_spec(item, url_cache[item.url])
    _propagate_by_mpn(listings, cache)

    # 2. Gather items still missing 4-part timings and not yet cached by URL
    need_url: List[RamListing] = []
    seen_urls = set()
    for item in listings:
        missing_full = _timing_quality(item.timings) < 3
        missing_mpn = not item.mpn
        if not missing_full and not missing_mpn:
            continue
        cached = url_cache.get(item.url)
        retry_vcolor_mpn = bool(
            cached
            and not cached.get("mpn")
            and (item.brand or "").lower() == "v-color"
            and not cached.get("mpn_v2")
        )
        if item.url in seen_urls or (cached is not None and not retry_vcolor_mpn):
            continue
        if item.source_id in ("hotukdeals", "computerorbit", "siliconpower_uk", "backtotheoffice"):
            continue
        seen_urls.add(item.url)
        need_url.append(item)

    # Deduplicate by URL fetch (keep one representative item per URL)
    total_tasks = len(need_url)
    done_tasks = 0
    if progress_cb and total_tasks:
        progress_cb(0, total_tasks)

    if need_url:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = {pool.submit(_lookup_retailer_product_page, it): it for it in need_url}
            for fut in as_completed(futs):
                it = futs[fut]
                done_tasks += 1
                if progress_cb:
                    progress_cb(done_tasks, total_tasks)
                try:
                    spec = fut.result()
                except Exception:
                    spec = None
                if spec:
                    spec["mpn_v2"] = True
                    url_cache[it.url] = spec
                    _apply_spec(it, spec)
                    if it.mpn and _timing_quality(it.timings) >= 2:
                        prev = mpn_cache.get(it.mpn)
                        if not prev or _timing_quality(it.timings) > _timing_quality(prev.get("timings")):
                            mpn_cache[it.mpn] = {
                                "timings": it.timings,
                                "cas_latency": it.cas_latency,
                                "source": it.timings_source or "Retailer Spec",
                            }
                else:
                    # Mark empty negative entry so we don't re-hit endlessly inside TTL
                    url_cache[it.url] = {"mpn": it.mpn, "mpn_v2": True, "timings": None, "cas_latency": it.cas_latency}

    # Apply URL cache to any sibling listings sharing the same URL, then propagate MPNs
    for item in listings:
        if item.url in url_cache:
            _apply_spec(item, url_cache[item.url])
    _propagate_by_mpn(listings, cache)

    # 3. Manufacturer lookup (e.g. Kingston official PDF datasheets) for remaining MPNs < 3-part timings
    need_mfg: Dict[str, RamListing] = {}
    for item in listings:
        if item.mpn and _timing_quality(item.timings) < 2:
            if item.mpn not in mpn_cache and item.mpn.upper().startswith("KF5"):
                need_mfg[item.mpn] = item

    if need_mfg:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = {
                pool.submit(_lookup_kingston_datasheet, mpn, it.speed_mt, it.cas_latency): mpn
                for mpn, it in need_mfg.items()
            }
            for fut in as_completed(futs):
                mpn = futs[fut]
                try:
                    res = fut.result()
                except Exception:
                    res = None
                if res:
                    mpn_cache[mpn] = {
                        "timings": res.get("timings"),
                        "cas_latency": res.get("cas_latency"),
                        "source": res.get("source"),
                        "height_mm": res.get("height_mm"),
                        "height_source": res.get("height_source"),
                    }

    _propagate_by_mpn(listings, cache)
    enrich_vcolor_db_timings(listings, cache=cache, allow_network=True)
    enrich_teamgroup_db_timings(listings, cache=cache, allow_network=True)
    enrich_klevv_db_timings(listings, cache=cache, allow_network=True)
    enrich_xpg_db_timings(listings, cache=cache, allow_network=True)
    _save_cache(cache)


def parse_vcolor_spec_db_js(raw_js: str) -> Dict[str, Dict[str, Any]]:
    """Parse V-Color's ``vcolor-specifications-data.js`` asset into an uppercase SKU lookup map."""
    if not raw_js or "VCOLOR_SPEC_DATA=" not in raw_js:
        return {}
    try:
        idx = raw_js.index("VCOLOR_SPEC_DATA=") + len("VCOLOR_SPEC_DATA=")
        payload_str = raw_js[idx:].strip()
        if payload_str.endswith(";"):
            payload_str = payload_str[:-1].strip()
        parsed = json.loads(payload_str)
    except Exception:
        return {}

    cols = parsed.get("columns") or []
    rows = parsed.get("rows") or []
    col_idx = {name: i for i, name in enumerate(cols)}
    i_sku = col_idx.get("SKU", 0)
    i_series = col_idx.get("Product Series", 2)
    i_gen = col_idx.get("Memory Generation", 3)
    i_speed = col_idx.get("Speed (MT/s)", 6)
    i_tim = col_idx.get("Full Timings", 12)
    i_cl = col_idx.get("CAS Latency (CL)", 18)

    out: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) <= max(i_sku, i_series, i_gen, i_speed, i_tim, i_cl):
            continue
        if str(row[i_gen] or "").upper() != "DDR5":
            continue
        series = str(row[i_series] or "").strip()
        if "FILLER KIT" in series.upper():
            continue
        sku = str(row[i_sku] or "").strip().upper()
        if not sku:
            continue

        cl_m = re.search(r"CL\s*([2-6]\d)", str(row[i_cl] or ""), re.I)
        cas = int(cl_m.group(1)) if cl_m else None
        spd_m = re.search(r"\b(4\d{3}|[5-9]\d{3}|10\d{3})\b", str(row[i_speed] or ""))
        spd = int(spd_m.group(1)) if spd_m else None

        tim_candidates: list[str] = []
        for line in str(row[i_tim] or "").splitlines():
            t = extract_full_timings_from_text(line, expected_cas=cas)
            if t and t not in tim_candidates:
                tim_candidates.append(t)
        if not tim_candidates:
            t_any = extract_full_timings_from_text(str(row[i_tim] or ""), expected_cas=cas)
            if t_any:
                tim_candidates.append(t_any)

        best_tim = max(tim_candidates, key=_timing_quality) if tim_candidates else None
        if best_tim and cas is None:
            cas = int(best_tim.split("-")[0])

        out[sku] = {
            "series": series,
            "speed_mt": spd,
            "cas_latency": cas,
            "timings": best_tim,
            "all_timings": tim_candidates,
        }
    return out


def _fetch_vcolor_spec_db() -> Dict[str, Dict[str, Any]]:
    """Fetch V-Color's CDN SKU specification JS bundle (discovering renamed asset URLs on fallback)."""
    resp = polite_get(VCOLOR_SPEC_DB_URL, headers=HEADERS, timeout=12, max_retries=1)
    if resp.status_code == 200 and "VCOLOR_SPEC_DATA=" in resp.text:
        return parse_vcolor_spec_db_js(resp.text)
    page_resp = polite_get(VCOLOR_PRODUCT_DB_PAGE_URL, headers=HEADERS, timeout=12, max_retries=0)
    if page_resp.status_code == 200:
        m = re.search(r"((?:https?:)?//[^\"'\s]*vcolor-specifications-data\.js[^\"'\s]*)", page_resp.text)
        if m:
            asset_url = m.group(1)
            if asset_url.startswith("//"):
                asset_url = f"https:{asset_url}"
            r2 = polite_get(asset_url, headers=HEADERS, timeout=12, max_retries=0)
            if r2.status_code == 200:
                return parse_vcolor_spec_db_js(r2.text)
    return {}


def _get_mfg_spec_db(
    cache_key: str,
    payload_field: str,
    fetcher: Callable[[], Dict[str, Any]],
    *,
    cache: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
    allow_network: bool = True,
    default: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Load, cache (memory + timings_cache.json), and optionally refresh a manufacturer spec map."""
    now = time.time()
    with _MFG_DB_LOCK:
        mem_entry = _MFG_DB_MEM.get(cache_key)
        if (
            not force_refresh
            and mem_entry
            and mem_entry.get(payload_field)
            and (now - float(mem_entry.get("fetched_at", 0))) < MFG_DB_TTL_S
        ):
            return mem_entry[payload_field]

        local_cache = cache if cache is not None else _load_cache()
        disk_db = local_cache.get(cache_key) or {}
        if (
            not force_refresh
            and isinstance(disk_db, dict)
            and disk_db.get(payload_field)
            and (now - float(disk_db.get("fetched_at", 0))) < MFG_DB_TTL_S
        ):
            _MFG_DB_MEM[cache_key] = disk_db
            return disk_db[payload_field]

        if allow_network:
            try:
                fresh = fetcher()
                if fresh:
                    entry = {"fetched_at": now, payload_field: fresh}
                    _MFG_DB_MEM[cache_key] = entry
                    local_cache[cache_key] = entry
                    if cache is None:
                        _save_cache(local_cache)
                    return fresh
            except Exception:
                pass

        if isinstance(disk_db, dict) and disk_db.get(payload_field):
            _MFG_DB_MEM[cache_key] = disk_db
            return disk_db[payload_field]
        return dict(default) if default else {}


def get_vcolor_spec_db(
    *,
    cache: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
    allow_network: bool = True,
) -> Dict[str, Dict[str, Any]]:
    """Return cached or freshly fetched V-Color official SKU specification map."""
    return _get_mfg_spec_db(
        "vcolor_db",
        "skus",
        _fetch_vcolor_spec_db,
        cache=cache,
        force_refresh=force_refresh,
        allow_network=allow_network,
    )


def _lookup_vcolor_db_entry(mpn: Optional[str], db: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Resolve exact V-Color SKU specs, handling retailer-truncated suffixes via ``-DW``/``-DK``/``K``.

    Workaround:
        Overclockers UK listings occasionally truncate trailing V-Color package markers
        (e.g. storing ``TMXFL2460828WW`` instead of ``-DW`` / ``K``); testing standard suffixes
        recovers official datasheet timings cleanly without false negatives.
    """
    if not mpn or not db:
        return None
    u = mpn.strip().upper()
    if u in db:
        return db[u]
    if u.startswith(("TMX", "OTMX")) and "-" not in u:
        for suffix in ("-DW", "-DK", "K"):
            cand = f"{u}{suffix}"
            if cand in db:
                return db[cand]
    return None


def _append_warning(existing: Optional[str], new_msg: str) -> str:
    """Concatenate distinct warning clauses without duplicating identical messages."""
    if not existing:
        return new_msg
    if new_msg in existing:
        return existing
    return f"{existing} {new_msg}"


def _upgrade_or_flag_listing_specs(
    item: Any,
    *,
    db_tim: Optional[str],
    db_all: List[str],
    db_cas: Optional[int],
    db_spd: Optional[int],
    source_label: str,
) -> None:
    """Upgrade CAS-only/3-part timings from an official spec DB or append timing/speed conflict flags."""
    is_dict = isinstance(item, dict)
    cur_tim = item.get("timings") if is_dict else item.timings
    cur_spd = item.get("speed_mt") if is_dict else item.speed_mt
    cur_warn = item.get("mpn_warning") if is_dict else item.mpn_warning

    def _set_field(field: str, value: Any) -> None:
        """Assign an attribute uniformly on either dict snapshots or ``RamListing`` instances."""
        if is_dict:
            item[field] = value
        else:
            setattr(item, field, value)

    cur_q = _timing_quality(cur_tim)
    matching_prefix = (
        next((t for t in db_all if cur_tim and t.startswith(f"{cur_tim}-")), None)
        if cur_q == 2
        else None
    )

    if db_tim and (cur_q < 2 or matching_prefix):
        chosen_tim = matching_prefix or db_tim
        if _timing_quality(chosen_tim) > cur_q:
            new_cas = db_cas or int(chosen_tim.split("-")[0])
            new_lat = compute_latency_ns(cur_spd, new_cas)
            _set_field("timings", chosen_tim)
            _set_field("cas_latency", new_cas)
            _set_field("timings_source", source_label)
            _set_field("latency_ns", new_lat)
    elif cur_q >= 2 and db_tim and cur_tim not in db_all:
        msg = f"Timings conflict: listing states {cur_tim} while {source_label} specifies {db_tim}."
        cur_warn = _append_warning(cur_warn, msg)
        _set_field("mpn_warning", cur_warn)

    if db_spd and cur_spd and cur_spd != 4800 and db_spd != cur_spd:
        if "Speed conflict:" not in (cur_warn or ""):
            msg = f"Speed conflict: {source_label} specifies {db_spd} MT/s while listing states {cur_spd} MT/s."
            cur_warn = _append_warning(cur_warn, msg)
            _set_field("mpn_warning", cur_warn)


def enrich_vcolor_db_timings(
    listings: List[Any],
    *,
    cache: Optional[Dict[str, Any]] = None,
    db: Optional[Dict[str, Dict[str, Any]]] = None,
    allow_network: bool = True,
) -> None:
    """Enrich missing V-Color 4-part timings and flag SKU-vs-retailer timing/speed discrepancies."""
    if not listings:
        return
    spec_db = db if db is not None else get_vcolor_spec_db(cache=cache, allow_network=allow_network)
    if not spec_db:
        return

    for item in listings:
        if not item:
            continue
        is_dict = isinstance(item, dict)
        mpn = item.get("mpn") if is_dict else item.mpn
        entry = _lookup_vcolor_db_entry(mpn, spec_db)
        if not entry:
            continue

        db_tim = entry.get("timings")
        db_all = entry.get("all_timings") or ([db_tim] if db_tim else [])
        _upgrade_or_flag_listing_specs(
            item,
            db_tim=db_tim,
            db_all=db_all,
            db_cas=entry.get("cas_latency"),
            db_spd=entry.get("speed_mt"),
            source_label="V-Color DB",
        )


_TG_CL_CODE_RE = re.compile(r"\b(C\d{2}[A-Z]?)\s*:\s*(?:CL\s*)?(\d{2}-\d{2}-\d{2}-\d{2,3})\b", re.I)


def parse_teamgroup_decoder_html(html: str) -> Dict[str, str]:
    """Parse DDR5 ``CxxY: CLxx-xx-xx-xx`` mappings from TeamGroup's Memory Module Decoder page."""
    if not html:
        return {}
    soup = BeautifulSoup(html, "html.parser")
    out: Dict[str, str] = {}

    for tbl in soup.find_all("table"):
        txt = tbl.get_text("\n", strip=True)
        # Focus on the DDR5 decoder table (ignore DDR4/DDR3 tables such as C14A/C16A)
        if "DDR5" not in txt.upper() and "D5:" not in txt.upper() and "5600" not in txt:
            continue
        for code, tim in _TG_CL_CODE_RE.findall(txt):
            cl_num = int(code[1:3])
            if cl_num >= 24:
                out[code.upper()] = tim
        if out:
            return out

    # Fallback for simplified HTML fragments in tests without <table> wrappers
    for code, tim in _TG_CL_CODE_RE.findall(soup.get_text("\n", strip=True)):
        cl_num = int(code[1:3])
        if cl_num >= 28:
            out[code.upper()] = tim
    return out


def _fetch_teamgroup_decoder_db() -> Dict[str, str]:
    """Fetch TeamGroup's Memory Module Decoder Q&A page and extract ``CxxY`` -> timing mappings."""
    resp = polite_get(TEAMGROUP_DECODER_URL, headers=HEADERS, timeout=14, max_retries=1)
    if resp.status_code == 200:
        return parse_teamgroup_decoder_html(resp.text)
    return {}


def get_teamgroup_timings_db(
    *,
    cache: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
    allow_network: bool = True,
) -> Dict[str, str]:
    """Return cached or freshly fetched TeamGroup DDR5 ``CxxY`` -> full timings map."""
    return _get_mfg_spec_db(
        "teamgroup_db",
        "codes",
        _fetch_teamgroup_decoder_db,
        cache=cache,
        force_refresh=force_refresh,
        allow_network=allow_network,
        default=_DEFAULT_TEAMGROUP_CL_MAP,
    )


def enrich_teamgroup_db_timings(
    listings: List[Any],
    *,
    cache: Optional[Dict[str, Any]] = None,
    db: Optional[Dict[str, str]] = None,
    allow_network: bool = True,
) -> None:
    """Resolve TeamGroup ``CxxY`` sub-timings from MPN and flag retailer-vs-decoder discrepancies."""
    if not listings:
        return
    codes_db = db if db is not None else get_teamgroup_timings_db(cache=cache, allow_network=allow_network)
    if not codes_db:
        return

    for item in listings:
        if not item:
            continue
        is_dict = isinstance(item, dict)
        mpn = item.get("mpn") if is_dict else item.mpn
        tg = decode_teamgroup_mpn(mpn)
        if not tg:
            continue
        cl_code = tg.get("cl_code")
        db_tim = codes_db.get(cl_code) if cl_code else None
        _upgrade_or_flag_listing_specs(
            item,
            db_tim=db_tim,
            db_all=[db_tim] if db_tim else [],
            db_cas=tg.get("cas_latency"),
            db_spd=tg.get("speed_mt"),
            source_label="TeamGroup Decoder",
        )


# Offline curated fallback for verified KLEVV (series, kit_config, speed_mt, cas_latency) -> timings
_DEFAULT_KLEVV_SERIES_TIMINGS: Dict[tuple[str, str, int, int], str] = {
    ("FIT V", "1x16GB", 5600, 30): "30-36-36-88",
    ("FIT V", "2x8GB", 5600, 30): "30-36-36-88",
    ("FIT V", "2x16GB", 5600, 30): "30-36-36-88",
    ("FIT V", "1x16GB", 6000, 28): "28-36-36-76",
    ("FIT V", "2x16GB", 6000, 28): "28-36-36-76",
    ("FIT V", "1x16GB", 6000, 30): "30-36-36-76",
    ("FIT V", "2x8GB", 6000, 30): "30-36-36-76",
    ("FIT V", "2x16GB", 6000, 30): "30-36-36-76",
    ("FIT V", "2x16GB", 6400, 30): "30-38-38-78",
    ("FIT V", "2x16GB", 6400, 32): "32-38-38-78",
    ("BOLT V", "2x16GB", 6000, 28): "28-36-36-76",
    ("BOLT V", "2x16GB", 6000, 30): "30-36-36-76",
    ("BOLT V", "2x24GB", 6000, 30): "30-36-36-76",
    ("BOLT V", "2x32GB", 6000, 30): "30-36-36-76",
    ("BOLT V", "2x16GB", 6400, 30): "30-38-38-78",
    ("BOLT V", "2x16GB", 6400, 32): "32-38-38-78",
    ("BOLT V", "2x24GB", 6400, 32): "32-38-38-78",
    ("BOLT V", "2x32GB", 6400, 32): "32-38-38-78",
    ("URBANE V RGB", "2x16GB", 6000, 28): "28-36-36-76",
    ("URBANE V RGB", "2x16GB", 6000, 30): "30-36-36-76",
    ("URBANE V RGB", "2x24GB", 6000, 30): "30-36-36-76",
    ("URBANE V RGB", "2x32GB", 6000, 30): "30-36-36-76",
    ("URBANE V RGB", "2x16GB", 6400, 30): "30-38-38-78",
    ("URBANE V RGB", "2x16GB", 6400, 32): "32-38-38-78",
    ("CRAS V RGB", "2x16GB", 6000, 28): "28-36-36-76",
    ("CRAS V RGB", "2x24GB", 6000, 28): "28-36-36-76",
    ("CRAS V RGB", "2x16GB", 6000, 30): "30-36-36-76",
    ("CRAS V RGB", "2x24GB", 6000, 30): "30-36-36-76",
    ("CRAS V RGB", "2x32GB", 6000, 30): "30-36-36-76",
    ("CRAS V RGB", "2x64GB", 6000, 32): "32-44-44-76",
    ("CRAS V RGB", "2x16GB", 6400, 30): "30-38-38-78",
    ("CRAS V RGB", "2x16GB", 6400, 32): "32-38-38-78",
    ("CRAS V RGB", "2x24GB", 6400, 32): "32-38-38-78",
    ("CRAS V RGB", "2x32GB", 6400, 32): "32-38-38-78",
    ("CRAS V RGB", "2x64GB", 6400, 34): "34-46-46-78",
    ("CRAS V RGB", "2x16GB", 7200, 34): "34-44-44-84",
}

_KLEVV_TITLE_SERIES = (
    ("urbane v", "URBANE V RGB"),
    ("cras v", "CRAS V RGB"),
    ("bolt v", "BOLT V"),
    ("fit v", "FIT V"),
)


def parse_klevv_product_html(html: str, default_series: str = "") -> Dict[str, Dict[str, Any]]:
    """Parse KLEVV ``/ken/products_details/memory/Klevv_*`` ordering tables into ``MPN -> specs``."""
    if not html:
        return {}
    soup = BeautifulSoup(html, "lxml")
    skus: Dict[str, Dict[str, Any]] = {}
    for tbl in soup.find_all("table"):
        if "kd5" not in tbl.get_text().lower():
            continue
        cur_spd: Optional[int] = None
        cur_cap: Optional[str] = None
        cur_tim: Optional[str] = None
        for tr in tbl.find_all("tr"):
            cells = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in tr.find_all(["th", "td"])]
            if not cells:
                continue
            mpn: Optional[str] = None
            for cell in cells:
                mm = re.search(r"(KD5[A-Z0-9]+-\s*[A-Z0-9]+)", cell, flags=re.I)
                if mm:
                    mpn = re.sub(r"\s+", "", mm.group(1)).upper()
                ms = re.search(r"\b(\d{4,5})\s*MT/s\b", cell, flags=re.I)
                if ms:
                    cur_spd = int(ms.group(1))
                mc = re.search(r"(\d+)\s*GBx(\d)", cell, flags=re.I)
                if mc:
                    cur_cap = f"{mc.group(2)}x{mc.group(1)}GB"
                mt = extract_full_timings_from_text(cell)
                if mt:
                    cur_tim = mt
            if mpn and cur_tim:
                cas = int(cur_tim.split("-")[0])
                skus[mpn] = {
                    "speed_mt": cur_spd,
                    "timings": cur_tim,
                    "all_timings": [cur_tim],
                    "cas_latency": cas,
                    "series": default_series,
                    "kit_config": cur_cap,
                }
    return skus


def _fetch_klevv_spec_db() -> Dict[str, Dict[str, Any]]:
    """Fetch KLEVV product detail pages concurrently and return combined ``KD5...`` SKU specs."""
    merged: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = {
            pool.submit(polite_get, url, headers=HEADERS, timeout=14, max_retries=1): series
            for url, series in KLEVV_PRODUCT_PAGES
        }
        for fut in as_completed(futs):
            series = futs[fut]
            try:
                resp = fut.result()
                if resp.status_code == 200 and resp.text:
                    merged.update(parse_klevv_product_html(resp.text, default_series=series))
            except Exception:
                continue
    return merged


def get_klevv_spec_db(
    *,
    cache: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
    allow_network: bool = True,
) -> Dict[str, Dict[str, Any]]:
    """Return cached or freshly fetched KLEVV official SKU timings map."""
    return _get_mfg_spec_db(
        "klevv_db",
        "skus",
        _fetch_klevv_spec_db,
        cache=cache,
        force_refresh=force_refresh,
        allow_network=allow_network,
    )


def enrich_klevv_db_timings(
    listings: List[Any],
    *,
    cache: Optional[Dict[str, Any]] = None,
    db: Optional[Dict[str, Dict[str, Any]]] = None,
    allow_network: bool = True,
) -> None:
    """Enrich KLEVV missing 4-part timings from official SKU tables and flag timing/MPN conflicts."""
    if not listings:
        return
    spec_db = db if db is not None else get_klevv_spec_db(cache=cache, allow_network=allow_network)
    series_index: Dict[tuple[str, str, int, int], str] = dict(_DEFAULT_KLEVV_SERIES_TIMINGS)
    if spec_db:
        for entry in spec_db.values():
            if not isinstance(entry, dict):
                continue
            s_key = (
                entry.get("series") or "",
                entry.get("kit_config") or "",
                int(entry.get("speed_mt") or 0),
                int(entry.get("cas_latency") or 0),
            )
            if all(s_key) and entry.get("timings"):
                series_index[s_key] = entry["timings"]

    for item in listings:
        if not item:
            continue
        is_dict = isinstance(item, dict)
        title = (item.get("title") if is_dict else item.title) or ""
        mpn = item.get("mpn") if is_dict else item.mpn
        brand = item.get("brand") if is_dict else item.brand
        kit_cfg = item.get("kit_config") if is_dict else item.kit_config
        spd = item.get("speed_mt") if is_dict else item.speed_mt
        cas = item.get("cas_latency") if is_dict else item.cas_latency
        series = item.get("dimm_series") if is_dict else item.dimm_series

        kv = decode_klevv_mpn(mpn)
        low_title = title.lower()
        is_klevv = (
            kv is not None
            or (brand or "").lower() == "klevv"
            or "klevv" in low_title
            or any(n in low_title for n, _ in _KLEVV_TITLE_SERIES)
        )
        if not is_klevv:
            continue

        entry = spec_db.get(mpn.strip().upper()) if (mpn and spec_db) else None
        if entry:
            _upgrade_or_flag_listing_specs(
                item,
                db_tim=entry.get("timings"),
                db_all=entry.get("all_timings") or ([entry["timings"]] if entry.get("timings") else []),
                db_cas=entry.get("cas_latency") or (kv["cas_latency"] if kv else None),
                db_spd=entry.get("speed_mt") or (kv["speed_mt"] if kv else None),
                source_label="KLEVV Spec",
            )
            continue

        # Workaround: When a retailer (e.g. Computer Orbit) omits the KD5 MPN on a KLEVV listing,
        # resolve the single unambiguous timing tuple shared across (series, kit, speed, CL).
        resolved_series = series or (kv["series_name"] if kv else None)
        if not resolved_series:
            for needle, s_name in _KLEVV_TITLE_SERIES:
                if needle in low_title:
                    resolved_series = s_name
                    break
        if resolved_series and kit_cfg and spd and cas:
            fb_tim = series_index.get((resolved_series, kit_cfg, int(spd), int(cas)))
            if fb_tim:
                _upgrade_or_flag_listing_specs(
                    item,
                    db_tim=fb_tim,
                    db_all=[fb_tim],
                    db_cas=int(cas),
                    db_spd=int(spd),
                    source_label="KLEVV Spec",
                )


def parse_xpg_datasheet_pdf_text(txt: str, series_name: str = "") -> Dict[str, Dict[str, Any]]:
    """Extract per-MPN DDR5 speed & timing triplets from an official XPG PDF datasheet."""
    skus: Dict[str, Dict[str, Any]] = {}
    if not txt:
        return skus
    mpn_row_re = re.compile(r"\b(AX5(?:VU|U|S)\d{4}[A-Z0-9]+)[-\s]([A-Z0-9]{4,14})\b", re.I)
    for line in txt.splitlines():
        mm = mpn_row_re.search(line)
        if not mm:
            continue
        mpn = f"{mm.group(1).upper()}-{mm.group(2).upper()}"
        prefix = line[: mm.start()]
        ad = decode_adata_mpn(mpn)
        expected_cas = ad["cas_latency"] if ad else None
        timings = extract_full_timings_from_text(prefix, expected_cas=expected_cas)
        if not timings:
            timings = extract_full_timings_from_text(line, expected_cas=expected_cas)
        if not timings:
            continue
        cas = int(timings.split("-")[0])
        spd = ad["speed_mt"] if ad else None
        if spd is None:
            sm = re.search(r"\b([4-9],?\d{3}|10,?000)\b", prefix)
            if sm:
                spd = int(sm.group(1).replace(",", ""))
        skus[mpn] = {
            "timings": timings,
            "cas_latency": cas,
            "speed_mt": spd,
            "series": series_name or (ad["series_name"] if ad else ""),
        }
    return skus


def _fetch_xpg_spec_db() -> Dict[str, Dict[str, Any]]:
    """Fetch official XPG DDR5 datasheet PDFs and merge per-SKU timing entries."""
    merged: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = {
            pool.submit(polite_get, pdf_url, headers=HEADERS, timeout=14, max_retries=1): s_name
            for s_name, _, pdf_url in XPG_SERIES_REFS.values()
        }
        for fut in as_completed(futs):
            s_name = futs[fut]
            try:
                resp = fut.result()
                if resp.status_code != 200 or (
                    "pdf" not in (resp.headers.get("Content-Type") or "").lower()
                    and not resp.content.startswith(b"%PDF")
                ):
                    continue
                proc = subprocess.run(
                    ["pdftotext", "-", "-"],
                    input=resp.content,
                    capture_output=True,
                    timeout=8,
                    check=False,
                )
                txt = proc.stdout.decode("utf-8", "ignore")
                merged.update(parse_xpg_datasheet_pdf_text(txt, series_name=s_name))
            except Exception:
                continue
    return merged


def get_xpg_spec_db(
    *,
    cache: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
    allow_network: bool = True,
) -> Dict[str, Dict[str, Any]]:
    """Return cached or freshly parsed XPG official PDF datasheet timings map."""
    return _get_mfg_spec_db(
        "xpg_db",
        "skus",
        _fetch_xpg_spec_db,
        cache=cache,
        force_refresh=force_refresh,
        allow_network=allow_network,
    )


def enrich_xpg_db_timings(
    listings: List[Any],
    *,
    cache: Optional[Dict[str, Any]] = None,
    db: Optional[Dict[str, Dict[str, Any]]] = None,
    allow_network: bool = True,
) -> None:
    """Enrich ADATA XPG listings with official datasheet timings and MPN discrepancy warnings."""
    if not listings:
        return
    spec_db = db if db is not None else get_xpg_spec_db(cache=cache, allow_network=allow_network)
    if not spec_db:
        return

    for item in listings:
        if not item:
            continue
        is_dict = isinstance(item, dict)
        mpn = item.get("mpn") if is_dict else item.mpn
        if not mpn:
            continue
        up = str(mpn).strip().upper()
        entry = spec_db.get(up)
        if not entry:
            continue
        ad = decode_adata_mpn(up)
        _upgrade_or_flag_listing_specs(
            item,
            db_tim=entry.get("timings"),
            db_all=[entry["timings"]] if entry.get("timings") else [],
            db_cas=entry.get("cas_latency") or (ad["cas_latency"] if ad else None),
            db_spd=entry.get("speed_mt") or (ad["speed_mt"] if ad else None),
            source_label="XPG Datasheet",
        )
