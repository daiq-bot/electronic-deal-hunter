"""v0.8 Expansion Tests: >=24GB AI GPUs, >=32GB Unified Memory AI PCs, >=2025 Smartphones, Budget Homelab, Public Surplus OR & SVG Curve."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from decimal import Decimal as D
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hunter as h
import reporting
import sources
import valuation
import webui

CAT_CFG = {'catalog': str(ROOT / 'inputs' / 'catalog.example.json'), 'sales': ''}


def _make_valuator(tmp_dir):
    sp = Path(tmp_dir) / 'sales_empty.json'
    if not sp.exists():
        sp.write_text('[]', encoding='utf-8')
    return valuation.Valuator({'catalog': CAT_CFG['catalog'], 'sales': str(sp)})


class V08CatalogAndHardwareTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.val = _make_valuator(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_ai_gpus_24gb_plus_recognized_and_traps_blocked(self):
        good_titles = [
            ('NVIDIA GeForce RTX 3090 24GB Founders Edition Graphics Card', 'rtx-3090-24gb-desktop'),
            ('PNY NVIDIA RTX A6000 48GB GDDR6 Workstation GPU', 'rtx-a6000-48gb'),
            ('NVIDIA RTX PRO 6000 Blackwell Workstation Edition 96GB GPU', 'rtx-pro-6000-blackwell-96gb'),
            ('AMD Radeon PRO W7900 48GB GDDR6 Workstation Graphics Card', 'radeon-pro-w7900-48gb'),
            ('SAPPHIRE PULSE AMD Radeon RX 7900 XTX 24GB GDDR6', 'rx-7900-xtx-24gb'),
        ]
        for title, expected_id in good_titles:
            m = self.val.match(title)
            self.assertEqual(m, expected_id, f'Expected {expected_id} for {title!r}, got {m!r}')
            meta = self.val.meta[m]
            self.assertEqual(meta['category'], 'local_ai_gpu')
            self.assertGreaterEqual(meta['hardware']['vram_gb'], 24)
            self.assertFalse(meta['hardware']['inference_verified'])

        trap_titles = [
            'NVIDIA RTX 3090 24GB - NO COOLER Heatsink Removed Fanless Waterblock Missing',
            'RTX 3090 24GB Parts Only Repaired Reballed Core Dead No Display',
            'RTX 4090 48GB VRAM Mod Modified Card from Mining Farm',
            'RTX 4090 24GB Empty Box Only Original Packaging',
            'Graphics Card Cooling Fans for MSI RTX3090 24GB AERO Public Version Video Cards',
            'Intel ULTRA 9 285K AI Workstation PC NVIDIA RTX 5090 32GB DDR5 512GB SSD WIFI7',
            'MSI Vector 18 HX AI: Ultra 9 275HX, RTX 5090, 32GB DDR5, 1TB SSD',
        ]
        for bad in trap_titles:
            trap = sources.detect_gpu_traps(bad, '')
            self.assertTrue(trap, f'Expected GPU trap to trigger for {bad!r}')
        self.assertIsNone(sources.detect_gpu_traps('NVIDIA RTX 5090 32GB Founders Edition graphics card'))

    def test_unified_memory_32gb_vs_regular_ram_separation(self):
        mac = 'Apple Mac Studio M4 Max 64GB Unified Memory 1TB SSD'
        self.assertEqual(self.val.match(mac), 'mac-studio-m4-max-64-1024')
        d_mac = h.Deal('Outlet:AppleRefurb', 'mac1', mac, 'https://www.apple.com/shop/product/FC123', D('1799.00'), condition='refurbished', shipping=D('0.00'))
        h.enrich_deal_domain(d_mac, valuator=self.val)
        self.assertEqual(d_mac.category, 'unified_ai_pc')
        self.assertEqual(d_mac.hardware_info['unified_mem_gb'], 64)
        self.assertFalse(d_mac.hardware_info['inference_verified'])

        strix = 'GMKtec EVO-X2 AMD Ryzen AI Max+ 395 128GB Unified Memory 2TB SSD'
        self.assertEqual(self.val.match(strix), 'gmktec-evo-x2-strix-128-2048')
        d_strix = h.Deal('Feed:MiniWorkstations', 'evo1', strix, 'https://example.com/evox2', D('1799.00'), condition='new', shipping=D('0.00'))
        h.enrich_deal_domain(d_strix, valuator=self.val)
        self.assertEqual(d_strix.category, 'unified_ai_pc')
        self.assertEqual(d_strix.hardware_info['memory_bandwidth_gbs'], 256)

        dgx = 'NVIDIA DGX Spark GB10 128GB Unified Memory 4TB NVMe'
        self.assertEqual(self.val.match(dgx), 'nvidia-dgx-spark-gb10-128-4096')

        # Regular DDR5 32GB non-unified system RAM must NEVER be classified as unified_ai_pc
        reg_role = valuation.classify_hardware_role('ASUS ROG Strix Desktop Intel Core i7-14700K 32GB DDR5 RAM RTX 4060 8GB 1TB SSD')
        self.assertEqual(reg_role['role'], 'regular_ram_excluded')
        d_reg = h.Deal('Feed:Desktops', 'reg1', 'ASUS Desktop Core i7 32GB DDR5 RAM 1TB SSD', 'https://example.com/regpc', D('899.00'), shipping=D('0.00'))
        h.enrich_deal_domain(d_reg, valuator=self.val)
        self.assertNotEqual(d_reg.category, 'unified_ai_pc')

        # Barebone / no RAM workstation should not distort full unified baseline
        comp = sources.detect_workstation_completeness('MINISFORUM MS-S1 MAX Barebone No RAM No SSD')
        self.assertEqual(comp['status'], 'barebone')

    def test_smartphones_2025_plus_us_unlocked_vs_intl_and_traps(self):
        self.assertEqual(self.val.match('Google Pixel 9a 128GB Unlocked Smartphone'), 'google-pixel-9a-128gb-us-unlocked')
        self.assertEqual(self.val.match('Google Pixel 10 Pro 256GB Factory Unlocked'), 'google-pixel-10-pro-256gb-us-unlocked')
        self.assertEqual(self.val.match('Google Pixel 11 Pro XL 256GB Unlocked'), 'google-pixel-11-pro-xl-256gb-us-unlocked')
        self.assertEqual(self.val.match('Samsung Galaxy S25 Ultra 256GB US Unlocked'), 'samsung-galaxy-s25-ultra-256gb-us-unlocked')
        self.assertEqual(self.val.match('Samsung Galaxy S26 Ultra 512GB Unlocked'), 'samsung-galaxy-s26-ultra-512gb-us-unlocked')
        self.assertEqual(self.val.match('Samsung Galaxy Z Fold7 512GB Factory Unlocked'), 'samsung-galaxy-z-fold7-512gb-us-unlocked')
        self.assertEqual(self.val.match('Samsung Galaxy Z Fold8 512GB Unlocked'), 'samsung-galaxy-z-fold8-512gb-us-unlocked')
        self.assertEqual(self.val.match('Apple iPhone 16e 128GB Unlocked'), 'apple-iphone-16e-128gb-us-unlocked')
        self.assertEqual(self.val.match('Apple iPhone 17 Pro 256GB Unlocked'), 'apple-iphone-17-pro-256gb-us-unlocked')
        self.assertEqual(self.val.match('Apple iPhone 18 Pro Max 256GB Unlocked'), 'apple-iphone-18-pro-max-256gb-us-unlocked')

        # Older than 2025 models must NOT be labeled smartphone 2025+
        self.assertIsNone(self.val.match('Google Pixel 8 Pro 256GB Unlocked'))
        self.assertIsNone(self.val.match('Samsung Galaxy S24 Ultra 256GB Unlocked'))

        # International version separated from US Unlocked
        d_us = h.Deal('Feed:Phones', 's25us', 'Samsung Galaxy S25 Ultra 256GB US Factory Unlocked', 'https://example.com/s25us', D('899.00'), shipping=D('0.00'))
        h.enrich_deal_domain(d_us, valuator=self.val)
        self.assertIn('US Unlocked', d_us.warranty_note)

        d_intl = h.Deal('Feed:Phones', 's25intl', 'Samsung Galaxy S25 Ultra 256GB Global International Version Dual SIM', 'https://example.com/s25intl', D('829.00'), shipping=D('0.00'))
        h.enrich_deal_domain(d_intl, valuator=self.val)
        self.assertIn('国际版本', d_intl.warranty_note)
        v_intl = self.val.evaluate_tiers(d_intl)
        self.assertTrue((v_intl.get('model') or '').endswith('-intl'))

        # Carrier-locked / trade-in / bill-credits / iCloud locked must be blocked
        for idx, trap_title in enumerate([
            'iPhone 17 Pro 256GB Locked to AT&T Carrier Only',
            'Galaxy S26 Ultra $0/mo with Trade-in and 36 Monthly Bill Credits',
            'Pixel 10 Pro 256GB Bad ESN Blacklisted iCloud Locked FRP Lock',
        ]):
            d_bad = h.Deal('Feed:Phones', f'badp{idx}', trap_title, 'https://example.com/badp', D('199.00'), shipping=D('0.00'))
            h.enrich_deal_domain(d_bad, valuator=self.val)
            self.assertTrue(d_bad._blocked_reason, f'Expected phone trap on {trap_title!r}')

    def test_dynamic_catalog_enforces_2025_floor_for_phones_and_reloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = h.Ledger(os.path.join(tmp, 'h.sqlite'))
            try:
                # Attempt to register a pre-2025 smartphone -> rejected
                with self.assertRaises(ValueError):
                    ledger.add_dynamic_catalog({
                        'slug': 'phone-pixel-8-128g',
                        'category': 'smartphone',
                        'release_date': '2023-10-12',
                        'required_keywords': 'Pixel 8,128GB',
                    })
                # Valid 2025+ dynamic entry -> accepted and reloaded into Valuator
                row_id = ledger.add_dynamic_catalog({
                    'slug': 'custom-rtx-pro-4000-24g',
                    'category': 'local_ai_gpu',
                    'release_date': '2025-09-01',
                    'required_keywords': 'RTX PRO 4000',
                    'forbidden_keywords': '16GB',
                    'vram_gb': 24,
                    'memory_type': 'GDDR7 ECC',
                })
                self.assertGreater(row_id, 0)
                self.val.reload_dynamic_catalog(ledger.list_dynamic_catalog(enabled_only=True))
                self.assertEqual(self.val.match('PNY NVIDIA RTX PRO 4000 24GB Blackwell Card'), 'custom-rtx-pro-4000-24g')
            finally:
                ledger.db.close()


class V08HomelabAndValuationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.val = _make_valuator(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_homelab_catalog_cost_estimation_traps_and_oregon_distance(self):
        # 1. Complete Wyse 5070 in Corvallis for $15 -> qualifies immediately via budget_homelab cap without market valuation
        d_wyse = h.Deal(
            'PublicSurplus:publicsurplus-or', 'wyse1',
            'Dell Wyse 5070 Thin Client Celeron J4105 8GB RAM 64GB SSD with AC Adapter',
            'https://www.publicsurplus.com/sms/all,or/auction/view?auc=4199001',
            D('15.00'), condition='used_good', shipping=D('0.00'),
            description='Local pickup in Corvallis, OR 97330', pickup_location='Corvallis, OR 97330',
        )
        h.enrich_deal_domain(d_wyse, valuator=self.val, cfg={'homelab': {'home_zip': '97330', 'max_pickup_miles': 90}})
        self.assertEqual(d_wyse.matched_model, 'homelab-dell-wyse-5070')
        self.assertEqual(d_wyse.category, 'budget_homelab')
        self.assertAlmostEqual(d_wyse.distance_miles, 0.0)
        self.assertEqual(d_wyse.acquired_cost, D('15.00'))
        self.assertTrue(h.qualifies(d_wyse, {}))
        self.assertEqual(h.classify_triage(d_wyse, {'triage': {'enabled': True}}), 'instant')

        # 2. Barebone Optiplex Micro missing PSU + RAM + SSD ($10 + $10 ship + $30 parts = $50 > $45 cap)
        d_miss = h.Deal(
            'Manual:ebay', 'opti1',
            'Dell OptiPlex 3070 Micro i5-9500T No Power Supply No RAM No SSD',
            'https://example.com/opti-bare', D('10.00'), condition='used_fair', shipping=None,
        )
        h.enrich_deal_domain(d_miss, valuator=self.val, cfg={'homelab': {'home_zip': '97330', 'max_pickup_miles': 90}})
        self.assertEqual(d_miss.category, 'budget_homelab')
        # $10 price + $10 est unknown ship + $10 PSU + $10 RAM + $10 SSD = $50.00
        self.assertEqual(d_miss.acquired_cost, D('50.00'))
        self.assertIn('补齐PSU', d_miss.cost_breakdown)
        self.assertFalse(h.qualifies(d_miss, {}))  # Exceeds $45 max accept!

        # 3. BIOS Locked / No Display / Empty Shell -> blocked
        for idx, bad in enumerate([
            'Lenovo ThinkCentre M720q Tiny BIOS Locked Computrace Enabled',
            'Dell OptiPlex 7060 Micro Empty Case Chassis Shell Motherboard Only No CPU',
        ]):
            d_bad = h.Deal('Manual:craigslist', f'badhl{idx}', bad, 'https://example.com/badhl', D('10.00'), shipping=D('0.00'))
            h.enrich_deal_domain(d_bad, valuator=self.val)
            self.assertTrue(d_bad._blocked_reason, f'Expected block for {bad!r}')
            self.assertFalse(h.qualifies(d_bad, {}))

        # 4. Free pickup homelab OptiPlex -> $0 FREE instant notify
        d_free = h.Deal(
            'Manual:buynothing', 'free1',
            'Free Pickup Dell OptiPlex 5060 Micro Core i5 8GB RAM Working',
            'https://example.com/free-opti', None, condition='used_good', shipping=None,
            pickup_location='Albany, OR',
        )
        h.enrich_deal_domain(d_free, valuator=self.val, cfg={'homelab': {'home_zip': '97330', 'max_pickup_miles': 90}})
        self.assertEqual(d_free.price_type, 'free')
        self.assertEqual(d_free.acquired_cost, D('0.00'))
        self.assertTrue(h.qualifies(d_free, {}))
        self.assertEqual(h.classify_triage(d_free, {'triage': {'enabled': True}}), 'instant')

        # 5. Broken screen working Linux laptop -> recognized in budget_homelab
        self.assertEqual(self.val.match('Lenovo ThinkPad T480 i5-8250U 8GB RAM 256GB Cracked Screen Works Great'), 'homelab-broken-screen-laptop')

    def test_auction_current_bid_never_treated_as_buy_now_nor_pollutes_price_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = h.Ledger(os.path.join(tmp, 'h.sqlite'))
            try:
                d_auc = h.Deal(
                    'PublicSurplus:publicsurplus-or', '4199099',
                    'Dell OptiPlex 7060 Micro i5-8500T 8GB RAM 256GB SSD',
                    'https://www.publicsurplus.com/sms/all,or/auction/view?auc=4199099',
                    D('12.00'), condition='used_good', shipping=D('0.00'),
                    price_type='auction_current_bid',
                    auction_ends_at=int(time.time()) + 5 * 86400,  # ends in 5 days
                    pickup_location='Corvallis, OR 97330',
                )
                h.enrich_deal_domain(d_auc, valuator=self.val, cfg={'homelab': {'home_zip': '97330', 'max_pickup_miles': 90}})
                self.assertEqual(d_auc.acquired_cost, D('13.20'))
                self.assertIn('拍卖服务费', d_auc.cost_breakdown)
                self.assertEqual(h.classify_triage(d_auc, {'triage': {'enabled': True, 'digest_enabled': True}}), 'digest')
                ledger.record_observation(d_auc, now_ts=int(time.time()))
                cnt = ledger.db.execute('SELECT COUNT(*) FROM price_history').fetchone()[0]
                self.assertEqual(cnt, 0)
                msg = h.message(d_auc)
                self.assertIn('拍卖当前出价（非一口价，需临近截标确认）', msg)
                self.assertIn('Unvalued | 市场参考价暂不可用', msg)
            finally:
                ledger.db.close()

    def test_message_shows_all_valuation_fields_windows_msrp_and_thresholds(self):
        now = int(time.time())
        hist = [
            {'obs_hash': f'h{i}', 'model_id': 'rtx-3090-24gb-desktop', 'canonical_url': f'https://u{i}',
             'source': 'Feed:Slickdeals', 'retailer': f'R{i % 2}', 'condition': 'used_good',
             'price': '950', 'total': '950', 'observed_at': now - d * 86400, 'price_role': 'used_p2p'}
            for i, d in enumerate([3, 6, 12, 20, 40, 65])
        ]
        d = h.Deal(
            'Feed:VideoCards', 'gpu1', 'NVIDIA GeForce RTX 3090 24GB Founders Edition Graphics Card',
            'https://example.com/rtx3090', D('699.00'), condition='used_good', shipping=D('0.00'),
        )
        d.official_msrp = D('1499.00')
        d.ideal_price = D('650')
        d.max_accept_price = D('750')
        h.enrich_deal_domain(d, valuator=self.val)
        d.valuation = self.val.evaluate_tiers(d, history_rows=hist, acquired_cost=d.acquired_cost, now_ts=now)
        msg = h.message(d)
        for token in [
            '[LOCAL AI GPU >=24G]', '当前售价: $699.00', '实际入手成本: $699.00',
            '真实市场参考价:', '相对市场参考折扣:', '30天参考:', '90天参考:',
            '历史最低:', '厂商官方原价（独立展示）: $1499.00', '用户目标阈值: 理想入手 <= $650 | 最高接受 <= $750',
            '估值来源与可信度:', '显存 24GB', '带宽 936GB/s',
        ]:
            self.assertIn(token, msg, f'Missing {token!r} in message:\n{msg}')


class V08SourcesAndWebUITests(unittest.TestCase):
    def test_publicsurplus_html_parser_and_oregon_distance(self):
        sample_html = '''
        <script>updateTimeLeftSpan(span, 4138454, "dummy", 0, 1797894000000);</script>
        <table><tr>
        <td><a href="/sms/all,or/auction/view?auc=4138454" title="#4138454 - OptiPlex 7070 Micro i5-9500T 8GB 256GB Corvallis, OR">OptiPlex</a></td>
        <td>Price: <b id="val_4138454catGrid">$25.00</b></td>
        </tr></table>
        '''
        items = list(sources.parse_publicsurplus_html(
            sample_html, h.money, h.url_ok, h.Deal, source_name='PublicSurplus:or', home_zip='97330',
        ))
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it.price, D('25.00'))
        self.assertEqual(it.price_type, 'auction_current_bid')
        self.assertIn('Corvallis', it.pickup_location)
        self.assertEqual(it.distance_miles, 0.0)
        self.assertTrue(reporting._reportable_source(it))

    def test_webui_endpoints_curve_homelab_catalog_manual_importer(self):
        with tempfile.TemporaryDirectory() as tmp:
            ovr_path = Path(tmp) / 'overrides.json'
            ovr_path.write_text('{}', encoding='utf-8')
            ledger = h.Ledger(os.path.join(tmp, 'h.sqlite'))
            try:
                now = int(time.time())
                for days_ago, pr in [(50, '40.00'), (25, '35.00'), (5, '25.00')]:
                    d_hist = h.Deal(
                        'PublicSurplus:or', f'wyse{days_ago}', f'Wyse 5070 Thin Client {days_ago}',
                        f'https://example.com/wyse-{days_ago}', D(pr), condition='used_good', shipping=D('0.00'),
                        persist_history=True,
                    )
                    d_hist.matched_model = 'homelab-dell-wyse-5070'
                    ledger.record_observation(d_hist, model_id='homelab-dell-wyse-5070', now_ts=now - days_ago * 86400)

                state = {
                    'homelab': {'home_zip': '97330', 'max_pickup_miles': 90},
                    'homelab_budgets': list(ledger.list_homelab_budgets().values()),
                    'dynamic_catalog': ledger.list_dynamic_catalog(),
                    'manual_deals': ledger.list_manual_deals(),
                    'candidates': [],
                    'ops': {},
                }
                srv = webui.start_server(
                    '127.0.0.1', 0, lambda: state, ovr_path, lambda: None, ledger=ledger,
                )
                port = srv.server_address[1]
                try:
                    # 1. History curve stats + HTML SVG
                    resp = json.loads(urlopen(f'http://127.0.0.1:{port}/api/history/curve?key=homelab-dell-wyse-5070&days=90').read().decode())
                    self.assertEqual(resp['key'], 'homelab-dell-wyse-5070')
                    self.assertEqual(resp['min_price'], 25.0)
                    self.assertEqual(resp['n'], 3)
                    self.assertIn('<svg', webui._render_svg_curve(resp))

                    # 2. Homelab budget cap update
                    req = Request(
                        f'http://127.0.0.1:{port}/api/homelab/budget',
                        data=json.dumps({'slug': 'homelab-dell-wyse-5070', 'label': 'Dell Wyse 5070', 'ideal_price': '18', 'max_price': '30'}).encode(),
                        headers={'Content-Type': 'application/json'}, method='POST',
                    )
                    res_b = json.loads(urlopen(req).read().decode())
                    self.assertTrue(res_b['ok'])
                    self.assertEqual(ledger.list_homelab_budgets()['homelab-dell-wyse-5070']['max_price'], '30.00')

                    # 3. Manual link importer (e.g. Facebook Marketplace Corvallis)
                    req2 = Request(
                        f'http://127.0.0.1:{port}/api/manual/add',
                        data=json.dumps({
                            'url': 'https://www.facebook.com/marketplace/item/123456789/',
                            'title': 'HP T630 Thin Client 8GB RAM 128GB SSD Working',
                            'price': '20',
                            'shipping': '0',
                            'pickup_city': 'Corvallis, OR',
                            'source_label': 'Manual:facebook',
                        }).encode(),
                        headers={'Content-Type': 'application/json'}, method='POST',
                    )
                    res_m = json.loads(urlopen(req2).read().decode())
                    self.assertTrue(res_m['ok'])
                    self.assertEqual(len(ledger.list_manual_deals()), 1)

                    # 4. Dashboard HTML renders v0.8 panels cleanly
                    html_body = urlopen(f'http://127.0.0.1:{port}/').read().decode()
                    self.assertIn('90-Day Historical Price Curve', html_body)
                    self.assertIn('Budget Homelab', html_body)
                    self.assertIn('Manual Gated-Channel Link Import', html_body)
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                ledger.db.close()


if __name__ == '__main__':
    unittest.main()
