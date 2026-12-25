"""UK DDR5 RAM Kit Price Radar package.

Modules:
    - :mod:`scraper.models`: Kit/speed/timing/colour/MPN parsing, validation, and baseline anomaly detection.
    - :mod:`scraper.http_client`: Per-host concurrency & spacing rate limiter with ``429``/``503`` backoff.
    - :mod:`scraper.sources`: Concurrent scrapers across 12 UK retailers, deal feeds, and Shop MCP stores.
    - :mod:`scraper.timings`: Persistent ``data/timings_cache.json`` enrichment (retailer pages, Kingston PDFs, V-Color/TeamGroup DBs).
    - :mod:`scraper.dimensions`: Manufacturer DIMM height catalogs (mm), cooler clearance warnings, and snapshot backfill.
    - :mod:`scraper.mpn_db`: Persistent ``data/mpn_specs_db.json`` manufacturer URL & Corsair UK offer store.
"""
