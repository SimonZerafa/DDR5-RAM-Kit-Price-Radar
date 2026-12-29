"""DDR5 desktop memory specification parser, domain models, and baseline anomaly detectors.

Responsibilities:
    - Filter out non-desktop/non-kit hardware (laptops, full PCs, ECC RDIMMs, spares/repairs).
    - Parse kit configurations (``1x16GB``, ``1x24GB``, ``1x32GB``, ``2x8GB``, ``2x16GB``,
      ``2x24GB``, ``2x32GB``, ``2x64GB``), MT/s transfer speeds (``4000``–``10000+`` via title
      tokens, ``PC5-xxxxx`` bandwidths, and MPNs), CAS/primary timings, overclocking profiles
      (including ``EXPO 1.2 / ULL``), heatspreader colours, and manufacturer MPNs
      (Kingston, Corsair Explorer, TeamGroup, V-Color, G.Skill, ADATA, Crucial, Silicon Power).
    - Route conflicting, missing-layout, or speed-typo desktop listings into
      :class:`AmbiguousListing` alongside verified UK vendor contacts (:data:`VENDOR_CONTACTS`).
    - Flag listings priced >=5% below the cheapest purchasable direct UK supplier baseline per kit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Optional


BRANDS = [
    "Corsair",
    "G.Skill",
    "Kingston",
    "Crucial",
    "TeamGroup",
    "Patriot",
    "Klevv",
    "Lexar",
    "ADATA",
    "XPG",
    "V-Color",
    "Silicon Power",
    "PNY",
    "Mushkin",
    "Thermaltake",
    "Biwin",
    "Acer",
    "Predator",
    "Origin Storage",
    "Integral",
    "Samsung",
    "SK Hynix",
    "CXMT",
    "HP",
    "KingBank",
    "Juhor",
    "Fanxiang",
]

EXCLUDE_KEYWORDS = [
    "gaming pc",
    "desktop pc",
    "mini pc",
    "workstation",
    "laptop",
    "notebook",
    "vivobook",
    "thinkpad",
    "ideapad",
    "motherboard",
    "bundle",
    "light enhancement kit",
    "enhancement kit",
    "dummy",
    "rdimm",
    "r-dimm",
    "lrdimm",
    "lr-dimm",
    "fbdimm",
    "f-bdimm",
    "registered ecc",
    "ecc reg",
    "waterblock",
    "water block",
    "cooler only",
    "heatsink only",
    "registered",
    "server memory",
    "for spares",
    "spares or repair",
    "spares or repairs",
    "spares/repair",
    "spares/repairs",
    "spares & repair",
    "for parts",
    "parts or not working",
    "not working",
    "faulty",
    "defective",
    "untested",
    "broken",
]
_SYSTEM_EXCLUDE_RE = re.compile(
    r"\b(?:3xs|pre-?built|rtx\s*(?:pro|\d{4})|gtx\s*\d{3,4}|geforce|radeon|win(?:dows)?\s*1[01]|"
    r"nvme|\d+\s*tb\s*ssd|core\s*ultra\s*\d|core\s*i[3579][-\s]\d|ryzen\s*[3579]\s*\d{4})\b",
    re.I,
)


def is_excluded_system_or_non_kit(text: str) -> bool:
    """Return True if text identifies a full PC, prebuilt system, server DIMM, or faulty item."""
    if not text:
        return False
    low = text.lower()
    # Ignore phrase "desktop pc ram/memory/module" or "gaming pc memory" so component listings pass.
    low_clean = re.sub(r"\b(?:desktop|gaming)\s+pc\s+(?:ram|memory|u?dimm|module|kit)\b", " ", low)
    return any(kw in low_clean for kw in EXCLUDE_KEYWORDS) or bool(_SYSTEM_EXCLUDE_RE.search(low_clean))


@dataclass
class RamListing:
    """Normalized UK retailer or deal listing for a verified DDR5 multi-stick kit."""

    title: str
    retailer: str
    source_id: str
    price_gbp: float
    url: str
    speed_mt: int
    capacity_gb: int = 32
    kit_config: str = "2x16GB"
    cas_latency: Optional[int] = None
    timings: Optional[str] = None
    timings_source: Optional[str] = None
    latency_ns: Optional[float] = None
    brand: str = "Unknown"
    mpn: Optional[str] = None
    mpn_warning: Optional[str] = None
    mfg_url: Optional[str] = None
    mfg_url_kind: Optional[str] = None
    profile: str = "XMP / EXPO"
    rgb: bool = False
    form_factor: str = "UDIMM"
    height_mm: Optional[float] = None
    dimm_series: Optional[str] = None
    height_source: Optional[str] = None
    height_warning: Optional[str] = None
    color: Optional[str] = None
    color_source: Optional[str] = None
    color_warning: Optional[str] = None
    stock_status: str = "in_stock"  # in_stock | preorder | out_of_stock | unknown
    stock_text: str = "In Stock"
    condition: str = "New"
    original_price_gbp: Optional[float] = None
    discount_gbp: Optional[float] = None
    discount_pct: Optional[float] = None
    is_short_term_sale: bool = False
    sale_badge: Optional[str] = None
    voucher_code: Optional[str] = None
    shipping_note: Optional[str] = None
    buying_format: Optional[str] = None
    bin_price_gbp: Optional[float] = None
    ebay_item_id: Optional[str] = None
    image_url: Optional[str] = None
    scraped_at: Optional[str] = None
    is_problematic: bool = False
    problematic_reason: Optional[str] = None
    direct_uk_min_gbp: Optional[float] = None
    resolution_badge: Optional[str] = None
    resolution_note: Optional[str] = None

    def to_dict(self) -> dict:
        """Serialize the listing dataclass to a JSON-compatible dictionary."""
        return asdict(self)


@dataclass
class AmbiguousListing:
    """Desktop DDR5 listing rejected due to conflicting capacities, missing layout, or speed typos."""

    title: str
    retailer: str
    source_id: str
    price_gbp: float
    url: str
    category: str = "Ambiguous Description"
    issue_type: str = "Conflicting Specification"
    issue_summary: str = ""
    issue_details: str = ""
    suggested_fix: str = ""
    detected_kits: tuple[str, ...] = ()
    needed_info: tuple[str, ...] = ()
    resolution_options: tuple[dict, ...] = ()
    note: str = ""
    resolution_status: str = "pending"
    resolved_option_id: Optional[str] = None
    resolution_diagnosis: str = ""
    speed_mt: Optional[int] = None
    mpn: Optional[str] = None
    mfg_url: Optional[str] = None
    mfg_url_kind: Optional[str] = None
    brand: str = "Other"
    stock_status: str = "in_stock"
    stock_text: str = "In Stock"
    scraped_at: Optional[str] = None
    vendor_email: Optional[str] = None
    vendor_contact_url: Optional[str] = None
    vendor_contact_method: str = ""

    def to_dict(self) -> dict:
        """Serialize the ambiguous listing dataclass with list-typed tuple fields."""
        data = asdict(self)
        data["detected_kits"] = list(self.detected_kits)
        data["needed_info"] = list(self.needed_info)
        data["resolution_options"] = list(self.resolution_options)
        return data


VENDOR_CONTACTS: dict[str, dict[str, Optional[str]]] = {
    "box": {
        "email": "customerservice@box.co.uk",
        "contact_url": "https://www.box.co.uk/contact-us",
        "method": "Direct Customer Service Email",
    },
    "awdit": {
        "email": "cs@awd-it.co.uk",
        "contact_url": "https://www.awd-it.co.uk/contact",
        "method": "Direct Customer Service Email",
    },
    "novatech": {
        "email": "customer.services@novatech.co.uk",
        "contact_url": "https://www.novatech.co.uk/contact.html",
        "method": "Direct Customer Services Email",
    },
    "memoryc": {
        "email": "support@memoryc.com",
        "contact_url": "https://www.memoryc.com/help/contact.html",
        "method": "Direct Support Email",
    },
    "computerorbit": {
        "email": None,
        "contact_url": "https://computerorbit.com",
        "method": "Storefront Support (no verified public email)",
    },
    "siliconpower_uk": {
        "email": None,
        "contact_url": "https://siliconpoweruk.com",
        "method": "Storefront Support (no verified public email)",
    },
    "pcpartsuk": {
        "email": None,
        "contact_url": "https://pcpartsuk.co.uk",
        "method": "Storefront Support (no verified public email)",
    },
    "backtotheoffice": {
        "email": "hello@backtotheoffice.co.uk",
        "contact_url": "https://www.backtotheoffice.co.uk/pages/contact",
        "method": "Direct Customer Service Email",
    },
    "overclockers": {
        "email": None,
        "contact_url": "https://help.overclockers.co.uk/hc/en-gb/requests/new",
        "method": "Help Center Webticket (no public email)",
    },
    "scan": {
        "email": None,
        "contact_url": "https://www.scan.co.uk/help/contact",
        "method": "Online Contact Form (no public email)",
    },
    "corsair_uk": {
        "email": None,
        "contact_url": "https://help.corsair.com/",
        "method": "Support Portal Ticket (no public email)",
    },
    "amazon_uk": {
        "email": None,
        "contact_url": "https://www.amazon.co.uk/gp/help/customer/contact-us",
        "method": "Storefront Support / Product Feedback",
    },
    "hotukdeals": {
        "email": None,
        "contact_url": "https://www.hotukdeals.com/",
        "method": "Deal Report / Help Centre",
    },
    "ebay_uk": {
        "email": None,
        "contact_url": "https://www.ebay.co.uk/help/home",
        "method": "Seller Message / Listing Report",
    },
}


def clean_text(text: str) -> str:
    """Collapse arbitrary runs of HTML/title whitespace into a single trimmed space."""
    return re.sub(r"\s+", " ", (text or "")).strip()


SUPPORTED_SPEEDS = (
    4000,
    4400,
    4800,
    5200,
    5600,
    6000,
    6200,
    6400,
    6600,
    6800,
    7000,
    7200,
    7400,
    7600,
    7800,
    8000,
    8200,
    8266,
    8400,
    8600,
    8800,
    9000,
    9066,
    9200,
    9400,
    9600,
    9800,
    10000,
)
DISPLAY_SPEED_CATALOG = (
    4800,
    5200,
    5600,
    6000,
    6200,
    6400,
    6600,
    6800,
    7000,
    7200,
    7400,
    7600,
    7800,
    8000,
    8200,
    8400,
    8600,
    8800,
    9000,
    9200,
    9600,
)
_PC5_TO_MT = {
    **{spd * 8: spd for spd in SUPPORTED_SPEEDS},
    66100: 8266,
    72500: 9066,
}
SUPPORTED_KITS = ("1x16GB", "1x24GB", "1x32GB", "2x8GB", "2x16GB", "2x24GB", "2x32GB", "2x64GB")
DIRECT_UK_SUPPLIER_IDS = frozenset({
    "scan",
    "overclockers",
    "box",
    "awdit",
    "novatech",
    "corsair_uk",
    "memoryc",
    "computerorbit",
    "siliconpower_uk",
    "pcpartsuk",
    "backtotheoffice",
})


def parse_gbp_price(text: str) -> Optional[float]:
    """Extract a realistic GBP kit price (£20.00–£8000.00) from text, else None."""
    if not text:
        return None
    m = re.search(r"£\s*(\d{1,4}(?:,\d{3})*(?:\.\d{1,2})?)", text)
    if not m:
        return None
    try:
        val = float(m.group(1).replace(",", ""))
        if 20.0 <= val <= 8000.0:
            return round(val, 2)
    except ValueError:
        return None
    return None


def extract_mpn(text: str) -> Optional[str]:
    """Extract a known DDR5 manufacturer part number (Corsair, G.Skill, Kingston, etc.)."""
    if not text:
        return None
    patterns = [
        r"\b(CM(?:SX|[HKGPTLVS])(?:8|16|24|32|48|64|96|128|256)GX5M[123468][A-Z0-9]{4,14}(?:-(?:RF|B|TUF))?)\b",
        r"\b(F5-\d{4,5}[A-Z]\d{4,6}[A-Z]?(?:8G|16G|24G|32G|64G)X[24]-[A-Z0-9]+)\b",
        r"\b(F5-\d{4,5}[A-Z]\d{4,6}[A-Z]?(?:16G|24G|32G)-[A-Z0-9]+)\b",
        r"\b(KF5\d{2}[A-Z0-9]{1,3}\d{2}[A-Z0-9]{1,8}-(?:8|16|24|32|48|64|96|128)(?:-OS)?)\b",
        r"\b(K(?:VR|CP)(?:48|5\d|6\d)[A-Z0-9]{1,8}-(?:8|16|24|32|48|64|96|128)(?:-OS)?)\b",
        r"\b(C[PT][24]K?(?:8|16|24|32|64)G\d{2}[A-Z0-9]+(?:-OS)?)\b",
        r"\b(C[PT](?:16|24|32)G\d{2}[A-Z0-9]+U5[A-Z0-9]*(?:-OS)?)\b",
        r"\b(OM\d{1,3}G[345]\d{4}(?:SO|LR|FB|U|R)\dRX\d{1,2}(?:NE|E)(?:15|135|12|11))\b",
        r"\b(M323R[A-Z0-9]{4,14}-[A-Z0-9]{2,6}(?:-OS)?)\b",
        r"\b(HMCG[0-9]{2}[A-Z0-9]{4,14}(?:-OS)?)\b",
        r"\b(MEM-DR5[A-Z0-9-]{4,20})\b",
        r"\b(MEM\d{3,5}[A-Z]?-OS)\b",
        r"\b(KD5[A-Z0-9]+-\d{2}[A-Z0-9]+)\b",
        r"\b((?:PVVR|PVV|VVR|VV|PVER|PVE|VEUR|VEU|VEB|VIR|VI|PVXR|PVX|VXR|VX|VXA|PSP|PSD)5(?:8|12|16|24|32|48|64|96|128)G[A-Z0-9]{3,14})\b",
        r"\b(VX5R(?:8|12|16|24|32|48|64|96|128)G[A-Z0-9]{3,14})\b",
        r"\b(F[FL][A-Z0-9]{1,3}5S?(?:8|16|24|32|48|64|96|128)G\d{4}[A-Z0-9]+(?:-(?:S\d{0,2}|CU\d{0,2}|BK|01|OS))?)\b",
        r"\b(CTC[A-Z0-9]{1,3}D5S?(?:8|16|24|32|48|64|96|128)G\d{4}[A-Z0-9]+(?:-(?:S\d{0,2}|CU\d{0,2}|BK|01|OS))?)\b",
        r"\b(T(?:PB|PS|CD?|E|V)[A-Z0-9]{0,2}D5S?(?:8|16|24|32|48|64|96|128)G\d{4}[A-Z0-9]+(?:-(?:S\d{0,2}|CU\d{0,2}|BK|01|OS))?)\b",
        r"\b(AX5(?:VU|U|S)\d{4}[A-Z0-9]+-[A-Z0-9]+)\b",
        r"\b(AD5(?:VU|U|S)\d{4}(?:8|12|16|24|32|48|64|96|128)G[A-Z0-9]{0,6}(?:-[A-Z0-9]{1,10})?)\b",
        r"\b(O?TMX[A-Z0-9]{6,18}(?:-[A-Z0-9]{1,6})?)\b",
        r"\b(LD5[A-Z0-9]+-[A-Z0-9]+)\b",
        r"\b(SP0(?:16|32|48|64|128)G[A-Z0-9]{2,12}(?:-OS)?)\b",
        r"\b(MD(?:16|32|48|64|128)GK[24]D5\d{4}[A-Z0-9]+)\b",
        r"\b(OCL\d{4,6}D-[A-Z0-9]{2,4})\b",
        r"\b([A-Z0-9][A-Z0-9-]{4,24}-OS)\b",
    ]
    upper = text.upper()
    for pat in patterns:
        m = re.search(pat, upper)
        if m:
            return m.group(1)
    return None


_LABELED_MPN_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Strong manufacturer part-number labels first (so retailer internal SKU codes never outrank MPN/Mfr Part #)
    re.compile(
        r"\b(?:mfr\.?\s*part(?:\s*(?:no\.?|number|code|#))?|"
        r"manufacturer\s*(?:part(?:\s*(?:no\.?|number|code|#))?|code|sku)|"
        r"mpn|"
        r"part\s*(?:no\.?|number|code|#))(?![A-Z0-9])(?:\s*[:#=\-|]\s*|\s+)"
        r"([A-Z0-9][A-Z0-9._/\-]{4,40})",
        re.I,
    ),
    # Generic SKU / Model labels (e.g. Corsair UK "SKU: CMG32GX5M2D6000Z38P"); validated through extract_mpn()
    re.compile(
        r"\b(?:sku|model(?:\s*(?:no\.?|number|#))?|item\s*(?:code|model(?:\s*number)?))(?![A-Z0-9])"
        r"(?:\s*[:#=\-|]\s*|\s+)"
        r"([A-Z0-9][A-Z0-9._/\-]{4,40})",
        re.I,
    ),
)


def extract_labeled_mpn(text: str) -> Optional[str]:
    """Extract a validated DDR5 MPN appearing immediately after an explicit MPN/Part Number/SKU label.

    Retailer-internal codes (e.g. ``LN154321`` or ``MEM-CRS-01234``) are ignored automatically because
    every captured token is validated through :func:`extract_mpn`.
    """
    if not text:
        return None
    for pat in _LABELED_MPN_PATTERNS:
        for m in pat.finditer(text):
            raw = m.group(1).strip(".,;:|()[]")
            found = extract_mpn(raw)
            if found:
                return found
    return None


def extract_mpn_from_url(url: str) -> Optional[str]:
    """Extract a validated DDR5 MPN embedded in a product URL path/slug without swallowing slug prose."""
    if not url:
        return None
    path = url.split("#", 1)[0].split("?", 1)[0]
    path = re.sub(r"^https?://[^/]+", "", path, flags=re.I)
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return None

    # Pass 1: exact standalone segment match (e.g. Corsair /p/memory/cmg32gx5m2d6000z38p/... or Novatech .../<mpn>.html)
    for seg in segments:
        cleaned = re.sub(r"\.html?$", "", seg, flags=re.I)
        cleaned = re.sub(r"-pcp$", "", cleaned, flags=re.I)
        found = extract_mpn(cleaned)
        if found and found.upper() == cleaned.upper():
            return found

    # Pass 2: slug extraction on the final path segment (e.g. AWD-IT / Box / PC Parts UK slugs)
    last_seg = re.sub(r"\.html?$", "", segments[-1], flags=re.I)
    last_seg = re.sub(r"-pcp$", "", last_seg, flags=re.I)
    last_seg = re.sub(r"-\d+$", "", last_seg)

    found = extract_mpn(last_seg)
    if found:
        # Guard against generic '...-OS' fallback swallowing preceding slug words (e.g. '2RX8-NON-ECC-905R7AA-OS')
        if found.endswith("-OS") and any(
            tok in found.split("-")[:-1]
            for tok in ("ECC", "NON", "2RX8", "1RX8", "UDIMM", "SODIMM", "DDR5", "PCPARTSUK", "1V")
        ):
            return None
        return found
    return None


_ORIGIN_MEMORY_MPN_RE = re.compile(
    r"^OM(\d{1,3})G([345])(\d{4})(SO|LR|FB|U|R)(\d)RX(\d{1,2})(NE|E)(15|135|12|11)$"
)
_ORIGIN_VOLTAGE_MAP = {"15": 1.5, "135": 1.35, "12": 1.2, "11": 1.1}


def decode_origin_memory_mpn(mpn: Optional[str]) -> Optional[dict]:
    """Decode continuous 8-segment Origin Memory MPNs (``OM[Cap]G[Gen][Speed][FF][Rank][ECC][V]``)."""
    if not mpn:
        return None
    m = _ORIGIN_MEMORY_MPN_RE.match(mpn.strip().upper())
    if not m:
        return None
    ff_code = m.group(4)
    form_factor = "SODIMM" if ff_code == "SO" else ("RDIMM" if ff_code in ("R", "LR", "FB") else "UDIMM")
    gen = int(m.group(2))
    v_code = m.group(8)
    return {
        "brand": "Origin Storage",
        "capacity_gb": int(m.group(1)),
        "generation": gen,
        "is_ddr5": gen == 5,
        "speed_mt": int(m.group(3)),
        "form_factor_code": ff_code,
        "form_factor": form_factor,
        "rank": int(m.group(5)),
        "chip_width": int(m.group(6)),
        "rank_width": f"{m.group(5)}RX{m.group(6)}",
        "ecc_code": m.group(7),
        "is_ecc": m.group(7) == "E",
        "voltage_code": v_code,
        "voltage_v": _ORIGIN_VOLTAGE_MAP[v_code],
    }


def detect_form_factor(text: str) -> str:
    """Classify memory form factor as ``SODIMM`` (laptop/compact) or ``UDIMM`` (desktop)."""
    low = text.lower()
    parsed_mpn = extract_mpn(text)
    om = decode_origin_memory_mpn(parsed_mpn)
    if om and om["form_factor"] == "SODIMM":
        return "SODIMM"
    ad = decode_adata_mpn(parsed_mpn)
    if ad and ad["form_factor"] == "SODIMM":
        return "SODIMM"
    if any(k in low for k in ["sodimm", "so-dimm", "cso-dimm", "laptop memory", "notebook memory"]):
        return "SODIMM"
    # Known manufacturer DDR5 SODIMM MPN families even when title omits "SODIMM"
    if re.search(
        r"\b(?:"
        r"PS[DP]5(?:4|8|12|16|24|32|48|64)G[0-9A-Z]*S"
        r"|KF5\d{2}S\d+[0-9A-Z]*"
        r"|KVR\d{2}S\d+[0-9A-Z]*"
        r"|CMSX\d+GX5M[0-9A-Z]*"
        r"|CT\d+(?:K\d+)?G\d+C\d+S5"
        r"|F5-\d+S\d+[0-9A-Z]*"
        r")\b",
        text,
        flags=re.I,
    ):
        return "SODIMM"
    return "UDIMM"


_GB_UNIT = r"g(?:b|bytes?|iga\s*bytes?)"
_GB_OPT_UNIT = r"g(?:b|bytes?|iga\s*bytes?)?"
_MUL_SEP = r"\s*[x×*]\s*"

_DUAL_KIT_SPECS: tuple[tuple[str, int, int, tuple[str, ...]], ...] = (
    ("2x64GB", 2, 64, (r"\b64gx2\b", r"\bcm[a-z]128gx5m2", r"k2-128\b", r"\bc[pt]2k64g")),
    ("2x32GB", 2, 32, (r"\b32gx2\b", r"\bcm[a-z]64gx5m2", r"k2-64\b", r"\bc[pt]2k32g")),
    ("2x24GB", 2, 24, (r"\b24gx2\b", r"\bcm[a-z]48gx5m2", r"k2-48\b", r"\bc[pt]2k24g")),
    ("2x16GB", 2, 16, (r"\b16gx2\b", r"\bcm[a-z]32gx5m2", r"k2-32\b", r"\bc[pt]2k16g")),
    ("2x8GB", 2, 8, (r"\b8gx2\b", r"\bcm[a-z]16gx5m2", r"k2-16\b", r"\bc[pt]2k8g")),
)
_SINGLE_MODULE_SPECS: tuple[tuple[str, int, tuple[str, ...]], ...] = (
    (
        "1x32GB",
        32,
        (
            r"\b32gx1\b",
            r"\bcm[a-z]32gx5m1",
            r"\bkf5\d{2}c\d{2}[a-z]{2,5}-32\b",
            r"\bc[pt]32g\d{2}[a-z0-9]+u5",
            r"\bad5u\d{4}32g",
            r"\b(?:ted5|tpbd5|ctced5|ctcwd5|flbd5|flrd5|ff3d5|ff4d5)32g\d{4}[a-z0-9]+(?:01|bk)\b",
        ),
    ),
    (
        "1x24GB",
        24,
        (
            r"\b24gx1\b",
            r"\bcm[a-z]24gx5m1",
            r"\bkf5\d{2}c\d{2}[a-z]{2,5}-24\b",
            r"\bc[pt]24g\d{2}[a-z0-9]+u5",
            r"\bad5u\d{4}24g",
            r"\b(?:ted5|tpbd5|ctced5|ctcwd5|flbd5|flrd5|ff3d5|ff4d5)24g\d{4}[a-z0-9]+(?:01|bk)\b",
        ),
    ),
    (
        "1x16GB",
        16,
        (
            r"\b16gx1\b",
            r"\bcm[a-z]16gx5m1",
            r"\bkf5\d{2}c\d{2}[a-z]{2,5}-16\b",
            r"\bc[pt]16g\d{2}[a-z0-9]+u5",
            r"\bad5u\d{4}16g",
            r"\b(?:ted5|tpbd5|ctced5|ctcwd5|flbd5|flrd5|ff3d5|ff4d5)16g\d{4}[a-z0-9]+(?:01|bk)\b",
        ),
    ),
)


def _match_dimm_count_pattern(low: str, count: int, per_stick: int, mpn_pats: tuple[str, ...]) -> bool:
    """Match ``count x per_stick`` with flexible spacing, ``x``/``×``/``*`` delimiters, and ``GB``/``GByte(s)``/``Gigabyte(s)``."""
    if (
        re.search(rf"\b{count}{_MUL_SEP}{per_stick}\s*{_GB_OPT_UNIT}\b", low)
        or re.search(rf"\b{per_stick}\s*{_GB_OPT_UNIT}{_MUL_SEP}{count}\b", low)
        or re.search(rf"\(\s*{count}{_MUL_SEP}{per_stick}\s*\)", low)
    ):
        return True
    return any(re.search(pat, low) for pat in mpn_pats)


def _match_kit_candidates(low: str) -> list[tuple[str, int]]:
    """Return all matched DDR5 kit or single-module patterns in lowercase text."""
    has_multi_cue = bool(
        re.search(rf"\b(?:2|4|8){_MUL_SEP}(?:8|16|24|32|48|64)\b", low)
        or re.search(r"\b(?:dual|quad|octo)[-\s]*channel\b", low)
        or re.search(r"(?:gx[24]|m[24][a-z]|\bk[24]-|\bc[pt][24]k|g\d{4}h?c\d{2}[a-z]?(?:dc|qc|oc))", low)
    )
    has_kit_word = bool(re.search(r"\b(?:memory\s+)?kit\b", low))
    has_single_cue = bool(re.search(r"\bsingle\s*(?:module|stick|channel|rank\s*dimm)\b", low))

    matched: list[tuple[str, int]] = []
    for cfg, count, per_stick, mpn_pats in _DUAL_KIT_SPECS:
        total_gb = count * per_stick
        if _match_dimm_count_pattern(low, count, per_stick, mpn_pats):
            matched.append((cfg, total_gb))
        elif cfg == "2x8GB" and re.search(rf"\b16\s*{_GB_UNIT}\b.{{0,12}}\b2{_MUL_SEP}8\b", low):
            matched.append((cfg, total_gb))

    if not has_multi_cue:
        for cfg, per_stick, mpn_pats in _SINGLE_MODULE_SPECS:
            is_match = _match_dimm_count_pattern(low, 1, per_stick, mpn_pats)
            if not is_match and per_stick == 24:
                is_match = bool(re.search(rf"\b24\s*{_GB_UNIT}\b", low) and not has_kit_word)
            elif not is_match:
                is_match = bool(
                    re.search(rf"\b{per_stick}\s*{_GB_UNIT}\b", low) and has_single_cue and not has_kit_word
                )
            if is_match:
                matched.append((cfg, per_stick))

    return matched


_KIT_EXPECTED_GB = {
    "1x16GB": 16,
    "1x24GB": 24,
    "1x32GB": 32,
    "2x8GB": 16,
    "2x16GB": 32,
    "2x24GB": 48,
    "2x32GB": 64,
    "2x64GB": 128,
}
_KIT_FORBIDDEN_GB = {
    "1x16GB": rf"\b(?:24|32|48|64|128)\s*{_GB_UNIT}\b",
    "1x24GB": rf"\b(?:16|32|48|64|128)\s*{_GB_UNIT}\b",
    "1x32GB": rf"\b(?:16|24|48|64|128)\s*{_GB_UNIT}\b",
    "2x64GB": rf"\b(?:16|32|48)\s*{_GB_UNIT}\b",
    "2x32GB": rf"\b(?:16|24|48|128)\s*{_GB_UNIT}\b",
    "2x24GB": rf"\b(?:16|32|64|128)\s*{_GB_UNIT}\b",
    "2x16GB": rf"\b(?:48|64|128)\s*{_GB_UNIT}\b",
    "2x8GB": rf"\b(?:32|48|64|128)\s*{_GB_UNIT}\b",
}


def _passes_ddr5_prefilter(text: str, allow_sodimm: bool = False) -> bool:
    """Check core safety gates (exclusions, SODIMM, ECC, DDR5 signal) before kit matching."""
    if not text:
        return False
    low = text.lower()
    if is_excluded_system_or_non_kit(text):
        return False
    if not allow_sodimm and detect_form_factor(text) == "SODIMM":
        return False
    om_m = re.search(r"\bom\d{1,3}g([345])\d{4}(so|lr|fb|u|r)\d+rx\d+(ne|e)(?:15|135|12|11)\b", low)
    if om_m:
        if om_m.group(1) != "5" or om_m.group(2) in ("r", "lr", "fb"):
            return False
    if re.search(r"\becc\b", low) and "non-ecc" not in low and "non ecc" not in low:
        return False
    if "ddr5" not in low and "pc5-" not in low and not re.search(
        r"\b(?:f5-|kf5|k(?:vr|cp)(?:48|5\d|6\d)|om\d{1,3}g5|cm(?:sx|[a-z])(?:8|16|24|32|48|64|96|128|256)gx5|c[pt](?:[24]k)?(?:8|16|24|32|64)g|kd5|pv[vex]\w?5(?:16|32|48|64|128)g|ax5u|ad5u)",
        low,
    ):
        return False
    return True


_UNSUPPORTED_NON_KIT_PATS = (
    rf"\b1{_MUL_SEP}(?:8|48|64|128)\s*{_GB_UNIT}\b",
    rf"\b4{_MUL_SEP}(?:8|16|24|32|48|64)\s*{_GB_UNIT}\b",
    rf"\b8\s*{_GB_UNIT}{_MUL_SEP}4\b",
    rf"\(\s*4{_MUL_SEP}8\s*\)",
    r"\b(?:8|16|24|32|48|64)gx4\b",
    r"\bcm[a-z]32gx5m4",
    r"k4-32\b",
    r"\bc[pt]4k8g",
    r"\bkit\s+of\s+4\b",
    r"quad\s*channel",
    rf"\b8{_MUL_SEP}(?:16|32|64)\s*{_GB_UNIT}\b",
    rf"\b2{_MUL_SEP}48\s*{_GB_UNIT}\b",
    r"\b48gx2\b",
    rf"\b(?:96|192|256)\s*{_GB_UNIT}\b",
)


def detect_kit_config(text: str, allow_sodimm: bool = False) -> Optional[tuple[str, int]]:
    """Return ('1x16GB', 16), ('1x24GB', 24), ('1x32GB', 32), ('2x8GB', 16), ('2x16GB', 32), ('2x24GB', 48), ('2x32GB', 64), or ('2x64GB', 128), else None."""
    if not _passes_ddr5_prefilter(text, allow_sodimm=allow_sodimm):
        return None
    low = text.lower()

    # Always reject single-channel, quad/octo-channel (including 4x8GB), and other total capacities
    for pat in _UNSUPPORTED_NON_KIT_PATS:
        if re.search(pat, low):
            return None

    hits = _match_kit_candidates(low)
    if len(hits) != 1:
        return None

    cfg, cap = hits[0]
    forbidden = _KIT_FORBIDDEN_GB.get(cfg)
    if forbidden and re.search(forbidden, low):
        return None
    return (cfg, cap)


def is_ddr5_2x16_kit(text: str, allow_sodimm: bool = False) -> bool:
    """Return True if ``text`` resolves strictly to a ``2x16GB`` DDR5 desktop kit."""
    return detect_kit_config(text, allow_sodimm=allow_sodimm) == ("2x16GB", 32)


_VCOLOR_MPN_RE = re.compile(
    r"^(O?TMX[A-Z0-9]*?[A-Z])(8G|16|24|32|48|64)(\d{2})\d([2-6]\d)([A-Z]{2,4})(?:-([A-Z0-9]+))?$"
)


def _decode_vcolor_mpn(mpn: Optional[str]) -> Optional[dict]:
    """Decode V-Color Manta DDR5 MPNs (``O?TMX...``) into series prefix, speed, CL, and suffix."""
    if not mpn:
        return None
    m = _VCOLOR_MPN_RE.match(mpn.strip().upper())
    if not m:
        return None
    return {
        "prefix": m.group(1),
        "per_module_cap": m.group(2),
        "speed_mt": int(m.group(3)) * 100,
        "cas_latency": int(m.group(4)),
        "suffix": m.group(5),
        "tag": m.group(6),
    }


_KINGSTON_MPN_RE = re.compile(
    r"^KF5(\d{2})(CU|[CS])(\d{2})([BRI])([BSW])(E?)(\d?)(A?)(?:K([248]))?-(\d+)$"
)
_KINGSTON_SERIES_MAP = {
    "B": "FURY Beast",
    "R": "FURY Renegade",
    "I": "FURY Impact",
}


def decode_kingston_mpn(mpn: Optional[str]) -> Optional[dict]:
    """Decode Kingston FURY DDR5 MPNs (``KF5...``) per Kingston's official decoder format."""
    if not mpn:
        return None
    m = _KINGSTON_MPN_RE.match(mpn.strip().upper())
    if not m:
        return None
    dimm_type = m.group(2)
    series_code = m.group(4)
    return {
        "speed_mt": int(m.group(1)) * 100,
        "dimm_type": dimm_type,
        "form_factor": "SODIMM" if dimm_type == "S" else "UDIMM",
        "is_cudimm": dimm_type == "CU",
        "cas_latency": int(m.group(3)),
        "series_code": series_code,
        "series_name": _KINGSTON_SERIES_MAP.get(series_code, "Kingston FURY"),
        "color_code": m.group(5),
        "has_expo": bool(m.group(6)),
        "revision": m.group(7) or "1",
        "is_rgb": bool(m.group(8)),
        "kit_modules": int(m.group(9)) if m.group(9) else 1,
        "capacity_gb": int(m.group(10)),
    }


