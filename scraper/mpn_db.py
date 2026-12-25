"""Persistent local MPN-to-manufacturer specification URL & metadata database.

Maintains ``data/mpn_specs_db.json`` with tiered refresh policies:
  - Verified per-MPN URLs (e.g., Kingston / Patriot SKU PDF datasheets, Corsair UK / G.Skill /
    Silicon Power UK product pages, TeamGroup series/product pages, Patriot series Product Sheets,
    V-Color DB, KLEVV spec sheet) stay fresh for ``90`` days because manufacturer DDR5 SKU specs
    rarely change after release.
  - Direct UK storefront scrapes (``corsair_uk``, ``siliconpower_uk``) seed verified URLs
    immediately offline with zero extra network calls.
  - Corsair UK search lookups (``https://www.corsair.com/uk/en/search?q={MPN}``) also parse
    isolated product-card GBP prices/stock so Corsair UK direct offers appear without extra fetches.
  - Unresolved or rate-limited/WAF-blocked lookups observe a ``14``-day backoff so repeated
    scans never hammer upstream manufacturer sites (``max_live_lookups`` capped per scan).
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from bs4 import BeautifulSoup

from .dimensions import KLEVV_SPEC_URL, XPG_SERIES_REFS, _TEAMGROUP_PRODUCTS
from .http_client import DEFAULT_HEADERS, polite_get
from .models import (
    _decode_vcolor_mpn,
    decode_adata_mpn,
    decode_klevv_mpn,
    decode_patriot_mpn,
    decode_teamgroup_mpn,
    inspect_listing,
    parse_gbp_price,
)

MPN_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "mpn_specs_db.json"
TIMINGS_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "timings_cache.json"

VERIFIED_TTL_S = 90 * 86400
UNRESOLVED_BACKOFF_S = 14 * 86400

_DB_LOCK = threading.Lock()
_TEAMGROUP_SERIES_URLS: Dict[str, str] = {series: url for url, series in _TEAMGROUP_PRODUCTS}
_TEAMGROUP_FALLBACK_URL = "https://www.teamgroupinc.com/en/product-brand/memory/T-FORCE/"
_VCOLOR_DB_PAGE_URL = "https://v-color.com/pages/product-database"
_KLEVV_SERIES_PRODUCT_URLS: Dict[str, str] = {
    "FIT V": "https://www.klevv.com/ken/products_details/memory/Klevv_FITV",
    "BOLT V": "https://www.klevv.com/ken/products_details/memory/Klevv_BoltV",
    "URBANE V RGB": "https://www.klevv.com/ken/products_details/memory/Klevv_UrbaneVRGB",
    "CRAS V RGB": "https://www.klevv.com/ken/products_details/memory/Klevv_CrasVRGB",
}

_BIWIN_CATEGORY_URL = "https://www.biwintech.com/product-category/memory/"
_BIWIN_SERIES_URLS: Dict[str, str] = {
    "Black Opal DW100 RGB": "https://www.biwintech.com/product/black-opal-dw100-ddr5-rgb-memory/",
    "Black Opal HX100": "https://www.biwintech.com/product/hx100-ddr5-ram/",
    "Biwin RU200": "https://www.biwintech.com/product/ru200-ddr5/",
    "Origin Code Vortex RGB": _BIWIN_CATEGORY_URL,
}

# Patriot official desktop DDR5 series pages and V26 Q3a master Product Sheet PDFs
_PATRIOT_SERIES_REFS: Dict[str, tuple[str, Optional[str]]] = {
    "viper_venom": (
        "https://www.patriotmemory.com/en/products/viper-venom-ddr5-performance-ram",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_Sheet_Viper_Venom_V26_Q3a_b76ebb043d.pdf",
    ),
    "viper_venom_amd": (
        "https://www.patriotmemory.com/en/products/viper-venom-amd-series-ddr5-performance-ram",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_Sheet_Viper_Venom_AMD_V26_Q3a_caaa3eea09.pdf",
    ),
    "viper_elite_5": (
        "https://www.patriotmemory.com/en/products/elite5-ddr5-performance-ram",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_Sheet_Viper_Elite_5_V26_Q3a_34693629c2.pdf",
    ),
    "viper_elite_5_tuf": (
        "https://www.patriotmemory.com/en/products/tuf-gaming-elite5-ddr5-performance-ram",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Patriot_Product_Sheet_Viper_Elite_5_RGB_TUF_Gaming_Alliance_Performance_DDR_5_Memory_1d6a0e478e.pdf",
    ),
    "viper_elite_5_ultra": (
        "https://www.patriotmemory.com/en/products/elite5-ultra-ddr5-performance-ram",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_Sheet_Viper_Elite_5_Ultra_V26_Q3a_031e7854b9.pdf",
    ),
    "viper_steel_5_infinite": (
        "https://www.patriotmemory.com/en/products/viper-steel5-infinite-ddr5-performance-ram",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_Sheet_Viper_Steel_5_Infinite_V26_Q3a_7ef79619cb_84aae85eef.pdf",
    ),
    "viper_steel_5_infinite_rog": (
        "https://www.patriotmemory.com/en/products/viper-steel-5-Infinite-ddr5-rog-edition-performance-ram",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_Sheet_Viper_Steel_5_Infinite_ROG_Edition_V26_Q3a_d758e3b0cd.pdf",
    ),
    "viper_xtreme_5": (
        "https://www.patriotmemory.com/en/products/xtreme5-ddr5-performance-ram",
        None,
    ),
    "viper_xtreme_5_mpower": (
        "https://www.patriotmemory.com/en/products/msi-mpower-xtreme5-ddr5-performance-ram",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Patriot_Product_Sheet_Viper_Xtreme_5_RGB_DDR_5_MPOWER_Series_V24_Q2_068ad82a48.pdf",
    ),
    "viper_xtreme_5_ckd": (
        "https://www.patriotmemory.com/en/products/xtreme5-ckd-ddr5-performance-ram",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Xtreme5_CKD_Product_Sheet_5067757165.pdf",
    ),
    "viper_xtreme_5_aurum": (
        "https://www.patriotmemory.com/en/products/viper-xtreme-5-aurum-edition-ddr5-memory",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Aurum_Product_Sheet_Ver2_9f98e8db29.pdf",
    ),
    "signature_line": (
        "https://www.patriotmemory.com/en/products/signature-line-ddr5",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_Sheet_Signature_Line_DDR_5_V26_Q3a_c9f8704298.pdf",
    ),
    "signature_line_ckd": (
        "https://www.patriotmemory.com/en/products/signature-line-ddr5-ckd",
        None,
    ),
    "signature_line_premium": (
        "https://www.patriotmemory.com/en/products/signature-line-premium-ddr5",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_Sheet_Signature_Line_Premium_DDR_5_V26_Q3a_53d369a604.pdf",
    ),
    "signature_line_premium_ckd": (
        "https://www.patriotmemory.com/en/products/signature-line-premium-ddr5-ckd",
        "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_sheet_SLP_CKD_DDR_5_c2c9afbc3d.pdf",
    ),
}


def load_mpn_db(db_path: Path = MPN_DB_PATH) -> Dict[str, Any]:
    """Load the persisted local MPN database from disk."""
    with _DB_LOCK:
        if not db_path.exists():
            return {"version": 1, "entries": {}}
        try:
            data = json.loads(db_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                return {"version": int(data.get("version", 1)), "entries": data["entries"]}
        except Exception:
            pass
        return {"version": 1, "entries": {}}


def save_mpn_db(db: Dict[str, Any], db_path: Path = MPN_DB_PATH) -> None:
    """Atomically write ``data/mpn_specs_db.json`` to disk via a temporary sibling file."""
    with _DB_LOCK:
        try:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = db_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(db_path)
        except Exception:
            pass


def _load_timings_cache_snapshot(cache_path: Path = TIMINGS_CACHE_PATH) -> Dict[str, Any]:
    """Read ``data/timings_cache.json`` safely without importing ``scraper.timings``."""
    if not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _is_entry_fresh(entry: Optional[Dict[str, Any]], now: float) -> bool:
    """Return True while cached entry remains within its 90-day verified TTL or 14-day backoff."""
    if not isinstance(entry, dict):
        return False
    status = entry.get("status")
    if status == "verified":
        verified_at = float(entry.get("verified_at") or entry.get("checked_at") or 0.0)
        return (now - verified_at) < VERIFIED_TTL_S
    if status in ("unresolved", "blocked"):
        checked_at = float(entry.get("checked_at") or 0.0)
        return (now - checked_at) < UNRESOLVED_BACKOFF_S
    return False


def _extract_corsair_product_url(html: str, mpn: str) -> Optional[str]:
    """Extract Corsair UK ``/uk/en/p/...`` product URL matching ``mpn`` from search HTML."""
    low_mpn = re.escape(mpn.lower())
    m = re.search(rf'href="(/uk/en/p/(?:memory/)?[^"]*{low_mpn}[^"]*)"', html, flags=re.I)
    if not m:
        return None
    return f"https://www.corsair.com{m.group(1)}"


def _extract_corsair_search_offer(html: str, mpn: str) -> Optional[Dict[str, Any]]:
    """Extract Corsair UK product URL, GBP price, and stock status from search HTML."""
    found_url = _extract_corsair_product_url(html, mpn)
    if not found_url:
        return None

    offer: Dict[str, Any] = {"mfg_url": found_url}
    soup = BeautifulSoup(html, "html.parser")
    target_path = found_url.removeprefix("https://www.corsair.com").split("?")[0].lower()
    anchors = [
        a for a in soup.find_all("a", href=True)
        if a["href"].split("?")[0].lower() == target_path
    ]
    if not anchors:
        return offer

    # Workaround: Corsair's search grid lacks semantic per-card containers on older/SSR markup;
    # walk up DOM parents strictly while only a single /uk/en/p/ product link is inside, so we
    # never capture the Current price or Add-to-cart state of an adjacent grid card.
    card = anchors[0]
    cur = anchors[0].parent
    for _ in range(7):
        if not cur:
            break
        product_hrefs = {
            a["href"].split("?")[0].lower()
            for a in cur.find_all("a", href=True)
            if "/uk/en/p/" in a["href"].lower()
        }
        if len(product_hrefs) > 1:
            break
        card = cur
        cur = cur.parent

    title_candidates = [a.get_text(" ", strip=True) for a in anchors if a.get_text(" ", strip=True)]
    if title_candidates:
        offer["uk_title"] = max(title_candidates, key=len)

    card_text = card.get_text(" | ", strip=True)
    m_cur = re.search(r"Current\s+price:\s*(£\s*\d{1,4}(?:,\d{3})*(?:\.\d{1,2})?)", card_text, flags=re.I)
    price = parse_gbp_price(m_cur.group(1)) if m_cur else parse_gbp_price(card_text)
    if price:
        offer["uk_price_gbp"] = price
    m_orig = re.search(r"Original\s+price:\s*(£\s*\d{1,4}(?:,\d{3})*(?:\.\d{1,2})?)", card_text, flags=re.I)
    if m_orig:
        orig_price = parse_gbp_price(m_orig.group(1))
        if orig_price and price and orig_price > price:
            offer["uk_original_price_gbp"] = orig_price

    low_card = card_text.lower()
    if any(tok in low_card for tok in ("out of stock", "sold out", "notify me")):
        offer["uk_stock_status"] = "out_of_stock"
        offer["uk_stock_text"] = "Out of Stock"
    elif "add to cart" in low_card or "in stock" in low_card:
        offer["uk_stock_status"] = "in_stock"
        offer["uk_stock_text"] = "In Stock"
    return offer


def _extract_gskill_product_url(html: str, mpn: str) -> Optional[str]:
    """Extract G.Skill numeric ``/product/<cat>/<subcat>/<id>/<MPN>`` URL from search HTML."""
    esc = re.escape(mpn)
    m = re.search(rf'href="(/product/\d+/\d+/\d+/{esc}[^"]*)"', html, flags=re.I)
    if not m:
        return None
    return f"https://www.gskill.com{m.group(1)}"


def _extract_teamgroup_product_url(html: str, mpn: str) -> Optional[str]:
    """Extract TeamGroup ``/en/product-detail/...`` product URL matching ``mpn`` from search HTML."""
    esc = re.escape(mpn)
    m = re.search(rf'href="((?:https://www\.teamgroupinc\.com)?/en/product-detail/[^"]*{esc}[^"]*)"', html, flags=re.I)
    if not m:
        return None
    href = m.group(1)
    return href if href.startswith("http") else f"https://www.teamgroupinc.com{href}"


def _extract_patriot_sku_pdf_url(html: str, mpn: str) -> Optional[str]:
    """Match a Patriot per-SKU datasheet PDF URL (e.g. ``PVV_532_G600_C30_K_sku_sheet_*.pdf``)."""
    target = re.sub(r"[^A-Z0-9]", "", mpn.upper())
    if not target:
        return None
    for pdf_url in re.findall(r"https?://[^\s\"'<>\\]+\.pdf", html, flags=re.I):
        fname = pdf_url.rsplit("/", 1)[-1]
        m = re.match(r"^(.+?)_(?:Viper_)?(?:sku_sheets?)_", fname, flags=re.I)
        if not m:
            continue
        raw_code = re.sub(r"_\d{6}$", "", m.group(1))
        if re.sub(r"[^A-Z0-9]", "", raw_code.upper()) == target:
            return pdf_url
    return None


def _lookup_deterministic_entry(
    mpn: str,
    *,
    now: float,
    timings_cache: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Resolve offline-verifiable MPN links from manufacturer DBs and series tables."""
    up = mpn.strip().upper()

    if up.startswith("KF5"):
        cached = (timings_cache.get("mpn") or {}).get(up)
        if isinstance(cached, dict) and cached.get("source") == "Manufacturer Spec (Kingston)":
            return {
                "mpn": up,
                "brand": "Kingston",
                "mfg_url": f"https://www.kingston.com/datasheets/{up}.pdf",
                "url_kind": "datasheet",
                "source": "Kingston PDF",
                "status": "verified",
                "verified_at": now,
                "checked_at": now,
            }

    if _decode_vcolor_mpn(up):
        skus = (timings_cache.get("vcolor_db") or {}).get("skus") or {}
        if any(cand in skus for cand in (up, f"{up}-DW", f"{up}-DK", f"{up}K")):
            return {
                "mpn": up,
                "brand": "V-Color",
                "mfg_url": _VCOLOR_DB_PAGE_URL,
                "url_kind": "database",
                "source": "V-Color Product DB",
                "status": "verified",
                "verified_at": now,
                "checked_at": now,
            }

    if up.startswith("KD5"):
        kv = decode_klevv_mpn(up)
        kv_series = kv.get("series_name") if kv else None
        prod_url = _KLEVV_SERIES_PRODUCT_URLS.get(kv_series or "")
        return {
            "mpn": up,
            "brand": "Klevv",
            "mfg_url": prod_url or KLEVV_SPEC_URL,
            "url_kind": "product" if prod_url else "spec_sheet",
            "source": f"KLEVV Product ({kv_series})" if prod_url else "KLEVV Spec Matrix",
            "status": "verified",
            "verified_at": now,
            "checked_at": now,
        }

    tg = decode_teamgroup_mpn(up)
    if tg:
        series_url = _TEAMGROUP_SERIES_URLS.get(tg["series_family"], _TEAMGROUP_FALLBACK_URL)
        return {
            "mpn": up,
            "brand": "TeamGroup",
            "mfg_url": series_url,
            "url_kind": "series",
            "source": f"TeamGroup Spec ({tg['series_family']})",
            "status": "verified",
            "verified_at": now,
            "checked_at": now,
        }

    pt = decode_patriot_mpn(up)
    if pt:
        page_url, master_pdf = _PATRIOT_SERIES_REFS.get(
            pt["series_key"],
            ("https://www.patriotmemory.com/category/memory", None),
        )
        return {
            "mpn": up,
            "brand": "Patriot",
            "mfg_url": master_pdf or page_url,
            "url_kind": "series",
            "source": f"Patriot Product Sheet ({pt['series_name']})",
            "status": "verified",
            "verified_at": now,
            "checked_at": now,
        }

    ad = decode_adata_mpn(up)
    if ad and ad.get("series_key") in XPG_SERIES_REFS:
        s_name, _, pdf_url = XPG_SERIES_REFS[ad["series_key"]]
        return {
            "mpn": up,
            "brand": "ADATA XPG",
            "mfg_url": pdf_url,
            "url_kind": "datasheet",
            "source": f"XPG Datasheet ({s_name})",
            "status": "verified",
            "verified_at": now,
            "checked_at": now,
        }

    if up.startswith("OCL"):
        return {
            "mpn": up,
            "brand": "Biwin",
            "mfg_url": _BIWIN_CATEGORY_URL,
            "url_kind": "series",
            "source": "Biwin / Origin Code",
            "status": "verified",
            "verified_at": now,
            "checked_at": now,
        }

    return None


