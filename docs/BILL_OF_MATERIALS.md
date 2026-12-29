# Bill of Materials (BOM) & Compatibility Reference

**Project:** DDR5 RAM Kit Price Radar  
**Last Verified:** `2026-12-29` on Linux (`x86_64`)

---

## 1. Python Runtime Compatibility

| Scope | Compatible Version | Notes |
| :--- | :--- | :--- |
| **Verified Runtime (Current)** | **Python `3.14.10`** | Tested and running cleanly across all **50 unit tests** and live server/SSE endpoints. |
| **Installed Stack Floor** | **Python `>= 3.11.5`** | Required by the currently installed transitive dependency `soupsieve 4.1.4` (`Requires-Python: >=3.11.5`); `requests 2.34.2` / `urllib3 2.8.0` require `>=3.10`. |
| **Source Code & Stdlib Floor** | **Python `>= 3.9`** *(or `>= 3.7`)* | Code relies on `from __future__ import annotations` (3.7+), `http.server.ThreadingHTTPServer` (3.7+), `dataclasses` (3.7+), `concurrent.futures`, and `pathlib`. Running on Python 3.9/3.10 requires compatible earlier releases of `soupsieve`/`requests`/`urllib3`. |
| **Recommended Versions** | **Python `3.11` – `3.14`** | All language features and installed third-party packages align cleanly with zero polyfills. |

### Standard Library Modules Used
- **HTTP & Concurrency:** `http.server` (`BaseHTTPRequestHandler`, `ThreadingHTTPServer`), `concurrent.futures` (`ThreadPoolExecutor`, `as_completed`), `threading`, `queue`, `urllib.parse`
- **Data & Serialization:** `dataclasses`, `json`, `csv`, `io`, `re`, `math`, `base64`, `datetime`, `pathlib`, `mimetypes`
- **Process, CLI & Tests:** `argparse`, `os`, `sys`, `time`, `subprocess`, `tempfile`, `unittest`, `unittest.mock`

---

## 2. Third-Party Python Packages

| Package | Role | Observed Version | Requires-Python | License |
| :--- | :--- | :--- | :--- | :--- |
| `requests` | Rate-limited HTTP GET/POST client & OAuth token exchange (`scraper/http_client.py`, `scraper/sources.py`, `scraper/timings.py`) | `2.34.2` | `>=3.10` | Apache-2.0 |
| `beautifulsoup4` | HTML/DOM extraction across retailer catalog & product pages (`scraper/sources.py`, `scraper/timings.py`) | `4.15.0` | `>=3.7.0` | MIT |
| `lxml` | C-backed HTML parser engine (`BeautifulSoup(..., "lxml")`) | `6.2.1` | `>=3.8` | BSD-3-Clause |

### Key Transitive Runtime Dependencies
- `urllib3` (`2.8.0`, MIT, `>=3.10`) — connection pooling & retries under `requests`
- `soupsieve` (`4.1.4`, MIT, `>=3.11.5`) — CSS selector engine used by `beautifulsoup4` (`soup.select(...)`)
- `certifi` (`2026.11.20`, MPL-2.0, `>=3.7`) — CA certificate bundle for HTTPS verification
- `charset-normalizer`, `idna` — HTTP response decoding and IDN hostname handling

Install command for a fresh virtual environment:
```bash
pip install "requests>=2.31" "beautifulsoup4>=4.12" "lxml>=5.0"
```

---

## 3. External OS Utilities & Client Requirements

### System Binaries (Server Host)
| Utility | Observed Version / Path | Requirement | Purpose & Failure Behavior |
| :--- | :--- | :--- | :--- |
| **`pdftotext`** (`poppler-utils`) | `/usr/bin/pdftotext` (`26.12.0`) | **Optional** (Recommended) | Invoked via `subprocess.run(["pdftotext", "-", "-"])` in `scraper/timings.py` to parse DDR5 timing tuples from official Kingston PDF datasheets (`https://www.kingston.com/datasheets/{MPN}.pdf`). If absent, datasheet lookup returns `None` cleanly without failing scans. |

### Desktop Client / Browser Capabilities (`static/`)
- **Modern Web Browser** (verified against Firefox layout/scrolling behaviour and headless Chromium):
  - **JS APIs:** ES2020+ (`Set`, optional chaining, `Intl`/locale time formatting), `EventSource` (SSE progress streaming), `fetch`, `localStorage`, `Blob` / `URL.createObjectURL` (GFM Markdown client export), and `navigator.clipboard` (with `textarea` + `execCommand("copy")` fallback).
  - **CSS Features:** `overflow: clip`, `scrollbar-gutter: stable`, `overscroll-behavior-y`, `clamp()`, `:has()`, CSS Grid `minmax(min(...), 1fr)`, and `conic-gradient`.
