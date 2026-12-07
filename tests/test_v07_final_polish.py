import json
import sys
import tempfile
import time
import unittest
import urllib.error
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


class FinalPolishTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.p = Path(self.t.name)
        (self.p / 'cat.json').write_text(json.dumps(catalog.build()))
        (self.p / 'sales.json').write_text('[]')
        self.ledger = h.Ledger(self.p / 'db.sqlite')
        self.addCleanup(self.ledger.db.close)

    def test_seller_hub_orders_csv_never_high_confidence_nor_market_wide(self):
        csv_p = self.p / 'orders.csv'
        rows = ['Order Number,Item Number,Item Title,Sold For,Shipping And Handling,Sale Date']
        today = datetime.now().strftime('%Y-%m-%d')
        for i in range(6):
            rows.append(f'01-0000{i}-99999,11122233344{i},"MacBook Air 13 M4 16GB 256GB","${780 + i * 5}.00","$0.00","{today}"')
        csv_p.write_text('\n'.join(rows), encoding='utf8')

        res = sources.import_sales_file(csv_p, self.p / 'sales.json', Valuator, self.p / 'cat.json')
        self.assertEqual(res['added'], 6)
        saved = json.loads((self.p / 'sales.json').read_text())
        self.assertEqual(saved[0]['evidence_source'], 'ebay_seller_account_orders')
        self.assertEqual(saved[0]['market_representativeness'], 'personal_seller_account_only')

        val = Valuator({'catalog': self.p / 'cat.json', 'sales': self.p / 'sales.json'})
        deal = h.Deal('Authorized input', 'd1', 'MacBook Air 13 M4 16GB 256GB', 'https://deals.local/m4', D('620'), condition='used_good', shipping=D('0'))
        est = val.evaluate_tiers(deal)
        self.assertEqual(est['tier'], 'completed_sales')
        self.assertEqual(est['confidence'], 'low')
        self.assertTrue(est['account_orders_only'])
        self.assertIsNone(est['market_discount'])
        self.assertIn('个人账户', est['label'])

    def test_manual_product_research_benchmark_no_fabricated_median(self):
        bid = self.ledger.add_research_benchmark({
            'model_id': 'macbook-air-13-m4-16-256',
            'specs': 'MacBook Air 13 M4 16GB 256GB',
            'condition': 'used_good',
            'avg_price': '780',
            'median_price': '',
            'min_price': '690',
            'max_price': '860',
            'sample_count': 12,
            'date_range': '2026-09-07 ~ 2026-12-05',
            'evidence_source': 'eBay Product Research (Terapeak)',
        })
        self.assertGreater(bid, 0)
        rows = self.ledger.list_research_benchmarks()
        self.assertIsNone(rows[0]['median_price'])

        val = Valuator({'catalog': self.p / 'cat.json', 'sales': self.p / 'sales.json'})
        deal = h.Deal('Feed:DN', 'd2', 'MacBook Air 13 M4 16GB 256GB', 'https://amazon.com/dp/B099', D('599'), condition='used_good', shipping=D('0'), retailer='Amazon')
        ev = val.evaluate_tiers(deal, research_rows=rows)
        self.assertEqual(ev['tier'], 'completed_sales')
        self.assertEqual(ev['benchmark_kind'], 'manual_product_research')
        self.assertIsNone(ev['median_price'])
        self.assertEqual(ev['confidence'], 'low')
        self.assertIn('无中位数', ev['label'])

    def test_verify_distinction_and_safe_http_redirects(self):
        # Safe redirect from promo tracking URL -> actual merchant page (amazon.com)
        d_redir = h.Deal('Feed:DealNews-Apple', 'x1', 'Mac mini M4', 'https://www.dealnews.com/go/123', D('499'), condition='new')

        def fake_fetch_redir(u):
            return ('https://www.amazon.com/dp/B0DM1234', '<html>Apple Mac mini M4 Desktop - $499.00 In Stock Free Shipping</html>')

        rv = sources.verify_deal_live(d_redir, fake_fetch_redir)
        self.assertEqual(rv['status'], 'retailer_verified_ok')
        self.assertEqual(rv['verified_by'], 'retailer')
        self.assertEqual(rv['final_url'], 'https://www.amazon.com/dp/B0DM1234')

        # 3rd-party promo blog must NOT be treated as retailer stock verification
        d_blog = h.Deal('Feed:MacRumors', 'x2', 'AirPods 5', 'https://www.macrumors.com/2026/12/airpods-99/', D('99'), condition='new')
        rv2 = sources.verify_deal_live(d_blog, lambda u: ('https://www.macrumors.com/2026/12/airpods-99/', '<html>AirPods 5 drop to $99 on Amazon</html>'))
        self.assertEqual(rv2['status'], 'promo_source_verified')
        self.assertEqual(rv2['verified_by'], 'promo_source')
        self.assertIn('非零售商', rv2['note'])

        # verify_fetch_text must block SSRF redirects to loopback/metadata IPs
        self.assertFalse(h._safe_public_host('http://127.0.0.1/admin'))
        self.assertFalse(h._safe_public_host('http://169.254.169.254/latest/meta-data/'))
        with patch.object(h.OPENER, 'open') as m_open:
            redir = urllib.error.HTTPError('https://dealnews.com/go', 302, 'Found', {'Location': 'http://127.0.0.1:8080/secret'}, None)
            m_open.side_effect = redir
            with self.assertRaises(h.FetchError):
                h.verify_fetch_text('https://8.8.8.8/redirect')

    def test_watchlist_drives_differentiated_scheduler_and_same_day_strict_separation(self):
        # Authorized & keyed Best Buy gets accelerated to 180s by Watchlist, while Apple stays >=900s!
        self.ledger.add_watchlist({
            'name': 'Fast BestBuy M4',
            'keywords': 'MacBook Pro M4',
            'target_price': '1300',
            'retailers': 'Best Buy',
            'scan_interval_seconds': 180,
        })
        wl = self.ledger.list_watchlist(enabled_only=True)
        bb_src = {'type': 'bestbuy', 'name': 'bestbuy', 'enabled': True, 'authorized': True, 'min_interval_seconds': 900}
        apple_src = {'type': 'apple_refurbished', 'name': 'AppleRefurbished', 'enabled': True, 'authorized': True, 'min_interval_seconds': 1800}
        self.assertEqual(h.compute_effective_source_interval(bb_src, wl, {'ready': True}), 180)
        self.assertEqual(h.compute_effective_source_interval(apple_src, wl, {'ready': True}), 1800)

        now = int(time.time())
        self.ledger.mark_source_polled('bestbuy:bestbuy', now_ts=now - 190)
        self.ledger.mark_source_polled('apple_refurbished:AppleRefurbished', now_ts=now - 190)
        cfg = {'interval_seconds': 900, 'sources': [bb_src, apple_src], 'rules': [{'include': ['macbook']}], 'valuation': {'enabled': False}}
        # Without API key, Best Buy stays at 900s floor; with API key + authorized, accelerates to 180s
        self.assertGreater(h.next_wakeup_seconds(cfg, self.ledger, now_ts=now), 180)
        with patch.dict('os.environ', {'BESTBUY_API_KEY': 'test'}):
            self.assertLessEqual(h.next_wakeup_seconds(cfg, self.ledger, now_ts=now), 180)
            with patch('hunter.bestbuy', return_value=iter([])) as m_bb, patch('sources.apple_refurbished') as m_ap:
                h.scan(cfg, self.ledger, h.Ebay(), dry=True, respect_intervals=True)
                m_bb.assert_called_once()
                m_ap.assert_not_called()

        # Strict separation: 3 DIFFERENT retailers on the SAME DAY must NEVER produce observed_history (Tier 2)!
        val = Valuator({'catalog': self.p / 'cat.json', 'sales': self.p / 'sales.json', 'history_min_samples': 3})
        same_day_ts = int(datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc).timestamp())
        hist_same_day = [
            {'canonical_url': 'https://amazon.com/1', 'source': 'Feed:DN', 'retailer': 'Amazon', 'condition': 'new', 'price': '1199', 'total': '1199', 'observed_at': same_day_ts - 3600, 'price_role': 'regular_retail'},
            {'canonical_url': 'https://bestbuy.com/2', 'source': 'Feed:9to5', 'retailer': 'Best Buy', 'condition': 'new', 'price': '1199', 'total': '1199', 'observed_at': same_day_ts - 1800, 'price_role': 'regular_retail'},
            {'canonical_url': 'https://walmart.com/3', 'source': 'Feed:SD', 'retailer': 'Walmart', 'condition': 'new', 'price': '1189', 'total': '1189', 'observed_at': same_day_ts - 600, 'price_role': 'regular_retail'},
        ]
        cand = h.Deal('Feed:MR', 'c9', 'MacBook Air 15 M5 16GB 512GB', 'https://bhphotovideo.com/c9', D('999'), condition='new', shipping=D('0'), retailer='B&H')
        res = val.evaluate_tiers(cand, history_rows=hist_same_day, peer_rows=hist_same_day, now_ts=same_day_ts)
        self.assertEqual(res['tier'], 'cross_retailer_live')
        self.assertIsNone(res['history_discount'])
        self.assertIn('非长期历史', res['label'])

    def test_ops_metrics_feedback_and_webui_integration(self):
        self.ledger.record_run_metrics({
            'mode': 'LIVE', 'discovered': 120, 'qualified': 25, 'instant_sent': 2,
            'queued_digest': 20, 'blocked_stale': 3, 'errors': 0, 'avg_latency_sec': 42.5,
            'verify_breakdown': {'retailer_verified_ok': 1, 'expired_or_oos': 3, 'promo_source_verified': 1},
            'source_contributions': {'apple_refurbished:Apple': {'discovered': 50, 'qualified': 10, 'instant': 1, 'blocked': 1, 'errors': 0}},
        })
        ov = self.p / 'ov.json'
        srv = webui.start_server(
            '127.0.0.1', 0,
            lambda: h.build_ui_state({'sources': [], 'rules': [], 'triage': {'digest_max_items': 10}}, self.ledger),
            ov, lambda: True, ledger=self.ledger,
        )
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        req = urllib.request.Request(
            f'http://127.0.0.1:{port}/api/feedback',
            data=json.dumps({'deal_key': 'k1', 'title': 'Wrong Model', 'source': 'Feed:DN', 'reason': 'mismatch'}).encode(),
            headers={'Content-Type': 'application/json'}, method='POST',
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertTrue(json.loads(r.read())['ok'])
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/', timeout=5) as r:
            html_doc = r.read().decode()
            self.assertIn('120 / 25', html_doc)
            self.assertIn('42.5s', html_doc)
            self.assertIn('24h Per-Source Effectiveness Contribution', html_doc)
            self.assertIn('Manual Product Research Benchmarks', html_doc)

    def test_standalone_migrate_db_preserves_legacy_rows(self):
        import sqlite3
        import migrate_db
        mig_p = self.p / 'mig_test.sqlite'
        conn = sqlite3.connect(mig_p)
        conn.execute('CREATE TABLE sent (key TEXT PRIMARY KEY, t INTEGER NOT NULL)')
        conn.execute('INSERT INTO sent VALUES ("k-keep", 1700000000)')
        conn.execute('''CREATE TABLE price_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, obs_hash TEXT UNIQUE NOT NULL, model_id TEXT,
            canonical_url TEXT NOT NULL, title TEXT NOT NULL, source TEXT NOT NULL, retailer TEXT NOT NULL,
            condition TEXT NOT NULL, price TEXT NOT NULL, shipping TEXT, total TEXT NOT NULL,
            currency TEXT NOT NULL, promo_reference TEXT, observed_at INTEGER NOT NULL)''')
        conn.execute('INSERT INTO price_history (obs_hash, model_id, canonical_url, title, source, retailer, condition, price, total, currency, observed_at) VALUES ("hkeep","m1","https://apple.com/x","Mac","S","Apple","refurbished","999","999","USD",1700000000)')
        conn.commit()
        conn.close()

        res = migrate_db.migrate(mig_p)
        self.assertEqual(res['integrity'], 'ok')
        self.assertEqual(res['tables']['sent'], 1)
        self.assertEqual(res['tables']['price_history'], 1)
        self.assertIn('research_benchmarks', res['tables'])
        self.assertIn('feedback', res['tables'])


if __name__ == '__main__':
    unittest.main()