_TEAMGROUP_MPN_RE = re.compile(
    r"^(?:([TFBC])(PB|PS|LAB|LAR|LUB|LUR|LES|FU[78]|F[02-9]|FA|FX|FW|FP|FY|LB|LR|E|V|O|G0)|C(TC[A-Z]?))D5(S?)(\d+)G(\d{4})(H?)(C\d{2}[A-Z]?)(?=DC|QC|OC|01|BK|CU|-)(DC|QC|OC)?(-?(?:S|CU)?[0-9A-Z]*)$"
)
_TG_RGB_SERIES_CODES = frozenset({"F0", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "FA", "FU7", "FU8", "G0"})


def decode_teamgroup_mpn(mpn: Optional[str]) -> Optional[dict]:
    """Decode TeamGroup DDR5 MPNs per TeamGroup's official memory-module-decoder schema."""
    if not mpn:
        return None
    m = _TEAMGROUP_MPN_RE.match(mpn.strip().upper())
    if not m:
        return None
    if m.group(3):
        line_code = "C"
        series_code = m.group(3)
    else:
        line_code = m.group(1)
        series_code = m.group(2)

    sodimm_flag = bool(m.group(4))
    cl_code = m.group(8)
    mod_suffix = m.group(10) or ""
    if series_code in ("PB", "PS"):
        series_family = "TEAMGROUP ELITE PLUS"
    elif series_code in ("E", "V"):
        series_family = "TEAMGROUP ELITE"
    elif series_code.startswith("TC"):
        series_family = "T-CREATE EXPERT"
    elif series_code in ("LB", "LR", "LAB", "LAR", "LUB", "LUR", "LES"):
        series_family = "T-FORCE VULCAN"
    elif series_code in ("F0", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "FU7", "FU8"):
        series_family = "T-FORCE DELTA RGB"
    elif series_code in ("F9", "FA"):
        series_family = "T-FORCE XTREEM ARGB"
    elif series_code in ("FX", "FW", "FP", "FY"):
        series_family = "T-FORCE XTREEM"
    else:
        series_family = "TEAMGROUP"

    return {
        "line_code": line_code,
        "series_code": series_code,
        "series_family": series_family,
        "capacity_gb": int(m.group(5)),
        "speed_mt": int(m.group(6)),
        "has_heatsink": bool(m.group(7)),
        "cl_code": cl_code,
        "cas_latency": int(cl_code[1:3]),
        "qty_code": m.group(9) or "",
        "form_factor": "SODIMM" if (sodimm_flag or mod_suffix.startswith("-S")) else "UDIMM",
        "is_cudimm": "CU" in mod_suffix or series_code == "FY",
        "is_rgb": series_code in _TG_RGB_SERIES_CODES,
    }