- **Desktop Mail Client / OS `mailto:` Handler** *(optional)*: Used when clicking **`✉ Email Vendor`** or **`✉ Draft Email`** in **Ambiguous Descriptions**; **`Copy Report`** works in-browser without an email client.

---

## 4. External Services, APIs & Storefronts

| Integration | Type | Credentials Required | Notes |
| :--- | :--- | :--- | :--- |
| Scan UK, Overclockers UK, Box.co.uk, AWD-IT, Novatech, Corsair UK, MemoryC UK, PC Parts UK | Public HTTPS storefront HTML & JSON-LD/state (`SOURCE_REGISTRY`) | None | Accessed under `HostRateLimiter` (`max_per_host=2`, `0.4s` spacing, `_HOST_LIMIT_OVERRIDES`, `429`/`503` backoff) + `45s` scan cooldown. |
| **Back to the Office** (`backtotheoffice.co.uk/api/2025-01/graphql.json`) | Public Shopify Storefront GraphQL API | Storefront public token | Paginates `collection(handle: "ddr5-ram")` (`250`/page) with Icepim attribute parsing and server/RDIMM/ECC filtering, avoiding storefront `HTTP 429` limits. |
| **Computer Orbit & Silicon Power UK** via **Shop MCP** (`mcp.shop.com`) | Anonymous JSON-RPC catalogue API | None | Queries Shopify's Shop MCP catalogue (`search_catalog` scoped to `GB`/`GBP`) to avoid direct storefront `HTTP 429` limits while capturing prices, timings, MPNs, and dimensions. |
| **Manufacturer Spec, Height & MPN Feeds** (`kingston.com`, `corsair.com`, `gskill.com`, `klevv.com`, `v-color.com` / `v-color.net`, `teamgroupinc.com`, `patriotmemory.com`) | Public HTTPS PDFs, FAQ/spec HTML, JSON assets | None | Cached locally for `7` days (`dimensions_cache.json` / `timings_cache.json`) or `90` days verified / `14` days backoff (`mpn_specs_db.json`) with offline curated fallbacks. |
| **eBay UK Browse API** (`api.ebay.com`) | Official REST API + OAuth2 | `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET` | Optional env vars. When unset, eBay source reports `"needs_key"` gracefully without affecting the other 11 sources. |
| **CeX UK, PCPartPicker UK, CCL Online, PriceSpy UK, eBay Web Search, Google MPN Search, `time.is`** | Manual browser outbound links | None | Unverified MPN badges link to a Google Search (`"MPN" OR (<Brand> DDR5 ...)`) for close alternatives; Live/Unix clocks link to `time.is`; Cloudflare-gated stores remain footer links. |

---

## 5. Runtime Persistence Artifacts (`data/`)

| Path | Format | Owner Module | Purpose |
| :--- | :--- | :--- | :--- |
| `data/listings_snapshot.json` | JSON (`sodimm_0`, `sodimm_1`) | `server.py` | Stores the last scan results (`listings`, `ambiguous_listings`, `kit_baselines`, `sources`, `scanned_at`) across restarts; re-hydrated offline at startup. |
| `data/timings_cache.json` | JSON (`url`, `mpn`, `vcolor_db`, `teamgroup_db`, `klevv_db`, `xpg_db`) | `scraper/timings.py` | Persistent cache of enriched MPNs, CAS latencies, timing strings, negative URL markers, and 7-day V-Color/TeamGroup/KLEVV/XPG spec DBs. |
| `data/dimensions_cache.json` | JSON (per-brand catalogues) | `scraper/dimensions.py` | Persistent 7-day cache of official DDR5 module series heights (`mm`) from G.Skill, KLEVV, V-Color, and TeamGroup (paired with curated spec matrices for Kingston, Silicon Power, and Patriot/Viper). |
| `data/mpn_specs_db.json` | JSON (`version`, `entries`) | `scraper/mpn_db.py` | Persistent verified MPN-to-manufacturer URL database (`90`-day verified TTL, `14`-day unresolved backoff, plus Corsair UK search offer prices). |
| `data/ambiguous_resolutions.json` | JSON (`version`, `entries`) | `scraper/resolutions.py` | Stores user/vendor resolution notes, selected likely-resolution choices, parsed overrides (`kit_config`, `mpn`, `speed_mt`, `timings`), and open/resolved/excluded state overlaid non-destructively at runtime. |
| Browser `localStorage` (`uk_ddr5_radar_ui_state_v1`, `uk_ddr5_radar_theme_v1`) | JSON / string | `static/app.js` | Remembers selected kit tab, speed chips, dropdown filters (`CL`, `retailer`, `profile`, `colour`, `condition`), `maxPrice`, `maxHeight`, `limit`, toggles, view mode, and 3-way theme (`Dark` / `Dawn` [`slate`] / `Light` in `static/theme.css`). |

