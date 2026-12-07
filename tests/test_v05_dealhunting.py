import json
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog
import hunter as h
import sources
from reporting import canonical
from valuation import Valuator


class OutletAndAdapterTests(unittest.TestCase):
    def test_apple_refurb_parser_and_fnode_canonical(self):
        payload = {
            'tiles': [
                {
                    'title': 'Refurbished 13-inch MacBook Air Apple M5 chip - Silver',
                    'partNumber': 'FDH74LL/A',
                    'productDetailsUrl': '/shop/product/fdh74ll/a/refurbished-macbook?fnode=abc123',
                    'price': {
                        'priceCurrency': 'USD',
                        'currentPrice': {'raw_amount': '1099.00'},
                        'originalProductAmount': 1299.0,
                    },
                    'filters': {
                        'dimensions': {
                            'tsMemorySize': '16gb',
                            'dimensionCapacity': '512gb',
                            'dimensionScreensize': '13inch',
                            'dimensionRelYear': '2026',
                        }
                    },
                }
            ]
        }
        html_doc = f'<script>window.REFURB_GRID_BOOTSTRAP = {json.dumps(payload)};</script>'
        deals = list(sources.parse_apple_refurb_html(html_doc, 'mac', h.money, h.url_ok, h.Deal))
        self.assertEqual(len(deals), 1)
        d = deals[0]
        self.assertEqual(d.condition, 'refurbished')
        self.assertEqual(d.price_role, 'outlet_refurb')
        self.assertEqual(d.official_msrp, h.D('1299.00'))
        self.assertEqual(canonical(d.url), 'https://www.apple.com/shop/product/fdh74ll/a/refurbished-macbook')
        v = Valuator({'catalog': Path(__file__).resolve().parents[1] / 'inputs/catalog.example.json', 'sales': Path(__file__).resolve().parents[1] / 'inputs/sales.json'})
        self.assertEqual(v.match_deal(d), 'macbook-air-13-m5-16-512')

    def test_corsair_woot_reddit_and_sales_import(self):
        corsair_html = '<script type="application/ld+json">{"@type":"ItemList","itemListElement":[{"item":{"name":"SF1000 PSU (Refurbished)","url":"https://www.corsair.com/us/en/p/sf1000","offers":{"price":"184.99","priceCurrency":"USD"}}}]}</script>'
        c_deals = list(sources.parse_corsair_refurb_html(corsair_html, h.money, h.url_ok, h.Deal))
        self.assertEqual(len(c_deals), 1)
        self.assertEqual(c_deals[0].price_role, 'outlet_refurb')

        woot_obj = {'Items': [{'OfferId': 'w1', 'Title': 'OLED Monitor', 'Url': 'https://electronics.woot.com/offers/x', 'SalePrice': 399.99, 'ListPrice': 699.99, 'Condition': 'Open Box', 'IsSoldOut': False}, {'OfferId': 'w2', 'Title': 'Sold Out', 'Url': 'https://electronics.woot.com/offers/y', 'SalePrice': 100, 'IsSoldOut': True}]}
        w_deals = list(sources.parse_woot_items(woot_obj, 'Electronics', h.money, h.url_ok, h.Deal))
        self.assertEqual(len(w_deals), 1)
        self.assertEqual(w_deals[0].condition, 'open_box')
        self.assertEqual(w_deals[0].official_msrp, h.D('699.99'))

        reddit_obj = {'data': {'children': [
            {'data': {'id': 'r1', 'title': '[USA-CA][H] MacBook Pro 14 M4 16GB 512GB [W] $850 shipped', 'permalink': '/r/appleswap/comments/r1/x/', 'link_flair_text': 'Selling'}},
            {'data': {'id': 'r2', 'title': '[USA-CA][H] MacBook Pro [W] $800', 'permalink': '/r/appleswap/comments/r2/y/', 'link_flair_text': 'Closed'}},
        ]}}
        r_deals = list(sources.parse_reddit_listing(reddit_obj, 'appleswap', h.money, h.url_ok, h.Deal))
        self.assertEqual(len(r_deals), 1)
        self.assertEqual(r_deals[0].price, h.D('850.00'))
        self.assertEqual(r_deals[0].price_role, 'used_p2p')

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            cat_p = p / 'cat.json'
            sales_p = p / 'sales.json'
            csv_p = p / 'terapeak.csv'
            cat_p.write_text(json.dumps(catalog.build()))
            sales_p.write_text('[]')
            csv_p.write_text('Title,Sold price,Shipping,Condition,Date,Item ID\nMacBook Pro 14 M4 16GB 512GB,$920.00,$0,Used,2026-12-01,ebay-111\n')
            res = sources.import_sales_file(csv_p, sales_p, Valuator, cat_p)
            self.assertEqual(res['added'], 1)
            res2 = sources.import_sales_file(csv_p, sales_p, Valuator, cat_p)
            self.assertEqual(res2['added'], 0)


class ValuationAntiBiasAndTriageTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.p = Path(self.t.name)
        (self.p / 'c.json').write_text(json.dumps(catalog.build()))
        (self.p / 's.json').write_text('[]')
        self.ledger = h.Ledger(self.p / 'db.sqlite')
        self.addCleanup(self.ledger.db.close)
        self.v = Valuator({'catalog': self.p / 'c.json', 'sales': self.p / 's.json', 'history_min_samples': 3})

    def test_self_exclusion_duplicate_collapse_and_condition_isolation(self):
        now = int(time.time())
        # Two different aggregators post the SAME Amazon $1,199 deal on different days within 3 days
        for idx, (src, dt_off) in enumerate([('Feed:DN-Apple', 0), ('Feed:9to5Toys', 3600)]):
            obs = h.Deal(src, f'id{idx}', 'MacBook Air 15 M5 16GB 512GB', f'https://example.invalid/amz-{idx}', h.D('1199'), condition='new', shipping=h.D('0'), retailer='Amazon', persist_history=True, price_role='promo_listing')
            self.ledger.record_observation(obs, model_id='macbook-air-15-m5-16-512', now_ts=now - 86400 - dt_off)
        # Different condition ('refurbished') must NEVER enter 'new' baseline
        refurb = h.Deal('Outlet:AppleRefurb', 'ref1', 'MacBook Air 15 M5 16GB 512GB', 'https://example.invalid/ref1', h.D('950'), condition='refurbished', shipping=h.D('0'), retailer='Apple Refurbished', persist_history=True, price_role='outlet_refurb')
        self.ledger.record_observation(refurb, model_id='macbook-air-15-m5-16-512', now_ts=now - 2 * 86400)

        # Candidate at Amazon $1,199: duplicate Amazon $1,199 posts collapse to 1 (and self-excluded!), refurb excluded -> < 3 samples -> Unvalued!
        cand = h.Deal('Feed:AppleInsider', 'c1', 'MacBook Air 15 M5 16GB 512GB', 'https://example.invalid/amz-new', h.D('1199'), condition='new', shipping=h.D('0'), retailer='Amazon')
        hist = self.ledger.query_history('macbook-air-15-m5-16-512', 'new', canonical(cand.url), now_ts=now)
        res = self.v.evaluate_tiers(cand, history_rows=hist, peer_rows=[], now_ts=now)
        self.assertEqual(res['tier'], 'unvalued')

        # Tier 3 must reject unknown empty retailer vs known retailer
        cand_no_ret = h.Deal('Feed:AppleInsider', 'c2', 'MacBook Air 15 M5 16GB 512GB', 'https://example.invalid/ai', h.D('1199'), condition='new', shipping=h.D('0'), retailer='')
        peers = [{'canonical_url': 'https://example.invalid/mr', 'retailer': 'Amazon', 'condition': 'new', 'price': '1199', 'total': '1199', 'observed_at': now}]
        self.assertEqual(self.v.evaluate_tiers(cand_no_ret, peer_rows=peers, now_ts=now)['tier'], 'unvalued')

    def test_promo_bias_separation_and_triage_digest(self):
        now = int(time.time())
        for i, pr in enumerate(['1299', '1349', '1399']):
            obs = h.Deal('Outlet:AppleRefurb', f'o{i}', 'MacBook Air 13 M5 16GB 512GB', f'https://example.invalid/o{i}', h.D(pr), condition='refurbished', shipping=h.D('0'), retailer='Apple Refurbished', persist_history=True, price_role='outlet_refurb')
            self.ledger.record_observation(obs, model_id='macbook-air-13-m5-16-512', now_ts=now - (i + 4) * 86400)

        cand = h.Deal('Outlet:AppleRefurb', 'o-low', 'MacBook Air 13 M5 16GB 512GB', 'https://example.invalid/olow', h.D('1049'), condition='refurbished', shipping=h.D('0'), retailer='Apple Refurbished', official_msrp=h.D('1399'), price_role='outlet_refurb')
        hist = self.ledger.query_history('macbook-air-13-m5-16-512', 'refurbished', canonical(cand.url), now_ts=now)
        res = self.v.evaluate_tiers(cand, history_rows=hist, now_ts=now)
        self.assertEqual(res['tier'], 'observed_history')
        self.assertFalse(res['promo_biased'])
        cand.valuation = res

        cfg = {'triage': {'enabled': True, 'instant_min_discount': 15, 'instant_msrp_min_discount': 20, 'digest_enabled': True, 'digest_hour_utc': 2}}
        self.assertEqual(h.classify_triage(cand, cfg), 'digest')

        ordinary = h.Deal('Feed:DN', 'ord', 'Dell XPS 13 Laptop', 'https://example.invalid/ord', h.D('899'), condition='new')
        self.assertEqual(h.classify_triage(ordinary, cfg), 'digest')
        self.ledger.queue_digest(ordinary, 'Unvalued', now_ts=now)
        with patch('hunter.send') as mock_send:
            sent_n = h.maybe_send_digest(cfg, self.ledger, dry=False, now_dt=datetime(2026, 12, 6, 2, 0, tzinfo=timezone.utc))
            self.assertEqual(sent_n, 1)
            mock_send.assert_called_once()
            self.assertIn('每日优惠汇总', mock_send.call_args.args[0])

    def test_legacy_sqlite_migration_preserves_data(self):
        legacy_db = self.p / 'legacy.sqlite'
        c = sqlite3.connect(legacy_db)
        c.execute('CREATE TABLE sent (key TEXT PRIMARY KEY, t INTEGER NOT NULL)')
        c.execute('INSERT INTO sent VALUES ("keep-key", ?)', (int(time.time()),))
        c.execute('''CREATE TABLE price_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, obs_hash TEXT UNIQUE NOT NULL, model_id TEXT,
            canonical_url TEXT NOT NULL, title TEXT NOT NULL, source TEXT NOT NULL, retailer TEXT NOT NULL,
            condition TEXT NOT NULL, price TEXT NOT NULL, shipping TEXT, total TEXT NOT NULL,
            currency TEXT NOT NULL, promo_reference TEXT, observed_at INTEGER NOT NULL)''')
        c.execute('INSERT INTO price_history (obs_hash, model_id, canonical_url, title, source, retailer, condition, price, total, currency, observed_at) VALUES ("h1","m1","https://example.invalid/1","T","S","R","new","100","100","USD",?)', (int(time.time()),))
        c.commit()
        c.close()

        migrated = h.Ledger(legacy_db)
        self.addCleanup(migrated.db.close)
        counts = migrated.counts()
        self.assertEqual(counts['sent_count'], 1)
        self.assertEqual(counts['history_count'], 1)

    def test_real_false_price_guards_and_studio_display(self):
        o1 = h.extract_feed_offer("Apple's (RED) AirPods Max 2 Drop $100 as MacBook and iPhone Black Friday Deals Stick Around")
        self.assertTrue(o1['is_roundup'])
        self.assertIsNone(o1['price'])

        o2 = h.extract_feed_offer('Wild $400+ price drop hits most affordable 13-inch M5 iPad Pro (All-time low)')
        self.assertIsNone(o2['price'])

        o3 = h.extract_feed_offer('This weekend’s best Apple deals: AirPods 5 $99 all-time low, Silver (RED) Max 2 $100 off, MacBook $400 off, more')
        self.assertTrue(o3['is_roundup'])
        self.assertIsNone(o3['price'])

        cfg = {'rules': [{'include': ['Studio Display'], 'max_price': 2000}], 'triage': {'enabled': True, 'digest_enabled': True}}
        sd = h.Deal('Outlet:AppleRefurb-accessories', 'FYJK3LL/A', 'Refurbished Apple Studio Display, Nano-texture glass, Tilt adjustable stand', 'https://www.apple.com/shop/product/fyjk3ll/a/x', h.D('1489'), condition='refurbished', shipping=h.D('0'), official_msrp=h.D('1899'), price_role='outlet_refurb')
        self.assertTrue(h.qualifies(sd, cfg))
        # Routine ~21.6% official refurb off-MSRP (without historical drop/Watchlist) must NOT false-trigger instant alerts
        self.assertEqual(h.classify_triage(sd, cfg), 'digest')
        v = Valuator({'catalog': Path(__file__).resolve().parents[1] / 'inputs/catalog.example.json', 'sales': Path(__file__).resolve().parents[1] / 'inputs/sales.json'})
        self.assertEqual(v.match_deal(sd), 'apple-studio-display-nano-tilt')
        xdr = h.Deal('Outlet:AppleRefurb-accessories', 'XDR1', 'Refurbished Studio Display XDR - Nano-texture glass - Tilt- and height-adjustable stand', 'https://www.apple.com/shop/product/xdr', h.D('3059'), condition='refurbished')
        self.assertEqual(v.match_deal(xdr), 'apple-studio-display-xdr-nano')
        ipad_w = h.Deal('Outlet:AppleRefurb-ipad', 'W1', 'Refurbished 11-inch iPad Air (M3) Wi-Fi 128GB - Space Gray', 'https://www.apple.com/shop/product/w1', h.D('589'), condition='refurbished')
        ipad_c = h.Deal('Outlet:AppleRefurb-ipad', 'C1', 'Refurbished 11-inch iPad Air (M3) Wi-Fi + Cellular 128GB - Space Gray', 'https://www.apple.com/shop/product/c1', h.D('709'), condition='refurbished')
        self.assertEqual(v.match_deal(ipad_w), 'ipad-air-11-m3-128-wifi')
        self.assertEqual(v.match_deal(ipad_c), 'ipad-air-11-m3-128-cellular')


if __name__ == '__main__':
    unittest.main()
