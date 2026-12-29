# DDR5 RAM Kit Price Radar (UK — 4800–9600+ MT/s)

A live UK price-comparison and short-term sales web application with separate price lists for **Single Modules (`1×16GB`, `1×24GB`, `1×32GB`)** and **Dual-Channel Kits (`2×8GB`, `2×16GB`, `2×24GB`, `2×32GB`, `2×64GB`)** across all DDR5 speeds from JEDEC minimums (**4800 / 5200 MT/s**) up to extreme OC / CUDIMM kits (**6400–9600+ MT/s**), featuring multi-speed selection, CAS timing, true first-word latency (ns), cooler-clearance module heights, kit colour decoding, manufacturer spec links, and automatic **Potentially Problematic** flagging for listings priced 5% or more below the lowest purchasable direct UK supplier price.

![DDR5 RAM Kit Price Radar UI](docs/screenshot.png)

## Features
- **Live Concurrent UK Web Scraper (`scraper/sources.py`)**: Queries **12 UK retailers & Storefront/Shop-MCP APIs** simultaneously:
  - **Direct UK Storefronts & Storefront APIs**: Scan UK (including `/todayonly` daily flash deals; desktop-RAM filtered), Overclockers UK (all DDR5 categories, JEDEC & high-speed OC searches, and markdowns), Box.co.uk, AWD-IT, Novatech, Corsair UK Official Store (DDR5 category + single-page capacity facets, plus GBP pricing surfaced via MPN lookups), MemoryC UK, PC Parts UK, and **Back to the Office** (Shopify Storefront GraphQL API on `collection(handle: "ddr5-ram")` with Icepim attribute parsing and server/RDIMM/ECC filtering).
  - **Anonymous Shop MCP Storefronts** (`https://mcp.shop.com/`): Computer Orbit (with capacity query fan-out) and **Silicon Power UK** (multi-variant capacity/colour normalization, full timings, heights, and `SP0...` MPN matching without triggering storefront `HTTP 429` limits).
  - **Marketplaces**: Optional eBay UK Browse API (new, open box, refurbished, and used listings, strictly excluding *For parts or not working* / spares & repairs; requires `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` via `.env` or environment variables). Supports `Buy It Now`, `Best Offer (BIN)`, `Auction (BIN)` / `Auction` badges with dual `Bid` + `BIN` pricing, parallel `getItem` description/Item Specifics enrichment, an on-demand **Details** `<dialog>` modal (`/api/ebay-item`), a live **5,000/day** API quota pill (`data/ebay_quota.json`), configurable **eBay min** RAM cache retention, and strict RAM/`/dev/shm`-only storage (zero eBay listing data persisted to disk).
- **Strict Specification, Timing, Colour & MPN Parser (`scraper/models.py`)**:
  - Enforces `1×16GB`, `1×24GB`, `1×32GB`, `2×8GB`, `2×16GB`, `2×24GB`, `2×32GB`, or `2×64GB` DDR5 matching (excludes `1×8GB`, `1×48GB`, `1×64GB`, `4×8GB`, `4×16GB`, `4×32GB`, ECC RDIMMs, full PCs, spares/repairs, and laptop SODIMMs unless toggled).
  - Parses all DDR5 speed tiers (`4000`–`10000+` MT/s) via titles, `PC5-xxxxx` codes, and MPNs (`decode_kingston_mpn`, `decode_teamgroup_mpn`, `decode_corsair_mpn`, `decode_patriot_mpn`, `decode_klevv_mpn`, V-Color, G.Skill, ADATA, Crucial, Silicon Power), detects AMD `EXPO 1.2 / ULL` profiles, computes true latency ($\text{CL} \times 2000 / \text{MT}$), and flags capacity/CAS/speed/`-RF` refurbished/RGB mismatches.
  - **Kit Colour Badges & Filter**: MPN-first heatspreader colour decoding (including Corsair EXPO `Cool Grey` default and `ARI` edition handling, TeamGroup `CTCED`/`CTCWD`/`FLRD`, Patriot/Viper `PSP5...H1W`/`VXA`/`VIR5...KRG`/`VEU5`/`PVV5`, KLEVV `KD5...` series colour suffixes, ADATA `BK`/`WH`, Crucial `U5B`/`U5W`, Silicon Power, Kingston, V-Color, G.Skill) with MPN-vs-title conflict warnings, a per-kit `#colorFilter` dropdown, and colour-aware search.
- **DIMM Module Heights & Cooler Clearance (`scraper/dimensions.py`)**:
  - Resolves physical module heights (mm) and series labels across **7 manufacturer lines**: G.Skill FAQ, KLEVV `(W)` clearance specs, V-Color Manta, Kingston FURY PDFs, TeamGroup, Silicon Power XPOWER (`31.3 mm` Pulse, `38.5 mm` Zenith, `43.2 mm` Storm/Cyclone), and **Patriot / Viper** (`32 mm` Signature Line, `37 mm` Signature Line Premium, `43 mm` Viper Venom / Steel 5 Infinite, `44 mm` Viper Elite 5 / Ultra / Xtreme 5).
  - Supports **Option B `Max mm`** cooler-clearance filtering (hides kits known to exceed `Max mm` while retaining unmeasured kits with a `⚠ Height Unknown` badge).
