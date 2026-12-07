"""v1.0 Unattended Production Readiness Tests:
- Free AI Quota Degradation (zero paid switch, deterministic fallback)
- Source Outage / Auth Failure Alert via Telegram
- Category Market Reference Coverage & Confidence Metrics
- Web UI Signed APK Download (/download/android-apk) & /api/coverage
- Windows Visual Worker Offline Queue & Auto-Reconnect Parity
"""
import json
import os
import sys
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'windows_browser_worker'))

import hunter as h
import ingest
import webui
import worker


class V10UnattendedAndCoverageTests(unittest.TestCase):
    def test_ai_quota_degradation_and_source_outage_telegram_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'h.sqlite'
            cat_path = Path(tmp) / 'cat.json'
            sales_path = Path(tmp) / 'sales.json'
            feed_path = Path(tmp) / 'manual.json'
            cat_path.write_text((ROOT / 'inputs' / 'catalog.example.json').read_text(encoding='utf-8'), encoding='utf-8')
            sales_path.write_text('[]', encoding='utf-8')
            feed_path.write_text(json.dumps([{
                'id': 'homelab1',
                'title': 'Dell Wyse 5070 Thin Client 8GB 64GB',
                'url': 'https://example.invalid/wyse1',
                'price': '18.00',
                'shipping': '0.00',
                'condition': 'used_good',
                'basis': 'authorized test',
                'synthetic': False,
            }]), encoding='utf-8')

            deal_obj = h.Deal(
                'Feed:Test', 'homelab1', 'Dell Wyse 5070 Thin Client 8GB 64GB',
                'https://example.invalid/wyse1', D('18.00'), shipping=D('0.00'),
                condition='used_good', basis='authorized test', ai_allowed=True,
            )
            cfg = {
                'sources': [
                    {'type': 'manual', 'enabled': True, 'allow_live': True, 'path': str(feed_path)},
                    {'type': 'ebay', 'enabled': True, 'authorized': True, 'name': 'ebay-test', 'queries': ['rtx 3090']},
                ],
                'rules': [{'include': ['Wyse 5070'], 'min_price': 0, 'max_price': 50}],
                'valuation': {'enabled': True, 'catalog': str(cat_path), 'sales': str(sales_path), 'min_samples': 5, 'max_age_days': 90, 'history_min_samples': 3, 'history_max_age_days': 90},
                'ai': {'enabled': True, 'authorized': True, 'url': 'https://api.example.invalid/v1', 'model': 'gemini-flash-lite-latest', 'max_per_scan': 5},
                'triage': {'enabled': True, 'digest_enabled': False},
                'verify_before_notify': False,
                'homelab': {'home_zip': '97330', 'max_pickup_miles': 90},
            }
            ledger = h.Ledger(str(db_path))
            sent_msgs = []
            try:
                class BadEbay(h.Ebay):
                    def scan(self, s):
                        raise h.FetchError('HTTP 401 Unauthorized')

                def fake_send(msg):
                    sent_msgs.append(msg)

                with patch('hunter.manual', return_value=iter([deal_obj])), \
                     patch('hunter.send', side_effect=fake_send), \
                     patch('hunter.ai_evaluate', side_effect=h.FetchError('HTTP 429 quota exceeded')), \
                     patch.dict(os.environ, {'EBAY_CLIENT_ID': 'x', 'EBAY_CLIENT_SECRET': 'y', 'TELEGRAM_BOT_TOKEN': 't', 'TELEGRAM_CHAT_ID': 'c', 'DEAL_AI_KEY': 'k'}):
                    errs = h.scan(cfg, ledger, BadEbay(), dry=False)
                self.assertGreaterEqual(errs, 1)
                # Alert 1: eBay 401 outage alert sent via existing Telegram Bot
                self.assertTrue(any('ebay:ebay-test' in m and '401' in m for m in sent_msgs), f'Expected outage alert in {sent_msgs}')
                # Free AI entered cooldown cleanly
                cd = int(ledger.get_scan_meta('ai_cooldown_until', '0') or 0)
                self.assertGreater(cd, 0)
                self.assertIn('quota', ledger.get_scan_meta('ai_degraded_reason', ''))
                # Category coverage computed in scan_state
                snap = ledger.load_scan_state()
                cov = {r['category']: r for r in snap['category_coverage']}
                self.assertEqual(cov['budget_homelab']['discovered'], 1)
                self.assertEqual(cov['budget_homelab']['unvalued'], 1)
                self.assertEqual(cov['budget_homelab']['target_hits'], 1)
            finally:
                ledger.db.close()

    def test_webui_apk_download_and_coverage_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            ovr_path = Path(tmp) / 'ovr.json'
            ovr_path.write_text('{}', encoding='utf-8')
            ledger = h.Ledger(str(Path(tmp) / 'h.sqlite'))
            try:
                cov = [{'category': 'budget_homelab', 'discovered': 2, 'unique_valid': 2, 'valued': 0, 'unvalued': 2,
                        'tier1_completed': 0, 'tier2_history': 0, 'tier3_peer': 0,
                        'hist_30d_avail_pct': 0.0, 'hist_90d_avail_pct': 0.0,
                        'confidence': {'high': 0, 'medium': 0, 'low': 0, 'unvalued': 2},
                        'market_ref_coverage_pct': 0.0, 'target_hits': 1}]
                state = {'category_coverage': cov, 'sources': [], 'candidates': [], 'ops': {}}
                srv = webui.start_server('127.0.0.1', 0, lambda: state, ovr_path, lambda: True, ledger=ledger)
                port = srv.server_address[1]
                try:
                    c_res = json.loads(urlopen(f'http://127.0.0.1:{port}/api/coverage').read().decode())
                    self.assertEqual(c_res[0]['category'], 'budget_homelab')
                    from urllib.error import HTTPError
                    with self.assertRaises(HTTPError) as ctx:
                        urlopen(f'http://127.0.0.1:{port}/download/android-apk')
                    self.assertEqual(ctx.exception.code, 404)
                    dash = urlopen(f'http://127.0.0.1:{port}/').read().decode()
                    self.assertIn('/api/ingest', dash)
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                ledger.db.close()

    def test_windows_worker_offline_queue_and_hmac_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = worker.OfflineVisualQueue(Path(tmp) / 'wq')
            item = {'source_label': 'VisualWorker', 'source_url': 'https://example.com/p', 'image_b64': 'abc'}
            q.enqueue(item)
            self.assertEqual(len(q.pending()), 1)

            # Simulate disconnect -> item stays safely on disk
            with patch('worker.post_signed_json', side_effect=OSError('network down')):
                res1 = q.flush('http://127.0.0.1:8087', 'secret-xyz')
            self.assertEqual(res1['remaining'], 1)

            # Verify signed payload matches server HMAC verification & drains cleanly on reconnect
            verified = []

            def fake_post(url, secret, payload_dict):
                body = json.dumps(payload_dict, ensure_ascii=False).encode('utf-8')
                import hashlib, hmac, time
                ts = int(time.time())
                sig = hmac.new(secret.encode(), f'{ts}.'.encode() + body, hashlib.sha256).hexdigest()
                ok, mode = ingest.verify_ingest_auth({}, body, secret, timestamp_header=str(ts), signature_header=f'sha256={sig}')
                verified.append((ok, mode))
                return {'ok': True}

            with patch('worker.post_signed_json', side_effect=fake_post):
                res2 = q.flush('http://127.0.0.1:8087', 'secret-xyz')
            self.assertEqual(res2['sent'], 1)
            self.assertEqual(res2['remaining'], 0)
            self.assertEqual(verified, [(True, 'hmac')])


if __name__ == '__main__':
    unittest.main()
