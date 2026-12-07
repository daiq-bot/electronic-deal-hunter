import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

from backfill import (
    AGGREGATE_ONLY_TYPES,
    INDIVIDUAL_EVIDENCE_TYPES,
    BackfillStore,
    FreeQuotaManager,
    RecentCompSniperSales,
    archive_price_windows,
    backfill_techfuelhq,
    import_ebay_research_csv,
)


CATALOG_PATH = Path(__file__).resolve().parent.parent / 'inputs' / 'catalog.example.json'


class TestBackfill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.db_path = self.base / 'hunter.sqlite'
        self.sales_path = self.base / 'sales.json'
        self.sales_path.write_text('[]\n', encoding='utf8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_recent_sales_reserves_quota_and_excludes_unconfirmed_offer(self):
        now = int(datetime(2026, 12, 6, 12, tzinfo=timezone.utc).timestamp())
        with BackfillStore(self.db_path, CATALOG_PATH, self.sales_path) as store:
            meta = {}
            ledger = SimpleNamespace(db=store.db, lock=Lock(), get_meta=meta.get, set_meta=meta.__setitem__)
            items = [
                {'listingType': 'sold', 'soldCurrency': 'USD', 'shippingCurrency': 'USD', 'shippingType': 'free',
                 'shippingPrice': 0, 'soldPrice': 500, 'itemId': str(10000000 + i), 'sellerUsername': f'seller-{i}',
                 'endedAt': f'2026-12-0{1 + i % 3}', 'buyingFormat': 'buyItNow', 'condition': 'Used', 'title': 'RTX GPU'}
                for i in range(7)
            ]
            items[-1].update(bestOfferAccepted=True, soldPrice=5, acceptedOfferPriceStatus='pending')

            def request(url, params=None, headers=None):
                if url.endswith('/usage'):
                    return {'plan': 'basic', 'quota': 100, 'used': 89, 'remaining': 11,
                            'periodStart': '2026-12-01', 'periodEnd': '2027-01-01'}
                return {'items': items}

            deal = SimpleNamespace(matched_model='rtx-test', total=Decimal('400'), price_type='fixed_price', currency='USD',
                                   seller_id='seller-0', id='v1|10000000|0', condition='used_good')
            research = RecentCompSniperSales(ledger, request, 'fixture', now, lambda title, model: True)
            evidence = research.reference(deal)
            self.assertEqual(evidence['distinct_sellers'], 5)
            self.assertEqual(evidence['conservative_discount'], 20)
            self.assertEqual(research.counts['qualified'], 6)
            self.assertFalse(store.quota.reserve_compsniper(str(int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())), 89, now))

    def test_open_archive_is_condition_specific_and_preserves_unknown_shipping(self):
        fields = 'capture_date_utc,product_id,product_label,title,seller,price_usd,verification_status\n'
        (self.base / 'gpu.csv').write_text(
            fields + '2026-12-01,5090,RTX 5090 32GB,MSI RTX 5090 32G,Retailer,2999,retailer_feed\n'
            + '2026-12-01,5090,RTX 5090 32GB,MSI RTX 5090 32G,Retailer,999,discovery_only\n',
            encoding='utf8',
        )
        with BackfillStore(self.db_path, CATALOG_PATH, self.sales_path) as store:
            self.assertEqual(backfill_techfuelhq(store, local_dir=self.base)['inserted'], 1)
            self.assertEqual(backfill_techfuelhq(store, local_dir=self.base)['duplicates'], 1)
            self.assertEqual(store.db.execute('SELECT count(*) FROM price_history').fetchone()[0], 0)
            self.assertEqual(tuple(store.db.execute('SELECT shipping,total FROM historical_backfill_records').fetchone()), (None, None))
            now = int(datetime(2026, 12, 6, tzinfo=timezone.utc).timestamp())
            windows = archive_price_windows(store.db, now)
            self.assertNotIn(('rtx-5090-32gb-desktop', 'used_good'), windows)
            self.assertEqual(windows['rtx-5090-32gb-desktop', 'new']['windows_days']['7']['min'], 2999)

    def test_nine_evidence_types_and_aggregate_non_expansion_guard(self):
        with BackfillStore(self.db_path, CATALOG_PATH, self.sales_path) as store:
            # All 9 individual types accepted; aggregate types MUST raise ValueError
            for agg_t in AGGREGATE_ONLY_TYPES:
                with self.assertRaises(ValueError):
                    store.insert_record({
                        'title': 'NVIDIA GeForce RTX 4090 24GB Founders Edition',
                        'source': 'mpb_index',
                        'condition': 'used_good',
                        'evidence_type': agg_t,
                        'price': '1599.00',
                        'shipping': '0.00',
                        'observed_at': '2026-06-01',
                    })

            # Valid aggregate_stats & price_index go ONLY to historical_aggregates
            r1 = store.insert_aggregate({
                'model_id': 'rtx-4090-24gb',
                'condition': 'used_good',
                'evidence_type': 'aggregate_stats',
                'source': 'compsniper_summary',
                'window_label': '90d',
                'date_start': '2026-03-01',
                'date_end': '2026-06-01',
                'median_price': '1650.00',
                'sample_count': 42,
            })
            r2 = store.insert_aggregate({
                'model_id': 'rtx-4090-24gb',
                'condition': 'used_good',
                'evidence_type': 'price_index',
                'source': 'mpb_price_index',
                'window_label': '2026-Q2',
                'index_value': '104.2',
            })
            store.db.commit()
            self.assertEqual(r1['status'], 'inserted')
            self.assertEqual(r2['status'], 'inserted')
            # Confirm 0 rows fabricated in historical_backfill_records
            cnt_ind = store.db.execute('SELECT COUNT(*) FROM historical_backfill_records').fetchone()[0]
            cnt_agg = store.db.execute('SELECT COUNT(*) FROM historical_aggregates').fetchone()[0]
            self.assertEqual(cnt_ind, 0)
            self.assertEqual(cnt_agg, 2)

            # Confirm all 9 individual evidence types store cleanly with exact type
            for idx, ev_t in enumerate(sorted(INDIVIDUAL_EVIDENCE_TYPES)):
                res = store.insert_record({
                    'title': 'NVIDIA GeForce RTX 4090 24GB Founders Edition',
                    'source': f'test_{ev_t}',
                    'condition': 'new' if ev_t.startswith('new_') else 'used_good',
                    'evidence_type': ev_t,
                    'price': f'{1500 + idx}.00',
                    'shipping': '15.00',
                    'observed_at': '2026-05-10',
                    'raw_ref': f'ref-{idx}',
                })
                self.assertEqual(res['status'], 'inserted')
                self.assertFalse(res['isolated'])
            store.db.commit()
            stored_types = {r[0] for r in store.db.execute('SELECT DISTINCT evidence_type FROM historical_backfill_records').fetchall()}
            self.assertEqual(stored_types, INDIVIDUAL_EVIDENCE_TYPES)

    def test_best_offer_separation_and_sales_json_sync(self):
        with BackfillStore(self.db_path, CATALOG_PATH, self.sales_path) as store:
            r_acc = store.insert_record({
                'title': 'NVIDIA GeForce RTX 3090 24GB Founders Edition',
                'source': 'compsniper',
                'condition': 'used_good',
                'evidence_type': 'used_sold',
                'price': '680.00',
                'shipping': '20.00',
                'best_offer_status': 'accepted_verified',
                'observed_at': '2026-11-15',
                'raw_ref': 'ebay-acc-1',
            })
            r_ask = store.insert_record({
                'title': 'NVIDIA GeForce RTX 3090 24GB Founders Edition',
                'source': 'compsniper',
                'condition': 'used_good',
                'evidence_type': 'used_sold',
                'price': '850.00',
                'shipping': '20.00',
                'best_offer_status': 'asking_unverified',
                'observed_at': '2026-11-16',
                'raw_ref': 'ebay-ask-2',
            })
            store.db.commit()
            self.assertFalse(r_acc['isolated'])
            self.assertTrue(r_ask['isolated'])
            self.assertEqual(r_ask['confidence'], 'low')

            sync = store.sync_completed_sales_to_json()
            self.assertEqual(sync['added'], 1)
            sales = json.loads(self.sales_path.read_text(encoding='utf8'))
            self.assertEqual(len(sales), 1)
            self.assertEqual(sales[0]['price'], 680.0)
            # Re-sync is strictly idempotent
            sync2 = store.sync_completed_sales_to_json()
            self.assertEqual(sync2['added'], 0)

    def test_missing_fields_downgrade_and_isolation(self):
        with BackfillStore(self.db_path, CATALOG_PATH, self.sales_path) as store:
            # Missing shipping -> downgraded from high to medium, NOT fabricated as $0
            r_noship = store.insert_record({
                'title': 'NVIDIA GeForce RTX 5090 32GB Founders Edition',
                'source': 'docyx_pcpartpicker',
                'condition': 'new',
                'evidence_type': 'new_retail',
                'price': '2199.99',
                'shipping': None,
                'observed_at': '2025-07-23T19:28:43Z',
                'raw_ref': 'docyx-1',
            })
            self.assertEqual(r_noship['confidence'], 'medium')
            self.assertFalse(r_noship['isolated'])
            row = store.db.execute('SELECT shipping, total, quality_flags, observed_at FROM historical_backfill_records WHERE obs_hash=?', (r_noship['obs_hash'],)).fetchone()
            self.assertIsNone(row['shipping'])
            self.assertIsNone(row['total'])
            self.assertIn('shipping_unknown', row['quality_flags'])
            self.assertEqual(row['observed_at'], int(datetime(2025, 7, 23, 19, 28, 43, tzinfo=timezone.utc).timestamp()))

            # Non-USD or missing date or unmatched model -> isolated=1, confidence=low
            r_eur = store.insert_record({
                'title': 'NVIDIA GeForce RTX 5090 32GB Founders Edition',
                'source': 'eu_feed',
                'condition': 'new',
                'evidence_type': 'new_retail',
                'price': '2100.00',
                'shipping': '0',
                'currency': 'EUR',
                'observed_at': '2026-01-01',
                'raw_ref': 'eu-1',
            })
            self.assertTrue(r_eur['isolated'])
            self.assertEqual(r_eur['confidence'], 'low')

            r_nodate = store.insert_record({
                'title': 'NVIDIA GeForce RTX 5090 32GB Founders Edition',
                'source': 'nodate_feed',
                'condition': 'new',
                'evidence_type': 'new_retail',
                'price': '2100.00',
                'shipping': '0',
                'observed_at': '',
                'raw_ref': 'nd-1',
            })
            self.assertTrue(r_nodate['isolated'])

    def test_idempotent_reimport_and_ebay_csv(self):
        csv_file = self.base / 'ebay_research.csv'
        csv_file.write_text(
            'Item ID,Item Title,Condition,Sold Price,Shipping,Date Sold,Format,Best Offer\n'
            '1001,NVIDIA GeForce RTX 3090 24GB Founders Edition,Used,$695.00,$15.00,2026-11-20,Fixed Price,accepted\n'
            '1002,NVIDIA GeForce RTX 3090 24GB Founders Edition,Used,$899.00,$15.00,2026-11-21,Fixed Price,yes\n',
            encoding='utf8',
        )
        with BackfillStore(self.db_path, CATALOG_PATH, self.sales_path) as store:
            res1 = import_ebay_research_csv(store, csv_file, sync_sales=True)
            self.assertEqual(res1['inserted'], 2)
            self.assertEqual(res1['isolated'], 1)  # 1002 Best Offer asking_unverified isolated
            self.assertEqual(res1['sales_sync']['added'], 1)
            res2 = import_ebay_research_csv(store, csv_file, sync_sales=True)
            self.assertEqual(res2['inserted'], 0)
            self.assertEqual(res2['duplicates'], 2)

    def test_free_quota_manager_hard_cap_and_completed_keys(self):
        with BackfillStore(self.db_path, CATALOG_PATH, self.sales_path) as store:
            qm = store.quota
            dt = datetime(2026, 12, 6, tzinfo=timezone.utc)
            ok, _ = qm.can_spend('compsniper', calls=90, now_dt=dt)
            self.assertTrue(ok)
            qm.record_spend('compsniper', calls=90, completed_key='research_sold:rtx 3090', now_dt=dt)
            self.assertTrue(qm.is_key_completed('compsniper', 'research_sold:rtx 3090', now_dt=dt))
            # 91st call MUST be blocked (hard buffer below 100/mo free limit)
            ok2, reason = qm.can_spend('compsniper', calls=1, now_dt=dt)
            self.assertFalse(ok2)
            self.assertIn('cap reached', reason)

            # API.SH credit cap at 900/1000
            qm.record_spend('apish_pcpartpicker', calls=900, credits=900, now_dt=dt)
            ok3, _ = qm.can_spend('apish_pcpartpicker', calls=0, credits=1, now_dt=dt)
            self.assertFalse(ok3)

    def test_push_log_records_instant_and_digest_including_restricted(self):
        import hunter
        from decimal import Decimal
        ledger = hunter.Ledger(self.db_path)
        try:
            d = hunter.Deal(
                'eBay', 'itm1', 'NVIDIA GeForce RTX 3090 24GB FE', 'https://www.ebay.com/itm/1',
                Decimal('599.00'), condition='used_good', shipping=Decimal('15.00'),
                restricted=True, retailer='eBay',
            )
            d.category = 'local_ai_gpu'
            d.matched_model = 'rtx-3090-24gb-desktop'
            d.valuation = {'tier': 'marketplace_live_listing', 'confidence': 'medium', 'discount': Decimal('22.5')}
            ledger.mark(d)
            ledger.record_push(d, delivery_type='instant', reason='单平台多卖家低价', now_ts=1796600000)
            # Restricted item still NOT written to sent or price_history
            self.assertEqual(ledger.db.execute('SELECT COUNT(*) FROM sent').fetchone()[0], 0)
            self.assertEqual(ledger.db.execute('SELECT COUNT(*) FROM price_history').fetchone()[0], 0)
            # Push log records the sent notification cleanly for personal statistics
            recent = ledger.recent_pushes(limit=5)
            self.assertEqual(len(recent), 1)
            self.assertEqual(recent[0]['source'], 'eBay')
            self.assertEqual(recent[0]['model_id'], 'rtx-3090-24gb-desktop')
            self.assertEqual(recent[0]['delivery_type'], 'instant')
            self.assertEqual(recent[0]['discount_pct'], '22.5')
            # Restart-safe dedup: same price suppressed; tiered drops re-allowed
            self.assertTrue(ledger.already_pushed_same_price(d))
            # High-value ($1000 -> $975, 2.5% but $25 drop) -> re-allowed!
            d_hi = hunter.Deal('eBay', 'hi1', 'RTX 4090', 'https://www.ebay.com/itm/hi1', Decimal('1000.00'), condition='used_good', shipping=Decimal('0.00'), restricted=True, retailer='eBay')
            ledger.record_push(d_hi, delivery_type='instant', now_ts=1796600000)
            d_hi_drop = hunter.Deal('eBay', 'hi1', 'RTX 4090', 'https://www.ebay.com/itm/hi1', Decimal('975.00'), condition='used_good', shipping=Decimal('0.00'), restricted=True, retailer='eBay')
            self.assertFalse(ledger.already_pushed_same_price(d_hi_drop))
            # Low-price Homelab ($20 -> $16, 20% drop of $4) -> re-allowed!
            d_lo = hunter.Deal('eBay', 'lo1', 'HP T640 Thin Client', 'https://www.ebay.com/itm/lo1', Decimal('20.00'), condition='used_good', shipping=Decimal('0.00'), restricted=True, retailer='eBay')
            ledger.record_push(d_lo, delivery_type='instant', now_ts=1796600000)
            d_lo_drop = hunter.Deal('eBay', 'lo1', 'HP T640 Thin Client', 'https://www.ebay.com/itm/lo1', Decimal('16.00'), condition='used_good', shipping=Decimal('0.00'), restricted=True, retailer='eBay')
            self.assertFalse(ledger.already_pushed_same_price(d_lo_drop))
            # Different matched_model at same price in same Slickdeals post -> NOT merged
            import reporting
            s_a = hunter.Deal('Feed:Slickdeals-Frontpage', 'sa', 'Model A', 'https://slickdeals.net/f/20499999-multi', Decimal('599.00'), condition='new', matched_model='ipad-pro-11-m4-256-wifi')
            s_b = hunter.Deal('Feed:Slickdeals-Frontpage', 'sb', 'Model B', 'https://slickdeals.net/f/20499999-multi', Decimal('599.00'), condition='new', matched_model='macbook-air-13-m4-16-256')
            self.assertNotEqual(reporting.listing_key(s_a), reporting.listing_key(s_b))
        finally:
            ledger.db.close()

    def test_slickdeals_post_id_dedup_multiprice_split_and_merchant_trace(self):
        import hunter
        import reporting
        import sources
        from decimal import Decimal

        # 1. Slickdeals post 20488362 across Frontpage & PopDeals with different slugs/UTM -> SAME listing_key
        d1 = hunter.Deal('Feed:Slickdeals-Frontpage', 'u1', '14.2" MacBook Pro M4 Pro 24GB 512GB', 'https://slickdeals.net/f/20488362-14-2-apple-macbook-pro?utm_source=rss&utm_content=fp', Decimal('1559.20'), condition='new')
        d2 = hunter.Deal('Feed:Slickdeals-PopDeals', 'u2', 'Apple 2024 MacBook Pro M4 Pro 24GB', 'https://slickdeals.net/f/20488362-apple-2024-macbook-pro-laptop?utm_source=rss&utm_content=ht', Decimal('1559.20'), condition='new')
        self.assertEqual(reporting.listing_key(d1), reporting.listing_key(d2))
        self.assertEqual(len(reporting.unique([d1, d2])), 1)

        # 2. HP OmniBook X multi-price & condition split ($649 new vs $449.99 open_box)
        variants = sources.split_multi_price_variants(
            'HP OmniBook X 14" 2K OLED $649 or Open-Box Excellent $449.99',
            'https://slickdeals.net/f/20485002-hp-omnibook-x-649-or-open-box-excellent-449-99',
            Decimal('650.00'), 'open_box', hunter.money,
        )
        self.assertEqual(len(variants), 2)
        self.assertEqual(variants[0]['condition'], 'new')
        self.assertEqual(variants[0]['price'], Decimal('649.00'))
        self.assertEqual(variants[1]['condition'], 'open_box')
        self.assertEqual(variants[1]['price'], Decimal('449.99'))

        # 3. Merchant & SKU tracing (Amazon ASIN, Best Buy SKU, @Amazon fallback)
        tr_amz = sources.extract_merchant_and_sku('Denon AVR-S570BT', 'https://slickdeals.net/f/20488791-denon', 'Link: https://www.amazon.com/dp/B0B9QF1L4K?tag=sd')
        self.assertEqual(tr_amz['merchant'], 'Amazon')
        self.assertEqual(tr_amz['merchant_sku'], 'asin:B0B9QF1L4K')
        self.assertEqual(tr_amz['source_post_id'], '20488791')

        tr_bb = sources.extract_merchant_and_sku('HP OmniBook', 'https://www.bestbuy.com/site/hp/6587801.p?skuId=6587801')
        self.assertEqual(tr_bb['merchant'], 'Best Buy')
        self.assertEqual(tr_bb['merchant_sku'], 'bbsku:6587801')

    def test_unlimited_history_retention_preserves_old_rows(self):
        import hunter
        ledger = hunter.Ledger(self.db_path, history_retention_days=0)
        try:
            old_ts = 1691378558  # 2023-08-07 (>180 days ago)
            ledger.db.execute(
                '''INSERT INTO price_history (obs_hash, model_id, canonical_url, title, source, retailer, condition, price, shipping, total, currency, observed_at, price_role)
                   VALUES ('old1', 'rtx-4090-24gb-desktop', 'https://example.com/1', 'RTX 4090', 'test', 'Amazon', 'new', '1599.00', '0.00', '1599.00', 'USD', ?, 'regular_retail')''',
                (old_ts,),
            )
            ledger.db.commit()
        finally:
            ledger.db.close()
        # Re-open with history_retention_days=0 -> old row MUST NOT be pruned!
        ledger2 = hunter.Ledger(self.db_path, history_retention_days=0)
        try:
            cnt = ledger2.db.execute("SELECT COUNT(*) FROM price_history WHERE obs_hash='old1'").fetchone()[0]
            self.assertEqual(cnt, 1)
        finally:
            ledger2.db.close()

    def test_digest_suppresses_overpriced_and_seen_count_compresses(self):
        import hunter
        from decimal import Decimal

        # 1. Overpriced item confirmed above market median (Sony A6700 -3.1%) -> suppressed from Digest
        d_over = hunter.Deal('Outlet:UsedPhotoPro', 'u1', 'Sony A6700 Body', 'https://usedphotopro.com/a6700', Decimal('1258.68'), condition='used_good', shipping=Decimal('0.00'), retailer='UsedPhotoPro', persist_history=True)
        d_over.category = 'mirrorless_camera'
        d_over.valuation = {'tier': 'completed_sales', 'confidence': 'high', 'discount': Decimal('-3.1'), 'discount_vs_market': Decimal('-3.1'), 'conservative_discount': Decimal('-8.5')}
        cfg = {'triage': {'enabled': True, 'digest_enabled': True, 'instant_min_discount': 15}}
        self.assertEqual(hunter.classify_triage(d_over, cfg), 'suppressed')

        # 2. Unchanged re-scan increments seen_count in price_history without duplicating rows
        ledger = hunter.Ledger(self.db_path, history_retention_days=0)
        try:
            ledger.record_observations_batch([(d_over, 'cam-sony-a6700-body-only')], now_ts=1796600000)
            ledger.record_observations_batch([(d_over, 'cam-sony-a6700-body-only')], now_ts=1796600600)
            row = ledger.db.execute('SELECT COUNT(*), MAX(seen_count), MIN(first_seen_at), MAX(last_seen_at) FROM price_history').fetchone()
            self.assertEqual(row[0], 1)
            self.assertEqual(row[1], 2)
            self.assertEqual(row[2], 1796600000)
            self.assertEqual(row[3], 1796600600)
        finally:
            ledger.db.close()


if __name__ == '__main__':
    unittest.main()
