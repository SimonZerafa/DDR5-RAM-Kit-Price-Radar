# Shop MCP, UCP & Multi-Store UK Integration Notes

Saved on `2026-12-22` alongside Computer Orbit; **updated `2026-12-24` with Silicon Power UK implementation and `.well-known/ucp` verification findings.**

## Current Implementation (`scraper/sources.py`)

- **Shared Shop MCP Client (`_shop_mcp_search_catalog()`)**: Queries Shopify's anonymous `https://mcp.shop.com/` JSON-RPC `search_catalog` endpoint (`address_country: "GB"`, `currency: "GBP"`, `ships_to: {"country": "GB"}`, `available: True`).
- **Computer Orbit (`scrape_computerorbit()`)**: Paginates `computerorbit.com` with cursor pagination (`2` requests for `20` in-stock items), avoids direct storefront `HTTP 429` throttling, and strips marketing prose before parsing.
- **Silicon Power UK (`scrape_siliconpower_uk()`)**: Runs targeted Shop MCP queries (`"DDR5"`, `"DDR5 64GB"`, `"DDR5 White"`, `"Zenith Gaming White"`), avoids direct `siliconpoweruk.com` `HTTP 429` limits (`Retry-After: 60`), rewrites ambiguous multi-capacity parent titles (`32GB(2x16GB)-64GB(2x32GB)`) using `variant.options`, strips `<style>` CSS tags before matching capacity/colour-keyed `SP0...` MPNs, extracts full primary timings (`30-38-38-96` / `36-46-46-86`), maps official DIMM heights (`31.3` / `38.5` / `43.2 mm`), and seeds `data/mpn_specs_db.json`.
- Both sources are excluded from `scraper/timings.py`'s per-product HTML fetch loop (`_lookup_retailer_product_page`) so enrichment never triggers storefront `429` blocks.

## UCP Discovery Findings (`/.well-known/ucp` Tested `2026-12-22`)
- `siliconpoweruk.com/.well-known/ucp` and `computerorbit.com/.well-known/ucp` advertise UCP (`2026-08-25`) `dev.ucp.shopping.catalog.search` (`search_catalog`), `catalog.lookup`, and `get_product` tools on `/api/ucp/mcp`.
- Direct calls from `localhost` to store-level `/api/ucp/mcp` return **`HTTP 422 invalid_profile_url`** unless `meta.ucp-agent.profile` points to a publicly reachable HTTPS agent profile JSON verified server-to-server. Anonymous **`https://mcp.shop.com/`** remains the cleanest zero-auth option for local execution.

## Optional Expansion Ideas (Saved for Later)

1. **Discover Additional UK Shopify Hardware Stores**
   - Calling `search_catalog` on `https://mcp.shop.com/` with `query: "DDR5"` and `filters.ships_to: {"country": "GB"}` (without locking `filters.shops` to one domain) can surface other independent UK PC retailers on Shopify carrying DDR5 kits (`price.currency == "GBP"` filter recommended).
2. **Signed Shop Account (OAuth Device Flow) for Higher Limits**
   - Per `https://shop.com/references/http.md`, anonymous calls cap `pagination.limit` at `10`. Connecting a Shop account (`Bearer` token) raises page caps up to `50`.
3. **Direct Storefront UCP (`https://<store>/api/ucp/mcp` + `get_product`)**
   - Becomes viable for full single-request variant enumeration if the backend is later hosted on a public HTTPS domain serving a `ucp-agent.profile` manifest.