---

## 6. Development & Test Tooling *(Not Required in Production)*
- **Unit Test Runner:** Built-in Python `unittest` (`python3 -m unittest discover -s tests -v`, **45 tests**).
- **Shell Script Syntax & Process Wrapper:** `scripts/radar-server.sh` (`bash -n` checked; manages background daemon via `data/server-<port>.pid` and `server.log`).
- **Frontend Syntax Check:** Node.js syntax validator (`node --check static/app.js`).
- **UI Verification Tools Used During Development:** Headless Chromium (`/usr/bin/chromium`) + Node.js (`v22`) CDP inspection scripts (optional; not imported or invoked by the application).

---

## 7. Complete Registry of External Web Sources & References

### 7.1 Active Live Retailer & Price Feeds (`scraper/sources.py`)

| Source ID | Display Name | Endpoint / Root URL | Transport & Auth |
| :--- | :--- | :--- | :--- |
| `scan` | Scan UK (inc. Today Only) | `https://www.scan.co.uk` (`.../shop/computer-hardware/memory-ram/all-ddr5-desktop-memory`, `.../todayonly`, `.../search`) | Public HTTPS HTML |
| `overclockers` | Overclockers UK | `https://www.overclockers.co.uk` (`.../pc-components/ram-computer-memory/ddr5-ram`, `.../search`) | Public HTTPS HTML |
| `box` | Box.co.uk | `https://www.box.co.uk` (`.../ddr5-ram`) | Public HTTPS HTML |
| `awdit` | AWD-IT | `https://www.awd-it.co.uk` (`.../catalogsearch/result/`) | Public HTTPS HTML |
| `novatech` | Novatech | `https://www.novatech.co.uk` (`.../products/components/memory-pc/ddr5memory/`) | Public HTTPS HTML |
| `corsair_uk` | Corsair UK Store | `https://www.corsair.com/uk/en` (`.../c/memory/ddr5-ram`, `.../c/memory?filter=...`) | Public HTTPS HTML / JSON state |
| `memoryc` | MemoryC UK | `https://www.memoryc.com` (`.../products/search/`) | Public HTTPS HTML |
| `computerorbit` | Computer Orbit | `https://computerorbit.com/collections/ddr5-desktop-ram` (queried via `https://mcp.shop.com/`) | Shop MCP anonymous JSON-RPC (`GB`/`GBP`) |
| `siliconpower_uk` | Silicon Power UK | `https://siliconpoweruk.com/collections/ddr5-gaming` (queried via `https://mcp.shop.com/`) | Shop MCP anonymous JSON-RPC (`GB`/`GBP`) |
| `pcpartsuk` | PC Parts UK | `https://pcpartsuk.co.uk/pc-components/memory/pc-ram/ddr5-pc-ram` (`?p=1..N`) | Public HTTPS HTML (Magento 2 Hyvä) |
| `backtotheoffice` | Back to the Office | `https://www.backtotheoffice.co.uk/collections/ddr5-ram` (`.../api/2025-01/graphql.json`) | Public Shopify Storefront GraphQL API |
| `ebay_uk` | eBay UK (New & Used) | `https://www.ebay.co.uk` via `https://api.ebay.com/buy/browse/v1/item_summary/search` & `/buy/browse/v1/item/{item_id}` (`.../identity/v1/oauth2/token`, scope `https://api.ebay.com/oauth/api_scope`) | Official OAuth2 REST API (`EBAY_CLIENT_ID` / `EBAY_CLIENT_SECRET` via `.env` or env; cached in RAM/`/dev/shm` only; quota in `data/ebay_quota.json`) |

### 7.2 Manufacturer Spec, Dimension, Timing & MPN Feeds

