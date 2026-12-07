import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog
import hunter as h
import webui
from risk_ai import evaluate as ai_evaluate
from valuation import Valuator


class RealFeedAndCatalogTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        p = Path(self.t.name)
        (p / 'c.json').write_text(json.dumps(catalog.build()))
        (p / 's.json').write_text('[]')
        self.v = Valuator({'catalog': p / 'c.json', 'sales': p / 's.json'})

    def test_real_2026_catalog_matches_and_guards(self):
        # Real DealNews / MacRumors style titles + descriptions
        d1 = h.Deal(
            'Feed:DN-Apple', '1',
            'Apple MacBook Air M5 15" Laptop w/ 512GB SSD (2026) for $1,200',
            'https://example.invalid/1', h.D('1200'),
            description='Costco lists the 15" MacBook Air with the Apple M5 chip at $1,199.99 for the 16GB memory and 512GB SSD configuration.',
        )
        self.assertEqual(self.v.match_deal(d1), 'macbook-air-15-m5-16-512')

        d2 = h.Deal(
            'Feed:MacRumors', '2',
            'Amazon Just Beat Black Friday: M6 MacBook Pro Drops to New Record Low',
            'https://example.invalid/2', h.D('1749'),
            description='Amazon has introduced a new record low price on the 14-inch M6 MacBook Pro with 24GB RAM and 1TB SSD.',
        )
        self.assertEqual(self.v.match_deal(d2), 'macbook-pro-14-m6-24-1024')

        d3 = h.Deal(
            'Feed:DN-Apple', '3',
            'Open-Box Apple Mac mini Desktop (2024) w/ 512GB SSD for $719 + free shipping',
            'https://example.invalid/3', h.D('719'),
            description='Open-box Apple Mac mini M4 16GB RAM 512GB SSD drops to $719.',
        )
        self.assertEqual(self.v.match_deal(d3), 'mac-mini-m4-16-512')

        self.assertEqual(self.v.match('AirPods 5 Drop to $99 for the First Time Ever on Amazon'), 'apple-airpods-5')
        self.assertEqual(self.v.match("Apple's New (RED) AirPods Max 2 Now Available for $100 Off"), 'apple-airpods-max-2')
        self.assertEqual(self.v.match('NVIDIA RTX 5070 12GB Graphics Card'), 'rtx-5070-12gb-desktop')

        # Strict mis-match rejections
        self.assertIsNone(self.v.match('Apple MacBook Pro M6 14.2" Laptop w/ 24GB RAM'))  # missing SSD
        self.assertIsNone(self.v.match('MSI Crosshair i9 16" Gaming Laptop w/ RTX 5070 12GB'))  # laptop GPU
        self.assertIsNone(self.v.match('AirPods 5 Silicone Case Only'))  # accessory
        d_multi = h.Deal(
            'Feed:DN', '4', 'MacBook Pro 14 M6', 'https://example.invalid/4', h.D('1700'),
            description='Available in 16GB/512GB or 24GB/1TB configurations.'
        )
        self.assertIsNone(self.v.match_deal(d_multi))  # conflicting RAM/SSD in description

    def test_real_feed_extraction(self):
        o1 = h.extract_feed_offer(
            'Apple MacBook Pro M6 14" Laptop w/ 24GB RAM for $1,949 in cart + free shipping',
            'This configuration is $250 off at B&H.',
            default_condition='new',
        )
        self.assertEqual(o1['price'], h.D('1949.00'))
        self.assertEqual(o1['shipping'], h.D('0.00'))
        self.assertEqual(o1['condition'], 'new')
        self.assertEqual(o1['retailer'], 'B&H')
        self.assertFalse(o1['is_roundup'])

        o2 = h.extract_feed_offer(
            'iBUYPOWER Element Ultra 7 Gaming PC w/ RTX 5060 Ti for $1,400 + $14.99 shipping',
            'At Costco, down from $1,525.',
            default_condition='new',
        )
        self.assertEqual(o2['price'], h.D('1400.00'))
        self.assertEqual(o2['shipping'], h.D('14.99'))
        self.assertEqual(o2['retailer'], 'Costco')
        self.assertEqual(o2['promo_reference'], h.D('1525.00'))

        o3 = h.extract_feed_offer(
            "Apple's M6 MacBook Pro with 24GB RAM dips to $1,929 with Amazon bonus coupon",
            'An on-page coupon delivers bonus savings.',
            default_condition='new',
        )
        self.assertEqual(o3['price'], h.D('1929.00'))
        self.assertEqual(o3['retailer'], 'Amazon')

        o4 = h.extract_feed_offer(
            'Open-Box Apple Mac mini Desktop (2024) w/ 512GB SSD for $719 + free shipping',
            'This open-box Apple Mac mini M4 drops to $719 at eBay, $80 off the listed price of $799.',
            default_condition='new',
        )
        self.assertEqual(o4['condition'], 'open_box')
        self.assertEqual(o4['retailer'], 'eBay')
        self.assertEqual(o4['promo_reference'], h.D('799.00'))

        o5 = h.extract_feed_offer('Best Buy Top 100 Cyber Week Deals: Up to 62% off + free shipping', '', default_condition='new')
        self.assertTrue(o5['is_roundup'])
        self.assertIsNone(o5['price'])


class MultiTierValuationTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.p = Path(self.t.name)
        (self.p / 'c.json').write_text(json.dumps(catalog.build()))
        (self.p / 's.json').write_text('[]')
        self.ledger = h.Ledger(self.p / 'db.sqlite')
        self.addCleanup(self.ledger.db.close)
        self.v = Valuator({'catalog': self.p / 'c.json', 'sales': self.p / 's.json', 'history_min_samples': 3})

    def test_tier2_history_accumulation_and_restricted_guard(self):
        now = int(time.time())
        # Restricted item must NEVER enter price_history
        restricted_deal = h.Deal('Best Buy', 'bb1', 'MacBook Air 15 M5 16GB 512GB', 'https://example.invalid/bb', h.D('999'), condition='new', shipping=h.D('0'), restricted=True, persist_history=True)
        self.assertIsNone(self.ledger.record_observation(restricted_deal, model_id='macbook-air-15-m5-16-512', now_ts=now))
        self.assertEqual(self.ledger.counts()['history_count'], 0)

        # Accumulate 3 historical observations across 3 days & 2 sources
        for i, (src, ret, pr) in enumerate([
            ('Feed:DN-Apple', 'Amazon', '1299'),
            ('Feed:9to5Toys', 'Costco', '1249'),
            ('Feed:DN-Laptops', 'B&H', '1199'),
        ]):
            ts = now - (i + 1) * 86400
            obs = h.Deal(src, f'u{i}', 'MacBook Air 15 M5 16GB 512GB', f'https://example.invalid/{i}', h.D(pr), condition='new', shipping=h.D('0'), retailer=ret, persist_history=True)
            self.ledger.record_observation(obs, model_id='macbook-air-15-m5-16-512', now_ts=ts)
            # Duplicate same-day observation must be ignored (anti-inflation)
            self.ledger.record_observation(obs, model_id='macbook-air-15-m5-16-512', now_ts=ts + 600)

        self.assertEqual(self.ledger.counts()['history_count'], 3)

        cand = h.Deal('Feed:DN-Apple', 'cur', 'MacBook Air 15 M5 16GB 512GB', 'https://example.invalid/cur', h.D('1099'), condition='new', shipping=h.D('0'), retailer='Amazon', persist_history=True)
        hist = self.ledger.query_history('macbook-air-15-m5-16-512', 'new', 'https://example.invalid/cur', now_ts=now)
        res = self.v.evaluate_tiers(cand, history_rows=hist, peer_rows=[], now_ts=now)
        self.assertEqual(res['tier'], 'observed_history')
        self.assertEqual(res['n'], 3)
        self.assertTrue(res['is_hist_low'])
        self.assertEqual(res['reference'], h.D('1249.00'))

    def test_tier3_cross_retailer_and_tier4_unvalued(self):
        cand = h.Deal('Feed:DN-Apple', 'c1', 'MacBook Pro 14 M6 24GB 1TB', 'https://example.invalid/c1', h.D('1749'), condition='new', shipping=h.D('0'), retailer='Amazon')
        # Without peers or history -> Tier 4 Unvalued, still allowed when require_valuation is False
        res4 = self.v.evaluate_tiers(cand, history_rows=[], peer_rows=[])
        self.assertEqual(res4['tier'], 'unvalued')
        self.assertEqual(res4['confidence'], 'unvalued')
        cand.valuation = res4
        self.assertTrue(h.qualifies(cand, {'rules': [{'include': ['MacBook']}]}))
        self.assertFalse(h.qualifies(cand, {'rules': [{'include': ['MacBook'], 'require_valuation': True}]}))
        self.assertIn('Unvalued', h.message(cand))

        # With live peer from B&H (same condition) -> Tier 3 Cross-Retailer
        peers = [{'canonical_url': 'https://example.invalid/bh', 'source': 'Feed:AppleInsider', 'retailer': 'B&H', 'condition': 'new', 'price': '1949', 'total': '1949', 'observed_at': int(time.time())}]
        res3 = self.v.evaluate_tiers(cand, history_rows=[], peer_rows=peers)
        self.assertEqual(res3['tier'], 'cross_retailer_live')
        self.assertEqual(res3['reference'], h.D('1949'))
        cand.valuation = res3
        self.assertIn('同型号跨零售商', h.message(cand))