def _lookup_live_mpn_url(
    mpn: str,
    *,
    patriot_page_cache: Optional[Dict[str, Optional[str]]] = None,
    patriot_cache_lock: Optional[threading.Lock] = None,
) -> Optional[Dict[str, Any]]:
    """Query the manufacturer site once for an unseen MPN to resolve its direct page/PDF URL."""
    up = mpn.strip().upper()
    now = time.time()

    try:
        if up.startswith("KF5"):
            url = f"https://www.kingston.com/datasheets/{up}.pdf"
            resp = polite_get(url, headers=DEFAULT_HEADERS, timeout=10, max_retries=0)
            if resp.status_code == 200 and (
                "pdf" in resp.headers.get("content-type", "").lower() or resp.content.startswith(b"%PDF")
            ):
                return {
                    "mpn": up,
                    "brand": "Kingston",
                    "mfg_url": url,
                    "url_kind": "datasheet",
                    "source": "Kingston PDF",
                    "status": "verified",
                    "verified_at": now,
                    "checked_at": now,
                }
            status = "blocked" if resp.status_code in (403, 429, 503) else "unresolved"
            return {"mpn": up, "brand": "Kingston", "mfg_url": None, "status": status, "checked_at": now}

        if up.startswith("CM") and len(up) >= 10:
            search_url = f"https://www.corsair.com/uk/en/search?q={up}"
            resp = polite_get(search_url, headers=DEFAULT_HEADERS, timeout=12, max_retries=0)
            if resp.status_code == 200:
                offer = _extract_corsair_search_offer(resp.text, up)
                if offer:
                    entry = {
                        "mpn": up,
                        "brand": "Corsair",
                        "mfg_url": offer["mfg_url"],
                        "url_kind": "product",
                        "source": "Corsair UK",
                        "status": "verified",
                        "verified_at": now,
                        "checked_at": now,
                    }
                    for k in (
                        "uk_price_gbp",
                        "uk_original_price_gbp",
                        "uk_stock_status",
                        "uk_stock_text",
                        "uk_title",
                    ):
                        if k in offer:
                            entry[k] = offer[k]
                    return entry
                return {"mpn": up, "brand": "Corsair", "mfg_url": None, "status": "unresolved", "checked_at": now}
            if resp.status_code in (403, 429, 503):
                return {"mpn": up, "brand": "Corsair", "mfg_url": None, "status": "blocked", "checked_at": now}
            return None

        if up.startswith("F5-"):
            search_url = f"https://www.gskill.com/search?keywords={up}"
            resp = polite_get(search_url, headers=DEFAULT_HEADERS, timeout=12, max_retries=0)
            if resp.status_code == 200:
                found = _extract_gskill_product_url(resp.text, up)
                if found:
                    return {
                        "mpn": up,
                        "brand": "G.Skill",
                        "mfg_url": found,
                        "url_kind": "product",
                        "source": "G.Skill",
                        "status": "verified",
                        "verified_at": now,
                        "checked_at": now,
                    }
                return {"mpn": up, "brand": "G.Skill", "mfg_url": None, "status": "unresolved", "checked_at": now}
            if resp.status_code in (403, 429, 503):
                return {"mpn": up, "brand": "G.Skill", "mfg_url": None, "status": "blocked", "checked_at": now}
            return None

        tg = decode_teamgroup_mpn(up)
        if tg:
            search_url = f"https://www.teamgroupinc.com/en/search/?keyword={up}"
            resp = polite_get(search_url, headers=DEFAULT_HEADERS, timeout=10, max_retries=0)
            if resp.status_code == 200:
                found = _extract_teamgroup_product_url(resp.text, up)
                if found:
                    return {
                        "mpn": up,
                        "brand": "TeamGroup",
                        "mfg_url": found,
                        "url_kind": "product",
                        "source": "TeamGroup Product",
                        "status": "verified",
                        "verified_at": now,
                        "checked_at": now,
                    }

        pt = decode_patriot_mpn(up)
        if pt:
            page_url, _ = _PATRIOT_SERIES_REFS.get(pt["series_key"], (None, None))
            if page_url:
                html: Optional[str] = None
                cached_hit = False
                if patriot_page_cache is not None and patriot_cache_lock is not None:
                    with patriot_cache_lock:
                        if page_url in patriot_page_cache:
                            html = patriot_page_cache[page_url]
                            cached_hit = True
                if not cached_hit:
                    resp = polite_get(page_url, headers=DEFAULT_HEADERS, timeout=12, max_retries=0)
                    html = resp.text if resp.status_code == 200 else None
                    if patriot_page_cache is not None and patriot_cache_lock is not None:
                        with patriot_cache_lock:
                            patriot_page_cache[page_url] = html
                if html:
                    sku_pdf = _extract_patriot_sku_pdf_url(html, up)
                    if sku_pdf:
                        return {
                            "mpn": up,
                            "brand": "Patriot",
                            "mfg_url": sku_pdf,
                            "url_kind": "datasheet",
                            "source": "Patriot SKU PDF",
                            "status": "verified",
                            "verified_at": now,
                            "checked_at": now,
                        }
    except Exception:
        return None
    return None


