"""UK hardware retailer scrapers, deal-feed parsers, Shop MCP adapters, and orchestrator.

Each of the 12 registered sources queries polite per-host HTTP endpoints (or official
APIs for eBay UK, Shopify Storefront GraphQL for Back to the Office, and anonymous
Shop MCP for strict 429-protected Shopify stores), normalizes prices to GBP inc. VAT,
and funnels results through :func:`_record_item` so valid DDR5 kits populate
``listings`` while malformed/conflicting descriptions populate ``ambiguous_listings``.
"""

from __future__ import annotations

import base64
import html as _html
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Dict, Any, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .dimensions import enrich_listings_dimensions
from .http_client import DEFAULT_HEADERS, polite_get, polite_post
from .shm_cache import shm_load_json, shm_save_json
from .mpn_db import enrich_listings_mpn_urls
from .models import (
    AmbiguousListing,
    RamListing,
    VENDOR_CONTACTS,
    clean_text,
    extract_brand,
    extract_labeled_mpn,
    extract_mpn,
    extract_mpn_from_url,
    extract_profile,
    extract_timings,
    flag_problematic_listings,
    inspect_listing,
    parse_gbp_price,
)
from .timings import enrich_listings_timings


class MissingCredentialsError(RuntimeError):
    """Raised when an official API source requires environment credentials."""


@dataclass
class SourceStatus:
    """Execution telemetry and health summary for one UK listing source."""

    source_id: str
    name: str
    url: str
    status: str  # ok | error | empty
    count: int
    duration_ms: int
    error: Optional[str] = None


def _now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _fetch(url: str, timeout: int = 12) -> requests.Response:
    """Execute a rate-limited HTTP GET and raise for non-2xx responses."""
    resp = polite_get(url, headers=DEFAULT_HEADERS, timeout=timeout)
    resp.raise_for_status()
    return resp


def _fetch_many(urls: List[str], timeout: int = 12, max_workers: int = 3) -> Dict[str, requests.Response]:
    """Fetch multiple URLs for a single retailer politely under per-host limits."""
    out: Dict[str, requests.Response] = {}
    if not urls:
        return out
    with ThreadPoolExecutor(max_workers=min(max_workers, len(urls))) as pool:
        futs = {pool.submit(_fetch, u, timeout): u for u in urls}
        for fut in as_completed(futs):
            u = futs[fut]
            try:
                out[u] = fut.result()
            except Exception:
                continue
    return out


def _dedupe_listings(items: List[RamListing]) -> List[RamListing]:
    """Deduplicate identical offers per source/MPN/speed/price, keeping richer timing/sale rows."""
    seen: Dict[tuple, RamListing] = {}
    for item in items:
        key = (
            item.source_id,
            item.retailer.lower(),
            item.kit_config,
            item.mpn or re.sub(r"[^a-z0-9]", "", item.title.lower())[:50],
            item.speed_mt,
            item.price_gbp,
        )
        existing = seen.get(key)
        if not existing:
            seen[key] = item
        else:
            # Prefer item with timings, sale badge, or in_stock
            if (item.is_short_term_sale and not existing.is_short_term_sale) or (
                item.cas_latency and not existing.cas_latency
            ):
                seen[key] = item
    return list(seen.values())


def _dedupe_ambiguous(items: List[AmbiguousListing]) -> List[AmbiguousListing]:
    """Deduplicate ambiguous descriptions by source, canonical URL, and normalized title."""
    seen: Dict[tuple, AmbiguousListing] = {}
    for item in items:
        key = (
            item.source_id,
            item.url.split("#")[0],
            re.sub(r"[^a-z0-9]", "", item.title.lower())[:50],
        )
        if key not in seen:
            seen[key] = item
    return list(seen.values())


def _record_item(
    results: List[RamListing],
    ambiguous_out: Optional[List[AmbiguousListing]],
    **kwargs: Any,
) -> None:
    """Parse candidate offer and route it to ``results`` and/or ``ambiguous_out``."""
    listing, amb = inspect_listing(**kwargs)
    if listing:
        results.append(listing)
    if amb and ambiguous_out is not None:
        ambiguous_out.append(amb)


def append_mpn_conflict_ambiguous(
    listings: List[RamListing],
    ambiguous_out: List[AmbiguousListing],
) -> None:
    """Add AmbiguousListing entries for post-scrape backfilled MPN-vs-retailer spec conflicts."""
    existing_keys = {(a.source_id, a.url.split("#")[0]) for a in ambiguous_out}
    for item in listings:
        if not item.mpn or not item.mpn_warning:
            continue
        if not any(
            k in item.mpn_warning for k in ("Speed conflict:", "Timings conflict:", "CAS conflict:", "Capacity conflict:")
        ):
            continue
        key = (item.source_id, item.url.split("#")[0])
        if key in existing_keys:
            continue
        existing_keys.add(key)
        contact = VENDOR_CONTACTS.get(item.source_id, {})
        ambiguous_out.append(
            AmbiguousListing(
                title=item.title,
                retailer=item.retailer,
                source_id=item.source_id,
                price_gbp=item.price_gbp,
                url=item.url,
                issue_type="MPN / Title Mismatch",
                issue_summary=item.mpn_warning,
                issue_details=f"Title states '{item.title}' alongside backfilled MPN '{item.mpn}'.",
                suggested_fix=(
                    f"Verify the manufacturer SKU '{item.mpn}' speed rating and align the retailer listing title/spec speed."
                ),
                detected_kits=(item.kit_config,),
                speed_mt=item.speed_mt,
                mpn=item.mpn,
                brand=item.brand,
                stock_status=item.stock_status,
                stock_text=item.stock_text,
                scraped_at=item.scraped_at,
                vendor_email=contact.get("email"),
                vendor_contact_url=contact.get("contact_url"),
                vendor_contact_method=contact.get("method") or "",
            )
        )