| Manufacturer / Scope | URL(s) | Consumer Module(s) | Data Extracted |
| :--- | :--- | :--- | :--- |
| **G.Skill** | `https://www.gskill.com/faq`, `https://www.gskill.com/search?keywords={MPN}` | `scraper/dimensions.py`, `scraper/mpn_db.py` | Official series module heights (`mm`) from FAQ + per-MPN product links (`data/dimensions_cache.json`). |
| **KLEVV** | `https://www.klevv.com/ken/support/spec` (`?product=...`), `https://www.klevv.com/ken/products_details/memory/Klevv_{FITV,BoltV,UrbaneVRGB,CrasVRGB}` | `scraper/dimensions.py`, `scraper/timings.py`, `scraper/mpn_db.py`, `scraper/models.py` | `L x W(height) x H` DDR5 module dimensions (`mm`), official `KD5...` SKU ordering tables (timings/colours/`158` SKUs cached in `klevv_db`), and direct series product links (`data/dimensions_cache.json`, `data/mpn_specs_db.json`). |
| **V-Color** | `https://v-color.com/pages/product-database`, `https://v-color.com/cdn/shop/t/139/assets/vcolor-specifications-data.js`, `https://www.v-color.net/collections/ddr5-memory` (`.../products/...`) | `scraper/timings.py`, `scraper/dimensions.py`, `scraper/mpn_db.py` | SKU speed/timing/voltage/colour database (`timings_cache.json` `vcolor_db`), Manta series heights (`mm`), and product database link. |
| **Kingston** | `https://www.kingston.com/datasheets/{MPN}.pdf` | `scraper/timings.py`, `scraper/dimensions.py`, `scraper/mpn_db.py` | Official datasheet PDF links (`data/mpn_specs_db.json`) and `pdftotext` full timing / XMP / EXPO parsing. |
| **TeamGroup** | `https://www.teamgroupinc.com/en/product-brand/memory/T-FORCE/`, `https://www.teamgroupinc.com/en/product-detail/memory/...`, `https://www.teamgroupinc.com/en/search/?keyword={MPN}`, `https://www.teamgroupinc.com/community/en/questions-and-answers-detail/memory-module-decoder/` | `scraper/dimensions.py`, `scraper/timings.py`, `scraper/mpn_db.py` | Verified product-detail URLs (`data/mpn_specs_db.json`), official `mm` heights (`data/dimensions_cache.json`), timing tuples (`timings_cache.json` `teamgroup_db`), and MPN decoder reference. |
| **Corsair** | `https://www.corsair.com/uk/en/search?q={MPN}`, `https://www.corsair.com/uk/en/p/memory/...` | `scraper/mpn_db.py`, `scraper/sources.py` | Direct Corsair UK product URLs (`data/mpn_specs_db.json`), timings, and UK store offer pricing. |
| **Silicon Power** | `https://siliconpoweruk.com/products/...` | `scraper/mpn_db.py`, `scraper/sources.py` | Variant product URLs seeded into `data/mpn_specs_db.json` alongside Shop MCP specs/timings/heights. |
| **Patriot / Viper** | `https://www.patriotmemory.com/category/memory`, `https://www.patriotmemory.com/en/products/...`, `https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/Product_Sheet_*.pdf` & `*_sku_sheet_*.pdf` | `scraper/models.py`, `scraper/dimensions.py`, `scraper/mpn_db.py` | MPN decoding (`PVV/PVVR/VV/VVR/PVE/PVER/VEB/VEU/VEUR/VI/VIR/PVX/PVXR/VX/VXR/VX5R/VXA/PSP/PSD`), `V26 Q3a` heights (`32 / 37 / 43 / 44 mm`), heatspreader colours, series Product Sheet fallback, and live per-SKU datasheet PDF lookup (`data/mpn_specs_db.json`). |
| **ADATA / XPG** | `https://webapi3.adata.com/storage/downloadfile/adata_d4d5_part_number.pdf`, `https://www.xpg.com/uk/category/list/computer-memory/desktop-pc`, `https://www.xpg.com/uk/xpg/...?tab=spec`, `https://assets.adata.com/storage/downloadfile/datasheet_xpg_*.pdf`, `https://webapi3.adata.com/storage/downloadfile/XPG-DRAM-MOTHERBOARD-COMPATIBILITY-LIST.pdf`, `https://webapi.adata.com/xpg-compatibility-search` | `scraper/models.py`, `scraper/dimensions.py`, `scraper/mpn_db.py`, `scraper/timings.py` | Standardized 7-segment ADATA/XPG DDR5 MPN decoding (`AX`/`AD`, UDIMM/VLP/SODIMM, MT/s, CL & Premier JEDEC CL backfill, module cap × kit packaging `DT/DC/ST/S/C/QT/B`, series RGB/heights `31.25–45.5 mm`, colours `BK/WH/RD/GN/SL/SG`), 9 verified XPG UK series pages & official PDF datasheets (`data/mpn_specs_db.json`, `xpg_db` timings in `data/timings_cache.json`). |
| **Biwin (inc. Origin Code)** | `https://www.biwintech.com/product-category/memory/`, `https://www.biwintech.com/product/{black-opal-dw100-ddr5-rgb-memory,hx100-ddr5-ram,ru200-ddr5}/` | `scraper/models.py`, `scraper/dimensions.py`, `scraper/mpn_db.py` | Brand normalization (`Origin Code` / `MEM-BWN` / `OCL...` → `Biwin`), series heights (`50.2 mm` DW100 RGB, `47.0 mm` HX100, `31.25 mm` RU200, `47.3 mm` Origin Code Vortex), and official product/category URL links. |

