"""v0.9 Multi-Channel Collector Tests: P0 (Ingest Webhook, Android NLS, Email IMAP),
P1 (Visual AI/OCR, FreshRSS Bridge, OSU Surplus), P2 (PageWatch ETag/JSON-LD, Sitemap, Product Feeds, SearXNG).
"""
import base64
import hashlib
import hmac
import json
import os
import sqlite3
import struct
import sys
import tempfile
import time
import unittest
import zlib
from decimal import Decimal as D
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import email_collector
import freshrss_bridge
import hunter as h
import ingest
import migrate_db
import page_monitor
import reporting
import sources
import visual_collector
import webui


def _make_valid_png(w=16, h_px=16):
    raw = b''.join(b'\x00' + (b'\xff\xff\xff' * w) for _ in range(h_px))

    def chunk(tag, data):
        return struct.pack('!I', len(data)) + tag + data + struct.pack('!I', zlib.crc32(tag + data) & 0xFFFFFFFF)

    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!IIBBBBB', w, h_px, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')


class P0IngestAndEmailTests(unittest.TestCase):
    def test_unpriced_product_alert_and_pixel_links_keep_their_actual_status(self):
        msg = EmailMessage()
        msg['From'] = 'Swappa <alerts@swappa.com>'
        msg['Subject'] = 'New listing for Google Pixel 9a'
        msg.set_content('Google Pixel 9a unlocked\nhttps://swappa.com/listing/view/pixel-9a-example\nFree shipping')
        items, status, _ = email_collector.parse_email_bytes(msg.as_bytes())
        self.assertEqual(status, 'ok')
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['price'], '')
        self.assertEqual(items[0]['price_type'], 'fixed_price')
        msg.replace_header('Subject', 'Your subscription was created')
        self.assertEqual(email_collector.parse_email_bytes(msg.as_bytes())[0], [])
        self.assertEqual(email_collector._is_deal_url('https://swappa.com/pixel.gif'), '')

    def test_first_business_event_requires_provenance_and_confirms_once(self):
        ledger = h.Ledger(':memory:')
        self.addCleanup(ledger.db.close)
        email_items, _ = ingest.normalize_ingest_payload([
            {'channel': 'email', 'title': 'NVIDIA GeForce RTX 3090 24GB', 'url': 'https://www.facebook.com/marketplace/item/123/?fbclid=mail', 'price': '650', 'message_id': 'first'},
            {'channel': 'email', 'title': 'NVIDIA GeForce RTX 4090 24GB', 'url': 'https://www.facebook.com/marketplace/item/456/', 'price': '800', 'message_id': 'first'},
        ])
        phone_items, _ = ingest.normalize_ingest_payload([
            {'channel': 'android_notification', 'package_name': 'com.facebook.katana', 'title': 'RTX 3090 24GB $650', 'url': 'https://m.facebook.com/marketplace/item/123/'},
            {'channel': 'android_notification', 'package_name': 'com.facebook.katana', 'title': 'RTX 3090 $500', 'synthetic': True},
            {'channel': 'android_notification', 'package_name': 'com.facebook.katana', 'title': 'Marketplace: Alex sent you a message', 'text': 'RTX 3090 $300'},
        ])
        self.assertEqual(ledger.enqueue_ingest_items(email_items, verified_origin='imap')['accepted'], 2)
        self.assertEqual(ledger.enqueue_ingest_items(phone_items, verified_origin='device')['accepted'], 1)
        with patch('hunter.send') as send:
            for _ in range(2):
                h.scan({'sources': [], 'triage': {'enabled': True}}, ledger, h.Ebay(), dry=False)
            self.assertEqual(send.call_count, 2)
            for channel in h.BUSINESS_CHANNELS:
                status = json.loads(ledger.get_scan_meta(f'first_business_event:{channel}'))
                self.assertEqual(status['dedup'], 'duplicate')
                self.assertEqual(status['valuation'], 'unvalued')
                self.assertIn('confirmed_at', status)

    def test_imap_skips_private_bodies_and_does_not_advance_past_failed_fetch(self):
        header_section = '(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])'
        private_header = b'From: friend@personal.example\r\nSubject: Private message\r\n\r\n'
        code_header = b'From: alerts@ebay.com\r\nSubject: Your verification code\r\n\r\n'
        deal_header = b'From: alerts@ebay.com\r\nSubject: RTX 3090 deal\r\n\r\n'
        config = {'imap_host': 'mail.example', 'username': 'shop@example.test'}
        with patch.object(email_collector.imaplib, 'IMAP4_SSL') as connect:
            conn = connect.return_value
            conn.select.return_value = ('OK', [b'4'])
            conn.uid.side_effect = [
                ('OK', [b'14 12 11 13']),
                ('OK', [(b'11', private_header)]),
                ('OK', [(b'12', code_header)]),
                ('OK', [(b'13', deal_header)]),
                ('NO', [b'temporary error']),
            ]
            env = {'EMAIL_IMAP_PASS': 'test'}.get
            items, cursor, stats = email_collector.poll_imap(config, env, last_uid=10)
            self.assertEqual(items, [])
            self.assertEqual(cursor, 12)
            self.assertEqual(stats['scanned_emails'], 2)
            self.assertFalse(stats['ok'])
            self.assertEqual(stats['errors'], 1)
            self.assertEqual([call.args for call in conn.uid.call_args_list], [
                ('SEARCH', None, 'UID 11:*'),
                ('FETCH', '11', header_section),
                ('FETCH', '12', header_section),
                ('FETCH', '13', header_section),
                ('FETCH', '13', '(BODY.PEEK[])'),
            ])

            conn.uid.reset_mock()
            conn.uid.side_effect = [
                ('OK', [b'13']),
                ('OK', [(b'13', deal_header)]),
                ('OK', [(b'13', deal_header + b'RTX 3090 $680 https://www.ebay.com/itm/123456\r\n')]),
            ]
            items, cursor, stats = email_collector.poll_imap(config, env, last_uid=cursor)
            self.assertTrue(stats['ok'])
            self.assertEqual(cursor, 13)
            self.assertEqual(len(items), 1)

    def test_hmac_auth_replay_protection_and_privacy_filter(self):
        secret = 'super-secret-ingest-key-32bytes'
        now = int(time.time())
        body = json.dumps({
            'channel': 'android_notification',
            'package_name': 'com.facebook.katana',
            'title': 'Marketplace: Dell OptiPlex 5060 Micro - $20',
            'text': 'Available in Corvallis OR pickup today https://www.facebook.com/marketplace/item/999/',
            'posted_at': now - 15,
        }).encode('utf-8')
        mac = hmac.new(secret.encode(), f'{now}.'.encode() + body, hashlib.sha256).hexdigest()

        ok, mode = ingest.verify_ingest_auth({}, body, secret, timestamp_header=str(now), signature_header=f'sha256={mac}')
        self.assertTrue(ok)
        self.assertEqual(mode, 'hmac')

        # Replay timestamp outside skew window must fail
        ok_old, msg_old = ingest.verify_ingest_auth({}, body, secret, timestamp_header=str(now - 3600), signature_header=f'sha256={mac}')
        self.assertFalse(ok_old)
        self.assertIn('replay', msg_old)

        # OTP / Banking / Private WhatsApp messages must NEVER be accepted
        norm, rej = ingest.normalize_ingest_payload([
            {'channel': 'android_notification', 'package_name': 'com.whatsapp', 'title': 'John', 'text': 'Hey'},
            {'channel': 'android_notification', 'package_name': 'com.facebook.katana', 'title': 'Security Alert', 'text': 'Your verification code is 492817'},
            {'channel': 'android_notification', 'package_name': 'com.facebook.katana', 'title': 'Dell Wyse 5070 $18', 'text': 'Corvallis OR local pickup'},
        ], received_at=now)
        self.assertEqual(len(norm), 1)
        self.assertEqual(len(rej), 2)
        self.assertEqual(norm[0]['price'], '18.00')
        self.assertTrue(norm[0]['url'].startswith('https://local-ingest.invalid/'))

    def test_email_collector_multi_item_html_delay_and_attachment_safety(self):
        msg = EmailMessage()
        msg['From'] = 'eBay Saved Search <alerts@ebay.com>'
        msg['Subject'] = 'New matches: RTX 3090 24GB & OptiPlex Micro'
        msg['Message-ID'] = '<test-ebay-alert-001@ebay.com>'
        msg['Date'] = 'Sat, 06 Dec 2026 07:00:00 +0000'
        msg.set_content('Plain fallback')
        msg.add_alternative(
            '''<html><body>
            <table>
              <tr><td><a href="https://www.ebay.com/itm/123456?utm_source=email">NVIDIA GeForce RTX 3090 24GB Founders Edition Graphics Card</a> $680.00 +$15.00 shipping Used Good</td></tr>
              <tr><td><a href="https://www.ebay.com/itm/789012">Dell OptiPlex 5060 Micro i5-8500T 8GB 256GB</a> Current bid $14.50 2 bids</td></tr>
              <tr><td><a href="https://www.ebay.com/unsubscribe">Unsubscribe</a></td></tr>
            </table>
            </body></html>''',
            subtype='html',
        )
        msg.add_attachment(b'MZ-fake-binary', maintype='application', subtype='octet-stream', filename='bad.exe')

        col_ts = 1796541000  # 2026-12-06 ~07:10 UTC
        items, status, _ = email_collector.parse_email_bytes(msg.as_bytes(), collected_at=col_ts)
        self.assertEqual(status, 'ok')
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]['source_app'], 'Email:eBay Saved Search')
        self.assertEqual(items[0]['price'], '680.00')
        self.assertEqual(items[0]['shipping'], '15.00')
        self.assertEqual(items[1]['price_type'], 'auction_current_bid')
        self.assertEqual(items[1]['evidence_type'], 'auction_current_bid')

        # Unlisted private sender must be ignored completely
        priv = EmailMessage()
        priv['From'] = 'Random Friend <friend@personal-domain.example>'
        priv['Subject'] = 'Dinner tonight'
        priv.set_content('Want pizza at $15? https://pizza.example')
        p_items, p_status, _ = email_collector.parse_email_bytes(priv.as_bytes())
        self.assertEqual(p_items, [])
        self.assertEqual(p_status, 'sender_not_allowlisted')


