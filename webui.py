"""Lightweight private Tailscale-only Web UI & dynamic source control (stdlib only)."""
import html
import json
import os
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import ingest


def source_id(src, idx):
    name = src.get('name') or src.get('type') or f'src-{idx}'
    return f"{src.get('type','unknown')}:{name}"


def load_overrides(path):
    p = Path(path)
    if not p.is_file():
        return {'sources': {}, 'custom_feeds': []}
    try:
        data = json.loads(p.read_text(encoding='utf8'))
        if not isinstance(data, dict):
            return {'sources': {}, 'custom_feeds': []}
        data.setdefault('sources', {})
        data.setdefault('custom_feeds', [])
        return data
    except (OSError, ValueError):
        return {'sources': {}, 'custom_feeds': []}


def save_overrides(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf8')
    os.replace(tmp, p)


def apply_overrides(cfg, overrides):
    out = json.loads(json.dumps(cfg))
    src_ov = overrides.get('sources', {}) if isinstance(overrides, dict) else {}
    for idx, src in enumerate(out.get('sources', [])):
        sid = source_id(src, idx)
        ov = src_ov.get(sid)
        if isinstance(ov, dict):
            for k in ('enabled', 'allow_ai', 'authorized', 'persist_history', 'pickup_only'):
                if k in ov and isinstance(ov[k], bool):
                    src[k] = ov[k]
            for k in ('zip_code',):
                if k in ov and isinstance(ov[k], str):
                    src[k] = ov[k].strip()[:10]
            for k in ('max_distance_miles', 'min_interval_seconds'):
                if k in ov and ov[k] is not None:
                    try:
                        src[k] = int(ov[k])
                    except (TypeError, ValueError):
                        pass
            if 'store_ids' in ov and isinstance(ov['store_ids'], list):
                src['store_ids'] = [str(x).strip() for x in ov['store_ids'] if str(x).strip()]
    for cf in overrides.get('custom_feeds', []) if isinstance(overrides, dict) else []:
        if isinstance(cf, dict) and cf.get('url') and cf.get('name'):
            item = {
                'type': 'feed',
                'name': str(cf['name'])[:80],
                'url': str(cf['url']),
                'enabled': bool(cf.get('enabled', True)),
                'authorized': bool(cf.get('authorized', True)),
                'persist_history': bool(cf.get('persist_history', True)),
                'allow_ai': bool(cf.get('allow_ai', True)),
                'default_condition': str(cf.get('default_condition', 'new')),
                'skip_roundups': bool(cf.get('skip_roundups', True)),
            }
            sid = source_id(item, len(out['sources']))
            ov = src_ov.get(sid)
            if isinstance(ov, dict):
                for k in ('enabled', 'allow_ai'):
                    if k in ov and isinstance(ov[k], bool):
                        item[k] = ov[k]
            out['sources'].append(item)
    if isinstance(overrides, dict) and isinstance(overrides.get('homelab'), dict):
        hl = out.setdefault('homelab', {})
        if overrides['homelab'].get('home_zip'):
            hl['home_zip'] = str(overrides['homelab']['home_zip']).strip()[:10]
        if overrides['homelab'].get('max_pickup_miles') is not None:
            try:
                hl['max_pickup_miles'] = max(5, min(500, int(overrides['homelab']['max_pickup_miles'])))
            except (TypeError, ValueError):
                pass
    return out


def env_readiness(src):
    stype = src.get('type')
    req = {
        'bestbuy': ['BESTBUY_API_KEY'],
        'ebay': ['EBAY_CLIENT_ID', 'EBAY_CLIENT_SECRET'],
        'pricebuddy': ['PRICEBUDDY_TOKEN'],
        'woot': ['WOOT_API_KEY'],
        'reddit': ['REDDIT_CLIENT_ID', 'REDDIT_CLIENT_SECRET'],
        'email_imap': ['EMAIL_IMAP_HOST', 'EMAIL_IMAP_USER', 'EMAIL_IMAP_PASS'],
    }.get(stype, [])
    if stype == 'freshrss' and not src.get('feed_url'):
        req = ['FRESHRSS_API_PASS']
    missing = [k for k in req if not os.getenv(k) and not (stype == 'email_imap' and k == 'EMAIL_IMAP_HOST' and src.get('imap_host')) and not (stype == 'email_imap' and k == 'EMAIL_IMAP_USER' and src.get('username'))]
    return {'required': req, 'missing': missing, 'ready': not missing}


def start_server(host, port, get_state, overrides_path, trigger_scan, ledger=None, test_source_fn=None, visual_fn=None, market_research_fn=None):
    lock = threading.Lock()
    nonce_cache = ingest.NonceReplayCache(ttl_sec=600, max_entries=5000)
    rate_limiter = ingest.IngestRateLimiter(max_requests=30, window_sec=60)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send_json(self, code, payload):
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode('utf8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, code, body_str):
            body = body_str.encode('utf8')
            self.send_response(code)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Frame-Options', 'SAMEORIGIN')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _redirect_home(self):
            self.send_response(303)
            self.send_header('Location', '/')
            self.end_headers()

        def do_GET(self):
            sp = urlsplit(self.path)
            path = sp.path
            if path == '/health':
                return self._send_json(200, {'ok': True})
            if path == '/download/android-apk':
                return self._send_json(404, {'error': 'apk_not_bundled'})
            if path == '/api/devices':
                return self._send_json(200, ledger.list_device_keys() if ledger else [])
            if path == '/api/watchlist':
                return self._send_json(200, ledger.list_watchlist() if ledger else [])
            if path == '/api/history/curve':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                qs = parse_qs(sp.query)
                key = (qs.get('key') or [''])[0]
                cond = (qs.get('condition') or [''])[0] or None
                days = int((qs.get('days') or ['90'])[0] or 90)
                return self._send_json(200, ledger.price_curve(key, condition=cond, days=days))
            state = get_state()
            if path == '/api/coverage':
                return self._send_json(200, state.get('category_coverage', []))
            if path == '/api/market-research':
                return self._send_json(200, state.get('market_research', {}))
            if path == '/api/categories':
                return self._send_json(200, state.get('category_settings', []))
            if path == '/api/status':
                return self._send_json(200, state)
            if path == '/':
                return self._send_html(200, render_dashboard(state))
            return self._send_json(404, {'error': 'not_found'})

        def do_POST(self):
            path = urlsplit(self.path).path
            is_public_funnel = (self.headers.get('X-Public-Funnel') == '1')
            if is_public_funnel and path != '/api/ingest':
                return self._send_json(403, {'error': 'public_ingest_only'})
            cap = 65536 if is_public_funnel else (5_500_000 if path in ('/api/ingest', '/api/visual/analyze') else 65536)
            raw_len = max(0, int(self.headers.get('Content-Length', '0') or '0'))
            if raw_len > cap:
                return self._send_json(413, {'error': f'payload_too_large_max_{cap}'})
            raw_bytes = self.rfile.read(raw_len)
            raw = raw_bytes.decode('utf8', 'ignore')
            ctype = self.headers.get('Content-Type', '')
            is_json = 'application/json' in ctype
            if is_json:
                try:
                    data = json.loads(raw or '{}')
                except ValueError:
                    return self._send_json(400, {'error': 'invalid_json'})
            else:
                parsed = parse_qs(raw, keep_blank_values=True)
                data = {k: v[0] for k, v in parsed.items()}

            if path == '/api/ingest':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                rl_key = (self.headers.get('X-Device-Id') or self.headers.get('X-Forwarded-For') or self.client_address[0] or 'anon').strip()
                if not rate_limiter.allow(rl_key):
                    return self._send_json(429, {'error': 'rate_limit_exceeded'})
                ok_auth, auth_msg = ingest.verify_ingest_auth(
                    self.headers,
                    raw_bytes,
                    os.getenv('INGEST_SECRET', ''),
                    timestamp_header=self.headers.get('X-Ingest-Timestamp', ''),
                    signature_header=self.headers.get('X-Ingest-Signature', ''),
                    is_public_funnel=is_public_funnel,
                    device_lookup=ledger.get_active_device_secret,
                    nonce_cache=nonce_cache,
                )
                if not ok_auth:
                    return self._send_json(401, {'error': auth_msg})
                if auth_msg.startswith('device_hmac:'):
                    ledger.touch_device_key(auth_msg.split(':', 1)[1])
                # Optional visual shortcut when Android/Extension sends image_b64 without title (private Tailscale only)
                if not is_public_funnel and isinstance(data, dict) and data.get('image_b64') and not data.get('url') and visual_fn:
                    vres = visual_fn(data)
                    return self._send_json(200 if vres.get('ok') else 400, vres)
                try:
                    norm, rej = ingest.normalize_ingest_payload(data, default_channel='webhook')
                except ValueError as exc:
                    return self._send_json(400, {'error': str(exc)})
                is_dry = isinstance(data, dict) and (str(data.get('synthetic', '')).lower() in ('1', 'true', 'yes') or str(data.get('dry_run', '')).lower() in ('1', 'true', 'yes'))
                if is_dry:
                    return self._send_json(200, {'ok': True, 'dry_run': True, 'auth': auth_msg, 'accepted': len(norm), 'duplicates': 0, 'rejected': rej, 'items': norm})
                enq = ledger.enqueue_ingest_items(
                    norm, client_info=self.headers.get('User-Agent', '')[:100],
                    verified_origin='device' if auth_msg.startswith('device_hmac:') else '',
                )
                if norm and str(data.get('trigger_scan', 'true') if isinstance(data, dict) else 'true').lower() in ('1', 'true', 'yes'):
                    trigger_scan()
                return self._send_json(200, {'ok': True, 'auth': auth_msg, 'accepted': enq['accepted'], 'duplicates': enq['duplicates'], 'rejected': rej})

            if path == '/api/devices/create':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                try:
                    created = ledger.create_or_rotate_device_key(data.get('device_id', ''), label=data.get('label', ''))
                except ValueError as exc:
                    return self._send_json(400, {'error': str(exc)})
                return self._send_json(200, {'ok': True, **created})

            if path == '/api/devices/revoke':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                ok_rev = ledger.revoke_device_key(data.get('device_id', ''))
                return self._send_json(200, {'ok': ok_rev, 'device_id': data.get('device_id', '')})

            if path == '/api/visual/analyze':
                if not visual_fn:
                    return self._send_json(503, {'error': 'visual_collector_unavailable'})
                # Allow either authenticated INGEST_SECRET external client OR same-origin Tailscale Web UI console
                if os.getenv('INGEST_SECRET', '') and not data.get('ui_console'):
                    ok_auth, auth_msg = ingest.verify_ingest_auth(
                        self.headers,
                        raw_bytes,
                        os.getenv('INGEST_SECRET', ''),
                        timestamp_header=self.headers.get('X-Ingest-Timestamp', ''),
                        signature_header=self.headers.get('X-Ingest-Signature', ''),
                    )
                    if not ok_auth:
                        return self._send_json(401, {'error': auth_msg})
                res = visual_fn(data)
                if res.get('ok') and res.get('items'):
                    trigger_scan()
                if is_json or data.get('ui_console'):
                    return self._send_json(200 if res.get('ok') else 400, res)
                return self._redirect_home()

            if path == '/api/market-research/run':
                if not market_research_fn:
                    return self._send_json(503, {'error': 'market_research_unavailable'})
                return self._send_json(200, market_research_fn())

            if path == '/api/categories':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                try:
                    cat = ledger.upsert_category_setting(data)
                except ValueError as exc:
                    return self._send_json(400, {'error': str(exc)})
                if is_json:
                    return self._send_json(200, {'ok': True, 'category': cat})
                return self._redirect_home()

            if path == '/api/scan':
                triggered = trigger_scan()
                if is_json:
                    return self._send_json(200, {'triggered': triggered})
                return self._redirect_home()

            if path == '/api/sources/toggle':
                sid = str(data.get('id', ''))
                field = str(data.get('field', 'enabled'))
                if not sid or field not in ('enabled', 'allow_ai', 'persist_history', 'authorized'):
                    return self._send_json(400, {'error': 'invalid_params'})
                with lock:
                    ov = load_overrides(overrides_path)
                    cur = ov['sources'].setdefault(sid, {})
                    if 'value' in data:
                        val = str(data['value']).lower() in ('1', 'true', 'yes', 'on')
                    else:
                        val = not bool(cur.get(field, False))
                    cur[field] = val
                    save_overrides(overrides_path, ov)
                if is_json:
                    return self._send_json(200, {'id': sid, field: val})
                return self._redirect_home()

            if path == '/api/sources/config':
                sid = str(data.get('id', ''))
                if not sid:
                    return self._send_json(400, {'error': 'missing_id'})
                with lock:
                    ov = load_overrides(overrides_path)
                    cur = ov['sources'].setdefault(sid, {})
                    if 'zip_code' in data:
                        cur['zip_code'] = str(data['zip_code']).strip()[:10]
                    if 'max_distance_miles' in data and str(data['max_distance_miles']).strip():
                        try:
                            cur['max_distance_miles'] = max(1, min(250, int(data['max_distance_miles'])))
                        except ValueError:
                            return self._send_json(400, {'error': 'invalid_distance'})
                    if 'store_ids' in data:
                        raw_st = data['store_ids']
                        if isinstance(raw_st, list):
                            cur['store_ids'] = [str(x).strip() for x in raw_st if str(x).strip()]
                        else:
                            cur['store_ids'] = [x.strip() for x in str(raw_st).split(',') if x.strip()]
                    if 'pickup_only' in data:
                        cur['pickup_only'] = str(data['pickup_only']).lower() in ('1', 'true', 'yes', 'on')
                    if 'min_interval_seconds' in data and str(data['min_interval_seconds']).strip():
                        try:
                            cur['min_interval_seconds'] = max(300, int(data['min_interval_seconds']))
                        except ValueError:
                            return self._send_json(400, {'error': 'invalid_interval'})
                    if 'authorized' in data:
                        cur['authorized'] = str(data['authorized']).lower() in ('1', 'true', 'yes', 'on')
                    save_overrides(overrides_path, ov)
                if is_json:
                    return self._send_json(200, {'id': sid, 'updated': cur})
                return self._redirect_home()

            if path == '/api/sources/test':
                sid = str(data.get('id', ''))
                if not sid or not test_source_fn:
                    return self._send_json(400, {'ok': False, 'error': 'unavailable'})
                res = test_source_fn(sid)
                return self._send_json(200, res)

            if path == '/api/watchlist/add':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                try:
                    wid = ledger.add_watchlist(data)
                except ValueError as exc:
                    return self._send_json(400, {'error': str(exc)})
                if is_json:
                    return self._send_json(200, {'id': wid, 'ok': True})
                return self._redirect_home()

            if path == '/api/watchlist/toggle':
                if not ledger or not str(data.get('id', '')).isdigit():
                    return self._send_json(400, {'error': 'invalid_id'})
                en = (str(data['enabled']).lower() in ('1', 'true', 'yes', 'on')) if 'enabled' in data else None
                new_state = ledger.toggle_watchlist(int(data['id']), enabled=en)
                if is_json:
                    return self._send_json(200, {'id': int(data['id']), 'enabled': new_state})
                return self._redirect_home()

            if path == '/api/watchlist/delete':
                if not ledger or not str(data.get('id', '')).isdigit():
                    return self._send_json(400, {'error': 'invalid_id'})
                ok = ledger.delete_watchlist(int(data['id']))
                if is_json:
                    return self._send_json(200, {'deleted': ok})
                return self._redirect_home()

            if path == '/api/research/add':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                try:
                    bid = ledger.add_research_benchmark(data)
                except ValueError as exc:
                    return self._send_json(400, {'error': str(exc)})
                if is_json:
                    return self._send_json(200, {'id': bid, 'ok': True})
                return self._redirect_home()

            if path == '/api/research/delete':
                if not ledger or not str(data.get('id', '')).isdigit():
                    return self._send_json(400, {'error': 'invalid_id'})
                ok = ledger.delete_research_benchmark(int(data['id']))
                if is_json:
                    return self._send_json(200, {'deleted': ok})
                return self._redirect_home()

            if path == '/api/feedback':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                fid = ledger.add_feedback(
                    data.get('deal_key', ''),
                    data.get('title', 'Unknown'),
                    data.get('source', ''),
                    reason=data.get('reason', 'false_positive'),
                )
                if is_json:
                    return self._send_json(200, {'id': fid, 'ok': True})
                return self._redirect_home()

            if path == '/api/catalog/add':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                try:
                    did = ledger.add_dynamic_catalog(data)
                except ValueError as exc:
                    return self._send_json(400, {'error': str(exc)})
                if is_json:
                    return self._send_json(200, {'id': did, 'ok': True})
                return self._redirect_home()

            if path == '/api/catalog/toggle':
                if not ledger or not str(data.get('id', '')).isdigit():
                    return self._send_json(400, {'error': 'invalid_id'})
                nv = ledger.toggle_dynamic_catalog(int(data['id']))
                if is_json:
                    return self._send_json(200, {'id': int(data['id']), 'enabled': nv})
                return self._redirect_home()

            if path == '/api/catalog/delete':
                if not ledger or not str(data.get('id', '')).isdigit():
                    return self._send_json(400, {'error': 'invalid_id'})
                ok = ledger.delete_dynamic_catalog(int(data['id']))
                if is_json:
                    return self._send_json(200, {'deleted': ok})
                return self._redirect_home()

            if path == '/api/homelab/budget':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                try:
                    ledger.upsert_homelab_budget(
                        data.get('slug', ''),
                        data.get('ideal_price', ''),
                        data.get('max_price', ''),
                        label=data.get('label'),
                        enabled=str(data.get('enabled', 'true')).lower() in ('1', 'true', 'yes', 'on'),
                    )
                except ValueError as exc:
                    return self._send_json(400, {'error': str(exc)})
                if is_json:
                    return self._send_json(200, {'ok': True, 'slug': data.get('slug')})
                return self._redirect_home()

            if path == '/api/homelab/location':
                with lock:
                    ov = load_overrides(overrides_path)
                    hl = ov.setdefault('homelab', {})
                    if 'home_zip' in data:
                        hl['home_zip'] = str(data['home_zip']).strip()[:10]
                    if 'max_pickup_miles' in data and str(data['max_pickup_miles']).strip():
                        try:
                            hl['max_pickup_miles'] = max(5, min(500, int(data['max_pickup_miles'])))
                        except ValueError:
                            return self._send_json(400, {'error': 'invalid_distance'})
                    save_overrides(overrides_path, ov)
                if is_json:
                    return self._send_json(200, {'ok': True, 'homelab': hl})
                return self._redirect_home()

            if path == '/api/manual/add':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                try:
                    mid = ledger.add_manual_deal(data)
                except ValueError as exc:
                    return self._send_json(400, {'error': str(exc)})
                if str(data.get('trigger_scan', 'true')).lower() in ('1', 'true', 'yes', 'on'):
                    trigger_scan()
                if is_json:
                    return self._send_json(200, {'id': mid, 'ok': True})
                return self._redirect_home()

            if path == '/api/feeds/add':
                name = str(data.get('name', '')).strip()[:80]
                url = str(data.get('url', '')).strip()
                if not name or not (url.startswith('https://') or url.startswith('http://')):
                    return self._send_json(400, {'error': 'invalid_feed'})
                with lock:
                    ov = load_overrides(overrides_path)
                    ov['custom_feeds'] = [f for f in ov['custom_feeds'] if f.get('name') != name]
                    ov['custom_feeds'].append({
                        'name': name,
                        'url': url,
                        'enabled': True,
                        'authorized': True,
                        'persist_history': True,
                        'allow_ai': True,
                        'default_condition': 'new',
                        'skip_roundups': True,
                    })
                    save_overrides(overrides_path, ov)
                if is_json:
                    return self._send_json(200, {'added': name})
                return self._redirect_home()

            if path == '/api/pagewatch/add':
                if not ledger:
                    return self._send_json(503, {'error': 'ledger_unavailable'})
                try:
                    pwid = ledger.add_page_watch(data)
                except ValueError as exc:
                    return self._send_json(400, {'error': str(exc)})
                if is_json:
                    return self._send_json(200, {'ok': True, 'id': pwid})
                return self._redirect_home()

            if path == '/api/pagewatch/toggle':
                if not ledger or not str(data.get('id', '')).isdigit():
                    return self._send_json(400, {'error': 'invalid_id'})
                nv = ledger.toggle_page_watch(int(data['id']))
                if is_json:
                    return self._send_json(200, {'id': int(data['id']), 'enabled': nv})
                return self._redirect_home()

            if path == '/api/pagewatch/delete':
                if not ledger or not str(data.get('id', '')).isdigit():
                    return self._send_json(400, {'error': 'invalid_id'})
                ok = ledger.delete_page_watch(int(data['id']))
                if is_json:
                    return self._send_json(200, {'deleted': ok})
                return self._redirect_home()

            return self._send_json(404, {'error': 'not_found'})

    srv = ThreadingHTTPServer((host, int(port)), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def _render_svg_curve(curve):
    pts = (curve or {}).get('points') or []
    if len(pts) < 2:
        return '<svg id="curve-svg" width="100%" height="120" viewBox="0 0 640 120"><text x="16" y="65" fill="#6b7280" font-size="13">Select a tracked model/URL with >=2 points to view 90d curve.</text></svg>'
    prices = [p['price'] for p in pts]
    lo, hi = min(prices), max(prices)
    span = (hi - lo) or 1.0
    coords = []
    for i, p in enumerate(pts):
        x = 30 + (580 * i / max(1, len(pts) - 1))
        y = 100 - (80 * (p['price'] - lo) / span)
        coords.append(f'{x:.1f},{y:.1f}')
    return (
        f'<svg id="curve-svg" width="100%" height="120" viewBox="0 0 640 120" style="background:#fafafa;border:1px solid #e5e7eb;border-radius:8px">'
        f'<polyline fill="none" stroke="#2563eb" stroke-width="2" points="{" ".join(coords)}"/>'
        f'<text x="8" y="18" fill="#374151" font-size="11">High ${hi:.2f}</text>'
        f'<text x="8" y="112" fill="#166534" font-size="11">Low ${lo:.2f} | 30d med: {curve.get("med_30d") or "-"} | 90d med: {curve.get("med_90d") or "-"} (n={len(pts)})</text>'
        f'</svg>'
    )


def render_dashboard(state):
    esc = lambda x: html.escape(str(x), quote=True)
    meta = state.get('meta', {})
    ops = state.get('ops_metrics', {})
    fb = state.get('feedback', {'total': 0, 'items': []})
    research = state.get('research_benchmarks', [])
    dyn_cat = state.get('dynamic_catalog', [])
    hl_budgets = state.get('homelab_budgets', [])
    manual_deals = state.get('manual_deals', [])
    ingest_events = state.get('ingest_events', [])
    channel_telemetry = state.get('channel_telemetry', [])
    page_watches = state.get('page_watches', [])
    cat_cov = state.get('category_coverage', [])
    ai_degraded = state.get('ai_degraded_reason', '')
    ingest_secret_set = state.get('ingest_secret_set', False)
    default_curve = state.get('default_curve', {})
    sources = state.get('sources', [])
    watchlist = state.get('watchlist', [])
    api_usage = state.get('api_usage', [])
    digest_items = state.get('digest_items', [])
    candidates = state.get('candidates', [])
    history = state.get('history_summary', [])

    wl_rows = []
    for w in watchlist:
        spec_txt = []
        if w.get('min_ram_gb'):
            spec_txt.append(f"RAM>={w['min_ram_gb']}GB")
        if w.get('min_ssd_gb'):
            spec_txt.append(f"SSD>={w['min_ssd_gb']}GB")
        if w.get('conditions'):
            spec_txt.append(w['conditions'])
        if w.get('retailers'):
            spec_txt.append('@' + w['retailers'])
        if w.get('max_distance_miles'):
            spec_txt.append(f"<={w['max_distance_miles']}mi")
        st_cls = 'ok' if w.get('enabled') else 'off'
        wl_rows.append(
            f'<tr><td><strong>{esc(w.get("name",""))}</strong><br><small>Keywords: {esc(w.get("keywords",""))}'
            + (f' | Model: <code>{esc(w["model_id"])}</code>' if w.get('model_id') else '')
            + f'</small></td><td>{("≤ $" + esc(w["target_price"])) if w.get("target_price") else "Dynamic valuation"}</td>'
            f'<td>{esc(" | ".join(spec_txt) or "Any")}</td>'
            f'<td>{esc(w.get("scan_interval_seconds",900))}s</td>'
            f'<td><span class="badge {st_cls}">{"Active" if w.get("enabled") else "Paused"}</span></td>'
            f'<td><form method="post" action="/api/watchlist/toggle" style="display:inline"><input type="hidden" name="id" value="{esc(w["id"])}"><button type="submit">{"Pause" if w.get("enabled") else "Resume"}</button></form> '
            f'<form method="post" action="/api/watchlist/delete" style="display:inline"><input type="hidden" name="id" value="{esc(w["id"])}"><button type="submit">Delete</button></form></td></tr>'
        )

    rb_rows = []
    for rb in research:
        med_str = f"${rb['median_price']}" if rb.get('median_price') else '<small>未提供</small>'
        rng_str = f"${rb.get('min_price') or '?'}~${rb.get('max_price') or '?'}" if (rb.get('min_price') or rb.get('max_price')) else '-'
        rb_rows.append(
            f'<tr><td>{esc(rb.get("specs") or rb.get("model_id"))}'
            + (f'<br><small>Model: <code>{esc(rb["model_id"])}</code></small>' if rb.get('model_id') else '')
            + f'</td><td>{esc(rb.get("condition",""))}</td>'
            f'<td>${esc(rb.get("avg_price",""))} / {med_str}</td>'
            f'<td>{esc(rng_str)} (n={esc(rb.get("sample_count",1))})</td>'
            f'<td>{esc(rb.get("date_range",""))}<br><small>{esc(rb.get("evidence_source",""))}</small></td>'
            f'<td><form method="post" action="/api/research/delete" style="display:inline"><input type="hidden" name="id" value="{esc(rb["id"])}"><button type="submit">Delete</button></form></td></tr>'
        )

    bb_panel = ''
    src_rows = []
    for s in sources:
        sid = s['id']
        ready = 'Ready' if s['ready'] else ('Missing Key: ' + ', '.join(s['missing']))
        status_cls = 'ok' if (s['enabled'] and s['ready'] and s.get('authorized')) else ('warn' if s['enabled'] else 'off')
        btn_lbl = 'Disable' if s['enabled'] else 'Enable'
        next_val = 'false' if s['enabled'] else 'true'
        ai_lbl = 'AI: ON' if s.get('allow_ai') else 'AI: OFF'
        ai_next = 'false' if s.get('allow_ai') else 'true'
        eff_int = s.get('effective_interval_seconds', s.get('min_interval_seconds', 900))
        app_note = s.get('approval_note', '')
        src_rows.append(
            f'<tr><td><code>{esc(sid)}</code><br><small>Effective Poll: {esc(eff_int)}s</small></td>'
            f'<td><span class="badge {status_cls}">{"Enabled" if s["enabled"] else "Disabled"}</span></td>'
            f'<td>{esc(ready)}<br><small>{esc(app_note)}</small></td>'
            f'<td>{"Yes" if s.get("authorized") else "No"}</td>'
            f'<td><form method="post" action="/api/sources/toggle" style="display:inline">'
            f'<input type="hidden" name="id" value="{esc(sid)}"><input type="hidden" name="field" value="enabled">'
            f'<input type="hidden" name="value" value="{next_val}"><button type="submit">{btn_lbl}</button></form> '
            f'<form method="post" action="/api/sources/toggle" style="display:inline">'
            f'<input type="hidden" name="id" value="{esc(sid)}"><input type="hidden" name="field" value="allow_ai">'
            f'<input type="hidden" name="value" value="{ai_next}"><button type="submit">{ai_lbl}</button></form> '
            f'<button type="button" onclick="testSource(\'{esc(sid)}\', this)">Test</button> <span class="test-res"></span></td></tr>'
        )
        if s.get('type') == 'bestbuy':
            st_str = ','.join(s.get('store_ids') or [])
            chk = 'checked' if s.get('pickup_only') else ''
            bb_panel = f'''<form method="post" action="/api/sources/config" style="margin-bottom:18px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px">
  <strong>Best Buy Open Box ZIP / Store / Pickup Filter (takes effect immediately when BESTBUY_API_KEY is approved &amp; set):</strong><br><div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
  <input type="hidden" name="id" value="{esc(sid)}">
  ZIP <input type="text" name="zip_code" value="{esc(s.get("zip_code",""))}" placeholder="95014" size="7">
  Max Miles <input type="text" name="max_distance_miles" value="{esc(s.get("max_distance_miles",25))}" size="4">
  Store IDs <input type="text" name="store_ids" value="{esc(st_str)}" placeholder="e.g. 139,144" size="14">
  <label><input type="checkbox" name="pickup_only" value="true" {chk}> Pickup-Only</label>
  <button type="submit">Save Filter</button></div></form>'''

    deal_rows = []
    for d in candidates:
        triage_badge = d.get('triage', 'instant').upper()
        cat_badge = d.get('category', 'general_tech')
        wl_txt = (' | Watchlist: ' + ', '.join(d.get('watchlist_names') or [])) if d.get('watchlist_names') else ''
        vst = d.get('verify_status') or ''
        ver_txt = f'<br><small>[{esc(vst)}] {esc(d["verify_note"])}</small>' if d.get('verify_note') else ''
        mref_txt = f"${d['market_ref']} ({d.get('market_range') or '-'})" if d.get('market_ref') else '市场参考价暂不可用'
        disc_txt = f" | -{d['discount_vs_market']}% (-${d['savings_vs_market']})" if d.get('discount_vs_market') else ''
        win_txt = f"30d:${d.get('hist_30d_ref') or '-'} | 90d:${d.get('hist_90d_ref') or '-'} | Min:${d.get('hist_min_all') or '-'}"
        msrp_txt = f" | MSRP:${d['official_msrp']}" if d.get('official_msrp') else ''
        tgt_txt = f" | Ideal<=${d.get('ideal_price') or '-'} Max<=${d.get('max_accept_price') or '-'}" if (d.get('ideal_price') or d.get('max_accept_price')) else ''
        hw = d.get('hardware') or {}
        hw_txt = ''
        if hw:
            ml = f"{hw['vram_gb']}G VRAM" if hw.get('vram_gb') else (f"{hw['unified_mem_gb']}G Unified" if hw.get('unified_mem_gb') else hw.get('memory_type', ''))
            bw = f" @{hw['memory_bandwidth_gbs']}GB/s" if hw.get('memory_bandwidth_gbs') else ''
            hw_txt = f'<br><small>HW: {esc(ml)}{esc(bw)} | {esc(hw.get("architecture",""))} | {esc(hw.get("quant_target",""))}</small>'
        loc_txt = f' · {esc(d["pickup_location"])} ({esc(d.get("distance_miles"))}mi)' if d.get('pickup_location') else ''
        fb_btn = (
            f'<form method="post" action="/api/feedback" style="display:inline;margin-top:4px">'
            f'<input type="hidden" name="deal_key" value="{esc(d.get("key",""))}">'
            f'<input type="hidden" name="title" value="{esc(d.get("title","")[:120])}">'
            f'<input type="hidden" name="source" value="{esc(d.get("source",""))}">'
            f'<input type="hidden" name="reason" value="false_positive">'
            f'<button type="submit" title="Report False Positive">误报反馈</button></form>'
        )
        deal_rows.append(
            f'<tr><td><a rel="noreferrer noopener" target="_blank" href="{esc(d.get("url",""))}">{esc(d.get("title",""))}</a>'
            f'<br><small><span class="badge">{esc(cat_badge)}</span> {esc(d.get("source",""))} &middot; {esc(d.get("price_type","fixed_price"))} &middot; {esc(d.get("completeness","complete"))}{loc_txt} &middot; <b>{esc(triage_badge)}</b>{esc(wl_txt)}</small>{hw_txt}</td>'
            f'<td>{esc(d.get("condition","unknown"))}<br><small>{esc(d.get("warranty_note") or "")}</small></td>'
            f'<td>${esc(d.get("price","-"))}<br><small>入手成本: ${esc(d.get("acquired_cost") or d.get("price") or "-")}<br>{esc(d.get("cost_breakdown") or "")}</small></td>'
            f'<td><strong>{esc(mref_txt)}{esc(disc_txt)}</strong><br><small>{esc(win_txt)}{esc(msrp_txt)}{esc(tgt_txt)}</small><br><small>{esc(d.get("tier_label",""))} ({esc(d.get("valuation_meta",""))})</small></td>'
            f'<td>{esc(d.get("promo_note") or "-")}{ver_txt}<br>{fb_btn}</td>'
            f'<td>{esc(d.get("ai_note") or "-")}</td></tr>'
        )

    contrib_rows = []
    for c_sid, cs in sorted((ops.get('source_contributions') or {}).items()):
        if cs.get('discovered', 0) or cs.get('errors', 0):
            contrib_rows.append(
                f'<tr><td><code>{esc(c_sid)}</code></td><td>{esc(cs.get("discovered",0))}</td>'
                f'<td>{esc(cs.get("qualified",0))}</td><td>{esc(cs.get("instant",0))}</td>'
                f'<td>{esc(cs.get("blocked",0))}</td><td>{esc(cs.get("errors",0))}</td></tr>'
            )

    dig_rows = []
    for it in digest_items[:25]:
        dig_rows.append(
            f'<tr><td><span class="badge">{esc(it.get("status","pending"))}</span> {esc(it.get("score",0))}</td>'
            f'<td><a rel="noreferrer noopener" target="_blank" href="{esc(it.get("url",""))}">{esc(it.get("title",""))}</a></td>'
            f'<td>${esc(it.get("price","-"))} ({esc(it.get("condition","unknown"))})</td>'
            f'<td><small>{esc(it.get("tier_label",""))}<br>{esc(it.get("signal_summary",""))}</small></td></tr>'
        )

    usage_rows = []
    for u in api_usage:
        usage_rows.append(
            f'<tr><td><code>{esc(u["source_type"])}</code></td><td>{esc(u["calls_today"])} / {esc(u["daily_quota_limit"])}</td>'
            f'<td>{esc(u["quota_remaining"])}</td><td>{esc(u["errors_today"])}</td><td>{esc(u["items_today"])}</td>'
            f'<td>{esc(u["min_interval_seconds"])}s / {esc(u["retention_days"])}d</td><td><small>{esc(u["tos_note"])}</small></td></tr>'
        )

    dc_rows = []
    for dc in dyn_cat:
        st_cls = 'ok' if dc.get('enabled') else 'off'
        spec_bits = []
        if dc.get('vram_gb'):
            spec_bits.append(f"{dc['vram_gb']}GB VRAM")
        if dc.get('unified_mem_gb'):
            spec_bits.append(f"{dc['unified_mem_gb']}GB Unified")
        if dc.get('release_date'):
            spec_bits.append(dc['release_date'])
        if dc.get('default_max_price'):
            spec_bits.append(f"Cap ${dc['default_max_price']}")
        dc_rows.append(
            f'<tr><td><code>{esc(dc["slug"])}</code><br><small>{esc(dc["category"])}</small></td>'
            f'<td>{esc(dc["required_keywords"])}</td><td>{esc(" | ".join(spec_bits) or "-")}<br><small>{esc(dc.get("spec_source",""))}</small></td>'
            f'<td><span class="badge {st_cls}">{"Active" if dc.get("enabled") else "Paused"}</span></td>'
            f'<td><form method="post" action="/api/catalog/toggle" style="display:inline"><input type="hidden" name="id" value="{esc(dc["id"])}"><button type="submit">Toggle</button></form> '
            f'<form method="post" action="/api/catalog/delete" style="display:inline"><input type="hidden" name="id" value="{esc(dc["id"])}"><button type="submit">Del</button></form></td></tr>'
        )

    hb_rows = []
    for hb in sorted(hl_budgets, key=lambda x: x['slug']):
        hb_rows.append(
            f'<tr><td><code>{esc(hb["slug"])}</code></td><td>{esc(hb["label"])}</td>'
            f'<td><form method="post" action="/api/homelab/budget" style="display:flex;gap:6px;align-items:center">'
            f'<input type="hidden" name="slug" value="{esc(hb["slug"])}">'
            f'Ideal $<input type="number" step="0.01" name="ideal_price" value="{esc(hb["ideal_price"])}" style="width:70px"> '
            f'Max $<input type="number" step="0.01" name="max_price" value="{esc(hb["max_price"])}" style="width:70px"> '
            f'<button type="submit">Save</button></form></td></tr>'
        )

    hist_rows = []
    for hrow in history:
        hk = hrow.get('key', '')
        hc = hrow.get('condition', '')
        hist_rows.append(
            f'<tr><td><code>{esc(hk)}</code></td>'
            f'<td>{esc(hc)}</td>'
            f'<td>{esc(hrow.get("n",0))}</td>'
            f'<td>${esc(hrow.get("min_price","-"))}</td>'
            f'<td>${esc(hrow.get("median_price","-"))}</td>'
            f'<td>{esc(hrow.get("last_seen",""))} <button type="button" onclick="loadCurve(\'{esc(hk)}\',\'{esc(hc)}\')">Curve</button></td></tr>'
        )
    curve_html = _render_svg_curve(default_curve)

    v_map = ops.get('verify_breakdown') or {}
    v_summary = ', '.join(f'{k}:{v}' for k, v in v_map.items()) if v_map else 'None yet'
    lat_txt = f"{ops['avg_latency_sec']}s" if ops.get('avg_latency_sec') is not None else 'N/A'

    return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Electronic Deal Hunter — Private Tailscale Console</title>
<style>
body{{font:14px/1.5 system-ui,-apple-system,sans-serif;margin:20px auto;max-width:1420px;padding:0 16px;background:#f7f8fa;color:#1f2937}}
h1,h2{{margin:0 0 10px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:10px;margin:14px 0}}
.card{{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:11px}}
.k{{font-size:12px;color:#6b7280}}.v{{font-size:18px;font-weight:700;margin-top:3px}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e5e7eb;border-radius:10px;overflow:hidden;margin:10px 0 22px}}
th,td{{padding:8px 10px;border-bottom:1px solid #eee;text-align:left;vertical-align:top}}
th{{background:#f3f4f6;font-weight:600}}
.badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600}}
.ok{{background:#dcfce7;color:#166534}}.warn{{background:#fef3c7;color:#92400e}}.off{{background:#e5e7eb;color:#374151}}
button{{padding:4px 10px;border:1px solid #d1d5db;border-radius:6px;background:#fff;cursor:pointer}}
button:hover{{background:#f3f4f6}}
input[type=text],input[type=url],input[type=number]{{padding:5px 8px;border:1px solid #d1d5db;border-radius:6px}}
a{{color:#1d4ed8;text-decoration:none}}a:hover{{text-decoration:underline}}
</style>
<script>
async function testSource(id, btn){{
  const out = btn.nextElementSibling;
  out.textContent = 'testing...';
  try{{
    const r = await fetch('/api/sources/test', {{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{id}})}});
    const j = await r.json();
    out.textContent = (j.ok ? 'OK: ' : 'ERR: ') + (j.message || j.status || '');
  }}catch(e){{ out.textContent = 'ERR'; }}
}}
async function loadCurve(key, cond){{
  const el = document.getElementById('curve-box');
  if(!el) return;
  try{{
    const r = await fetch('/api/history/curve?key=' + encodeURIComponent(key) + '&condition=' + encodeURIComponent(cond || ''));
    const c = await r.json();
    const pts = c.points || [];
    if(pts.length < 2){{ el.innerHTML = '<small>Insufficient points (&lt;2) for ' + key + '</small>'; return; }}
    const pr = pts.map(p => p.price), lo = Math.min(...pr), hi = Math.max(...pr), sp = (hi - lo) || 1;
    const coords = pts.map((p, i) => (30 + 580*i/(pts.length-1)).toFixed(1) + ',' + (100 - 80*(p.price-lo)/sp).toFixed(1)).join(' ');
    el.innerHTML = '<svg width="100%" height="120" viewBox="0 0 640 120" style="background:#fafafa;border:1px solid #e5e7eb;border-radius:8px">' +
      '<polyline fill="none" stroke="#2563eb" stroke-width="2" points="' + coords + '"/>' +
      '<text x="8" y="18" fill="#374151" font-size="11">' + key + ' | High $' + hi.toFixed(2) + '</text>' +
      '<text x="8" y="112" fill="#166534" font-size="11">Low $' + lo.toFixed(2) + ' | 30d med: ' + (c.med_30d || '-') + ' | 90d med: ' + (c.med_90d || '-') + ' (n=' + pts.length + ')</text></svg>';
  }}catch(e){{ el.textContent = 'Failed to load curve'; }}
}}
</script>
</head>
<body>
<h1>Electronic Deal Hunter <small style="font-size:13px;color:#6b7280">(Tailscale Private Console)</small></h1>
<p>Mode: <strong>{esc(meta.get("mode","unknown"))}</strong> &middot; Last scan: <code>{esc(meta.get("last_scan","never"))}</code> &middot;
Errors: <strong>{esc(meta.get("errors",0))}</strong> &middot; AI: <code>{esc(meta.get("ai_model","off"))}</code>
<form method="post" action="/api/scan" style="display:inline;margin-left:12px"><button type="submit">Scan Now</button></form>
</p>
<div class="grid">
  <div class="card"><div class="k">24h Discovered / Valid</div><div class="v">{esc(ops.get("discovered_24h", meta.get("discovered",0)))} / {esc(ops.get("qualified_24h", meta.get("qualified",0)))}</div></div>
  <div class="card"><div class="k">24h Instant / Blocked</div><div class="v">{esc(ops.get("instant_24h",0))} / {esc(ops.get("blocked_24h", meta.get("blocked_stale",0)))}</div></div>
  <div class="card"><div class="k">Avg Notify Latency</div><div class="v">{esc(lat_txt)}</div></div>
  <div class="card"><div class="k">False Positive Feedback</div><div class="v">{esc(fb.get("total",0))}</div></div>
  <div class="card"><div class="k">Watchlist / Research</div><div class="v">{esc(meta.get("watchlist_active",0))} / {esc(meta.get("research_count",0))}</div></div>
  <div class="card"><div class="k">History / Digest Queue</div><div class="v">{esc(meta.get("history_count",0))} / {esc(meta.get("digest_pending",0))}</div></div>
</div>
<p><small>24h Live Verification Breakdown: <code>{esc(v_summary)}</code> | Active Sources: {esc(meta.get("active_sources",0))} / {esc(len(sources))}</small></p>

<h2>Custom Watchlist (Drives Differentiated Scheduler Intervals)</h2>
<form method="post" action="/api/watchlist/add" style="margin-bottom:12px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
  Name <input type="text" name="name" placeholder="M4 Air 16/512" required size="14">
  Keywords <input type="text" name="keywords" placeholder="MacBook Air M4" required size="18">
  Budget $ <input type="number" min="0" step="0.01" name="target_price" placeholder="Optional" style="width:85px">
  Min RAM GB <input type="number" name="min_ram_gb" value="0" style="width:65px">
  Min SSD GB <input type="number" name="min_ssd_gb" value="0" style="width:70px">
  Cond <input type="text" name="conditions" placeholder="new,refurbished" size="12">
  Retailer <input type="text" name="retailers" placeholder="Best Buy,Amazon" size="12">
  Interval(s) <input type="number" name="scan_interval_seconds" value="900" style="width:75px">
  <button type="submit">Add Watchlist</button>
</form>
<table><thead><tr><th>Name &amp; Keywords</th><th>Target</th><th>Constraints</th><th>Interval</th><th>Status</th><th>Controls</th></tr></thead>
<tbody>{"".join(wl_rows) or '<tr><td colspan="6">No Watchlist rules configured yet.</td></tr>'}</tbody></table>

<h2>Manual Product Research Benchmarks (Terapeak Summary Entry &mdash; Zero Fabricated Fields)</h2>
<form method="post" action="/api/research/add" style="margin-bottom:12px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
  Model ID(opt) <input type="text" name="model_id" placeholder="macbook-air-13-m4-16-512" size="18">
  Specs <input type="text" name="specs" placeholder="MacBook Air M4 16GB 512GB" required size="20">
  Cond <input type="text" name="condition" value="used_good" required size="10">
  Avg $ <input type="number" step="0.01" name="avg_price" placeholder="799" required style="width:80px">
  Median $(opt) <input type="number" step="0.01" name="median_price" placeholder="blank if N/A" style="width:85px">
  Min $ <input type="number" step="0.01" name="min_price" style="width:75px">
  Max $ <input type="number" step="0.01" name="max_price" style="width:75px">
  N <input type="number" name="sample_count" value="10" style="width:60px">
  Range <input type="text" name="date_range" placeholder="2026-09~2026-12" required size="14">
  Source <input type="text" name="evidence_source" value="eBay Product Research" required size="16">
  <button type="submit">Add Benchmark</button>
</form>
<table><thead><tr><th>Specs / Model</th><th>Cond</th><th>Avg / Median</th><th>Range &amp; Samples</th><th>Date Range &amp; Source</th><th>Action</th></tr></thead>
<tbody>{"".join(rb_rows) or '<tr><td colspan="6">No manual Product Research benchmarks recorded yet.</td></tr>'}</tbody></table>

<h2>Latest Ranked Deals (Non-Restricted Only)</h2>
<table><thead><tr><th>Listing</th><th>Condition</th><th>Price</th><th>Price Basis &amp; Signals</th><th>Verify Status &amp; Feedback</th><th>AI Screen</th></tr></thead>
<tbody>{"".join(deal_rows) or '<tr><td colspan="6">No qualifying candidates recorded yet.</td></tr>'}</tbody></table>

<h2>Dynamic Data Sources &amp; API Approval Prerequisites</h2>
{bb_panel}
<table><thead><tr><th>Source</th><th>Status</th><th>Credentials &amp; Official Approval Notice</th><th>Authorized</th><th>Controls &amp; Test</th></tr></thead>
<tbody>{"".join(src_rows)}</tbody></table>

<form method="post" action="/api/feeds/add" style="margin-bottom:22px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px">
  <strong>Add Authorized RSS/Atom Feed:</strong>
  Name <input type="text" name="name" placeholder="DealNews-Monitors" required>
  URL <input type="url" name="url" placeholder="https://..." size="48" required>
  <button type="submit">Add Feed</button>
</form>

<h2>24h Per-Source Effectiveness Contribution</h2>
<table><thead><tr><th>Source</th><th>Discovered</th><th>Qualified</th><th>Instant Sent</th><th>Blocked OOS/Price</th><th>Errors</th></tr></thead>
<tbody>{"".join(contrib_rows) or '<tr><td colspan="6">Accumulating 24h run metrics...</td></tr>'}</tbody></table>

<h2>Daily Digest Pool (Top {esc(meta.get("digest_max_items",10))} Sent via Telegram; Overflow Retained Here &amp; SQLite)</h2>
<table><thead><tr><th>Status / Score</th><th>Deal</th><th>Price</th><th>Valuation &amp; Signals</th></tr></thead>
<tbody>{"".join(dig_rows) or '<tr><td colspan="4">Digest queue is empty.</td></tr>'}</tbody></table>

<h2>API Quota &amp; Terms Compliance Monitor (UTC Daily)</h2>
<table><thead><tr><th>Source Type</th><th>Calls / Cap</th><th>Remaining</th><th>Errors</th><th>Items</th><th>Min Interval / Retention</th><th>Terms &amp; Limits</th></tr></thead>
<tbody>{"".join(usage_rows)}</tbody></table>

<h2>Budget Homelab Caps &amp; Oregon Local Pickup Filter (ZIP {esc(meta.get("homelab_home_zip","97330"))}, &lt;= {esc(meta.get("homelab_max_miles",90))} mi)</h2>
<form method="post" action="/api/homelab/location" style="margin-bottom:10px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px;display:flex;gap:10px;flex-wrap:wrap;align-items:center">
  <strong>Corvallis/Albany/Salem/Eugene/Portland Radius:</strong>
  Home ZIP <input type="text" name="home_zip" value="{esc(meta.get("homelab_home_zip","97330"))}" size="7">
  Max Pickup Miles <input type="number" name="max_pickup_miles" value="{esc(meta.get("homelab_max_miles",90))}" style="width:70px">
  <button type="submit">Save Region</button>
</form>
<table><thead><tr><th>Model Key</th><th>Description</th><th>Ideal &amp; Max Acceptable Cap (Web UI Editable)</th></tr></thead>
<tbody>{"".join(hb_rows)}</tbody></table>

<h2>Manual Gated-Channel Link Import (Facebook Marketplace / Buy Nothing / Craigslist / Free Geek)</h2>
<form method="post" action="/api/manual/add" style="margin-bottom:16px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
  Source <input type="text" name="source_label" value="FacebookMarketplace" size="16">
  Title <input type="text" name="title" placeholder="HP T630 Thin Client 8GB 64GB" required size="24">
  URL <input type="url" name="url" placeholder="https://..." required size="24">
  Price $(0=Free) <input type="text" name="price" value="20" style="width:70px">
  Ship $ <input type="text" name="shipping" placeholder="0 or blank" style="width:70px">
  Type <select name="price_type"><option value="fixed_price">Fixed/BuyNow</option><option value="free">Free/Curb</option><option value="auction_current_bid">Auction Bid</option></select>
  Cat <select name="category"><option value="budget_homelab">budget_homelab</option><option value="local_ai_gpu">local_ai_gpu</option><option value="unified_ai_pc">unified_ai_pc</option><option value="smartphone">smartphone</option></select>
  City/ZIP <input type="text" name="pickup_city" placeholder="Corvallis" size="10">
  <button type="submit">Import &amp; Evaluate</button>
</form>

<h2>Dynamic Catalog Rules (Add New Official Categories, Series, GPUs, AI PCs, 2025+ Phones)</h2>
<form method="post" action="/api/catalog/add" style="margin-bottom:10px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
  Slug <input type="text" name="slug" placeholder="rtx-6090-48gb" required size="15">
  Category <select name="category"><option value="local_ai_gpu">local_ai_gpu</option><option value="unified_ai_pc">unified_ai_pc</option><option value="smartphone">smartphone</option><option value="budget_homelab">budget_homelab</option></select>
  Keywords <input type="text" name="required_keywords" placeholder="rtx 6090,48gb" required size="18">
  Release(Phone&gt;=2025) <input type="text" name="release_date" placeholder="2026-09-01" size="10">
  VRAM/Mem GB <input type="number" name="vram_gb" placeholder="VRAM" style="width:65px">
  Unified GB <input type="number" name="unified_mem_gb" placeholder="Unified" style="width:70px">
  Spec Source <input type="text" name="spec_source" placeholder="https://..." size="18">
  <button type="submit">Add Catalog Rule</button>
</form>
<table><thead><tr><th>Slug &amp; Category</th><th>Keywords</th><th>Specs &amp; Official Source</th><th>Status</th><th>Controls</th></tr></thead>
<tbody>{"".join(dc_rows) or '<tr><td colspan="5">No dynamic catalog rules added yet (249+ built-in templates active).</td></tr>'}</tbody></table>

<h2>Multi-Channel Acquisition Matrix &amp; Telemetry (P0 Email / P0 Android / P1 Visual / P1 FreshRSS / P2 PageWatch)</h2>
<div style="margin-bottom:10px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px">
  <strong>Unified Webhook:</strong> <code>POST /api/ingest</code> &middot; <strong>INGEST_SECRET:</strong> <span class="badge {'ok' if ingest_secret_set else 'warn'}">{'Configured' if ingest_secret_set else 'Awaiting User Action (.env)'}</span>
  &middot; <strong>Ingest Endpoint:</strong> <code>{esc(os.environ.get('DEALHUNTER_PUBLIC_URL', 'http://127.0.0.1:8087').rstrip('/'))}/api/ingest</code>
  &middot; <strong>Free AI Status:</strong> <span class="badge {'warn' if ai_degraded else 'ok'}">{esc(ai_degraded or 'Healthy (Free Tier)')}</span>
  &middot; <strong>Chrome/Edge Bookmarklet (1-Click Send Page):</strong> <a href="javascript:(function(){{var t=prompt('DealHunter INGEST_SECRET:');if(!t)return;fetch('{esc(os.environ.get('DEALHUNTER_PUBLIC_URL', 'http://127.0.0.1:8087').rstrip('/'))}/api/ingest',{{method:'POST',headers:{{'Content-Type':'application/json','X-Ingest-Token':t}},body:JSON.stringify({{channel:'browser_ext',discovery_method:'semi_bookmarklet',source_app:'Bookmarklet',title:document.title,url:location.href,text:window.getSelection().toString()}})}}).then(r=>r.json()).then(d=>alert('DealHunter: '+JSON.stringify(d))).catch(e=>alert('Err: '+e));}})()">Drag to Bookmarks Bar: Clip to DealHunter</a>
</div>
<table><thead><tr><th>Channel</th><th>Last Active / Client</th><th>Received / Valid</th><th>Errors &amp; Last Error</th></tr></thead>
<tbody>{"".join(f"<tr><td><code>{esc(c['channel'])}</code> ({esc(c['label'])})</td><td>{esc(c['last_active_str'])}<br><small>{esc(c['last_client_info'])}</small></td><td>{esc(c['total_received'])} / {esc(c['valid_items'])}</td><td>{esc(c['errors'])} {esc(c['last_error'])}</td></tr>" for c in channel_telemetry) or '<tr><td colspan="4">No webhook/email/android/visual telemetry events yet.</td></tr>'}</tbody></table>

<h2>Market Reference Price Coverage &amp; Confidence Breakdown by Category</h2>
<table><thead><tr><th>Category</th><th>Discovered</th><th>Unique Valid</th><th>Valued / Unvalued (Coverage %)</th><th>Tier1 / Tier2 / Tier3</th><th>30d / 90d Hist %</th><th>Confidence (H/M/L/U)</th><th>Target Hits</th></tr></thead>
<tbody>{"".join(f"<tr><td><code>{esc(r['category'])}</code></td><td>{esc(r['discovered'])}</td><td>{esc(r['unique_valid'])}</td><td>{esc(r['valued'])} / {esc(r['unvalued'])} (<b>{esc(r['market_ref_coverage_pct'])}%</b>)</td><td>{esc(r['tier1_completed'])} / {esc(r['tier2_history'])} / {esc(r['tier3_peer'])}</td><td>{esc(r['hist_30d_avail_pct'])}% / {esc(r['hist_90d_avail_pct'])}%</td><td>{esc(r['confidence']['high'])}/{esc(r['confidence']['medium'])}/{esc(r['confidence']['low'])}/{esc(r['confidence']['unvalued'])}</td><td>{esc(r['target_hits'])}</td></tr>" for r in cat_cov) or '<tr><td colspan="8">Run scan to populate per-category coverage.</td></tr>'}</tbody></table>

<h2>Visual Collector (Screenshot / Photo Extraction via Verified Free Multimodal AI)</h2>
<div style="margin-bottom:14px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px">
  <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
    Source <input id="vis-src" type="text" value="FacebookMarketplace" size="16">
    Page URL(opt) <input id="vis-url" type="url" placeholder="https://..." size="24">
    Cat <select id="vis-cat"><option value="">auto</option><option value="budget_homelab">budget_homelab</option><option value="local_ai_gpu">local_ai_gpu</option><option value="unified_ai_pc">unified_ai_pc</option><option value="smartphone">smartphone</option></select>
    Image <input id="vis-file" type="file" accept="image/png,image/jpeg,image/webp">
    <button type="button" onclick="uploadVisual()">Analyze Screenshot &amp; Ingest</button>
  </div>
  <pre id="vis-out" style="margin:8px 0 0;font-size:12px;white-space:pre-wrap;color:#1f2937"></pre>
</div>
<script>
async function uploadVisual(){{
  const f=document.getElementById('vis-file').files[0];
  const out=document.getElementById('vis-out');
  if(!f){{out.textContent='Please select an image first.';return;}}
  out.textContent='Analyzing via New API multimodal...';
  const r=new FileReader();
  r.onload=async()=>{{
    const resp=await fetch('/api/visual/analyze',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{ui_console:true,image_b64:r.result,source_label:document.getElementById('vis-src').value,source_url:document.getElementById('vis-url').value,category:document.getElementById('vis-cat').value}})}});
    const j=await resp.json();
    out.textContent=JSON.stringify(j,null,2);
  }};
  r.readAsDataURL(f);
}}
</script>

<h2>Light HTTP Page Change Watches (ETag / Last-Modified / JSON-LD &mdash; Zero Chromium on Micro)</h2>
<form method="post" action="/api/pagewatch/add" style="margin-bottom:10px;background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
  Name <input type="text" name="name" placeholder="Apple-MacStudio-Refurb" required size="18">
  URL <input type="url" name="url" placeholder="https://..." required size="28">
  Mode <select name="mode"><option value="auto">auto(JSON-LD/Regex)</option><option value="jsonld">jsonld</option><option value="json">json</option><option value="regex">regex</option></select>
  Selector <input type="text" name="selector" placeholder="optional regex or json.path" size="18">
  <button type="submit">Add Page Watch</button>
</form>
<table><thead><tr><th>Name &amp; URL</th><th>Mode</th><th>Last Price / Stock</th><th>Last Note</th><th>Controls</th></tr></thead>
<tbody>{"".join(f'<tr><td><strong>{esc(p["name"])}</strong><br><small>{esc(p["url"])}</small></td><td>{esc(p["mode"])}</td><td>${esc(p["last_price"] or "-")} ({esc(p["stock_state"])})</td><td><small>{esc(p["last_note"])}</small></td><td><form method="post" action="/api/pagewatch/toggle" style="display:inline"><input type="hidden" name="id" value="{esc(p["id"])}"><button type="submit">{"Pause" if p["enabled"] else "Resume"}</button></form> <form method="post" action="/api/pagewatch/delete" style="display:inline"><input type="hidden" name="id" value="{esc(p["id"])}"><button type="submit">Del</button></form></td></tr>' for p in page_watches) or '<tr><td colspan="5">No HTTP Page Change watches configured yet.</td></tr>'}</tbody></table>

<h2>Recent Multi-Channel Ingest Queue &amp; Latency</h2>
<table><thead><tr><th>Channel / Method</th><th>Title &amp; App</th><th>Price / Evidence</th><th>Latency</th><th>Status</th></tr></thead>
<tbody>{"".join(f'<tr><td><code>{esc(ev["channel"])}</code><br><small>{esc(ev["discovery_method"])}</small></td><td><a rel="noreferrer noopener" target="_blank" href="{esc(ev["url"])}">{esc(ev["title"])}</a><br><small>{esc(ev["source_app"])} {esc(ev["pickup_city"])}</small></td><td>${esc(ev["price"] or "-")} ({esc(ev["price_type"])})<br><small>{esc(ev["evidence_type"])}</small></td><td>{esc(ev["latency_sec"])}s</td><td>{esc(ev["status"])}</td></tr>' for ev in ingest_events[:15]) or '<tr><td colspan="5">No ingested webhook/email/android/visual items yet.</td></tr>'}</tbody></table>

<h2>Accumulated SQLite Price History &amp; 90-Day Historical Price Curve</h2>
<div id="curve-box" style="margin-bottom:12px">{curve_html}</div>
<table><thead><tr><th>Model ID / URL</th><th>Condition</th><th>Samples</th><th>Hist Min</th><th>Hist Median</th><th>Last Observed / Curve</th></tr></thead>
<tbody>{"".join(hist_rows) or '<tr><td colspan="6">Accumulating observations...</td></tr>'}</tbody></table>
</body></html>'''
