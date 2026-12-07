import json
import sys
import tempfile
import time
import unittest
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog
import hunter as h
import sources
import webui
from reporting import canonical
from valuation import Valuator


class V06CoreTests(unittest.TestCase):
    def test_real_alert_accessory_titles_cannot_trigger_homelab_budget(self):
        accessories = (
            'HumanCentric Dual VESA Sleeve Mount Dell OptiPlex Micro 101-2110 NEW Open Box',
            'Lenovo ThinkCentre Tiny DVD Super Multi Drive USB Writer Optical Burner',
            'Original Lenovo 135W Power Adapter 20V 6.75A Slim Tip ThinkPad ThinkCentre Tiny',
            'AC Adapter Power Supply For Lenovo ThinkCentre M73 M93p; Tiny-in-One 23 Desktop',
            'Lenovo ThinkCentre CPU Fan Cooler 03T9949 M73 M83 M93p Mini Tiny Micro PC',
            'LENOVO ThinkCentre M73 M93p Tiny LGA 1150/Socket Heatsink Grade A 03T9950',
            'Lenovo ThinkCentre Tiny M715q/M720q/M910q 1U 10-Inch Rack Mount',
            '65W Adapter for HP T530 T630 T730 Thin Client 65 Watt Power Supply 741346-001',
            '90W 19.5V 4.62A Power Cord for HP Thin Client t530 t630 t640 t740 4.5mm',
            '65W AC Charger for HP Thin Client t530 t630 t640 t520 t620 t730 Power',
        )
        cfg = {'triage': {'enabled': True}, 'rules': [{'include': ['.']}]}
        for title in accessories:
            with self.subTest(title=title):
                d = h.Deal('eBay', 'listing', title, 'https://www.ebay.com/itm/123', D('15'), shipping=D('0'), restricted=True)
                h.enrich_deal_domain(d, cfg=cfg)
                self.assertFalse(h.qualifies(d, cfg))
                self.assertEqual(h.classify_triage(d, cfg), 'suppressed')
        host = h.Deal('eBay', 'host', 'Dell OptiPlex 5070 Micro with 65W AC Adapter', 'https://www.ebay.com/itm/456', D('25'), shipping=D('0'), restricted=True)
        h.enrich_deal_domain(host, cfg=cfg)
        self.assertEqual(host.category, 'budget_homelab')
        self.assertEqual(h.classify_triage(host, cfg), 'instant')

    def test_uncapped_watchlist_and_evidence_required_for_instant_notification(self):
        rule = {'name': 'Uncapped GPU', 'keywords': 'RTX 5090'}
        d = h.Deal('Feed:Example', 'gpu', 'RTX 5090', 'https://example.org/listing', D('1900'), shipping=D('0'))
        cfg = {'triage': {'enabled': True, 'instant_min_discount': 15}}
        d.watchlist_hits = h.match_watchlist(d, [rule])
        self.assertEqual(d.watchlist_hits[0]['target_price'], None)
        self.assertEqual(h.classify_triage(d, cfg), 'digest')
        d.restricted = True
        self.assertEqual(h.classify_triage(d, cfg), 'suppressed')
        d.restricted = False
        d.valuation = {'tier': 'observed_history', 'confidence': 'medium', 'market_ref': D('2400'), 'history_discount': D('18')}
        self.assertEqual(h.classify_triage(d, cfg), 'instant')
        d.valuation['single_source_bias'] = True
        self.assertEqual(h.classify_triage(d, cfg), 'digest')

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.p = Path(self.t.name)
        (self.p / 'cat.json').write_text(json.dumps(catalog.build()))
        (self.p / 'sales.json').write_text('[]')
        self.ledger = h.Ledger(self.p / 'db.sqlite')
        self.addCleanup(self.ledger.db.close)
        self.v = Valuator({'catalog': self.p / 'cat.json', 'sales': self.p / 'sales.json', 'history_min_samples': 3})

    def test_watchlist_specs_and_webui_crud(self):
        wid = self.ledger.add_watchlist({
            'name': 'M4 Air Workhorse',
            'keywords': 'MacBook Air M4',
            'target_price': '899',
            'min_ram_gb': 16,
            'min_ssd_gb': 512,
            'conditions': 'new,refurbished',
            'retailers': 'Amazon,Apple',
            'scan_interval_seconds': 600,
        })
        rules = self.ledger.list_watchlist(enabled_only=True)
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]['id'], wid)

        bad_ram = h.Deal('Feed:9to5', '1', 'MacBook Air 13 M4 8GB/512GB', 'https://deals.local/1', D('799'), condition='new', shipping=D('0'), retailer='Amazon')
        self.assertEqual(h.match_watchlist(bad_ram, rules), [])

        too_pricy = h.Deal('Feed:9to5', '2', 'MacBook Air 13 M4 16GB/512GB', 'https://deals.local/2', D('949'), condition='new', shipping=D('0'), retailer='Amazon')
        self.assertEqual(h.match_watchlist(too_pricy, rules), [])

        good = h.Deal('Feed:9to5', '3', 'MacBook Air 13 M4 24GB 1TB SSD', 'https://deals.local/3', D('879'), condition='new', shipping=D('0'), retailer='Amazon')
        hits = h.match_watchlist(good, rules)
        self.assertEqual(len(hits), 1)
        good.watchlist_hits = hits
        self.assertEqual(h.classify_triage(good, {'triage': {'enabled': True}}), 'digest')

        ov_path = self.p / 'overrides.json'
        srv = webui.start_server(
            '127.0.0.1',
            0,
            lambda: h.build_ui_state(json.loads((Path(__file__).resolve().parents[1] / 'config.example.json').read_text()), self.ledger),
            ov_path,
            lambda: True,
            ledger=self.ledger,
            test_source_fn=lambda sid: {'ok': False, 'status': 'missing_credentials', 'missing': ['BESTBUY_API_KEY'], 'message': f'{sid} missing key'},
        )
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        req = urllib.request.Request(
            f'http://127.0.0.1:{port}/api/sources/config',
            data=json.dumps({'id': 'bestbuy:bestbuy', 'zip_code': '95014', 'max_distance_miles': 15, 'pickup_only': True}).encode(),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            res = json.loads(r.read())
            self.assertEqual(res['updated']['zip_code'], '95014')
            self.assertTrue(res['updated']['pickup_only'])
        req2 = urllib.request.Request(
            f'http://127.0.0.1:{port}/api/sources/test',
            data=json.dumps({'id': 'bestbuy:bestbuy'}).encode(),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        with urllib.request.urlopen(req2, timeout=5) as r:
            self.assertEqual(json.loads(r.read())['status'], 'missing_credentials')
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/', timeout=5) as r:
            html_doc = r.read().decode()
            self.assertIn('Custom Watchlist', html_doc)
            self.assertIn('API Quota', html_doc)

    def test_separated_signals_and_single_day_batch_rejection(self):
        now = int(time.time())
        # Single-day single-retailer 4 samples must NOT be mistaken for long-term price history
        hist_same_day = [
            {'canonical_url': f'https://apple.com/{i}', 'source': 'Outlet:AppleRefurb', 'retailer': 'Apple Refurbished', 'condition': 'refurbished', 'price': str(1200 + i * 20), 'total': str(1200 + i * 20), 'observed_at': now - i * 600, 'price_role': 'outlet_refurb'}
            for i in range(4)
        ]
        cand = h.Deal('Outlet:AppleRefurb', 'x', 'MacBook Air 13 M5 16GB 512GB', 'https://www.apple.com/shop/product/x', D('1099'), condition='refurbished', shipping=D('0'), retailer='Apple Refurbished', official_msrp=D('1299'), price_role='outlet_refurb')
        val = self.v.evaluate_tiers(cand, history_rows=hist_same_day, now_ts=now)
        self.assertEqual(val['tier'], 'unvalued')
        self.assertIsNotNone(val['msrp_discount'])
        self.assertIsNone(val['market_discount'])
        self.assertIsNone(val['history_discount'])
        cand.valuation = val
        cfg = {'triage': {'enabled': True, 'digest_enabled': True}}
        # Routine ~15.4% official refurb discount -> digest, NOT instant!
        self.assertEqual(h.classify_triage(cand, cfg), 'digest')

    def test_bestbuy_zip_store_and_distance_filter(self):
        src = {
            'type': 'bestbuy',
            'authorized': True,
            'zip_code': '95014',
            'max_distance_miles': 20,
            'store_ids': ['139', '144'],
            'pickup_only': True,
            'categories': ['abcat0400000'],
        }
        calls = []

        def fake_req(url, params=None):
            calls.append(url)
            if 'stores(area(95014,20))+products(sku=6500123)' in url:
                return {'stores': [{'storeId': 144, 'name': 'Cupertino', 'city': 'Cupertino', 'distance': 3.2}]}
            if 'stores(area(95014,20))+products(sku=6500999)' in url:
                return {'stores': [{'storeId': 999, 'name': 'Far Store', 'city': 'SJ', 'distance': 35.0}]}
            if 'stores(area(95014,20))' in url:
                return {'stores': [{'storeId': 139, 'name': 'Mountain View', 'city': 'MV', 'distance': 6.4}, {'storeId': 144, 'name': 'Cupertino', 'city': 'Cupertino', 'distance': 3.2}]}
            return {
                'results': [
                    {'sku': '6500123', 'names': {'title': 'MacBook Pro 14'}, 'links': {'web': 'https://www.bestbuy.com/site/a.p'}, 'prices': {'current': 1599}, 'offers': [{'condition': 'excellent', 'prices': {'current': 1199}}]},
                    {'sku': '6500999', 'names': {'title': 'MacBook Pro 16'}, 'links': {'web': 'https://www.bestbuy.com/site/b.p'}, 'prices': {'current': 2499}, 'offers': [{'condition': 'good', 'prices': {'current': 1799}}]},
                ]
            }

        deals = list(sources.bestbuy_scan(src, fake_req, lambda k: 'demo-key', h.parse_bestbuy))
        self.assertEqual(len(deals), 1)
        self.assertEqual(deals[0].store_id, '144')
        self.assertAlmostEqual(deals[0].distance_miles, 3.2)
        self.assertTrue(deals[0].pickup_available)

    def test_live_verification_and_top10_digest_and_sellerhub_csv(self):
        d_apple_oos = h.Deal('Outlet:AppleRefurb-mac', 'p1', 'Refurbished Mac', 'https://www.apple.com/shop/product/p1', D('999'), condition='refurbished')
        res_oos = sources.verify_deal_live(d_apple_oos, lambda u: '<html>Sorry, this item is currently unavailable</html>')
        self.assertFalse(res_oos['ok'])
        self.assertEqual(res_oos['status'], 'expired_or_oos')

        d_apple_up = h.Deal('Outlet:AppleRefurb-mac', 'p2', 'Refurbished Mac', 'https://www.apple.com/shop/product/p2', D('999'), condition='refurbished')
        res_up = sources.verify_deal_live(d_apple_up, lambda u: '{"currentPrice":{"amount":"$1,099.00","raw_amount":"1099.00"}}')
        self.assertFalse(res_up['ok'])
        self.assertEqual(res_up['status'], 'price_changed')

        d_ok = h.Deal('Feed:9to5', 'p3', 'Mac Mini M4', 'https://9to5toys.com/x', D('499'), condition='new')
        res_ok = sources.verify_deal_live(d_ok, lambda u: '<html>Mac Mini M4 for $499.00 free shipping w/ Prime Members</html>')
        self.assertTrue(res_ok['ok'])
        self.assertEqual(res_ok['status'], 'promo_source_verified')
        self.assertEqual(res_ok['verified_by'], 'promo_source')
        self.assertIn('Prime', res_ok['note'])

        # Top-10 daily digest ranking + archive overflow in DB
        now = int(time.time())
        for i in range(15):
            deal = h.Deal('Feed:DN', f'd{i}', f'Laptop Model {i}', f'https://example.org/d{i}', D(str(500 + i)), condition='new')
            deal.valuation = {'tier': 'observed_history' if i >= 12 else 'unvalued', 'confidence': 'medium', 'history_discount': D(str(10 + i)) if i >= 12 else None}
            self.ledger.queue_digest(deal, 'Test', now_ts=now + i)
        cfg = {'triage': {'enabled': True, 'digest_enabled': True, 'digest_hour_utc': 2, 'digest_max_items': 10}}
        with patch('hunter.send') as mock_send:
            sent_n = h.maybe_send_digest(cfg, self.ledger, dry=False, force=True, now_dt=datetime(2026, 12, 6, 2, 0, tzinfo=timezone.utc))
            self.assertEqual(sent_n, 10)
            body = mock_send.call_args.args[0]
            self.assertIn('Laptop Model 14', body)
            self.assertIn('队列共 15 条，精选 Top 10 条', body)
        self.assertEqual(self.ledger.counts()['digest_pending'], 0)
        self.assertEqual(len(self.ledger.recent_digest_items(30)), 15)

        # eBay Seller Hub Sold Orders CSV import
        csv_p = self.p / 'sellerhub_orders.csv'
        csv_p.write_text(
            'Order Number,Item Number,Item Title,Sold For,Shipping And Handling,Sale Date\n'
            '01-12345-67890,112233445566,"MacBook Air 13 M4 16GB 256GB","$799.00","$0.00","Dec-04-2026"\n',
            encoding='utf8',
        )
        imp = sources.import_sales_file(csv_p, self.p / 'sales.json', Valuator, self.p / 'cat.json')
        self.assertEqual(imp['added'], 1)
        self.ledger.record_api_usage('ebay', calls=2, items=5, now_ts=now)
        quota = {x['source_type']: x for x in self.ledger.api_usage_summary(now_ts=now)}
        self.assertEqual(quota['ebay']['calls_today'], 2)
        self.assertEqual(quota['ebay']['quota_remaining'], 4998)


if __name__ == '__main__':
    unittest.main()