def _needs_live_lookup(mpn: str) -> bool:
    """Return True for brands supporting automated live HTTP search/datasheet resolution."""
    up = mpn.strip().upper()
    return (
        up.startswith(("KF5", "CM", "F5-"))
        or decode_teamgroup_mpn(up) is not None
        or decode_patriot_mpn(up) is not None
    )


def _apply_entry_to_item(item: Any, entry: Optional[Dict[str, Any]]) -> None:
    """Attach verified ``mfg_url`` and ``mfg_url_kind`` onto dict rows or listing dataclasses."""
    if not entry or not entry.get("mfg_url"):
        return
    url = entry["mfg_url"]
    kind = entry.get("url_kind")
    if isinstance(item, dict):
        item["mfg_url"] = url
        if kind:
            item["mfg_url_kind"] = kind
    else:
        item.mfg_url = url
        if kind:
            item.mfg_url_kind = kind


def _sync_listing_metadata(entry: Dict[str, Any], item: Any) -> None:
    """Record helpful non-empty SKU specs (timings/height/series) into the local MPN DB entry."""
    is_d = isinstance(item, dict)
    tim = item.get("timings") if is_d else getattr(item, "timings", None)
    spd = item.get("speed_mt") if is_d else getattr(item, "speed_mt", None)
    h_mm = item.get("height_mm") if is_d else getattr(item, "height_mm", None)
    series = item.get("dimm_series") if is_d else getattr(item, "dimm_series", None)
    if tim and "-" in str(tim) and not entry.get("timings"):
        entry["timings"] = tim
    if spd and not entry.get("speed_mt"):
        entry["speed_mt"] = spd
    if h_mm is not None and entry.get("height_mm") is None:
        entry["height_mm"] = float(h_mm)
    if series and not entry.get("series"):
        entry["series"] = series