- **Persistent MPN Database & Search Fallbacks (`scraper/mpn_db.py`, `static/app.js`)**:
  - Maintains `data/mpn_specs_db.json` with verified manufacturer links (Kingston & Patriot SKU/Product Sheet PDFs, Corsair UK, Silicon Power UK, & KLEVV product pages, G.Skill product search, TeamGroup series, V-Color DB) using a 90-day verified TTL and 14-day unresolved backoff.
  - Unverified MPN badges automatically link to a pre-filled Google Search (`"MPN" OR (<Brand> DDR5 ...)`) for the exact SKU and close spec-equivalent alternatives.
  - **Polite Per-Host Rate Limiting, Volatile `/dev/shm` Cache & Graceful Shutdown (`scraper/http_client.py`, `scraper/shm_cache.py`, `server.py`)**:
  - Enforces per-domain concurrency caps and request spacing (`_HOST_LIMIT_OVERRIDES` down to `(1, 2.5s)` for strict storefronts), `429`/`503` `Retry-After` backoff, a `45s` server scan cooldown countdown, per-UID (`0700`/`0600`) volatile `/dev/shm` caching across `server.py` restarts (for backoffs, eBay RAM caches, hydrated server cache, scan diffs, and per-source telemetry), serialized atomic JSON/Markdown writes, and `SIGTERM`/`SIGINT` request draining before exit.
- **Multi-Kit Filtering, Streaming SSE UI & Exports (`server.py`, `static/`)**:
  - **Multi-Select Kit Types & Value Sort**: Toggle multiple DDR5 kit configurations simultaneously (`1×16GB`–`2×64GB` or quick presets `All Kits`, `Single (1×)`, `Dual (2×)`, `16GB`, `32GB`, `64GB`), compare kits with per-row/card kit badges and combined Direct UK Baselines, sort by **`Best Value (£/GB)`**, and browse price-ordered **Short-Term Sales & Flash Markdowns** per active selection.
  - **3-Way Theme Switcher & Persistence**: Real-time SSE scan progress, live Local & Unix clocks (clicking opens `time.is` / `time.is/Unix_time` popups), **3-way sliding theme switcher** (`Dark` | `Dawn` *(Firefox Slate palette)* | `Light`, defined in `static/theme.css` and respecting OS preference + `localStorage`), fluid full-width responsive UI, saved local snapshots (`data/`), `Ambiguous Descriptions` vendor contact/email cards with **needed-info checklists, one-click likely resolutions, and auto-analysed resolution notes** (`data/ambiguous_resolutions.json`), multi-kit CSV (`/api/export.csv`), and grouped GFM Markdown (`/api/export.md` / client export).

## Setup & Running Locally
Requires **Python 3.11+** (and optionally `poppler-utils` / `pdftotext` for parsing Kingston PDF datasheets).

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 server.py --port 8765
```
Or manage it as a background service using the helper script:
```bash
./scripts/radar-server.sh start      # start in background on port 8765
./scripts/radar-server.sh status     # check PID and HTTP health
./scripts/radar-server.sh logs       # view recent server.log lines
./scripts/radar-server.sh stop       # stop background server
```
Optional eBay UK Browse API support (New & Used, excluding spares/repairs — loaded automatically from a gitignored `.env` file or environment variables):
```bash
EBAY_CLIENT_ID=your_id EBAY_CLIENT_SECRET=your_secret python3 server.py --port 8765
```
Then open `http://127.0.0.1:8765` in your browser.

## Running Tests
```bash
python3 -m unittest discover -s tests -v
node --check static/app.js
```

## Documentation
- **Changelog**: [CHANGELOG.md](CHANGELOG.md)
- **Bill of Materials & Python Compatibility**: [docs/BILL_OF_MATERIALS.md](docs/BILL_OF_MATERIALS.md)
- **Manufacturer Spec & MPN URL Lookup Notes**: [docs/manufacturer-spec-lookup-notes.md](docs/manufacturer-spec-lookup-notes.md)
- **Shop MCP & UCP Expansion Notes**: [docs/shop-mcp-expansion-notes.md](docs/shop-mcp-expansion-notes.md)
- **NVMe SSD Project Reuse & Shared-Module Plan**: [docs/NVME_PROJECT_REUSE_PLAN.md](docs/NVME_PROJECT_REUSE_PLAN.md)
- **Manual Amazon UK Search Links**: [docs/AMAZON_UK_SEARCH_LINKS.md](docs/AMAZON_UK_SEARCH_LINKS.md)

## Licence
Licensed under the **GNU Affero General Public License v3.0 (`AGPL-3.0`)** — see [LICENSE](LICENSE).
