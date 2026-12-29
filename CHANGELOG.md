# Changelog

All notable changes to **DDR5 RAM Kit Price Radar** are documented in this file alongside detailed Git commit messages.

## [2026-12-29] — eBay UK Production Integration, Details Modal & Volatile `/dev/shm` Cache
### Added
- **eBay UK Buying Format Badges & Dual Auction/BIN Pricing**:
  - Parsed `buyingOptions` (`FIXED_PRICE`, `BEST_OFFER`, `AUCTION`) and `currentBidPrice` in `scraper/sources.py` and `scraper/models.py` (`buying_format`, `bin_price_gbp`, `ebay_item_id`).
  - Surfaced `Buy It Now`, `Best Offer (BIN)`, `Auction (BIN)`, and `Auction` badges plus dual **`Bid £...` / `BIN £...`** pricing in `static/app.js` and `static/styles.css`.
- **Parallel eBay Search, `getItem` Enrichment & On-Demand `Details` Modal**:
  - Parallelized eBay UK Browse API search and `getItem` calls (`ThreadPoolExecutor(max_workers=3)`), extracting MPNs, hidden SODIMM/ECC indicators, kit layouts, full timings, Brand, XMP/EXPO profiles, RGB, and heatsink colour from `description` and `localizedAspects`.
  - Added `GET /api/ebay-item?item_id=...` in `server.py` and an on-demand **Details** button + native `<dialog>` modal (`#ebayDetailDialog`) in `static/index.html`, `static/app.js`, and `static/styles.css` (zero extra API calls when viewing cached items).
- **Daily 5,000-Call Quota Tracker & Configurable RAM Retention**:
  - Added atomic UTC daily call counter in `data/ebay_quota.json`, exposed on `/api/health`, `/api/listings`, and `/api/scan-stream`, and rendered as `#ebayQuotaPill` in the top bar.
  - Added the **eBay min** filter-bar control (`#ebayCacheMinInput`, default `15` min) persisted in `localStorage` and passed via `ebay_cache_min`.
- **Volatile `/dev/shm` (`tmpfs`) Persistence Across Restarts**:
  - Added `scraper/shm_cache.py` (`0700` per-UID directory `/dev/shm/ddr5-ram-price-radar-<uid>`, `0600` atomic writes, symlink/UID checks) to preserve `HostRateLimiter` `429`/`503` backoffs, eBay RAM caches, hydrated `server.py` `_cache`, scan-to-scan diff stats (`scan_diff`), and per-source timing/error telemetry (`source_telemetry`) across restarts without persisting eBay data to disk.
  - Updated `scripts/radar-server.sh` (`status` and `restart`) to report preserved `/dev/shm` cache files, and added `_load_dotenv()` in `server.py` for gitignored `.env` credentials.
- **Footer Link Updates**:
  - Added **eBay UK (Recent Sold)** (`LH_Complete=1&LH_Sold=1&_sop=13`) and updated **CCL Online** to `/pc-components/memory/desktop-memory/ddr5-desktop-memory/` in `static/index.html` and `docs/BILL_OF_MATERIALS.md`.

### Changed & Fixed
- **Strict Non-Persistence of eBay Listing Data**: Added `_strip_ephemeral_sources_for_disk()` in `server.py` so `ebay_uk` items remain in RAM / `/dev/shm` only and are never written to `data/listings_snapshot.json`.
- **Expanded Unit Tests**: Added tests for `_save_disk_snapshot` eBay exclusion, `buyingOptions`/dual-price mapping, UTC daily quota rollover, `getItem` RAM caching/enrichment, and `/dev/shm` persistence (**50 tests passing**).

## [2026-12-28] — Accessibility, Modern Web Guidance & Documentation
- **Accessibility & Modern Web Updates**:
  - Added `<meta name="color-scheme">` synchronized with `data-theme` (`dark`/`slate`/`light`) in `static/index.html` and `static/app.js`.
  - Added keyboard skip link (`Skip to price list`), visually-hidden `#searchInput` label, `<caption id="listingsCaption">` and `scope="col"` table headers, complete ARIA `tablist`/`tabpanel` keyboard navigation (`ArrowLeft`/`ArrowRight`), global `:focus-visible` outlines, `24px` (`36px` coarse-pointer) minimum target sizes, and `@media (prefers-reduced-motion: reduce)` in `static/styles.css`.
  - Replaced `.slice().sort()` with ES2023 `.toSorted()` and `.innerHTML = ""` with `.replaceChildren()` in `static/app.js`.
- Added `CHANGELOG.md` and synced `README.md` + `docs/BILL_OF_MATERIALS.md` with multi-kit selection, `£/GB` sorting, price-ordered Sales Spotlight, graceful `SIGTERM` shutdown, and the current `45`-test suite.

## [2026-12-26]
### Added
- **Multi-select DDR5 kit types & capacity presets** (`86eeb6e`):
  - Toggle multiple kit tabs (`1×16GB`–`2×64GB`) or apply one-click presets (`All Kits`, `Single (1×)`, `Dual (2×)`, `16GB`, `32GB`, `64GB`).
  - Added per-row/card kit badges, combined Direct UK Baseline summaries, `Sort: Best Value (£/GB)`, and comma-separated `kit=` support in `/api/listings`, `/api/export.csv`, and `/api/export.md`.
- **Background server management script** (`2021322`):
  - Added `scripts/radar-server.sh` (`start`, `stop`, `restart`, `status`, `logs` with optional `[port]` and `.venv` auto-detection).

### Fixed
- **Sales Spotlight price ordering** (`e43ea4a`):
  - Sorted **Short-Term Sales & Flash Markdowns** strictly by lowest GBP price per kit selection.
- **Graceful server shutdown & write safety** (`827e034`):
  - Added `SIGTERM`/`SIGINT` request draining (`server.shutdown()` + `server_close()` + stdio flush), `_snapshot_file_lock` around `data/listings_snapshot.json` writes, atomic `.tmp` + `Path.replace()` report writes in `scraper/resolutions.py`, and a `30s` graceful wait in `scripts/radar-server.sh`.

## [2026-12-25]
### Added
- **Back to the Office UK** (`aeb2533`): Integrated Shopify Storefront GraphQL API (`collection(handle: "ddr5-ram")`) with Icepim attribute parsing and server/RDIMM/ECC filtering.
- **GitHub repository, CI & AGPLv3 licensing** (`8e65d9f`, `9b00099`, `b095a3b`, `acf538d`):
  - Added `requirements.txt`, GitHub Actions CI (`.github/workflows/ci.yml` with SHA-256 checkout support across Python `3.11` & `3.13`), `README.md` UI screenshot (`docs/screenshot.png`), and switched `LICENSE` to GNU Affero General Public License v3.0 (`AGPL-3.0`).