_CORSAIR_FAMILY_MAP = {
    "H": ("Vengeance RGB", True, "UDIMM"),
    "K": ("Vengeance", False, "UDIMM"),
    "G": ("Vengeance RGB RS", True, "UDIMM"),
    "P": ("Dominator Titanium RGB", True, "UDIMM"),
    "T": ("Dominator Platinum RGB", True, "UDIMM"),
    "L": ("Vengeance LPX", False, "UDIMM"),
    "V": ("ValueSelect", False, "UDIMM"),
    "SX": ("Vengeance SO-DIMM", False, "SODIMM"),
    "S": ("Vengeance SO-DIMM", False, "SODIMM"),
}

_CORSAIR_COLOR_MAP = {
    "": "Black",
    "A": "Gold",
    "B": "Blue",
    "C": "Chrome",
    "G": "Green",
    "M": "Blackout",
    "P": "Pink",
    "R": "Red",
    "S": "Cool Grey",
    "T": "Torque",
    "TUF": "Orange TUF",
    "W": "White",
}

_CORSAIR_MPN_RE = re.compile(
    r"^CM(SX|[HKGPTLVS])(\d+)GX5M(\d+)([A-EX])(\d{4,5})([CZ])([2-6]\d)([A-Z]{0,4})(?:-(RF|B|TUF))?$"
)