class AIAndWebUITests(unittest.TestCase):
    def test_ai_code_fence_and_no_price_hallucination(self):
        d = h.Deal('Feed:DN', '1', 'MacBook Pro 14 M6 24GB 1TB', 'https://example.invalid/1', h.D('1749'), description='Brand new sealed', ai_allowed=True)
        cfg = {'enabled': True, 'authorized': True, 'url': 'http://localhost/v1', 'model': 'smart'}
        fenced = '```json\n{"verdict":"clear","risks":[],"is_single_item":true,"detected_model":"MacBook Pro 14 M6 $2999 value","detected_condition":"new"}\n```'
        res = ai_evaluate(d, cfg, lambda *a, **k: {'choices': [{'message': {'content': fenced}}]}, lambda k: 'token')
        self.assertEqual(res['verdict'], 'clear')
        self.assertNotIn('detected_model', res)  # price hallucination stripped!

    def test_webui_and_dynamic_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            ov_path = p / 'overrides.json'
            cfg = {'sources': [{'type': 'feed', 'name': 'dn', 'url': 'https://example.invalid/rss', 'enabled': False, 'authorized': True, 'allow_ai': False}], 'rules': [{'include': ['MacBook']}]}
            state = {'meta': {'last_scan': 'now', 'mode': 'LIVE', 'errors': 0, 'active_sources': 0, 'history_count': 0, 'sent_count': 0, 'catalog_rules': 10, 'sales_records': 0, 'ai_model': 'gemini-flash-latest'}, 'sources': [], 'candidates': [], 'history_summary': []}
            triggered = [0]
            srv = webui.start_server('127.0.0.1', 0, lambda: state, ov_path, lambda: triggered.__setitem__(0, triggered[0] + 1) or True)
            try:
                base = f'http://127.0.0.1:{srv.server_address[1]}'
                with urllib.request.urlopen(base + '/health', timeout=5) as r:
                    self.assertEqual(json.loads(r.read())['ok'], True)
                req = urllib.request.Request(
                    base + '/api/sources/toggle',
                    data=json.dumps({'id': 'feed:dn', 'field': 'enabled', 'value': True}).encode(),
                    headers={'Content-Type': 'application/json'},
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertTrue(json.loads(r.read())['enabled'])
                applied = webui.apply_overrides(cfg, webui.load_overrides(ov_path))
                self.assertTrue(applied['sources'][0]['enabled'])
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == '__main__':
    unittest.main()
