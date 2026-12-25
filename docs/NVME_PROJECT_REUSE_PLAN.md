# UK NVMe SSD Price Radar — Project Reuse & Shared-Module Plan

Saved on `2026-12-24` as a blueprint to execute **after** all remaining updates and testing on `uk-ddr5-price-finder` are completed and committed.

---

## 1. Code Reuse Breakdown (~55%–65% Reusable Infrastructure)

Based on the `uk-ddr5-price-finder` codebase (`13,917` lines across `server.py`, `scraper/*.py`, and `static/`):

| Layer / Files | Line Count | Reuse | Notes |
| :--- | :---: | :---: | :--- |
| `scraper/http_client.py` | `205` | **~100%** | Polite per-host throttling, retries, `429` / `Retry-After` backoff work unchanged. |
| `static/theme.css`, `static/styles.css` | `2,225` | **~90%** | 3-theme CSS variables (`Dark` / `Dawn` [`slate`] / `Light`), KPI cards, pills, Sales Spotlight, Compare cards, collapsible Ambiguous panel. |
| `server.py` | `860` | **~85%** | Snapshot persistence, cooldown, SSE progress streaming, CSV/GFM export, `/api/ambiguous/resolve`. Update default port (`8765` → **`8766`**) and capacity/PCIe query parameters. |
| `scraper/resolutions.py`, `scraper/mpn_db.py` | `1,656` | **~65%–75%** | `90`-day verified / `14`-day backoff MPN DB and editable ambiguous-note workflow stay intact; swap DDR5 kit/speed rules for NVMe rules. |
| `scraper/sources.py` | `1,924` | **~65%–75%** | `9` of `11` UK feeds (`Scan UK`, `Overclockers UK`, `Box.co.uk`, `AWD-IT`, `Novatech`, `MemoryC UK`, `Computer Orbit` Shop MCP, `PC Parts UK`, `eBay UK`) reuse identical HTML/Magento/Shop-MCP parsers, VAT normalization, and stock/sale pipelines by switching category URLs to M.2 NVMe SSDs. |
| `static/app.js`, `static/index.html` | `2,208` | **~65%–75%** | Filter/sort pipeline, stock toggles (`In Stock` / `Pre-Order` / `Out of Stock`), `Compare by Kit / MPN`, `Sales Spotlight`, GFM export, `localStorage` persistence (rename keys to `uk_nvme_radar_*`). |
| `scraper/models.py` | `2,165` | **~25%–35%** | Reuse `parse_gbp_price()`, `VENDOR_CONTACTS`, spares rejection, and `flag_problematic_listings()` (`5%` below direct UK min); replace DDR5 decoders/timings/latency with SSD schema. |
| `scraper/timings.py`, `scraper/dimensions.py` | `2,664` | **~20%–30%** | Reuse `pdftotext` PDF extractor & 7-day `data/*_cache.json` pattern; replace CL timings & DIMM mm height with NVMe specs (`Read/Write MB/s`, `TBW`, `DRAM`/`HMB`, heatsink clearance). |

---

## 2. Step-by-Step Build Plan for `../uk-nvme-price-finder`

### Phase 1 — Clean Sibling Skeleton
- Initialise `../uk-nvme-price-finder` (`git init`) with an empty `data/` folder (do not copy DDR5 JSON caches or snapshots).
- Set default port to **`8766`** in `server.py` (keeps `uk-ddr5-price-finder` running concurrently on `8765`) and rename `localStorage` keys to `uk_nvme_radar_ui_state_v1` / `uk_nvme_radar_theme_v1`.

### Phase 2 — Replace Domain Model (`SsdListing` in `scraper/models.py`)
- **Capacity tabs**: `500GB`, `1TB`, `2TB`, `4TB`, `8TB`.
- **Value metric**: `price_per_tb` (`£ / TB`, replacing `latency_ns`).
- **Interface**: `PCIe 3.0`, `PCIe 4.0`, `PCIe 5.0` (strictly reject `SATA`, `SAS`, `2.5"`, external USB SSDs).
- **Form factor**: `M.2 2280` (default) vs `M.2 2230` (handhelds, controlled via `Include M.2 2230` toggle) vs `M.2 2242`.
- **Thermal / Endurance**: `has_heatsink` (`Bare` vs `With Heatsink` / PS5-compatible fit), `seq_read_mb_s`, `seq_write_mb_s`, `dram_cache` (`DRAM` vs `HMB`), `nand_type` (`TLC` / `QLC`), `tbw`.
- **NVMe MPN patterns**: Samsung (`MZ-V9P...`), WD Black (`WDS...`), Crucial (`CT...SSD8`), Kingston (`SKC3000`/`SNV3S`), Lexar (`LNM790...`), Corsair (`CSSD-F...MP700`).

### Phase 3 — Repurpose UK Storefronts (`scraper/sources.py`)
- Point `Scan`, `Overclockers UK`, `Box.co.uk`, `AWD-IT`, `Novatech`, `MemoryC UK`, `Computer Orbit` (Shop MCP), `PC Parts UK`, and `eBay UK` at their M.2 NVMe SSD categories.
- Replace RAM-only brand feeds (`corsair_uk`, `siliconpower_uk`) with direct Corsair / Silicon Power / Crucial / WD NVMe pages where accessible.

### Phase 4 — NVMe Specs DB & Ambiguous Issues (`specs.py`, `mpn_db.py`, `resolutions.py`)
- Extract `MB/s` read/write speeds, `TBW`, `DRAM cache`, and heatsink dimensions from manufacturer datasheets (`pdftotext` + 7-day persistent JSON cache).
- Flag NVMe-specific listing ambiguities (e.g., `PCIe Gen5` title paired with a `Gen4` MPN, `SATA M.2` mislisted under NVMe, `1TB` vs `2TB` conflicts, `2230` vs `2280` omissions).

### Phase 5 — UI Adaptation & Tests (`static/app.js`, `static/index.html`, `tests/`)
- Capacity tabs (`500GB`–`8TB`), PCIe Gen pills, `Heatsink` / `DRAM Cache` / `Include M.2 2230` toggles, **`£ / TB` + Seq Read MB/s** display, plus offline `unittest` fixture suite before live scanning.

---

## 3. Keeping Both Projects Independent While Porting Shared Improvements

### Recommended Workflow: Clean Shared Files + Git Remote Cherry-Pick + `SHARED_MODULES.md`
1. **Commit a clean base checkpoint** in `uk-ddr5-price-finder` once current DDR5 work & testing finish (`git log` currently at `45c8f6e`).
2. **Isolate domain-neutral infrastructure into dedicated shared files** (no DDR5/NVMe specifics inside):
   - `scraper/http_client.py`
   - `static/theme.css` (and shared CSS tokens/sections in `static/styles.css`)
   - A shared `scraper/common.py` for atomic JSON I/O, `parse_gbp_price()`, GFM Markdown helpers, `flag_problematic_listings()`, and shared Shop MCP / Magento / HTML card helpers
3. **Commit shared infrastructure changes separately** from product-specific changes in both repos.
4. **Add each repo as a Git remote of the other** (`git remote add ddr5-upstream ../uk-ddr5-price-finder`) and maintain a `SHARED_MODULES.md` table tracking last-synced commit SHAs per shared file, porting useful fixes bidirectionally via `git cherry-pick <commit-sha>` (or `diff -u`).

*(Alternative if expanding to 3+ trackers such as GPUs/CPUs: extract shared modules into a third `uk-radar-core` repo synced via `git subtree add` / `git subtree pull` into a `core/` subfolder so each tracker remains self-contained while pinning its own core revision.)*