### 7.3 UI Utility Links, Manual Price Checks & Vendor Contacts

| Category | URL(s) | Where Used |
| :--- | :--- | :--- |
| **Header Clocks** | `https://time.is/`, `https://time.is/Unix_time` | `static/index.html`, `static/app.js` (clickable Local & Unix clock links opening sized popups). |
| **MPN Fallback Search** | `https://www.google.com/search?q=...` | `static/app.js` (`🔍` search link on MPN badges without a cached `mfg_url`). |
| **Footer Price-Check Links** | `https://uk.pcpartpicker.com/products/memory/...`, `https://uk.webuy.com/search?stext=ddr5+...`, `https://www.cclonline.com/pc-components/memory/desktop-memory/ddr5-desktop-memory/`, `https://pricespy.co.uk/search?search=ddr5`, `https://www.ebay.co.uk/sch/i.html?_nkw=ddr5+...` | `static/index.html`, `static/app.js` (dynamically updates PCPartPicker filters to active kit/speed range). |
| **Vendor Support / Contact Pages** | `https://www.scan.co.uk/help/contact`, `https://help.overclockers.co.uk/hc/en-gb/requests/new`, `https://www.box.co.uk/contact-us`, `https://www.awd-it.co.uk/contact`, `https://www.novatech.co.uk/contact.html`, `https://www.amazon.co.uk/gp/help/customer/contact-us`, `https://help.corsair.com/`, `https://www.memoryc.com/help/contact.html`, `https://www.ebay.co.uk/help/home`, `https://www.hotukdeals.com/`, `https://computerorbit.com`, `https://siliconpoweruk.com`, `https://pcpartsuk.co.uk`, `https://www.backtotheoffice.co.uk/pages/contact` | `scraper/models.py` (`VENDOR_CONTACTS` used in **Ambiguous Descriptions** vendor report cards). |

### 7.4 Reference Documentation & Design Assets *(Offline / Reference Only)*

| Resource | URL | Status & Notes |
| :--- | :--- | :--- |
| **Shop MCP Protocol & Discovery Docs** | `https://mcp.shop.com/`, `https://shop.com/SKILL.md`, `https://shop.com/references/http.md`, `https://computerorbit.com/agents.md` | Used to design the anonymous Shop MCP catalog integration for Shopify stores (`Computer Orbit`, `Silicon Power UK`). |
| **Kingston Memory Part Number Decoder** | `https://www.kingston.com/unitedkingdom/en/memory/memory-part-number-decoder` | Human reference used to implement & audit Kingston `KF5...` decoding in `scraper/models.py`. |
| **Corsair DDR5 Decoder Guide** | `https://www.corsair.com/uk/en/explorer/diy-builder/memory/how-to-decode-your-corsair-memory/` | Human reference used to implement Corsair `CM...` DDR5 capacity/speed/CL/RGB/`-RF` decoding in `scraper/models.py`. |
| **TeamGroup Compatibility Query** | `https://www.teamgroupinc.com/en/support/compatibility/by-product/result/` | Companion vendor QVL tool noted alongside TeamGroup decoder/product rules. |
| **Firefox *Dark Blue Slate* Theme** | `https://addons.mozilla.org/en-GB/firefox/addon/dark-blue-slate/` | Visual palette inspiration (`#2a3442`, `#3C506F`, `#516785`, `#e4e4dc`) for the **Dawn** (`[data-theme="slate"]`) theme in `static/theme.css`. |
| **Patriot DDR5 Compatibility List (`© 2022` PDF)** | `https://cdn.prod.website-files.com/63b6412d4ef17b35c8b5f9d5/64f58ea049547455ec367535_Patriot_QVL_list_DDR5.pdf` | Reviewed (`72` pages, `21` legacy 2022 Patriot PNs across Signature / Viper Venom `4800`–`6200 MT/s`). **Not integrated:** contains zero module heights (`mm`) or colours and omits modern SKUs (`CL30`, `Elite 5 Ultra`, `2x24GB`). |
