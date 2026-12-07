"""v1.1 Unit Tests: Independent Market Research (13 Price Types), 4 Professional Marketplaces,
Camera/Drone Categories, Laptop DDR5 SO-DIMM Memory, Multi-Brand Tablets & 3-Ratio Coverage."""
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import hunter
import market_research
import sources
from valuation import Valuator


class V11MarketAndCategoriesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.val = Valuator({
            'catalog': 'inputs/catalog.example.json',
            'sales': 'inputs/sales.json',
            'min_samples': 5,
            'max_age_days': 90,
            'history_min_samples': 3,
            'history_max_age_days': 90,
        })

    def test_13_price_types_isolation(self):
        self.assertEqual(len(market_research.PRICE_TYPES), 14)
        self.assertIn('dealer_used', market_research.PRICE_TYPES)
        for bad in ('auction_current_bid', 'tradein_buyback', 'official_msrp'):
            self.assertIn(bad, market_research.EXCLUDED_FROM_MARKET_REF)
            self.assertEqual(market_research.compatible_price_types(bad), frozenset())
        # Warranty-backed 3rd-party refurb & dealer_used MUST NOT mix with each other or un-warranted p2p used
        self.assertEqual(market_research.compatible_price_types('third_party_refurb'), frozenset({'third_party_refurb'}))
        self.assertEqual(market_research.compatible_price_types('dealer_used'), frozenset({'dealer_used'}))
        self.assertNotIn('third_party_refurb', market_research.compatible_price_types('used_listing'))
        self.assertNotIn('dealer_used', market_research.compatible_price_types('used_listing'))
        self.assertNotIn('official_msrp', market_research.compatible_price_types('new_retail'))

    def test_gpu_matching_without_literal_gpu_word(self):
        self.assertEqual(self.val.match('EVGA GeForce RTX 3090 FTW3 Ultra 24GB'), 'rtx-3090-24gb-desktop')
        self.assertEqual(self.val.match('ASUS ROG Strix RTX 4090 24GB OC'), 'rtx-4090-24gb-desktop')
        self.assertEqual(self.val.match('NVIDIA GeForce RTX 5090 32GB Founders Edition'), 'rtx-5090-32gb-desktop')
        # Still blocks laptops, prebuilts, broken, empty box
        self.assertIsNone(self.val.match('ASUS ROG Gaming Laptop RTX 4090 24GB'))
        self.assertIsNone(self.val.match('NVIDIA RTX 3090 24GB For Parts Broken No Display'))

    def test_publicsurplus_prefix_and_it_filter(self):
        sample_html = '''
        <a href="/sms/all,or/auction/view?auc=1001" title="#1001 - Food Containers Pallet">Food</a> Price: <b>$12.00</b>
        <a href="/sms/all,or/auction/view?auc=1002" title="#1002 - Dell OptiPlex 5070 Micro Desktop Corvallis">PC</a> Price: <b>$22.00</b>
        <a href="/sms/all,or/auction/view?auc=1003" title="#1003 - Netgear ProSafe Plus Switch with PoE">Switch</a> Price: <b>$15.00</b>
        '''
        deals = list(sources.parse_publicsurplus_html(sample_html, hunter.money, hunter.url_ok, hunter.Deal, source_name='PublicSurplus-OR-Computers'))
        self.assertEqual(len(deals), 1)
        self.assertTrue(deals[0].source.startswith('PublicSurplus:'))
        self.assertEqual(deals[0].price, Decimal('22.00'))
        self.assertEqual(deals[0].price_type, 'auction_current_bid')

    def test_professional_marketplace_parsers(self):
        # 1. UsedPhotoPro (dealer_used, NOT third_party_refurb; mounts downgraded from action_camera)
        upp_html = '''<a class="product-item-link" href="https://usedphotopro.com/nikon-z-70-200">Nikon Nikkor Z 70-200mm f2.8 VR S Lens</a><span data-price-amount="1594.04"></span>
        <a class="product-item-link" href="https://usedphotopro.com/mount-1">Sony VCT-AM1 Adhesive Mount Kit for Action Cam</a><span data-price-amount="20.39"></span>'''
        upp = list(sources.parse_usedphotopro_html(upp_html, hunter.money, hunter.url_ok, hunter.Deal, default_category='camera_lens'))
        self.assertEqual(len(upp), 2)
        self.assertEqual(upp[0].price, Decimal('1594.04'))
        self.assertEqual(upp[0].market_price_type, 'dealer_used')
        self.assertEqual(self.val.match_deal(upp[0]), 'lens-nikon-z-70-200mm-f28')
        self.assertEqual(upp[1].category, 'general_tech')

        # 2. Dell Refurbished JSON-LD
        dell_html = '''<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"SearchResultsPage","mainEntity":{"@type":"ItemList","itemListElement":[{"@type":"ListItem","item":{"@type":"Product","name":"Dell OptiPlex 3000 MFF","url":"https://www.dellrefurbished.com/item/1","offers":{"price":"249.00"}}}]}}]}</script>'''
        dell = list(sources.parse_dellrefurbished_html(dell_html, hunter.money, hunter.url_ok, hunter.Deal))
        self.assertEqual(len(dell), 1)
        self.assertEqual(dell[0].market_price_type, 'oem_refurb')
        self.assertEqual(dell[0].category, 'budget_homelab')

        # 3. Reebelo __NEXT_DATA__ (prices in cents)
        reeb_html = '''<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"products":[{"id":"p1","slug":"galaxy-s25-256gb","title":"Samsung Galaxy S25 256GB Unlocked","skus":[{"offers":[{"price":54501}]}]}]}}}</script>'''
        reeb = list(sources.parse_reebelo_html(reeb_html, hunter.money, hunter.url_ok, hunter.Deal, default_category='smartphone'))
        self.assertEqual(len(reeb), 1)
        self.assertEqual(reeb[0].price, Decimal('545.01'))
        self.assertEqual(reeb[0].market_price_type, 'third_party_refurb')

        # 4. Jawa ItemList JSON-LD (verifies standalone GPU vs Gaming PC prebuilt separation!)
        jawa_html = '''<script type="application/ld+json">{"@type":"ItemList","itemListElement":[{"@type":"ListItem","item":{"@type":"Product","name":"EVGA RTX 3090 FTW3 24GB","url":"https://www.jawa.gg/product/1","offers":{"price":"699.99"}}},{"@type":"ListItem","item":{"@type":"Product","name":"SAGE Gaming PC | RTX 3070 TI | Ryzen 9 5900X","url":"https://www.jawa.gg/product/2","offers":{"price":"1359.00"}}}]}</script>'''
        jawa = list(sources.parse_jawa_html(jawa_html, hunter.money, hunter.url_ok, hunter.Deal))
        self.assertEqual(len(jawa), 2)
        self.assertEqual(jawa[0].category, 'local_ai_gpu')
        self.assertEqual(jawa[1].category, 'general_tech')
        self.assertEqual(jawa[0].price, Decimal('699.99'))
        self.assertEqual(jawa[0].market_price_type, 'used_listing')
        self.assertEqual(self.val.match_deal(jawa[0]), 'rtx-3090-24gb-desktop')

    def test_camera_drone_separation_and_risks(self):
        self.assertEqual(self.val.match('DJI Mini 4 Pro Fly More Combo'), 'drone-dji-mini-4-pro-fly-more-combo')
        self.assertEqual(self.val.match('DJI Mini 4 Pro Standard'), 'drone-dji-mini-4-pro-standard')
        self.assertEqual(self.val.match('DJI Osmo Pocket 3 Creator Combo'), 'action-dji-osmo-pocket-3-combo')
        self.assertEqual(self.val.match('Sony A7 IV Mirrorless Body Only'), 'cam-sony-a7-iv-body-only')
        self.assertEqual(self.val.match('Sony A7 IV Mirrorless with 28-70mm Kit Lens'), 'cam-sony-a7-iv-kit-lens')
        self.assertIsNone(self.val.match('DJI Mini 4 Pro Crashed Broken Arm'))
        self.assertIsNone(self.val.match('Nikon Nikkor Z 70-200mm f2.8 Fungus Haze'))
        rk = sources.detect_camera_drone_risks('Sony A7 IV Shutter Count: 12,400', '')
        self.assertEqual(rk['shutter_count'], 12400)
        self.assertFalse(rk['blocked'])
        rk_bad = sources.detect_camera_drone_risks('DJI Mini 4 Pro account bound gimbal error', '')
        self.assertTrue(rk_bad['blocked'])

    def test_laptop_ram_specs_per_stick_and_exclusions(self):
        # Primary exact target 1x16GB and 2x16GB
        self.assertEqual(self.val.match('Samsung 16GB DDR5-4800 PC5-38400 262-Pin SO-DIMM 1.1V Non-ECC M425R2GA3BB0-CQK'), 'ram-ddr5-4800-sodimm-16gb-1x16')
        self.assertEqual(self.val.match('Crucial 32GB (2x16GB) DDR5 4800MT/s Laptop Memory SO-DIMM Non-ECC CT2K16G48C40S5'), 'ram-ddr5-4800-sodimm-32gb-2x16')
        # Secondary unverified downclock alternatives strictly separated
        m5600 = self.val.match('SK hynix 16GB DDR5-5600 SO-DIMM Laptop RAM')
        self.assertEqual(m5600, 'ram-ddr5-5600-sodimm-16gb-1x16-alt')
        self.assertEqual(self.val.meta[m5600]['compat_status'], 'potential_downclock_unverified')
        # Strict exclusions
        self.assertIsNone(self.val.match('Crucial 16GB DDR4-3200 SO-DIMM Laptop RAM'))
        self.assertIsNone(self.val.match('Corsair 16GB DDR5-4800 Desktop Memory 288-Pin UDIMM'))
        self.assertIsNone(self.val.match('Samsung 16GB DDR5-4800 Server RDIMM ECC'))
        self.assertIsNone(self.val.match('16GB LPDDR5-4800 Soldered Laptop RAM'))

        # Spec extraction & per-stick calculation & [LAPTOP RAM] badge
        d = hunter.Deal('Outlet:Jawa', 'r1', 'Crucial 32GB (2x16GB) DDR5-4800 SO-DIMM Laptop Memory CT16G48C40S5', 'https://www.jawa.gg/p/1', Decimal('64.00'), condition='used_good', retailer='Jawa')
        hunter.enrich_deal_domain(d, valuator=self.val)
        d.valuation = self.val.evaluate_tiers(d, acquired_cost=d.acquired_cost)
        self.assertEqual(d.category, 'laptop_ram')
        self.assertEqual(hunter._cat_badge(d), '[LAPTOP RAM]')
        self.assertEqual(d.valuation['sticks'], 2)
        self.assertEqual(d.valuation['per_stick_price'], Decimal('32.00'))
        self.assertIn('单条折合: $32.00/条', hunter.message(d))
        self.assertIn('Unvalued', hunter.message(d))

    def test_tablet_multibrand_bundles_and_exclusions(self):
        self.assertEqual(self.val.match('Apple iPad Pro 13-inch M4 256GB Wi-Fi'), 'ipad-pro-13-m4-256-wifi')
        self.assertEqual(self.val.match('Apple iPad Pro 13-inch M4 256GB Wi-Fi with Magic Keyboard'), 'ipad-pro-13-m4-256-wifi-keyboard-bundle')
        self.assertEqual(self.val.match('Samsung Galaxy Tab S10 Ultra 256GB Wi-Fi'), 'tablet-samsung-tab-s10-ultra-256gb-wifi-bare-us')
        self.assertEqual(self.val.match('Microsoft Surface Pro 11 512GB with Type Cover and Slim Pen'), 'tablet-ms-surface-pro-11-512gb-wifi-full-kit-us')
        self.assertEqual(self.val.match('Lenovo Legion Tab 256GB'), 'tablet-lenovo-legion-tab-256gb-wifi-bare-us')
        self.assertEqual(self.val.match('OnePlus Pad 2 256GB'), 'tablet-oneplus-pad-2-256gb-wifi-bare-us')
        # Strict exclusions
        self.assertIsNone(self.val.match('Apple iPad Pro 13-inch M4 256GB Wi-Fi iCloud Locked'))
        self.assertIsNone(self.val.match('Samsung Galaxy Tab S10 Ultra 256GB Case Only'))
        d = hunter.Deal('Outlet:Reebelo', 't1', 'Samsung Galaxy Tab S10 Ultra 256GB Wi-Fi', 'https://reebelo.com/collections/tab-s10', Decimal('799.00'), condition='refurbished', retailer='Reebelo')
        hunter.enrich_deal_domain(d, valuator=self.val)
        self.assertEqual(d.category, 'tablet')
        self.assertEqual(hunter._cat_badge(d), '[TABLET]')

    def test_market_research_storage_and_category_settings(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / 'test.sqlite'
            ledger = hunter.Ledger(str(db_path))
            # Verify all 11 categories initialized
            cats = ledger.list_category_settings()
            self.assertEqual(len(cats), 11)
            ledger.upsert_category_setting({'category': 'laptop_ram', 'enabled': True, 'priority': 99, 'min_market_discount_pct': 18.0, 'instant_discount_pct': 25.0})
            updated = {c['category']: c for c in ledger.list_category_settings()}['laptop_ram']
            self.assertEqual(updated['priority'], 99)
            self.assertEqual(updated['min_market_discount_pct'], 18.0)

            # Record market research sample (auction_current_bid excluded; dealer_used saved)
            d_ok = hunter.Deal('Outlet:UsedPhotoPro', 'u1', 'Nikon Nikkor Z 70-200mm f2.8 VR S Lens', 'https://usedphotopro.com/l1', Decimal('1594.04'), condition='used_good', retailer='UsedPhotoPro', persist_history=True)
            d_ok.market_price_type = 'dealer_used'
            d_bid = hunter.Deal('PublicSurplus:OR', 'b1', 'Dell OptiPlex 5070 Micro', 'https://publicsurplus.com/b1', Decimal('15.00'), condition='used_good', retailer='PublicSurplus', persist_history=True)
            d_bid.price_type = 'auction_current_bid'
            res = market_research.record_research_deals([d_ok, d_bid], ledger, self.val)
            self.assertEqual(res['saved_new'], 1)
            summary = ledger.market_research_summary()
            self.assertEqual(summary['total_samples'], 1)
            self.assertEqual(summary['distinct_items'], 1)
            self.assertEqual(summary['by_price_type'].get('dealer_used'), 1)
            self.assertIsNone(summary['by_price_type'].get('auction_current_bid'))
            self.assertEqual(len(summary['active_targets']), 11)
            ledger.db.close()

    def test_single_item_multi_day_not_inflated_to_multiple_samples(self):
        # Same canonical_url observed across 5 days MUST count as 1 item (NOT 5 independent samples!)
        d = hunter.Deal('Outlet:UsedPhotoPro', 'u2', 'Nikon Nikkor Z 70-200mm f2.8 VR S Lens', 'https://usedphotopro.com/l-new', Decimal('1300.00'), condition='used_good', retailer='UsedPhotoPro', price_role='dealer_used')
        now = 1800000000
        same_item_5days = [
            {'canonical_url': 'https://usedphotopro.com/l-same', 'source': 'Outlet:UsedPhotoPro', 'retailer': 'UsedPhotoPro', 'condition': 'used_good', 'total': '1600.00', 'observed_at': now - i * 86400, 'price_role': 'dealer_used'}
            for i in range(1, 6)
        ]
        ev = self.val.evaluate_tiers(d, history_rows=same_item_5days, now_ts=now)
        # Because 5 rows collapse to 1 unique item (< history_min_samples=3), it MUST remain Unvalued!
        self.assertEqual(ev['tier'], 'unvalued')

    def test_public_funnel_device_hmac_nonce_replay_and_revoke(self):
        import hashlib, hmac, time, ingest
        with tempfile.TemporaryDirectory() as td:
            ledger = hunter.Ledger(str(Path(td) / 'dev.sqlite'))
            dev = ledger.create_or_rotate_device_key('android-main', label='Main Phone')
            body = b'{"channel":"android_notification","title":"Wyse 5070 $15"}'
            ts = str(int(time.time()))
            nonce = 'a1b2c3d4e5f60718293a4b5c'
            sig = 'sha256=' + hmac.new(dev['secret'].encode(), f'{ts}.{nonce}.'.encode() + body, hashlib.sha256).hexdigest()
            nc = ingest.NonceReplayCache()

            # 1) Plain admin Bearer token MUST fail on public Funnel!
            ok_adm, msg_adm = ingest.verify_ingest_auth({'Authorization': 'Bearer admin-secret'}, body, 'admin-secret', is_public_funnel=True, device_lookup=ledger.get_active_device_secret, nonce_cache=nc)
            self.assertFalse(ok_adm)

            # 2) Valid per-device HMAC + Timestamp + Nonce MUST succeed!
            hdrs = {'X-Device-Id': 'android-main', 'X-Ingest-Nonce': nonce}
            ok1, msg1 = ingest.verify_ingest_auth(hdrs, body, 'admin-secret', timestamp_header=ts, signature_header=sig, is_public_funnel=True, device_lookup=ledger.get_active_device_secret, nonce_cache=nc)
            self.assertTrue(ok1)
            self.assertEqual(msg1, 'device_hmac:android-main')

            # 3) Replaying the exact same Nonce MUST be rejected!
            ok2, msg2 = ingest.verify_ingest_auth(hdrs, body, 'admin-secret', timestamp_header=ts, signature_header=sig, is_public_funnel=True, device_lookup=ledger.get_active_device_secret, nonce_cache=nc)
            self.assertFalse(ok2)
            self.assertEqual(msg2, 'replay_nonce_detected')

            # 4) Revoking the device key MUST immediately reject even a fresh nonce!
            self.assertTrue(ledger.revoke_device_key('android-main'))
            nonce2 = 'ff00ee11dd22cc33bb44aa55'
            sig2 = 'sha256=' + hmac.new(dev['secret'].encode(), f'{ts}.{nonce2}.'.encode() + body, hashlib.sha256).hexdigest()
            ok3, msg3 = ingest.verify_ingest_auth({'X-Device-Id': 'android-main', 'X-Ingest-Nonce': nonce2}, body, 'admin-secret', timestamp_header=ts, signature_header=sig2, is_public_funnel=True, device_lookup=ledger.get_active_device_secret, nonce_cache=nc)
            self.assertFalse(ok3)
            self.assertEqual(msg3, 'unknown_or_revoked_device')
            ledger.db.close()

    def test_single_platform_multiseller_marketplace_listing_ref(self):
        # 5 independent sellers + 1 spam seller with 6 duplicate listings + 1 unknown-shipping listing
        peers = [
            hunter.Deal('eBay', 's1', 'ASUS GeForce RTX 3090 24GB TUF', 'https://ebay.com/itm/1', Decimal('750.00'), condition='used_good', shipping=Decimal('20.00'), restricted=True, retailer='eBay', seller_id='seller_a'),
            hunter.Deal('eBay', 's2', 'EVGA GeForce RTX 3090 24GB FTW3', 'https://ebay.com/itm/2', Decimal('780.00'), condition='used_good', shipping=Decimal('15.00'), restricted=True, retailer='eBay', seller_id='seller_b'),
            hunter.Deal('eBay', 's3', 'MSI GeForce RTX 3090 24GB Ventus', 'https://ebay.com/itm/3', Decimal('760.00'), condition='used_good', shipping=Decimal('25.00'), restricted=True, retailer='eBay', seller_id='seller_c'),
            hunter.Deal('eBay', 's4', 'Gigabyte GeForce RTX 3090 24GB', 'https://ebay.com/itm/4', Decimal('790.00'), condition='used_good', shipping=Decimal('10.00'), restricted=True, retailer='eBay', seller_id='seller_d'),
            hunter.Deal('eBay', 's5', 'NVIDIA GeForce RTX 3090 24GB FE', 'https://ebay.com/itm/5', Decimal('800.00'), condition='used_good', shipping=Decimal('0.00'), restricted=True, retailer='eBay', seller_id='seller_e'),
            # Unknown shipping MUST be ignored (never assumed $0)
            hunter.Deal('eBay', 's_noship', 'NVIDIA GeForce RTX 3090 24GB FE', 'https://ebay.com/itm/6', Decimal('400.00'), condition='used_good', shipping=None, restricted=True, retailer='eBay', seller_id='seller_f'),
        ]
        # Bulk seller posting 6 overpriced copies MUST collapse to 1 seller quote
        for k in range(6):
            peers.append(hunter.Deal('eBay', f'spam{k}', 'NVIDIA GeForce RTX 3090 24GB FE', f'https://ebay.com/itm/spam{k}', Decimal('1999.00'), condition='used_good', shipping=Decimal('0.00'), restricted=True, retailer='eBay', seller_id='bulk_spammer'))

        target = hunter.Deal('eBay', 'target1', 'EVGA GeForce RTX 3090 24GB XC3', 'https://ebay.com/itm/999', Decimal('580.00'), condition='used_good', shipping=Decimal('20.00'), restricted=True, retailer='eBay', seller_id='good_seller')
        ev = self.val.evaluate_marketplace_listings(target, peers + [target])
        self.assertIsNotNone(ev)
        self.assertEqual(ev['tier'], 'marketplace_live_listing')
        self.assertEqual(ev['confidence'], 'medium')
        self.assertEqual(ev['distinct_sellers'], 6)  # 5 normal + 1 collapsed bulk_spammer (s_noship & target excluded!)
        self.assertLess(ev['marketplace_listing_ref'], Decimal('850.00'))  # bulk_spammer did NOT dominate median!
        self.assertGreater(ev['marketplace_discount'], Decimal('15'))

        # Target with unknown shipping MUST NOT be valued as $0 shipping
        target_noship = hunter.Deal('eBay', 'target2', 'EVGA GeForce RTX 3090 24GB XC3', 'https://ebay.com/itm/998', Decimal('580.00'), condition='used_good', shipping=None, restricted=True, retailer='eBay', seller_id='good_seller2')
        self.assertIsNone(self.val.evaluate_marketplace_listings(target_noship, peers))


if __name__ == '__main__':
    unittest.main()