def decode_corsair_mpn(mpn: Optional[str]) -> Optional[dict]:
    """Decode Corsair DDR5 MPNs per Corsair Explorer's official naming convention."""
    if not mpn:
        return None
    m = _CORSAIR_MPN_RE.match(mpn.strip().upper())
    if not m:
        return None
    family_code = m.group(1)
    series_name, is_rgb, form_factor = _CORSAIR_FAMILY_MAP[family_code]
    profile_code = m.group(6)
    extra_suffix = m.group(8) or ""
    pkg_suffix = m.group(9) or ""

    has_icue_k = extra_suffix.endswith("K")
    raw_color = extra_suffix[:-1] if has_icue_k else extra_suffix
    if pkg_suffix == "TUF" and not raw_color:
        raw_color = "TUF"
    if raw_color in _CORSAIR_COLOR_MAP:
        color = _CORSAIR_COLOR_MAP[raw_color]
        if raw_color == "" and profile_code == "Z":
            color = "Cool Grey"
    else:
        # Unknown edition suffixes (e.g. ARI) default by Corsair profile finish without leaking raw codes
        color = "Cool Grey" if profile_code == "Z" else "Black"

    return {
        "family_code": family_code,
        "series_name": series_name,
        "is_rgb": is_rgb,
        "form_factor": form_factor,
        "capacity_gb": int(m.group(2)),
        "kit_modules": int(m.group(3)),
        "revision": m.group(4),
        "speed_mt": int(m.group(5)),
        "profile_code": profile_code,
        "has_xmp": profile_code == "C",
        "has_expo": profile_code == "Z",
        "cas_latency": int(m.group(7)),
        "color_code": raw_color,
        "color": color,
        "has_icue_k": has_icue_k,
        "is_refurbished": pkg_suffix == "RF",
        "is_bulk": pkg_suffix == "B",
    }


_PATRIOT_FAMILY_MAP: dict[str, tuple[str, str, bool, float, Optional[str]]] = {
    # prefix -> (series_name, series_key, is_rgb, height_mm, default_color)
    "PVV": ("Viper Venom", "viper_venom", False, 43.0, "Black"),
    "PVVR": ("Viper Venom RGB", "viper_venom", True, 43.0, "Black"),
    "VV": ("Viper Venom AMD", "viper_venom_amd", False, 43.0, "Black"),
    "VVR": ("Viper Venom RGB AMD", "viper_venom_amd", True, 43.0, "Black"),
    "VI": ("Viper Steel 5 Infinite", "viper_steel_5_infinite", False, 43.0, "Grey"),
    "VIR": ("Viper Steel 5 Infinite RGB", "viper_steel_5_infinite", True, 43.0, "Grey"),
    "PVE": ("Viper Elite 5", "viper_elite_5", False, 44.0, "White"),
    "PVER": ("Viper Elite 5 RGB", "viper_elite_5", True, 44.0, "White"),
    "VEB": ("Viper Elite 5", "viper_elite_5", False, 44.0, "White"),
    "VEU": ("Viper Elite 5 Ultra", "viper_elite_5_ultra", False, 44.0, "Black"),
    "VEUR": ("Viper Elite 5 Ultra RGB", "viper_elite_5_ultra", True, 44.0, "Black"),
    "PVX": ("Viper Xtreme 5", "viper_xtreme_5", False, 44.0, "Black"),
    "PVXR": ("Viper Xtreme 5 RGB", "viper_xtreme_5", True, 44.0, "Black"),
    "VX": ("Viper Xtreme 5 CKD", "viper_xtreme_5_ckd", False, 44.0, "Silver"),
    "VXR": ("Viper Xtreme 5 RGB CKD", "viper_xtreme_5_ckd", True, 44.0, "Silver"),
    "VX5R": ("Viper Xtreme 5 RGB CKD", "viper_xtreme_5_ckd", True, 44.0, "Silver"),
    "VXA": ("Viper Xtreme 5 Aurum", "viper_xtreme_5_aurum", False, 44.0, "Gold"),
    "PSP": ("Signature Line Premium", "signature_line_premium", False, 37.0, None),
    "PSD": ("Signature Line", "signature_line", False, 32.0, None),
}

_PATRIOT_MPN_RE = re.compile(
    r"^(?:(VX5R)|(?:(PVVR|PVV|VVR|VV|PVER|PVE|VEUR|VEU|VEB|VIR|VI|PVXR|PVX|VXR|VX|VXA|PSP|PSD)5))"
    r"(8|12|16|24|32|48|64|96|128)G"
    r"([0-9A-Z]{3,14})$"
)

# Verified JEDEC 1.1V Base Speed -> CL mapping from Patriot V26 Q3a Signature / Premium sheets
_PATRIOT_SIG_BASE_CL = {4800: 40, 5200: 42, 5600: 46}


def decode_patriot_mpn(mpn: Optional[str]) -> Optional[dict]:
    """Decode Patriot & Viper DDR5 MPNs using official V26 Q3a product sheets and series rules."""
    if not mpn:
        return None
    m = _PATRIOT_MPN_RE.match(mpn.strip().upper())
    if not m:
        return None

    vx5r, pfx, cap_s, tail = m.groups()
    fam = vx5r or pfx
    series_name, series_key, is_rgb, height_mm, color = _PATRIOT_FAMILY_MAP[fam]
    cap_gb = int(cap_s)
    speed_mt: Optional[int] = None
    cas_latency: Optional[int] = None
    form_factor = "UDIMM"
    suffix = tail
    is_ckd = fam in ("VX", "VXR", "VX5R")

    if fam in ("PSP", "PSD"):
        ms4 = re.match(r"^(4800|5200|5600|6000|6400|6800|7200)([0-9A-Z]*)$", tail)
        ms3 = re.match(r"^(480|520|560|600|640|680|720)([0-9A-Z]*)$", tail)
        if ms4:
            speed_mt = int(ms4.group(1))
            suffix = ms4.group(2)
        elif ms3:
            speed_mt = int(ms3.group(1)) * 10
            suffix = ms3.group(2)
        if speed_mt in _PATRIOT_SIG_BASE_CL:
            cas_latency = _PATRIOT_SIG_BASE_CL[speed_mt]
        if fam == "PSD" and suffix.endswith("S"):
            form_factor = "SODIMM"
            height_mm = 30.0
        if fam == "PSP":
            if suffix.endswith("W"):
                color = "White"
            elif "H1" in suffix:
                color = "Black"
            if suffix.endswith(("H1C", "C")) or "CKD" in suffix:
                series_key = "signature_line_premium_ckd"
                series_name = "Signature Line Premium CKD"
                is_ckd = True
        elif suffix.endswith(("C", "CS")):
            is_ckd = True
            series_key = "signature_line_ckd"
        kit_modules = 2 if "K" in suffix else 1
    else:
        # Newer Viper lines (Elite 5 Ultra / Aurum / VEB / CKD / ROG) concatenate speed+CL directly
        # without a 'C' separator (e.g. VEU532G6028K -> 6000 CL28), whereas earlier lines use 'C'.
        mc = re.match(r"^(\d{2,3})C([2-6]\d)([A-Z0-9]*)$", tail)
        mc_n = re.match(r"^(\d{2})([2-6]\d)([A-Z0-9]*)$", tail)
        if mc:
            s_raw, cl_raw, suffix = mc.groups()
            speed_mt = int(s_raw) * (10 if len(s_raw) == 3 else 100)
            cas_latency = int(cl_raw)
        elif mc_n:
            s_raw, cl_raw, suffix = mc_n.groups()
            speed_mt = int(s_raw) * 100
            cas_latency = int(cl_raw)
        kit_modules = 2 if "K" in suffix else 1
        if "C" in suffix and not suffix.endswith("G"):
            is_ckd = True
        if fam == "VIR" and suffix.endswith("RG"):
            series_name = "Viper Steel 5 Infinite RGB ROG Edition"
            series_key = "viper_steel_5_infinite_rog"
            color = "Black"
        elif fam == "PVER" and suffix.endswith("KT"):
            series_name = "Viper Elite 5 RGB TUF"
            series_key = "viper_elite_5_tuf"
            color = "White"
        elif fam == "PVXR" and suffix.endswith("KM"):
            series_name = "Viper Xtreme 5 RGB MPOWER"
            series_key = "viper_xtreme_5_mpower"

    return {
        "family_code": fam,
        "series_name": series_name,
        "series_key": series_key,
        "is_rgb": is_rgb,
        "is_ckd": is_ckd,
        "form_factor": form_factor,
        "height_mm": height_mm,
        "color": color,
        "capacity_gb": cap_gb,
        "kit_modules": kit_modules,
        "speed_mt": speed_mt,
        "cas_latency": cas_latency,
        "suffix": suffix,
    }


_KLEVV_CAP_MAP: dict[str, int] = {
    "8G": 16,
    "AG": 32,
    "KG": 48,
    "BG": 64,
    "CG": 128,
}

# Verified from KLEVV official /ken/products_details/memory/Klevv_* ordering tables:
# suffix -> (series_name, color, is_rgb, height_mm, kit_modules)
_KLEVV_SUFFIX_MAP: dict[str, tuple[str, str, bool, float, int]] = {
    "F": ("FIT V", "White", False, 33.21, 2),
    "Q": ("FIT V", "White", False, 33.21, 1),
    "L": ("FIT V", "Black", False, 33.21, 2),
    "K": ("FIT V", "Black", False, 33.21, 1),
    "H": ("BOLT V", "Grey", False, 34.0, 2),
    "I": ("BOLT V", "White", False, 34.0, 2),
    "V": ("URBANE V RGB", "Black", True, 42.5, 2),
    "M": ("URBANE V RGB", "White", True, 42.5, 2),
    "G": ("CRAS V RGB", "Black", True, 44.0, 2),
    "J": ("CRAS V RGB", "White", True, 44.0, 2),
}

_KLEVV_MPN_RE = re.compile(r"^KD5(8G|AG|BG|CG|KG)[A-Z0-9]+-(\d{2})[A-Z]([2-6]\d)\d([A-Z])$")


