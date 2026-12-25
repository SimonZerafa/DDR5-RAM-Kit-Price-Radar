"""DIMM physical dimension (height in mm) and cached snapshot attribute enrichment.

Resolves DDR5 module heights for 7 manufacturer lines:
  1. **G.Skill** (``https://www.gskill.com/faq``):
     - "How tall are the memory modules?" (DDR5 Memory Series heights in mm)
     - "What is G.SKILL memory's naming convention/nomenclature? [DDR5]" (MPN series codes)
  2. **KLEVV** (``https://www.klevv.com/ken/support/spec?product=...``):
     - Extracts standing cooler-clearance height from the ``(W)`` axis of ``L x W x H mm``.
  3. **V-Color** (``https://www.v-color.net/collections/ddr5-memory``):
     - Extracts Manta sub-series heights (`XSky`, `XPrism`, `XFinity`, `XOT1 OLED`) with
       third-party clearance conflict warnings where published specs diverge (``41.7`` vs ``43 mm``).
  4. **Kingston FURY** (`Beast` / `Renegade`, extracted/verified via `KF5*.pdf` datasheets).
  5. **TeamGroup** (``ELITE`` / ``T-CREATE`` / ``T-FORCE VULCAN/DELTA/XTREEM`` product specs).
  6. **Silicon Power** (`XPOWER Pulse`, `Zenith`, `Storm RGB`, `Cyclone RGB` product specs).
  7. **Patriot / Viper** (``Signature Line`` `32 mm`, ``Signature Line Premium`` `37 mm`,
     ``Viper Venom`` / ``Steel 5 Infinite`` `43 mm`, ``Viper Elite 5`` / ``Ultra`` / ``Xtreme 5`` `44 mm`).

Also backfills missing ``brand``, ``rgb``, ``color``, ``color_source``, and ``mpn_warning``
fields when hydrating saved ``data/listings_snapshot.json`` dictionaries offline.
Parsed manufacturer tables persist atomically to ``data/dimensions_cache.json`` (7-day TTL).
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional

from bs4 import BeautifulSoup

from .http_client import DEFAULT_HEADERS, polite_get
from .models import (
    compute_latency_ns,
    decode_adata_mpn,
    decode_corsair_mpn,
    decode_kingston_mpn,
    decode_klevv_mpn,
    decode_patriot_mpn,
    decode_teamgroup_mpn,
    detect_mpn_warning,
    extract_module_color,
    extract_mpn,
)


GSKILL_FAQ_URL = "https://www.gskill.com/faq"
KLEVV_SPEC_URL = "https://www.klevv.com/ken/support/spec"
VCOLOR_SPEC_URL = "https://www.v-color.net/collections/ddr5-memory"
TEAMGROUP_SPEC_URL = "https://www.teamgroupinc.com/en/product-brand/memory/T-FORCE/"
DIMENSIONS_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "dimensions_cache.json"
CACHE_TTL_SECONDS = 7 * 86400
_CACHE_LOCK = threading.Lock()

_DEFAULT_SILICONPOWER_SERIES_HEIGHTS: Dict[str, float] = {
    "XPOWER Pulse": 31.3,
    "XPOWER Zenith": 38.5,
    "XPOWER Zenith RGB": 38.5,
    "XPOWER Storm RGB": 43.2,
    "XPOWER Cyclone RGB": 43.2,
}

# Verified from Patriot Memory V26 Q3a Product Sheet PDFs (patriotmemory.com/category/memory)
_DEFAULT_PATRIOT_SERIES_HEIGHTS: Dict[str, float] = {
    "Signature Line": 32.0,
    "Signature Line Premium": 37.0,
    "Signature Line Premium CKD": 37.0,
    "Viper Venom": 43.0,
    "Viper Venom RGB": 43.0,
    "Viper Venom AMD": 43.0,
    "Viper Venom RGB AMD": 43.0,
    "Viper Steel 5 Infinite": 43.0,
    "Viper Steel 5 Infinite RGB": 43.0,
    "Viper Steel 5 Infinite RGB ROG Edition": 43.0,
    "Viper Elite 5": 44.0,
    "Viper Elite 5 RGB": 44.0,
    "Viper Elite 5 RGB TUF": 44.0,
    "Viper Elite 5 Ultra": 44.0,
    "Viper Elite 5 Ultra RGB": 44.0,
    "Viper Xtreme 5": 44.0,
    "Viper Xtreme 5 RGB": 44.0,
    "Viper Xtreme 5 RGB MPOWER": 44.0,
    "Viper Xtreme 5 CKD": 44.0,
    "Viper Xtreme 5 RGB CKD": 44.0,
    "Viper Xtreme 5 Aurum": 44.0,
}

# Ordered longest/most-specific first so "Premium Signature" doesn't match "Signature Line"
_PATRIOT_TITLE_SERIES_ALIASES: tuple[tuple[str, str], ...] = (
    ("viper steel 5 infinite", "Viper Steel 5 Infinite"),
    ("steel 5 infinite", "Viper Steel 5 Infinite"),
    ("elite 5 ultra", "Viper Elite 5 Ultra"),
    ("viper elite 5", "Viper Elite 5"),
    ("elite 5", "Viper Elite 5"),
    ("viper xtreme 5", "Viper Xtreme 5"),
    ("xtreme 5", "Viper Xtreme 5"),
    ("viper venom", "Viper Venom"),
    ("signature line premium", "Signature Line Premium"),
    ("premium signature", "Signature Line Premium"),
    ("signature premium", "Signature Line Premium"),
    ("signature line", "Signature Line"),
)

# Curated fallback copied from https://www.gskill.com/faq ("DDR5 Memory Series")
_DEFAULT_GSKILL_SERIES_HEIGHTS: Dict[str, float] = {
    "Aegis DDR5": 31.2,
    "Aegis 5": 31.2,
    "Ripjaws S5": 33.0,
    "Flare X5": 33.0,
    "Ripjaws M5 RGB": 41.0,
    "Ripjaws M5 Neo RGB": 41.0,
    "Trident Z5": 44.0,
    "Trident Z5 RGB": 44.0,
    "Trident Z5 Royal": 44.0,
    "Trident Z5 Royal Neo": 44.0,
    "Trident Z5 Neo": 44.0,
    "Trident Z5 Neo RGB": 44.0,
    "Trident Z5 CK": 44.0,
    "Trident Z5 CK RGB": 44.0,
    "Zeta R5": 31.2,
    "Zeta R5 Neo": 31.2,
    "T5": 31.2,
    "G5": 31.2,
    "G5 Neo": 31.2,
}

# Curated MPN suffix code -> official series name (including EXPO 1.2/ULL 'X' sub-series codes)
_DEFAULT_GSKILL_SUFFIX_TO_SERIES: Dict[str, str] = {
    "TR5": "Trident Z5 Royal",
    "TR5N": "Trident Z5 Royal Neo",
    "TR5NX": "Trident Z5 Royal Neo",
    "TZ5": "Trident Z5",
    "TZ5R": "Trident Z5 RGB",
    "TZ5N": "Trident Z5 Neo",
    "TZ5NR": "Trident Z5 Neo RGB",
    "TZ5NX": "Trident Z5 Neo",
    "TZ5NXR": "Trident Z5 Neo RGB",
    "TZ5C": "Trident Z5 CK",
    "TZ5CR": "Trident Z5 CK RGB",
    "RM5": "Ripjaws M5 RGB",
    "RM5R": "Ripjaws M5 RGB",
    "RM5NR": "Ripjaws M5 Neo RGB",
    "RS5": "Ripjaws S5",
    "FX5": "Flare X5",
    "FX5X": "Flare X5",
    "IS": "Aegis 5",
    "ZR5": "Zeta R5",
    "ZR5N": "Zeta R5 Neo",
    "T5": "T5",
    "G5": "G5",
    "G5N": "G5 Neo",
}

_SERIES_NAME_ALIASES: Dict[str, str] = {
    "Aegis 5": "Aegis DDR5",
    "Flare X5X": "Flare X5",
    "Trident Z5 NeoX": "Trident Z5 Neo",
    "Trident Z5 NeoX RGB": "Trident Z5 Neo RGB",
    "Trident Z5 Royal NeoX": "Trident Z5 Royal Neo",
}

_TITLE_SERIES_ALIASES: tuple[tuple[str, str], ...] = (
    ("trident z5 royal neo", "Trident Z5 Royal Neo"),
    ("trident z5 royal", "Trident Z5 Royal"),
    ("trident z5 ck rgb", "Trident Z5 CK RGB"),
    ("trident z5 ck", "Trident Z5 CK"),
    ("trident z5 neo rgb", "Trident Z5 Neo RGB"),
    ("tz5 neo x rgb", "Trident Z5 Neo RGB"),
    ("tz5 neo rgb", "Trident Z5 Neo RGB"),
    ("trident z5 neo", "Trident Z5 Neo"),
    ("tridentz neo", "Trident Z5 Neo"),
    ("tz5 neo", "Trident Z5 Neo"),
    ("trident z5 rgb", "Trident Z5 RGB"),
    ("trident z5", "Trident Z5"),
    ("ripjaws m5 neo rgb", "Ripjaws M5 Neo RGB"),
    ("ripjaws m5 rgb", "Ripjaws M5 RGB"),
    ("ripjaws m5", "Ripjaws M5 RGB"),
    ("ripjaws s5", "Ripjaws S5"),
    ("flare x5", "Flare X5"),
    ("aegis ddr5", "Aegis DDR5"),
    ("aegis 5", "Aegis 5"),
    ("royal rgb", "Trident Z5 Royal"),
    ("g.skill flare", "Flare X5"),
)

_MEM_CATALOGS: Dict[str, Dict[str, Any]] = {}

# Curated fallback copied from https://www.klevv.com/ken/support/spec?product=... ((W) standing height in mm)
_KLEVV_DDR5_PRODUCTS: tuple[tuple[str, str], ...] = (
    ("cras_v_rgb_prime", "CRAS V RGB PRIME"),
    ("urbane_v_rgb", "URBANE V RGB"),
    ("cras_v_rgb", "CRAS V RGB"),
    ("cras_v_rgb_rog", "CRAS V RGB ROG"),
    ("bolt_v", "BOLT V"),
    ("fit_v", "FIT V"),
    ("cu_dimm", "STANDARD CUDIMM"),
    ("u_dimm", "STANDARD UDIMM"),
)

_DEFAULT_KLEVV_SERIES_HEIGHTS: Dict[str, float] = {
    "STANDARD UDIMM": 31.25,
    "STANDARD CUDIMM": 31.25,
    "FIT V": 33.21,
    "BOLT V": 34.0,
    "URBANE V RGB": 42.5,
    "CRAS V RGB": 44.0,
    "CRAS V RGB PRIME": 44.0,
    "CRAS V RGB ROG": 44.0,
}

_KLEVV_TITLE_SERIES_ALIASES: tuple[tuple[str, str], ...] = (
    ("cras v rgb prime", "CRAS V RGB PRIME"),
    ("cras v rgb rog", "CRAS V RGB ROG"),
    ("urbane v rgb", "URBANE V RGB"),
    ("urbane v", "URBANE V RGB"),
    ("cras v rgb", "CRAS V RGB"),
    ("cras v", "CRAS V RGB"),
    ("bolt v", "BOLT V"),
    ("fit v", "FIT V"),
    ("cudimm", "STANDARD CUDIMM"),
    ("udimm", "STANDARD UDIMM"),
)

# Verified from KLEVV official /ken/products_details/memory/Klevv_* ordering tables
_KLEVV_SUFFIX_LETTER_TO_SERIES: Dict[str, str] = {
    "L": "FIT V",
    "F": "FIT V",
    "K": "FIT V",
    "Q": "FIT V",
    "H": "BOLT V",
    "I": "BOLT V",
    "V": "URBANE V RGB",
    "M": "URBANE V RGB",
    "G": "CRAS V RGB",
    "J": "CRAS V RGB",
}

_VCOLOR_PRODUCTS: tuple[tuple[str, str], ...] = (
    ("https://www.v-color.net/products/manta-ddr5-32gb-dual-xsky-udimm-gaming-memory", "Manta XSky"),
    ("https://www.v-color.net/products/amd-ddr5-32gb-dual-xsky-rgb-udimm-gamingmemory", "Manta XSky RGB"),
    ("https://www.v-color.net/products/ddr5-manta-xfinity-rgb-gamingmemory-udimm", "Manta XFinity RGB"),
    ("https://www.v-color.net/products/oled-ddr5-manta-xot1-argb-gaming-memory", "Manta XOT1 OLED"),
)

_DEFAULT_VCOLOR_SERIES_HEIGHTS: Dict[str, float] = {
    "Manta XSky": 38.0,
    "Manta XSky RGB": 41.7,
    "Manta XPrism RGB": 41.7,
    "Manta XOT1 OLED": 41.7,
    "Manta XFinity RGB": 43.0,
}

# Verified directly via pdftotext on https://www.kingston.com/datasheets/KF5*.pdf
_DEFAULT_KINGSTON_SERIES_HEIGHTS: Dict[str, float] = {
    "FURY Beast": 34.9,
    "FURY Beast RGB": 42.23,
    "FURY Renegade": 39.2,
    "FURY Renegade RGB": 44.0,
    "FURY Renegade RGB CUDIMM": 45.0,
}

# Verified directly on https://www.teamgroupinc.com/en/product-detail/memory/... ((H) in mm)
_TEAMGROUP_PRODUCTS: tuple[tuple[str, str], ...] = (
    ("https://www.teamgroupinc.com/en/product-detail/memory/TEAMGROUP/elite-u-dimm-ddr5/elite-u-dimm-ddr5-TED5128G4800C40DC01/", "TEAMGROUP ELITE"),
    ("https://www.teamgroupinc.com/en/product-detail/memory/TEAMGROUP/elite-plus-u-dimm-ddr5-black/elite-plus-u-dimm-ddr5-black-TPBD5128G6000HC48DC01/", "TEAMGROUP ELITE PLUS"),
    ("https://www.teamgroupinc.com/en/product-detail/memory/T-CREATE/expert-u-dimm-ddr5-black/expert-u-dimm-ddr5-black-CTCED5128G6400HC42CDC01/", "T-CREATE EXPERT"),
    ("https://www.teamgroupinc.com/en/product-detail/memory/T-FORCE/vulcan-alpha-ull-ddr5-red/vulcan-alpha-ull-ddr5-red-FLURD532G6000HC28ADC01/", "T-FORCE VULCAN"),
    ("https://www.teamgroupinc.com/en/product-detail/memory/T-FORCE/delta-rgb-ddr5-black/delta-rgb-ddr5-black-FF3D532G6000HC38ADC01/", "T-FORCE DELTA RGB"),
    ("https://www.teamgroupinc.com/en/product-detail/memory/T-FORCE/xtreem-argb-ddr5-white/xtreem-argb-ddr5-white-FFAD596G6400HC32ADC01/", "T-FORCE XTREEM ARGB"),
    ("https://www.teamgroupinc.com/en/product-detail/memory/T-FORCE/xtreem-ddr5-black/xtreem-ddr5-black-FFXD548G7600HC36EDC01/", "T-FORCE XTREEM"),
)

_DEFAULT_TEAMGROUP_SERIES_HEIGHTS: Dict[str, float] = {
    "TEAMGROUP ELITE": 32.0,
    "TEAMGROUP ELITE PLUS": 31.25,
    "T-CREATE EXPERT": 32.0,
    "T-FORCE VULCAN": 32.7,
    "T-FORCE DELTA RGB": 46.1,
    "T-FORCE XTREEM ARGB": 48.5,
    "T-FORCE XTREEM": 48.8,
}

_TEAMGROUP_TITLE_SERIES_ALIASES: tuple[tuple[str, str], ...] = (
    ("t-create expert", "T-CREATE EXPERT"),
    ("elite plus", "TEAMGROUP ELITE PLUS"),
    ("elite", "TEAMGROUP ELITE"),
    ("xtreem argb", "T-FORCE XTREEM ARGB"),
    ("xtreem rgb", "T-FORCE XTREEM ARGB"),
    ("xtreem", "T-FORCE XTREEM"),
    ("delta", "T-FORCE DELTA RGB"),
    ("vulcan", "T-FORCE VULCAN"),
)


def _normalize_series_key(name: str) -> str:
    """Normalize FAQ series headings by stripping parenthetical notes and collapsing whitespace."""
    cleaned = re.sub(r"\([^)]*\)", "", name or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_gskill_faq_html(html: str) -> Dict[str, Any]:
    """Extract G.Skill DDR5 module heights (mm) and MPN series suffixes from FAQ HTML."""
    series_heights: Dict[str, float] = dict(_DEFAULT_GSKILL_SERIES_HEIGHTS)
    suffix_to_series: Dict[str, str] = dict(_DEFAULT_GSKILL_SUFFIX_TO_SERIES)

    if not html:
        return {
            "source_url": GSKILL_FAQ_URL,
            "series_heights": series_heights,
            "suffix_to_series": suffix_to_series,
            "parsed_from_live": False,
        }

    soup = BeautifulSoup(html, "lxml")
    parsed_heights: Dict[str, float] = {}
    parsed_suffixes: Dict[str, str] = {}

    for qa in soup.select(".qa-box .item, .item, .qa-item"):
        full_text = qa.get_text("\n", strip=True)
        info_el = qa.select_one(".qa-info") or qa
        info_text = info_el.get_text("\n", strip=True)

        # Q1: Module height table (restrict strictly to DDR5 Memory Series section)
        if "how tall are the memory modules" in full_text.lower() and "ddr5 memory series" in info_text.lower():
            in_ddr5 = False
            for raw_line in info_text.splitlines():
                line = raw_line.strip()
                low = line.lower()
                if "ddr5 memory series" in low:
                    in_ddr5 = True
                    continue
                if in_ddr5 and re.search(r"\bddr[234]\s+memory\s+series\b", low):
                    break
                if not in_ddr5:
                    continue
                m = re.match(r"^([A-Za-z0-9 .+_-]+?):\s*(\d+(?:\.\d+)?)\s*mm\b", line, flags=re.I)
                if m:
                    series_name = _normalize_series_key(m.group(1))
                    height_val = round(float(m.group(2)), 1)
                    if 25.0 <= height_val <= 70.0:
                        parsed_heights[series_name] = height_val

        # Q2: [DDR5] MPN nomenclature table (extract official suffix -> series mapping)
        if "naming convention" in full_text.lower() and "[ddr5]" in full_text.lower() and "series:" in info_text.lower():
            in_series = False
            for raw_line in info_text.splitlines():
                line = raw_line.strip()
                low = line.lower()
                if low == "series:" or low.startswith("series:"):
                    in_series = True
                    continue
                if in_series and (low.startswith("color:") or low.startswith("*")):
                    break
                if not in_series:
                    continue
                m = re.match(r"^([A-Z0-9]{2,8})\s*=\s*(.+)$", line)
                if m:
                    code = m.group(1).strip().upper()
                    series_name = _normalize_series_key(m.group(2))
                    if code and series_name:
                        parsed_suffixes[code] = series_name

    if parsed_heights:
        series_heights.update(parsed_heights)
        for alias, target in _SERIES_NAME_ALIASES.items():
            if target in parsed_heights and alias not in parsed_heights:
                series_heights[alias] = parsed_heights[target]
    if parsed_suffixes:
        suffix_to_series.update(parsed_suffixes)

    return {
        "source_url": GSKILL_FAQ_URL,
        "series_heights": series_heights,
        "suffix_to_series": suffix_to_series,
        "parsed_from_live": bool(parsed_heights),
    }


def parse_klevv_spec_html(html: str, series_label: Optional[str] = None) -> Optional[float]:
    """Extract standing height in mm from KLEVV's ``Dimension`` spec row (``L x W(height) x H``).

    Workaround:
        KLEVV labels horizontal slot length as ``(L)``, vertical module height (standing
        cooler-clearance axis) as ``(W)``, and PCB/spreader thickness as ``(H)``. Matching
        ``(H)`` would return ~8 mm thickness instead of ~33–49 mm height, so this extracts ``(W)``.
    """
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    # Workaround: decompose navigation menus first so header text never confuses regex context
    for nav in soup.select("header, nav, .menu_list, footer"):
        nav.decompose()
    text = soup.get_text(" ", strip=True)
    m = re.search(
        r"Dimension\b[^.\d]{0,40}\d+(?:\.\d+)?\s*\(\s*L\s*\)\s*[x×]\s*(\d+(?:\.\d+)?)\s*\(\s*W\s*\)\s*[x×]\s*\d+(?:\.\d+)?\s*\(\s*H\s*\)\s*\(?mm\)?",
        text,
        flags=re.I,
    )
    if not m:
        return None
    val = round(float(m.group(1)), 2)
    return val if 25.0 <= val <= 70.0 else None


def _load_disk_catalogs() -> Dict[str, Dict[str, Any]]:
    """Read multi-vendor dimension catalogs from ``data/dimensions_cache.json``."""
    if not DIMENSIONS_CACHE_PATH.exists():
        return {}
    try:
        raw = json.loads(DIMENSIONS_CACHE_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        # Migrate legacy single-brand G.Skill cache format cleanly if encountered
        if "series_heights" in raw and "suffix_to_series" in raw:
            return {"gskill": raw}
        return {k: v for k, v in raw.items() if isinstance(v, dict) and "series_heights" in v}
    except Exception:
        return {}


def _save_disk_catalogs(payload: Dict[str, Dict[str, Any]]) -> None:
    """Persist multi-vendor dimension catalogs atomically."""
    try:
        DIMENSIONS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = DIMENSIONS_CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(DIMENSIONS_CACHE_PATH)
    except Exception:
        pass


def _get_cached_catalog(
    brand_key: str,
    live_loader: Callable[[], Dict[str, Any]],
    fallback_loader: Callable[[], Dict[str, Any]],
    *,
    force_refresh: bool = False,
    allow_network: bool = True,
) -> Dict[str, Any]:
    """Shared cache-or-live loader for manufacturer dimension catalogs."""
    now = time.time()
    with _CACHE_LOCK:
        mem = _MEM_CATALOGS.get(brand_key)
        if not force_refresh and mem and (now - float(mem.get("fetched_at", 0))) < CACHE_TTL_SECONDS:
            return mem

        all_disk = _load_disk_catalogs()
        disk = None if force_refresh else all_disk.get(brand_key)
        if disk and (now - float(disk.get("fetched_at", 0))) < CACHE_TTL_SECONDS:
            _MEM_CATALOGS[brand_key] = disk
            return disk

        if allow_network:
            try:
                parsed = live_loader()
                if parsed and parsed.get("parsed_from_live"):
                    parsed["fetched_at"] = now
                    _MEM_CATALOGS[brand_key] = parsed
                    all_disk[brand_key] = parsed
                    _save_disk_catalogs(all_disk)
                    return parsed
            except Exception:
                pass

        if disk:
            _MEM_CATALOGS[brand_key] = disk
            return disk

        fallback = fallback_loader()
        fallback["fetched_at"] = now
        _MEM_CATALOGS[brand_key] = fallback
        return fallback


def _fetch_live_gskill_catalog() -> Dict[str, Any]:
    """Fetch G.Skill FAQ HTML politely and fall back to curated heights on non-200 responses."""
    resp = polite_get(GSKILL_FAQ_URL, headers=DEFAULT_HEADERS, timeout=10)
    if resp.status_code == 200 and resp.text:
        return parse_gskill_faq_html(resp.text)
    return parse_gskill_faq_html("")


def get_gskill_catalog(force_refresh: bool = False, allow_network: bool = True) -> Dict[str, Any]:
    """Return cached or freshly fetched G.Skill DDR5 module height and series catalog."""
    return _get_cached_catalog(
        "gskill",
        _fetch_live_gskill_catalog,
        lambda: parse_gskill_faq_html(""),
        force_refresh=force_refresh,
        allow_network=allow_network,
    )


def _fetch_series_pages_catalog(
    *,
    source_url: str,
    targets: tuple[tuple[str, str], ...],
    defaults: Dict[str, float],
    html_parser: Callable[[str], Optional[float]],
    max_workers: int = 3,
    timeout: int = 10,
    max_retries: int = 2,
) -> Dict[str, Any]:
    """Fetch a series-per-URL specification catalog concurrently via ``polite_get``."""
    series_heights: Dict[str, float] = dict(defaults)
    parsed_count = 0

    def _one(url: str, label: str) -> tuple[str, Optional[float], int]:
        """Fetch and parse one manufacturer series URL returning ``(series, height_mm, status)``."""
        resp = polite_get(url, headers=DEFAULT_HEADERS, timeout=timeout, max_retries=max_retries)
        if resp.status_code == 200 and resp.text:
            return (label, html_parser(resp.text), resp.status_code)
        return (label, None, resp.status_code)

    if max_workers == 1:
        for url, label in targets:
            try:
                _, val, status = _one(url, label)
            except Exception:
                val, status = None, 0
            if val is not None:
                series_heights[label] = val
                parsed_count += 1
            elif status in (403, 429, 503):
                break
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(_one, url, label) for url, label in targets]
            for fut in as_completed(futs):
                try:
                    label, val, _ = fut.result()
                except Exception:
                    val = None
                if val is not None:
                    series_heights[label] = val
                    parsed_count += 1

    return {
        "source_url": source_url,
        "series_heights": series_heights,
        "parsed_from_live": parsed_count > 0,
    }


def _fetch_live_klevv_catalog() -> Dict[str, Any]:
    """Fetch all configured KLEVV DDR5 spec pages and build the series-to-height map."""
    targets = tuple((f"{KLEVV_SPEC_URL}?product={slug}", label) for slug, label in _KLEVV_DDR5_PRODUCTS)
    return _fetch_series_pages_catalog(
        source_url=KLEVV_SPEC_URL,
        targets=targets,
        defaults=_DEFAULT_KLEVV_SERIES_HEIGHTS,
        html_parser=parse_klevv_spec_html,
    )


def get_klevv_catalog(force_refresh: bool = False, allow_network: bool = True) -> Dict[str, Any]:
    """Return cached or freshly fetched KLEVV DDR5 module height catalog."""
    return _get_cached_catalog(
        "klevv",
        _fetch_live_klevv_catalog,
        lambda: {
            "source_url": KLEVV_SPEC_URL,
            "series_heights": dict(_DEFAULT_KLEVV_SERIES_HEIGHTS),
            "parsed_from_live": False,
        },
        force_refresh=force_refresh,
        allow_network=allow_network,
    )


def parse_vcolor_spec_html(html: str) -> Optional[float]:
    """Extract standing height ``(H)`` in mm from V-Color Shopify product page HTML."""
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    m = re.search(
        r"Dimension\b[^.\n]{0,80}?(\d+(?:\.\d+)?)\s*(?:mm\s*)?\(\s*H\s*\)",
        text,
        flags=re.I,
    )
    if not m:
        return None
    val = round(float(m.group(1)), 2)
    return val if 25.0 <= val <= 70.0 else None


def get_vcolor_catalog(force_refresh: bool = False, allow_network: bool = True) -> Dict[str, Any]:
    """Return cached or freshly fetched V-Color DDR5 module height catalog."""
    return _get_cached_catalog(
        "vcolor",
        lambda: _fetch_series_pages_catalog(
            source_url=VCOLOR_SPEC_URL,
            targets=_VCOLOR_PRODUCTS,
            defaults=_DEFAULT_VCOLOR_SERIES_HEIGHTS,
            html_parser=parse_vcolor_spec_html,
            max_workers=1,
            timeout=6,
            max_retries=0,
        ),
        lambda: {
            "source_url": VCOLOR_SPEC_URL,
            "series_heights": dict(_DEFAULT_VCOLOR_SERIES_HEIGHTS),
            "parsed_from_live": False,
        },
        force_refresh=force_refresh,
        allow_network=allow_network,
    )


def _height_for_series(series_name: str, series_heights: Dict[str, float]) -> Optional[float]:
    """Look up series height using exact match, normalized aliases, or case-insensitive fallback."""
    if series_name in series_heights:
        return series_heights[series_name]
    aliased = _SERIES_NAME_ALIASES.get(series_name)
    if aliased and aliased in series_heights:
        return series_heights[aliased]
    low = series_name.lower()
    for name, val in series_heights.items():
        if name.lower() == low:
            return val
    return None


def resolve_gskill_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    form_factor: str = "UDIMM",
    catalog: Optional[Dict[str, Any]] = None,
) -> tuple[Optional[float], Optional[str], Optional[str]]:
    """Resolve ``(height_mm, dimm_series, height_source)`` for a G.Skill DDR5 desktop kit.

    Matches MPN series suffix first (per G.Skill FAQ nomenclature) and falls back to title
    series names when no MPN suffix is available.
    """
    if (form_factor or "").upper() == "SODIMM":
        return (None, None, None)

    is_gskill = (brand or "").lower() == "g.skill" or (mpn or "").upper().startswith("F5-")
    if not is_gskill:
        return (None, None, None)

    cat = catalog or get_gskill_catalog()
    series_heights: Dict[str, float] = cat.get("series_heights") or _DEFAULT_GSKILL_SERIES_HEIGHTS
    suffix_to_series: Dict[str, str] = cat.get("suffix_to_series") or _DEFAULT_GSKILL_SUFFIX_TO_SERIES

    # 1. Primary: Official MPN series suffix decode (e.g. F5-6000J3038F16GX2-TZ5NR -> Trident Z5 Neo RGB)
    if mpn:
        m = re.match(r"^F5-[A-Z0-9]+-([A-Z0-9]+)$", mpn.strip().upper())
        if m:
            suffix = m.group(1)
            for code in sorted(suffix_to_series.keys(), key=lambda c: (-len(c), c)):
                if suffix.startswith(code):
                    series_name = suffix_to_series[code]
                    h = _height_for_series(series_name, series_heights)
                    if h is not None:
                        return (h, series_name, "G.Skill FAQ")

    # 2. Fallback: explicit G.Skill DDR5 series name in listing title
    low_title = (title or "").lower()
    for needle, series_name in _TITLE_SERIES_ALIASES:
        if needle in low_title:
            h = _height_for_series(series_name, series_heights)
            if h is not None:
                return (h, series_name, "G.Skill FAQ")

    return (None, None, None)


def resolve_klevv_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    form_factor: str = "UDIMM",
    catalog: Optional[Dict[str, Any]] = None,
) -> tuple[Optional[float], Optional[str], Optional[str]]:
    """Resolve ``(height_mm, dimm_series, height_source)`` for a KLEVV DDR5 desktop kit.

    Matches explicit series names in listing titles first (because KLEVV does not publish
    an official MPN suffix chart on ``/ken/support/spec``), falling back to observed ``KD5...``
    trailing letters only when the title omits the series name.
    """
    if (form_factor or "").upper() == "SODIMM":
        return (None, None, None)

    is_klevv = (brand or "").lower() == "klevv" or (mpn or "").upper().startswith("KD5")
    if not is_klevv:
        return (None, None, None)

    cat = catalog or get_klevv_catalog()
    series_heights: Dict[str, float] = cat.get("series_heights") or _DEFAULT_KLEVV_SERIES_HEIGHTS

    # 1. Primary: explicit KLEVV series name in title (longest match first)
    low_title = (title or "").lower()
    for needle, series_name in _KLEVV_TITLE_SERIES_ALIASES:
        if needle in low_title:
            h = _height_for_series(series_name, series_heights)
            if h is not None:
                return (h, series_name, "KLEVV Spec")

    # 2. Fallback: trailing MPN letter (e.g. KD5AGU880-60A300L -> FIT V)
    if mpn:
        m = re.match(r"^KD5[A-Z0-9]+-[A-Z0-9]+([A-Z])$", mpn.strip().upper())
        if m:
            series_name = _KLEVV_SUFFIX_LETTER_TO_SERIES.get(m.group(1))
            if series_name:
                h = _height_for_series(series_name, series_heights)
                if h is not None:
                    return (h, series_name, "KLEVV Spec")

    return (None, None, None)


def resolve_vcolor_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    rgb: Optional[bool] = None,
    form_factor: str = "UDIMM",
    catalog: Optional[Dict[str, Any]] = None,
) -> tuple[Optional[float], Optional[str], Optional[str], Optional[str]]:
    """Resolve ``(height_mm, dimm_series, height_source, height_warning)`` for a V-Color kit.

    Flags series with published-vs-third-party height discrepancies (e.g. Manta XSky RGB
    ``41.7 mm`` on ``v-color.net`` vs ``43 mm`` cited externally) and series whose dimensions
    are omitted from V-Color's product page (``Manta XFinity+ OLED`` / ``XFinity OLED``).
    """
    if (form_factor or "").upper() == "SODIMM":
        return (None, None, None, None)

    up_mpn = (mpn or "").strip().upper()
    is_vcolor = (brand or "").lower() == "v-color" or up_mpn.startswith(("TMX", "OTMX"))
    if not is_vcolor:
        return (None, None, None, None)

    cat = catalog or get_vcolor_catalog()
    series_heights: Dict[str, float] = cat.get("series_heights") or _DEFAULT_VCOLOR_SERIES_HEIGHTS
    low_title = (title or "").lower()
    has_rgb = bool(rgb) or "rgb" in low_title or "argb" in low_title

    # 1. XFinity+ / XFinity OLED: dimensions omitted from V-Color's OLED XFinity+ page
    if up_mpn.startswith(("OTMXFL", "OTMXFAL")) or "xfinity oled" in low_title or "xfinity+" in low_title:
        return (
            None,
            "Manta XFinity+ OLED",
            "V-Color Spec",
            "Height not published on V-Color's OLED XFinity+ page (non-OLED Manta XFinity RGB is 43 mm).",
        )

    # 2. Manta XOT1 OLED RGB (confirmed 41.7 mm on v-color.net)
    if up_mpn.startswith("OTMXT1") or "xot1" in low_title:
        h = _height_for_series("Manta XOT1 OLED", series_heights)
        return (h, "Manta XOT1 OLED", "V-Color Spec", None)

    # 3. Manta XFinity RGB (UDIMM / CUDIMM) -> confirmed 43 mm on v-color.net
    if up_mpn.startswith(("TMXFL", "TMXFCL", "TMXFA")) or "xfinity" in low_title:
        h = _height_for_series("Manta XFinity RGB", series_heights)
        return (h, "Manta XFinity RGB", "V-Color Spec", None)

    # 4. Manta XPrism RGB -> 41.7 mm
    if up_mpn.startswith("TMXP") or "xprism" in low_title:
        h = _height_for_series("Manta XPrism RGB", series_heights)
        return (h, "Manta XPrism RGB", "V-Color Spec", None)

    # 5. Manta XSky RGB vs Non-RGB
    if up_mpn.startswith(("TMXSAL", "TMXSL")) or ("xsky" in low_title and has_rgb):
        h = _height_for_series("Manta XSky RGB", series_heights)
        return (
            h,
            "Manta XSky RGB",
            "V-Color Spec",
            "Verified 41.7 mm on v-color.net; some third-party specs cite 43 mm — allow 43 mm clearance if tight.",
        )

    if up_mpn.startswith(("TMXSO", "TMXSAO")) or "xsky" in low_title:
        h = _height_for_series("Manta XSky", series_heights)
        return (h, "Manta XSky", "V-Color Spec", None)

    return (None, None, None, None)


def parse_kingston_datasheet_height(text: str) -> Optional[float]:
    """Extract module height in mm from Kingston PDF text (e.g. ``Height 1.37” (34.9mm)``)."""
    if not text:
        return None
    m = re.search(r"\bHeight\b[^(\n]{0,30}\(\s*(\d+(?:\.\d+)?)\s*mm\s*\)", text, flags=re.I)
    if not m:
        return None
    val = round(float(m.group(1)), 2)
    return val if 25.0 <= val <= 70.0 else None


def resolve_kingston_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    rgb: Optional[bool] = None,
    form_factor: str = "UDIMM",
) -> tuple[Optional[float], Optional[str], Optional[str], Optional[str]]:
    """Resolve ``(height_mm, dimm_series, height_source, height_warning)`` for Kingston FURY DDR5."""
    if (form_factor or "").upper() == "SODIMM":
        return (None, None, None, None)

    kg = decode_kingston_mpn(mpn)
    if kg:
        if kg["form_factor"] == "SODIMM":
            return (None, None, None, None)
        if kg["series_code"] == "B":
            series = "FURY Beast RGB" if kg["is_rgb"] else "FURY Beast"
            return (_DEFAULT_KINGSTON_SERIES_HEIGHTS[series], series, "Kingston PDF", None)
        if kg["series_code"] == "R":
            if kg["is_rgb"]:
                series = "FURY Renegade RGB CUDIMM" if kg["is_cudimm"] else "FURY Renegade RGB"
            else:
                series = "FURY Renegade"
            return (_DEFAULT_KINGSTON_SERIES_HEIGHTS[series], series, "Kingston PDF", None)
        return (None, kg["series_name"], None, None)

    is_kingston = (brand or "").lower() == "kingston" or (mpn or "").upper().startswith("KF5")
    if not is_kingston:
        return (None, None, None, None)

    low_title = (title or "").lower()
    has_rgb = bool(rgb) or "rgb" in low_title or "argb" in low_title
    is_cudimm = "cudimm" in low_title or "cu-dimm" in low_title
    if "renegade" in low_title:
        if has_rgb:
            series = "FURY Renegade RGB CUDIMM" if is_cudimm else "FURY Renegade RGB"
        else:
            series = "FURY Renegade"
        return (_DEFAULT_KINGSTON_SERIES_HEIGHTS[series], series, "Kingston PDF", None)
    if "beast" in low_title:
        series = "FURY Beast RGB" if has_rgb else "FURY Beast"
        return (_DEFAULT_KINGSTON_SERIES_HEIGHTS[series], series, "Kingston PDF", None)
    return (None, None, None, None)


def parse_teamgroup_spec_html(html: str) -> Optional[float]:
    """Extract standing height ``(H)`` in mm from TeamGroup DDR5 product page HTML."""
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "header", "nav", "footer"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    m = re.search(
        r"\bDimensions?\b[^.\n]{0,40}?(\d+(?:\.\d+)?)\s*\(\s*H\s*\)\s*[x×]\s*\d+(?:\.\d+)?\s*\(\s*L\s*\)",
        text,
        flags=re.I,
    )
    if not m:
        return None
    val = round(float(m.group(1)), 2)
    return val if 25.0 <= val <= 70.0 else None


def get_teamgroup_catalog(force_refresh: bool = False, allow_network: bool = True) -> Dict[str, Any]:
    """Return cached or freshly fetched TeamGroup DDR5 module height catalog."""
    return _get_cached_catalog(
        "teamgroup",
        lambda: _fetch_series_pages_catalog(
            source_url=TEAMGROUP_SPEC_URL,
            targets=_TEAMGROUP_PRODUCTS,
            defaults=_DEFAULT_TEAMGROUP_SERIES_HEIGHTS,
            html_parser=parse_teamgroup_spec_html,
            max_workers=2,
            timeout=8,
            max_retries=0,
        ),
        lambda: {
            "source_url": TEAMGROUP_SPEC_URL,
            "series_heights": dict(_DEFAULT_TEAMGROUP_SERIES_HEIGHTS),
            "parsed_from_live": False,
        },
        force_refresh=force_refresh,
        allow_network=allow_network,
    )


def resolve_teamgroup_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    rgb: Optional[bool] = None,
    form_factor: str = "UDIMM",
    catalog: Optional[Dict[str, Any]] = None,
) -> tuple[Optional[float], Optional[str], Optional[str], Optional[str]]:
    """Resolve ``(height_mm, dimm_series, height_source, height_warning)`` for TeamGroup DDR5."""
    low_title = (title or "").lower()
    if (form_factor or "").upper() == "SODIMM" or "so-dimm" in low_title or "sodimm" in low_title:
        return (None, None, None, None)

    cat = catalog or get_teamgroup_catalog()
    series_heights: Dict[str, float] = cat.get("series_heights") or _DEFAULT_TEAMGROUP_SERIES_HEIGHTS

    tg = decode_teamgroup_mpn(mpn)
    if tg:
        if tg["form_factor"] == "SODIMM":
            return (None, None, None, None)
        series = tg["series_family"]
        h = _height_for_series(series, series_heights)
        if h is not None:
            return (h, series, "TeamGroup Spec", None)

    is_tg = (brand or "").lower() in ("teamgroup", "team group") or any(
        k in low_title for k in ("teamgroup", "team group", "t-force", "t-create")
    )
    if not is_tg:
        return (None, None, None, None)

    for needle, series_name in _TEAMGROUP_TITLE_SERIES_ALIASES:
        if needle in low_title:
            if series_name == "T-FORCE XTREEM" and (bool(rgb) or "rgb" in low_title or "argb" in low_title):
                series_name = "T-FORCE XTREEM ARGB"
            h = _height_for_series(series_name, series_heights)
            if h is not None:
                return (h, series_name, "TeamGroup Spec", None)

    return (None, None, None, None)


def resolve_siliconpower_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    rgb: Optional[bool] = None,
    form_factor: str = "UDIMM",
) -> tuple[Optional[float], Optional[str], Optional[str], Optional[str]]:
    """Resolve ``(height_mm, dimm_series, height_source, height_warning)`` for Silicon Power DDR5."""
    low_title = (title or "").lower()
    if (form_factor or "").upper() == "SODIMM" or "so-dimm" in low_title or "sodimm" in low_title:
        return (None, None, None, None)

    up_mpn = (mpn or "").upper()
    is_sp = (brand or "").lower() == "silicon power" or "silicon power" in low_title or "xpower" in low_title or up_mpn.startswith("SP0")
    if not is_sp:
        return (None, None, None, None)

    has_rgb = bool(rgb) or "rgb" in low_title or "argb" in low_title
    if "pulse" in low_title:
        return (_DEFAULT_SILICONPOWER_SERIES_HEIGHTS["XPOWER Pulse"], "XPOWER Pulse", "Silicon Power Spec", None)
    if "storm" in low_title:
        return (_DEFAULT_SILICONPOWER_SERIES_HEIGHTS["XPOWER Storm RGB"], "XPOWER Storm RGB", "Silicon Power Spec", None)
    if "cyclone" in low_title:
        return (_DEFAULT_SILICONPOWER_SERIES_HEIGHTS["XPOWER Cyclone RGB"], "XPOWER Cyclone RGB", "Silicon Power Spec", None)
    if "zenith" in low_title:
        series = "XPOWER Zenith RGB" if has_rgb else "XPOWER Zenith"
        return (_DEFAULT_SILICONPOWER_SERIES_HEIGHTS[series], series, "Silicon Power Spec", None)
    return (None, None, None, None)


def resolve_patriot_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    rgb: Optional[bool] = None,
    form_factor: str = "UDIMM",
) -> tuple[Optional[float], Optional[str], Optional[str], Optional[str]]:
    """Resolve ``(height_mm, dimm_series, height_source, height_warning)`` for Patriot / Viper DDR5."""
    low_title = (title or "").lower()
    if (form_factor or "").upper() == "SODIMM" or "so-dimm" in low_title or "sodimm" in low_title:
        return (None, None, None, None)

    pt = decode_patriot_mpn(mpn)
    if pt and pt["form_factor"] == "SODIMM":
        return (None, None, None, None)

    title_series: Optional[str] = None
    for needle, series_name in _PATRIOT_TITLE_SERIES_ALIASES:
        if needle in low_title:
            title_series = series_name
            break

    is_patriot = (
        pt is not None
        or (brand or "").lower() == "patriot"
        or "patriot" in low_title
        or "viper" in low_title
    )
    if not is_patriot:
        return (None, None, None, None)

    has_rgb = bool(rgb) or "rgb" in low_title or "argb" in low_title
    if pt:
        h_mm = pt["height_mm"]
        series = pt["series_name"]
        warn: Optional[str] = None
        if title_series:
            t_h = _DEFAULT_PATRIOT_SERIES_HEIGHTS.get(title_series)
            if t_h is not None and abs(t_h - h_mm) >= 0.5:
                warn = (
                    f"Series/Height mismatch: MPN '{mpn}' maps to {series} ({h_mm:g} mm) "
                    f"while title suggests {title_series} ({t_h:g} mm)."
                )
        return (h_mm, series, "Patriot MPN / Spec", warn)

    if title_series:
        resolved = title_series
        if has_rgb and f"{title_series} RGB" in _DEFAULT_PATRIOT_SERIES_HEIGHTS:
            resolved = f"{title_series} RGB"
        return (
            _DEFAULT_PATRIOT_SERIES_HEIGHTS[resolved],
            resolved,
            "Patriot Product Sheet",
            None,
        )

    return (None, None, None, None)


_JEDEC_BARE_PCB_HEIGHT_MM = 31.25


def resolve_origin_storage_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    rgb: Optional[bool] = None,
    form_factor: str = "UDIMM",
) -> tuple[Optional[float], Optional[str], Optional[str], Optional[str]]:
    """Resolve ``31.25 mm`` JEDEC MO-329 bare-PCB height for Origin Storage OEM UDIMM modules."""
    low_title = (title or "").lower()
    if (form_factor or "").upper() == "SODIMM" or "so-dimm" in low_title or "sodimm" in low_title:
        return (None, None, None, None)

    up_mpn = (mpn or "").strip().upper()
    is_origin = (brand or "").lower() == "origin storage" or "origin storage" in low_title or up_mpn.endswith("-OS")
    if not is_origin:
        return (None, None, None, None)

    has_heatsink_series = bool(rgb) or any(
        tok in low_title
        for tok in (
            "rgb",
            "argb",
            "beast",
            "renegade",
            "vengeance",
            "dominator",
            "trident",
            "flare",
            "ripjaws",
            "lancer",
            "t-force",
            "vulcan",
            "delta",
            "viper",
        )
    )
    if has_heatsink_series:
        return (None, None, None, None)

    return (_JEDEC_BARE_PCB_HEIGHT_MM, "Origin Storage OEM Bare PCB (JEDEC)", "JEDEC MO-329 Bare PCB", None)


_BIWIN_SERIES_HEIGHTS: Dict[str, tuple[float, str, str]] = {
    "dw100": (50.2, "Black Opal DW100 RGB", "Biwin Official Spec"),
    "hx100": (47.0, "Black Opal HX100", "Biwin Official Spec"),
    "ru200": (31.25, "Biwin RU200", "Biwin Official Spec"),
    "vortex": (47.3, "Origin Code Vortex RGB", "Origin Code / Biwin Spec"),
}


def resolve_biwin_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    form_factor: str = "UDIMM",
) -> tuple[Optional[float], Optional[str], Optional[str], Optional[str]]:
    """Resolve official DDR5 module height (mm) for Biwin and Origin Code (``MEM-BWN``) series."""
    low_title = (title or "").lower()
    if (form_factor or "").upper() == "SODIMM" or "so-dimm" in low_title or "sodimm" in low_title or "rs200" in low_title:
        return (None, None, None, None)

    up_mpn = (mpn or "").strip().upper()
    is_biwin = (
        (brand or "").lower() == "biwin"
        or "biwin" in low_title
        or "origin code" in low_title
        or up_mpn.startswith("OCL")
        or any(k in low_title for k in ("dw100", "hx100", "ru200"))
    )
    if not is_biwin:
        return (None, None, None, None)

    for key, spec in _BIWIN_SERIES_HEIGHTS.items():
        if key in low_title or (key == "vortex" and up_mpn.startswith("OCL")):
            return (spec[0], spec[1], spec[2], None)

    return (None, None, None, None)


_DEFAULT_ADATA_SERIES_HEIGHTS: Dict[str, float] = {
    "ADATA Premier": 31.25,
    "XPG Lancer Blade": 33.8,
    "XPG Lancer Blade RGB": 40.0,
    "XPG Armax": 39.49,
    "XPG Armax RGB": 39.5,
    "XPG Armax Awaken RGB": 45.1,
    "XPG Lancer": 40.0,
    "XPG Lancer RGB": 43.56,
    "XPG Lancer Neon": 45.18,
    "XPG Lancer Neon RGB": 45.18,
    "XPG NovaKey": 45.5,
    "XPG NovaKey RGB": 45.5,
}

# Verified HTTP 200 XPG UK series pages (?tab=spec) and official assets.adata.com datasheet PDFs
XPG_SERIES_REFS: Dict[str, tuple[str, str, str]] = {
    # series_key -> (series_name, uk_spec_url, datasheet_pdf_url)
    "lancer_blade": (
        "XPG Lancer Blade",
        "https://www.xpg.com/uk/xpg/dram-modules-lancer-blade-ddr5?tab=spec",
        "https://assets.adata.com/storage/downloadfile/datasheet_xpg_lancer_blade_ddr5_memory_20261118.pdf",
    ),
    "lancer_blade_rgb": (
        "XPG Lancer Blade RGB",
        "https://www.xpg.com/uk/xpg/dram-modules-lancer-blade-rgb-ddr5?tab=spec",
        "https://assets.adata.com/storage/downloadfile/datasheet_xpg_lancer_blade_rgb_ddr5_memory_20261120.pdf",
    ),
    "lancer": (
        "XPG Lancer",
        "https://www.xpg.com/uk/xpg/dram-modules-lancer-ddr5?tab=spec",
        "https://assets.adata.com/storage/downloadfile/datasheet_xpg_lancer_ddr5_memory_20261118.pdf",
    ),
    "lancer_rgb": (
        "XPG Lancer RGB",
        "https://www.xpg.com/uk/xpg/dram-modules-lancer-rgb-ddr5?tab=spec",
        "https://assets.adata.com/storage/downloadfile/datasheet_xpg_lancer_rgb_ddr5_memory_20261118.pdf",
    ),
    "lancer_neon_rgb": (
        "XPG Lancer Neon RGB",
        "https://www.xpg.com/uk/xpg/dram-modules-lancer-neon-rgb-ddr5?tab=spec",
        "https://assets.adata.com/storage/downloadfile/datasheet_xpg_lancer_neon_rgb_ddr5_memory_20250924_v1.pdf",
    ),
    "armax": (
        "XPG Armax",
        "https://www.xpg.com/uk/xpg/dram-modules-armax-ddr5?tab=spec",
        "https://assets.adata.com/storage/downloadfile/datasheet_xpg_armax_ddr5_memory_20261118.pdf",
    ),
    "armax_rgb": (
        "XPG Armax RGB",
        "https://www.xpg.com/uk/xpg/dram-modules-armax-rgb-ddr5?tab=spec",
        "https://assets.adata.com/storage/downloadfile/datasheet_xpg_armax_rgb_ddr5_memory_20261118.pdf",
    ),
    "armax_awaken_rgb": (
        "XPG Armax Awaken RGB",
        "https://www.xpg.com/uk/xpg/computer-memory-armax-awaken-rgb-ddr5-memory-module?tab=spec",
        "https://assets.adata.com/storage/downloadfile/datasheet_xpg_armax_awaken_rgb_ddr5_memory_20261201.pdf",
    ),
    "novakey_rgb": (
        "XPG NovaKey RGB",
        "https://www.xpg.com/uk/xpg/computer-memory-novakey-rgb-ddr5-memory?tab=spec",
        "https://assets.adata.com/storage/downloadfile/datasheet_xpg_novakey_rgb_ddr5_memory_20261118_v2.pdf",
    ),
}

# Ordered most-specific first so "Lancer Blade RGB" beats "Lancer Blade" and "Lancer".
_ADATA_TITLE_SERIES_ALIASES: tuple[tuple[str, str], ...] = (
    ("lancer blade rgb", "XPG Lancer Blade RGB"),
    ("lancer blade", "XPG Lancer Blade"),
    ("lancer neon rgb", "XPG Lancer Neon RGB"),
    ("lancer neon", "XPG Lancer Neon RGB"),
    ("lancer rgb", "XPG Lancer RGB"),
    ("novakey rgb", "XPG NovaKey RGB"),
    ("novakey", "XPG NovaKey"),
    ("armax awaken", "XPG Armax Awaken RGB"),
    ("armax rgb", "XPG Armax RGB"),
    ("armax", "XPG Armax"),
    ("lancer", "XPG Lancer"),
    ("premier", "ADATA Premier"),
)


def resolve_adata_height(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    rgb: Optional[bool] = None,
    form_factor: str = "UDIMM",
) -> tuple[Optional[float], Optional[str], Optional[str], Optional[str]]:
    """Resolve ``(height_mm, dimm_series, height_source, height_warning)`` for ADATA / XPG DDR5."""
    low_title = (title or "").lower()
    if (form_factor or "").upper() == "SODIMM" or "so-dimm" in low_title or "sodimm" in low_title:
        return (None, None, None, None)

    ad = decode_adata_mpn(mpn)
    if ad and ad["form_factor"] == "SODIMM":
        return (None, None, None, None)

    title_series: Optional[str] = None
    for needle, sname in _ADATA_TITLE_SERIES_ALIASES:
        if needle in low_title:
            title_series = sname
            break

    is_adata = (
        ad is not None
        or "adata" in (brand or "").lower()
        or "adata" in low_title
        or "xpg" in low_title
    )
    if not is_adata:
        return (None, None, None, None)

    has_rgb = bool(rgb) or "rgb" in low_title or "argb" in low_title
    if ad and ad["height_mm"] is not None:
        h_mm = ad["height_mm"]
        series = ad["series_name"]
        warn: Optional[str] = None
        if title_series:
            # Lift non-RGB title alias to RGB height when listing explicitly specifies RGB
            eff_title_series = f"{title_series} RGB" if (has_rgb and not title_series.endswith("RGB") and f"{title_series} RGB" in _DEFAULT_ADATA_SERIES_HEIGHTS) else title_series
            t_h = _DEFAULT_ADATA_SERIES_HEIGHTS.get(eff_title_series)
            if t_h is not None and abs(t_h - h_mm) >= 0.5:
                warn = (
                    f"Series/Height mismatch: MPN '{mpn}' maps to {series} ({h_mm:g} mm) "
                    f"while title suggests {eff_title_series} ({t_h:g} mm)."
                )
        return (h_mm, series, "ADATA MPN / Spec", warn)

    if title_series:
        resolved = title_series
        if has_rgb and not resolved.endswith("RGB") and f"{resolved} RGB" in _DEFAULT_ADATA_SERIES_HEIGHTS:
            resolved = f"{resolved} RGB"
        return (
            _DEFAULT_ADATA_SERIES_HEIGHTS[resolved],
            resolved,
            "ADATA Spec",
            None,
        )

    return (None, None, None, None)


def enrich_listings_dimensions(listings: Iterable[Any], allow_network: bool = True) -> None:
    """Attach verified heights, series names, and MPN/height conflict warnings to listings."""
    items = list(listings)
    if not items:
        return
    gskill_catalog = get_gskill_catalog(allow_network=allow_network)
    klevv_catalog = get_klevv_catalog(allow_network=allow_network)
    vcolor_catalog = get_vcolor_catalog(allow_network=allow_network)
    teamgroup_catalog = get_teamgroup_catalog(allow_network=allow_network)

    for item in items:
        is_dict = isinstance(item, dict)
        title = item.get("title", "") if is_dict else item.title
        mpn = item.get("mpn") if is_dict else item.mpn
        if not mpn and title:
            parsed = extract_mpn(title)
            if parsed:
                mpn = parsed
                if is_dict:
                    item["mpn"] = parsed
                else:
                    item.mpn = parsed

        brand = item.get("brand") if is_dict else item.brand
        rgb = item.get("rgb") if is_dict else item.rgb
        speed_mt = item.get("speed_mt") if is_dict else item.speed_mt
        cas_latency = item.get("cas_latency") if is_dict else item.cas_latency
        timings = item.get("timings") if is_dict else item.timings
        capacity_gb = item.get("capacity_gb") if is_dict else item.capacity_gb
        form_factor = (item.get("form_factor") if is_dict else item.form_factor) or "UDIMM"

        # Workaround: Backfill brand/RGB/colour on cached dict snapshots loaded from disk so UI
        # filters and badges stay populated across restarts without forcing a live UK rescan.
        kg = decode_kingston_mpn(mpn)
        tg = decode_teamgroup_mpn(mpn) if not kg else None
        cm = decode_corsair_mpn(mpn) if not (kg or tg) else None
        pt = decode_patriot_mpn(mpn) if not (kg or tg or cm) else None
        kv = decode_klevv_mpn(mpn) if not (kg or tg or cm or pt) else None
        ad = decode_adata_mpn(mpn) if not (kg or tg or cm or pt or kv) else None
        if cm and (not brand or brand == "Other"):
            brand = "Corsair"
            if is_dict:
                item["brand"] = "Corsair"
            else:
                item.brand = "Corsair"
        elif pt and (not brand or brand == "Other"):
            brand = "Patriot"
            if is_dict:
                item["brand"] = "Patriot"
            else:
                item.brand = "Patriot"
        elif kv and (not brand or brand == "Other"):
            brand = "Klevv"
            if is_dict:
                item["brand"] = "Klevv"
            else:
                item.brand = "Klevv"
        elif ad and (not brand or brand == "Other"):
            brand = ad["brand"]
            if is_dict:
                item["brand"] = brand
            else:
                item.brand = brand
        if ad and cas_latency is None and ad["cas_latency"] is not None:
            cas_latency = ad["cas_latency"]
            timings = f"CL{cas_latency}"
            lat_ns = compute_latency_ns(speed_mt, cas_latency)
            if is_dict:
                item["cas_latency"] = cas_latency
                if not item.get("timings"):
                    item["timings"] = timings
                if not item.get("timings_source"):
                    item["timings_source"] = "MPN Decode"
                if item.get("latency_ns") is None and lat_ns is not None:
                    item["latency_ns"] = lat_ns
            else:
                item.cas_latency = cas_latency
                if not item.timings:
                    item.timings = timings
                if not item.timings_source:
                    item.timings_source = "MPN Decode"
                if item.latency_ns is None and lat_ns is not None:
                    item.latency_ns = lat_ns
        if (
            (kg and kg["is_rgb"])
            or (tg and tg["is_rgb"])
            or (cm and cm["is_rgb"])
            or (pt and pt["is_rgb"])
            or (kv and kv["is_rgb"])
            or (ad and ad["is_rgb"])
        ) and not rgb:
            rgb = True
            if is_dict:
                item["rgb"] = True
            else:
                item.rgb = True

        mpn_warn = detect_mpn_warning(
            title=title,
            mpn=mpn,
            reported_speed_mt=speed_mt,
            reported_cas=cas_latency,
            reported_timings=timings,
            reported_capacity_gb=capacity_gb,
        )
        existing_col = item.get("color") if is_dict else item.color
        if not existing_col:
            col, col_src, col_warn = extract_module_color(
                title=title,
                mpn=mpn,
                brand=brand,
            )
            if col:
                if is_dict:
                    item["color"] = col
                    item["color_source"] = col_src
                    if col_warn and not item.get("color_warning"):
                        item["color_warning"] = col_warn
                else:
                    item.color = col
                    item.color_source = col_src
                    if col_warn and not item.color_warning:
                        item.color_warning = col_warn
        if mpn_warn:
            existing_warn = item.get("mpn_warning") if is_dict else item.mpn_warning
            if not existing_warn:
                if is_dict:
                    item["mpn_warning"] = mpn_warn
                else:
                    item.mpn_warning = mpn_warn
            elif mpn_warn not in existing_warn:
                merged = f"{existing_warn} {mpn_warn}"
                if is_dict:
                    item["mpn_warning"] = merged
                else:
                    item.mpn_warning = merged

        h_warn: Optional[str] = None
        h, series_name, src = resolve_gskill_height(
            title=title,
            mpn=mpn,
            brand=brand,
            form_factor=form_factor,
            catalog=gskill_catalog,
        )
        if h is None:
            h, series_name, src = resolve_klevv_height(
                title=title,
                mpn=mpn,
                brand=brand,
                form_factor=form_factor,
                catalog=klevv_catalog,
            )
        if h is None:
            h, series_name, src, h_warn = resolve_vcolor_height(
                title=title,
                mpn=mpn,
                brand=brand,
                rgb=rgb,
                form_factor=form_factor,
                catalog=vcolor_catalog,
            )
        if h is None and not h_warn:
            h, series_name, src, h_warn = resolve_kingston_height(
                title=title,
                mpn=mpn,
                brand=brand,
                rgb=rgb,
                form_factor=form_factor,
            )
        if h is None and not h_warn:
            h, series_name, src, h_warn = resolve_teamgroup_height(
                title=title,
                mpn=mpn,
                brand=brand,
                rgb=rgb,
                form_factor=form_factor,
                catalog=teamgroup_catalog,
            )
        if h is None and not h_warn:
            h, series_name, src, h_warn = resolve_siliconpower_height(
                title=title,
                mpn=mpn,
                brand=brand,
                rgb=rgb,
                form_factor=form_factor,
            )
        if h is None and not h_warn:
            h, series_name, src, h_warn = resolve_patriot_height(
                title=title,
                mpn=mpn,
                brand=brand,
                rgb=rgb,
                form_factor=form_factor,
            )
        if h is None and not h_warn:
            h, series_name, src, h_warn = resolve_origin_storage_height(
                title=title,
                mpn=mpn,
                brand=brand,
                rgb=rgb,
                form_factor=form_factor,
            )
        if h is None and not h_warn:
            h, series_name, src, h_warn = resolve_biwin_height(
                title=title,
                mpn=mpn,
                brand=brand,
                form_factor=form_factor,
            )
        if h is None and not h_warn:
            h, series_name, src, h_warn = resolve_adata_height(
                title=title,
                mpn=mpn,
                brand=brand,
                rgb=rgb,
                form_factor=form_factor,
            )
        if h is None and not h_warn:
            continue

        if is_dict:
            if h is not None and item.get("height_mm") is None:
                item["height_mm"] = h
                item["dimm_series"] = series_name
                item["height_source"] = src
            elif series_name and not item.get("dimm_series"):
                item["dimm_series"] = series_name
                item["height_source"] = src
            if h_warn and not item.get("height_warning"):
                item["height_warning"] = h_warn
        else:
            if h is not None and item.height_mm is None:
                item.height_mm = h
                item.dimm_series = series_name
                item.height_source = src
            elif series_name and not item.dimm_series:
                item.dimm_series = series_name
                item.height_source = src
            if h_warn and not item.height_warning:
                item.height_warning = h_warn
