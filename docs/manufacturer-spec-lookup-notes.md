# Manufacturer Spec & MPN URL Lookup Notes

Original feasibility probe saved on `2026-12-18`; **updated `2026-12-24` with implemented production pipeline.**

---

## Implementation Status (`2026-12-24`)
The MPN reference database and clickable badge workflow are **now implemented** across [`scraper/mpn_db.py`](../scraper/mpn_db.py), [`scraper/timings.py`](../scraper/timings.py), [`scraper/dimensions.py`](../scraper/dimensions.py), and [`static/app.js`](../static/app.js):

- **Persistent MPN Database (`data/mpn_specs_db.json`)**:
  - **90-day verified TTL** for resolved product/datasheet links and **14-day backoff** for unresolved/blocked SKUs, capped at `max_live_lookups=12` per full scan.
  - **Direct UK storefront seeding (0 extra requests)**: `corsair_uk` (`/uk/en/p/memory/...`) and `siliconpower_uk` (`/products/...`) seed verified product URLs automatically.
  - **Brand resolvers wired**:
    - **Kingston (`KF5...`)**: Official PDF datasheets (`https://www.kingston.com/datasheets/{MPN}.pdf`) for timings, height, and clickable datasheet links.
    - **Corsair (`CM...`)**: Live UK search (`https://www.corsair.com/uk/en/search?q={MPN}`) resolves `/uk/en/p/memory/...` URLs **and** parses isolated search-card GBP prices/stock into direct `Corsair UK` offers without extra requests; Corsair Explorer naming rules decoded via `decode_corsair_mpn()`.
    - **G.Skill (`F5-...`)**: Resolves live `/product/<cat>/<subcat>/<id>/<MPN>` product pages + FAQ DIMM heights.
    - **TeamGroup**: Official product-detail search, series fallback pages, `CxxY` sub-timing decoder, and heights.
    - **ADATA / XPG**: Official 7-segment `AX5...` / `AD5...` MPN decoder (brand/line, U/VU/S form factor, MT/s, CL & Premier JEDEC CL backfill, `DT/DC/ST/S` module tray counts, series RGB & heights `31.25–45.5 mm`, heatspreader colour codes).
    - **V-Color & KLEVV**: Offline deterministic links to `v-color.com/pages/product-database` and `klevv.com/ken/support/spec`.
- **Unverified MPN Fallback in UI**:
  - When `item.mfg_url` is absent, MPN badges render as dashed Google Search links (`🔍`) querying `"<MPN>" OR (<Brand> DDR5 <kit> <speed> CL<cas>)` in a new tab to locate datasheets and close spec-equivalent alternatives.

---

## Historical Baseline Probe Notes (`2026-12-18`)
- **`scraper/timings.py`**:
  - Already handles MPN deduplication, polite concurrency (`ThreadPoolExecutor`), `pdftotext` PDF extraction, persistent caching (`data/timings_cache.json`), and cross-listing MPN propagation (`_propagate_by_mpn`).
  - Already implements direct Kingston official PDF datasheet lookup via `_lookup_kingston_datasheet()` at `https://www.kingston.com/datasheets/{MPN}.pdf` (`KF5...`).
- **Observed Snapshot Coverage** (`data/listings_snapshot.json`, `529` listings total, **`479` (`90.5%`) with MPN**):
  - **Corsair**: `164 / 178` have MPN
  - **Kingston**: `70 / 76` have MPN
  - **G.Skill**: `70 / 70` have MPN
  - **KLEVV**: `39 / 40` have MPN
  - **V-Color**: `26 / 34` have MPN
  - **Other**: `26 / 32` have MPN
  - **ADATA**: `25 / 26` have MPN
  - **TeamGroup**: `24 / 27` have MPN
  - **Crucial**: `16 / 20` have MPN
  - **Patriot**: `8 / 9` have MPN
  - **Lexar**: `7 / 12` have MPN
  - **Silicon Power**: `2 / 3` have MPN
  - **PNY**: `2 / 2` have MPN

## Live Endpoint Probes & Complexity Tiers
1. **Low Complexity (1-hop / Direct)**:
   - **Kingston**: `https://www.kingston.com/datasheets/KF560C30BBEK2-32.pdf` → **`HTTP 200 application/pdf`** (`1,348,581` bytes). Already integrated.
   - **Corsair**: `https://www.corsair.com/uk/en/search?q=CMK32GX5M2B6000Z30` → **`HTTP 200 text/html`** (`374,353` bytes, server-rendered HTML). Clean 2-step lookup (search by MPN → open `/uk/en/p/memory/...` product spec JSON/DOM) covers **164** additional kits (~34% of all MPN-backed listings).
2. **Medium Complexity (Custom per-brand search + HTML/PDF parsing)**:
   - **G.Skill**: Guessing `https://www.gskill.com/specification/{MPN}-specification` returns **`HTTP 404`**; requires querying G.Skill's search endpoint to resolve internal numeric product IDs first (note: G.Skill MPNs already encode `CL-tRCD-tRP` cleanly).
   - **TeamGroup, ADATA/XPG, KLEVV, V-Color, Patriot, Lexar, Silicon Power, PNY**: Use series landing pages, per-brand search endpoints, or multi-SKU PDF brochures requiring dedicated adapters per vendor.
3. **High Complexity / Bot-Gated**:
   - **Crucial**: `https://www.crucial.com/memory/ddr5/cp2k16g60c36u5b` returned **`HTTP 200 text/html`** with a **`269`-byte** stub rather than product specifications (requires browser/WAF session or Micron component lookup).
   - **No MPN (`50 / 529`, `9.5%`)**: Listings lacking MPN in title/card require retailer page fetch first (`_lookup_retailer_product_page()`).

## Recommended Next Step When Revisiting
1. Extend `data/timings_cache.json` entries (and `RamListing` / UI badges) to persist an optional `spec_url` alongside `timings`, `cas_latency`, and `source` so users can click straight through to verified datasheets/spec pages.
2. Add **Corsair** MPN spec-page lookup alongside **Kingston** PDF lookup — together covering **~49% (`234 / 479`)** of MPN-bearing listings with minimal maintenance.
3. Add per-brand adapters incrementally (e.g. G.Skill, ADATA/XPG, TeamGroup) behind the existing polite host rate limiter (`scraper/http_client.py`).