def decode_klevv_mpn(mpn: Optional[str]) -> Optional[dict]:
    """Decode KLEVV ``KD5...`` DDR5 MPNs using official product-detail ordering tables."""
    if not mpn:
        return None
    m = _KLEVV_MPN_RE.match(mpn.strip().upper())
    if not m:
        return None
    cap_code, spd2, cl2, suffix = m.groups()
    meta = _KLEVV_SUFFIX_MAP.get(suffix)
    series_name, color, is_rgb, height_mm, kit_modules = meta if meta else (None, None, None, None, 2)
    cap_gb = 16 if (cap_code == "AG" and kit_modules == 1) else _KLEVV_CAP_MAP[cap_code]
    return {
        "cap_code": cap_code,
        "capacity_gb": cap_gb,
        "kit_modules": kit_modules,
        "speed_mt": int(spd2) * 100,
        "cas_latency": int(cl2),
        "suffix": suffix,
        "series_name": series_name,
        "color": color,
        "is_rgb": is_rgb,
        "height_mm": height_mm,
        "form_factor": "UDIMM",
    }


_ADATA_MPN_RE = re.compile(
    r"^(AX|AD)(5)(VU|U|S)(\d{4})(?:C([2-6]\d))?(8|12|16|24|32|48|64|96|128)G-([A-Z0-9]+)$"
)
_ADATA_PREMIER_BASE_CL: dict[int, int] = {4800: 40, 5200: 42, 5600: 46, 6400: 52}
_ADATA_PKG_PREFIXES: tuple[tuple[str, int, str], ...] = (
    ("DT", 2, "Dual Tray"),
    ("DC", 2, "Dual Colorbox"),
    ("ST", 1, "Single Tray"),
    ("SC", 1, "Single Colorbox"),
    ("SB", 1, "Single Bulk"),
    ("QT", 4, "Quad Tray"),
    ("QC", 4, "Quad Colorbox"),
    ("S", 1, "Single Tray"),
    ("Q", 4, "Quad Kit"),
    ("C", 1, "Single Colorbox"),
    ("B", 1, "Bulk"),
)
_ADATA_SERIES_MAP: tuple[tuple[str, str, bool, Optional[float], str], ...] = (
    # Ordered longest-prefix first so LABR/LARB match before LA, LANR before LA, AKR before AM, etc.
    ("LABR", "XPG Lancer Blade RGB", True, 40.0, "lancer_blade_rgb"),
    ("LARB", "XPG Lancer Blade RGB", True, 40.0, "lancer_blade_rgb"),
    ("LAB", "XPG Lancer Blade", False, 33.8, "lancer_blade"),
    ("LANR", "XPG Lancer Neon RGB", True, 45.18, "lancer_neon_rgb"),
    ("LAN", "XPG Lancer Neon", False, 45.18, "lancer_neon_rgb"),
    ("LAR", "XPG Lancer RGB", True, 43.56, "lancer_rgb"),
    ("LA", "XPG Lancer", False, 40.0, "lancer"),
    ("CNKR", "XPG NovaKey RGB", True, 45.5, "novakey_rgb"),
    ("CNK", "XPG NovaKey", False, 45.5, "novakey_rgb"),
    ("NKR", "XPG NovaKey RGB", True, 45.5, "novakey_rgb"),
    ("NK", "XPG NovaKey", False, 45.5, "novakey_rgb"),
    ("AKR", "XPG Armax Awaken RGB", True, 45.1, "armax_awaken_rgb"),
    ("AK", "XPG Armax Awaken", False, 45.1, "armax_awaken_rgb"),
    ("AMR", "XPG Armax RGB", True, 39.5, "armax_rgb"),
    ("AM", "XPG Armax", False, 39.49, "armax"),
    ("HT", "XPG Hunter", False, None, "hunter"),
)
_ADATA_COLOR_MAP: dict[str, str] = {
    "BK": "Black",
    "WH": "White",
    "RD": "Red",
    "GN": "Green",
    "SL": "Silver",
    "SG": "Silver",
}


def decode_adata_mpn(mpn: Optional[str]) -> Optional[dict]:
    """Decode ADATA Premier & XPG DDR5 MPNs per ADATA's standard part-number convention."""
    if not mpn:
        return None
    m = _ADATA_MPN_RE.match(mpn.strip().upper())
    if not m:
        return None

    line_code, gen_s, ff_code, spd_s, cas_s, mod_gb_s, tail = m.groups()
    speed_mt = int(spd_s)
    per_module_gb = int(mod_gb_s)
    form_factor = "SODIMM" if ff_code == "S" else "UDIMM"
    cas_latency = int(cas_s) if cas_s else (_ADATA_PREMIER_BASE_CL.get(speed_mt) if line_code == "AD" else None)

    pkg_code = ""
    kit_modules: Optional[int] = None
    pkg_name = ""
    rest = tail
    for prefix, cnt, pname in _ADATA_PKG_PREFIXES:
        if tail.startswith(prefix):
            pkg_code = prefix
            kit_modules = cnt
            pkg_name = pname
            rest = tail[len(prefix):]
            break

    color_code = ""
    color: Optional[str] = None
    if len(rest) >= 2 and rest[-2:] in _ADATA_COLOR_MAP:
        color_code = rest[-2:]
        color = _ADATA_COLOR_MAP[color_code]
        series_part = rest[:-2]
    else:
        series_part = rest

    series_code = ""
    series_key = "premier" if line_code == "AD" and not series_part else ""
    series_name: Optional[str] = "ADATA Premier" if line_code == "AD" and not series_part else None
    is_rgb: Optional[bool] = False if line_code == "AD" and not series_part else None
    height_mm: Optional[float] = (30.0 if form_factor == "SODIMM" else 31.25) if line_code == "AD" and not series_part else None
    for scode, sname, srgb, sh, skey in _ADATA_SERIES_MAP:
        if series_part == scode or series_part.startswith(scode):
            series_code = scode
            series_key = skey
            series_name = sname
            is_rgb = srgb
            height_mm = 30.0 if form_factor == "SODIMM" else sh
            break

    return {
        "line_code": line_code,
        "brand": "ADATA XPG" if line_code == "AX" else "ADATA",
        "generation": int(gen_s),
        "form_factor_code": ff_code,
        "form_factor": form_factor,
        "is_vlp": ff_code == "VU",
        "speed_mt": speed_mt,
        "cas_latency": cas_latency,
        "per_module_gb": per_module_gb,
        "kit_modules": kit_modules,
        "capacity_gb": per_module_gb * kit_modules if kit_modules else None,
        "packaging_code": pkg_code,
        "packaging_name": pkg_name,
        "series_code": series_code,
        "series_key": series_key,
        "series_name": series_name,
        "is_rgb": is_rgb,
        "height_mm": height_mm,
        "color_code": color_code,
        "color": color,
        "color_source": "ADATA MPN" if color else None,
    }


def extract_mpn_cas(mpn: Optional[str]) -> Optional[int]:
    """Extract authoritative CAS latency encoded directly in Kingston, TeamGroup, Corsair, Patriot, KLEVV, V-Color, or G.Skill MPNs."""
    if not mpn:
        return None
    u = re.sub(r"-OS$", "", mpn.strip().upper())
    kg = decode_kingston_mpn(u)
    if kg:
        return kg["cas_latency"]
    tg = decode_teamgroup_mpn(u)
    if tg:
        return tg["cas_latency"]
    cm = decode_corsair_mpn(u)
    if cm:
        return cm["cas_latency"]
    pt = decode_patriot_mpn(u)
    if pt and pt["cas_latency"] is not None:
        return pt["cas_latency"]
    kv = decode_klevv_mpn(u)
    if kv:
        return kv["cas_latency"]
    ad = decode_adata_mpn(u)
    if ad and ad["cas_latency"] is not None:
        return ad["cas_latency"]
    vc = _decode_vcolor_mpn(u)
    if vc:
        return vc["cas_latency"]
    gm = re.search(r"F5-\d{4,5}[A-Z]([2-6]\d)[2-6]\d", u)
    if gm:
        return int(gm.group(1))
    kvr_m = re.search(r"^KVR(?:48|5\d|6\d)[A-Z]([2-6]\d)", u)
    if kvr_m:
        return int(kvr_m.group(1))
    return None


def _extract_speed_from_mpn(mpn: Optional[str]) -> Optional[int]:
    """Decode rated DDR5 speed (MT/s) encoded in a manufacturer MPN."""
    if not mpn:
        return None
    u = re.sub(r"-OS$", "", mpn.strip().upper())
    om = decode_origin_memory_mpn(u)
    if om and om["is_ddr5"] and om["speed_mt"] in SUPPORTED_SPEEDS:
        return om["speed_mt"]
    kg = decode_kingston_mpn(u)
    if kg and kg["speed_mt"] in SUPPORTED_SPEEDS:
        return kg["speed_mt"]
    tg = decode_teamgroup_mpn(u)
    if tg and tg["speed_mt"] in SUPPORTED_SPEEDS:
        return tg["speed_mt"]
    cm = decode_corsair_mpn(u)
    if cm and cm["speed_mt"] in SUPPORTED_SPEEDS:
        return cm["speed_mt"]
    pt = decode_patriot_mpn(u)
    if pt and pt["speed_mt"] in SUPPORTED_SPEEDS:
        return pt["speed_mt"]
    kv = decode_klevv_mpn(u)
    if kv and kv["speed_mt"] in SUPPORTED_SPEEDS:
        return kv["speed_mt"]
    ad = decode_adata_mpn(u)
    if ad and ad["speed_mt"] in SUPPORTED_SPEEDS:
        return ad["speed_mt"]

    m4 = re.search(r"(?:^|[^0-9])(10000|[4-9]\d{3})(?:[A-Z]|$|[^0-9])", u)
    if m4:
        spd = int(m4.group(1))
        if spd in SUPPORTED_SPEEDS:
            return spd

    kvr_spd = re.match(r"^K(?:VR|CP5?)(48|52|56|60|64)[A-Z]", u)
    if kvr_spd:
        spd = int(kvr_spd.group(1)) * 100
        if spd in SUPPORTED_SPEEDS:
            return spd

    m2 = re.search(r"(?:KF5|G|EU)(\d{2})[C0U]", u)
    if m2:
        spd = int(m2.group(1)) * 100
        if spd in SUPPORTED_SPEEDS:
            return spd

    m3 = re.search(r"-(\d{2})[A-Z]\d{3}", u)
    if m3:
        spd = int(m3.group(1)) * 100
        if spd in SUPPORTED_SPEEDS:
            return spd

    vc = _decode_vcolor_mpn(u)
    if vc and vc["speed_mt"] in SUPPORTED_SPEEDS:
        return vc["speed_mt"]

    return None