# ---------------------------------------------------------------------------
# 1. Scan.co.uk (All DDR5 desktop speeds 4800-9600+, Today Only & kit capacities)
# ---------------------------------------------------------------------------
def scrape_scan(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape Scan.co.uk DDR5 desktop categories, Today Only deals, and capacity/speed searches."""
    url_specs = [
        ("https://www.scan.co.uk/todayonly", True),
        ("https://www.scan.co.uk/shop/computer-hardware/memory-ram/all-ddr5-desktop-memory", False),
        ("https://www.scan.co.uk/search?q=16gb+2x8gb+ddr5", False),
        ("https://www.scan.co.uk/search?q=24gb+1x24gb+ddr5", False),
        ("https://www.scan.co.uk/search?q=32gb+1x32gb+ddr5", False),
        ("https://www.scan.co.uk/search?q=32gb+2x16gb+ddr5", False),
        ("https://www.scan.co.uk/search?q=ddr5+4800", False),
        ("https://www.scan.co.uk/search?q=ddr5+7200", False),
        ("https://www.scan.co.uk/search?q=ddr5+8000", False),
        ("https://www.scan.co.uk/search?q=48gb+2x24gb+ddr5", False),
        ("https://www.scan.co.uk/search?q=64gb+2x32gb+ddr5", False),
        ("https://www.scan.co.uk/search?q=128gb+2x64gb+ddr5", False),
    ]
    results: List[RamListing] = []
    now = _now_iso()
    responses = _fetch_many([u for u, _ in url_specs], timeout=12)

    for page_url, is_today_only in url_specs:
        resp = responses.get(page_url)
        if not resp:
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        for li in soup.select("li.product"):
            raw_price = li.get("data-price")
            try:
                price = float(raw_price) if raw_price else 999999.0
            except ValueError:
                price = 999999.0
            if price >= 90000 or price <= 15:
                continue

            desc = li.get("data-description") or ""
            full_text = li.get_text(" ", strip=True)
            a_tag = li.select_one("a[href*='/products/']") or li.select_one("a[href]")
            href = a_tag.get("href", "") if a_tag else ""
            if not href:
                continue
            item_url = urljoin("https://www.scan.co.uk", href.split("#")[0])

            title = clean_text(desc or (a_tag.get_text(" ", strip=True) if a_tag else ""))
            if not title:
                continue

            try:
                disc = float(li.get("data-discount") or 0.0)
            except ValueError:
                disc = 0.0
            orig_price = round(price + disc, 2) if disc > 0 else None

            was_m = re.search(r"Was:\s*£\s*(\d+(?:,\d{3})*(?:\.\d{2})?)", full_text, re.I)
            if was_m and not orig_price:
                orig_val = float(was_m.group(1).replace(",", ""))
                if orig_val > price:
                    orig_price = orig_val
                    disc = round(orig_val - price, 2)

            low = full_text.lower()
            if "in stock" in low:
                stock_status, stock_text = "in_stock", "In Stock"
            elif "pre order" in low or "pre-order" in low or "due" in low:
                stock_status, stock_text = "preorder", "Pre-Order"
            elif "notify me" in low or "out of stock" in low:
                stock_status, stock_text = "out_of_stock", "Out of Stock"
            else:
                stock_status, stock_text = "in_stock", "Available"

            img_el = li.select_one("img")
            img_url = img_el.get("data-src") or img_el.get("src") if img_el else None

            sale_badge = "Today Only Deal" if is_today_only else None
            _record_item(
                results,
                ambiguous_out,
                title=title,
                retailer="Scan UK",
                source_id="scan",
                price_gbp=price,
                url=item_url,
                extra_text=full_text,
                stock_status=stock_status,
                stock_text=stock_text,
                original_price_gbp=orig_price,
                discount_gbp=disc if disc > 0 else None,
                is_short_term_sale=is_today_only or disc > 0,
                sale_badge=sale_badge,
                shipping_note="Next-day UK delivery available",
                image_url=img_url,
                scraped_at=now,
                allow_sodimm=allow_sodimm,
            )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 2. Overclockers UK (All DDR5 RAM categories + JEDEC/OC speed & capacity searches)
# ---------------------------------------------------------------------------
def scrape_overclockers(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape Overclockers UK DDR5 product tiles, converting ex-VAT tracking metadata cleanly."""
    urls = [
        "https://www.overclockers.co.uk/pc-components/ram-computer-memory/ddr5-ram",
        "https://www.overclockers.co.uk/pc-components/ram-computer-memory/ddr5-ram?page=2",
        "https://www.overclockers.co.uk/pc-components/ram-computer-memory/ddr5-ram/6000-mhz-ddr5-ram",
        "https://www.overclockers.co.uk/pc-components/ram-computer-memory/ddr5-ram/5600-mhz-ddr5-ram",
        "https://www.overclockers.co.uk/pc-components/ram-computer-memory/ddr5-ram/6200-mhz-ddr5-ram",
        "https://www.overclockers.co.uk/search?q=ddr5+4800",
        "https://www.overclockers.co.uk/search?q=ddr5+7200",
        "https://www.overclockers.co.uk/search?q=ddr5+8000",
        "https://www.overclockers.co.uk/search?q=ddr5+16gb",
        "https://www.overclockers.co.uk/search?q=ddr5+24gb",
        "https://www.overclockers.co.uk/search?q=ddr5+32gb",
        "https://www.overclockers.co.uk/search?q=ddr5+48gb",
        "https://www.overclockers.co.uk/search?q=ddr5+64gb",
        "https://www.overclockers.co.uk/search?q=ddr5+128gb",
    ]
    results: List[RamListing] = []
    now = _now_iso()
    responses = _fetch_many(urls, timeout=12)

    for page_url in urls:
        resp = responses.get(page_url)
        if not resp:
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        for tile in soup.select("[data-tracking-product-tile]"):
            try:
                meta = json.loads(tile.get("data-tracking-product-tile", "{}"))
            except Exception:
                meta = {}
            title = meta.get("item_name") or ""
            full_text = tile.get_text(" ", strip=True)
            if not title:
                continue

            # Visible prices are Incl. VAT (tracking JSON price is ex-VAT)
            reduced_m = re.search(
                r"Price reduced from\s*£\s*(\d+(?:,\d{3})*(?:\.\d{2})?)\s*to\s*£\s*(\d+(?:,\d{3})*(?:\.\d{2})?)",
                full_text,
                re.I,
            )
            orig_price = None
            price = None
            if reduced_m:
                orig_price = float(reduced_m.group(1).replace(",", ""))
                price = float(reduced_m.group(2).replace(",", ""))
            else:
                # Find visible £ price near Incl. VAT
                m_inc = re.search(r"£\s*(\d+(?:,\d{3})*(?:\.\d{2})?)\s*Incl\.?\s*VAT", full_text, re.I)
                if m_inc:
                    price = float(m_inc.group(1).replace(",", ""))
                elif meta.get("price"):
                    price = round(float(meta["price"]) * 1.2, 2)

            if not price or price <= 15:
                continue

            if not orig_price and meta.get("discount"):
                disc_ex = float(meta["discount"])
                if disc_ex > 0:
                    orig_price = round(price + disc_ex * 1.2, 2)

            a_tag = tile.select_one("a[href*='.html']") or tile.select_one("a[href]")
            href = a_tag.get("href", "") if a_tag else ""
            item_url = urljoin("https://www.overclockers.co.uk", href) if href else page_url

            raw_stock = (meta.get("stock_status") or "").lower()
            low = full_text.lower()
            if raw_stock == "in_stock" or "in stock" in low:
                stock_status, stock_text = "in_stock", "In Stock"
            elif "pre" in raw_stock or "pre-order" in low or "eta" in low:
                stock_status, stock_text = "preorder", "Pre-Order"
            else:
                stock_status, stock_text = "out_of_stock", "Out of Stock"

            save_m = re.search(r"Save\s+(\d+%)", full_text, re.I)
            is_sale = bool(reduced_m or save_m or (orig_price and orig_price > price))
            sale_badge = f"Save {save_m.group(1)}" if save_m else None

            img_el = tile.select_one("img")
            img_url = img_el.get("src") or img_el.get("data-src") if img_el else None

            _record_item(
                results,
                ambiguous_out,
                title=title,
                retailer="Overclockers UK",
                source_id="overclockers",
                price_gbp=price,
                url=item_url,
                extra_text=full_text,
                stock_status=stock_status,
                stock_text=stock_text,
                original_price_gbp=orig_price,
                is_short_term_sale=is_sale,
                sale_badge=sale_badge,
                image_url=img_url,
                scraped_at=now,
                allow_sodimm=allow_sodimm,
            )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 3. Box.co.uk
# ---------------------------------------------------------------------------
def scrape_box(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape Box.co.uk DDR5 listings while filtering monthly finance figures out of prices."""
    urls = [
        "https://www.box.co.uk/ddr5-ram",
        "https://www.box.co.uk/ddr5-ram?q=16gb",
        "https://www.box.co.uk/ddr5-ram?q=24gb",
        "https://www.box.co.uk/ddr5-ram?q=32gb",
        "https://www.box.co.uk/ddr5-ram?q=32gb&page=2",
        "https://www.box.co.uk/ddr5-ram?q=48gb",
        "https://www.box.co.uk/ddr5-ram?q=64gb",
        "https://www.box.co.uk/ddr5-ram?q=128gb",
        "https://www.box.co.uk/ddr5-ram?q=4800",
        "https://www.box.co.uk/ddr5-ram?q=6000",
        "https://www.box.co.uk/ddr5-ram?q=7200",
    ]
    results: List[RamListing] = []
    now = _now_iso()
    responses = _fetch_many(urls, timeout=12)

    for page_url in urls:
        resp = responses.get(page_url)
        if not resp:
            continue
        soup = BeautifulSoup(resp.text, "lxml")

        # Product title anchors have class line-clamp-3 or sit inside product cards
        seen_hrefs = set()
        for a in soup.find_all("a", href=True):
            title = clean_text(a.get_text(" ", strip=True))
            href = a.get("href", "")
            if len(title) < 20 or "ddr5" not in title.lower():
                continue
            if href in seen_hrefs or href.startswith("#") or "javascript:" in href:
                continue

            # Walk up to product card container containing price
            card = a
            card_text = ""
            for _ in range(5):
                if not card.parent:
                    break
                card = card.parent
                t = card.get_text(" | ", strip=True)
                if "£" in t and ("In stock" in t or "Out of stock" in t or "Delivery" in t or "Add to basket" in t):
                    card_text = t
                    break
            if not card_text or len(card_text) > 2000:
                continue

            seen_hrefs.add(href)
            # Extract prices (avoid monthly finance amounts like "£30.13/Month" or "3 interest-free payments of £...")
            cleaned_for_price = re.sub(r"(?:From just|payments of)\s*£[\d,\.]+(?:/Month)?", "", card_text, flags=re.I)
            cleaned_for_price = re.sub(r"Total amount payable\s*£[\d,\.]+", "", cleaned_for_price, flags=re.I)
            prices = [float(x.replace(",", "")) for x in re.findall(r"£\s*(\d+(?:,\d{3})*(?:\.\d{2})?)", cleaned_for_price)]
            prices = [p for p in prices if 25.0 <= p <= 8000.0]
            if not prices:
                continue

            price = min(prices)
            orig_price = max(prices) if len(prices) > 1 and max(prices) > price * 1.01 else None

            low = card_text.lower()
            if "out of stock" in low or "sold out" in low:
                stock_status, stock_text = "out_of_stock", "Out of Stock"
            elif "pre-order" in low or "pre order" in low:
                stock_status, stock_text = "preorder", "Pre-Order"
            else:
                stock_status, stock_text = "in_stock", "In Stock"

            deliv_m = re.search(r"Delivery from\s*\|\s*([A-Za-z0-9\s]+)", card_text)
            shipping_note = f"Delivery from {deliv_m.group(1).strip()}" if deliv_m else None

            img_el = card.select_one("img")
            img_url = img_el.get("src") or img_el.get("data-src") if img_el else None

            item_url = urljoin("https://www.box.co.uk", href)
            box_mpn = extract_labeled_mpn(card_text) or extract_mpn(title) or extract_mpn_from_url(item_url)
            _record_item(
                results,
                ambiguous_out,
                title=title,
                retailer="Box.co.uk",
                source_id="box",
                price_gbp=price,
                url=item_url,
                extra_text=card_text,
                mpn=box_mpn,
                stock_status=stock_status,
                stock_text=stock_text,
                original_price_gbp=orig_price,
                is_short_term_sale=bool(orig_price and orig_price > price),
                shipping_note=shipping_note,
                image_url=img_url,
                scraped_at=now,
                allow_sodimm=allow_sodimm,
            )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 4. AWD-IT
# ---------------------------------------------------------------------------
def scrape_awdit(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape AWD-IT Magento catalogsearch pages for inc-VAT DDR5 kit prices."""
    urls = [
        "https://www.awd-it.co.uk/catalogsearch/result/?q=16gb+2x8gb+ddr5",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=16gb+1x16gb+ddr5",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=24gb+1x24gb+ddr5",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=32gb+1x32gb+ddr5",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=32gb+ddr5",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=32gb+2x16gb+ddr5+6000",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=ddr5+4800",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=ddr5+7200",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=48gb+2x24gb+ddr5",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=64gb+2x32gb+ddr5",
        "https://www.awd-it.co.uk/catalogsearch/result/?q=128gb+2x64gb+ddr5",
    ]
    results: List[RamListing] = []
    now = _now_iso()
    responses = _fetch_many(urls, timeout=12)

    for page_url in urls:
        resp = responses.get(page_url)
        if not resp:
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        for li in soup.select("li.product-item"):
            a = li.select_one("a.product-item-link")
            if not a:
                continue
            title = clean_text(a.get_text(" ", strip=True))
            href = a.get("href", "")
            full_text = li.get_text(" ", strip=True)

            # Magento shows inc-VAT first, ex-VAT second; or special-price + old-price
            inc_el = li.select_one(".special-price .price, .price-including-tax .price, span[data-price-type='finalPrice'] .price, .price")
            price = parse_gbp_price(inc_el.get_text()) if inc_el else parse_gbp_price(full_text)
            if not price:
                continue

            old_el = li.select_one(".old-price .price-including-tax .price, .old-price .price")
            orig_price = parse_gbp_price(old_el.get_text()) if old_el else None
            if orig_price and orig_price <= price:
                orig_price = None

            low = full_text.lower()
            if "out of stock" in low:
                stock_status, stock_text = "out_of_stock", "Out of Stock"
            elif "pre" in low and "order" in low:
                stock_status, stock_text = "preorder", "Pre-Order"
            else:
                stock_status, stock_text = "in_stock", "In Stock"

            img_el = li.select_one("img.product-image-photo") or li.select_one("img")
            img_url = img_el.get("src") if img_el else None

            item_url = href or page_url
            awdit_mpn = extract_labeled_mpn(full_text) or extract_mpn(title) or extract_mpn_from_url(item_url)
            _record_item(
                results,
                ambiguous_out,
                title=title,
                retailer="AWD-IT",
                source_id="awdit",
                price_gbp=price,
                url=item_url,
                extra_text=full_text,
                mpn=awdit_mpn,
                stock_status=stock_status,
                stock_text=stock_text,
                original_price_gbp=orig_price,
                is_short_term_sale=bool(orig_price and orig_price > price),
                image_url=img_url,
                scraped_at=now,
                allow_sodimm=allow_sodimm,
            )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 5. Novatech
# ---------------------------------------------------------------------------
def scrape_novatech(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape Novatech DDR5 desktop category and speed-filtered pages."""
    urls = [
        "https://www.novatech.co.uk/products/components/memory-pc/ddr5memory/",
        "https://www.novatech.co.uk/products/components/memory-pc/ddr5memory/?page=2",
        "https://www.novatech.co.uk/products/components/memory-pc/ddr5memory/ddr5pc5-480006000mhz/",
        "https://www.novatech.co.uk/products/components/memory-pc/ddr5memory/ddr5pc5-448005600mhz/",
        "https://www.novatech.co.uk/products/components/memory-pc/ddr5memory/ddr5pc5-512006400mhz/",
    ]
    results: List[RamListing] = []
    now = _now_iso()
    responses = _fetch_many(urls, timeout=12)

    for page_url in urls:
        resp = responses.get(page_url)
        if not resp:
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        seen = set()
        for a in soup.find_all("a", href=re.compile(r"/products/.+\.html")):
            raw_title = clean_text(a.get_text(" ", strip=True))
            # Carousel cards wrap stock/delivery/price inside the <a> text; strip trailing metadata cleanly.
            title = re.sub(
                r"\s+(?:Ordered Upon Request|In Stock|Out of Stock|Free\s*Delivery|£\d).*$",
                "",
                raw_title,
                flags=re.I,
            ).strip()
            href = a.get("href", "")
            if len(title) < 15 or href in seen:
                continue
            card = a
            card_text = ""
            for _ in range(5):
                if not card.parent:
                    break
                card = card.parent
                t = card.get_text(" | ", strip=True)
                if "inc vat" in t.lower() and "£" in t:
                    card_text = t
                    break
            if not card_text or len(card_text) > 1500:
                continue
            seen.add(href)

            # Main price sits just before "inc vat", while delivery has "Next Day Delivery"
            price_m = re.search(r"£\s*(\d+(?:,\d{3})*(?:\.\d{2})?)\s*\|\s*inc\s*vat", card_text, re.I)
            if not price_m:
                continue
            price = float(price_m.group(1).replace(",", ""))

            deliv_m = re.search(r"(£[\d.]+\s*Next Day Delivery|Free\s*Delivery)", card_text, re.I)
            shipping_note = deliv_m.group(1) if deliv_m else None

            low = card_text.lower()
            if "in stock" in low:
                stock_status, stock_text = "in_stock", "In Stock"
            elif "ordered upon request" in low:
                stock_status, stock_text = "preorder", "Ordered Upon Request"
            elif "out of stock" in low:
                stock_status, stock_text = "out_of_stock", "Out of Stock"
            else:
                stock_status, stock_text = "in_stock", "Available"

            img_el = card.select_one("img")
            img_url = urljoin("https://www.novatech.co.uk", img_el["src"]) if img_el and img_el.get("src") else None
            url_sku = href.rstrip("/").rsplit("/", 1)[-1].removesuffix(".html").upper()

            _record_item(
                results,
                ambiguous_out,
                title=title,
                retailer="Novatech",
                source_id="novatech",
                price_gbp=price,
                url=urljoin("https://www.novatech.co.uk", href),
                extra_text=clean_text(f"{card_text} {url_sku}"),
                stock_status=stock_status,
                stock_text=stock_text,
                shipping_note=shipping_note,
                image_url=img_url,
                scraped_at=now,
                allow_sodimm=allow_sodimm,
            )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 6. Amazon UK
# ---------------------------------------------------------------------------
def scrape_amazon_uk(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape Amazon UK search results in the PC memory category including Limited Time Deals."""
    urls = [
        "https://www.amazon.co.uk/s?k=16GB+2x8GB+DDR5&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=16GB+1x16GB+DDR5&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=24GB+1x24GB+DDR5&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=32GB+1x32GB+DDR5&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=32GB+2x16GB+DDR5&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=32GB+2x16GB+DDR5+6000&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=32GB+2x16GB+DDR5+4800+5200&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=DDR5+7200+8000+2x16GB&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=48GB+2x24GB+DDR5&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=64GB+2x32GB+DDR5&rh=n%3A430511031",
        "https://www.amazon.co.uk/s?k=128GB+2x64GB+DDR5&rh=n%3A430511031",
    ]
    results: List[RamListing] = []
    now = _now_iso()
    responses = _fetch_many(urls, timeout=12)

    for page_url in urls:
        resp = responses.get(page_url)
        if not resp:
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        for card in soup.select("div[data-component-type='s-search-result']"):
            asin = card.get("data-asin") or ""
            h2 = card.select_one("h2")
            if not h2:
                continue
            title = clean_text(h2.get_text(" ", strip=True))
            a_tag = card.select_one("h2 a") or card.select_one("a.a-link-normal[href*='/dp/']")
            href = a_tag.get("href", "") if a_tag else ""
            if asin:
                item_url = f"https://www.amazon.co.uk/dp/{asin}"
            elif href:
                item_url = urljoin("https://www.amazon.co.uk", href.split("?")[0])
            else:
                continue

            price_el = card.select_one("span.a-price:not(.a-text-price) span.a-offscreen")
            price = parse_gbp_price(price_el.get_text()) if price_el else None
            if not price:
                continue

            rrp_el = card.select_one("span.a-price.a-text-price span.a-offscreen")
            orig_price = parse_gbp_price(rrp_el.get_text()) if rrp_el else None
            if orig_price and orig_price <= price:
                orig_price = None

            full_text = card.get_text(" ", strip=True)
            low = full_text.lower()
            is_ltd_deal = "limited time deal" in low or "deal" in low and "%" in low
            badge_el = card.select_one("span.a-badge-text")
            badge_txt = clean_text(badge_el.get_text()) if badge_el else ""
            sale_badge = badge_txt if ("deal" in badge_txt.lower() or "save" in badge_txt.lower()) else None

            if "temporarily out of stock" in low or "currently unavailable" in low:
                stock_status, stock_text = "out_of_stock", "Out of Stock"
            else:
                stock_status, stock_text = "in_stock", "In Stock"

            shipping_note = "Prime Delivery" if "prime" in low or card.select_one("i.a-icon-prime") else "UK Delivery"
            img_el = card.select_one("img.s-image")
            img_url = img_el.get("src") if img_el else None

            _record_item(
                results,
                ambiguous_out,
                title=title,
                retailer="Amazon UK",
                source_id="amazon_uk",
                price_gbp=price,
                url=item_url,
                extra_text=full_text,
                stock_status=stock_status,
                stock_text=stock_text,
                original_price_gbp=orig_price,
                is_short_term_sale=is_ltd_deal or bool(orig_price and orig_price > price),
                sale_badge=sale_badge,
                shipping_note=shipping_note,
                image_url=img_url,
                scraped_at=now,
                allow_sodimm=allow_sodimm,
            )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 7. Corsair UK Official Store
# ---------------------------------------------------------------------------
def scrape_corsair_uk(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape Corsair UK official store category & capacity facets via JSON-LD + DOM sale pricing.

    Workaround:
        Corsair UK server-rendered ``?filter=...&page=2`` URLs echo identical page-1 items,
        so we scrape ``/c/memory/ddr5-ram`` alongside single-page capacity facets instead.
    """
    urls = [
        "https://www.corsair.com/uk/en/c/memory/ddr5-ram",
        "https://www.corsair.com/uk/en/c/memory?filter=formatted_capacities%3A16GB%20(1x16GB)",
        "https://www.corsair.com/uk/en/c/memory?filter=formatted_capacities%3A24GB%20(1x24GB)",
        "https://www.corsair.com/uk/en/c/memory?filter=formatted_capacities%3A32GB%20(1x32GB)",
        "https://www.corsair.com/uk/en/c/memory?filter=formatted_capacities%3A16GB%20(2x8GB)",
        "https://www.corsair.com/uk/en/c/memory?filter=formatted_capacities%3A32GB%20(2x16GB)",
        "https://www.corsair.com/uk/en/c/memory?filter=formatted_capacities%3A48GB%20(2x24GB)",
        "https://www.corsair.com/uk/en/c/memory?filter=formatted_capacities%3A64GB%20(2x32GB)",
        "https://www.corsair.com/uk/en/c/memory?filter=formatted_capacities%3A128GB%20(2x64GB)",
    ]
    results: List[RamListing] = []
    now = _now_iso()
    responses = _fetch_many(urls, timeout=14)

    for url in urls:
        resp = responses.get(url)
        if not resp:
            continue

        soup = BeautifulSoup(resp.text, "lxml")

        # Map product URLs from DOM using explicit "Current price: £X - Original price: £Y"
        dom_prices: Dict[str, tuple[float, Optional[float]]] = {}
        for a in soup.select("a[href*='/uk/en/p/memory/']"):
            card = a
            for _ in range(4):
                if not card.parent:
                    break
                card = card.parent
                t = card.get_text(" ", strip=True)
                if "Current price:" in t or "£" in t:
                    cur_m = re.search(r"Current price:\s*£\s*(\d+(?:,\d{3})*(?:\.\d{2})?)", t, re.I)
                    orig_m = re.search(r"Original price:\s*£\s*(\d+(?:,\d{3})*(?:\.\d{2})?)", t, re.I)
                    if cur_m:
                        cur = float(cur_m.group(1).replace(",", ""))
                        orig = float(orig_m.group(1).replace(",", "")) if orig_m else None
                        if orig and orig <= cur:
                            orig = None
                        dom_prices[urljoin("https://www.corsair.com", a["href"])] = (cur, orig)
                    break

        for ld in soup.find_all("script", type="application/ld+json"):
            if "ItemList" not in (ld.string or ""):
                continue
            try:
                data = json.loads(ld.string)
            except Exception:
                continue
            for entry in data.get("itemListElement", []):
                prod = entry.get("item", {})
                title = prod.get("name") or ""
                prod_url = prod.get("url") or url
                offers = prod.get("offers") or {}
                if isinstance(offers, list) and offers:
                    offers = offers[0]
                price_raw = offers.get("price")
                try:
                    price = float(price_raw) if price_raw else None
                except ValueError:
                    price = None
                orig_price = None
                if prod_url in dom_prices:
                    dom_cur, dom_orig = dom_prices[prod_url]
                    price = dom_cur
                    orig_price = dom_orig
                if not price or price <= 25:
                    continue

                avail = str(offers.get("availability", "")).lower()
                if "outofstock" in avail:
                    stock_status, stock_text = "out_of_stock", "Out of Stock"
                else:
                    stock_status, stock_text = "in_stock", "In Stock"

                imgs = prod.get("image") or []
                img_url = imgs[0] if isinstance(imgs, list) and imgs else (imgs if isinstance(imgs, str) else None)
                raw_sku = str(prod.get("sku") or prod.get("mpn") or "").strip()
                mpn = extract_mpn_from_url(prod_url) or extract_mpn(raw_sku) or (raw_sku or None)

                _record_item(
                    results,
                    ambiguous_out,
                    title=title,
                    retailer="Corsair UK",
                    source_id="corsair_uk",
                    price_gbp=price,
                    url=prod_url,
                    extra_text=f"{title} {mpn or ''}",
                    mpn=mpn,
                    stock_status=stock_status,
                    stock_text=stock_text,
                    original_price_gbp=orig_price,
                    is_short_term_sale=bool(orig_price and orig_price > price),
                    shipping_note="Direct UK Store",
                    image_url=img_url,
                    scraped_at=now,
                    allow_sodimm=allow_sodimm,
                )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 8. MemoryC (UK GBP Listings)
# ---------------------------------------------------------------------------
def scrape_memoryc(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape MemoryC UK GBP inc-VAT prices (handles split integer/pence price nodes)."""
    urls = [
        "https://www.memoryc.com/products/search/?q=ddr5+16gb+2x8gb",
        "https://www.memoryc.com/products/search/?q=ddr5+16gb+1x16gb",
        "https://www.memoryc.com/products/search/?q=ddr5+24gb+1x24gb",
        "https://www.memoryc.com/products/search/?q=ddr5+32gb+1x32gb",
        "https://www.memoryc.com/products/search/?q=ddr5+32gb+2x16gb",
        "https://www.memoryc.com/products/search/?q=ddr5+32gb+2x16gb+4800",
        "https://www.memoryc.com/products/search/?q=ddr5+32gb+2x16gb+6000",
        "https://www.memoryc.com/products/search/?q=ddr5+7200",
        "https://www.memoryc.com/products/search/?q=ddr5+48gb+2x24gb",
        "https://www.memoryc.com/products/search/?q=ddr5+64gb+2x32gb",
        "https://www.memoryc.com/products/search/?q=ddr5+128gb+2x64gb",
    ]
    results: List[RamListing] = []
    now = _now_iso()
    responses = _fetch_many(urls, timeout=12)

    for page_url in urls:
        resp = responses.get(page_url)
        if not resp:
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        seen_hrefs = set()
        for a in soup.select("a[href$='.html']"):
            title = clean_text(a.get_text(" ", strip=True))
            href = a.get("href", "")
            if len(title) < 15 or "ddr5" not in title.lower() or href in seen_hrefs:
                continue
            card = a
            card_text = ""
            for _ in range(5):
                if not card.parent:
                    break
                card = card.parent
                t = card.get_text(" | ", strip=True)
                if "£" in t and ("incl. vat" in t.lower() or "in stock" in t.lower() or "buy" in t.lower()):
                    card_text = t
                    break
            if not card_text or len(card_text) > 1500:
                continue
            seen_hrefs.add(href)

            # MemoryC renders integer and pence in adjacent elements: "£611 | 14 | incl. VAT"
            m_price = re.search(r"£\s*(\d+(?:,\d{3})*)\s*(?:\|\s*|\.)(\d{2})\s*(?:\|\s*)?incl", card_text, re.I)
            if m_price:
                price = float(f"{m_price.group(1).replace(',', '')}.{m_price.group(2)}")
            else:
                price = parse_gbp_price(card_text)
            if not price:
                continue

            low = card_text.lower()
            if "out of stock" in low:
                stock_status, stock_text = "out_of_stock", "Out of Stock"
            elif "pre" in low and "order" in low:
                stock_status, stock_text = "preorder", "Pre-Order"
            else:
                stock_status, stock_text = "in_stock", "In Stock"

            item_url = urljoin("https://www.memoryc.com", href)
            img_el = card.select_one("img")
            img_url = img_el.get("src") or img_el.get("data-src") if img_el else None

            _record_item(
                results,
                ambiguous_out,
                title=title,
                retailer="MemoryC UK",
                source_id="memoryc",
                price_gbp=price,
                url=item_url,
                extra_text=card_text,
                stock_status=stock_status,
                stock_text=stock_text,
                image_url=img_url,
                scraped_at=now,
                allow_sodimm=allow_sodimm,
            )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 9. HotUKDeals (Short-term sales, flash deals, voucher codes across UK)
# ---------------------------------------------------------------------------
def scrape_hotukdeals(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape active non-expired UK DDR5 deal threads and promo vouchers from HotUKDeals."""
    urls = [
        "https://www.hotukdeals.com/search?q=ddr5+16gb",
        "https://www.hotukdeals.com/search?q=ddr5+32gb",
        "https://www.hotukdeals.com/search?q=ddr5+48gb",
        "https://www.hotukdeals.com/search?q=ddr5+64gb",
        "https://www.hotukdeals.com/search?q=ddr5+128gb",
        "https://www.hotukdeals.com/search?q=ddr5+6000",
        "https://www.hotukdeals.com/search?q=ddr5+7200",
        "https://www.hotukdeals.com/search?q=ddr5+4800",
    ]
    results: List[RamListing] = []
    now = _now_iso()
    responses = _fetch_many(urls, timeout=12)

    for page_url in urls:
        resp = responses.get(page_url)
        if not resp:
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        for el in soup.select("[data-vue3]"):
            raw = el.get("data-vue3", "")
            if "ThreadMainListItemNormalizer" not in raw:
                continue
            try:
                thread = json.loads(raw).get("props", {}).get("thread", {})
            except Exception:
                continue

            if thread.get("isExpired") or thread.get("isGone"):
                continue

            title = thread.get("title") or ""
            price = thread.get("price")
            if not title or not isinstance(price, (int, float)) or price < 25 or price > 8000:
                continue

            next_best = thread.get("nextBestPrice")
            orig_price = float(next_best) if isinstance(next_best, (int, float)) and next_best > price else None
            voucher = (thread.get("voucherCode") or "").strip() or None
            merchant = (thread.get("merchant") or {}).get("merchantName") or "UK Retailer"
            temp = thread.get("temperature") or 0
            deal_url = thread.get("shareableLink") or f"https://www.hotukdeals.com/deals/{thread.get('titleSlug', '')}-{thread.get('threadId', '')}"

            badge = f"HotUKDeals ({int(temp)}°)"
            if voucher:
                badge = f"Promo Code: {voucher}"

            img_info = thread.get("mainImage") or {}
            img_url = None
            if img_info.get("path") and img_info.get("name"):
                ext = img_info.get("ext") or "jpg"
                img_url = f"https://images.hotukdeals.com/{img_info['path']}/{img_info['name']}.{ext}"

            _record_item(
                results,
                ambiguous_out,
                title=title,
                retailer=f"{merchant} (via HotUKDeals)",
                source_id="hotukdeals",
                price_gbp=float(price),
                url=deal_url,
                extra_text=f"{title} {thread.get('listCardDescription') or ''}",
                stock_status="in_stock",
                stock_text="Active Deal",
                original_price_gbp=orig_price,
                is_short_term_sale=True,
                sale_badge=badge,
                voucher_code=voucher,
                shipping_note="Community verified UK deal",
                image_url=img_url,
                scraped_at=now,
                allow_sodimm=allow_sodimm,
            )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 10. eBay UK (Official Browse API — New & Used, excluding For Parts/Spares)
# ---------------------------------------------------------------------------
_EBAY_ALLOWED_CONDITION_IDS = {"1000", "1500", "2000", "2500", "3000"}
_EBAY_CONDITION_LABELS = {
    "1000": "New",
    "1500": "Open Box",
    "2000": "Refurbished",
    "2500": "Refurbished",
    "3000": "Used",
}
EBAY_DAILY_CALL_LIMIT = 5000
EBAY_QUOTA_PATH = Path(__file__).resolve().parent.parent / "data" / "ebay_quota.json"
_ebay_quota_lock = threading.Lock()
_ebay_ram_cache_lock = threading.Lock()
_ebay_item_cache: Dict[str, tuple[float, Dict[str, Any]]] = {}
_ebay_search_cache: Dict[bool, tuple[float, List[RamListing], List[AmbiguousListing]]] = {}
_ebay_cache_ttl_minutes: float = 15.0
_EBAY_ITEM_CACHE_MAX = 500


def _save_ebay_shm_cache() -> None:
    """Persist eBay RAM caches and TTL to volatile ``/dev/shm`` across restarts."""
    with _ebay_ram_cache_lock:
        payload = {
            "ttl_minutes": _ebay_cache_ttl_minutes,
            "items": {
                iid: {"ts": ts, "detail": detail}
                for iid, (ts, detail) in _ebay_item_cache.items()
            },
            "searches": {
                ("1" if sodimm else "0"): {
                    "ts": ts,
                    "listings": [asdict(x) for x in listings],
                    "ambiguous": [asdict(a) for a in ambs],
                }
                for sodimm, (ts, listings, ambs) in _ebay_search_cache.items()
            },
        }
    shm_save_json("ebay_ram_cache.json", payload)


def _load_ebay_shm_cache() -> None:
    """Hydrate eBay RAM caches from volatile ``/dev/shm`` on module startup."""
    raw = shm_load_json("ebay_ram_cache.json")
    if not raw:
        return
    with _ebay_ram_cache_lock:
        global _ebay_cache_ttl_minutes
        try:
            if "ttl_minutes" in raw:
                _ebay_cache_ttl_minutes = max(0.0, min(1440.0, float(raw["ttl_minutes"])))
        except (TypeError, ValueError):
            pass
        if isinstance(raw.get("items"), dict):
            for iid, entry in raw["items"].items():
                if isinstance(entry, dict) and "ts" in entry and isinstance(entry.get("detail"), dict):
                    _ebay_item_cache[str(iid)] = (float(entry["ts"]), entry["detail"])
        if isinstance(raw.get("searches"), dict):
            for key, entry in raw["searches"].items():
                if not isinstance(entry, dict) or "ts" not in entry:
                    continue
                sodimm = key == "1"
                try:
                    listings = [RamListing(**r) for r in (entry.get("listings") or []) if isinstance(r, dict)]
                    ambs = [AmbiguousListing(**a) for a in (entry.get("ambiguous") or []) if isinstance(a, dict)]
                    _ebay_search_cache[sodimm] = (float(entry["ts"]), listings, ambs)
                except Exception:
                    continue


_load_ebay_shm_cache()


def get_ebay_cache_ttl_minutes() -> float:
    """Return the minimum RAM cache retention window (in minutes) for eBay UK results."""
    with _ebay_ram_cache_lock:
        return _ebay_cache_ttl_minutes


def set_ebay_cache_ttl_minutes(minutes: float) -> float:
    """Set the minimum RAM cache retention window (in minutes, clamped 0–1440) for eBay UK results."""
    clamped = max(0.0, min(1440.0, float(minutes)))
    with _ebay_ram_cache_lock:
        global _ebay_cache_ttl_minutes
        _ebay_cache_ttl_minutes = clamped
    _save_ebay_shm_cache()
    return clamped


def _utc_today_str() -> str:
    """Return today's UTC date as YYYY-MM-DD for eBay daily quota tracking."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _format_ebay_quota(today: str, calls: int) -> Dict[str, Any]:
    """Build normalized eBay API daily quota status dictionary."""
    safe_calls = max(0, int(calls))
    return {
        "date": today,
        "calls_today": safe_calls,
        "daily_limit": EBAY_DAILY_CALL_LIMIT,
        "remaining": max(0, EBAY_DAILY_CALL_LIMIT - safe_calls),
        "pct_used": round((safe_calls / EBAY_DAILY_CALL_LIMIT) * 100.0, 2),
    }


def get_ebay_quota_status() -> Dict[str, Any]:
    """Read today's local eBay Browse API call counter without modifying disk."""
    today = _utc_today_str()
    with _ebay_quota_lock:
        if EBAY_QUOTA_PATH.exists():
            try:
                raw = json.loads(EBAY_QUOTA_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("date") == today:
                    return _format_ebay_quota(today, int(raw.get("calls_today", 0)))
            except Exception:
                pass
    return _format_ebay_quota(today, 0)


def _record_ebay_api_calls(count: int = 1) -> Dict[str, Any]:
    """Atomically increment today's local eBay API call count in ``data/ebay_quota.json``."""
    delta = max(0, int(count))
    today = _utc_today_str()
    with _ebay_quota_lock:
        calls = 0
        if EBAY_QUOTA_PATH.exists():
            try:
                raw = json.loads(EBAY_QUOTA_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("date") == today:
                    calls = max(0, int(raw.get("calls_today", 0)))
            except Exception:
                calls = 0
        calls += delta
        try:
            EBAY_QUOTA_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = EBAY_QUOTA_PATH.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"date": today, "calls_today": calls, "daily_limit": EBAY_DAILY_CALL_LIMIT}),
                encoding="utf-8",
            )
            tmp.replace(EBAY_QUOTA_PATH)
        except Exception:
            pass
        return _format_ebay_quota(today, calls)


def _get_ebay_access_token(client_id: str, client_secret: str) -> str:
    """Exchange eBay client credentials for an OAuth2 application bearer token."""
    creds = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
    resp = requests.post(
        "https://api.ebay.com/identity/v1/oauth2/token",
        headers={
            "Authorization": f"Basic {creds}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data={
            "grant_type": "client_credentials",
            "scope": "https://api.ebay.com/oauth/api_scope",
        },
        timeout=12,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def _strip_ebay_html(raw_html: str) -> str:
    """Convert eBay seller HTML description to compact plain text."""
    if not raw_html:
        return ""
    text = BeautifulSoup(raw_html, "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", _html.unescape(text)).strip()[:3000]


def _fetch_ebay_item_details(
    item_id: str,
    headers: Dict[str, str],
    ttl_seconds: float,
) -> tuple[Dict[str, Any], int]:
    """Fetch and RAM-cache eBay Browse ``getItem`` description, Item Specifics, and MPN."""
    now_ts = time.time()
    if ttl_seconds > 0:
        with _ebay_ram_cache_lock:
            cached = _ebay_item_cache.get(item_id)
            if cached and (now_ts - cached[0]) < ttl_seconds:
                return cached[1], 0

    try:
        resp = polite_get(
            f"https://api.ebay.com/buy/browse/v1/item/{item_id}",
            headers=headers,
            timeout=12,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return {}, 1

    aspects_parts: List[str] = []
    aspects_list: List[Dict[str, str]] = []
    aspect_mpn = ""
    aspect_brand = ""
    for asp in payload.get("localizedAspects") or []:
        if not isinstance(asp, dict):
            continue
        aname = str(asp.get("name") or "").strip()
        aval = str(asp.get("value") or "").strip()
        if not aname or not aval:
            continue
        aspects_parts.append(f"{aname}: {aval}")
        aspects_list.append({"name": aname, "value": aval})
        low_name = aname.lower()
        if low_name == "mpn" and not aspect_mpn:
            aspect_mpn = aval
        elif low_name == "brand" and not aspect_brand:
            aspect_brand = aval

    detail = {
        "mpn": str(payload.get("mpn") or aspect_mpn or "").strip(),
        "brand": str(payload.get("brand") or aspect_brand or "").strip(),
        "short_description": str(payload.get("shortDescription") or "").strip(),
        "description_text": _strip_ebay_html(str(payload.get("description") or "")),
        "aspects_text": " ".join(aspects_parts),
        "aspects": aspects_list,
    }

    with _ebay_ram_cache_lock:
        _ebay_item_cache[item_id] = (time.time(), detail)
        if len(_ebay_item_cache) > _EBAY_ITEM_CACHE_MAX:
            oldest_key = min(_ebay_item_cache, key=lambda k: _ebay_item_cache[k][0])
            _ebay_item_cache.pop(oldest_key, None)

    return detail, 1


def scrape_ebay_uk(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
    cache_ttl_minutes: Optional[float] = None,
) -> List[RamListing]:
    """Query eBay UK Browse API for New/Used GB listings, enriching descriptions in RAM only."""
    client_id = os.environ.get("EBAY_CLIENT_ID", "").strip()
    client_secret = os.environ.get("EBAY_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise MissingCredentialsError(
            "Set EBAY_CLIENT_ID & EBAY_CLIENT_SECRET to query eBay UK Browse API "
            "(direct HTML scraping is blocked by eBay 403 WAF)"
        )

    ttl_min = get_ebay_cache_ttl_minutes() if cache_ttl_minutes is None else max(0.0, float(cache_ttl_minutes))
    ttl_seconds = ttl_min * 60.0
    now_ts = time.time()
    if ttl_seconds > 0:
        with _ebay_ram_cache_lock:
            cached_scan = _ebay_search_cache.get(allow_sodimm)
            if cached_scan and (now_ts - cached_scan[0]) < ttl_seconds:
                if ambiguous_out is not None and cached_scan[2]:
                    ambiguous_out.extend(cached_scan[2])
                return list(cached_scan[1])

    token = _get_ebay_access_token(client_id, client_secret)
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": "EBAY_GB",
        "Accept": "application/json",
    }
    queries = [
        "ddr5 16gb 2x8gb",
        "ddr5 1x16gb",
        "ddr5 1x24gb",
        "ddr5 1x32gb",
        "ddr5 32gb 2x16gb",
        "ddr5 48gb 2x24gb",
        "ddr5 64gb 2x32gb",
        "ddr5 128gb 2x64gb",
    ]
    results: List[RamListing] = []
    local_ambiguous: List[AmbiguousListing] = []
    now = _now_iso()

    def _run_ebay_search(q: str) -> tuple[List[dict], int]:
        try:
            resp = polite_get(
                "https://api.ebay.com/buy/browse/v1/item_summary/search",
                headers=headers,
                params={
                    "q": q,
                    "limit": "50",
                    "sort": "price",
                    "filter": "conditionIds:{1000|1500|2000|2500|3000},itemLocationCountry:GB,priceCurrency:GBP",
                },
                timeout=12,
            )
            resp.raise_for_status()
            return list(resp.json().get("itemSummaries") or []), 1
        except Exception:
            return [], 1

    total_calls = 0
    candidate_items: List[dict] = []
    seen_item_ids: set[str] = set()
    with ThreadPoolExecutor(max_workers=min(3, len(queries))) as pool:
        futs = [pool.submit(_run_ebay_search, q) for q in queries]
        for fut in as_completed(futs):
            summaries, q_calls = fut.result()
            total_calls += q_calls
            for item in summaries:
                cond_id = str(item.get("conditionId") or "")
                cond_raw = str(item.get("condition") or "").lower()
                if cond_id == "7000" or "parts" in cond_raw or "not working" in cond_raw or "spares" in cond_raw:
                    continue
                if cond_id and cond_id not in _EBAY_ALLOWED_CONDITION_IDS:
                    continue
                iid = str(item.get("itemId") or "").strip()
                dedupe_key = iid or str(item.get("itemWebUrl") or item.get("title") or "")
                if dedupe_key in seen_item_ids:
                    continue
                seen_item_ids.add(dedupe_key)
                candidate_items.append(item)

    unique_ids = [str(it.get("itemId")).strip() for it in candidate_items if it.get("itemId")]
    details_by_id: Dict[str, Dict[str, Any]] = {}
    if unique_ids:
        with ThreadPoolExecutor(max_workers=min(3, len(unique_ids))) as pool:
            futs = {pool.submit(_fetch_ebay_item_details, iid, headers, ttl_seconds): iid for iid in unique_ids}
            for fut in as_completed(futs):
                iid = futs[fut]
                detail, d_calls = fut.result()
                total_calls += d_calls
                if detail:
                    details_by_id[iid] = detail

    if total_calls:
        _record_ebay_api_calls(total_calls)

    for item in candidate_items:
        cond_id = str(item.get("conditionId") or "")
        cond_raw = str(item.get("condition") or "").lower()
        iid = str(item.get("itemId") or "").strip()
        detail = details_by_id.get(iid, {})

        title = item.get("title") or ""
        opts = {str(o).upper() for o in (item.get("buyingOptions") or [])}
        has_bin = "FIXED_PRICE" in opts
        has_offer = "BEST_OFFER" in opts
        has_auction = "AUCTION" in opts

        if has_auction:
            buying_format = "Auction (BIN)" if has_bin else "Auction"
        elif has_offer:
            buying_format = "Best Offer (BIN)" if has_bin else "Best Offer"
        elif has_bin:
            buying_format = "Buy It Now"
        else:
            buying_format = None

        # Include cheapest UK postage if present
        shipping_cost = 0.0
        shipping_note = "UK Postage"
        ship_opts = item.get("shippingOptions") or []
        if ship_opts and isinstance(ship_opts[0], dict):
            sc = (ship_opts[0].get("shippingCost") or {}).get("value")
            try:
                if sc is not None:
                    shipping_cost = float(sc)
                    shipping_note = "Free UK P&P" if shipping_cost == 0 else f"+£{shipping_cost:.2f} P&P"
            except (TypeError, ValueError):
                pass

        def _gbp_total(p_obj: Any) -> Optional[float]:
            if not isinstance(p_obj, dict) or p_obj.get("currency") != "GBP":
                return None
            try:
                return round(float(p_obj["value"]) + shipping_cost, 2)
            except (KeyError, TypeError, ValueError):
                return None

        fixed_total = _gbp_total(item.get("price"))
        bid_total = _gbp_total(item.get("currentBidPrice"))

        if has_auction and bid_total is not None:
            total_price = bid_total
            bin_price_gbp = fixed_total if (has_bin and fixed_total is not None) else None
        elif fixed_total is not None:
            total_price = fixed_total
            bin_price_gbp = None
        else:
            continue

        orig_price = None
        mkt = item.get("marketingPrice") or {}
        orig_obj = mkt.get("originalPrice") or {}
        if orig_obj.get("currency") == "GBP" and orig_obj.get("value"):
            try:
                op = float(orig_obj["value"]) + shipping_cost
                if op > total_price:
                    orig_price = round(op, 2)
            except (TypeError, ValueError):
                pass

        condition_label = _EBAY_CONDITION_LABELS.get(cond_id, "Used" if "used" in cond_raw else "New")
        item_url = item.get("itemWebUrl") or "https://www.ebay.co.uk"
        img_url = (item.get("image") or {}).get("imageUrl")

        ebay_mpn = extract_mpn(str(detail.get("mpn") or item.get("mpn") or ""))
        extra_parts = [
            title,
            str(detail.get("brand") or ""),
            str(detail.get("short_description") or item.get("shortDescription") or ""),
            str(detail.get("aspects_text") or ""),
            str(detail.get("description_text") or ""),
        ]
        _record_item(
            results,
            local_ambiguous,
            title=title,
            retailer="eBay UK",
            source_id="ebay_uk",
            price_gbp=total_price,
            url=item_url,
            extra_text=" ".join(p for p in extra_parts if p),
            mpn=ebay_mpn,
            stock_status="in_stock",
            stock_text=condition_label,
            condition=condition_label,
            original_price_gbp=orig_price,
            is_short_term_sale=bool(orig_price and orig_price > total_price),
            shipping_note=shipping_note,
            buying_format=buying_format,
            bin_price_gbp=bin_price_gbp,
            ebay_item_id=iid or None,
            image_url=img_url,
            scraped_at=now,
            allow_sodimm=allow_sodimm,
        )

    deduped = _dedupe_listings(results)
    if ambiguous_out is not None and local_ambiguous:
        ambiguous_out.extend(local_ambiguous)
    with _ebay_ram_cache_lock:
        _ebay_search_cache[allow_sodimm] = (time.time(), list(deduped), list(local_ambiguous))
    _save_ebay_shm_cache()
    return deduped


def get_cached_ebay_item_detail(item_id: str) -> Optional[Dict[str, Any]]:
    """Return cached eBay ``getItem`` details from RAM/shm without making any API call."""
    key = str(item_id or "").strip()
    if not key:
        return None
    with _ebay_ram_cache_lock:
        entry = _ebay_item_cache.get(key)
        if entry:
            return dict(entry[1])
    return None


# ---------------------------------------------------------------------------
# 11. Computer Orbit (UK Shopify Storefront via Stateless Shop MCP Catalog)
# ---------------------------------------------------------------------------
_SHOP_MCP_URL = "https://mcp.shop.com/"
_SHOP_MCP_PROTOCOL = "2026-07-28"


def _shop_mcp_search_catalog(
    shop_domain: str,
    query: str,
    *,
    cursor: Optional[str] = None,
    limit: int = 10,
    available_only: Optional[bool] = True,
    request_id: int = 1,
) -> Dict[str, Any]:
    """Query Shop's anonymous MCP ``search_catalog`` endpoint for a UK storefront."""
    mcp_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": _SHOP_MCP_PROTOCOL,
        "Mcp-Method": "tools/call",
        "Mcp-Name": "search_catalog",
    }
    filters: Dict[str, Any] = {
        "shops": [shop_domain],
        "ships_to": {"country": "GB"},
    }
    if available_only is not None:
        filters["available"] = available_only
    pagination: Dict[str, Any] = {"limit": limit}
    if cursor:
        pagination["cursor"] = cursor

    rpc_body = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {
            "name": "search_catalog",
            "arguments": {
                "catalog": {
                    "query": query,
                    "context": {"address_country": "GB", "currency": "GBP"},
                    "filters": filters,
                    "pagination": pagination,
                }
            },
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": _SHOP_MCP_PROTOCOL,
                "io.modelcontextprotocol/clientInfo": {"name": "shop-http", "version": "1.0"},
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    }

    resp = polite_post(_SHOP_MCP_URL, headers=mcp_headers, json_body=rpc_body, timeout=20, max_retries=1)
    if resp.status_code != 200:
        resp.raise_for_status()

    rpc_data = resp.json()
    if isinstance(rpc_data, dict) and rpc_data.get("error"):
        err = rpc_data["error"]
        raise RuntimeError(f"Shop MCP error: {err.get('message', err)}")

    tool_res = rpc_data.get("result") if isinstance(rpc_data, dict) else None
    if not isinstance(tool_res, dict) or tool_res.get("isError"):
        raise RuntimeError("Shop MCP search_catalog returned an error state")

    payload = tool_res.get("structuredContent")
    if isinstance(payload, dict):
        return payload

    for block in (tool_res.get("content") or []):
        if isinstance(block, dict) and block.get("text"):
            return json.loads(block["text"])
    return {}


def _extract_computerorbit_structured_tokens(
    title: str,
    desc_raw: str,
    options: Any,
    sku_hint: Optional[str] = None,
) -> tuple[Optional[str], str]:
    """Extract clean MPN, timings, profile, and brand hints without passing raw prose exclusions."""
    desc_text = clean_text(BeautifulSoup(desc_raw, "lxml").get_text(" ", strip=True))[:4000] if desc_raw else ""
    parsed_mpn = (
        extract_labeled_mpn(title)
        or extract_mpn(title)
        or (extract_mpn(sku_hint) if sku_hint else None)
        or extract_labeled_mpn(desc_text)
        or extract_mpn(desc_text)
    )

    tokens: List[str] = []
    if desc_text:
        brand_hint = extract_brand(f"{title} {desc_text}")
        if brand_hint != "Other":
            tokens.append(brand_hint)
        _, desc_timings = extract_timings(desc_text, parsed_mpn)
        if desc_timings:
            tokens.append(desc_timings)
        desc_profile = extract_profile(desc_text)
        if desc_profile and desc_profile != "XMP / EXPO":
            tokens.append(desc_profile)

    if parsed_mpn:
        tokens.append(parsed_mpn)
    if isinstance(options, list):
        for opt in options:
            if isinstance(opt, dict) and opt.get("label"):
                tokens.append(clean_text(str(opt["label"])))

    return parsed_mpn, clean_text(" ".join(tokens))


def scrape_computerorbit(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Fetch Computer Orbit UK DDR5 pricing via Shop's anonymous ``https://mcp.shop.com/`` API.

    Uses ``search_catalog`` scoped to ``computerorbit.com`` (UK/GBP) so scans avoid hitting
    Computer Orbit's direct storefront web servers and never trigger storefront 429 bans.
    Workaround: Shop MCP's generic ``"DDR5"`` query caps cursor pagination at ~10–20 ranked
    items; when a full page or ``total_count >= 10`` is observed, supplemental per-capacity
    queries (``16GB``–``128GB``) recover remaining kits missed on the truncated feed.
    """
    results: List[RamListing] = []
    seen_base_urls: set[str] = set()
    now = _now_iso()
    req_seq = 0
    needs_capacity_fanout = False

    def _run_mcp_query(query_str: str, *, max_pages: int) -> None:
        nonlocal req_seq, needs_capacity_fanout
        cursor: Optional[str] = None
        for _ in range(max_pages):
            req_seq += 1
            payload = _shop_mcp_search_catalog(
                "computerorbit.com",
                query_str,
                cursor=cursor,
                limit=10,
                available_only=True,
                request_id=req_seq,
            )

            products = payload.get("products") if isinstance(payload, dict) else None
            if not products or not isinstance(products, list):
                break

            page_info = payload.get("pagination") if isinstance(payload, dict) else {}
            if not isinstance(page_info, dict):
                page_info = {}
            total_cnt = int(page_info.get("total_count") or 0)
            if query_str == "DDR5" and (len(products) >= 10 or total_cnt >= 10):
                needs_capacity_fanout = True

            for prod in products:
                if not isinstance(prod, dict):
                    continue
                prod_title = clean_text(str(prod.get("title") or ""))
                if not prod_title:
                    continue

                prod_desc_obj = prod.get("description") or {}
                prod_desc_raw = str(prod_desc_obj.get("html") or prod_desc_obj.get("plain") or "")
                prod_media = prod.get("media") or []
                prod_img = prod_media[0].get("url") if prod_media and isinstance(prod_media[0], dict) else None

                variants = prod.get("variants") or []
                for var in variants:
                    if not isinstance(var, dict):
                        continue
                    seller = var.get("seller") or {}
                    seller_domain = str(seller.get("domain") or "").lower()
                    seller_url = str(seller.get("url") or "").lower()
                    if seller and "computerorbit" not in seller_url and "computer-orbit" not in seller_domain:
                        continue

                    price_obj = var.get("price") or {}
                    if str(price_obj.get("currency") or "").upper() != "GBP":
                        continue
                    try:
                        price_gbp = round(float(price_obj.get("amount", 0)) / 100.0, 2)
                    except (TypeError, ValueError):
                        continue
                    if not (20.0 <= price_gbp <= 8000.0):
                        continue

                    orig_price = None
                    list_obj = var.get("list_price") or {}
                    if str(list_obj.get("currency") or "").upper() == "GBP" and list_obj.get("amount"):
                        try:
                            cmp_val = round(float(list_obj["amount"]) / 100.0, 2)
                            if cmp_val > price_gbp:
                                orig_price = cmp_val
                        except (TypeError, ValueError):
                            pass

                    item_url = str(var.get("url") or "").strip()
                    if not item_url:
                        continue
                    base_url = item_url.split("?", 1)[0]
                    if base_url in seen_base_urls:
                        continue
                    seen_base_urls.add(base_url)

                    var_title = clean_text(str(var.get("title") or ""))
                    full_title = (
                        f"{prod_title} ({var_title})"
                        if var_title and var_title.lower() != prod_title.lower() and var_title.lower() not in prod_title.lower()
                        else prod_title
                    )

                    var_desc_obj = var.get("description") or {}
                    var_desc_raw = str(var_desc_obj.get("html") or var_desc_obj.get("plain") or "")
                    parsed_mpn, extra_text = _extract_computerorbit_structured_tokens(
                        full_title,
                        var_desc_raw or prod_desc_raw,
                        var.get("options") or prod.get("options"),
                        sku_hint=str(var.get("sku") or ""),
                    )

                    avail = (var.get("availability") or {}).get("available")
                    stock_status = "out_of_stock" if avail is False else "in_stock"
                    stock_text = "Out of Stock" if avail is False else "In Stock"

                    var_media = var.get("media") or []
                    img_url = (
                        var_media[0].get("url")
                        if var_media and isinstance(var_media[0], dict) and var_media[0].get("url")
                        else prod_img
                    )

                    _record_item(
                        results,
                        ambiguous_out,
                        title=full_title,
                        retailer="Computer Orbit",
                        source_id="computerorbit",
                        price_gbp=price_gbp,
                        original_price_gbp=orig_price,
                        url=item_url,
                        extra_text=extra_text,
                        mpn=parsed_mpn,
                        stock_status=stock_status,
                        stock_text=stock_text,
                        image_url=img_url,
                        scraped_at=now,
                        allow_sodimm=allow_sodimm,
                    )

            if not page_info.get("has_next_page") or not page_info.get("cursor"):
                break
            cursor = str(page_info["cursor"])

    _run_mcp_query("DDR5", max_pages=6)
    if needs_capacity_fanout:
        for cap_q in ("DDR5 16GB", "DDR5 32GB", "DDR5 48GB", "DDR5 64GB", "DDR5 128GB"):
            _run_mcp_query(cap_q, max_pages=2)

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 12. Silicon Power UK (Official Storefront via Stateless Shop MCP Catalog)
# ---------------------------------------------------------------------------
_SP_MULTI_RANGE_RE = re.compile(
    r"\b\d+\s*GB\s*(?:\(\s*\d+\s*x\s*\d+\s*GB\s*\))?\s*-\s*\d+\s*GB\s*(?:\(\s*\d+\s*x\s*\d+\s*GB\s*\))?(?:\s*(?:Single|Dual)\s*Pack(?:/Dual\s*Pack)?)?",
    flags=re.I,
)


def _strip_shop_tracking(url: str) -> str:
    """Drop ephemeral Shop MCP referral query params while preserving ``?variant=...``."""
    return re.sub(r"[&?](?:_gsid|utm_[^=]+)=[^&]*", "", url).rstrip("?&")


def _normalize_siliconpower_variant_title(
    prod_title: str,
    options: Any,
) -> tuple[str, Optional[int], Optional[str]]:
    """Resolve exact kit capacity/layout and colour from Shop MCP variant options.

    Workaround:
        Silicon Power's Shop MCP parent titles list ranges such as ``32GB(2x16GB)-64GB(2x32GB)``
        or ``16GB-32GB Single Pack/Dual Pack``, which cause :func:`detect_kit_config` to reject
        them as ambiguous capacities. Inspecting ``variant.options`` lets us rewrite each variant's
        title to its exact single kit string (e.g. ``32GB (2x16GB)`` or ``64GB (2x32GB)``).
    """
    opt_labels = [
        clean_text(str(opt["label"]))
        for opt in (options if isinstance(options, list) else [])
        if isinstance(opt, dict) and opt.get("label")
    ]
    joined_opts = " ".join(opt_labels)

    color: Optional[str] = None
    for c_name in ("Black", "White", "Grey", "Silver"):
        if re.search(rf"\b{c_name}\b", joined_opts, re.I):
            color = c_name
            break

    kit_token: Optional[str] = None
    cap_gb: Optional[int] = None
    m_pair = re.search(r"(\d+)\s*GB\s*\(\s*([12])\s*x\s*(\d+)\s*GB\s*\)", joined_opts, re.I)
    if m_pair:
        cap_gb = int(m_pair.group(1))
        kit_token = f"{cap_gb}GB ({int(m_pair.group(2))}x{int(m_pair.group(3))}GB)"
    else:
        m_plain_kit = re.search(r"\(\s*([12])\s*x\s*(\d+)\s*GB\s*\)", joined_opts, re.I)
        if m_plain_kit:
            cnt, per = int(m_plain_kit.group(1)), int(m_plain_kit.group(2))
            cap_gb = cnt * per
            kit_token = f"{cap_gb}GB ({cnt}x{per}GB)"
        else:
            m_cap = re.search(r"\b(16|24|32|48|64|96|128)\s*GB\b", joined_opts, re.I)
            if m_cap:
                cap_gb = int(m_cap.group(1))
                low_t = prod_title.lower()
                if f"{cap_gb}gb (1x{cap_gb}gb)" in low_t or f"{cap_gb}gb(1x{cap_gb}gb)" in low_t:
                    kit_token = f"{cap_gb}GB (1x{cap_gb}GB)"
                elif "single pack" in low_t and "dual pack" in low_t:
                    kit_token = f"{cap_gb}GB (1x{cap_gb}GB)" if cap_gb == 16 else f"{cap_gb}GB (2x{cap_gb // 2}GB)"
                elif "dual pack" in low_t and cap_gb in (16, 32, 48, 64, 128):
                    kit_token = f"{cap_gb}GB (2x{cap_gb // 2}GB)"
                elif "single pack" in low_t and cap_gb in (16, 24, 32):
                    kit_token = f"{cap_gb}GB (1x{cap_gb}GB)"

    display_title = prod_title
    if kit_token and _SP_MULTI_RANGE_RE.search(display_title):
        display_title = _SP_MULTI_RANGE_RE.sub(kit_token, display_title, count=1)
    elif kit_token and re.sub(r"\s+", "", kit_token.lower()) not in re.sub(r"\s+", "", display_title.lower()):
        display_title = f"{display_title} ({kit_token})"

    if color and not re.search(rf"\[\s*[^\]]*\b{color}\b[^\]]*\]", display_title, re.I):
        if color.lower() not in display_title.lower():
            display_title = f"{display_title} [{color}]"
    elif color and ("[" in display_title and "/" in display_title):
        display_title = re.sub(r"\[[^\]]+/[^\]]+\]", f"[{color}]", display_title, count=1)

    return clean_text(display_title), cap_gb, color


def _extract_siliconpower_variant_tokens(
    display_title: str,
    desc_raw: str,
    options: Any,
    cap_gb: Optional[int],
    color: Optional[str],
    sku_hint: Optional[str] = None,
) -> tuple[Optional[str], str]:
    """Select the variant-matched Silicon Power MPN, timings, and profile from Shop MCP text.

    Workaround:
        Silicon Power descriptions embed ``<style>`` CSS blocks and bundle both capacities/colours
        (e.g. ``Black: SP032G...FFDE White: SP032G...FFDG``). Stripping style/script tags and
        matching the variant's capacity & colour prefix avoids assigning a Black MPN to a White SKU.
    """
    desc_text = ""
    if desc_raw:
        soup = BeautifulSoup(desc_raw, "lxml")
        for tag in soup.find_all(["style", "script", "noscript", "svg"]):
            tag.decompose()
        desc_text = clean_text(soup.get_text(" ", strip=True))[:6000]

    parsed_mpn: Optional[str] = extract_mpn(display_title) or (
        extract_mpn(sku_hint) if sku_hint else None
    )
    if not parsed_mpn and desc_text:
        cap_tag = f"{cap_gb:02d}" if cap_gb else None
        if cap_gb and color:
            m_cc = re.search(
                rf"\b(?:{cap_gb}\s*GB\s+)?{color}\s*[:\-]\s*(SP0{cap_tag}[A-Z0-9]+)\b",
                desc_text,
                flags=re.I,
            )
            if m_cc:
                parsed_mpn = m_cc.group(1).upper()
        if not parsed_mpn and color:
            m_col = re.search(rf"\b{color}\s*[:\-]\s*(SP0[A-Z0-9]{{8,}})\b", desc_text, flags=re.I)
            if m_col:
                cand = m_col.group(1).upper()
                if not cap_tag or cand.startswith(f"SP0{cap_tag}"):
                    parsed_mpn = cand
        if not parsed_mpn and cap_tag:
            m_cap = re.search(rf"\b{cap_gb}\s*GB\s*[:\-]\s*(SP0{cap_tag}[A-Z0-9]+)\b", desc_text, flags=re.I)
            if m_cap:
                parsed_mpn = m_cap.group(1).upper()
        if not parsed_mpn:
            cands = re.findall(r"\bSP0(?:16|24|32|48|64|96|128)G[A-Z0-9]{6,}\b", desc_text, flags=re.I)
            if cap_tag:
                matching = [c.upper() for c in cands if c.upper().startswith(f"SP0{cap_tag}")]
                if matching and (len(set(matching)) == 1 or color is None):
                    parsed_mpn = matching[0]
            elif cands and len(set(c.upper() for c in cands)) == 1:
                parsed_mpn = cands[0].upper()

    tokens: List[str] = ["Silicon Power"]
    if desc_text:
        _, desc_timings = extract_timings(f"{display_title} {desc_text}", parsed_mpn)
        if desc_timings:
            tokens.append(desc_timings)
        desc_profile = extract_profile(f"{display_title} {desc_text}")
        if desc_profile and desc_profile != "XMP / EXPO":
            tokens.append(desc_profile)
    if parsed_mpn:
        tokens.append(parsed_mpn)
    if isinstance(options, list):
        for opt in options:
            if isinstance(opt, dict) and opt.get("label"):
                tokens.append(clean_text(str(opt["label"])))

    return parsed_mpn, clean_text(" ".join(tokens))


def scrape_siliconpower_uk(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Fetch Silicon Power UK Store DDR5 listings via Shop's anonymous ``https://mcp.shop.com/`` API.

    Avoids direct storefront HTTP requests on ``siliconpoweruk.com`` (which return ``429``),
    while recovering multi-capacity/colour variants, full primary timings, and ``SP0...`` MPNs
    from structured Shop MCP catalog metadata.
    """
    queries = ["DDR5", "DDR5 64GB", "DDR5 White", "Zenith Gaming White"]
    if allow_sodimm:
        queries.append("DDR5 SODIMM")

    results: List[RamListing] = []
    seen_urls: set[str] = set()
    now = _now_iso()

    for req_idx, query in enumerate(queries, 1):
        payload = _shop_mcp_search_catalog(
            "siliconpoweruk.com",
            query,
            limit=10,
            available_only=True,
            request_id=req_idx,
        )
        products = payload.get("products") or []
        for prod in products:
            if not isinstance(prod, dict):
                continue
            prod_title = clean_text(str(prod.get("title") or ""))
            if not prod_title or "ddr5" not in prod_title.lower():
                continue

            prod_desc_obj = prod.get("description") or {}
            prod_desc_raw = str(prod_desc_obj.get("html") or prod_desc_obj.get("plain") or "")
            prod_media = prod.get("media") or []
            prod_img = prod_media[0].get("url") if prod_media and isinstance(prod_media[0], dict) else None

            for var in (prod.get("variants") or []):
                if not isinstance(var, dict):
                    continue
                seller = var.get("seller") or {}
                seller_domain = str(seller.get("domain") or "").lower()
                seller_url = str(seller.get("url") or "").lower()
                if seller and "siliconpower" not in seller_url and "1uveqj-yh" not in seller_domain:
                    continue

                price_obj = var.get("price") or {}
                if str(price_obj.get("currency") or "").upper() != "GBP":
                    continue
                try:
                    price_gbp = round(float(price_obj.get("amount", 0)) / 100.0, 2)
                except (TypeError, ValueError):
                    continue
                if not (20.0 <= price_gbp <= 8000.0):
                    continue

                orig_price = None
                list_obj = var.get("list_price") or {}
                if str(list_obj.get("currency") or "").upper() == "GBP" and list_obj.get("amount"):
                    try:
                        cmp_val = round(float(list_obj["amount"]) / 100.0, 2)
                        if cmp_val > price_gbp:
                            orig_price = cmp_val
                    except (TypeError, ValueError):
                        pass

                raw_url = str(var.get("url") or prod.get("url") or "").strip()
                if not raw_url:
                    continue
                item_url = _strip_shop_tracking(raw_url)
                if item_url in seen_urls:
                    continue
                seen_urls.add(item_url)

                var_desc_obj = var.get("description") or {}
                var_desc_raw = str(var_desc_obj.get("html") or var_desc_obj.get("plain") or "")
                options = var.get("options") or prod.get("options")

                display_title, cap_gb, color = _normalize_siliconpower_variant_title(prod_title, options)
                parsed_mpn, extra_text = _extract_siliconpower_variant_tokens(
                    display_title,
                    var_desc_raw or prod_desc_raw,
                    options,
                    cap_gb,
                    color,
                    sku_hint=str(var.get("sku") or ""),
                )

                avail = (var.get("availability") or {}).get("available")
                stock_status = "out_of_stock" if avail is False else "in_stock"
                stock_text = "Out of Stock" if avail is False else "In Stock"

                var_media = var.get("media") or []
                img_url = (
                    var_media[0].get("url")
                    if var_media and isinstance(var_media[0], dict) and var_media[0].get("url")
                    else prod_img
                )

                _record_item(
                    results,
                    ambiguous_out,
                    title=display_title,
                    retailer="Silicon Power UK",
                    source_id="siliconpower_uk",
                    price_gbp=price_gbp,
                    original_price_gbp=orig_price,
                    url=item_url,
                    extra_text=extra_text,
                    mpn=parsed_mpn,
                    stock_status=stock_status,
                    stock_text=stock_text,
                    shipping_note="Direct UK Store",
                    image_url=img_url,
                    scraped_at=now,
                    allow_sodimm=allow_sodimm,
                )

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 11. PC Parts UK (Magento 2 Hyva Storefront — includes Origin Storage OEM)
# ---------------------------------------------------------------------------
def scrape_pcpartsuk(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Scrape paginated desktop DDR5 listings (incl. Origin Storage OEM modules) from PC Parts UK."""
    base_url = "https://pcpartsuk.co.uk/pc-components/memory/pc-ram/ddr5-pc-ram"
    results: List[RamListing] = []
    seen_urls: set[str] = set()
    now = _now_iso()

    for page_num in range(1, 30):
        page_url = base_url if page_num == 1 else f"{base_url}?p={page_num}"
        try:
            resp = _fetch(page_url, timeout=15)
        except Exception:
            if page_num == 1:
                raise
            break

        soup = BeautifulSoup(resp.text, "lxml")
        forms = soup.select("form.product_addtocart_form")
        if not forms:
            break

        new_on_page = 0
        for form in forms:
            a_tag = form.select_one("a.product-item-link")
            if not a_tag:
                continue
            title = clean_text(a_tag.get_text(" ", strip=True))
            item_url = (a_tag.get("href") or "").strip()
            if not title or not item_url or item_url in seen_urls:
                continue
            seen_urls.add(item_url)
            new_on_page += 1

            p_el = form.select_one("[data-price-type='finalPrice'][data-price-amount]") or form.select_one(".price")
            price: Optional[float] = None
            if p_el and p_el.get("data-price-amount"):
                try:
                    val = round(float(p_el["data-price-amount"]), 2)
                    if 20.0 <= val <= 8000.0:
                        price = val
                except (TypeError, ValueError):
                    price = None
            if price is None and p_el:
                price = parse_gbp_price(p_el.get_text(" ", strip=True))
            if not price:
                continue

            img_el = form.select_one("img.product-image-photo")
            img_url = (img_el.get("src") or img_el.get("data-src")) if img_el else None
            has_atc = "Add to Cart" in str(form)
            stock_status = "in_stock" if has_atc else "out_of_stock"
            stock_text = "In Stock" if has_atc else "Out of Stock"

            # Reconstruct uppercase slug tokens (e.g. '...-ax5u6000c4816g-dtlabbk-pcp') so extract_mpn catches trailing MPNs
            raw_slug = item_url.rstrip("/").rsplit("/", 1)[-1]
            slug_no_pcp = re.sub(r"-pcp$", "", raw_slug, flags=re.I)
            slug_spaced = slug_no_pcp.replace("-", " ")
            card_text = clean_text(form.get_text(" ", strip=True))
            full_extra = clean_text(f"{card_text} {slug_no_pcp} {slug_spaced}")

            is_origin = "origin storage" in title.lower() or "origin storage" in card_text.lower()
            shipping_note = "Origin Storage OEM Matched (Inc. VAT)" if is_origin else "UK Storefront (Inc. VAT)"

            pcp_mpn = extract_labeled_mpn(card_text) or extract_mpn(title) or extract_mpn_from_url(item_url)
            _record_item(
                results,
                ambiguous_out,
                title=title,
                retailer="PC Parts UK",
                source_id="pcpartsuk",
                price_gbp=price,
                url=item_url,
                extra_text=full_extra,
                mpn=pcp_mpn,
                stock_status=stock_status,
                stock_text=stock_text,
                shipping_note=shipping_note,
                image_url=img_url,
                scraped_at=now,
                allow_sodimm=allow_sodimm,
            )

        has_next = False
        for pager_a in soup.select(".pages a[href*='p=']"):
            m_next = re.search(r"[?&]p=(\d+)", pager_a.get("href") or "")
            if m_next and int(m_next.group(1)) > page_num:
                has_next = True
                break
        if new_on_page == 0 or not has_next:
            break

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# 12. Back to the Office (Shopify Storefront GraphQL API)
# ---------------------------------------------------------------------------
_BTTO_GRAPHQL_URL = "https://www.backtotheoffice.co.uk/api/2025-01/graphql.json"
_BTTO_STOREFRONT_TOKEN = "3eb7797442309b68e77c1539d62739a1"
_BTTO_COLLECTION_QUERY = """
query($cursor: String) {
  collection(handle: "ddr5-ram") {
    products(first: 250, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      edges {
        node {
          title
          handle
          vendor
          availableForSale
          tags
          descriptionHtml
          featuredImage { url }
          variants(first: 10) {
            edges {
              node {
                id
                sku
                title
                availableForSale
                price { amount currencyCode }
                compareAtPrice { amount currencyCode }
              }
            }
          }
        }
      }
    }
  }
}
"""

_BTTO_CONSUMER_MPN_RE = re.compile(
    r"^(?:KF5|CM[HKPTLVS]|FF[34]D|CTCE|CTCM|F5-|PV[VX]|AX5[US]|AD5[US]|KD5|SP0|TED5|"
    r"C[PT][24]?K?\d+G\d+[A-Z0-9]*(?:U5|S5)|OM\d+G5\d+(?:SO|U)\d+RX\d+NE\d+)",
    re.I,
)
_BTTO_SERVER_SKU_RE = re.compile(r"^(?:KSM\d+R|KSM\d+E|KTH-|KTD-|KTL-|OM\d+G\d+\d*(?:R|LR|FB)|M321R|M323R|M329R)", re.I)
_BTTO_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _parse_backtotheoffice_icepim(description_html: str) -> tuple[Dict[str, str], str]:
    """Extract lowercase Icepim specification key/values and bullet summary from product HTML."""
    if not description_html:
        return {}, ""
    attrs: Dict[str, str] = {}
    for raw_k, raw_v in re.findall(r"<tr>\s*<t[dh][^>]*>(.*?)</t[dh]>\s*<t[dh][^>]*>(.*?)</t[dh]>\s*</tr>", description_html, re.I | re.S):
        key = clean_text(_html.unescape(_BTTO_HTML_TAG_RE.sub(" ", raw_k))).lower()
        val = clean_text(_html.unescape(_BTTO_HTML_TAG_RE.sub(" ", raw_v)))
        if key and val and key not in attrs:
            attrs[key] = val

    bullets_m = re.search(r"<div[^>]+id=[\"']icepim-bulletpoints[\"'][^>]*>(.*?)</div>", description_html, re.I | re.S)
    bullets_txt = clean_text(_html.unescape(_BTTO_HTML_TAG_RE.sub(" ", bullets_m.group(1)))) if bullets_m else ""
    return attrs, bullets_txt


def _is_backtotheoffice_excluded(
    title: str,
    sku: str,
    vendor: str,
    tags: List[str],
    attrs: Dict[str, str],
) -> tuple[bool, bool]:
    """Return ``(excluded, has_consumer_ondie_ecc)`` for a Back to the Office catalog item.

    Workaround:
        Back to the Office's DDR5 collection mixes ~900 Server/ECC/RDIMM SKUs (and Icecat feeds
        that sometimes label consumer gaming DIMMs such as XPG Lancer Blade or TeamGroup Delta RGB
        with ``ECC`` solely for DDR5 on-die ECC). Only unbuffered consumer lines are retained;
        Server/Workstation/Registered/x80-ECC/CAMM/bulk packs are dropped cleanly before parsing.
    """
    tags_set = set(tags or [])
    low_t = title.lower()
    sku_up = (sku or "").strip().upper()
    vendor_low = (vendor or "").strip().lower()
    comp_low = attrs.get("component for", "").lower()
    buf_low = attrs.get("buffered memory type", "").lower()
    ecc_attr = attrs.get("ecc", "").lower()
    cfg_low = attrs.get("module configuration", "").lower()

    # Reject proprietary CAMM modules and bulk multi-pack trays
    if re.search(r"\bcamm[12]?\b", f"{title} {sku}", re.I):
        return True, False
    if re.search(r"\b(?:bulk|50-pack|25-pack|20-pack|10-pack)\b", low_t) or re.search(r"-\d*BK-OS$", sku_up):
        return True, False

    # Reject explicit server/workstation/NAS classifications and server OEM brands
    if any(t in tags_set for t in ("Component for___Server", "Component for___NAS/storage server", "Component for___Workstation")):
        return True, False
    if comp_low and "pc" not in comp_low and any(w in comp_low for w in ("server", "workstation", "nas")):
        return True, False
    if vendor_low in ("hewlett packard enterprise", "lenovo", "dell", "fujitsu", "supermicro"):
        return True, False

    # Reject Registered/Buffered/Load-Reduced/x80 ECC modules (guard against substring "registered" inside "unregistered")
    if (re.search(r"\bregistered\b", buf_low) and "unregistered" not in buf_low) or "load-reduced" in buf_low:
        return True, False
    if re.search(r"\b(?:rdimm|lrdimm|fbdimm)\b|\(\s*registered\s*\)|\becc\s+rdimm\b", low_t):
        return True, False
    if _BTTO_SERVER_SKU_RE.search(sku_up):
        return True, False
    if "x 80" in cfg_low or "x80" in cfg_low:
        return True, False

    # Evaluate ECC signal: keep only confirmed consumer Non-ECC / On-die ECC modules
    has_ecc_signal = ecc_attr == "yes" or "ECC___Yes" in tags_set or bool(re.search(r"\becc\b", low_t) and not re.search(r"\bnon[-\s]*ecc\b", low_t))
    if not has_ecc_signal:
        return False, False

    is_consumer_non_ecc = (
        bool(_BTTO_CONSUMER_MPN_RE.search(sku_up))
        or bool(_BTTO_CONSUMER_MPN_RE.search(title.upper()))
        or "ECC___No" in tags_set
        or ecc_attr == "no"
        or bool(re.search(r"\b(?:non[-\s]*ecc|necc)\b", low_t))
        or ("unregistered (unbuffered)" in buf_low and ("xmp" in attrs.get("intel extreme memory profile (xmp)", "").lower() or bool(attrs.get("product family"))))
    )
    if is_consumer_non_ecc:
        return False, True
    return True, False


def scrape_backtotheoffice(
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> List[RamListing]:
    """Fetch Back to the Office DDR5 RAM listings via its Shopify Storefront GraphQL API.

    Uses paginated ``collection(handle: "ddr5-ram")`` Storefront GraphQL queries (250 items per
    page) instead of HTML or ``products.json`` pages that return ``HTTP 429``. Filters out Server,
    Workstation, Registered/Buffered RDIMM/LRDIMM, CAMM, bulk packs, and true ECC modules while
    preserving consumer non-ECC kits whose Icecat metadata references DDR5 on-die ECC.
    """
    results: List[RamListing] = []
    seen_urls: set[str] = set()
    now = _now_iso()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Shopify-Storefront-Access-Token": _BTTO_STOREFRONT_TOKEN,
    }
    cursor: Optional[str] = None

    for _page in range(10):
        resp = polite_post(
            _BTTO_GRAPHQL_URL,
            headers=headers,
            json_body={"query": _BTTO_COLLECTION_QUERY, "variables": {"cursor": cursor}},
            timeout=20,
            max_retries=1,
        )
        if resp.status_code != 200:
            resp.raise_for_status()

        payload = resp.json()
        if isinstance(payload, dict) and payload.get("errors"):
            raise RuntimeError(f"Back to the Office GraphQL error: {payload['errors']}")

        col = ((payload or {}).get("data") or {}).get("collection") or {}
        prod_conn = col.get("products") or {}
        edges = prod_conn.get("edges") or []
        if not edges:
            break

        for edge in edges:
            node = (edge or {}).get("node") or {}
            title = clean_text(node.get("title") or "")
            handle = (node.get("handle") or "").strip().strip("/")
            if not title or not handle:
                continue

            vendor = clean_text(node.get("vendor") or "")
            tags = node.get("tags") or []
            attrs, bullets_txt = _parse_backtotheoffice_icepim(node.get("descriptionHtml") or "")
            img_url = ((node.get("featuredImage") or {}).get("url") or "").strip() or None
            var_edges = ((node.get("variants") or {}).get("edges") or [])
            multi_var = len(var_edges) > 1

            for v_edge in var_edges:
                var = (v_edge or {}).get("node") or {}
                sku = clean_text(var.get("sku") or "")
                excluded, has_ondie_ecc = _is_backtotheoffice_excluded(title, sku, vendor, tags, attrs)
                if excluded:
                    continue

                price_obj = var.get("price") or {}
                if (price_obj.get("currencyCode") or "GBP").upper() != "GBP":
                    continue
                try:
                    price = round(float(price_obj.get("amount")), 2)
                except (TypeError, ValueError):
                    continue
                if not (20.0 <= price <= 8000.0):
                    continue

                orig_price: Optional[float] = None
                cmp_obj = var.get("compareAtPrice") or {}
                if cmp_obj.get("amount") is not None:
                    try:
                        cmp_val = round(float(cmp_obj.get("amount")), 2)
                        if price < cmp_val <= 15000.0:
                            orig_price = cmp_val
                    except (TypeError, ValueError):
                        orig_price = None

                var_id = (var.get("id") or "").rsplit("/", 1)[-1]
                item_url = f"https://www.backtotheoffice.co.uk/products/{handle}"
                if multi_var and var_id:
                    item_url = f"{item_url}?variant={var_id}"
                if item_url in seen_urls:
                    continue
                seen_urls.add(item_url)

                available = bool(var.get("availableForSale", node.get("availableForSale", True)))
                stock_status = "in_stock" if available else "out_of_stock"
                stock_text = "In Stock" if available else "Out of Stock"

                # Prefer untruncated MPN in title over ERP-truncated 15-char Shopify SKU
                parsed_mpn = extract_mpn(title) or extract_mpn(sku)

                # Build clean spec context from trusted Icepim attributes without leaking marketing copy or conflicting kit tags
                extra_parts: List[str] = [vendor]
                if parsed_mpn:
                    extra_parts.append(parsed_mpn)
                speed_attr = attrs.get("memory clock speed") or attrs.get("memory data transfer rate")
                if speed_attr:
                    extra_parts.append(speed_attr)
                cas_attr = attrs.get("cas latency")
                if cas_attr and re.fullmatch(r"\d{2}", cas_attr.strip()):
                    extra_parts.append(f"CL{cas_attr.strip()}")
                ff_attr = attrs.get("memory form factor", "")
                if "so-dimm" in ff_attr.lower() or "sodimm" in ff_attr.lower() or "Memory form factor___262-pin SO-DIMM" in tags:
                    extra_parts.append("SODIMM")
                color_attr = attrs.get("product colour")
                if color_attr and color_attr.lower() not in ("yes", "no"):
                    extra_parts.append(f"Colour: {color_attr}")
                if "expo" in bullets_txt.lower() or "amd extended profiles" in bullets_txt.lower():
                    extra_parts.append("AMD EXPO")
                if "xmp" in bullets_txt.lower() or attrs.get("intel extreme memory profile (xmp)", "").lower() == "yes":
                    extra_parts.append("Intel XMP 3.0")
                if has_ondie_ecc:
                    extra_parts.append("Non-ECC")

                is_origin = vendor.lower() == "origin storage" or (parsed_mpn or "").endswith("-OS")
                shipping_note = "Origin Storage OEM Matched (Inc. VAT)" if is_origin else "UK Storefront (Inc. VAT)"

                _record_item(
                    results,
                    ambiguous_out,
                    title=title,
                    retailer="Back to the Office",
                    source_id="backtotheoffice",
                    price_gbp=price,
                    url=item_url,
                    extra_text=" ".join(p for p in extra_parts if p),
                    mpn=parsed_mpn,
                    stock_status=stock_status,
                    stock_text=stock_text,
                    original_price_gbp=orig_price,
                    shipping_note=shipping_note,
                    image_url=img_url,
                    scraped_at=now,
                    allow_sodimm=allow_sodimm,
                )

        page_info = prod_conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
            break
        cursor = page_info["endCursor"]

    return _dedupe_listings(results)


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------
SOURCE_REGISTRY: List[tuple[str, str, str, Callable[..., List[RamListing]]]] = [
    ("scan", "Scan UK (inc. Today Only)", "https://www.scan.co.uk", scrape_scan),
    ("overclockers", "Overclockers UK", "https://www.overclockers.co.uk", scrape_overclockers),
    ("box", "Box.co.uk", "https://www.box.co.uk", scrape_box),
    ("awdit", "AWD-IT", "https://www.awd-it.co.uk", scrape_awdit),
    ("novatech", "Novatech", "https://www.novatech.co.uk", scrape_novatech),
    ("corsair_uk", "Corsair UK Store", "https://www.corsair.com/uk/en", scrape_corsair_uk),
    ("memoryc", "MemoryC UK", "https://www.memoryc.com", scrape_memoryc),
    ("computerorbit", "Computer Orbit", "https://computerorbit.com/collections/ddr5-desktop-ram", scrape_computerorbit),
    ("siliconpower_uk", "Silicon Power UK", "https://siliconpoweruk.com/collections/ddr5-gaming", scrape_siliconpower_uk),
    ("pcpartsuk", "PC Parts UK", "https://pcpartsuk.co.uk/pc-components/memory/pc-ram/ddr5-pc-ram", scrape_pcpartsuk),
    ("backtotheoffice", "Back to the Office", "https://www.backtotheoffice.co.uk/collections/ddr5-ram", scrape_backtotheoffice),
    ("ebay_uk", "eBay UK (New & Used)", "https://www.ebay.co.uk", scrape_ebay_uk),
]


def run_source_entry(
    entry: tuple[str, str, str, Callable[..., List[RamListing]]],
    allow_sodimm: bool = False,
    ambiguous_out: Optional[List[AmbiguousListing]] = None,
) -> tuple[List[RamListing], SourceStatus]:
    """Execute one registry entry with timing telemetry and isolated credential/network error handling."""
    sid, name, base_url, fn = entry
    t0 = time.perf_counter()
    try:
        amb_local: List[AmbiguousListing] = []
        items = fn(allow_sodimm, ambiguous_out=amb_local)
        if ambiguous_out is not None and amb_local:
            ambiguous_out.extend(_dedupe_ambiguous(amb_local))
        dt = int((time.perf_counter() - t0) * 1000)
        st = "ok" if items else "empty"
        return items, SourceStatus(sid, name, base_url, st, len(items), dt)
    except MissingCredentialsError as exc:
        dt = int((time.perf_counter() - t0) * 1000)
        return [], SourceStatus(sid, name, base_url, "needs_key", 0, dt, str(exc))
    except Exception as exc:
        dt = int((time.perf_counter() - t0) * 1000)
        return [], SourceStatus(sid, name, base_url, "error", 0, dt, str(exc))


def run_all_scrapers(allow_sodimm: bool = False) -> Dict[str, Any]:
    """Run all registered UK sources concurrently, enrich timings, and compute UK baselines."""
    started = time.perf_counter()
    all_listings: List[RamListing] = []
    all_ambiguous: List[AmbiguousListing] = []
    statuses: List[SourceStatus] = []

    with ThreadPoolExecutor(max_workers=len(SOURCE_REGISTRY)) as pool:
        futures = {}
        for entry in SOURCE_REGISTRY:
            amb_bucket: List[AmbiguousListing] = []
            futures[pool.submit(run_source_entry, entry, allow_sodimm, amb_bucket)] = amb_bucket
        for fut in as_completed(futures):
            items, status = fut.result()
            all_listings.extend(items)
            all_ambiguous.extend(futures[fut])
            statuses.append(status)

    # Enrich listings with full timings from retailer pages & manufacturer datasheets
    enrich_listings_timings(all_listings)
    enrich_listings_dimensions(all_listings)
    append_mpn_conflict_ambiguous(all_listings, all_ambiguous)
    extra_corsair_offers: List[RamListing] = []
    enrich_listings_mpn_urls(
        all_listings,
        all_ambiguous,
        allow_network=True,
        max_live_lookups=12,
        extra_listings_out=extra_corsair_offers,
    )
    if extra_corsair_offers:
        enrich_listings_timings(extra_corsair_offers)
        enrich_listings_dimensions(extra_corsair_offers)
        all_listings.extend(extra_corsair_offers)
        all_listings = _dedupe_listings(all_listings)

    # Sort listings by price ascending (in-stock first optional on UI, default lowest price overall)
    all_listings.sort(key=lambda x: (x.price_gbp, x.cas_latency or 99))
    all_ambiguous = _dedupe_ambiguous(all_ambiguous)
    all_ambiguous.sort(key=lambda a: (a.retailer, a.price_gbp, a.title))
    kit_baselines = flag_problematic_listings(all_listings)
    statuses.sort(key=lambda s: s.name)

    total_ms = int((time.perf_counter() - started) * 1000)
    return {
        "scanned_at": _now_iso(),
        "duration_ms": total_ms,
        "total_listings": len(all_listings),
        "total_ambiguous": len(all_ambiguous),
        "kit_baselines": kit_baselines,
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