class P1AndP2CollectorsTests(unittest.TestCase):
    def test_visual_collector_magic_bytes_multi_item_and_no_hallucination(self):
        # Reject corrupt / non-image bytes
        bad = visual_collector.analyze_image('not-base64!!!', {'enabled': True, 'authorized': True, 'url': 'http://x'}, lambda *a, **k: {}, lambda k: 'k')
        self.assertFalse(bad['ok'])

        png_b64 = base64.b64encode(_make_valid_png()).decode()
        mock_ai = {
            'choices': [{
                'message': {
                    'content': json.dumps({
                        'listings': [
                            {'title': 'HP T630 Thin Client', 'price': 22.0, 'ram_gb': 8, 'storage_gb': 64, 'location': 'Corvallis, OR', 'price_type': 'fixed_price'},
                            {'title': 'Apple Mac Studio M4 Max', 'price': 1699.0, 'unified_mem_gb': None, 'visible_damage': 'minor scuff on corner', 'condition': 'used_good'},
                        ]
                    })
                }
            }]
        }
        res = visual_collector.analyze_image(
            png_b64,
            {'enabled': True, 'authorized': True, 'url': 'http://new-api:3000/v1', 'vision_model': 'gemini-flash-lite-latest'},
            lambda *a, **k: mock_ai,
            lambda k: 'test-key',
            source_label='FacebookMarketplace',
        )
        self.assertTrue(res['ok'])
        self.assertEqual(res['model_used'], 'gemini-flash-lite-latest')
        self.assertEqual(len(res['items']), 2)
        self.assertIn('8GB RAM', res['items'][0]['title'])
        self.assertNotIn('GB Unified', res['items'][1]['title'])  # Unknown stayed null/omitted
        self.assertIn('minor scuff on corner', res['items'][1]['notes'])

    def test_freshrss_bridge_and_osu_surplus_xml(self):
        atom_xml = '''<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>FreshRSS Custom XPath: Free Geek Refurbished</title>
          <entry>
            <id>fg-1</id>
            <title>Lenovo ThinkCentre M720q Tiny i5-8400T 8GB RAM $45.00</title>
            <link href="https://freegeek.org/shop/m720q"/>
            <summary>Tested Linux ready local pickup Portland OR</summary>
          </entry>
        </feed>'''
        parsed = freshrss_bridge.parse_freshrss_feed_xml(atom_xml)
        self.assertEqual(len(parsed), 1)
        self.assertIn('ThinkCentre M720q', parsed[0]['title'])

        osu_rss = '''<rss version="2.0"><channel><item>
            <title>OSU Surplus Public Store Open Tuesday Corvallis</title>
            <link>https://events.oregonstate.edu/event/surplus-tuesday</link>
            <guid>osu-ev-1</guid>
            <description>Computers, thin clients, lab monitors on campus</description>
        </item></channel></rss>'''
        ev_deals = list(sources.osu_surplus_calendar_scan({'authorized': True, 'name': 'OSU-Cal'}, lambda u: osu_rss, h.Deal))
        self.assertEqual(len(ev_deals), 1)
        self.assertIsNone(ev_deals[0].price)  # Event announcement must NOT fake $0 hardware
        self.assertEqual(ev_deals[0].price_type, 'promo_event')

    def test_page_monitor_304_jsonld_sitemap_and_structured_feeds(self):
        # 1. HTTP 304 short-circuit preserves state
        res_304 = page_monitor.check_page_watch(
            {'id': 1, 'name': 'AppleMac', 'url': 'https://example.com/p', 'etag': '"e1"', 'last_price': '1799.00', 'stock_state': 'in_stock'},
            lambda u, hdrs: (304, {}, b''),
        )
        self.assertTrue(res_304['ok'])
        self.assertTrue(res_304['not_modified'])
        self.assertFalse(res_304['changed'])

        # 2. JSON-LD price drop + restock detection
        page_html = '''<html><script type="application/ld+json">
        {"@type":"Product","name":"NVIDIA RTX 3090 24GB Graphics Card","sku":"RTX3090-FE",
         "offers":{"@type":"Offer","price":"699.00","priceCurrency":"USD","availability":"https://schema.org/InStock","itemCondition":"https://schema.org/RefurbishedCondition"}}
        </script></html>'''
        res_chg = page_monitor.check_page_watch(
            {'id': 1, 'name': 'RefurbGPU', 'url': 'https://example.com/gpu', 'last_price': '849.00', 'stock_state': 'out_of_stock', 'content_hash': 'oldhash'},
            lambda u, hdrs: (200, {'ETag': '"e2"'}, page_html.encode()),
        )
        self.assertTrue(res_chg['changed'])
        self.assertTrue(res_chg['price_dropped'])
        self.assertTrue(res_chg['restocked'])
        self.assertEqual(res_chg['items'][0]['evidence_type'], 'real_listing')
        self.assertEqual(res_chg['items'][0]['price'], '699.00')

        # 3. Sitemap incremental lastmod filter
        sm_xml = '''<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://example.com/p/old-laptop</loc><lastmod>2025-01-01T00:00:00Z</lastmod></url>
          <url><loc>https://example.com/p/rtx-3090-clearance</loc><lastmod>2026-12-06T01:00:00Z</lastmod></url>
        </urlset>'''
        sm = page_monitor.parse_sitemap_urls(sm_xml, keywords=['rtx-3090'], since_ts=1767225600)
        self.assertEqual(len(sm), 1)
        self.assertIn('rtx-3090-clearance', sm[0]['url'])

        # 4. CSV Affiliate/Retailer Feed parses price_role & official_msrp cleanly
        csv_text = 'id,product_name,merchant_deep_link,search_price,rrp_price,merchant_name,condition\nsku1,GMKtec EVO-X2 Ryzen AI Max+ 395 128GB 2TB,https://example.com/x2,1799.00,1999.00,Adorama,new\n'
        pf = page_monitor.parse_structured_feed(csv_text, fmt='csv', default_price_role='regular_retail')
        self.assertEqual(len(pf), 1)
        self.assertEqual(pf[0]['price'], D('1799.00'))
        self.assertEqual(pf[0]['official_msrp'], D('1999.00'))
        # 5. ItemList JSON-LD unwrapping (e.g. Corsair Certified Refurbished)
        il_html = '<script type="application/ld+json">{"@type":"ItemList","itemListElement":[{"@type":"ListItem","item":{"@type":"Product","name":"Corsair RM850x (Certified Refurbished)","offers":{"@type":"Offer","price":"89.99","priceCurrency":"USD","availability":"https://schema.org/InStock"}}}]}</script>'
        il_items = page_monitor.extract_jsonld_products(il_html, page_url='https://www.corsair.com/us/en/c/certified-refurbished')
        self.assertEqual(len(il_items), 1)
        self.assertEqual(il_items[0]['price'], D('89.99'))