def detect_mpn_warning(
    *,
    title: str,
    mpn: Optional[str],
    reported_speed_mt: Optional[int] = None,
    reported_cas: Optional[int] = None,
    reported_timings: Optional[str] = None,
    reported_capacity_gb: Optional[int] = None,
) -> Optional[str]:
    """Return a concise warning message when an MPN is truncated or conflicts with listing specs."""
    if not mpn:
        return None

    notes: list[str] = []
    vc = _decode_vcolor_mpn(mpn)
    if vc and len(vc["suffix"]) == 2 and not vc["tag"]:
        notes.append(
            f"MPN '{mpn}' appears truncated on listing (missing trailing suffix such as '-DK'/'-DW' or 'K')."
        )

    cleaned_title = clean_text(title)
    low_title = cleaned_title.lower()
    mpn_speed = _extract_speed_from_mpn(mpn)
    title_speed = extract_speed_mt(cleaned_title, None)
    cmp_speed = title_speed or reported_speed_mt
    # Workaround: Retailers such as Box.co.uk advertise JEDEC base SPD (4800 MHz) in titles alongside
    # XMP/EXPO 6000+ MPNs; exempt 4800 MHz here so valid high-speed kits aren't flagged as speed conflicts.
    if mpn_speed is not None and cmp_speed is not None and cmp_speed != 4800 and mpn_speed != cmp_speed:
        notes.append(f"Speed conflict: MPN encodes {mpn_speed} MT/s while listing states {cmp_speed} MT/s.")

    # CAS latency check against authoritative MPN CL (Kingston / V-Color / G.Skill)
    mpn_cas = extract_mpn_cas(mpn)
    cmp_cas = reported_cas
    if reported_timings and "-" in str(reported_timings):
        try:
            cmp_cas = int(str(reported_timings).split("-")[0])
        except ValueError:
            pass
    if mpn_cas is not None and cmp_cas is not None and mpn_cas != cmp_cas:
        notes.append(f"CAS conflict: MPN encodes CL{mpn_cas} while listing/timings state CL{cmp_cas}.")

    # Capacity, RGB feature flag, refurbished state, and title PC5-xxxxx checks across decoded MPNs
    om = decode_origin_memory_mpn(mpn)
    kg = decode_kingston_mpn(mpn) if not om else None
    tg = decode_teamgroup_mpn(mpn) if not (om or kg) else None
    cm = decode_corsair_mpn(mpn) if not (om or kg or tg) else None
    pt = decode_patriot_mpn(mpn) if not (om or kg or tg or cm) else None
    kv = decode_klevv_mpn(mpn) if not (om or kg or tg or cm or pt) else None
    ad = decode_adata_mpn(mpn) if not (om or kg or tg or cm or pt or kv) else None
    if om and not om["is_ddr5"]:
        notes.append(f"Generation conflict: Origin Memory MPN '{mpn}' encodes DDR{om['generation']}, not DDR5.")
    mpn_cap = (
        om["capacity_gb"]
        if om
        else (
            kg["capacity_gb"]
            if kg
            else (
                tg["capacity_gb"]
                if tg
                else (
                    cm["capacity_gb"]
                    if cm
                    else (pt["capacity_gb"] if pt else (kv["capacity_gb"] if kv else (ad["capacity_gb"] if ad else None)))
                )
            )
        )
    )
    if mpn_cap is not None and reported_capacity_gb is not None and mpn_cap != reported_capacity_gb:
        notes.append(
            f"Capacity conflict: MPN encodes {mpn_cap}GB while listing states {reported_capacity_gb}GB."
        )

    if cm and cm["is_refurbished"] and "refurb" not in low_title:
        notes.append(f"Refurbished SKU: MPN '{mpn}' (-RF) indicates factory-refurbished kit.")

    # CMP (Dominator Titanium RGB) titles routinely omit the word 'RGB', so only flag K/H/G/T mismatches
    mpn_rgb = (
        kg["is_rgb"]
        if kg
        else (
            tg["is_rgb"]
            if tg
            else (
                cm["is_rgb"]
                if (cm and cm["family_code"] != "P")
                else (pt["is_rgb"] if pt else (kv["is_rgb"] if kv else (ad["is_rgb"] if ad else None)))
            )
        )
    )
    if mpn_rgb is not None:
        title_has_rgb = "rgb" in low_title or "argb" in low_title
        if mpn_rgb and not title_has_rgb:
            notes.append("Feature mismatch: MPN encodes RGB lighting while listing title omits RGB.")
        elif not mpn_rgb and title_has_rgb:
            notes.append("Feature mismatch: listing title states RGB while MPN indicates non-RGB.")

    expected_spd = mpn_speed or reported_speed_mt
    if expected_spd:
        for pc5_m in re.finditer(r"\bPC5[-\s]*(\d{5})(?!\d)", cleaned_title, flags=re.I):
            pc5_code = int(pc5_m.group(1))
            pc5_spd = _PC5_TO_MT.get(pc5_code)
            if pc5_spd and pc5_spd != expected_spd:
                notes.append(
                    f"PC5 conflict: title states PC5-{pc5_code} ({pc5_spd} MT/s) on {expected_spd} MT/s kit."
                )

    return " ".join(notes) if notes else None


def extract_speed_mt(text: str, mpn: Optional[str] = None) -> Optional[int]:
    """Extract rated DDR5 speed in MT/s across JEDEC minimums (4000/4800+) up to 10000+.

    Normalizes PC5-xxxxx bandwidth codes first (e.g. PC5-56000 -> 7000MT) and prefers the
    MPN's rated speed over any JEDEC SPD fallback speed shown in retailer titles.
    """
    mpn_speed = _extract_speed_from_mpn(mpn)
    if mpn_speed is not None:
        return mpn_speed

    combined = f"{text} {mpn or ''}"

    def _pc5_repl(m: re.Match) -> str:
        """Workaround: rewrite valid PC5-xxxxx bandwidth codes to MT/s and neutralize unmapped PC5 values."""
        pc5_val = int(m.group(1))
        spd = _PC5_TO_MT.get(pc5_val)
        if spd:
            return f"{spd}MT"
        return "OTHER_PC5"

    cleaned = re.sub(r"PC5[-\s]*(\d{5})", _pc5_repl, combined, flags=re.I)

    speed_opts = "|".join(str(s) for s in SUPPORTED_SPEEDS)
    matches = re.findall(
        rf"(?<![£$€])(?:\bDDR5[-\s]*|\b|\()({speed_opts})\s*(?:MT/s|MT|MHz|Mhz|mhz)?\b",
        cleaned,
        flags=re.I,
    )
    if not matches:
        return None

    speeds = [int(x) for x in matches if int(x) in SUPPORTED_SPEEDS]
    return max(speeds) if speeds else None


def extract_full_timings_from_text(
    text: str,
    expected_cas: Optional[int] = None,
) -> Optional[str]:
    """Extract and validate a full DDR5 timing tuple (e.g. '30-36-36-76' or '30-36-36')."""
    if not text:
        return None
    matches = re.finditer(
        r"(CL\s*)?([2-6]\d)\s*[-/]\s*([2-6]\d)\s*[-/]\s*([2-6]\d)(?:\s*[-/]\s*(\d{2,3}))?\b",
        text,
        flags=re.I,
    )
    best_3: Optional[str] = None
    for m in matches:
        has_cl_prefix = bool(m.group(1))
        tcl = int(m.group(2))
        trcd = int(m.group(3))
        trp = int(m.group(4))
        tras = int(m.group(5)) if m.group(5) else None

        if not (22 <= tcl <= 64 and 22 <= trcd <= 68 and 22 <= trp <= 68):
            continue
        if trcd < tcl - 2 or trp < tcl - 2:
            continue
        if expected_cas is not None and tcl != expected_cas:
            continue
        if tras is not None:
            if not (46 <= tras <= 165) or tras < trp + 15:
                continue
            return f"{tcl}-{trcd}-{trp}-{tras}"
        # For 3-part tuples with all identical numbers (e.g. '32-32-32'), require CL/Timing context
        if tcl == trcd == trp and not has_cl_prefix:
            ctx = text[max(0, m.start() - 28):m.start()]
            if not re.search(r"(?:CL|CAS|Timing|Latency|DDR5-\d{4})", ctx, flags=re.I):
                continue
        if best_3 is None:
            best_3 = f"{tcl}-{trcd}-{trp}"
    return best_3


def extract_timings(text: str, mpn: Optional[str] = None) -> tuple[Optional[int], Optional[str]]:
    """Extract CAS latency (int) and full timing string (e.g. '30-38-38-76')."""
    combined = f"{text} {mpn or ''}"

    cas = None
    cl_m = re.search(r"\b(?:CL|CAS(?:\s+Latency)?)\s*[-:]?\s*([2-6]\d)\b", combined, flags=re.I)
    if cl_m:
        cas = int(cl_m.group(1))

    if cas is None:
        c_m = re.search(r"(?:\d{4,5}|\b)C([2-6]\d)\b", combined, flags=re.I)
        if c_m:
            cas = int(c_m.group(1))

    if cas is None and mpn:
        u = re.sub(r"-OS$", "", mpn.strip().upper())
        # Check schema-aware MPN decoders first so capacity+speed pairs (e.g. 5128G6000) never shadow HC40/CL40.
        cas = extract_mpn_cas(u)
        if cas is None:
            gm = re.search(r"J([2-6]\d)([2-6]\d)", u)
            if gm:
                cas = int(gm.group(1))
        if cas is None:
            cm = re.search(r"\d{4,5}[A-Z]([2-6]\d)", u)
            if cm:
                cas = int(cm.group(1))
        if cas is None:
            km = re.search(r"-(?:4\d|5\d|6\d|7\d|8\d|9\d)[A-Z]([2-6]\d)\d[A-Z]", u)
            if km:
                cas = int(km.group(1))
        if cas is None:
            pm = re.search(r"(?:HC|CU|C)([2-6]\d)", u)
            if pm:
                cas = int(pm.group(1))

    if cas is not None and not (22 <= cas <= 64):
        cas = None

    full_timings = extract_full_timings_from_text(combined, expected_cas=cas)
    if not full_timings and cas is None:
        full_timings = extract_full_timings_from_text(combined, expected_cas=None)

    if full_timings:
        cas = int(full_timings.split("-")[0])

    if not full_timings and mpn:
        u = mpn.upper()
        gm = re.search(r"J([2-6]\d)([2-6]\d)", u)
        if gm:
            t1, t2 = int(gm.group(1)), int(gm.group(2))
            if 22 <= t1 <= 64 and 22 <= t2 <= 68:
                cas = t1
                full_timings = f"{t1}-{t2}-{t2}"

    if cas is not None and not full_timings:
        full_timings = f"CL{cas}"

    return cas, full_timings


def extract_brand(text: str) -> str:
    """Identify the module brand from ``BRANDS`` (default ``Other``)."""
    low = text.lower()
    if "team group" in low:
        return "TeamGroup"
    if "origin code" in low or "mem-bwn" in low or re.search(r"\bocl\d{4,6}d-", low):
        return "Biwin"
    for b in BRANDS:
        if b.lower() in low:
            if b == "XPG":
                return "ADATA XPG"
            if b == "Predator":
                return "Acer Predator"
            return b
    if decode_origin_memory_mpn(extract_mpn(text)):
        return "Origin Storage"
    if decode_corsair_mpn(extract_mpn(text)):
        return "Corsair"
    if decode_patriot_mpn(extract_mpn(text)):
        return "Patriot"
    kv = decode_klevv_mpn(extract_mpn(text))
    if kv:
        return "Klevv"
    ad = decode_adata_mpn(extract_mpn(text))
    if ad:
        return ad["brand"]
    return "Other"


_SP_KNOWN_COLORS: dict[str, str] = {
    "SP016GXLWU60FFSJ": "Black",
    "SP032GXLWU60FFDJ": "Black",
    "SP032GXLWU60FFDE": "Black",
    "SP032GXLWU60AFDE": "Black",
    "SP064GXLWU60AFDE": "Black",
    "SP032GXLWU60AFDF": "Black",
    "SP064GXLWU60AFDF": "Black",
    "SP032GXLWU60FFDK": "Black",
    "SP016GXLWU60FFSK": "Grey",
    "SP016GXLWU60FFSL": "White",
    "SP032GXLWU60FFDL": "White",
    "SP032GXLWU60FFDG": "White",
    "SP032GXLWU60AFDG": "White",
    "SP032GXLWU60AFDH": "White",
    "SP064GXLWU60AFDH": "White",
    "SP016GXLWU60FFSM": "White",
}

_COLOR_TITLE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bcool\s+grey\b", re.I), "Cool Grey"),
    (re.compile(r"\bblackout\b", re.I), "Blackout"),
    (re.compile(r"\bblack(?!\s*friday)\b", re.I), "Black"),
    (re.compile(r"\bwhite(?!\s*label)\b", re.I), "White"),
    (re.compile(r"\bsilver\b", re.I), "Silver"),
    (re.compile(r"\b(?:grey|gray)\b", re.I), "Grey"),
    (re.compile(r"\bgold\b", re.I), "Gold"),
    (re.compile(r"\bcharcoal\b", re.I), "Charcoal"),
    (re.compile(r"\bobsidian\b", re.I), "Obsidian"),
    (re.compile(r"\bgraphite\b", re.I), "Graphite"),
    (re.compile(r"\bgunmetal\b", re.I), "Gunmetal"),
    (re.compile(r"\bchrome\b", re.I), "Chrome"),
    (re.compile(r"\btitanium\b", re.I), "Titanium"),
    (re.compile(r"\bblue\b", re.I), "Blue"),
    (re.compile(r"\bred\b", re.I), "Red"),
    (re.compile(r"\bpink\b", re.I), "Pink"),
)