def _build_corsair_offer_listing(entry: Dict[str, Any], raw_mpn: str) -> Optional[Any]:
    """Convert cached/live Corsair UK GBP offer metadata into a ``RamListing`` when priced."""
    price = entry.get("uk_price_gbp")
    mfg_url = entry.get("mfg_url")
    title = entry.get("uk_title")
    if not (price and mfg_url and title):
        return None
    listing, _ = inspect_listing(
        title=title,
        retailer="Corsair UK",
        source_id="corsair_uk",
        price_gbp=float(price),
        url=mfg_url,
        mpn=raw_mpn,
        stock_status=entry.get("uk_stock_status") or "in_stock",
        stock_text=entry.get("uk_stock_text") or "In Stock",
        original_price_gbp=entry.get("uk_original_price_gbp"),
    )
    if listing:
        listing.mfg_url = mfg_url
        listing.mfg_url_kind = entry.get("url_kind") or "product"
        listing.mfg_url_source = entry.get("source") or "Corsair UK"
    return listing


def enrich_listings_mpn_urls(
    listings: Iterable[Any],
    ambiguous_listings: Optional[Iterable[Any]] = None,
    *,
    allow_network: bool = True,
    max_live_lookups: int = 12,
    force_refresh: bool = False,
    db_path: Path = MPN_DB_PATH,
    timings_cache: Optional[Dict[str, Any]] = None,
    extra_listings_out: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """Attach cached manufacturer URLs to listings and resolve up to ``max_live_lookups`` unseen MPNs."""
    all_items = [it for it in (list(listings) + list(ambiguous_listings or [])) if it]
    if not all_items:
        return {}

    now = time.time()
    db = load_mpn_db(db_path=db_path)
    entries: Dict[str, Dict[str, Any]] = db.setdefault("entries", {})
    tcache = timings_cache if timings_cache is not None else _load_timings_cache_snapshot()
    dirty = False

    pending_live: list[str] = []
    seen_pending: set[str] = set()
    existing_corsair_mpns: set[str] = set()
    for it in listings:
        sid = it.get("source_id") if isinstance(it, dict) else getattr(it, "source_id", None)
        rmpn = it.get("mpn") if isinstance(it, dict) else getattr(it, "mpn", None)
        if sid == "corsair_uk" and rmpn:
            existing_corsair_mpns.add(str(rmpn).strip().upper())

    for item in all_items:
        is_d = isinstance(item, dict)
        raw_mpn = item.get("mpn") if is_d else item.mpn
        if not raw_mpn:
            series_name = item.get("dimm_series") if is_d else getattr(item, "dimm_series", None)
            if not series_name:
                t_low = str((item.get("title") if is_d else getattr(item, "title", "")) or "").lower()
                for needle, s_lbl in (
                    ("urbane v", "URBANE V RGB"),
                    ("cras v", "CRAS V RGB"),
                    ("bolt v", "BOLT V"),
                    ("fit v", "FIT V"),
                ):
                    if needle in t_low:
                        series_name = s_lbl
                        break
            prod_url = _KLEVV_SERIES_PRODUCT_URLS.get(series_name or "")
            if prod_url:
                _apply_entry_to_item(item, {"mfg_url": prod_url, "url_kind": "product"})
            else:
                brand_val = str((item.get("brand") if is_d else getattr(item, "brand", "")) or "")
                t_low = str((item.get("title") if is_d else getattr(item, "title", "")) or "").lower()
                if brand_val.lower() == "biwin" or "origin code" in t_low or "biwin" in t_low:
                    bw_url = _BIWIN_SERIES_URLS.get(series_name or "") or _BIWIN_CATEGORY_URL
                    kind = "product" if bw_url != _BIWIN_CATEGORY_URL else "series"
                    _apply_entry_to_item(item, {"mfg_url": bw_url, "url_kind": kind})
            continue
        up = str(raw_mpn).strip().upper()
        sid = item.get("source_id") if is_d else getattr(item, "source_id", None)
        item_url = item.get("url") if is_d else getattr(item, "url", None)

        # Direct UK brand storefront scrapes already yield verified manufacturer product URLs
        seed_rules = {
            "corsair_uk": ("https://www.corsair.com/uk/en/p/memory/", "Corsair", "Corsair UK"),
            "siliconpower_uk": ("https://siliconpoweruk.com/products/", "Silicon Power", "Silicon Power UK"),
        }
        rule = seed_rules.get(sid or "")
        if rule and isinstance(item_url, str) and item_url.startswith(rule[0]):
            url_prefix, seed_brand, seed_source = rule
            del url_prefix
            prev = entries.get(up)
            item_price = item.get("price_gbp") if is_d else getattr(item, "price_gbp", None)
            item_orig = item.get("original_price_gbp") if is_d else getattr(item, "original_price_gbp", None)
            item_stock = item.get("stock_status") if is_d else getattr(item, "stock_status", None)
            item_stock_text = item.get("stock_text") if is_d else getattr(item, "stock_text", None)
            item_title = item.get("title") if is_d else getattr(item, "title", None)
            if not prev or prev.get("url_kind") != "product" or prev.get("mfg_url") != item_url or item_price != prev.get("uk_price_gbp"):
                new_entry: Dict[str, Any] = {
                    "mpn": up,
                    "brand": seed_brand,
                    "mfg_url": item_url,
                    "url_kind": "product",
                    "source": seed_source,
                    "status": "verified",
                    "verified_at": now,
                    "checked_at": now,
                }
                if item_price:
                    new_entry["uk_price_gbp"] = round(float(item_price), 2)
                if item_orig:
                    new_entry["uk_original_price_gbp"] = round(float(item_orig), 2)
                if item_stock:
                    new_entry["uk_stock_status"] = item_stock
                if item_stock_text:
                    new_entry["uk_stock_text"] = item_stock_text
                if item_title:
                    new_entry["uk_title"] = item_title
                entries[up] = new_entry
                dirty = True
            cur = entries[up]
            _sync_listing_metadata(cur, item)
            _apply_entry_to_item(item, cur)
            continue

        cur = entries.get(up)

        if not force_refresh and _is_entry_fresh(cur, now):
            if cur.get("url_kind") == "spec_sheet":
                upgraded = _lookup_deterministic_entry(up, now=now, timings_cache=tcache)
                if upgraded and upgraded.get("url_kind") in ("product", "datasheet"):
                    for k in ("timings", "speed_mt", "height_mm", "series"):
                        if cur.get(k) is not None and upgraded.get(k) is None:
                            upgraded[k] = cur[k]
                    entries[up] = upgraded
                    cur = upgraded
                    dirty = True
            _sync_listing_metadata(cur, item)
            _apply_entry_to_item(item, cur)
            live_backoff_fresh = (now - float(cur.get("live_checked_at") or 0.0)) < UNRESOLVED_BACKOFF_S
            if not (allow_network and cur.get("url_kind") == "series" and _needs_live_lookup(up) and not live_backoff_fresh):
                continue

        # Prefer direct per-MPN product URL when fresh; otherwise seed deterministic references offline
        if not cur or not force_refresh:
            seeded = _lookup_deterministic_entry(up, now=now, timings_cache=tcache)
            if seeded:
                # Only overwrite a non-product/non-datasheet entry cleanly
                if not cur or cur.get("url_kind") not in ("product", "datasheet"):
                    entries[up] = seeded
                    cur = seeded
                    dirty = True
                _sync_listing_metadata(cur, item)
                _apply_entry_to_item(item, cur)
                if cur.get("url_kind") in ("product", "datasheet") or not allow_network:
                    continue

        if allow_network and _needs_live_lookup(up) and up not in seen_pending:
            seen_pending.add(up)
            if len(pending_live) < max_live_lookups:
                pending_live.append(up)

    if allow_network and pending_live:
        patriot_page_cache: Dict[str, Optional[str]] = {}
        patriot_cache_lock = threading.Lock()
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = {
                pool.submit(
                    _lookup_live_mpn_url,
                    mpn,
                    patriot_page_cache=patriot_page_cache,
                    patriot_cache_lock=patriot_cache_lock,
                ): mpn
                for mpn in pending_live
            }
            for fut in as_completed(futs):
                mpn = futs[fut]
                try:
                    res = fut.result()
                except Exception:
                    res = None
                if res:
                    prev = entries.get(mpn)
                    # Keep working series URL rather than overwriting with unresolved search miss
                    if res.get("status") == "verified" or not (prev and prev.get("mfg_url")):
                        entries[mpn] = res
                        dirty = True
                    elif prev and prev.get("mfg_url"):
                        prev["live_checked_at"] = now
                        dirty = True
                else:
                    prev = entries.get(mpn)
                    if prev and prev.get("mfg_url"):
                        prev["live_checked_at"] = now
                        dirty = True

        for item in all_items:
            raw_mpn = item.get("mpn") if isinstance(item, dict) else item.mpn
            if not raw_mpn:
                continue
            up = str(raw_mpn).strip().upper()
            cur = entries.get(up)
            if cur:
                _sync_listing_metadata(cur, item)
                _apply_entry_to_item(item, cur)

    if extra_listings_out is not None:
        emitted: set[str] = set()
        for item in all_items:
            raw_mpn = item.get("mpn") if isinstance(item, dict) else item.mpn
            if not raw_mpn:
                continue
            up = str(raw_mpn).strip().upper()
            if up in existing_corsair_mpns or up in emitted:
                continue
            cur = entries.get(up)
            if cur and cur.get("source") == "Corsair UK":
                offer_listing = _build_corsair_offer_listing(cur, up)
                if offer_listing:
                    emitted.add(up)
                    extra_listings_out.append(offer_listing)

    if dirty:
        save_mpn_db(db, db_path=db_path)
    return db