class WebUIEndToEndIngestAndDedupTests(unittest.TestCase):
    def test_webui_ingest_visual_pagewatch_and_cross_channel_evidence_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'h.sqlite'
            # Verify standalone migrate_db creates v0.9 tables cleanly
            mig = migrate_db.migrate(db_path)
            self.assertEqual(mig['integrity'], 'ok')
            self.assertIn('ingest_events', mig['tables'])
            self.assertIn('page_watches', mig['tables'])

            ledger = h.Ledger(str(db_path))
            try:
                ovr_path = Path(tmp) / 'overrides.json'
                ovr_path.write_text('{}', encoding='utf-8')
                state = {'homelab': {'home_zip': '97330', 'max_pickup_miles': 90}, 'sources': [], 'candidates': [], 'ops': {}}

                def fake_visual(data):
                    res = visual_collector.analyze_image(
                        data.get('image_b64', ''),
                        {'enabled': True, 'authorized': True, 'url': 'http://new-api:3000/v1'},
                        lambda *a, **k: {'choices': [{'message': {'content': '{"listings":[{"title":"HP T520 Thin Client","price":15,"ram_gb":4,"storage_gb":16}]}'}}]},
                        lambda k: 'fake-key',
                        source_label=data.get('source_label', 'Visual'),
                    )
                    if res.get('ok') and res.get('items'):
                        res['enqueued'] = ledger.enqueue_ingest_items(res['items'])
                    return res

                with patch.dict(os.environ, {'INGEST_SECRET': 'tok-12345'}):
                    srv = webui.start_server(
                        '127.0.0.1', 0, lambda: {**state, 'ingest_events': ledger.list_ingest_events(), 'channel_telemetry': ledger.list_channel_telemetry(), 'page_watches': ledger.list_page_watches()},
                        ovr_path, lambda: True, ledger=ledger, visual_fn=fake_visual,
                    )
                    port = srv.server_address[1]
                    try:
                        # 1. Unauthorized webhook rejected 401
                        req_unauth = Request(f'http://127.0.0.1:{port}/api/ingest', data=b'{"title":"x"}', headers={'Content-Type': 'application/json'}, method='POST')
                        with self.assertRaises(HTTPError) as ctx:
                            urlopen(req_unauth)
                        self.assertEqual(ctx.exception.code, 401)

                        # 2. Authorized webhook ingested + deduped on 2nd send
                        payload = json.dumps({
                            'channel': 'android_notification',
                            'package_name': 'com.ebay.mobile',
                            'title': 'Dell Wyse 5070 8GB RAM 64GB SSD - $20',
                            'url': 'https://www.ebay.com/itm/555111222',
                            'message_id': 'and-unique-001',
                        }).encode('utf-8')
                        req_ok = Request(f'http://127.0.0.1:{port}/api/ingest', data=payload, headers={'Content-Type': 'application/json', 'X-Ingest-Token': 'tok-12345'}, method='POST')
                        r1 = json.loads(urlopen(req_ok).read().decode())
                        self.assertEqual(r1['accepted'], 1)
                        r2 = json.loads(urlopen(req_ok).read().decode())
                        self.assertEqual(r2['duplicates'], 1)

                        # 3. Visual analyze endpoint enqueues extracted item
                        png_b64 = base64.b64encode(_make_valid_png()).decode()
                        v_req = Request(
                            f'http://127.0.0.1:{port}/api/visual/analyze',
                            data=json.dumps({'ui_console': True, 'image_b64': png_b64, 'source_label': 'FacebookMarketplace'}).encode(),
                            headers={'Content-Type': 'application/json'}, method='POST',
                        )
                        vres = json.loads(urlopen(v_req).read().decode())
                        self.assertTrue(vres['ok'])
                        self.assertEqual(vres['enqueued']['accepted'], 1)

                        # 4. PageWatch CRUD via Web UI
                        pw_req = Request(
                            f'http://127.0.0.1:{port}/api/pagewatch/add',
                            data=json.dumps({'name': 'TestWatch', 'url': 'https://example.com/watch', 'mode': 'jsonld'}).encode(),
                            headers={'Content-Type': 'application/json'}, method='POST',
                        )
                        pwres = json.loads(urlopen(pw_req).read().decode())
                        self.assertTrue(pwres['ok'])
                        self.assertEqual(len(ledger.list_page_watches()), 1)

                        # 5. Cross-channel dedup preserves multiple evidence sources!
                        d_email = h.Deal('Email:eBay', '1', 'Dell Wyse 5070', 'https://ebay.com/itm/1?utm_source=x', D('20.00'), condition='used_good', shipping=D('0.00'))
                        d_android = h.Deal('Android:eBay', '1', 'Dell Wyse 5070', 'https://ebay.com/itm/1', D('20.00'), condition='used_good', shipping=D('0.00'))
                        merged = reporting.unique([d_email, d_android])
                        self.assertEqual(len(merged), 1)
                        self.assertEqual(merged[0].evidence_sources, ['Email:eBay', 'Android:eBay'])

                        # 6. No fake .invalid URLs emitted in Telegram messages
                        d_app = h.Deal('Android:Facebook', 'a1', 'Dell Wyse 5070', 'https://local-ingest.invalid/android_notification/abc', D('20.00'), shipping=D('0.00'))
                        msg_app = h.message(d_app)
                        self.assertNotIn('local-ingest.invalid', msg_app)
                        self.assertIn('暂无公开直连 URL', msg_app)

                        # 7. Validate example configuration loads cleanly
                        ex_cfg = h.load(ROOT / 'config.example.json')
                        self.assertTrue(len(ex_cfg.get('sources', [])) >= 1)
                    finally:
                        srv.shutdown()
                        srv.server_close()
            finally:
                ledger.db.close()


if __name__ == '__main__':
    unittest.main()