_COLOR_FAMILY_MAP = {
    "black": "dark",
    "blackout": "dark",
    "obsidian": "dark",
    "charcoal": "dark",
    "graphite": "dark",
    "white": "light",
    "silver": "metal",
    "grey": "metal",
    "cool grey": "metal",
    "gunmetal": "metal",
    "chrome": "metal",
    "titanium": "metal",
    "gold": "gold",
    "blue": "blue",
    "red": "red",
    "pink": "pink",
    "green": "green",
    "orange tuf": "orange",
    "torque": "metal",
}


def _extract_mpn_color(mpn: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Decode heatspreader colour directly from manufacturer MPN conventions."""
    if not mpn:
        return (None, None)
    u = mpn.strip().upper()

    cm = decode_corsair_mpn(u)
    if cm:
        return (cm["color"], "Corsair MPN")

    kg = decode_kingston_mpn(u)
    if kg:
        c = {"B": "Black", "W": "White", "S": "Silver"}.get(kg["color_code"])
        if c:
            return (c, "Kingston MPN")

    tg = decode_teamgroup_mpn(u)
    if tg:
        sc = tg["series_code"]
        if sc in ("F3", "LB", "FX", "TC", "TCE"):
            return ("Black", "TeamGroup MPN")
        if sc in ("F4", "FW", "LW", "TCW"):
            return ("White", "TeamGroup MPN")
        if sc == "LR":
            return ("Red", "TeamGroup MPN")

    vc = _decode_vcolor_mpn(u)
    if vc and vc["suffix"]:
        c = {"K": "Black", "W": "White", "S": "Silver"}.get(vc["suffix"][0])
        if c:
            return (c, "V-Color MPN")

    if u.startswith("F5-") and "-" in u:
        tail = u.split("-")[-1]
        if tail.endswith(("W", "RW", "SW", "NW")):
            return ("White", "G.Skill MPN")
        if tail.endswith(("TZ5S", "TZ5NS", "TR5S")):
            return ("Silver", "G.Skill MPN")
        if tail.endswith(("TR5G", "TZ5G")):
            return ("Gold", "G.Skill MPN")
        if tail.endswith(("K", "RK", "B")) or tail in ("TZ5N", "TZ5NR", "TZ5R", "TZ5NX", "TZ5NXR", "FX5", "FX5X", "RM5"):
            return ("Black", "G.Skill MPN")

    ad = decode_adata_mpn(u)
    if ad and ad["color"]:
        return (ad["color"], "ADATA MPN")

    if re.match(r"^C[PT].+U5B$", u):
        return ("Black", "Crucial MPN")
    if re.match(r"^C[PT].+U5W$", u):
        return ("White", "Crucial MPN")

    if re.match(r"^OCL\d{4,6}D-V([KSWB])$", u):
        ocl_col = {"S": "Silver", "K": "Black", "B": "Black", "W": "White"}.get(u[-1])
        if ocl_col:
            return (ocl_col, "Biwin Origin Code MPN")

    if u in _SP_KNOWN_COLORS:
        return (_SP_KNOWN_COLORS[u], "Silicon Power MPN")

    pt = decode_patriot_mpn(u)
    if pt and pt["color"]:
        return (pt["color"], "Patriot MPN")

    kv = decode_klevv_mpn(u)
    if kv and kv["color"]:
        return (kv["color"], "Klevv MPN")

    return (None, None)


def _extract_title_color(text: str) -> Optional[str]:
    """Extract unambiguous single colour token from cleaned listing title/options text."""
    if not text:
        return None
    cleaned = clean_text(text)
    # Workaround: "Dominator Titanium" is a Corsair model series name rather than a metallic-grey colour,
    # and multi-variant titles like "Black/White" name both SKUs at once — strip both before scanning.
    cleaned = re.sub(r"\bdominator\s+titanium\b", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\b(?:black|white|grey|silver)\s*/\s*(?:black|white|grey|silver)\b", "", cleaned, flags=re.I)
    hits: list[str] = []
    seen_fams: set[str] = set()
    for pat, label in _COLOR_TITLE_PATTERNS:
        if pat.search(cleaned):
            fam = _COLOR_FAMILY_MAP.get(label.lower(), label.lower())
            if fam not in seen_fams:
                seen_fams.add(fam)
                hits.append(label)
    return hits[0] if len(hits) == 1 else None


def extract_module_color(
    *,
    title: str,
    mpn: Optional[str] = None,
    brand: Optional[str] = None,
    extra_text: str = "",
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Resolve ``(color, color_source, color_warning)`` from MPN codes and listing text."""
    del brand
    mpn_col, mpn_src = _extract_mpn_color(mpn)
    title_col = _extract_title_color(title)
    if not title_col and extra_text:
        title_col = _extract_title_color(extra_text)

    if mpn_col and title_col:
        m_fam = _COLOR_FAMILY_MAP.get(mpn_col.lower(), mpn_col.lower())
        t_fam = _COLOR_FAMILY_MAP.get(title_col.lower(), title_col.lower())
        if m_fam != t_fam:
            return (
                mpn_col,
                mpn_src,
                f"Colour conflict: MPN encodes {mpn_col} while listing title states {title_col}.",
            )
        return (mpn_col, mpn_src, None)
    if mpn_col:
        return (mpn_col, mpn_src, None)
    if title_col:
        return (title_col, "Listing Title", None)
    return (None, None, None)


def is_expo_ull_profile(text: str) -> bool:
    """Return True for confirmed AMD EXPO 1.2 / EXPO ULL (Ultra-Low Latency) kits."""
    low = (text or "").lower()
    if re.search(r"\bexpo\s*v?1\.2\b", low):
        return True
    if "expo" in low and (
        re.search(r"\bull\b", low)
        or "ultra low latency" in low
        or "ultra-low latency" in low
        or "xot1" in low
        or "tz5nx" in low
    ):
        return True
    return False


def extract_profile(text: str) -> str:
    """Detect overclocking profile support (EXPO 1.2 / ULL, AMD EXPO, Intel XMP 3.0, or dual)."""
    low = text.lower()
    has_expo = "expo" in low or is_expo_ull_profile(low)
    has_xmp = "xmp" in low
    has_ull = is_expo_ull_profile(low)
    if has_ull and has_xmp:
        return "EXPO 1.2 / ULL + XMP"
    if has_ull:
        return "EXPO 1.2 / ULL"
    if has_expo and has_xmp or "dual profile" in low:
        return "EXPO + XMP"
    if has_expo:
        return "AMD EXPO"
    if has_xmp:
        return "Intel XMP 3.0"
    if (
        "origin storage" in low
        or "jedec" in low
        or "valueram" in low
        or re.search(r"\b(?:kvr(?:48|5\d|6\d)|kcp5|om\d{1,3}g5|m323r|hmcg\d|mem-dr5|ad5u|ted5|ct\d+g\d+c\d+u5)", low)
    ):
        return "JEDEC"
    return "XMP / EXPO"


def compute_latency_ns(speed_mt: Optional[int], cas: Optional[int]) -> Optional[float]:
    """Compute true first-word CAS latency in nanoseconds: ``(CL * 2000) / MT_s``."""
    if not speed_mt or not cas:
        return None
    return round((cas * 2000.0) / speed_mt, 2)


def _detect_ambiguous_listing(
    *,
    title: str,
    extra_text: str,
    full_text: str,
    retailer: str,
    source_id: str,
    price_gbp: float,
    url: str,
    parsed_mpn: Optional[str],
    speed_mt: Optional[int],
    stock_status: str,
    stock_text: str,
    scraped_at: Optional[str],
    allow_sodimm: bool,
) -> Optional[AmbiguousListing]:
    """Identify desktop DDR5 listings with conflicting, typo'd, or ambiguous specifications."""
    if price_gbp < 20.0 or price_gbp > 8000.0:
        return None
    if not _passes_ddr5_prefilter(full_text, allow_sodimm=allow_sodimm):
        return None

    low_full = full_text.lower()
    low_title = clean_text(title).lower()
    low_extra = clean_text(extra_text).lower()

    # Do not flag legitimate unsupported/quad kit listings as ambiguous
    for pat in _UNSUPPORTED_NON_KIT_PATS:
        if re.search(pat, low_full):
            return None

    title_hits = [cfg for cfg, _ in _match_kit_candidates(low_title)]
    full_hits = [cfg for cfg, _ in _match_kit_candidates(low_full)]
    contact = VENDOR_CONTACTS.get(source_id, {})
    brand = extract_brand(full_text)
    cleaned_title = clean_text(title)
    excerpt = clean_text(extra_text)[:260]

    # 1. Conflicting kit configs / capacities between title and description
    if len(full_hits) > 1:
        hits_str = " vs ".join(full_hits)
        primary = title_hits[0] if len(title_hits) == 1 else full_hits[0]
        return AmbiguousListing(
            title=cleaned_title,
            retailer=retailer,
            source_id=source_id,
            price_gbp=round(float(price_gbp), 2),
            url=url,
            issue_type="Conflicting Capacity",
            issue_summary=f"Conflicting kit configurations in listing ({hits_str})",
            issue_details=f"Title states '{cleaned_title}', while card/description text states '{excerpt}'.",
            suggested_fix=(
                f"Verify the SKU/MPN ({parsed_mpn or 'on listing'}) and update the conflicting description/meta text "
                f"to match the true module configuration (likely {primary} = {_KIT_EXPECTED_GB.get(primary, '')}GB)."
            ),
            detected_kits=tuple(full_hits),
            speed_mt=speed_mt,
            mpn=parsed_mpn,
            brand=brand,
            stock_status=stock_status,
            stock_text=stock_text,
            scraped_at=scraped_at,
            vendor_email=contact.get("email"),
            vendor_contact_url=contact.get("contact_url"),
            vendor_contact_method=contact.get("method") or "",
        )

    if len(full_hits) == 1:
        cfg = full_hits[0]
        forbidden = _KIT_FORBIDDEN_GB.get(cfg)
        if forbidden and re.search(forbidden, low_full):
            bad_cap_m = re.search(forbidden, low_full)
            bad_cap = bad_cap_m.group(0).upper() if bad_cap_m else "other capacity"
            return AmbiguousListing(
                title=cleaned_title,
                retailer=retailer,
                source_id=source_id,
                price_gbp=round(float(price_gbp), 2),
                url=url,
                issue_type="Conflicting Capacity",
                issue_summary=f"Module layout ({cfg}) conflicts with mentioned capacity ({bad_cap})",
                issue_details=f"Detected '{cfg}' alongside conflicting '{bad_cap}' in: '{excerpt or cleaned_title}'.",
                suggested_fix=f"Confirm total capacity is {_KIT_EXPECTED_GB[cfg]}GB for {cfg} and remove conflicting '{bad_cap}' references.",
                detected_kits=(cfg,),
                speed_mt=speed_mt,
                mpn=parsed_mpn,
                brand=brand,
                stock_status=stock_status,
                stock_text=stock_text,
                scraped_at=scraped_at,
                vendor_email=contact.get("email"),
                vendor_contact_url=contact.get("contact_url"),
                vendor_contact_method=contact.get("method") or "",
            )

        # 2. Valid kit config, but DDR5 speed is missing or misformatted (e.g. GHz / comma typo)
        if speed_mt not in SUPPORTED_SPEEDS:
            ghz_m = re.search(r"\b(\d{4})\s*ghz\b", low_full)
            comma_m = re.search(r"\b([4-9],\d{3})\s*(?:mhz|mt/s)?\b", low_full)
            if ghz_m:
                summary = f"Speed unit typo '{ghz_m.group(1)}GHz' instead of '{ghz_m.group(1)}MT/s' / MHz"
                fix = f"Correct '{ghz_m.group(1)}GHz' to '{ghz_m.group(1)} MT/s' (or {ghz_m.group(1)} MHz)."
            elif comma_m:
                fixed = comma_m.group(1).replace(",", "")
                summary = f"Comma-formatted clock '{comma_m.group(1)}' without plain MT/s rating"
                fix = f"Include standard speed notation such as '{fixed} MT/s' in the title."
            else:
                summary = f"Missing DDR5 rated speed (MT/s) for {cfg} kit"
                fix = f"Include the rated DDR5 transfer speed (e.g. 5600 / 6000 MT/s) and PC5 rating in the title."
            return AmbiguousListing(
                title=cleaned_title,
                retailer=retailer,
                source_id=source_id,
                price_gbp=round(float(price_gbp), 2),
                url=url,
                issue_type="Missing / Typo Speed",
                issue_summary=summary,
                issue_details=f"Title: '{cleaned_title}'.",
                suggested_fix=fix,
                detected_kits=(cfg,),
                speed_mt=None,
                mpn=parsed_mpn,
                brand=brand,
                stock_status=stock_status,
                stock_text=stock_text,
                scraped_at=scraped_at,
                vendor_email=contact.get("email"),
                vendor_contact_url=contact.get("contact_url"),
                vendor_contact_method=contact.get("method") or "",
            )

    # 3. Multi-module / kit indicator present without 2xN breakdown
    if not full_hits:
        cap_m = re.search(rf"\b(16|24|32|48|64|128)\s*{_GB_UNIT}\b", low_full)
        is_kit_phrase = bool(re.search(r"\b(?:kit|dual\s*channel)\b", low_full))
        is_single_stick_wording = bool(re.search(r"\bmemory\s+module\b", low_full)) and not is_kit_phrase
        if cap_m and is_kit_phrase and not is_single_stick_wording:
            tot_gb = int(cap_m.group(1))
            ghz_m = re.search(r"\b(\d{4})\s*ghz\b", low_full)
            extra_note = f" (also contains unit typo '{ghz_m.group(1)}GHz')" if ghz_m else ""
            return AmbiguousListing(
                title=cleaned_title,
                retailer=retailer,
                source_id=source_id,
                price_gbp=round(float(price_gbp), 2),
                url=url,
                issue_type="Missing Module Layout",
                issue_summary=f"States {tot_gb}GB DDR5 kit without module count (e.g. 2×{tot_gb // 2}GB vs 4×{tot_gb // 4}GB){extra_note}",
                issue_details=f"Listing text '{excerpt or cleaned_title}' omits DIMM count/layout and kit MPN.",
                suggested_fix=f"Specify the exact DIMM layout (such as 2x{tot_gb // 2}GB) and full manufacturer MPN in the listing title.",
                detected_kits=(),
                speed_mt=speed_mt,
                mpn=parsed_mpn,
                brand=brand,
                stock_status=stock_status,
                stock_text=stock_text,
                scraped_at=scraped_at,
                vendor_email=contact.get("email"),
                vendor_contact_url=contact.get("contact_url"),
                vendor_contact_method=contact.get("method") or "",
            )

    return None


def inspect_listing(
    *,
    title: str,
    retailer: str,
    source_id: str,
    price_gbp: float,
    url: str,
    extra_text: str = "",
    mpn: Optional[str] = None,
    stock_status: str = "in_stock",
    stock_text: str = "In Stock",
    condition: str = "New",
    original_price_gbp: Optional[float] = None,
    discount_gbp: Optional[float] = None,
    is_short_term_sale: bool = False,
    sale_badge: Optional[str] = None,
    voucher_code: Optional[str] = None,
    shipping_note: Optional[str] = None,
    buying_format: Optional[str] = None,
    bin_price_gbp: Optional[float] = None,
    ebay_item_id: Optional[str] = None,
    image_url: Optional[str] = None,
    scraped_at: Optional[str] = None,
    allow_sodimm: bool = False,
) -> tuple[Optional[RamListing], Optional[AmbiguousListing]]:
    """Build either a clean RamListing or an AmbiguousListing when specs conflict/omit key fields."""
    full_text = clean_text(f"{title} {extra_text}")
    parsed_mpn = (
        mpn
        or extract_labeled_mpn(title)
        or extract_mpn(title)
        or extract_labeled_mpn(full_text)
        or extract_mpn(full_text)
    )
    speed_mt = extract_speed_mt(title, parsed_mpn)
    if speed_mt is None:
        speed_mt = extract_speed_mt(full_text, parsed_mpn)

    kit_info = detect_kit_config(full_text, allow_sodimm=allow_sodimm)
    if not kit_info or speed_mt not in SUPPORTED_SPEEDS:
        amb = _detect_ambiguous_listing(
            title=title,
            extra_text=extra_text,
            full_text=full_text,
            retailer=retailer,
            source_id=source_id,
            price_gbp=price_gbp,
            url=url,
            parsed_mpn=parsed_mpn,
            speed_mt=speed_mt,
            stock_status=stock_status,
            stock_text=stock_text,
            scraped_at=scraped_at,
            allow_sodimm=allow_sodimm,
        )
        return None, amb

    kit_config, capacity_gb = kit_info
    cas, timings = extract_timings(title, parsed_mpn)
    timings_source = None
    if not timings or "-" not in timings:
        full_cas, full_tim = extract_timings(full_text, parsed_mpn)
        if full_tim and ("-" in full_tim or not timings):
            cas, timings = full_cas, full_tim

    if timings and "-" in timings:
        if extract_full_timings_from_text(full_text, expected_cas=cas):
            timings_source = "Listing"
        else:
            timings_source = "MPN Decode"
    elif cas is not None:
        timings_source = "CAS Only"

    latency_ns = compute_latency_ns(speed_mt, cas)
    kg = decode_kingston_mpn(parsed_mpn)
    tg = decode_teamgroup_mpn(parsed_mpn) if not kg else None
    cm = decode_corsair_mpn(parsed_mpn) if not (kg or tg) else None
    pt = decode_patriot_mpn(parsed_mpn) if not (kg or tg or cm) else None
    kv = decode_klevv_mpn(parsed_mpn) if not (kg or tg or cm or pt) else None
    ad = decode_adata_mpn(parsed_mpn) if not (kg or tg or cm or pt or kv) else None
    brand = extract_brand(full_text)
    if brand == "Other" and cm:
        brand = "Corsair"
    elif brand == "Other" and pt:
        brand = "Patriot"
    elif brand == "Other" and kv:
        brand = "Klevv"
    elif brand == "Other" and ad:
        brand = ad["brand"]
    profile = extract_profile(full_text)
    rgb = (
        "rgb" in full_text.lower()
        or "argb" in full_text.lower()
        or bool(kg and kg["is_rgb"])
        or bool(tg and tg["is_rgb"])
        or bool(cm and cm["is_rgb"])
        or bool(pt and pt["is_rgb"])
        or bool(kv and kv["is_rgb"])
        or bool(ad and ad["is_rgb"])
    )
    if condition == "New" and cm and cm["is_refurbished"]:
        condition = "Refurbished"
    form_factor = detect_form_factor(full_text)
    color, color_source, color_warning = extract_module_color(
        title=title,
        mpn=parsed_mpn,
        brand=brand,
        extra_text=extra_text,
    )

    disc_gbp = discount_gbp
    orig = original_price_gbp
    if orig and orig > price_gbp and not disc_gbp:
        disc_gbp = round(orig - price_gbp, 2)
    elif disc_gbp and disc_gbp > 0 and not orig:
        orig = round(price_gbp + disc_gbp, 2)

    disc_pct = None
    if orig and orig > price_gbp:
        disc_pct = round(((orig - price_gbp) / orig) * 100.0, 1)
        if disc_pct >= 2.0:
            is_short_term_sale = True
            if not sale_badge:
                sale_badge = f"Save {disc_pct:.0f}% (-£{disc_gbp:.2f})"
    elif is_short_term_sale and not sale_badge:
        sale_badge = "Short-Term Sale"

    mpn_warning = detect_mpn_warning(
        title=title,
        mpn=parsed_mpn,
        reported_speed_mt=speed_mt,
        reported_cas=cas,
        reported_timings=timings,
        reported_capacity_gb=capacity_gb,
    )
    conflict_amb: Optional[AmbiguousListing] = None
    if parsed_mpn and mpn_warning and any(
        k in mpn_warning for k in ("Speed conflict:", "CAS conflict:", "Capacity conflict:")
    ):
        contact = VENDOR_CONTACTS.get(source_id, {})
        conflict_amb = AmbiguousListing(
            title=clean_text(title),
            retailer=retailer,
            source_id=source_id,
            price_gbp=round(float(price_gbp), 2),
            url=url,
            issue_type="MPN / Title Mismatch",
            issue_summary=mpn_warning,
            issue_details=f"Title states '{clean_text(title)}' alongside MPN '{parsed_mpn}'.",
            suggested_fix=(
                f"Verify the manufacturer SKU '{parsed_mpn}' speed rating and align the retailer listing title/spec speed."
            ),
            detected_kits=(kit_config,),
            speed_mt=speed_mt,
            mpn=parsed_mpn,
            brand=brand,
            stock_status=stock_status,
            stock_text=stock_text,
            scraped_at=scraped_at,
            vendor_email=contact.get("email"),
            vendor_contact_url=contact.get("contact_url"),
            vendor_contact_method=contact.get("method") or "",
        )

    return (
        RamListing(
            title=clean_text(title),
            retailer=retailer,
            source_id=source_id,
            price_gbp=round(float(price_gbp), 2),
            url=url,
            speed_mt=speed_mt,
            capacity_gb=capacity_gb,
            kit_config=kit_config,
            cas_latency=cas,
            timings=timings,
            timings_source=timings_source,
            latency_ns=latency_ns,
            brand=brand,
            mpn=parsed_mpn,
            mpn_warning=mpn_warning,
            profile=profile,
            rgb=rgb,
            form_factor=form_factor,
            color=color,
            color_source=color_source,
            color_warning=color_warning,
            stock_status=stock_status,
            stock_text=stock_text,
            condition=condition,
            original_price_gbp=round(orig, 2) if orig else None,
            discount_gbp=round(disc_gbp, 2) if disc_gbp else None,
            discount_pct=disc_pct,
            is_short_term_sale=is_short_term_sale,
            sale_badge=sale_badge,
            voucher_code=voucher_code,
            shipping_note=shipping_note,
            buying_format=buying_format,
            bin_price_gbp=round(float(bin_price_gbp), 2) if bin_price_gbp else None,
            ebay_item_id=ebay_item_id,
            image_url=image_url,
            scraped_at=scraped_at,
        ),
        conflict_amb,
    )


def build_listing(**kwargs) -> Optional[RamListing]:
    """Convenience wrapper around :func:`inspect_listing` returning only valid :class:`RamListing`."""
    listing, _ = inspect_listing(**kwargs)
    return listing


def flag_problematic_listings(listings: list[Any]) -> dict[str, dict]:
    """Flag listings priced 5% or more below the lowest direct UK supplier price per kit."""
    def _g(obj: Any, attr: str, default: Any = None) -> Any:
        return obj.get(attr, default) if isinstance(obj, dict) else getattr(obj, attr, default)

    def _s(obj: Any, attr: str, val: Any) -> None:
        if isinstance(obj, dict):
            obj[attr] = val
        else:
            setattr(obj, attr, val)

    baselines: dict[str, dict] = {}
    for kit in SUPPORTED_KITS:
        kit_items = [x for x in listings if _g(x, "kit_config") == kit]
        if not kit_items:
            continue

        direct_purchasable = [
            x
            for x in kit_items
            if _g(x, "source_id") in DIRECT_UK_SUPPLIER_IDS and _g(x, "stock_status") != "out_of_stock"
        ]
        direct_pool = direct_purchasable or [
            x for x in kit_items if _g(x, "source_id") in DIRECT_UK_SUPPLIER_IDS
        ]
        if not direct_pool:
            continue

        min_item = min(direct_pool, key=lambda x: float(_g(x, "price_gbp", 0.0)))
        direct_min = float(_g(min_item, "price_gbp", 0.0))
        threshold = round(direct_min * 0.95, 2)
        flagged = 0

        for item in kit_items:
            _s(item, "direct_uk_min_gbp", direct_min)
            price = float(_g(item, "price_gbp", 0.0))
            if price <= threshold:
                pct_below = round(((direct_min - price) / direct_min) * 100.0, 1)
                _s(item, "is_problematic", True)
                _s(
                    item,
                    "problematic_reason",
                    f"{pct_below:.1f}% below direct UK min (£{direct_min:.2f} at {_g(min_item, 'retailer')})",
                )
                flagged += 1
            else:
                _s(item, "is_problematic", False)
                _s(item, "problematic_reason", None)

        baselines[kit] = {
            "direct_uk_min_gbp": direct_min,
            "direct_uk_min_retailer": _g(min_item, "retailer"),
            "threshold_gbp": threshold,
            "flagged_count": flagged,
        }

    return baselines
