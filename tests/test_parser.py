"""Unit tests for DDR5 parser heuristics, UK source filters, rate limiting, cooldowns, and exports."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scraper.models import (
    build_listing,
    compute_latency_ns,
    decode_corsair_mpn,
    detect_kit_config,
    extract_full_timings_from_text,
    extract_mpn,
    extract_speed_mt,
    extract_timings,
    flag_problematic_listings,
    inspect_listing,
    is_ddr5_2x16_kit,
)
from scraper.sources import MissingCredentialsError, scrape_ebay_uk


class ParserTests(unittest.TestCase):
    """Regression suite covering speed/kit parsing, anomaly detection, caching, and server APIs."""

    def test_parses_jedec_through_extreme_pc5_speeds(self):
        """Verify JEDEC 4800+ through CUDIMM 9600+ speeds and PC5 bandwidth codes parse cleanly."""
        self.assertEqual(
            extract_speed_mt("32GB (2x16GB) CORSAIR DDR5 Vengeance Black, PC5-56000 (7000), CAS 34"),
            7000,
        )
        self.assertEqual(extract_speed_mt("Crucial 32GB (2x16GB) DDR5 4800MHz PC5-38400 CL40"), 4800)
        self.assertEqual(extract_speed_mt("Kingston 32GB (2x16GB) DDR5 5200MT/s CL40"), 5200)
        self.assertEqual(extract_speed_mt("G.Skill Trident Z5 48GB (2x24GB) DDR5-8000 CL38"), 8000)
        self.assertEqual(extract_speed_mt("Kingston Fury Renegade CUDIMM 48GB (2x24GB) PC5-67200 8400MT/s"), 8400)
        self.assertEqual(extract_speed_mt("Corsair Dominator 32GB (2x16GB) PC5-76800 9600MT/s CL44"), 9600)
        self.assertIsNone(extract_speed_mt("Corsair Vengeance 32GB (2x16GB) DDR4 3200MHz CL16"))

        cudimm = build_listing(
            title="Corsair Dominator Titanium CMP48GX5M2X8000C38 48GB (2x24GB) DDR5 8000MHz CL38",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=429.99,
            url="https://www.scan.co.uk/example-8000",
        )
        self.assertIsNotNone(cudimm)
        self.assertEqual(cudimm.speed_mt, 8000)
        self.assertEqual(cudimm.kit_config, "2x24GB")
        self.assertEqual(cudimm.mpn, "CMP48GX5M2X8000C38")
        self.assertEqual(cudimm.cas_latency, 38)

        jedec_min = build_listing(
            title="Crucial CT2K16G48C40U5 32GB (2x16GB) DDR5 4800MHz CL40",
            retailer="Box.co.uk",
            source_id="box",
            price_gbp=189.99,
            url="https://www.box.co.uk/example-4800",
        )
        self.assertIsNotNone(jedec_min)
        self.assertEqual(jedec_min.speed_mt, 4800)
        self.assertEqual(jedec_min.cas_latency, 40)

    def test_accepts_pc5_48000_and_44800(self):
        """Ensure PC5-48000 (6000) and PC5-44800 (5600) codes normalize to MT/s."""
        self.assertEqual(extract_speed_mt("Corsair 32GB (2x16GB) PC5-48000 DDR5"), 6000)
        self.assertEqual(extract_speed_mt("TeamGroup 32GB (2x16GB) PC5-44800C40 5600MHz"), 5600)

    def test_rejects_wrong_capacities_and_laptop_ram(self):
        """Exclude single sticks, other kit counts, SODIMMs (default), and prebuilt PCs."""
        self.assertFalse(is_ddr5_2x16_kit("Crucial Pro 32GB (1x32GB) DDR5 5600MHz"))
        self.assertFalse(is_ddr5_2x16_kit("Corsair 64GB (2x32GB) DDR5 6000MHz"))
        self.assertFalse(is_ddr5_2x16_kit("Corsair Vengeance SODIMM 32GB (2x16GB) DDR5 5600MHz"))
        self.assertFalse(is_ddr5_2x16_kit("Gaming PC Ryzen 7 32GB (2x16GB) DDR5 6000MHz RTX 5080"))

    def test_rejects_spares_repairs_and_not_working(self):
        """Allow legitimate Used kits while rejecting faulty, not-working, or spares-only items."""
        self.assertFalse(is_ddr5_2x16_kit("Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz For Spares or Repairs"))
        self.assertFalse(is_ddr5_2x16_kit("G.Skill Trident Z5 32GB (2x16GB) DDR5 6000MHz Not Working / Faulty"))
        self.assertFalse(is_ddr5_2x16_kit("Kingston Fury 32GB (2x16GB) DDR5 5600MHz For Parts Only"))
        item = build_listing(
            title="Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz CL30",
            retailer="eBay UK",
            source_id="ebay_uk",
            price_gbp=290.00,
            url="https://www.ebay.co.uk/itm/123",
            condition="Used",
        )
        self.assertIsNotNone(item)
        self.assertEqual(item.condition, "Used")

    def test_accepts_valid_2x16_kits(self):
        """Accept spaced, unspaced, asterisk, unitless, and GByte/GBytes/Gigabytes kit descriptions."""
        self.assertTrue(is_ddr5_2x16_kit("KLEVV FIT V EXPO 32GB (2x16GB) 6000MHz C30 DDR5"))
        self.assertTrue(is_ddr5_2x16_kit("Kingston FURY Beast 32GB (2 x 16GB) DDR5 5600MT/s Non-ECC"))
        self.assertTrue(is_ddr5_2x16_kit("Corsair Vengeance DDR5 32 GBytes (2x 16 Gbytes) 6000MT/s"))
        self.assertTrue(is_ddr5_2x16_kit("Corsair Vengeance DDR5 ( 2 x 16 GBytes ) 6000MT/s"))
        self.assertTrue(is_ddr5_2x16_kit("Crucial DDR5 ( 2 x 16 ) 5600MT/s"))
        self.assertTrue(is_ddr5_2x16_kit("TeamGroup DDR5 2*16GB 6000MT/s"))
        self.assertTrue(is_ddr5_2x16_kit("Crucial Pro DDR5 16 GBytes x 2 5600MT/s"))
        self.assertEqual(detect_kit_config("Kingston DDR5 32 Gigabytes (1 x 32 GBytes) 5600MT/s"), ("1x32GB", 32))

    def test_mpn_and_timings_extraction(self):
        """Extract manufacturer MPN, CAS latency, full timing tuple, and ns true latency."""
        mpn = extract_mpn("Team Group Delta FF3D532G6000HC38ADC01 32GB (2x16GB)")
        self.assertEqual(mpn, "FF3D532G6000HC38ADC01")
        cas, timings = extract_timings("Team Group Delta 32GB (2x16GB) DDR5 6000MHz", mpn)
        self.assertEqual(cas, 38)
        self.assertEqual(timings, "CL38")

        cas2, timings2 = extract_timings("V-Color Manta 32GB (2x16GB) 6000MHz CL30-38-38-76")
        self.assertEqual(cas2, 30)
        self.assertEqual(timings2, "30-38-38-76")
        self.assertEqual(compute_latency_ns(6000, 30), 10.0)

    def test_box_spd_title_with_6000_mpn(self):
        """Prefer MPN rated speed (6000) when Box title advertises base SPD clock (4800 MHz)."""
        item = build_listing(
            title="Corsair Vengeance CMK32GX5M2E6000Z36 32GB (2 x 16GB) 4800 MHz DDR5 Desktop RAM",
            retailer="Box.co.uk",
            source_id="box",
            price_gbp=549.99,
            url="https://www.box.co.uk/example",
        )
        self.assertIsNotNone(item)
        self.assertEqual(item.speed_mt, 6000)
        self.assertEqual(item.cas_latency, 36)

    def test_sale_percentage_calculation(self):
        """Compute GBP discount, percentage off, and short-term sale badge from original price."""
        item = build_listing(
            title="KLEVV FIT V 32GB (2x16GB) 6000MHz C30 DDR5 Dual Channel Kit",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=398.99,
            original_price_gbp=479.99,
            url="https://www.overclockers.co.uk/example",
        )
        self.assertIsNotNone(item)
        self.assertTrue(item.is_short_term_sale)
        self.assertAlmostEqual(item.discount_gbp, 81.00, places=2)
        self.assertAlmostEqual(item.discount_pct, 16.9, places=1)

    def test_ebay_requires_credentials_and_filters_conditions(self):
        """Require API credentials for eBay UK, add postage, and filter out conditionId 7000/spares."""
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(MissingCredentialsError):
                scrape_ebay_uk()

        token_resp = MagicMock()
        token_resp.json.return_value = {"access_token": "tok123"}
        search_resp = MagicMock()
        search_resp.json.return_value = {
            "itemSummaries": [
                {
                    "title": "Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz CL30",
                    "conditionId": "3000",
                    "condition": "Used",
                    "price": {"value": "250.00", "currency": "GBP"},
                    "shippingOptions": [{"shippingCost": {"value": "4.50", "currency": "GBP"}}],
                    "itemWebUrl": "https://www.ebay.co.uk/itm/111",
                },
                {
                    "title": "Kingston Fury 32GB (2x16GB) DDR5 6000MHz CL36",
                    "conditionId": "7000",
                    "condition": "For parts or not working",
                    "price": {"value": "80.00", "currency": "GBP"},
                    "itemWebUrl": "https://www.ebay.co.uk/itm/222",
                },
                {
                    "title": "G.Skill 32GB (2x16GB) DDR5 5600MHz FOR SPARES OR REPAIRS",
                    "conditionId": "3000",
                    "condition": "Used",
                    "price": {"value": "70.00", "currency": "GBP"},
                    "itemWebUrl": "https://www.ebay.co.uk/itm/333",
                },
            ]
        }

        with patch.dict(os.environ, {"EBAY_CLIENT_ID": "id", "EBAY_CLIENT_SECRET": "sec"}):
            with patch("scraper.sources.requests.post", return_value=token_resp), patch(
                "scraper.http_client.requests.get", return_value=search_resp
            ):
                items = scrape_ebay_uk()

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].retailer, "eBay UK")
        self.assertEqual(items[0].condition, "Used")
        self.assertAlmostEqual(items[0].price_gbp, 254.50, places=2)

    def test_supports_6200_6400_and_2x24_2x64_kits(self):
        """Verify 6200/6400 speeds and 2x24GB/2x64GB dual-DIMM kits while rejecting 4x32GB/1x48GB."""
        self.assertEqual(extract_speed_mt("G.Skill Trident Z5 32GB (2x16GB) DDR5-6400 CL32"), 6400)
        self.assertEqual(extract_speed_mt("Corsair Dominator 32GB (2x16GB) PC5-49600 (6200) CL36"), 6200)
        self.assertEqual(
            extract_speed_mt(
                "Corsair Vengeance 48GB (2x24GB) DDR5 5600MHz",
                "CMK48GX5M2B5600C40",
            ),
            5600,
        )

        self.assertEqual(detect_kit_config("Crucial Pro 48GB (2x24GB) DDR5 6000MHz"), ("2x24GB", 48))
        self.assertEqual(detect_kit_config("V-Color Manta 128GB (2x64GB) DDR5 6000MHz"), ("2x64GB", 128))
        # Reject 4x32GB 128GB kits (not 2x64GB) and 1x48GB
        self.assertIsNone(detect_kit_config("Corsair 128GB (4x32GB) DDR5 5600MHz"))
        self.assertIsNone(detect_kit_config("Crucial 48GB (1x48GB) DDR5 5600MHz"))

        kit_128 = build_listing(
            title="Corsair Vengeance 128GB (2x64GB) DDR5 6400MHz CL40",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=2649.98,
            url="https://www.scan.co.uk/example",
        )
        self.assertIsNotNone(kit_128)
        self.assertEqual(kit_128.kit_config, "2x64GB")
        self.assertEqual(kit_128.capacity_gb, 128)
        self.assertEqual(kit_128.speed_mt, 6400)

    def test_2x8gb_and_rejects_4x8gb_kits(self):
        """Accept 2x8GB kits while rejecting 1x8GB, 4x8GB, quad-channel, and 4x16GB."""
        self.assertEqual(detect_kit_config("Kingston Fury Beast 16GB (2x8GB) DDR5 5200MHz CL40"), ("2x8GB", 16))
        self.assertEqual(detect_kit_config("Viper Venom DDR5 16GB (2x8) 5600MHz CL40 PVV516G560C40K"), ("2x8GB", 16))
        self.assertEqual(detect_kit_config("Corsair Vengeance 16GB CMK16GX5M2B5200C40 DDR5"), ("2x8GB", 16))
        self.assertEqual(detect_kit_config("Crucial CT2K8G48C40U5 DDR5 4800MHz CL40"), ("2x8GB", 16))
        # Single modules (1x16GB, 1x24GB, 1x32GB)
        self.assertEqual(detect_kit_config("16GB (1x16GB) CORSAIR DDR5 Vengeance RGB, White, PC5-48000 (6000)"), ("1x16GB", 16))
        self.assertEqual(detect_kit_config("Corsair Vengeance 16GB CMK16GX5M1B5600C40 DDR5 5600MHz"), ("1x16GB", 16))
        self.assertEqual(detect_kit_config("Crucial Pro 24GB DDR5 5600MT/s CP24G56C46U5"), ("1x24GB", 24))
        self.assertEqual(detect_kit_config("ADATA Premier AD5U560032G-S 32GB (1 x 32GB) 5600MHz DDR5 Desktop"), ("1x32GB", 32))
        self.assertEqual(detect_kit_config("Kingston FURY Beast 32GB Single Module DDR5 5600MHz KF556C40BB-32"), ("1x32GB", 32))
        # MemoryC "memory module 32 GB 2 x 16 GB" wording must stay strictly 2x16GB (not 1x32GB)
        self.assertEqual(detect_kit_config("Team Group T-CREATE EXPERT CTCED532G7200HC34ADC01 memory module 32 GB 2 x 16 GB DDR5"), ("2x16GB", 32))
        # Reject single 1x8GB, server RDIMMs, and all quad-channel kits (including 4x8GB and 4x16GB)
        self.assertIsNone(detect_kit_config("Crucial 8GB (1x8GB) DDR5 4800MHz"))
        self.assertIsNone(detect_kit_config("Micron 32GB (1x32GB) DDR5 5600MHz ECC RDIMM"))
        # Reject complete Scan 3XS systems even when both RAM + GPU GB appear in title
        pc_listing, pc_amb = inspect_listing(
            title="3XS GW-A1-R24, AMD Ryzen 9 9900X, 64GB DDR5, 24GB NVIDIA RTX PRO 4000, 2TB SSD, Win 11",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=5500.49,
            url="https://www.scan.co.uk/products/3xs-gw-a1-r24",
        )
        self.assertIsNone(pc_listing)
        self.assertIsNone(pc_amb)
        self.assertIsNone(detect_kit_config("Kingston Fury Beast 32GB (4x8) DDR5 5600MHz CL36"))
        self.assertIsNone(detect_kit_config("Kingston Fury Beast 32GB (4x8GB) DDR5 5600MHz CL36"))
        self.assertIsNone(detect_kit_config("G.Skill Trident Z5 F5-6000J3636F8GX4-TZ5K 32GB (4x8GB) DDR5 6000MHz"))
        self.assertIsNone(detect_kit_config("Corsair Dominator 32GB CMT32GX5M4B5600C36 DDR5 Quad Channel"))
        self.assertIsNone(detect_kit_config("Corsair 64GB (4x16GB) DDR5 6000MHz Quad Channel"))

        kit_2x8 = build_listing(
            title="Kingston Fury Beast KF556C36BBEK2-16 16GB (2x8GB) DDR5 5600MHz",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=64.99,
            url="https://www.scan.co.uk/example-2x8",
        )
        self.assertIsNotNone(kit_2x8)
        self.assertEqual(kit_2x8.kit_config, "2x8GB")
        self.assertEqual(kit_2x8.capacity_gb, 16)
        self.assertEqual(kit_2x8.mpn, "KF556C36BBEK2-16")

        self.assertIsNone(
            build_listing(
                title="G.Skill Trident Z5 F5-6000J3636F8GX4-TZ5K 32GB (4x8GB) DDR5 6000MHz",
                retailer="Overclockers UK",
                source_id="overclockers",
                price_gbp=149.99,
                url="https://www.overclockers.co.uk/example-4x8",
            )
        )

    def test_2x32gb_and_problematic_5_pct_threshold(self):
        """Flag listings >=5% below cheapest purchasable direct UK supplier price per kit."""
        self.assertEqual(detect_kit_config("Corsair Vengeance 64GB (2x32GB) DDR5 6000MHz CL30"), ("2x32GB", 64))
        self.assertIsNone(detect_kit_config("Corsair Vengeance 64GB (4x16GB) DDR5 6000MHz"))
        self.assertIsNone(detect_kit_config("Kingston 64GB (1x64GB) DDR5 5600MHz"))

        direct_in_stock = build_listing(
            title="Corsair Vengeance 64GB (2x32GB) DDR5 6000MHz CL30",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=400.00,
            url="https://www.overclockers.co.uk/a",
            stock_status="in_stock",
        )
        direct_oos_stale = build_listing(
            title="Corsair Vengeance 64GB (2x32GB) DDR5 6000MHz CL30",
            retailer="MemoryC UK",
            source_id="memoryc",
            price_gbp=150.00,
            url="https://www.memoryc.com/oos",
            stock_status="out_of_stock",
        )
        exactly_5pct_below = build_listing(
            title="Some 64GB (2x32GB) DDR5 6000MHz Kit",
            retailer="AliExpress (via HotUKDeals)",
            source_id="hotukdeals",
            price_gbp=380.00,
            url="https://www.hotukdeals.com/b",
        )
        just_above_threshold = build_listing(
            title="Some 64GB (2x32GB) DDR5 6000MHz Kit",
            retailer="Amazon UK",
            source_id="amazon_uk",
            price_gbp=380.01,
            url="https://www.amazon.co.uk/dp/c",
        )
        items = [direct_in_stock, direct_oos_stale, exactly_5pct_below, just_above_threshold]
        baselines = flag_problematic_listings(items)
        self.assertIn("2x32GB", baselines)
        self.assertEqual(baselines["2x32GB"]["direct_uk_min_gbp"], 400.00)
        self.assertEqual(baselines["2x32GB"]["threshold_gbp"], 380.00)
        self.assertEqual(baselines["2x32GB"]["flagged_count"], 2)
        self.assertFalse(direct_in_stock.is_problematic)
        self.assertTrue(direct_oos_stale.is_problematic)
        self.assertTrue(exactly_5pct_below.is_problematic)
        self.assertFalse(just_above_threshold.is_problematic)

    def test_server_query_max_price_and_limit(self):
        """Verify backend filtering by kit, multi-speed CSV, max GBP price, and row limit."""
        from server import _apply_query_filters

        sample = [
            {"kit_config": "2x16GB", "speed_mt": 4800, "price_gbp": 280.0},
            {"kit_config": "2x16GB", "speed_mt": 6000, "price_gbp": 380.0},
            {"kit_config": "2x16GB", "speed_mt": 6400, "price_gbp": 400.0},
            {"kit_config": "2x16GB", "speed_mt": 8000, "price_gbp": 450.0},
            {"kit_config": "2x32GB", "speed_mt": 6000, "price_gbp": 390.0},
        ]
        out, kit, max_p, lim = _apply_query_filters(
            sample, {"kit": ["2x16GB"], "speeds": ["4800,6400"], "max_price": ["420"], "limit": ["2"]}
        )
        self.assertEqual(kit, "2x16GB")
        self.assertEqual(max_p, 420.0)
        self.assertEqual(lim, 2)
        self.assertEqual(len(out), 2)
        self.assertEqual([x["speed_mt"] for x in out], [4800, 6400])

        stock_rows = [
            {"kit_config": "2x16GB", "speed_mt": 6000, "price_gbp": 300.0, "stock_status": "in_stock"},
            {"kit_config": "2x16GB", "speed_mt": 6000, "price_gbp": 310.0, "stock_status": "preorder"},
            {"kit_config": "2x16GB", "speed_mt": 6000, "price_gbp": 320.0, "stock_status": "out_of_stock"},
        ]
        in_only, *_ = _apply_query_filters(stock_rows, {"stock": ["in_stock"]})
        self.assertEqual([x["stock_status"] for x in in_only], ["in_stock"])
        pre_only, *_ = _apply_query_filters(stock_rows, {"stock": ["preorder"]})
        self.assertEqual([x["stock_status"] for x in pre_only], ["preorder"])
        in_and_pre, *_ = _apply_query_filters(stock_rows, {"stock": ["in_stock,preorder"]})
        self.assertEqual([x["stock_status"] for x in in_and_pre], ["in_stock", "preorder"])

        multi_out, multi_kit, *_ = _apply_query_filters(sample, {"kit": ["2x16GB,2x32GB"], "speeds": ["6000"]})
        self.assertEqual(multi_kit, "2x16GB,2x32GB")
        self.assertEqual([x["kit_config"] for x in multi_out], ["2x16GB", "2x32GB"])

        from server import render_gfm_markdown
        md = render_gfm_markdown(
            [
                {"title": "Kit A", "url": "https://example.com/a", "kit_config": "2x16GB", "speed_mt": 6000, "price_gbp": 380.0, "retailer": "Scan UK", "stock_text": "In Stock"},
                {"title": "Kit B", "url": "https://example.com/b", "kit_config": "2x32GB", "speed_mt": 6000, "price_gbp": 390.0, "retailer": "Box.co.uk", "stock_text": "In Stock"},
            ],
            kit="2x16GB,2x32GB",
        )
        self.assertIn("2×16GB + 2×32GB", md)
        self.assertIn("## 2×16GB (32GB) (1)", md)
        self.assertIn("## 2×32GB (64GB) (1)", md)
        oos_only, *_ = _apply_query_filters(stock_rows, {"stock": ["out_of_stock"]})
        self.assertEqual([x["stock_status"] for x in oos_only], ["out_of_stock"])
        none_rows, *_ = _apply_query_filters(stock_rows, {"stock": ["none"]})
        self.assertEqual(none_rows, [])

    def test_full_timings_validation_and_gskill_tcreate_mpn(self):
        """Reject dates/CSS noise and test G.Skill/T-CREATE MPN + listing timing upgrades."""
        # Rejects dates (26-12-17) and CSS tuples (32-32-32)
        self.assertIsNone(extract_full_timings_from_text("Published 26-12-17 icon 32-32-32"))
        # Rejects JEDEC 40-40-40-77 when expected_cas is 30, accepts 30-36-36-76
        self.assertEqual(
            extract_full_timings_from_text("JEDEC 40-40-40-77 XMP 30-36-36-76", expected_cas=30),
            "30-36-36-76",
        )

        mpn_g = extract_mpn("G.Skill Trident Z5 Neo F5-6000J3038F16GX2-TZ5NR 32GB (2x16GB)")
        self.assertEqual(mpn_g, "F5-6000J3038F16GX2-TZ5NR")
        cas_g, tim_g = extract_timings("G.Skill Trident Z5 Neo 32GB (2x16GB) 6000MHz", mpn_g)
        self.assertEqual(cas_g, 30)
        self.assertEqual(tim_g, "30-38-38")

        mpn_tc = extract_mpn("Team Group T-CREATE EXPERT CTCED532G6400HC32ADC01 32GB (2x16GB)")
        self.assertEqual(mpn_tc, "CTCED532G6400HC32ADC01")

        # Full timing in extra_text upgrades CAS-only title
        upgraded = build_listing(
            title="V-Color Manta XSky 128GB (2x64GB) DDR5 C32 6000MHz Dual Channel Kit",
            extra_text="TMXSO6460832KKK, 6000MHz RAM Speed, CAS 32-45-45-96 Timings, 1.4v",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=2489.99,
            url="https://www.overclockers.co.uk/example",
        )
        self.assertIsNotNone(upgraded)
        self.assertEqual(upgraded.timings, "32-45-45-96")
        self.assertEqual(upgraded.timings_source, "Listing")
        self.assertEqual(upgraded.mpn, "TMXSO6460832KKK")

    def test_disk_snapshot_save_and_reload(self):
        """Verify atomic JSON snapshot save/reload across simulated server restarts."""
        import tempfile
        import time
        import server

        with tempfile.TemporaryDirectory() as tmpdir:
            snap_file = Path(tmpdir) / "listings_snapshot.json"
            with patch.object(server, "SNAPSHOT_PATH", snap_file):
                with server._cache_lock:
                    server._cache.clear()
                sample_payload = {
                    "scanned_at": "2026-12-17T13:00:00Z",
                    "duration_ms": 1200,
                    "total_listings": 1,
                    "listings": [{"title": "Sample Kit", "price_gbp": 399.99}],
                    "sources": [],
                }
                server._save_disk_snapshot(False, 1700000000.0, sample_payload)
                self.assertTrue(snap_file.exists())

                with server._cache_lock:
                    server._cache.clear()
                server._load_disk_snapshots()
                loaded = server.get_saved_snapshot(allow_sodimm=False)
                self.assertIsNotNone(loaded)
                self.assertTrue(loaded["cached"])
                self.assertEqual(loaded["total_listings"], 1)
                self.assertEqual(loaded["listings"][0]["price_gbp"], 399.99)

    def test_host_rate_limiter_spacing_and_429_backoff(self):
        """Verify minimum inter-request spacing and HTTP 429 Retry-After backoff behavior."""
        import time as _time
        from scraper.http_client import HostRateLimiter, polite_get

        limiter = HostRateLimiter(max_per_host=2, min_interval_s=0.06)
        t0 = _time.monotonic()
        h1, s1 = limiter.acquire_slot("https://example-uk-shop.co.uk/a")
        s1.release()
        h2, s2 = limiter.acquire_slot("https://example-uk-shop.co.uk/b")
        s2.release()
        elapsed_same = _time.monotonic() - t0
        self.assertEqual(h1, h2)
        self.assertGreaterEqual(elapsed_same, 0.05)

        resp_429 = MagicMock(status_code=429, headers={"Retry-After": "0.5"})
        resp_200 = MagicMock(status_code=200, headers={})
        with patch("scraper.http_client.requests.get", side_effect=[resp_429, resp_200]) as m_get, patch(
            "scraper.http_client.time.sleep"
        ) as m_sleep:
            res = polite_get("https://shop.example.co.uk/ram", limiter=HostRateLimiter(2, 0.0), max_retries=2)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(m_get.call_count, 2)
        self.assertTrue(m_sleep.called)

    def test_server_live_rescan_cooldown(self):
        """Verify cooldown blocks fresh scans until SCAN_COOLDOWN_SECONDS elapses and clears cleanly."""
        import time as _time
        import server

        with server._cache_lock:
            server._cache[False] = (
                _time.time(),
                {
                    "scanned_at": "2026-12-17T16:45:00Z",
                    "duration_ms": 2000,
                    "total_listings": 2,
                    "listings": [{"price_gbp": 400.0}, {"price_gbp": 420.0}],
                    "sources": [],
                },
            )
        with patch("server.run_all_scrapers") as m_run:
            res = server.get_cached_or_scan(force_refresh=True, allow_sodimm=False)
            saved_active = server.get_saved_snapshot(allow_sodimm=False)
        m_run.assert_not_called()
        self.assertTrue(res["cached"])
        self.assertTrue(res["cooldown_active"])
        self.assertGreaterEqual(res["cooldown_remaining_s"], 1)
        self.assertEqual(res["cooldown_seconds"], server.SCAN_COOLDOWN_SECONDS)
        self.assertTrue(saved_active["cooldown_active"])
        self.assertGreaterEqual(saved_active["cooldown_remaining_s"], 1)

        # Simulate expired cooldown
        with server._cache_lock:
            ts, payload = server._cache[False]
            server._cache[False] = (ts - server.SCAN_COOLDOWN_SECONDS - 5, payload)
        self.assertIsNone(server.get_cooldown_snapshot(allow_sodimm=False))
        saved_expired = server.get_saved_snapshot(allow_sodimm=False)
        self.assertFalse(saved_expired["cooldown_active"])
        self.assertEqual(saved_expired["cooldown_remaining_s"], 0)

    def test_gfm_markdown_export(self):
        """Verify single-kit and all-kits GFM table formatting, escaping, and problematic flags."""
        import server

        rows = [
            {
                "kit_config": "2x8GB",
                "title": "Corsair Vengeance | 16GB (2x8GB) [Demo]",
                "url": "https://example.co.uk/ram (demo)",
                "mpn": "CMK16GX5M2B5200C40",
                "speed_mt": 5200,
                "cas_latency": 40,
                "timings": "40-40-40-77",
                "latency_ns": 15.38,
                "retailer": "Scan UK",
                "condition": "New",
                "stock_text": "In Stock",
                "price_gbp": 199.99,
                "original_price_gbp": 229.99,
                "sale_badge": "Save 13%",
                "voucher_code": None,
                "is_problematic": False,
            },
            {
                "kit_config": "2x16GB",
                "title": "Klevv Fit V 32GB (2x16GB) DDR5 6000MHz",
                "url": "https://example.co.uk/klevv",
                "mpn": None,
                "speed_mt": 6000,
                "cas_latency": 30,
                "timings": "30-38-38-76",
                "latency_ns": 10.0,
                "retailer": "eBay UK",
                "condition": "Used",
                "stock_text": "In Stock",
                "price_gbp": 310.00,
                "original_price_gbp": None,
                "sale_badge": None,
                "voucher_code": "SAVE5",
                "is_problematic": True,
                "problematic_reason": "10.0% below direct UK min",
            },
        ]
        md_single = server.render_gfm_markdown(rows[1:], kit="2x16GB", speeds={6000})
        self.assertIn("# UK DDR5 Price Radar — 2×16GB (32GB)", md_single)
        self.assertIn("| # | Kit | MPN | Speed | Timings | Latency | Retailer | Stock | Offer / Notes | Price (£) |", md_single)
        self.assertIn("| ---: | :--- | :--- | :--- | :--- | ---: | :--- | :--- | :--- | ---: |", md_single)
        self.assertIn("eBay UK (Used)", md_single)
        self.assertIn("**£310.00**", md_single)
        self.assertIn("⚠️ Problematic", md_single)

        md_all = server.render_gfm_markdown(rows, kit="all")
        self.assertIn("## 2×8GB (16GB) (1)", md_all)
        self.assertIn("## 2×16GB (32GB) (1)", md_all)
        self.assertIn("Corsair Vengeance \\| 16GB (2x8GB) \\[Demo\\]", md_all)
        self.assertIn("**£199.99** ~~£229.99~~", md_all)

    def test_expo_1_2_ull_profile_detection(self):
        """Verify confirmed EXPO ULL kits resolve to EXPO 1.2 / ULL separately from standard EXPO."""
        ull_vcolor = build_listing(
            title="V-Color Manta XOT1 OLED EXPO ULL RGB 32GB (2x16GB) DDR5 C30 6000MHz Dual Channel Kit - Black",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=449.99,
            url="https://www.overclockers.co.uk/vcolor-xot1",
        )
        self.assertIsNotNone(ull_vcolor)
        self.assertEqual(ull_vcolor.profile, "EXPO 1.2 / ULL")

        ull_gskill = build_listing(
            title="G.Skill TZ5 Neo X RGB EXPO ULL 32GB (2x16GB) DDR5 C28 6000MHz F5-6000A2836G16GX2-TZ5NXRW",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=1099.99,
            url="https://www.overclockers.co.uk/gskill-neox",
        )
        self.assertIsNotNone(ull_gskill)
        self.assertEqual(ull_gskill.profile, "EXPO 1.2 / ULL")

        standard_expo = build_listing(
            title="KLEVV FIT V EXPO 32GB (2x16GB) 6000MHz C30 DDR5 Dual Channel Kit",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=398.99,
            url="https://www.overclockers.co.uk/klevv",
        )
        self.assertIsNotNone(standard_expo)
        self.assertEqual(standard_expo.profile, "AMD EXPO")

    def test_ambiguous_description_detection_and_vendor_contacts(self):
        """Verify conflicting capacities, GHz typos, and missing layouts route to vendor contacts."""
        # 1. Conflicting capacity between title (2x32GB) and description (2x16GB)
        listing, amb = inspect_listing(
            title="V-Color Manta XOT1 RGB EXPO ULL 64GB (2x32GB) DDR5 C30 6000MHz Dual Channel Kit - White",
            extra_text="OTMXT1AL3260830WWK-ULL DDR5 RAM kit with 32GB (2x 16 GB), 6000MHz clock speed",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=1169.99,
            url="https://www.overclockers.co.uk/mem-vcr-09629.html",
        )
        self.assertIsNone(listing)
        self.assertIsNotNone(amb)
        self.assertEqual(amb.category, "Ambiguous Description")
        self.assertEqual(amb.issue_type, "Conflicting Capacity")
        self.assertEqual(amb.mpn, "OTMXT1AL3260830WWK-ULL")
        self.assertIsNone(amb.vendor_email)
        self.assertIn("help.overclockers.co.uk", amb.vendor_contact_url or "")

        # 2. Unit typo (5600GHz) on a kit with direct support email
        listing2, amb2 = inspect_listing(
            title="Kingston Fury Beast RGB 32GB (2x16GB) DDR5 5600GHz CL36 Kit",
            retailer="MemoryC UK",
            source_id="memoryc",
            price_gbp=299.00,
            url="https://www.memoryc.com/example-typo",
        )
        self.assertIsNone(listing2)
        self.assertIsNotNone(amb2)
        self.assertEqual(amb2.issue_type, "Missing / Typo Speed")
        self.assertIn("5600GHz", amb2.issue_summary)
        self.assertEqual(amb2.vendor_email, "support@memoryc.com")

        # 3. Kit missing module layout (e.g. 2x16GB) with Box direct email
        listing3, amb3 = inspect_listing(
            title="Corsair Vengeance 32GB DDR5 6000MHz Dual Channel Kit",
            retailer="Box.co.uk",
            source_id="box",
            price_gbp=349.99,
            url="https://www.box.co.uk/example-no-layout",
        )
        self.assertIsNone(listing3)
        self.assertIsNotNone(amb3)
        self.assertEqual(amb3.issue_type, "Missing Module Layout")
        self.assertEqual(amb3.vendor_email, "customerservice@box.co.uk")

        # 4. Single-stick and unsupported 2x48GB / 128GB Kit-of-4 must NOT trigger ambiguous flag
        for title in (
            "16GB AData XPG Lancer DDR5 6000MHz CL30 Desktop Memory Module Black",
            "96GB G.Skill DDR5 Ripjaws S5 6000MHz CL30 Dual Channel Kit 2x 48GB Black",
            "Kingston Technology FURY Beast 128GB 5600MT/s DDR5 CL40 DIMM (Kit of 4)",
        ):
            l_non, a_non = inspect_listing(
                title=title,
                retailer="MemoryC UK",
                source_id="memoryc",
                price_gbp=345.00,
                url="https://www.memoryc.com/example-nonkit",
            )
            self.assertIsNone(l_non, title)
            self.assertIsNone(a_non, title)

    def test_gskill_faq_dimension_parser_matching_and_option_b_filter(self):
        """Verify G.Skill FAQ HTML parsing, MPN-first height resolution, and Option B max_height filter."""
        import server
        from scraper.dimensions import enrich_listings_dimensions, parse_gskill_faq_html, resolve_gskill_height

        faq_html = """
        <div class="qa-box">
          <div class="item">
            <div class="qa-title"><a>How tall are the memory modules?</a></div>
            <p class="qa-info">The height of the memory modules are listed as follows:<br>
            DDR5 Memory Series<br>
            Aegis DDR5: 31.2 mm (1.2in)<br>
            Ripjaws S5: 33mm (1.30in)<br>
            Ripjaws M5 RGB: 41mm (1.61in)<br>
            Ripjaws M5 Neo RGB: 41mm (1.61in)<br>
            Flare X5: 33mm (1.30in)<br>
            Trident Z5: 44mm (1.73in)<br>
            Trident Z5 Royal Neo: 44mm (1.73in)<br>
            Trident Z5 CK RGB: 44mm (1.73in)<br>
            DDR4 Memory Series<br>
            Flare X: 40mm (1.58in)<br>
            Ripjaws V: 42mm (1.65in)<br>
            </p>
          </div>
          <div class="item">
            <div class="qa-title"><a>What is G.SKILL memory's naming convention/nomenclature? [DDR5]</a></div>
            <p class="qa-info">Series:<br>
            TR5 = Trident Z5 Royal<br>
            TR5N = Trident Z5 Royal Neo<br>
            TZ5 = Trident Z5<br>
            RM5NR = Ripjaws M5 Neo RGB<br>
            RS5 = Ripjaws S5<br>
            FX5 = Flare X5<br>
            TZ5CR = Trident Z5 CK RGB (CU-DIMM)<br>
            Color: K = Black<br>
            </p>
          </div>
        </div>
        """
        parsed = parse_gskill_faq_html(faq_html)
        self.assertTrue(parsed["parsed_from_live"])
        self.assertEqual(parsed["series_heights"]["Aegis DDR5"], 31.2)
        self.assertEqual(parsed["series_heights"]["Ripjaws S5"], 33.0)
        self.assertEqual(parsed["series_heights"]["Ripjaws M5 RGB"], 41.0)
        self.assertEqual(parsed["series_heights"]["Trident Z5"], 44.0)
        self.assertNotIn("Ripjaws V", parsed["series_heights"])
        self.assertNotIn("Flare X", parsed["series_heights"])
        self.assertEqual(parsed["suffix_to_series"]["TZ5CR"], "Trident Z5 CK RGB")

        # MPN-first matching across every G.Skill DDR5 family
        cases = [
            ("G.Skill Flare X5 32GB", "F5-6000J3038F16GX2-FX5", 33.0, "Flare X5"),
            ("G.Skill Ripjaws S5 32GB", "F5-6000J3040F16GX2-RS5K", 33.0, "Ripjaws S5"),
            ("G.Skill Ripjaws M5 Neo RGB 32GB", "F5-6000J2836G16GX2-RM5NRW", 41.0, "Ripjaws M5 Neo RGB"),
            ("G.Skill Trident Z5 CK RGB 48GB", "F5-8200C4052G24GX2-TZ5CRK", 44.0, "Trident Z5 CK RGB"),
            ("G.Skill TZ5 Neo X RGB EXPO ULL", "F5-6000A3038F16GX2-TZ5NXRW", 44.0, "Trident Z5 Neo RGB"),
            # MPN takes precedence over a misleading title series name
            ("G.Skill Trident Z5 Neo RGB 32GB", "F5-6000J2836G16GX2-TR5NS", 44.0, "Trident Z5 Royal Neo"),
        ]
        for title, mpn, exp_h, exp_series in cases:
            h, series, src = resolve_gskill_height(
                title=title, mpn=mpn, brand="G.Skill", form_factor="UDIMM", catalog=parsed
            )
            self.assertEqual(h, exp_h, mpn)
            self.assertEqual(series, exp_series, mpn)
            self.assertEqual(src, "G.Skill FAQ")

        # Title fallback without MPN + SODIMM/non-G.Skill exclusion
        self.assertEqual(
            resolve_gskill_height(title="G.Skill Flare X5 32GB DDR5", mpn=None, brand="G.Skill", catalog=parsed),
            (33.0, "Flare X5", "G.Skill FAQ"),
        )
        self.assertEqual(
            resolve_gskill_height(
                title="G.Skill Ripjaws SODIMM DDR5", mpn="F5-4800S3434A16GA2-RS", brand="G.Skill", form_factor="SODIMM", catalog=parsed
            ),
            (None, None, None),
        )
        self.assertEqual(
            resolve_gskill_height(title="Corsair Vengeance 32GB DDR5", mpn="CMK32GX5M2B6000Z30", brand="Corsair", catalog=parsed),
            (None, None, None),
        )

        # Enrich dict rows and verify Option B max_height filter (drops > cap, retains Unknown)
        sample_rows = [
            {"title": "Flare X5", "brand": "G.Skill", "mpn": "F5-6000J3038F16GX2-FX5", "kit_config": "2x16GB", "price_gbp": 210.0},
            {"title": "Trident Z5 RGB", "brand": "G.Skill", "mpn": "F5-6000J3040F16GX2-TZ5RK", "kit_config": "2x16GB", "price_gbp": 220.0},
            {"title": "Corsair Vengeance", "brand": "Corsair", "mpn": "CMK32GX5M2B6000Z30", "kit_config": "2x16GB", "price_gbp": 205.0},
        ]
        enrich_listings_dimensions(sample_rows, allow_network=False)
        self.assertEqual(sample_rows[0]["height_mm"], 33.0)
        self.assertEqual(sample_rows[1]["height_mm"], 44.0)
        self.assertIsNone(sample_rows[2].get("height_mm"))

        filtered_opt_b, _, _, _ = server._apply_query_filters(sample_rows, {"max_height": ["35"]})
        self.assertEqual([r["title"] for r in filtered_opt_b], ["Flare X5", "Corsair Vengeance"])

    def test_klevv_spec_dimension_parser_and_series_resolution(self):
        """Verify KLEVV L x W(height) x H parsing extracts (W), handles title precedence, and filters."""
        from scraper.dimensions import enrich_listings_dimensions, parse_klevv_spec_html, resolve_klevv_height

        fit_html = """
        <div class="spec-wrap">
          <table>
            <tr><th>Dimension</th><td>136.34(L) x 33.21(W) x 6.2(H) mm</td></tr>
            <tr><th>Warranty</th><td>Limited Lifetime Warranty</td></tr>
          </table>
        </div>
        """
        urbane_html = "<div><table><tr><th>Dimension</th><td>138.95(L) x 42.5(W) x 8.2(H) mm</td></tr></table></div>"
        udimm_html = "<div><table><tr><th>Dimension</th><td>133.35(L) x 31.25(W) x 3.18(H) (mm)</td></tr></table></div>"
        self.assertEqual(parse_klevv_spec_html(fit_html), 33.21)
        self.assertEqual(parse_klevv_spec_html(urbane_html), 42.5)
        self.assertEqual(parse_klevv_spec_html(udimm_html), 31.25)

        cat = {
            "series_heights": {
                "FIT V": 33.21,
                "BOLT V": 34.0,
                "URBANE V RGB": 42.5,
                "CRAS V RGB": 44.0,
                "CRAS V RGB PRIME": 44.0,
            }
        }
        cases = [
            ("KLEVV FIT V EXPO 32GB (2x16GB) 6000MHz C30 DDR5", "KD5AGU880-60A300L", 33.21, "FIT V"),
            ("KLEVV FIT V DDR5 32GB (2x16GB) 6400MHz CL32", None, 33.21, "FIT V"),
            ("KLEVV BOLT V EXPO 64GB (2x32GB) 6000MHz C30 DDR5", "KD5BGUA80-60A300H", 34.0, "BOLT V"),
            ("KLEVV URBANE V RGB EXPO/XMP 32GB (2x16GB) DDR5", "KD5AGUA80-60A300V", 42.5, "URBANE V RGB"),
            # Retailer listing with -J MPN suffix but explicit URBANE V RGB title must honor title (42.5 mm)
            ("KLEVV URBANE V RGB EXPO/XMP 32GB (2x16GB) Black", "KD5AGUA80-60A300J", 42.5, "URBANE V RGB"),
            ("KLEVV CRAS V RGB 128GB (2x64GB) 6000MHz C32 DDR5", "KD5CGUB80-60A320G", 44.0, "CRAS V RGB"),
            # MPN fallback when title omits series name
            ("KLEVV DDR5 32GB (2x16GB) 6000MHz CL30", "KD5AGU880-60A300L", 33.21, "FIT V"),
        ]
        for title, mpn, exp_h, exp_series in cases:
            h, series, src = resolve_klevv_height(
                title=title, mpn=mpn, brand="Klevv", form_factor="UDIMM", catalog=cat
            )
            self.assertEqual(h, exp_h, title)
            self.assertEqual(series, exp_series, title)
            self.assertEqual(src, "KLEVV Spec", title)

        self.assertEqual(
            resolve_klevv_height(title="KLEVV DDR5 SODIMM", mpn="KD5...", brand="Klevv", form_factor="SODIMM", catalog=cat),
            (None, None, None),
        )

        # Mixed batch enrichment handles G.Skill and Klevv together cleanly
        mixed = [
            {"title": "G.Skill Flare X5 32GB", "brand": "G.Skill", "mpn": "F5-6000J3038F16GX2-FX5"},
            {"title": "KLEVV BOLT V 32GB", "brand": "Klevv", "mpn": "KD5AGU880-60B280H"},
        ]
        enrich_listings_dimensions(mixed, allow_network=False)
        self.assertEqual((mixed[0]["height_mm"], mixed[0]["height_source"]), (33.0, "G.Skill FAQ"))
        self.assertEqual((mixed[1]["height_mm"], mixed[1]["height_source"]), (34.0, "KLEVV Spec"))

    def test_vcolor_dimensions_mpn_decoding_and_conflict_warnings(self):
        """Verify V-Color height parsing, OTMX MPN capture/speed decoding, and conflict warnings."""
        from scraper.dimensions import (
            enrich_listings_dimensions,
            parse_vcolor_spec_html,
            resolve_vcolor_height,
        )
        from scraper.models import detect_mpn_warning
        from scraper.sources import _record_item, append_mpn_conflict_ambiguous

        # 1. Live Shopify product HTML Dimension parsing (L x H x W)
        xsky_rgb_html = "<div>Dimension 138mm (L) x 41.7mm (H) x 9mm (W) EXPO</div>"
        xfinity_html = "<div>Dimension 133mm (L) x 43mm (H) x 7.7mm (W) Memory</div>"
        self.assertEqual(parse_vcolor_spec_html(xsky_rgb_html), 41.7)
        self.assertEqual(parse_vcolor_spec_html(xfinity_html), 43.0)

        # 2. Expanded V-Color O?TMX MPN extraction & speed/CL decoding
        self.assertEqual(extract_mpn("V-Color OLED OTMXFL1660830KWK 32GB"), "OTMXFL1660830KWK")
        self.assertEqual(extract_mpn("V-Color XFinity+ OTMXFAL1680840WWK 32GB"), "OTMXFAL1680840WWK")
        self.assertEqual(extract_mpn("V-Color XOT1 OTMXT1AL1660830KWK-ULL"), "OTMXT1AL1660830KWK-ULL")
        self.assertEqual(extract_mpn("V-Color XSky TMXSAO8G56846KKK 16GB"), "TMXSAO8G56846KKK")
        self.assertEqual(extract_mpn("V-Color XFinity TMXFCL1680838WS-DW"), "TMXFCL1680838WS-DW")

        self.assertEqual(extract_speed_mt("V-Color OTMXFL1660830KWK DDR5", "OTMXFL1660830KWK"), 6000)
        self.assertEqual(extract_timings("V-Color Manta XSky DDR5", "TMXSAO8G56846KKK"), (46, "CL46"))

        # 3. Series height resolution & doubt/conflict warnings
        h_non_rgb, s_non_rgb, _, w_non_rgb = resolve_vcolor_height(
            title="V-Color Manta XSky EXPO 32GB (2x16GB)", mpn="TMXSAO1660830KKK", brand="V-Color", rgb=False
        )
        self.assertEqual((h_non_rgb, s_non_rgb, w_non_rgb), (38.0, "Manta XSky", None))

        h_rgb, s_rgb, _, w_rgb = resolve_vcolor_height(
            title="V-Color Manta XSky RGB EXPO 32GB (2x16GB)", mpn="TMXSAL1660830KWK", brand="V-Color", rgb=True
        )
        self.assertEqual((h_rgb, s_rgb), (41.7, "Manta XSky RGB"))
        self.assertIsNotNone(w_rgb)
        self.assertIn("43 mm", w_rgb)

        h_xot1, s_xot1, _, w_xot1 = resolve_vcolor_height(
            title="V-Color Manta XOT1 OLED 32GB", mpn="OTMXT1AL1660830KWK-ULL", brand="V-Color", rgb=True
        )
        self.assertEqual((h_xot1, s_xot1, w_xot1), (41.7, "Manta XOT1 OLED", None))

        h_xf, s_xf, _, w_xf = resolve_vcolor_height(
            title="V-Color Manta XFinity RGB 64GB", mpn="TMXFL3264832KWK", brand="V-Color", rgb=True
        )
        self.assertEqual((h_xf, s_xf, w_xf), (43.0, "Manta XFinity RGB", None))

        h_oled, s_oled, _, w_oled = resolve_vcolor_height(
            title="V-Color Manta XFinity OLED 32GB", mpn="OTMXFL1660830KWK", brand="V-Color", rgb=True
        )
        self.assertIsNone(h_oled)
        self.assertEqual(s_oled, "Manta XFinity+ OLED")
        self.assertIsNotNone(w_oled)

        # 4. MPN speed conflict & truncated MPN warnings (+ Box 4800 MHz SPD must NOT warn)
        self.assertIsNone(
            detect_mpn_warning(
                title="Corsair Vengeance CMK32GX5M2E6000Z36 32GB (2x16GB) 4800 MHz DDR5",
                mpn="CMK32GX5M2E6000Z36",
                reported_speed_mt=6000,
            )
        )
        trunc_warn = detect_mpn_warning(
            title="V-Color (2+2) Manta XFinity RGB 48GB (2x24GB) DDR5 C28 6000MHz",
            mpn="TMXFL2460828WW",
            reported_speed_mt=6000,
        )
        self.assertIsNotNone(trunc_warn)
        self.assertIn("truncated", trunc_warn)

        results, ambiguous = [], []
        _record_item(
            results,
            ambiguous,
            title="V-Color Manta XFinity OLED EXPO/XMP 32GB (2x16GB) DDR5 C30 5600MHz Dual Channel - Black",
            extra_text="OTMXFL1660830KWK",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=429.99,
            url="https://www.overclockers.co.uk/example-vcolor-mismatch",
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].mpn, "OTMXFL1660830KWK")
        self.assertIsNotNone(results[0].mpn_warning)
        self.assertIn("6000 MT/s", results[0].mpn_warning)
        self.assertIn("5600 MT/s", results[0].mpn_warning)
        self.assertEqual(len(ambiguous), 1)
        self.assertEqual(ambiguous[0].issue_type, "MPN / Title Mismatch")

        # Post-backfill path via enrich_listings_dimensions + append_mpn_conflict_ambiguous
        backfilled = build_listing(
            title="V-Color Manta XFinity OLED EXPO/XMP 32GB (2x16GB) DDR5 C30 5600MHz Dual Channel - White",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=429.99,
            url="https://www.overclockers.co.uk/example-vcolor-backfill",
        )
        backfilled.mpn = "OTMXFL1660830WWK"
        enrich_listings_dimensions([backfilled], allow_network=False)
        self.assertIsNotNone(backfilled.mpn_warning)
        self.assertIsNotNone(backfilled.height_warning)
        post_amb = []
        append_mpn_conflict_ambiguous([backfilled], post_amb)
        self.assertEqual(len(post_amb), 1)
        self.assertEqual(post_amb[0].issue_type, "MPN / Title Mismatch")

    def test_vcolor_spec_db_timings_enrichment_and_conflict_detection(self):
        """Verify vcolor-specifications-data.js parsing, truncated SKU lookup, upgrades, and warnings."""
        from scraper.sources import append_mpn_conflict_ambiguous
        from scraper.timings import enrich_vcolor_db_timings, parse_vcolor_spec_db_js

        sample_js = """
        /* v-color V11 SKU catalog */
        window.VCOLOR_SPEC_DATA={"version":11,"columns":["SKU","Product Name","Product Series","Memory Generation","Total Capacity (source)","Rank","Speed (MT/s)","Heat Spreader / Color","Kit Configuration","Platform / OC Profile","Additional Speed","PC Rating / Bandwidth","Full Timings","Operating Voltage","EAN","UPC","Previous weight (kg; source reference)","Feature Tag","CAS Latency (CL)"],"rows":[
          ["TMXFL2460828WW-DW","(2+2) DDR5 48GB 6000MT/s","MANTA XFINITY RGB U-DIMM","DDR5","48GB","1Rx8","6000 MT/s","(WHITE)","DUAL KIT","XMP/EXPO","","","INTEL XMP: 28-36-36-96\\nAMD EXPO: 28-36-36-96","1.4V","","","","","CL28"],
          ["TMXSAL1660836KWK","DDR5 32GB 6000MT/s","MANTA XSKY RGB U-DIMM","DDR5","32GB","1Rx8","6000 MT/s","(BLACK)","DUAL KIT","EXPO","","","36-38-38-96","1.35V","","","","","CL36"],
          ["TMXSAO8G56846KKK","DDR5 16GB 5600MT/s","MANTA XSKY U-DIMM","DDR5","16GB","1Rx8","5600 MT/s","(BLACK)","DUAL KIT","EXPO","","","46 (CAS only; full timings not supplied)","1.1V","","","","","CL46"],
          ["TMXPL00KWK","Filler Kit","MANTA XPRISM RGB FILLER KIT","DDR5","","","","","","","","","","","","","","",""]
        ]};
        """
        db = parse_vcolor_spec_db_js(sample_js)
        self.assertIn("TMXFL2460828WW-DW", db)
        self.assertIn("TMXSAL1660836KWK", db)
        self.assertNotIn("TMXPL00KWK", db)
        self.assertEqual(db["TMXFL2460828WW-DW"]["timings"], "28-36-36-96")
        self.assertIsNone(db["TMXSAO8G56846KKK"]["timings"])

        # Truncated Overclockers (2+2) kit upgrades from CL28 -> 28-36-36-96 via -DW alias
        trunc_item = build_listing(
            title="V-Color (2+2) Manta XFinity RGB 48GB (2x24GB) DDR5 C28 6000MHz",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=499.99,
            url="https://www.overclockers.co.uk/example-trunc",
            mpn="TMXFL2460828WW",
        )
        # Retailer listing whose 4-part timings disagree with V-Color DB (36-36-36-96 vs 36-38-38-96)
        mismatch_item = build_listing(
            title="V-Color Manta XSky RGB EXPO 32GB (2x16GB) DDR5 C36 6000MHz",
            extra_text="TMXSAL1660836KWK 36-36-36-96",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=289.99,
            url="https://www.overclockers.co.uk/example-tim-diff",
        )
        # Retailer listing with 4-part timings when V-Color DB says CAS only -> must NOT false-warn
        cas_only_db_item = build_listing(
            title="V-Color Manta XSky EXPO 16GB (2x8GB) DDR5 C46 5600MHz",
            extra_text="TMXSAO8G56846KKK 46-45-45-90",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=139.99,
            url="https://www.overclockers.co.uk/example-cas-only-db",
        )
        enrich_vcolor_db_timings([trunc_item, mismatch_item, cas_only_db_item], db=db, allow_network=False)
        self.assertEqual(trunc_item.timings, "28-36-36-96")
        self.assertEqual(trunc_item.timings_source, "V-Color DB")
        self.assertIn("-DK", trunc_item.mpn_warning)

        self.assertEqual(mismatch_item.timings, "36-36-36-96")
        self.assertIsNotNone(mismatch_item.mpn_warning)
        self.assertIn("Timings conflict:", mismatch_item.mpn_warning)
        self.assertIn("36-38-38-96", mismatch_item.mpn_warning)

        self.assertIsNone(cas_only_db_item.mpn_warning)

        amb_list = []
        append_mpn_conflict_ambiguous([trunc_item, mismatch_item, cas_only_db_item], amb_list)
        self.assertEqual(len(amb_list), 1)
        self.assertEqual(amb_list[0].issue_type, "MPN / Title Mismatch")

    def test_kingston_decoder_heights_pdf_guard_and_mismatch_warnings(self):
        """Verify Kingston KF5 decoder, 5 heatsink heights, CL32 cache guard, and mismatch flags."""
        from scraper.dimensions import (
            enrich_listings_dimensions,
            parse_kingston_datasheet_height,
            resolve_kingston_height,
        )
        from scraper.models import decode_kingston_mpn, detect_mpn_warning
        from scraper.timings import _apply_spec

        # 1. Rev-2 7-char RGB MPN capture & decoder breakdown
        self.assertEqual(extract_mpn("Kingston FURY Beast RGB KF560C36BBE2AK2-32 DDR5"), "KF560C36BBE2AK2-32")
        kg_rev2 = decode_kingston_mpn("KF560C36BBE2AK2-32")
        self.assertIsNotNone(kg_rev2)
        self.assertEqual((kg_rev2["speed_mt"], kg_rev2["cas_latency"], kg_rev2["is_rgb"], kg_rev2["capacity_gb"]), (6000, 36, True, 32))

        kg_cudimm = decode_kingston_mpn("KF584CU40RWAK2-48")
        self.assertTrue(kg_cudimm["is_cudimm"])
        self.assertEqual((kg_cudimm["series_name"], kg_cudimm["is_rgb"], kg_cudimm["capacity_gb"]), ("FURY Renegade", True, 48))

        # 2. PDF height parsing & all 5 official Kingston DDR5 heights
        self.assertEqual(parse_kingston_datasheet_height("• Height 1.37” (34.9mm), w/heatsink"), 34.9)
        self.assertEqual(parse_kingston_datasheet_height("• Height 1.66” (42.23mm), w/heatsink"), 42.23)
        self.assertEqual(parse_kingston_datasheet_height("• Height 1.77” (45mm), w/heatsink"), 45.0)

        height_cases = [
            ("KF560C30BBEK2-32", "FURY Beast", 34.9),
            ("KF560C30BBEAK2-32", "FURY Beast RGB", 42.23),
            ("KF564C32RSK2-64", "FURY Renegade", 39.2),
            ("KF584CU40RWK2-48", "FURY Renegade", 39.2),
            ("KF572C38RSAK2-32", "FURY Renegade RGB", 44.0),
            ("KF584CU40RWAK2-48", "FURY Renegade RGB CUDIMM", 45.0),
        ]
        for mpn, exp_series, exp_h in height_cases:
            h, series, src, warn = resolve_kingston_height(title="Kingston FURY Kit", mpn=mpn, brand="Kingston")
            self.assertEqual((h, series, src, warn), (exp_h, exp_series, "Kingston PDF", None), mpn)

        # SODIMM MPN must not receive desktop heatsink height
        self.assertEqual(
            resolve_kingston_height(title="Kingston FURY Impact SODIMM", mpn="KF556S40IBK2-32", brand="Kingston"),
            (None, None, None, None),
        )
        # Fallback for <NO MPN> Kingston titles
        self.assertEqual(
            resolve_kingston_height(title="Kingston FURY Beast EXPO/XMP RGB 32GB (2x16GB)", mpn=None, brand="Kingston"),
            (42.23, "FURY Beast RGB", "Kingston PDF", None),
        )

        # 3. _apply_spec refuses secondary-profile CL30 (30-36-36) on CL32 Kingston SKU
        cl32_kit = build_listing(
            title="Kingston FURY Beast EXPO/XMP 32GB (2x16GB) DDR5 C32 6400MHz Dual Channel Kit",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=329.99,
            url="https://www.overclockers.co.uk/example-kf564c32",
            mpn="KF564C32BBEK2-32",
        )
        _apply_spec(cl32_kit, {"cas_latency": 30, "timings": "30-36-36", "source": "Retailer Spec"})
        self.assertEqual(cl32_kit.cas_latency, 32)
        self.assertNotEqual(cl32_kit.timings, "30-36-36")

        # 4. PC5 typo + missing RGB title warning + RGB flag populated from MPN
        typo_kit = build_listing(
            title="Kingston FURY Beast EXPO/XMP 32GB (2x16GB) DDR5 PC5-48000C36 5600MHz",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=289.99,
            url="https://www.overclockers.co.uk/example-pc5-rgb",
            mpn="KF556C36BWEAK2-32",
        )
        enrich_listings_dimensions([typo_kit], allow_network=False)
        self.assertTrue(typo_kit.rgb)
        self.assertEqual(typo_kit.height_mm, 42.23)
        self.assertIsNotNone(typo_kit.mpn_warning)
        self.assertIn("Feature mismatch:", typo_kit.mpn_warning)
        self.assertIn("PC5-48000", typo_kit.mpn_warning)

        # Clean Kingston kit must have zero warnings
        clean_warn = detect_mpn_warning(
            title="Kingston FURY Beast Black RGB 64GB (2x32GB) 6400MT/s DDR5 CL32 Kit - KF564C32BBEAK2-64",
            mpn="KF564C32BBEAK2-64",
            reported_speed_mt=6400,
            reported_cas=32,
            reported_timings="32-39-39-76",
            reported_capacity_gb=64,
        )
        self.assertIsNone(clean_warn)

    def test_teamgroup_decoder_heights_timings_and_warnings(self):
        """Verify TeamGroup MPN decoder, official series heights, CxxY timings, and mismatch flags."""
        from scraper.dimensions import (
            enrich_listings_dimensions,
            get_teamgroup_catalog,
            parse_teamgroup_spec_html,
            resolve_teamgroup_height,
        )
        from scraper.models import decode_teamgroup_mpn, detect_mpn_warning
        from scraper.sources import append_mpn_conflict_ambiguous
        from scraper.timings import enrich_teamgroup_db_timings, parse_teamgroup_decoder_html

        # 1. MPN extraction & decoding across ELITE / ELITE PLUS / T-CREATE / T-FORCE CUDIMM
        self.assertEqual(extract_mpn("TeamGroup Elite Plus 16GB (2x8GB) DDR5 4800MHz - TPBD516G4800HC40DC01"), "TPBD516G4800HC40DC01")
        tpb = decode_teamgroup_mpn("TPBD516G4800HC40DC01")
        self.assertIsNotNone(tpb)
        self.assertEqual((tpb["series_family"], tpb["capacity_gb"], tpb["speed_mt"], tpb["cl_code"]), ("TEAMGROUP ELITE PLUS", 16, 4800, "C40"))
        self.assertTrue(tpb["has_heatsink"])
        self.assertFalse(tpb["is_rgb"])

        ted = decode_teamgroup_mpn("TED5128G4800C40DC01")
        self.assertIsNotNone(ted)
        self.assertEqual((ted["series_family"], ted["capacity_gb"], ted["speed_mt"], ted["cl_code"]), ("TEAMGROUP ELITE", 128, 4800, "C40"))
        self.assertFalse(ted["has_heatsink"])

        exp = decode_teamgroup_mpn("CTCED532G6000HC30DC01")
        self.assertIsNotNone(exp)
        self.assertEqual(exp["cl_code"], "C30")  # Must not consume 'D' from DC01
        self.assertEqual(exp["series_family"], "T-CREATE EXPERT")

        cudimm = decode_teamgroup_mpn("FFXD548G8800HC42ADC-CU01")
        self.assertIsNotNone(cudimm)
        self.assertTrue(cudimm["is_cudimm"])
        self.assertEqual((cudimm["series_family"], cudimm["capacity_gb"], cudimm["speed_mt"], cudimm["cl_code"]), ("T-FORCE XTREEM", 48, 8800, "C42A"))

        # 2. Height HTML parsing & series resolution + SO-DIMM exclusion
        self.assertEqual(parse_teamgroup_spec_html("Dimensions 31.25(H) x 133.4(L) x 6.6(W)mm"), 31.25)
        self.assertEqual(parse_teamgroup_spec_html("Dimensions 32(H) x 133(L) x 7(W)mm"), 32.0)
        self.assertEqual(parse_teamgroup_spec_html("Dimensions 32.7(H) x 140(L) x 7.5(W)mm"), 32.7)
        self.assertEqual(parse_teamgroup_spec_html("Dimensions 46.1(H) x 144.2(L) x 7(W)mm"), 46.1)
        self.assertEqual(parse_teamgroup_spec_html("Dimensions 48.5(H) x 134.5(L) x 8.2(W)mm"), 48.5)
        self.assertEqual(parse_teamgroup_spec_html("Dimensions 48.8(H) x 134.5(L) x 8.2(W) mm"), 48.8)

        offline_cat = get_teamgroup_catalog(allow_network=False)
        self.assertEqual(
            resolve_teamgroup_height(
                title="TeamGroup Elite 32GB DDR5 SO-DIMM",
                mpn="TED5S32G5600C46DC-S01",
                catalog=offline_cat,
            ),
            (None, None, None, None),
        )
        self.assertEqual(
            resolve_teamgroup_height(
                title="TeamGroup T-Force Vulcan 32GB DDR5",
                mpn=None,
                catalog=offline_cat,
            ),
            (32.7, "T-FORCE VULCAN", "TeamGroup Spec", None),
        )
        # MPN series takes precedence even if title omits it
        self.assertEqual(
            resolve_teamgroup_height(
                title="TeamGroup 32GB DDR5 6000MT/s",
                mpn="FFAD532G6000HC30DC01",
                catalog=offline_cat,
            ),
            (48.5, "T-FORCE XTREEM ARGB", "TeamGroup Spec", None),
        )

        # 3. Decoder HTML parsing, CAS-only upgrade, timing conflict & RGB/capacity warnings
        decoder_html = """
        <table>
          <tr><td>DDR5</td><td>5600: 5600MHz</td><td>C32A: CL32-39-39-84</td><td>C34A: CL34-42-42-84</td></tr>
        </table>
        """
        db = parse_teamgroup_decoder_html(decoder_html)
        self.assertEqual(db["C32A"], "32-39-39-84")
        self.assertEqual(db["C34A"], "34-42-42-84")

        cas_only = build_listing(
            title="Team Group T-Force Vulcan 32GB (2x16GB) DDR5 PC5-51200C32 6400MHz Dual Channel Kit",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=199.99,
            url="https://www.overclockers.co.uk/example-tg-vulcan",
            mpn="FLBD532G6400HC32ADC01",
        )
        tim_conflict = build_listing(
            title="TeamGroup T-Force Delta RGB 32GB (2x16GB) DDR5 7200MHz",
            extra_text="FF4D532G7200HC34ADC01 34-40-40-84",
            retailer="Amazon UK",
            source_id="amazon",
            price_gbp=249.99,
            url="https://www.amazon.co.uk/dp/B0EXAMPLE",
        )
        # RGB MPN missing "RGB" in title (like Scan/MemoryC FF4D5...) -> Feature mismatch
        rgb_title_gap = build_listing(
            title="TeamGroup T-Force Delta White 32GB (2x16GB) DDR5 6000MT/s",
            retailer="MemoryC",
            source_id="memoryc",
            price_gbp=219.99,
            url="https://www.memoryc.com/example-tg-rgb",
            mpn="FF4D532G6000HC38ADC01",
        )

        enrich_teamgroup_db_timings([cas_only, tim_conflict, rgb_title_gap], db=db, allow_network=False)
        enrich_listings_dimensions([cas_only, tim_conflict, rgb_title_gap], allow_network=False)

        self.assertEqual(cas_only.timings, "32-39-39-84")
        self.assertEqual(cas_only.timings_source, "TeamGroup Decoder")
        self.assertEqual(cas_only.height_mm, 32.7)
        self.assertIsNone(cas_only.mpn_warning)

        self.assertEqual(tim_conflict.timings, "34-40-40-84")
        self.assertEqual(tim_conflict.height_mm, 46.1)
        self.assertIsNotNone(tim_conflict.mpn_warning)
        self.assertIn("Timings conflict:", tim_conflict.mpn_warning)
        self.assertIn("34-42-42-84", tim_conflict.mpn_warning)

        self.assertTrue(rgb_title_gap.rgb)
        self.assertEqual(rgb_title_gap.height_mm, 46.1)
        self.assertIsNotNone(rgb_title_gap.mpn_warning)
        self.assertIn("Feature mismatch:", rgb_title_gap.mpn_warning)

        # Capacity mismatch on MPN vs title
        cap_warn = detect_mpn_warning(
            title="TeamGroup T-CREATE EXPERT 48GB (2x24GB) DDR5",
            mpn="CTCED532G6400HC32ADC01",
            reported_speed_mt=6400,
            reported_cas=32,
            reported_timings="32-39-39-84",
            reported_capacity_gb=48,
        )
        self.assertIsNotNone(cap_warn)
        self.assertIn("Capacity conflict:", cap_warn)

        amb = []
        append_mpn_conflict_ambiguous([cas_only, tim_conflict, rgb_title_gap], amb)
        self.assertEqual(len(amb), 1)
        self.assertEqual(amb[0].mpn, "FF4D532G7200HC34ADC01")
        self.assertEqual(amb[0].issue_type, "MPN / Title Mismatch")

    def test_computerorbit_shopify_scraper_and_rate_limit(self):
        """Verify Shop MCP Computer Orbit scraper, cursor paging, prose immunity, and rate limits."""
        import json as _json
        from types import SimpleNamespace
        from unittest.mock import patch

        import requests as _req

        from scraper.http_client import HostRateLimiter, _HOST_LIMIT_OVERRIDES
        from scraper.models import DIRECT_UK_SUPPLIER_IDS
        from scraper.sources import SOURCE_REGISTRY, scrape_computerorbit
        from scraper.timings import _lookup_retailer_product_page

        self.assertIn("computerorbit", DIRECT_UK_SUPPLIER_IDS)
        self.assertTrue(any(sid == "computerorbit" for sid, *_ in SOURCE_REGISTRY))
        self.assertEqual(_HOST_LIMIT_OVERRIDES.get("mcp.shop.com"), (1, 0.6))

        lim = HostRateLimiter(max_per_host=2, min_interval_s=0.4)
        sem, _ = lim._get_host_controls("mcp.shop.com")
        self.assertEqual(sem._value, 1)

        page1_inner = {
            "products": [
                {
                    "title": "32GB (2x16GB) DDR5 6000MHZ CL30 TeamGroup T-Force Delta RGB Black RAM",
                    "description": {
                        "plain": "<p>Continues DELTA RGB DDR4 styling on modern motherboards and desktop PCs. CAS Timings: 30-36-36-76 Intel XMP3.0</p>"
                    },
                    "variants": [
                        {
                            "title": "32GB (2x16GB) DDR5 6000MHZ CL30 TeamGroup T-Force Delta RGB Black RAM",
                            "url": "https://computerorbit.com/products/32gb-delta-rgb?variant=1&_gsid=abc",
                            "price": {"amount": 52900, "currency": "GBP"},
                            "list_price": {"amount": 59900, "currency": "GBP"},
                            "availability": {"available": True},
                            "options": [{"name": "Memory capacity", "label": "32 GB"}],
                            "seller": {"name": "Computer Orbit", "url": "https://computerorbit.com", "domain": "computer-orbit.myshopify.com"},
                        }
                    ],
                },
                {
                    "title": "Orbit Ryzen AM5 Bundle - 32GB (2x16GB) 6000MHz DDR5 RAM & Gigabyte B850M Motherboard",
                    "description": {"plain": "Motherboard + RAM bundle"},
                    "variants": [
                        {
                            "title": "Orbit Ryzen AM5 Bundle",
                            "url": "https://computerorbit.com/products/bundle?variant=2",
                            "price": {"amount": 78900, "currency": "GBP"},
                            "availability": {"available": True},
                            "seller": {"name": "Computer Orbit", "url": "https://computerorbit.com", "domain": "computer-orbit.myshopify.com"},
                        }
                    ],
                },
            ],
            "pagination": {"has_next_page": True, "cursor": "cur_page_2"},
        }
        page2_inner = {
            "products": [
                {
                    "title": "64GB (2x32GB) DDR5 6000MHZ CL38 TeamGroup T-Force Delta RGB Black RAM",
                    "description": {"plain": "MPN: FF3D564G6000HC38ADC01 CL38-38-38-78 Motherboard QVL ready"},
                    "variants": [
                        {
                            "title": "64GB (2x32GB) DDR5 6000MHZ CL38 TeamGroup T-Force Delta RGB Black RAM",
                            "url": "https://computerorbit.com/products/64gb-delta-rgb?variant=3",
                            "price": {"amount": 119900, "currency": "GBP"},
                            "availability": {"available": True},
                            "seller": {"name": "Computer Orbit", "url": "https://computerorbit.com", "domain": "computer-orbit.myshopify.com"},
                        }
                    ],
                },
                {
                    "title": "32GB (2x16GB) DDR5 6000MHz CL38 Juhor Star Domain RGB RAM",
                    "description": {"plain": "38-46-46-84 AMD EXPO"},
                    "variants": [
                        {
                            "title": "32GB (2x16GB) DDR5 6000MHz CL38 Juhor Star Domain RGB RAM",
                            "url": "https://computerorbit.com/products/juhor-32gb?variant=4",
                            "price": {"amount": 44900, "currency": "GBP"},
                            "availability": {"available": False},
                            "seller": {"name": "Computer Orbit", "url": "https://computerorbit.com", "domain": "computer-orbit.myshopify.com"},
                        }
                    ],
                },
            ],
            "pagination": {"has_next_page": False, "cursor": None},
        }

        post_calls = []

        def fake_polite_post(url, **kwargs):
            body = kwargs.get("json_body") or {}
            post_calls.append((url, body["params"]["arguments"]["catalog"]["pagination"]))
            inner = page1_inner if len(post_calls) == 1 else page2_inner
            rpc = {"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": _json.dumps(inner)}], "isError": False}}
            return SimpleNamespace(status_code=200, json=lambda: rpc)

        amb = []
        with patch("scraper.sources.polite_post", side_effect=fake_polite_post):
            items = scrape_computerorbit(allow_sodimm=False, ambiguous_out=amb)

        self.assertEqual(len(post_calls), 2)
        self.assertEqual(post_calls[0][0], "https://mcp.shop.com/")
        self.assertIsNone(post_calls[0][1].get("cursor"))
        self.assertEqual(post_calls[1][1].get("cursor"), "cur_page_2")
        self.assertEqual(len(items), 3)  # Motherboard bundle excluded; 3 valid kits retained

        by_kit = {it.kit_config: it for it in items}
        # Description mentioning "DELTA RGB DDR4" & "motherboards" & "desktop PCs" must NOT reject valid 2x16GB kit
        tg32 = next(it for it in items if it.brand == "TeamGroup" and it.kit_config == "2x16GB")
        self.assertEqual(tg32.price_gbp, 529.0)
        self.assertTrue(tg32.is_short_term_sale)
        self.assertEqual(tg32.original_price_gbp, 599.0)
        self.assertEqual(tg32.timings, "30-36-36-76")
        self.assertEqual(tg32.url, "https://computerorbit.com/products/32gb-delta-rgb?variant=1&_gsid=abc")

        tg64 = by_kit["2x32GB"]
        self.assertEqual(tg64.mpn, "FF3D564G6000HC38ADC01")
        self.assertEqual(tg64.price_gbp, 1199.0)
        self.assertEqual(tg64.timings, "38-38-38-78")

        juhor = next(it for it in items if it.brand == "Juhor")
        self.assertEqual(juhor.stock_status, "out_of_stock")
        self.assertEqual(juhor.profile, "AMD EXPO")

        # Per-product HTML lookup must be skipped for computerorbit to prevent 429s
        self.assertIsNone(_lookup_retailer_product_page(tg32))

        # HTTP error surfaces cleanly
        def raise_429():
            raise _req.HTTPError("429 Too Many Requests")

        with patch("scraper.sources.polite_post", return_value=SimpleNamespace(status_code=429, raise_for_status=raise_429)):
            with self.assertRaises(_req.HTTPError):
                scrape_computerorbit()

        # When Shop MCP reports total_count >= 10 on "DDR5", supplemental capacity queries recover truncated kits
        fanout_queries = []

        def fake_fanout_post(url, **kwargs):
            body = kwargs.get("json_body") or {}
            q = body["params"]["arguments"]["catalog"]["query"]
            fanout_queries.append(q)
            if q == "DDR5":
                inner = {"products": page1_inner["products"][:1], "pagination": {"has_next_page": False, "total_count": 20}}
            elif q == "DDR5 64GB":
                inner = {
                    "products": [
                        {
                            "title": "64GB (2x32GB) DDR5 6000MHZ CL30 XPG Lancer Blade RAM",
                            "description": {"plain": "30-40-40 low profile"},
                            "variants": [
                                {
                                    "title": "64GB (2x32GB) DDR5 6000MHZ CL30 XPG Lancer Blade RAM",
                                    "url": "https://computerorbit.com/products/64gb-lancer-blade?variant=9&_gsid=xyz",
                                    "price": {"amount": 119900, "currency": "GBP"},
                                    "availability": {"available": True},
                                    "seller": {"name": "Computer Orbit", "url": "https://computerorbit.com", "domain": "computer-orbit.myshopify.com"},
                                }
                            ],
                        }
                    ],
                    "pagination": {"has_next_page": False, "total_count": 1},
                }
            else:
                inner = {"products": [], "pagination": {"has_next_page": False, "total_count": 0}}
            rpc = {"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": _json.dumps(inner)}], "isError": False}}
            return SimpleNamespace(status_code=200, json=lambda: rpc)

        with patch("scraper.sources.polite_post", side_effect=fake_fanout_post):
            fan_items = scrape_computerorbit()
        self.assertIn("DDR5 64GB", fanout_queries)
        self.assertEqual(len(fan_items), 2)
        self.assertTrue(any(it.kit_config == "2x32GB" and "Lancer Blade" in it.title and it.price_gbp == 1199.0 for it in fan_items))

    def test_mpn_specs_db_and_tiered_refresh(self):
        """Verify data/mpn_specs_db.json persistence, 90d verified cache, 14d backoff, and URL extraction."""
        from pathlib import Path
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch

        from scraper.models import AmbiguousListing
        from scraper.mpn_db import enrich_listings_mpn_urls, load_mpn_db

        kg = build_listing(
            title="Kingston FURY Beast 32GB (2x16GB) DDR5 6000MT/s CL30 KF560C30BBEK2-32",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=249.99,
            url="https://www.scan.co.uk/example-kf5",
        )
        vc = build_listing(
            title="V-Color Manta XSky RGB 32GB (2x16GB) DDR5 6000MT/s C30 TMXSAL1660830WWK",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=289.99,
            url="https://www.overclockers.co.uk/example-vc",
        )
        kv = build_listing(
            title="KLEVV FIT V 32GB (2x16GB) DDR5 6000MT/s CL30 KD5AGU880-60A300L",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=239.99,
            url="https://www.overclockers.co.uk/example-kv",
        )
        cor = build_listing(
            title="Corsair Vengeance 32GB (2x16GB) DDR5 6000MT/s CL30 CMK32GX5M2B6000Z30",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=245.00,
            url="https://www.scan.co.uk/example-cor",
        )
        gs = build_listing(
            title="G.Skill Trident Z5 Neo RGB 32GB (2x16GB) DDR5 6000MT/s CL30 F5-6000J3038F16GX2-TZ5NR",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=255.00,
            url="https://www.overclockers.co.uk/example-gs",
        )
        cor_miss = build_listing(
            title="Corsair Vengeance 32GB (2x16GB) DDR5 5600MT/s CMK32GX5M2B5600C99",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=229.00,
            url="https://www.scan.co.uk/example-cor-miss",
        )
        amb = AmbiguousListing(
            title="G.Skill Example Conflict F5-6000J3038F16GX2-TZ5NR",
            retailer="Amazon UK",
            source_id="amazon_uk",
            price_gbp=259.99,
            url="https://www.amazon.co.uk/example-amb",
            mpn="F5-6000J3038F16GX2-TZ5NR",
        )

        mock_timings = {
            "mpn": {"KF560C30BBEK2-32": {"timings": "30-36-36-80", "cas_latency": 30, "source": "Manufacturer Spec (Kingston)"}},
            "vcolor_db": {"skus": {"TMXSAL1660830WWK": {"timings": "30-36-36-76"}}},
        }
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            if "CMK32GX5M2B6000Z30" in url:
                return SimpleNamespace(
                    status_code=200,
                    text='<a href="/uk/en/p/memory/cmk32gx5m2b6000z30/vengeance-cmk32gx5m2b6000z30">Link</a>',
                    headers={"content-type": "text/html"},
                )
            if "F5-6000J3038F16GX2-TZ5NR" in url:
                return SimpleNamespace(
                    status_code=200,
                    text='<a href="/product/165/390/1661410135/F5-6000J3038F16GX2-TZ5NR">Link</a>',
                    headers={"content-type": "text/html"},
                )
            return SimpleNamespace(status_code=200, text="<html>No results</html>", headers={"content-type": "text/html"})

        with tempfile.TemporaryDirectory() as td:
            db_file = Path(td) / "mpn_specs_db.json"
            with patch("scraper.mpn_db.polite_get", side_effect=fake_get):
                enrich_listings_mpn_urls(
                    [kg, vc, kv, cor, gs, cor_miss],
                    [amb],
                    allow_network=True,
                    max_live_lookups=10,
                    db_path=db_file,
                    timings_cache=mock_timings,
                )

            self.assertEqual(kg.mfg_url, "https://www.kingston.com/datasheets/KF560C30BBEK2-32.pdf")
            self.assertEqual(kg.mfg_url_kind, "datasheet")
            self.assertEqual(vc.mfg_url, "https://v-color.com/pages/product-database")
            self.assertEqual(kv.mfg_url, "https://www.klevv.com/ken/products_details/memory/Klevv_FITV")
            self.assertEqual(
                cor.mfg_url,
                "https://www.corsair.com/uk/en/p/memory/cmk32gx5m2b6000z30/vengeance-cmk32gx5m2b6000z30",
            )
            self.assertEqual(gs.mfg_url, "https://www.gskill.com/product/165/390/1661410135/F5-6000J3038F16GX2-TZ5NR")
            self.assertEqual(amb.mfg_url, gs.mfg_url)
            self.assertIsNone(cor_miss.mfg_url)

            persisted = load_mpn_db(db_file)
            self.assertEqual(persisted["entries"]["CMK32GX5M2B5600C99"]["status"], "unresolved")
            self.assertEqual(persisted["entries"]["CMK32GX5M2B6000Z30"]["status"], "verified")

            # Second pass inside TTL/backoff must make ZERO live HTTP requests
            calls.clear()
            with patch("scraper.mpn_db.polite_get", side_effect=fake_get):
                enrich_listings_mpn_urls(
                    [kg, vc, kv, cor, gs, cor_miss],
                    allow_network=True,
                    max_live_lookups=10,
                    db_path=db_file,
                    timings_cache=mock_timings,
                )
            self.assertEqual(calls, [])

    def test_corsair_explorer_mpn_decoder_rules(self):
        """Verify Corsair Explorer DDR5 MPN decoding, brand/RGB backfill, and -RF/mismatch checks."""
        cmk = decode_corsair_mpn("CMK32GX5M2B6000Z30")
        self.assertIsNotNone(cmk)
        self.assertEqual(cmk["series_name"], "Vengeance")
        self.assertFalse(cmk["is_rgb"])
        self.assertEqual(cmk["capacity_gb"], 32)
        self.assertEqual(cmk["kit_modules"], 2)
        self.assertEqual(cmk["revision"], "B")
        self.assertEqual(cmk["speed_mt"], 6000)
        self.assertTrue(cmk["has_expo"])
        self.assertFalse(cmk["has_xmp"])
        self.assertEqual(cmk["cas_latency"], 30)
        self.assertEqual(cmk["color"], "Cool Grey")

        cmh = decode_corsair_mpn("CMH32GX5M2E6000C36W")
        self.assertIsNotNone(cmh)
        self.assertEqual(cmh["series_name"], "Vengeance RGB")
        self.assertTrue(cmh["is_rgb"])
        self.assertTrue(cmh["has_xmp"])
        self.assertEqual(cmh["color"], "White")

        sod = decode_corsair_mpn("CMSX32GX5M2A4800C40")
        self.assertIsNotNone(sod)
        self.assertEqual(sod["form_factor"], "SODIMM")

        no_brand_title = build_listing(
            title="VENGEANCE CMH32GX5M2B6000Z30 32GB (2x16GB) DDR5 6000MT/s CL30",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=119.99,
            url="https://www.scan.co.uk/cmh32gx5m2b6000z30",
        )
        self.assertEqual(no_brand_title.brand, "Corsair")
        self.assertTrue(no_brand_title.rgb)
        self.assertIn("Feature mismatch:", no_brand_title.mpn_warning or "")

        cmp_item = build_listing(
            title="Corsair Dominator Titanium CMP48GX5M2X8000C38 48GB (2x24GB) DDR5 8000MHz CL38",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=429.99,
            url="https://www.scan.co.uk/cmp48",
        )
        self.assertTrue(cmp_item.rgb)
        self.assertIsNone(cmp_item.mpn_warning)

        rf_item = build_listing(
            title="Corsair CMK64GX5M2B6000Z30-RF 64GB (2x32GB) DDR5 6000MT/s CL30",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=179.99,
            url="https://www.scan.co.uk/cmk64-rf",
        )
        self.assertEqual(rf_item.mpn, "CMK64GX5M2B6000Z30-RF")
        self.assertEqual(rf_item.condition, "Refurbished")
        self.assertIn("Refurbished SKU:", rf_item.mpn_warning or "")

    def test_corsair_uk_direct_seeding_and_search_offer_extraction(self):
        """Verify corsair_uk listings seed mpn_db offline and search lookups emit Corsair UK offers."""
        import tempfile
        from types import SimpleNamespace
        from scraper.mpn_db import enrich_listings_mpn_urls, load_mpn_db

        direct_item = build_listing(
            title="CORSAIR VENGEANCE 32GB (2x16GB) DDR5 6000MT/s CL30 Memory Kit CMK32GX5M2B6000Z30",
            retailer="Corsair UK",
            source_id="corsair_uk",
            price_gbp=109.99,
            url="https://www.corsair.com/uk/en/p/memory/cmk32gx5m2b6000z30/vengeance-cmk32gx5m2b6000z30",
        )
        other_retailer_item = build_listing(
            title="Corsair Vengeance RGB 32GB (2x16GB) DDR5 6000MT/s CL30 CMH32GX5M2B6000Z30",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=650.00,
            url="https://www.scan.co.uk/cmh32-scan",
        )
        search_html = """
        <div class="grid">
          <div class="product-card">
            <a href="/uk/en/p/memory/cmh32gx5m2b6000z30/vengeance-rgb-cmh32gx5m2b6000z30">
              VENGEANCE RGB 32GB (2x16GB) DDR5 DRAM 6000MT/s CL30 Memory Kit - Black
            </a>
            <div>Original price: £699.99 Current price: £631.99</div>
            <button>Add to cart</button>
          </div>
          <div class="product-card">
            <a href="/uk/en/p/memory/cmk999/other-kit">Other Kit</a>
            <div>Current price: £199.99</div>
          </div>
        </div>
        """
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            return SimpleNamespace(status_code=200, text=search_html, headers={"content-type": "text/html"})

        with tempfile.TemporaryDirectory() as td:
            db_file = Path(td) / "mpn_specs_db.json"
            extra_offers = []
            with patch("scraper.mpn_db.polite_get", side_effect=fake_get):
                enrich_listings_mpn_urls(
                    [direct_item, other_retailer_item],
                    allow_network=True,
                    max_live_lookups=5,
                    db_path=db_file,
                    timings_cache={},
                    extra_listings_out=extra_offers,
                )

            # direct_item must NOT trigger a search call; only CMH32GX5M2B6000Z30 is looked up
            self.assertEqual(len(calls), 1)
            self.assertIn("CMH32GX5M2B6000Z30", calls[0])
            self.assertEqual(
                direct_item.mfg_url,
                "https://www.corsair.com/uk/en/p/memory/cmk32gx5m2b6000z30/vengeance-cmk32gx5m2b6000z30",
            )
            self.assertEqual(len(extra_offers), 1)
            offer = extra_offers[0]
            self.assertEqual(offer.retailer, "Corsair UK")
            self.assertEqual(offer.mpn, "CMH32GX5M2B6000Z30")
            self.assertEqual(offer.price_gbp, 631.99)
            self.assertEqual(offer.original_price_gbp, 699.99)
            self.assertEqual(offer.stock_status, "in_stock")
            persisted = load_mpn_db(db_file)
            self.assertEqual(persisted["entries"]["CMK32GX5M2B6000Z30"]["url_kind"], "product")
            self.assertEqual(persisted["entries"]["CMH32GX5M2B6000Z30"]["uk_price_gbp"], 631.99)

    def test_siliconpower_uk_shop_mcp_variants_mpn_timings_heights(self):
        """Verify Silicon Power UK Shop MCP multi-variant normalization, MPN selection, heights, and DB seeding."""
        import tempfile
        from scraper.dimensions import enrich_listings_dimensions
        from scraper.models import DIRECT_UK_SUPPLIER_IDS, VENDOR_CONTACTS
        from scraper.mpn_db import enrich_listings_mpn_urls, load_mpn_db
        from scraper.sources import SOURCE_REGISTRY, scrape_siliconpower_uk
        from scraper.timings import enrich_listings_timings

        self.assertIn("siliconpower_uk", DIRECT_UK_SUPPLIER_IDS)
        self.assertIn("siliconpower_uk", VENDOR_CONTACTS)
        self.assertTrue(any(sid == "siliconpower_uk" for sid, *_ in SOURCE_REGISTRY))

        zenith_desc = (
            "<style>.sp{color:#fff}</style>"
            "<p>Part Numbers 32GB: SP032GXLWU60AFDE 64GB: SP064GXLWU60AFDE "
            "CAS Latency CL30-38-38-96 Overclocking Profiles AMD EXPO, Intel XMP 3.0 Dimensions 133.4 x 38.5 x 8.8 mm</p>"
        )
        pulse_desc = (
            "<p>Part Numbers 16GB: SP016GXLWU60FFSJ 32GB: SP032GXLWU60FFDJ "
            "CAS Latency CL36-46-46-86 AMD EXPO, Intel XMP 3.0 Dimensions 133.4 x 31.3 x 5.2 mm</p>"
        )

        def fake_post(url, headers=None, json_body=None, **kwargs):
            q = (json_body or {}).get("params", {}).get("arguments", {}).get("catalog", {}).get("query", "")
            resp = MagicMock()
            resp.status_code = 200
            if q == "DDR5":
                products = [
                    {
                        "title": "Silicon Power Zenith Gaming DDR5 6000MT/s (PC5-48000) CL30 32GB(2x16GB)-64GB(2x32GB) AMD Expo/Intel XMP 3.0 Dual Pack 1.35V Desktop Unbuffered DIMM [Black]",
                        "description": {"plain": zenith_desc},
                        "variants": [
                            {
                                "url": "https://siliconpoweruk.com/products/sp-zenith-black?variant=1&_gsid=xyz",
                                "price": {"amount": 49699, "currency": "GBP"},
                                "availability": {"available": True},
                                "options": [{"name": "Color", "label": "Black"}, {"name": "Memory capacity", "label": "32 GB"}],
                                "seller": {"domain": "1uveqj-yh.myshopify.com", "url": "https://siliconpoweruk.com"},
                            }
                        ],
                    },
                    {
                        "title": "Silicon Power Pulse DDR5 6000MT/s (PC5-48000) CL36 16GB-32GB Single Pack/Dual Pack 1.35V Desktop Unbuffered DIMM",
                        "description": {"plain": pulse_desc},
                        "variants": [
                            {
                                "url": "https://siliconpoweruk.com/products/sp-pulse?variant=2",
                                "price": {"amount": 24699, "currency": "GBP"},
                                "availability": {"available": True},
                                "options": [{"name": "Memory capacity", "label": "16 GB"}],
                                "seller": {"domain": "1uveqj-yh.myshopify.com", "url": "https://siliconpoweruk.com"},
                            }
                        ],
                    },
                    {
                        "title": "Silicon Power Storm RGB DDR5 6000MT/s (PC4 48000) CL36 16GB(2x8GB) Dual Pack 1.35 Desktop Unbuffered DIMM AMD Compatible Only",
                        "description": {"plain": "CAS Latency CL36-46-46-86"},
                        "variants": [
                            {
                                "url": "https://siliconpoweruk.com/products/sp-storm-rgb?variant=3",
                                "price": {"amount": 27699, "currency": "GBP"},
                                "availability": {"available": True},
                                "options": [{"name": "Memory capacity", "label": "16 GB"}],
                                "seller": {"domain": "1uveqj-yh.myshopify.com", "url": "https://siliconpoweruk.com"},
                            }
                        ],
                    },
                ]
            elif q == "DDR5 64GB":
                products = [
                    {
                        "title": "Silicon Power Zenith RGB DDR5 6000MT/s (PC5-48000) CL30 32GB(2x16GB)-64GB(2x32GB) AMD Expo/Intel XMP 3.0 Dual Pack 1.35V Desktop Unbuffered DIMM [White]",
                        "description": {"plain": "Part Numbers White: SP064GXLWU60AFDH CL30-38-38-96"},
                        "variants": [
                            {
                                "url": "https://siliconpoweruk.com/products/sp-zenith-rgb-white?variant=4&_gsid=xyz",
                                "price": {"amount": 99699, "currency": "GBP"},
                                "availability": {"available": True},
                                "options": [{"name": "Capacity", "label": "64GB(2x32GB)"}],
                                "seller": {"domain": "1uveqj-yh.myshopify.com", "url": "https://siliconpoweruk.com"},
                            }
                        ],
                    }
                ]
            else:
                products = []
            resp.json.return_value = {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": {"products": products}}}
            return resp

        amb = []
        with patch("scraper.sources.polite_post", side_effect=fake_post):
            items = scrape_siliconpower_uk(allow_sodimm=False, ambiguous_out=amb)

        self.assertEqual(len(items), 4)
        by_kit = {(it.kit_config, it.mpn): it for it in items}
        z32 = by_kit[("2x16GB", "SP032GXLWU60AFDE")]
        self.assertEqual(z32.price_gbp, 496.99)
        self.assertEqual(z32.timings, "30-38-38-96")
        self.assertEqual(z32.profile, "EXPO + XMP")
        self.assertEqual(z32.url, "https://siliconpoweruk.com/products/sp-zenith-black?variant=1")

        p16 = by_kit[("1x16GB", "SP016GXLWU60FFSJ")]
        self.assertEqual(p16.price_gbp, 246.99)
        self.assertEqual(p16.timings, "36-46-46-86")

        z64 = by_kit[("2x32GB", "SP064GXLWU60AFDH")]
        self.assertEqual(z64.price_gbp, 996.99)
        self.assertTrue(z64.rgb)

        storm8 = [it for it in items if it.kit_config == "2x8GB"][0]
        self.assertEqual(storm8.speed_mt, 6000)
        self.assertEqual(storm8.timings, "36-46-46-86")
        self.assertTrue(storm8.rgb)

        with patch("scraper.timings.polite_get", side_effect=AssertionError("Must not scrape siliconpoweruk HTML")):
            enrich_listings_timings(items)
        enrich_listings_dimensions(items, allow_network=False)
        self.assertEqual(p16.height_mm, 31.3)
        self.assertEqual(p16.dimm_series, "XPOWER Pulse")
        self.assertEqual(z32.height_mm, 38.5)
        self.assertEqual(z64.dimm_series, "XPOWER Zenith RGB")
        self.assertEqual(storm8.height_mm, 43.2)

        with tempfile.TemporaryDirectory() as td:
            db_file = Path(td) / "mpn_specs_db.json"
            enrich_listings_mpn_urls(items, allow_network=False, db_path=db_file, timings_cache={})
            persisted = load_mpn_db(db_file)
            self.assertEqual(persisted["entries"]["SP032GXLWU60AFDE"]["source"], "Silicon Power UK")
            self.assertEqual(z32.mfg_url, "https://siliconpoweruk.com/products/sp-zenith-black?variant=1")

    def test_kit_colour_extraction_and_conflict_detection(self):
        """Verify MPN-first heatspreader colour decoding, title fallback, conflict warning, and snapshot backfill."""
        from scraper.dimensions import enrich_listings_dimensions
        from scraper.models import extract_module_color

        # Corsair MPN encodes Black/White and ignores 'Dominator Titanium' model word
        self.assertEqual(
            extract_module_color(
                title="Corsair Dominator Titanium CMP48GX5M2X8000C38 48GB (2x24GB) DDR5 8000",
                mpn="CMP48GX5M2X8000C38",
            ),
            ("Black", "Corsair MPN", None),
        )
        self.assertEqual(
            extract_module_color(
                title="ADATA XPG LANCER BLADE 32GB (2x16GB) DDR5 6000",
                mpn="AX5U6000C3016G-DTLABBK",
            ),
            ("Black", "ADATA MPN", None),
        )
        self.assertEqual(
            extract_module_color(
                title="TeamGroup T-CREATE EXPERT 32GB (2x16GB) DDR5 7200",
                mpn="CTCWD532G7200HC34ADC01",
            ),
            ("White", "TeamGroup MPN", None),
        )
        self.assertEqual(
            extract_module_color(
                title="Crucial Pro OC 32GB (2x16GB) DDR5 6400",
                mpn="CP2K16G64C38U5B",
            ),
            ("Black", "Crucial MPN", None),
        )
        self.assertEqual(
            extract_module_color(
                title="KLEVV FIT V 32GB (2x16GB) DDR5 6000MHz Ceramic White",
                mpn="KD5AGU880-60A300F",
            ),
            ("White", "Klevv MPN", None),
        )

        # Conflict between MPN colour and retailer title triggers colour_warning while preferring MPN colour
        col, src, warn = extract_module_color(
            title="Corsair Vengeance RGB 32GB (2x16GB) DDR5 6000 Black",
            mpn="CMH32GX5M2E6000C36W",
        )
        self.assertEqual(col, "White")
        self.assertEqual(src, "Corsair MPN")
        self.assertIn("Colour conflict:", warn or "")
        self.assertEqual(
            extract_module_color(
                title="Team Group T-Force Vulcan 32GB DDR5 Red",
                mpn="FLRD532G6400HC40BDC01",
            ),
            ("Red", "TeamGroup MPN", None),
        )
        self.assertEqual(
            extract_module_color(
                title="Corsair Vengeance RGB DDR5 Grey",
                mpn="CMH32GX5M2D6000Z38ARI",
            ),
            ("Cool Grey", "Corsair MPN", None),
        )

        cached_dict = {
            "title": "Kingston FURY Beast 32GB (2x16GB) DDR5 6000MT/s CL30",
            "mpn": "KF560C30BBEK2-32",
            "brand": "Kingston",
            "rgb": False,
            "form_factor": "UDIMM",
        }
        enrich_listings_dimensions([cached_dict], allow_network=False)
        self.assertEqual(cached_dict["color"], "Black")
        self.assertEqual(cached_dict["color_source"], "Kingston MPN")

        import server
        api_rows = [
            {"kit_config": "2x16GB", "price_gbp": 110.0, "color": "Black"},
            {"kit_config": "2x16GB", "price_gbp": 120.0, "color": "White"},
            {"kit_config": "2x16GB", "price_gbp": 130.0, "color": "Cool Grey"},
            {"kit_config": "2x16GB", "price_gbp": 140.0, "color": None},
        ]
        filtered_white, *_ = server._apply_query_filters(api_rows, {"kit": ["2x16GB"], "color": ["White"]})
        self.assertEqual([r["price_gbp"] for r in filtered_white], [120.0])
        filtered_grey, *_ = server._apply_query_filters(api_rows, {"kit": ["2x16GB"], "color": ["cool grey"]})
        self.assertEqual([r["price_gbp"] for r in filtered_grey], [130.0])
        filtered_unk, *_ = server._apply_query_filters(api_rows, {"kit": ["2x16GB"], "color": ["__unknown"]})
        self.assertEqual([r["price_gbp"] for r in filtered_unk], [140.0])

    def test_patriot_decoder_heights_colors_and_mpn_db(self):
        """Verify Patriot/Viper MPN decoding, V26 Q3a heights/colours, and MPN DB datasheet lookup."""
        import tempfile
        from scraper.dimensions import enrich_listings_dimensions, resolve_patriot_height
        from scraper.models import decode_patriot_mpn, detect_form_factor, detect_mpn_warning
        from scraper.mpn_db import _extract_patriot_sku_pdf_url, enrich_listings_mpn_urls

        # 1. Newer Patriot/Viper MPN formats (Ultra without leading 'P' or 'C', AMD VV/VVR, CKD, Signature Premium)
        ultra = extract_mpn("Patriot Viper Elite 5 Ultra 32GB (2x16GB) DDR5 6000MHz VEU532G6028K")
        self.assertEqual(ultra, "VEU532G6028K")
        d_ultra = decode_patriot_mpn(ultra)
        self.assertEqual(d_ultra["series_name"], "Viper Elite 5 Ultra")
        self.assertEqual(d_ultra["speed_mt"], 6000)
        self.assertEqual(d_ultra["cas_latency"], 28)
        self.assertEqual(d_ultra["height_mm"], 44.0)
        self.assertEqual(d_ultra["color"], "Black")
        self.assertFalse(d_ultra["is_rgb"])

        sig_w = extract_mpn("Patriot Signature Line Premium 32GB (1x32GB) DDR5 5600MHz PSP532G5602H1W")
        self.assertEqual(sig_w, "PSP532G5602H1W")
        d_sig_w = decode_patriot_mpn(sig_w)
        self.assertEqual(d_sig_w["series_name"], "Signature Line Premium")
        self.assertEqual(d_sig_w["speed_mt"], 5600)
        self.assertEqual(d_sig_w["cas_latency"], 46)
        self.assertEqual(d_sig_w["height_mm"], 37.0)
        self.assertEqual(d_sig_w["color"], "White")
        self.assertEqual(d_sig_w["kit_modules"], 1)

        sig_so = decode_patriot_mpn("PSD516G520081S")
        self.assertEqual(sig_so["form_factor"], "SODIMM")
        self.assertEqual(sig_so["height_mm"], 30.0)
        self.assertEqual(detect_form_factor("Patriot Signature PSD516G520081S 16GB DDR5"), "SODIMM")

        rog = decode_patriot_mpn("VIR532G7032KRG")
        self.assertEqual(rog["series_name"], "Viper Steel 5 Infinite RGB ROG Edition")
        self.assertEqual(rog["height_mm"], 43.0)
        self.assertEqual(rog["color"], "Black")
        self.assertTrue(rog["is_rgb"])

        aurum = decode_patriot_mpn("VXA564G6432K")
        self.assertEqual(aurum["series_name"], "Viper Xtreme 5 Aurum")
        self.assertEqual(aurum["color"], "Gold")
        self.assertEqual(aurum["height_mm"], 44.0)

        # 2. Heights: MPN resolution + UK title fallback ("Premium Signature") + series mismatch warning
        self.assertEqual(
            resolve_patriot_height(title="Patriot Viper Venom 32GB (2x16GB)", mpn="PVV532G600C30K"),
            (43.0, "Viper Venom", "Patriot MPN / Spec", None),
        )
        self.assertEqual(
            resolve_patriot_height(
                title="Patriot Premium Signature 16GB (1x16GB) DDR5 C46 5600MHz",
                brand="Patriot",
            ),
            (37.0, "Signature Line Premium", "Patriot Product Sheet", None),
        )
        self.assertEqual(
            resolve_patriot_height(
                title="Patriot Viper RGB Elite 5 Ultra EXPO/XMP 32GB (2x16GB) DDR5",
                brand="Patriot",
                rgb=True,
            ),
            (44.0, "Viper Elite 5 Ultra RGB", "Patriot Product Sheet", None),
        )
        h_val, _, _, h_warn = resolve_patriot_height(
            title="Patriot Viper Elite 5 32GB (2x16GB) DDR5 6000",
            mpn="PVV532G600C30K",
        )
        self.assertEqual(h_val, 43.0)
        self.assertIn("Series/Height mismatch", h_warn or "")

        # 3. Brand/RGB/Colour/MPN-conflict detection end-to-end
        listing, _ = inspect_listing(
            title="Viper Elite 5 Ultra 32GB (2x16GB) DDR5 6000MT/s",
            retailer="Scan UK",
            source_id="scan",
            price_gbp=109.99,
            url="https://www.scan.co.uk/products/veu532g6028k",
            mpn="VEU532G6028K",
        )
        self.assertIsNotNone(listing)
        self.assertEqual(listing.brand, "Patriot")
        self.assertEqual(listing.cas_latency, 28)
        self.assertEqual(listing.color, "Black")
        self.assertEqual(listing.color_source, "Patriot MPN")
        warn_rgb = detect_mpn_warning(
            title="Patriot Viper Venom 32GB (2x16GB) DDR5 6000MHz",
            mpn="PVVR532G600C30K",
            reported_speed_mt=6000,
            reported_cas=30,
            reported_capacity_gb=32,
        )
        self.assertIn("MPN encodes RGB", warn_rgb or "")

        # 4. Offline MPN DB series PDF fallback + live per-SKU datasheet upgrade with single-fetch cache
        mock_html = (
            '<a href="https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/'
            'PVV_532_G600_C30_K_sku_sheet_52c59031dd.pdf">Sheet 1</a>'
            '<a href="https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/'
            'PVVR_532_G600_C30_K_sku_sheet_2e1a1e0c04.pdf">Sheet 2</a>'
        )
        self.assertEqual(
            _extract_patriot_sku_pdf_url(mock_html, "PVV532G600C30K"),
            "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/PVV_532_G600_C30_K_sku_sheet_52c59031dd.pdf",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "mpn_db.json"
            it1 = {"title": "Patriot Viper Venom 32GB", "mpn": "PVV532G600C30K", "brand": "Patriot", "form_factor": "UDIMM"}
            it2 = {"title": "Patriot Viper Venom RGB 32GB", "mpn": "PVVR532G600C30K", "brand": "Patriot", "form_factor": "UDIMM"}
            enrich_listings_dimensions([it1, it2], allow_network=False)
            self.assertEqual(it1["height_mm"], 43.0)
            self.assertEqual(it1["color"], "Black")

            enrich_listings_mpn_urls([it1, it2], allow_network=False, db_path=db_path, timings_cache={})
            self.assertIn("Product_Sheet_Viper_Venom_V26_Q3a_b76ebb043d.pdf", it1.get("mfg_url", ""))
            self.assertEqual(it1.get("mfg_url_kind"), "series")

            fake_resp = MagicMock(status_code=200, text=mock_html)
            with patch("scraper.mpn_db.polite_get", return_value=fake_resp) as m_get:
                enrich_listings_mpn_urls([it1, it2], allow_network=True, db_path=db_path, timings_cache={})
                self.assertEqual(m_get.call_count, 1)
            self.assertEqual(
                it1.get("mfg_url"),
                "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/PVV_532_G600_C30_K_sku_sheet_52c59031dd.pdf",
            )
            self.assertEqual(
                it2.get("mfg_url"),
                "https://patriot-cms-media.sgp1.cdn.digitaloceanspaces.com/PVVR_532_G600_C30_K_sku_sheet_2e1a1e0c04.pdf",
            )
            self.assertEqual(it1.get("mfg_url_kind"), "datasheet")

    def test_klevv_mpn_decoder_colors_and_product_timings_db(self):
        """Verify KLEVV KD5 decoder, official colour suffixes, HTML ordering parser, and timings enrichment."""
        from scraper.models import decode_klevv_mpn, detect_mpn_warning, extract_module_color
        from scraper.timings import enrich_klevv_db_timings, parse_klevv_product_html

        fit_b = decode_klevv_mpn("KD5AGU880-56K300K")
        self.assertEqual(fit_b["series_name"], "FIT V")
        self.assertEqual(fit_b["capacity_gb"], 16)
        self.assertEqual(fit_b["kit_modules"], 1)
        self.assertEqual(fit_b["speed_mt"], 5600)
        self.assertEqual(fit_b["cas_latency"], 30)
        self.assertEqual(fit_b["color"], "Black")
        self.assertFalse(fit_b["is_rgb"])

        self.assertEqual(
            extract_module_color(title="KLEVV FIT V 32GB (2x16GB) DDR5 5600Mhz CL30", mpn="KD5AGU880-56K300L"),
            ("Black", "Klevv MPN", None),
        )
        self.assertEqual(
            extract_module_color(title="KLEVV CRAS V RGB 32GB (2x16GB) DDR5 6400Mhz CL30", mpn="KD5AGUA80-64B300G"),
            ("Black", "Klevv MPN", None),
        )
        col_bad, _, col_warn_bad = extract_module_color(
            title="KLEVV URBANE V RGB EXPO/XMP 32GB (2x16GB) 6000MHz C28 - Black",
            mpn="KD5AGUA80-60A300J",
        )
        self.assertEqual(col_bad, "White")
        self.assertIn("Colour conflict", col_warn_bad or "")

        sample_html = """
        <table>
          <tr><th>Tested Speed</th><th>Capacity</th><th>Tested Timing</th><th>Product Number</th></tr>
          <tr><td rowspan="2">6000MT/s</td><td>32GB (16GBx2)</td><td>30- 36- 36- 76</td><td>KD5AGUA80- 60A300G</td></tr>
          <tr><td>128GB (64GBx2)</td><td>32- 44- 44- 76</td><td>KD5CGUB80- 60A320J</td></tr>
          <tr><td>5600MT/s</td><td>16GB (16GBx1)</td><td>30-36-36-88</td><td>KD5AGU880- 56K300K</td></tr>
        </table>
        """
        parsed = parse_klevv_product_html(sample_html, default_series="CRAS V RGB")
        self.assertEqual(parsed["KD5AGUA80-60A300G"]["timings"], "30-36-36-76")
        self.assertEqual(parsed["KD5CGUB80-60A320J"]["timings"], "32-44-44-76")
        self.assertEqual(parsed["KD5CGUB80-60A320J"]["kit_config"], "2x64GB")
        self.assertEqual(parsed["KD5AGU880-56K300K"]["timings"], "30-36-36-88")

        # Upgrade CAS-only MPN listings, flag official timing mismatch, and backfill MPN-less Computer Orbit rows
        it_awd = {"title": "KLEVV Cras V RGB 32GB", "mpn": "KD5AGUA80-60A300G", "brand": "Klevv", "kit_config": "2x16GB", "speed_mt": 6000, "cas_latency": 30, "timings": "CL30"}
        it_oc_128w = {"title": "KLEVV CRAS V RGB 128GB", "mpn": "KD5CGUB80-60A320J", "brand": "Klevv", "kit_config": "2x64GB", "speed_mt": 6000, "cas_latency": 32, "timings": "CL32"}
        it_oc_mismatch = {"title": "KLEVV CRAS V RGB 128GB", "mpn": "KD5CGUB80-60A320J", "brand": "Klevv", "kit_config": "2x64GB", "speed_mt": 6000, "cas_latency": 32, "timings": "32-38-38-78", "mpn_warning": None}
        it_co_nompn = {"title": "16GB (1x16GB) DDR5 5600MHz CL30 KLEVV FIT V RAM", "mpn": None, "brand": "Klevv", "kit_config": "1x16GB", "speed_mt": 5600, "cas_latency": 30, "timings": "CL30"}

        enrich_klevv_db_timings([it_awd, it_oc_128w, it_oc_mismatch, it_co_nompn], db=parsed, allow_network=False)
        self.assertEqual(it_awd["timings"], "30-36-36-76")
        self.assertEqual(it_awd["timings_source"], "KLEVV Spec")
        self.assertEqual(it_oc_128w["timings"], "32-44-44-76")
        self.assertIn("Timings conflict", it_oc_mismatch.get("mpn_warning") or "")
        self.assertEqual(it_co_nompn["timings"], "30-36-36-88")

        cas_warn = detect_mpn_warning(
            title="KLEVV URBANE V RGB 32GB (2x16GB) 6000MHz C28 - Black",
            mpn="KD5AGUA80-60A300J",
            reported_speed_mt=6000,
            reported_cas=28,
            reported_capacity_gb=32,
        )
        self.assertIn("CAS conflict", cas_warn or "")

        import tempfile
        import time
        from scraper.mpn_db import enrich_listings_mpn_urls, save_mpn_db

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "mpn_db.json"
            now = time.time()
            save_mpn_db(
                {
                    "version": 1,
                    "entries": {
                        "KD5AGUA80-60A300G": {
                            "mpn": "KD5AGUA80-60A300G",
                            "brand": "Klevv",
                            "mfg_url": "https://www.klevv.com/ken/support/spec",
                            "url_kind": "spec_sheet",
                            "source": "KLEVV Spec Matrix",
                            "status": "verified",
                            "verified_at": now,
                            "checked_at": now,
                        }
                    },
                },
                db_path=db_path,
            )
            enrich_listings_mpn_urls([it_awd, it_co_nompn], allow_network=False, db_path=db_path, timings_cache={})
            self.assertEqual(it_awd.get("mfg_url"), "https://www.klevv.com/ken/products_details/memory/Klevv_CrasVRGB")
            self.assertEqual(it_awd.get("mfg_url_kind"), "product")
            self.assertEqual(it_co_nompn.get("mfg_url"), "https://www.klevv.com/ken/products_details/memory/Klevv_FITV")
            self.assertEqual(it_co_nompn.get("mfg_url_kind"), "product")

    def test_ambiguous_resolutions_notes_and_likely_options(self):
        """Verify needed-info guidance, free-text note resolution, likely option picks, and JSON DB persistence."""
        import copy
        import tempfile
        from scraper.resolutions import (
            apply_resolutions_to_snapshot,
            build_ambiguous_guidance,
            load_resolutions_db,
            parse_resolution_note,
            save_resolution_decision,
        )

        amb_layout = {
            "title": "V-Color Manta XFinity RGB 24GB (1x24GB) DDR5 C30 6000MHz Dual Channel Kit - Black",
            "retailer": "Overclockers UK",
            "source_id": "overclockers",
            "price_gbp": 349.99,
            "url": "https://www.overclockers.co.uk/example-1x24",
            "issue_type": "Missing Module Layout",
            "issue_summary": "States 24GB DDR5 kit without module count",
            "issue_details": "Test details",
            "speed_mt": 6000,
            "mpn": None,
            "brand": "V-Color",
        }
        g_layout = build_ambiguous_guidance(amb_layout)
        self.assertTrue(g_layout["needed_info"])
        self.assertEqual(g_layout["resolution_options"][0]["id"], "use_kit_1x24GB")

        amb_timings = {
            "title": "KLEVV CRAS V RGB 128GB (2x64GB) 6000MHz C32 DDR5 Dual Channel Kit - Black",
            "retailer": "Overclockers UK",
            "source_id": "overclockers",
            "price_gbp": 2699.99,
            "url": "https://www.overclockers.co.uk/example-klevv-128",
            "issue_type": "MPN / Title Mismatch",
            "issue_summary": "Timings conflict: listing states 32-38-38-78 while KLEVV Spec specifies 32-44-44-76.",
            "issue_details": "Test details",
            "speed_mt": 6000,
            "mpn": "KD5CGUB80-60A320G",
            "brand": "Klevv",
        }
        main_klevv = {
            "title": amb_timings["title"],
            "retailer": "Overclockers UK",
            "source_id": "overclockers",
            "price_gbp": 2699.99,
            "url": amb_timings["url"],
            "speed_mt": 6000,
            "capacity_gb": 128,
            "kit_config": "2x64GB",
            "cas_latency": 32,
            "timings": "32-38-38-78",
            "mpn": "KD5CGUB80-60A320G",
            "mpn_warning": amb_timings["issue_summary"],
            "brand": "Klevv",
        }
        g_tim = build_ambiguous_guidance(amb_timings, main_item=main_klevv)
        self.assertIn("32-44-44-76", g_tim["suggested_fix"])
        self.assertNotIn("speed rating", g_tim["suggested_fix"].lower())
        self.assertEqual(g_tim["resolution_options"][0]["id"], "trust_mpn")
        self.assertEqual(g_tim["resolution_options"][0]["overrides"]["timings"], "32-44-44-76")

        # Note parsing: pending when incomplete vs resolved when concrete specs entered
        pending_parse = parse_resolution_note("emailed Overclockers support, waiting on reply", amb_layout)
        self.assertFalse(pending_parse["can_resolve"])
        self.assertEqual(pending_parse["action"], "pending")

        resolved_parse = parse_resolution_note(
            "Vendor confirmed single 1x24GB stick, SKU TMXFCL2460830KWK CL30",
            amb_layout,
        )
        self.assertTrue(resolved_parse["can_resolve"])
        self.assertEqual(resolved_parse["overrides"]["kit_config"], "1x24GB")
        self.assertEqual(resolved_parse["overrides"]["mpn"], "TMXFCL2460830KWK")

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "ambiguous_resolutions.json"
            # 1. Resolve missing-layout entry via free-text note -> promotes to main listings
            res_note = save_resolution_decision(
                source_id="overclockers",
                url=amb_layout["url"],
                amb_item=amb_layout,
                mode="note",
                note_text="Confirmed 1x24GB single module, MPN TMXFCL2460830KWK",
                auto_apply=True,
                db_path=db_path,
            )
            self.assertEqual(res_note["action"], "resolved")

            # 2. Resolve timings conflict via Likely Resolution choice -> updates timings & clears warning
            res_opt = save_resolution_decision(
                source_id="overclockers",
                url=amb_timings["url"],
                amb_item=amb_timings,
                main_item=main_klevv,
                mode="option",
                option_id="trust_mpn",
                db_path=db_path,
            )
            self.assertEqual(res_opt["action"], "resolved")

            listings = [copy.deepcopy(main_klevv)]
            ambs = [copy.deepcopy(amb_layout), copy.deepcopy(amb_timings)]
            apply_resolutions_to_snapshot(listings, ambs, db_path=db_path)

            self.assertEqual(len(listings), 2)
            promoted = next(x for x in listings if x["url"] == amb_layout["url"])
            self.assertEqual(promoted["kit_config"], "1x24GB")
            self.assertEqual(promoted["capacity_gb"], 24)
            self.assertEqual(promoted["mpn"], "TMXFCL2460830KWK")
            self.assertEqual(promoted["resolution_badge"], "Note Resolved")

            updated_klevv = next(x for x in listings if x["url"] == amb_timings["url"])
            self.assertEqual(updated_klevv["timings"], "32-44-44-76")
            self.assertIsNone(updated_klevv["mpn_warning"])
            self.assertEqual(ambs[0]["resolution_status"], "resolved")
            self.assertEqual(ambs[1]["resolution_status"], "resolved")

            # 3. Exclude removes from listings; reset reverts cleanly to pending
            save_resolution_decision(
                source_id="overclockers",
                url=amb_timings["url"],
                amb_item=amb_timings,
                main_item=main_klevv,
                mode="option",
                option_id="exclude",
                db_path=db_path,
            )
            listings2 = [copy.deepcopy(main_klevv)]
            ambs2 = [copy.deepcopy(amb_timings)]
            apply_resolutions_to_snapshot(listings2, ambs2, db_path=db_path)
            self.assertEqual(listings2, [])
            self.assertEqual(ambs2[0]["resolution_status"], "excluded")

            save_resolution_decision(
                source_id="overclockers",
                url=amb_timings["url"],
                amb_item=amb_timings,
                main_item=main_klevv,
                mode="reset",
                db_path=db_path,
            )
            self.assertEqual(len(load_resolutions_db(db_path)["entries"]), 1)

    def test_pcpartsuk_scraper_and_origin_storage_badges(self):
        """Verify PC Parts UK Magento card extraction, Origin Storage OEM/JEDEC badges, and CAS/brand fixes."""
        from unittest.mock import patch
        from scraper.dimensions import enrich_listings_dimensions
        from scraper.sources import SOURCE_REGISTRY, scrape_pcpartsuk

        reg_ids = {sid for sid, *_ in SOURCE_REGISTRY}
        self.assertIn("pcpartsuk", reg_ids)
        self.assertNotIn("amazon_uk", reg_ids)
        self.assertNotIn("hotukdeals", reg_ids)

        page1_html = """
        <html><body>
          <div class="products-grid"><ul>
            <li>
              <form class="product_addtocart_form">
                <a class="product-item-link" href="https://pcpartsuk.co.uk/origin-storage-64gb-ddr5-udimm-2x-32gb-5600mhz-2rx8-non-ecc-ct2k32g56c46u5-os-pcp">
                  Origin Storage 64GB (2x32GB) DDR5 5600MHz Memory CT2K32G56C46U5-OS
                </a>
                <div>Capacity: 64GB Memory type: DDR5 Clock speed: 5600 MHz Format: 288-pin DIMM Configuration: 2 x 32GB</div>
                <span data-price-type="finalPrice" data-price-amount="1106.82"><span class="price">£1,106.82</span></span>
                <button aria-label="Add to Cart">Add to Cart</button>
              </form>
            </li>
            <li>
              <form class="product_addtocart_form">
                <a class="product-item-link" href="https://pcpartsuk.co.uk/kingston-kcp556us8-16-16gb-ddr5-5600-dimm-technology-memory-module-mt-pcp">
                  Kingston KCP556US8-16 16GB DDR5 5600MT/s Desktop PC RAM Module
                </a>
                <div>Capacity: 16GB Memory type: DDR5 Speed: 5600 MT/s Format: 288-pin DIMM Configuration: 1 x 16GB</div>
                <span data-price-type="finalPrice" data-price-amount="287.172"><span class="price">£287.17</span></span>
                <button aria-label="Add to Cart">Add to Cart</button>
              </form>
            </li>
            <li>
              <form class="product_addtocart_form">
                <a class="product-item-link" href="https://pcpartsuk.co.uk/team-group-t-create-expert-128gb-2x64gb-ddr5-6000mt-pcp">
                  Team Group T-CREATE EXPERT 128GB (2x64GB) DDR5 6000MT/s 288-Pin DIMM Memory CTCED5128G6000HC40FDC01
                </a>
                <div>Configuration: 2 x 64GB</div>
                <span data-price-type="finalPrice" data-price-amount="2376.22"><span class="price">£2,376.22</span></span>
                <button aria-label="Add to Cart">Add to Cart</button>
              </form>
            </li>
          </ul></div>
          <div class="pages"><a href="https://pcpartsuk.co.uk/pc-components/memory/pc-ram/ddr5-pc-ram?p=2">Page 2</a></div>
        </body></html>
        """
        page2_html = """
        <html><body>
          <div class="products-grid"><ul>
            <li>
              <form class="product_addtocart_form">
                <a class="product-item-link" href="https://pcpartsuk.co.uk/origin-storage-16gb-1x16gb-ddr5-5600mhz-udimm-m323r2ga3bb0-cqk-pcp">
                  Origin Storage 16GB (1x16GB) DDR5 5600MHz UDIMM Memory M323R2GA3BB0-CQK
                </a>
                <div>Configuration: 1 x 16GB</div>
                <span data-price-type="finalPrice" data-price-amount="243.96"><span class="price">£243.96</span></span>
              </form>
            </li>
          </ul></div>
        </body></html>
        """

        class _MockResp:
            def __init__(self, text):
                self.text = text

        def _fake_fetch(url, timeout=15):
            if "p=2" in url:
                return _MockResp(page2_html)
            return _MockResp(page1_html)

        with patch("scraper.sources._fetch", side_effect=_fake_fetch):
            items = scrape_pcpartsuk(allow_sodimm=False)

        enrich_listings_dimensions(items, allow_network=False)
        self.assertEqual(len(items), 4)

        os64 = next(x for x in items if "CT2K32G56C46U5-OS" in (x.mpn or ""))
        self.assertEqual(os64.retailer, "PC Parts UK")
        self.assertEqual(os64.brand, "Origin Storage")
        self.assertEqual(os64.kit_config, "2x32GB")
        self.assertEqual(os64.speed_mt, 5600)
        self.assertEqual(os64.cas_latency, 46)
        self.assertEqual(os64.profile, "JEDEC")
        self.assertEqual(os64.height_mm, 31.25)
        self.assertEqual(os64.stock_status, "in_stock")
        self.assertIn("Origin Storage OEM", os64.shipping_note or "")

        os16 = next(x for x in items if x.kit_config == "1x16GB" and x.brand == "Origin Storage")
        self.assertEqual(os16.mpn, "M323R2GA3BB0-CQK")
        self.assertEqual(os16.profile, "JEDEC")
        self.assertEqual(os16.height_mm, 31.25)
        self.assertEqual(os16.stock_status, "out_of_stock")

        kcp = next(x for x in items if "KCP556US8-16" in (x.mpn or ""))
        self.assertEqual(kcp.brand, "Kingston")
        self.assertEqual(kcp.kit_config, "1x16GB")
        self.assertEqual(kcp.profile, "JEDEC")
        self.assertEqual(kcp.price_gbp, 287.17)

        tg = next(x for x in items if x.mpn == "CTCED5128G6000HC40FDC01")
        self.assertEqual(tg.brand, "TeamGroup")
        self.assertEqual(tg.cas_latency, 40)
        self.assertEqual(tg.height_mm, 32.0)

    def test_origin_memory_om_mpn_decoder_and_poison_guard(self):
        """Verify continuous 8-segment OM MPN decoding, KVR48/R-DIMM rules, and timings backfill guards."""
        from scraper.models import (
            RamListing,
            build_listing,
            decode_origin_memory_mpn,
            detect_kit_config,
            extract_mpn,
        )
        from scraper.timings import _apply_spec

        om = decode_origin_memory_mpn("OM32G55600U2RX8E11")
        self.assertIsNotNone(om)
        self.assertEqual(om["capacity_gb"], 32)
        self.assertEqual(om["generation"], 5)
        self.assertTrue(om["is_ddr5"])
        self.assertEqual(om["speed_mt"], 5600)
        self.assertEqual(om["form_factor"], "UDIMM")
        self.assertEqual(om["rank_width"], "2RX8")
        self.assertTrue(om["is_ecc"])
        self.assertEqual(om["voltage_v"], 1.1)

        om_so = decode_origin_memory_mpn("OM16G55600SO1RX8NE11")
        self.assertEqual(om_so["form_factor"], "SODIMM")
        self.assertFalse(om_so["is_ecc"])
        self.assertIsNone(detect_kit_config("Origin Storage 16GB (1x16GB) DDR5 OM16G55600SO1RX8NE11", allow_sodimm=False))

        self.assertIsNone(detect_kit_config("Origin Storage 32GB (1x32GB) DDR5 OM32G55600R2RX8E11"))
        self.assertIsNone(detect_kit_config("ADATA Trusta 16GB (1x16GB) DDR5 R-DIMM 6400MHz"))

        self.assertEqual(extract_mpn("Origin Storage OM16G55600U1RX8NE11"), "OM16G55600U1RX8NE11")
        self.assertEqual(extract_mpn("Origin Storage KVR48U40BS8-16-OS"), "KVR48U40BS8-16-OS")
        self.assertEqual(extract_mpn("Origin Storage SP016GBLVU560F0-OS"), "SP016GBLVU560F0-OS")
        self.assertEqual(extract_mpn("Origin Storage 905R5AA-OS"), "905R5AA-OS")

        om_item = build_listing(
            title="Origin Storage 16GB (1x16GB) DDR5 5600MHz UDIMM Memory OM16G55600U1RX8NE11",
            retailer="PC Parts UK",
            source_id="pcpartsuk",
            price_gbp=258.31,
            url="https://pcpartsuk.co.uk/origin-storage-om16g55600u1rx8ne11-pcp",
        )
        self.assertIsNotNone(om_item)
        self.assertEqual(om_item.mpn, "OM16G55600U1RX8NE11")
        self.assertEqual(om_item.brand, "Origin Storage")
        self.assertEqual(om_item.profile, "JEDEC")

        # Ensure unrelated retail MPN from a related-product carousel cannot overwrite Origin Storage
        no_mpn_origin = RamListing(
            title="Origin Storage 16GB (1x16GB) DDR5 5600MHz UDIMM Memory",
            retailer="PC Parts UK",
            source_id="pcpartsuk",
            price_gbp=243.96,
            url="https://pcpartsuk.co.uk/example-origin",
            speed_mt=5600,
            capacity_gb=16,
            kit_config="1x16GB",
            brand="Origin Storage",
        )
        _apply_spec(no_mpn_origin, {"mpn": "KF552C40BB-16", "cas_latency": 40})
        self.assertIsNone(no_mpn_origin.mpn)

    def test_biwin_origin_code_mapping_heights_and_urls(self):
        """Verify Origin Code / MEM-BWN mapping to Biwin, module heights, Silver MPN colour, and biwintech URLs."""
        import tempfile
        from scraper.dimensions import enrich_listings_dimensions
        from scraper.models import build_listing
        from scraper.mpn_db import enrich_listings_mpn_urls

        ocuk_vortex = build_listing(
            title="Origin Code Vortex RGB EXPO 48GB (2x24GB) 6000MHz C26 DDR5 Dual Channel Kit",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=749.99,
            url="https://www.overclockers.co.uk/origin-code-vortex-rgb-expo-48gb-2x24gb-6000mhz-c26-ddr5-dual-channel-kit/MEM-BWN-07190.html",
            extra_text="SKU MEM-BWN-07190 MPN OCL602648D-VS",
        )
        self.assertIsNotNone(ocuk_vortex)
        self.assertEqual(ocuk_vortex.brand, "Biwin")
        self.assertEqual(ocuk_vortex.mpn, "OCL602648D-VS")
        self.assertEqual(ocuk_vortex.color, "Silver")

        dw100 = build_listing(
            title="Biwin Black Opal DW100 RGB 32GB (2x16GB) DDR5 6000MHz CL30",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=399.99,
            url="https://www.overclockers.co.uk/dw100-example",
        )
        self.assertIsNotNone(dw100)
        self.assertEqual(dw100.brand, "Biwin")

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "mpn_db.json"
            enrich_listings_dimensions([ocuk_vortex, dw100], allow_network=False)
            enrich_listings_mpn_urls([ocuk_vortex, dw100], [], allow_network=False, db_path=db_path)

        self.assertEqual(ocuk_vortex.height_mm, 47.3)
        self.assertEqual(ocuk_vortex.dimm_series, "Origin Code Vortex RGB")
        self.assertEqual(ocuk_vortex.mfg_url, "https://www.biwintech.com/product-category/memory/")

        self.assertEqual(dw100.height_mm, 50.2)
        self.assertEqual(dw100.mfg_url, "https://www.biwintech.com/product/black-opal-dw100-ddr5-rgb-memory/")

    def test_detect_form_factor_sodimm_and_csodimm_mpns(self):
        """Verify SODIMM, CSODIMM, and laptop-specific MPN families classify cleanly as SODIMM."""
        from scraper.models import detect_form_factor

        self.assertEqual(detect_form_factor("Kingston Fury Impact 16GB KF564S38IB-16"), "SODIMM")
        self.assertEqual(detect_form_factor("Kingston ValueRAM 16GB KVR56S46BS8-16"), "SODIMM")
        self.assertEqual(detect_form_factor("Corsair Vengeance 32GB CMSX32GX5M2A5600C48"), "SODIMM")
        self.assertEqual(detect_form_factor("Crucial 64GB DDR5-5600 CT2K32G56C46S5"), "SODIMM")
        self.assertEqual(detect_form_factor("G.Skill Ripjaws 64GB F5-5600S4040A32GX2-RS"), "SODIMM")
        self.assertEqual(detect_form_factor("SK Hynix 16GB DDR5 CSODIMM HMCG78AHBVA"), "SODIMM")
        self.assertEqual(detect_form_factor("Origin Storage OM16G55600SO1RX8NE11"), "SODIMM")

        self.assertEqual(detect_form_factor("Origin Storage OM32G55600U2RX8E11"), "UDIMM")
        self.assertEqual(detect_form_factor("Kingston Fury Beast 32GB KF560C30BBEK2-32"), "UDIMM")
        self.assertEqual(detect_form_factor("Corsair Vengeance RGB 32GB CMH32GX5M2B6000Z30"), "UDIMM")

    def test_adata_xpg_mpn_decoder_heights_and_warnings(self):
        """Verify ADATA Premier & XPG 7-segment DDR5 MPN decoding, heights, colours, and conflict warnings."""
        from scraper.dimensions import enrich_listings_dimensions
        from scraper.models import build_listing, decode_adata_mpn, extract_mpn

        # Prompt reference example
        blade_rgb = decode_adata_mpn("AX5U6000C3616G-DTLABRBK")
        self.assertIsNotNone(blade_rgb)
        self.assertEqual(blade_rgb["brand"], "ADATA XPG")
        self.assertEqual(blade_rgb["form_factor"], "UDIMM")
        self.assertEqual(blade_rgb["speed_mt"], 6000)
        self.assertEqual(blade_rgb["cas_latency"], 36)
        self.assertEqual(blade_rgb["kit_modules"], 2)
        self.assertEqual(blade_rgb["capacity_gb"], 32)
        self.assertEqual(blade_rgb["series_name"], "XPG Lancer Blade RGB")
        self.assertTrue(blade_rgb["is_rgb"])
        self.assertEqual(blade_rgb["height_mm"], 40.0)
        self.assertEqual(blade_rgb["color"], "Black")

        # Non-RGB low-profile Single Tray Lancer Blade
        blade_lp = decode_adata_mpn("AX5U4800C4016G-SLABBK")
        self.assertIsNotNone(blade_lp)
        self.assertEqual(blade_lp["kit_modules"], 1)
        self.assertEqual(blade_lp["capacity_gb"], 16)
        self.assertFalse(blade_lp["is_rgb"])
        self.assertEqual(blade_lp["height_mm"], 33.8)

        # Dual Colorbox Lancer Neon RGB Space Grey -> Silver
        neon = decode_adata_mpn("AX5U6400C3216G-DCLANRSG")
        self.assertIsNotNone(neon)
        self.assertEqual(neon["kit_modules"], 2)
        self.assertEqual(neon["capacity_gb"], 32)
        self.assertEqual(neon["series_name"], "XPG Lancer Neon RGB")
        self.assertTrue(neon["is_rgb"])
        self.assertEqual(neon["height_mm"], 45.18)
        self.assertEqual(neon["color"], "Silver")

        # ADATA Premier SODIMM & VLP UDIMM MPN extraction + decoding
        self.assertEqual(extract_mpn("ADATA Premier AD5S560016G-S 16GB"), "AD5S560016G-S")
        self.assertEqual(extract_mpn("ADATA Premier AD5VU560016G-B 16GB"), "AD5VU560016G-B")
        prem_so = decode_adata_mpn("AD5S560016G-S")
        self.assertIsNotNone(prem_so)
        self.assertEqual(prem_so["brand"], "ADATA")
        self.assertEqual(prem_so["form_factor"], "SODIMM")
        self.assertEqual(prem_so["cas_latency"], 46)
        self.assertEqual(prem_so["kit_modules"], 1)
        self.assertEqual(prem_so["capacity_gb"], 16)

        # End-to-end build + height/CAS/colour backfill
        premier = build_listing(
            title="ADATA Premier AD5U560016G-S 16GB (1 x 16GB) 5600MHz DDR5 Desktop",
            retailer="PC Parts UK",
            source_id="pcpartsuk",
            price_gbp=149.99,
            url="https://example.co.uk/ad5u560016g-s",
        )
        novakey = build_listing(
            title="ADATA XPG NOVAKEY RGB EXPO/XMP 32GB (2x16GB) DDR5 C30 6000MHz AX5U6000C3016G-DCNKRBK",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=349.99,
            url="https://example.co.uk/dcnkrbk",
        )
        self.assertIsNotNone(premier)
        self.assertEqual(premier.cas_latency, 46)
        self.assertIsNotNone(novakey)
        enrich_listings_dimensions([premier, novakey], allow_network=False)
        self.assertEqual(premier.height_mm, 31.25)
        self.assertEqual(premier.dimm_series, "ADATA Premier")
        self.assertEqual(novakey.height_mm, 45.5)
        self.assertEqual(novakey.dimm_series, "XPG NovaKey RGB")
        self.assertEqual(novakey.color, "Black")

        # Retailer CAS mismatch caught via MPN CAS extraction
        cas_bad, amb = inspect_listing(
            title="ADATA XPG LANCER BLADE RGB 16GB (2x8GB) DDR5 5600MHz CL36 AX5U5600C468G-DTLABRBK",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=189.99,
            url="https://example.co.uk/cas-conflict",
        )
        self.assertIsNotNone(cas_bad)
        self.assertIsNotNone(amb)
        self.assertIn("CAS conflict: MPN encodes CL46", cas_bad.mpn_warning or "")

    def test_xpg_datasheets_pdf_timings_and_mpn_urls(self):
        """Verify XPG single Colorbox (-C), Armax Awaken (-CAKR/-DCAKR), PDF timing tables, and datasheet URLs."""
        import tempfile
        from scraper.models import RamListing, decode_adata_mpn
        from scraper.mpn_db import enrich_listings_mpn_urls
        from scraper.timings import enrich_xpg_db_timings, parse_xpg_datasheet_pdf_text

        single_lancer = decode_adata_mpn("AX5U6000C3016G-CLABK")
        self.assertIsNotNone(single_lancer)
        self.assertEqual(single_lancer["kit_modules"], 1)
        self.assertEqual(single_lancer["capacity_gb"], 16)
        self.assertEqual(single_lancer["series_name"], "XPG Lancer")
        self.assertEqual(single_lancer["color"], "Black")

        awaken_single = decode_adata_mpn("AX5U5600C4616G-CAKRBK")
        awaken_dual = decode_adata_mpn("AX5U5600C4616G-DCAKRBK")
        self.assertIsNotNone(awaken_single)
        self.assertIsNotNone(awaken_dual)
        self.assertEqual(awaken_single["kit_modules"], 1)
        self.assertEqual(awaken_dual["kit_modules"], 2)
        self.assertEqual(awaken_dual["capacity_gb"], 32)
        self.assertEqual(awaken_dual["series_name"], "XPG Armax Awaken RGB")
        self.assertEqual(awaken_dual["height_mm"], 45.1)
        self.assertTrue(awaken_dual["is_rgb"])

        sample_pdf_text = (
            "6000MT/s 16GB CL 30-40-40 1.4V AX5U6000C3016G-DTLABRBK 4711085944870\n"
            "5600MT/s 16GB CL 46-45-45 1.1V AX5U5600C4616G SLARBBK 4711085945440\n"
            "6000 16GB 30-40-40 1.4V AX5U6000C3016G-DCNKRBK 4711658156082\n"
        )
        parsed = parse_xpg_datasheet_pdf_text(sample_pdf_text)
        self.assertIn("AX5U6000C3016G-DTLABRBK", parsed)
        self.assertEqual(parsed["AX5U6000C3016G-DTLABRBK"]["timings"], "30-40-40")
        self.assertIn("AX5U5600C4616G-SLARBBK", parsed)
        self.assertEqual(parsed["AX5U5600C4616G-SLARBBK"]["timings"], "46-45-45")

        item = RamListing(
            title="XPG Lancer Blade RGB 32GB (2x16GB) DDR5 6000MHz",
            retailer="Overclockers UK",
            source_id="overclockers",
            price_gbp=289.99,
            url="https://example.co.uk/blade-rgb",
            speed_mt=6000,
            capacity_gb=32,
            kit_config="2x16GB",
            cas_latency=30,
            timings="CL30",
            mpn="AX5U6000C3016G-DTLABRBK",
            brand="ADATA XPG",
        )
        enrich_xpg_db_timings([item], db=parsed, allow_network=False)
        self.assertEqual(item.timings, "30-40-40")
        self.assertEqual(item.timings_source, "XPG Datasheet")

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "mpn_db.json"
            enrich_listings_mpn_urls([item], [], allow_network=False, db_path=db_path)
        self.assertEqual(item.url_kind if hasattr(item, "url_kind") else item.mfg_url_kind, "datasheet")
        self.assertEqual(
            item.mfg_url,
            "https://assets.adata.com/storage/downloadfile/datasheet_xpg_lancer_blade_rgb_ddr5_memory_20261120.pdf",
        )

    def test_ambiguous_color_verification_and_report_rendering(self):
        """Verify MPN-vs-description colour verification (match, mismatch, unclear) and report output."""
        from scraper.resolutions import (
            analyze_ambiguous_color_match,
            apply_resolutions_to_snapshot,
            render_ambiguous_report_markdown,
        )

        # 1. Mismatch: KLEVV White MPN vs Black title
        klevv_amb = {
            "source_id": "overclockers",
            "retailer": "Overclockers UK",
            "title": "KLEVV URBANE V RGB EXPO/XMP 32GB (2x16GB) 6000MHz C28 DDR5 Dual Channel Kit - Black",
            "mpn": "KD5AGUA80-60A300J",
            "url": "https://www.overclockers.co.uk/klevv-urbane-conflict",
            "price_gbp": 428.99,
            "issue_type": "MPN / Title Mismatch",
            "issue_summary": "CAS conflict: MPN encodes CL30 while listing/timings state CL28.",
            "issue_details": "Title states 'KLEVV URBANE V RGB ... - Black' alongside MPN 'KD5AGUA80-60A300J'.",
        }
        # 2. Mismatch: Corsair Black MPN vs Pink title
        pink_amb = {
            "source_id": "corsair_uk",
            "retailer": "Corsair UK",
            "title": "VENGEANCE® RGB RS 32GB (2 x 16GB) DDR5 6000MT/s - PINK",
            "mpn": "CMH64GX5M2B6000C40",
            "url": "https://www.corsair.com/uk/en/p/memory/example-pink",
            "price_gbp": 586.99,
            "issue_type": "MPN / Title Mismatch",
            "issue_summary": "Capacity conflict: MPN encodes 64GB while listing states 32GB.",
            "issue_details": "Title states '... - PINK' alongside backfilled MPN 'CMH64GX5M2B6000C40'.",
        }
        # 3. Unclear: MPN colour White, description omits colour
        unclear_amb = {
            "source_id": "memoryc",
            "retailer": "MemoryC UK",
            "title": "Team Group T-FORCE DELTA RGB FF4D532G7200HC34ADC01 32GB (2x16GB) DDR5 7200 MHz",
            "mpn": "FF4D532G7200HC34ADC01",
            "url": "https://www.memoryc.com/example-delta",
            "price_gbp": 618.06,
            "issue_type": "MPN / Title Mismatch",
            "issue_summary": "Timings conflict",
            "issue_details": "Title omits colour.",
        }
        # 4. Match: V-Color Black MPN vs Black title
        match_amb = {
            "source_id": "overclockers",
            "retailer": "Overclockers UK",
            "title": "V-Color Manta XSky RGB EXPO 32GB (2x16GB) DDR5 C36 6000MHz - Black",
            "mpn": "TMXSAL1660836KWK",
            "url": "https://www.overclockers.co.uk/example-xsky-black",
            "price_gbp": 398.99,
            "issue_type": "MPN / Title Mismatch",
            "issue_summary": "Timings conflict",
            "issue_details": "Black kit",
        }

        self.assertEqual(analyze_ambiguous_color_match(klevv_amb)["status"], "mismatch")
        c_pink = analyze_ambiguous_color_match(pink_amb)
        self.assertEqual(c_pink["status"], "mismatch")
        self.assertEqual(c_pink["mpn_color"], "Black")
        self.assertEqual(c_pink["desc_color"], "Pink")
        self.assertEqual(analyze_ambiguous_color_match(unclear_amb)["status"], "unclear")
        self.assertEqual(analyze_ambiguous_color_match(match_amb)["status"], "match")

        ambs = [klevv_amb, pink_amb, unclear_amb, match_amb]
        apply_resolutions_to_snapshot([], ambs, db={"version": 1, "entries": {}})
        self.assertEqual(klevv_amb["color_check_status"], "mismatch")
        self.assertTrue(any("colour" in n.lower() for n in klevv_amb["needed_info"]))
        self.assertEqual(unclear_amb["color_check_status"], "unclear")

        md = render_ambiguous_report_markdown(
            "Test Ambiguous Report",
            ambs,
            main_by_key={},
            scanned_at="2026-12-25T11:30:00Z",
        )
        self.assertIn("By Colour Check", md)
        self.assertIn("Mismatch", md)
        self.assertIn("Unclear", md)
        self.assertIn("Colour check (`MISMATCH`)", md.replace("Check (`MISMATCH`)", "check (`MISMATCH`)"))
        self.assertIn("Colour Check (`UNCLEAR`)", md)

    def test_corsair_pink_sku_jsonld_labeled_and_url_mpn_extraction(self):
        """Verify Corsair Pink 'P' suffix, SKU:/JSON-LD/URL MPN extraction, and slug cleanup."""
        from unittest.mock import MagicMock, patch
        from scraper.models import (
            RamListing,
            decode_corsair_mpn,
            extract_labeled_mpn,
            extract_module_color,
            extract_mpn_from_url,
        )
        from scraper.sources import _extract_computerorbit_structured_tokens, scrape_corsair_uk
        from scraper.timings import _lookup_retailer_product_page

        # 1. Corsair 'P' suffix decodes to Pink (not Cool Grey fallback)
        pink = decode_corsair_mpn("CMG32GX5M2D6000Z38P")
        self.assertIsNotNone(pink)
        self.assertEqual(pink["series_name"], "Vengeance RGB RS")
        self.assertEqual(pink["capacity_gb"], 32)
        self.assertEqual(pink["cas_latency"], 38)
        self.assertEqual(pink["color_code"], "P")
        self.assertEqual(pink["color"], "Pink")
        self.assertTrue(pink["is_rgb"])

        col, col_src, col_warn = extract_module_color(
            title="VENGEANCE® RGB RS 32GB (2 x 16GB) DDR5 DRAM Up To 6000MT/s CL38 AMD EXPO & Intel XMP Memory Kit - PINK",
            mpn="CMG32GX5M2D6000Z38P",
            brand="Corsair",
        )
        self.assertEqual(col, "Pink")
        self.assertEqual(col_src, "Corsair MPN")
        self.assertIsNone(col_warn)

        # 2. Labeled SKU:/MPN: extraction ignores internal retailer codes and beats unrelated page text
        self.assertEqual(
            extract_labeled_mpn("Promo CMH64GX5M2B6000C40 ... SKU: CMG32GX5M2D6000Z38P"),
            "CMG32GX5M2D6000Z38P",
        )
        self.assertEqual(
            extract_labeled_mpn("SKU: LN154321 | Mfr Part #: KF560C36BBEK2-32"),
            "KF560C36BBEK2-32",
        )
        self.assertIsNone(extract_labeled_mpn("SKU: MEM-CRS-01234"))

        # 3. URL MPN extraction handles Corsair /p/memory/<sku>, TeamGroup, ADATA, and Origin Storage cleanly
        corsair_pink_url = (
            "https://www.corsair.com/uk/en/p/memory/cmg32gx5m2d6000z38p/"
            "vengeance-rgb-rs-32gb-2-x-16gb-ddr5-dram-up-to-6000mt-s-cl38-amd-expo-&-intel-xmp-memory-kit-pink-cmg32gx5m2d6000z38p"
        )
        self.assertEqual(extract_mpn_from_url(corsair_pink_url), "CMG32GX5M2D6000Z38P")
        self.assertEqual(
            extract_mpn_from_url("https://pcpartsuk.co.uk/team-group-create-expert-48gb-ddr5-6400mhz-kit-ctced548g6400hc32adc01-memory-module-pcp"),
            "CTCED548G6400HC32ADC01",
        )
        self.assertEqual(
            extract_mpn_from_url("https://www.box.co.uk/ad5u560032g-s-adata-premier-ram-ddr5-desktop-memory"),
            "AD5U560032G-S",
        )
        self.assertEqual(
            extract_mpn_from_url("https://pcpartsuk.co.uk/origin-storage-64gb-ddr5-udimm-2x-32gb-5600mhz-2rx8-non-ecc-ct2k32g56c46u5-os-pcp"),
            "CT2K32G56C46U5-OS",
        )
        self.assertIsNone(
            extract_mpn_from_url("https://pcpartsuk.co.uk/origin-storage-32gb-ddr5-5600mhz-2rx8-non-ecc-905r7aa-os-pcp")
        )

        # 4. Product-page backfill prefers JSON-LD Product sku & SKU: label over unrelated <main> text
        fake_pdp_html = """
        <html><head>
          <script type="application/ld+json">
            {"@context":"https://schema.org","@type":"Product","name":"VENGEANCE RGB RS 32GB PINK","sku":"CMG32GX5M2D6000Z38P"}
          </script>
        </head><body><main>
          <div class="banner">Compare with CMH64GX5M2B6000C40</div>
          <div class="spec">SKU: CMG32GX5M2D6000Z38P | Latency: 38-48-48-96</div>
        </main></body></html>
        """
        dummy_resp = MagicMock(status_code=200, text=fake_pdp_html)
        item = RamListing(
            title="VENGEANCE RGB RS 32GB (2 x 16GB) DDR5 6000MT/s CL38 - PINK",
            retailer="Corsair UK",
            source_id="corsair_uk",
            price_gbp=586.99,
            url=corsair_pink_url,
            speed_mt=6000,
            capacity_gb=32,
            kit_config="2x16GB",
            cas_latency=38,
            mpn=None,
            brand="Corsair",
        )
        with patch("scraper.timings.polite_get", return_value=dummy_resp):
            spec = _lookup_retailer_product_page(item)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["mpn"], "CMG32GX5M2D6000Z38P")
        self.assertEqual(spec["timings"], "38-48-48-96")

        # Without JSON-LD, explicit SKU: label still beats earlier unrelated CMH64... text
        fake_pdp_no_ld = """
        <html><body><main>
          <div class="banner">Also see CMH64GX5M2B6000C40</div>
          <div class="spec">SKU: CMG32GX5M2D6000Z38P | 38-48-48-96</div>
        </main></body></html>
        """
        with patch("scraper.timings.polite_get", return_value=MagicMock(status_code=200, text=fake_pdp_no_ld)):
            spec2 = _lookup_retailer_product_page(item)
        self.assertEqual(spec2["mpn"], "CMG32GX5M2D6000Z38P")

        # 5. scrape_corsair_uk falls back to prod_url SKU when ItemList JSON-LD omits sku/mpn
        cat_html = f"""
        <html><head><script type="application/ld+json">
        {{
          "@type": "ItemList",
          "itemListElement": [{{
            "@type": "ListItem",
            "item": {{
              "@type": "Product",
              "name": "VENGEANCE® RGB RS 32GB (2 x 16GB) DDR5 DRAM Up To 6000MT/s CL38 AMD EXPO & Intel XMP Memory Kit - PINK",
              "url": "{corsair_pink_url}",
              "offers": {{"price": "586.99", "availability": "https://schema.org/InStock"}}
            }}
          }}]
        }}
        </script></head><body></body></html>
        """
        with patch(
            "scraper.sources._fetch_many",
            return_value={"https://www.corsair.com/uk/en/c/memory/ddr5-ram": MagicMock(text=cat_html)},
        ):
            listings = scrape_corsair_uk()
        self.assertEqual(len(listings), 1)
        self.assertEqual(listings[0].mpn, "CMG32GX5M2D6000Z38P")
        self.assertEqual(listings[0].cas_latency, 38)
        self.assertEqual(listings[0].color, "Pink")
        self.assertEqual(listings[0].color_source, "Corsair MPN")
        self.assertIsNone(listings[0].mpn_warning)

        # 6. Computer Orbit Shop MCP uses variant sku_hint
        co_mpn, _ = _extract_computerorbit_structured_tokens(
            "Corsair Vengeance RGB RS 32GB (2x16GB) 6000MHz CL38 DDR5 Pink",
            "<p>Great DDR5 kit</p>",
            [],
            sku_hint="CMG32GX5M2D6000Z38P",
        )
        self.assertEqual(co_mpn, "CMG32GX5M2D6000Z38P")


    def test_backtotheoffice_graphql_scraper_and_ecc_filtering(self):
        """Verify Back to the Office Storefront GraphQL pagination, ECC/server filtering, Icepim specs, and MPN selection."""
        import json as _json
        from types import SimpleNamespace
        from unittest.mock import patch
        import requests as _req
        from scraper.models import DIRECT_UK_SUPPLIER_IDS
        from scraper.sources import SOURCE_REGISTRY, scrape_backtotheoffice

        self.assertIn("backtotheoffice", DIRECT_UK_SUPPLIER_IDS)
        self.assertTrue(any(sid == "backtotheoffice" for sid, _, _, _ in SOURCE_REGISTRY))

        page1 = {
            "data": {
                "collection": {
                    "products": {
                        "pageInfo": {"hasNextPage": True, "endCursor": "cur-1"},
                        "edges": [
                            {
                                "node": {
                                    "title": "XPG LANCER BLADE memory module 64 GB 2 x 32 GB DDR5 ECC",
                                    "handle": "xpg-lancer-blade-64gb-ddr5",
                                    "vendor": "XPG",
                                    "availableForSale": True,
                                    "tags": ["Component for___PC", "ECC___Yes", "Memory form factor___288-pin DIMM"],
                                    "descriptionHtml": (
                                        '<div id="icepim-bulletpoints"><ul><li>Intel Extreme Memory Profile (XMP) 3.0</li></ul></div>'
                                        '<div id="icepim-attributes"><table><tbody>'
                                        "<tr><td>Component for</td><td>PC</td></tr>"
                                        "<tr><td>Memory clock speed</td><td>6000 MHz</td></tr>"
                                        "<tr><td>CAS latency</td><td>30</td></tr>"
                                        "<tr><td>Buffered memory type</td><td>Unregistered (unbuffered)</td></tr>"
                                        "<tr><td>ECC</td><td>Yes</td></tr>"
                                        "</tbody></table></div>"
                                    ),
                                    "featuredImage": {"url": "https://cdn.shopify.com/xpg-64.jpg"},
                                    "variants": {
                                        "edges": [
                                            {
                                                "node": {
                                                    "id": "gid://shopify/ProductVariant/101",
                                                    "sku": "AX5U6000C3032G-DTLABBK",
                                                    "title": "Default Title",
                                                    "availableForSale": True,
                                                    "price": {"amount": "1128.99", "currencyCode": "GBP"},
                                                    "compareAtPrice": {"amount": "1249.99", "currencyCode": "GBP"},
                                                }
                                            }
                                        ]
                                    },
                                }
                            },
                            {
                                "node": {
                                    "title": "Team Group T-CREATE EXPERT CTCED548G6400HC32ADC01 memory module 48 GB 2 x 24 GB DDR5",
                                    "handle": "teamgroup-tcreate-48gb",
                                    "vendor": "Team Group",
                                    "availableForSale": True,
                                    "tags": ["Component for___PC", "ECC___No", "Memory form factor___288-pin DIMM"],
                                    "descriptionHtml": (
                                        '<div id="icepim-bulletpoints"><ul><li>Intel XMP 3.0</li><li>AMD EXPO</li></ul></div>'
                                        '<div id="icepim-attributes"><table><tbody>'
                                        "<tr><td>Memory clock speed</td><td>6400 MHz</td></tr>"
                                        "<tr><td>CAS latency</td><td>32</td></tr>"
                                        "<tr><td>Product colour</td><td>Black</td></tr>"
                                        "</tbody></table></div>"
                                    ),
                                    "featuredImage": None,
                                    "variants": {
                                        "edges": [
                                            {
                                                "node": {
                                                    "id": "gid://shopify/ProductVariant/102",
                                                    "sku": "CTCED548G64C32A",
                                                    "title": "Default Title",
                                                    "availableForSale": True,
                                                    "price": {"amount": "648.99", "currencyCode": "GBP"},
                                                    "compareAtPrice": None,
                                                }
                                            }
                                        ]
                                    },
                                }
                            },
                            {
                                "node": {
                                    "title": "Kingston Technology KSM56R46BS8-16HA memory module 16 GB 1 x 16 GB DDR5 5600 MT/s",
                                    "handle": "kingston-ksm-rdimm",
                                    "vendor": "Kingston Technology",
                                    "availableForSale": True,
                                    "tags": ["Component for___PC/Server", "ECC___No", "Memory form factor___288-pin DIMM"],
                                    "descriptionHtml": (
                                        '<div id="icepim-attributes"><table><tbody>'
                                        "<tr><td>Buffered memory type</td><td>Registered (buffered)</td></tr>"
                                        "<tr><td>Module configuration</td><td>2048M x 80</td></tr>"
                                        "</tbody></table></div>"
                                    ),
                                    "featuredImage": None,
                                    "variants": {
                                        "edges": [
                                            {
                                                "node": {
                                                    "id": "gid://shopify/ProductVariant/103",
                                                    "sku": "KSM56R46BS8-16HA",
                                                    "title": "Default Title",
                                                    "availableForSale": True,
                                                    "price": {"amount": "723.99", "currencyCode": "GBP"},
                                                    "compareAtPrice": None,
                                                }
                                            }
                                        ]
                                    },
                                }
                            },
                            {
                                "node": {
                                    "title": "Origin Storage 32GB DDR5 4800MHz RDIMM 2Rx8 ECC 1.1V",
                                    "handle": "origin-rdimm-server",
                                    "vendor": "Origin Storage",
                                    "availableForSale": True,
                                    "tags": ["Component for___Server", "ECC___Yes"],
                                    "descriptionHtml": "",
                                    "featuredImage": None,
                                    "variants": {
                                        "edges": [
                                            {
                                                "node": {
                                                    "id": "gid://shopify/ProductVariant/104",
                                                    "sku": "OM32G54800R2RX8E11",
                                                    "title": "Default Title",
                                                    "availableForSale": True,
                                                    "price": {"amount": "599.99", "currencyCode": "GBP"},
                                                    "compareAtPrice": None,
                                                }
                                            }
                                        ]
                                    },
                                }
                            },
                        ],
                    }
                }
            }
        }

        page2 = {
            "data": {
                "collection": {
                    "products": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "edges": [
                            {
                                "node": {
                                    "title": "Origin Storage 32GB (2x 16GB) DDR5 5600MHz SODIMM 1Rx8 Non-ECC 1.1V",
                                    "handle": "origin-sodimm-2x16",
                                    "vendor": "Origin Storage",
                                    "availableForSale": False,
                                    "tags": ["Component for___Laptop", "ECC___No", "Memory form factor___262-pin SO-DIMM"],
                                    "descriptionHtml": (
                                        '<div id="icepim-attributes"><table><tbody>'
                                        "<tr><td>Buffered memory type</td><td>Unregistered (unbuffered)</td></tr>"
                                        "</tbody></table></div>"
                                    ),
                                    "featuredImage": None,
                                    "variants": {
                                        "edges": [
                                            {
                                                "node": {
                                                    "id": "gid://shopify/ProductVariant/201",
                                                    "sku": "KVR56S46BS8K2-32-OS",
                                                    "title": "Default Title",
                                                    "availableForSale": False,
                                                    "price": {"amount": "460.99", "currencyCode": "GBP"},
                                                    "compareAtPrice": None,
                                                }
                                            }
                                        ]
                                    },
                                }
                            },
                            {
                                "node": {
                                    "title": "Origin Storage 8GB DDR5 5600MHz SODIMM 1Rx16 Non-ECC 1.1V BULK",
                                    "handle": "origin-bulk-tray",
                                    "vendor": "Origin Storage",
                                    "availableForSale": True,
                                    "tags": ["Component for___Laptop", "ECC___No"],
                                    "descriptionHtml": "",
                                    "featuredImage": None,
                                    "variants": {
                                        "edges": [
                                            {
                                                "node": {
                                                    "id": "gid://shopify/ProductVariant/202",
                                                    "sku": "KVR48S40BS6-8BK-OS",
                                                    "title": "Default Title",
                                                    "availableForSale": True,
                                                    "price": {"amount": "7218.99", "currencyCode": "GBP"},
                                                    "compareAtPrice": None,
                                                }
                                            }
                                        ]
                                    },
                                }
                            },
                        ],
                    }
                }
            }
        }

        cursors_seen = []

        def fake_post(url, **kwargs):
            self.assertIn("/api/", url)
            self.assertEqual(url.rsplit("/", 1)[-1], "graphql.json")
            cursor = (kwargs.get("json_body") or {}).get("variables", {}).get("cursor")
            cursors_seen.append(cursor)
            body = page2 if cursor == "cur-1" else page1
            return SimpleNamespace(status_code=200, json=lambda: body)

        with patch("scraper.sources.polite_post", side_effect=fake_post):
            desktop_items = scrape_backtotheoffice(allow_sodimm=False)
            all_items = scrape_backtotheoffice(allow_sodimm=True)

        self.assertEqual(cursors_seen[:2], [None, "cur-1"])
        # Server RDIMMs (KSM56R / OM...R) and BULK trays must never appear
        self.assertFalse(any("KSM56R" in (it.mpn or "") or "RDIMM" in it.title for it in all_items))
        self.assertFalse(any("BULK" in it.title for it in all_items))
        self.assertEqual(len(desktop_items), 2)
        self.assertEqual(len(all_items), 3)

        xpg = next(it for it in desktop_items if it.mpn == "AX5U6000C3032G-DTLABBK")
        self.assertEqual(xpg.kit_config, "2x32GB")
        self.assertEqual(xpg.speed_mt, 6000)
        self.assertEqual(xpg.cas_latency, 30)
        self.assertEqual(xpg.price_gbp, 1128.99)
        self.assertEqual(xpg.original_price_gbp, 1249.99)
        self.assertEqual(xpg.retailer, "Back to the Office")

        # Title MPN CTCED548G6400HC32ADC01 beats truncated 15-char Shopify SKU CTCED548G64C32A
        tcreate = next(it for it in desktop_items if it.kit_config == "2x24GB")
        self.assertEqual(tcreate.mpn, "CTCED548G6400HC32ADC01")
        self.assertEqual(tcreate.speed_mt, 6400)
        self.assertEqual(tcreate.cas_latency, 32)
        self.assertEqual(tcreate.color, "Black")

        sodimm = next(it for it in all_items if it.form_factor == "SODIMM")
        self.assertEqual(sodimm.stock_status, "out_of_stock")
        self.assertEqual(sodimm.mpn, "KVR56S46BS8K2-32-OS")
        self.assertEqual(sodimm.shipping_note, "Origin Storage OEM Matched (Inc. VAT)")

        def raise_429():
            raise _req.HTTPError("429 Too Many Requests")

        with patch("scraper.sources.polite_post", return_value=SimpleNamespace(status_code=429, raise_for_status=raise_429)):
            with self.assertRaises(_req.HTTPError):
                scrape_backtotheoffice()

    def test_concurrent_snapshot_writes_and_atomic_reports(self):
        """Verify concurrent _save_disk_snapshot calls preserve both keys and leave no leftover .tmp files."""
        import json as _json
        import tempfile
        import threading
        import server
        from scraper.resolutions import write_ambiguous_reports

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            snap_path = td_path / "listings_snapshot.json"
            res_db = td_path / "resolutions.json"
            docs_dir = td_path / "docs"
            with patch.object(server, "SNAPSHOT_PATH", snap_path):
                errors = []

                def worker(allow_sodimm: bool, ts: float):
                    try:
                        server._save_disk_snapshot(allow_sodimm, ts, {"listings": [], "ambiguous_listings": [], "tag": ts})
                    except Exception as exc:
                        errors.append(exc)

                t0 = threading.Thread(target=worker, args=(False, 100.0))
                t1 = threading.Thread(target=worker, args=(True, 200.0))
                t0.start()
                t1.start()
                t0.join()
                t1.join()

                self.assertEqual(errors, [])
                saved = _json.loads(snap_path.read_text(encoding="utf-8"))
                self.assertIn("sodimm_0", saved)
                self.assertIn("sodimm_1", saved)
                self.assertFalse(snap_path.with_suffix(".tmp").exists())

            other_p, ocuk_p = write_ambiguous_reports(
                snapshot_path=snap_path,
                resolutions_db_path=res_db,
                docs_dir=docs_dir,
            )
            self.assertTrue(other_p.exists())
            self.assertTrue(ocuk_p.exists())
            self.assertFalse(other_p.with_suffix(".tmp").exists())
            self.assertFalse(ocuk_p.with_suffix(".tmp").exists())

    def test_save_disk_snapshot_omits_ebay_uk_listings(self) -> None:
        """Verify eBay UK listings stay in memory only and are never persisted to disk."""
        import json as _json
        import tempfile
        import time
        import server

        with tempfile.TemporaryDirectory() as td:
            snap_path = Path(td) / "listings_snapshot.json"
            payload = {
                "listings": [
                    {"source_id": "scan_uk", "title": "Scan Kit", "price_gbp": 99.0},
                    {"source_id": "ebay_uk", "title": "eBay Kit", "price_gbp": 89.0},
                ],
                "ambiguous_listings": [
                    {"source_id": "ebay_uk", "title": "eBay Ambiguous"},
                    {"source_id": "ccl_uk", "title": "CCL Ambiguous"},
                ],
                "sources": [
                    {"id": "scan_uk", "count": 1, "status": "ok"},
                    {"id": "ebay_uk", "count": 1, "status": "ok"},
                ],
                "total_listings": 2,
                "total_ambiguous": 2,
            }
            with patch.object(server, "SNAPSHOT_PATH", snap_path):
                server._save_disk_snapshot(False, 1700000000.0, payload)

            # In-memory payload remains untouched
            self.assertEqual(len(payload["listings"]), 2)
            self.assertEqual(len(payload["ambiguous_listings"]), 2)

            # Disk snapshot omits all ebay_uk items
            saved = _json.loads(snap_path.read_text(encoding="utf-8"))["sodimm_0"]["data"]
            self.assertEqual([x["source_id"] for x in saved["listings"]], ["scan_uk"])
            self.assertEqual([x["source_id"] for x in saved["ambiguous_listings"]], ["ccl_uk"])
            self.assertEqual(saved["total_listings"], 1)
            self.assertEqual(saved["total_ambiguous"], 1)
            ebay_src = next(s for s in saved["sources"] if s["id"] == "ebay_uk")
            self.assertEqual(ebay_src["count"], 0)

    def test_ebay_buying_format_badges_and_auction_bin_prices(self) -> None:
        """Verify eBay buyingOptions map to Buy It Now / Best Offer / Auction (+ BIN) and dual prices."""
        import scraper.sources as sources

        sample_items = [
            {
                "title": "Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz C36",
                "conditionId": "1000",
                "condition": "New",
                "buyingOptions": ["FIXED_PRICE"],
                "price": {"value": "99.99", "currency": "GBP"},
                "itemWebUrl": "https://www.ebay.co.uk/itm/1",
            },
            {
                "title": "Kingston FURY Beast 32GB (2x16GB) DDR5 6000MHz C30",
                "conditionId": "3000",
                "condition": "Used",
                "buyingOptions": ["FIXED_PRICE", "BEST_OFFER"],
                "price": {"value": "85.00", "currency": "GBP"},
                "shippingOptions": [{"shippingCost": {"value": "3.50", "currency": "GBP"}}],
                "itemWebUrl": "https://www.ebay.co.uk/itm/2",
            },
            {
                "title": "G.Skill Trident Z5 32GB (2x16GB) DDR5 6400MHz C32",
                "conditionId": "3000",
                "condition": "Used",
                "buyingOptions": ["AUCTION", "FIXED_PRICE"],
                "currentBidPrice": {"value": "70.00", "currency": "GBP"},
                "price": {"value": "110.00", "currency": "GBP"},
                "shippingOptions": [{"shippingCost": {"value": "5.00", "currency": "GBP"}}],
                "itemWebUrl": "https://www.ebay.co.uk/itm/3",
            },
            {
                "title": "Crucial 32GB (2x16GB) DDR5 5600MHz C46",
                "conditionId": "3000",
                "condition": "Used",
                "buyingOptions": ["AUCTION"],
                "currentBidPrice": {"value": "55.00", "currency": "GBP"},
                "itemWebUrl": "https://www.ebay.co.uk/itm/4",
            },
        ]

        class _FakeResp:
            def __init__(self, payload: dict):
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        with (
            patch.dict(os.environ, {"EBAY_CLIENT_ID": "id", "EBAY_CLIENT_SECRET": "sec"}),
            patch.object(sources, "_get_ebay_access_token", return_value="tok"),
            patch.object(sources, "polite_get", side_effect=lambda *a, **kw: _FakeResp({"itemSummaries": sample_items})),
        ):
            listings = sources.scrape_ebay_uk()

        by_url = {item.url: item for item in listings}
        self.assertEqual(by_url["https://www.ebay.co.uk/itm/1"].buying_format, "Buy It Now")
        self.assertIsNone(by_url["https://www.ebay.co.uk/itm/1"].bin_price_gbp)

        self.assertEqual(by_url["https://www.ebay.co.uk/itm/2"].buying_format, "Best Offer (BIN)")
        self.assertEqual(by_url["https://www.ebay.co.uk/itm/2"].price_gbp, 88.50)
        self.assertIsNone(by_url["https://www.ebay.co.uk/itm/2"].bin_price_gbp)

        self.assertEqual(by_url["https://www.ebay.co.uk/itm/3"].buying_format, "Auction (BIN)")
        self.assertEqual(by_url["https://www.ebay.co.uk/itm/3"].price_gbp, 75.00)
        self.assertEqual(by_url["https://www.ebay.co.uk/itm/3"].bin_price_gbp, 115.00)

        self.assertEqual(by_url["https://www.ebay.co.uk/itm/4"].buying_format, "Auction")
        self.assertEqual(by_url["https://www.ebay.co.uk/itm/4"].price_gbp, 55.00)
        self.assertIsNone(by_url["https://www.ebay.co.uk/itm/4"].bin_price_gbp)

    def test_ebay_quota_counter_persists_and_resets_by_utc_day(self) -> None:
        """Verify parallel eBay queries increment today's 5,000/day counter and reset on a new UTC day."""
        import json as _json
        import tempfile
        import scraper.sources as sources

        with tempfile.TemporaryDirectory() as td:
            qpath = Path(td) / "ebay_quota.json"
            with patch.object(sources, "EBAY_QUOTA_PATH", qpath):
                with patch.object(sources, "_utc_today_str", return_value="2026-12-28"):
                    st0 = sources.get_ebay_quota_status()
                    self.assertEqual(st0["calls_today"], 0)
                    self.assertEqual(st0["remaining"], 5000)

                    st1 = sources._record_ebay_api_calls(8)
                    self.assertEqual(st1["calls_today"], 8)
                    self.assertEqual(st1["remaining"], 4992)

                    st2 = sources._record_ebay_api_calls(8)
                    self.assertEqual(st2["calls_today"], 16)
                    self.assertEqual(_json.loads(qpath.read_text(encoding="utf-8"))["calls_today"], 16)

                # New UTC date resets daily count
                with patch.object(sources, "_utc_today_str", return_value="2026-12-29"):
                    st_next = sources.get_ebay_quota_status()
                    self.assertEqual(st_next["calls_today"], 0)
                    self.assertEqual(st_next["remaining"], 5000)

    def test_ebay_getitem_ram_cache_and_enrichment(self) -> None:
        """Verify getItem enriches MPN/form factor/timings in RAM only and respects cache_ttl_minutes."""
        import tempfile
        import scraper.sources as sources

        search_payload = {
            "itemSummaries": [
                {
                    "itemId": "v1|999000111|0",
                    "title": "Corsair 32GB (2x16GB) DDR5 6000MHz",
                    "conditionId": "3000",
                    "condition": "Used",
                    "buyingOptions": ["FIXED_PRICE"],
                    "price": {"value": "95.00", "currency": "GBP"},
                    "itemWebUrl": "https://www.ebay.co.uk/itm/999000111",
                }
            ]
        }
        item_payload = {
            "mpn": "CMK32GX5M2B6000Z30",
            "brand": "Corsair",
            "shortDescription": "Black Vengeance EXPO kit",
            "description": "<p>Timings 30-36-36-76, AMD EXPO, UDIMM desktop memory</p>",
            "localizedAspects": [
                {"name": "Brand", "value": "Corsair"},
                {"name": "MPN", "value": "CMK32GX5M2B6000Z30"},
                {"name": "Form Factor", "value": "DIMM"},
            ],
        }

        class _FakeResp:
            def __init__(self, payload: dict):
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        call_urls: list[str] = []

        def _fake_get(url: str, *a, **kw):
            call_urls.append(url)
            if "/item_summary/search" in url:
                return _FakeResp(search_payload)
            return _FakeResp(item_payload)

        with tempfile.TemporaryDirectory() as td:
            qpath = Path(td) / "ebay_quota.json"
            with (
                patch.dict(os.environ, {"EBAY_CLIENT_ID": "id", "EBAY_CLIENT_SECRET": "sec"}),
                patch.object(sources, "EBAY_QUOTA_PATH", qpath),
                patch.object(sources, "_get_ebay_access_token", return_value="tok"),
                patch.object(sources, "polite_get", side_effect=_fake_get),
                patch.object(sources, "shm_save_json", return_value=True),
            ):
                sources._ebay_item_cache.clear()
                sources._ebay_search_cache.clear()

                # Scan 1 (cold): 8 search calls + 1 getItem call = 9
                res1 = sources.scrape_ebay_uk(allow_sodimm=False, cache_ttl_minutes=15)
                self.assertEqual(len(res1), 1)
                self.assertEqual(res1[0].ebay_item_id, "v1|999000111|0")
                self.assertEqual(res1[0].mpn, "CMK32GX5M2B6000Z30")
                self.assertEqual(res1[0].timings, "30-36-36-76")
                self.assertEqual(res1[0].color, "Cool Grey")
                self.assertEqual(len(call_urls), 9)

                cached_detail = sources.get_cached_ebay_item_detail("v1|999000111|0")
                self.assertIsNotNone(cached_detail)
                self.assertEqual(len(cached_detail["aspects"]), 3)
                self.assertIn("AMD EXPO", cached_detail["description_text"])
                self.assertEqual(len(call_urls), 9)  # 0 extra API calls

                # Scan 2 (warm, within 15 min): 0 API calls
                res2 = sources.scrape_ebay_uk(allow_sodimm=False, cache_ttl_minutes=15)
                self.assertEqual(len(res2), 1)
                self.assertEqual(len(call_urls), 9)

                # Scan 3 (cache_ttl_minutes=0 forces fresh search + getItem): +9 calls = 18
                res3 = sources.scrape_ebay_uk(allow_sodimm=False, cache_ttl_minutes=0)
                self.assertEqual(len(res3), 1)
                self.assertEqual(len(call_urls), 18)

                sources._ebay_item_cache.clear()
                sources._ebay_search_cache.clear()

    def test_shm_cache_persistence_items_1_to_4(self) -> None:
        """Verify volatile /dev/shm persistence for backoffs, server cache, scan diff, and telemetry."""
        import tempfile
        import time
        import server
        import scraper.shm_cache as shm_cache
        from scraper.http_client import HostRateLimiter

        with tempfile.TemporaryDirectory() as td:
            shm_dir = Path(td)
            with (
                patch.object(shm_cache, "SHM_DIR", shm_dir),
                patch.object(shm_cache, "SHM_ROOT", shm_dir.parent),
            ):
                # 1. HostRateLimiter backoff persistence
                lim1 = HostRateLimiter(persist_shm=True)
                lim1.apply_backoff("example.co.uk", 5.0)
                lim2 = HostRateLimiter(persist_shm=True)
                self.assertIn("example.co.uk", lim2._backoff_wall)
                self.assertGreater(lim2._backoff_wall["example.co.uk"], time.time())

                # 2. Server _cache save/reload
                with server._cache_lock:
                    server._cache.clear()
                    server._cache[False] = (1700000000.0, {"listings": [{"source_id": "ebay_uk", "url": "u1", "price_gbp": 90.0}]})
                server._save_shm_server_cache()
                with server._cache_lock:
                    server._cache.clear()
                server._load_shm_server_cache()
                with server._cache_lock:
                    self.assertIn(False, server._cache)
                    self.assertEqual(server._cache[False][1]["listings"][0]["source_id"], "ebay_uk")

                # 3. Scan-to-scan diff
                server._update_shm_scan_diff([{"source_id": "scan", "url": "https://a", "price_gbp": 100.0}], 10.0)
                diff2 = server._update_shm_scan_diff(
                    [
                        {"source_id": "scan", "url": "https://a", "price_gbp": 90.0},
                        {"source_id": "ebay_uk", "url": "https://b", "price_gbp": 80.0},
                    ],
                    20.0,
                )
                self.assertEqual(diff2["added"], 1)
                self.assertEqual(diff2["price_drops"], 1)
                self.assertEqual(diff2["removed"], 0)

                # 4. Per-source telemetry
                server._source_telemetry.clear()
                tel = server._update_shm_source_telemetry(
                    [
                        {"source_id": "ebay_uk", "duration_ms": 400, "status": "ok", "error": None},
                        {"source_id": "scan", "duration_ms": 1200, "status": "error", "error": "timeout"},
                    ]
                )
                self.assertEqual(tel["ebay_uk"]["runs"], 1)
                self.assertEqual(tel["scan"]["errors"], 1)
                self.assertEqual(tel["scan"]["last_error"], "timeout")


if __name__ == "__main__":
    unittest.main()
