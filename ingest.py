"""P0 Unified Webhook & Multi-Channel Ingestion Layer.

Normalizes incoming items from Email Collector, Android NotificationListenerService,
Visual Collector, Page Change Monitor, Browser Extension / Share Intent, and external tools
into standard ElectronicDealHunter Deal records with HMAC/Bearer auth, replay protection,
privacy filtering (OTP/banking/chat blocking), multi-layer deduplication, and provenance tracking.
"""
import base64
import hashlib
import hmac
import json
import re
import threading
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import reporting


ALLOWED_CHANNELS = {
    'email',
    'android_notification',
    'visual',
    'page_change',
    'browser_ext',
    'android_share',
    'freshrss',
    'webhook',
    'manual',
}

ALLOWED_EVIDENCE_TYPES = {
    'real_listing',
    'price_ref',
    'promo_lead',
    'auction_current_bid',
    'completed_sale',
    'search_lead',
}

# Privacy / Security guard: NEVER ingest OTP codes, private chats, or banking alerts.
SENSITIVE_PRIVACY_RE = re.compile(
    r'\b(?:'
    r'one[- ]time\s*(?:password|passcode|code)|verification\s*code|security\s*code|2fa\s*code|otp\b|passcode\s*is|'
    r'bank\s*account|checking\s*account|routing\s*number|card\s*ending\s*in|statement\s*ready|wire\s*transfer|'
    r'zelle|venmo\s+paid\s+you|direct\s*deposit|pin\s*reset|reset\s*your\s*password|'
    r'whatsapp|signal\s*message|imessage|messenger\s*chat|direct\s*message'
    r')\b',
    re.I,
)

# Android package names strictly allowed for electronics/deal alert forwarding (Samsung S23 / unrooted).
DEFAULT_ANDROID_APP_ALLOWLIST = {
    'com.facebook.katana': 'Facebook Marketplace',
    'com.facebook.lite': 'Facebook Lite',
    'com.ebay.mobile': 'eBay',
    'com.offerup': 'OfferUp',
    'org.craigslist.CraigslistMobile': 'Craigslist',
    'com.craigslist.mobile': 'Craigslist',
    'com.buynothing.android': 'Buy Nothing',
    'com.buynothing.app': 'Buy Nothing',
    'com.bestbuy.android': 'Best Buy',
    'com.woot': 'Woot',
    'com.woot.app': 'Woot',
    'com.slickdeals.android': 'Slickdeals',
    'net.dealnews': 'DealNews',
    'com.amazon.mShop.android.shopping': 'Amazon',
    'com.mercariapp.mercari': 'Mercari',
}

PRICE_RE = re.compile(r'(?:US\s*)?\$\s*([0-9]{1,5}(?:,[0-9]{3})*(?:\.[0-9]{1,2})?)')
SHIP_RE = re.compile(r'\+\s*\$([0-9]{1,4}(?:\.[0-9]{2})?)\s*(?:ship(?:ping)?|freight)|(?:shipping|postage)\s*[:$]?\s*\$?([0-9]{1,4}(?:\.[0-9]{2})?)', re.I)
FREE_SHIP_RE = re.compile(r'\bfree\s+shipping\b|\bfree\s+local\s+pickup\b', re.I)
URL_RE = re.compile(r'https?://[^\s<>"\'\)\]]+', re.I)


class NonceReplayCache:
    """Thread-safe bounded TTL cache preventing replay of (device_id, nonce) within skew window."""
    def __init__(self, ttl_sec=600, max_entries=5000):
        self.ttl = int(ttl_sec)
        self.max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._seen = {}

    def check_and_add(self, device_id, nonce, now_ts=None):
        now = int(now_ts if now_ts is not None else time.time())
        key = f'{device_id}:{nonce}'
        with self._lock:
            if len(self._seen) >= self.max_entries:
                cut = now - self.ttl
                self._seen = {k: v for k, v in self._seen.items() if v >= cut}
                if len(self._seen) >= self.max_entries:
                    # Evict oldest 20%
                    oldest = sorted(self._seen.items(), key=lambda x: x[1])[: self.max_entries // 5]
                    for k, _ in oldest:
                        self._seen.pop(k, None)
            exp = self._seen.get(key)
            if exp is not None and (now - exp) <= self.ttl:
                return False
            self._seen[key] = now
            return True


class IngestRateLimiter:
    """Thread-safe sliding-window rate limiter per device_id / client key."""
    def __init__(self, max_requests=30, window_sec=60):
        self.max_requests = int(max_requests)
        self.window_sec = int(window_sec)
        self._lock = threading.Lock()
        self._hits = {}

    def allow(self, key, now_ts=None):
        now = float(now_ts if now_ts is not None else time.time())
        cut = now - self.window_sec
        with self._lock:
            arr = [t for t in self._hits.get(key, []) if t >= cut]
            if len(arr) >= self.max_requests:
                self._hits[key] = arr
                return False
            arr.append(now)
            self._hits[key] = arr
            return True


def verify_ingest_auth(
    headers,
    raw_body,
    secret,
    timestamp_header='',
    signature_header='',
    max_skew_sec=600,
    is_public_funnel=False,
    device_lookup=None,
    nonce_cache=None,
):
    """Verify ingestion authentication.
    - Public Funnel (`is_public_funnel=True`): STRICT mode — requires active per-device key via
      `X-Device-Id`, `X-Ingest-Timestamp` (±300s), single-use `X-Ingest-Nonce` (>=12 chars), and
      `X-Ingest-Signature: sha256=HMAC(device_secret, "{ts}.{nonce}." + raw_body)`. Never accepts
      admin/shared `INGEST_SECRET` or plain Bearer tokens on the public Funnel!
    - Private Tailscale (`is_public_funnel=False`): accepts per-device HMAC OR legacy Bearer/HMAC `INGEST_SECRET`.
    """
    device_id = (headers.get('X-Device-Id') or headers.get('x-device-id') or '').strip()
    nonce = (headers.get('X-Ingest-Nonce') or headers.get('x-ingest-nonce') or '').strip()
    eff_skew = min(int(max_skew_sec), 300) if is_public_funnel else int(max_skew_sec)

    # 1. Strict Public Funnel verification (per-device key + HMAC + Timestamp + Nonce)
    if is_public_funnel:
        if not device_id or len(device_id) > 64:
            return False, 'missing_device_id'
        if not device_lookup:
            return False, 'device_registry_unavailable'
        dev_secret = device_lookup(device_id)
        if not dev_secret:
            return False, 'unknown_or_revoked_device'
        if not timestamp_header:
            return False, 'missing_timestamp'
        try:
            ts_val = int(float(str(timestamp_header).strip()))
        except ValueError:
            return False, 'invalid_timestamp'
        if abs(int(time.time()) - ts_val) > eff_skew:
            return False, 'timestamp_outside_replay_window'
        if not nonce or len(nonce) < 12 or len(nonce) > 128:
            return False, 'invalid_or_missing_nonce'
        if not signature_header:
            return False, 'missing_hmac_signature'
        sig = signature_header.strip()
        if sig.startswith('sha256='):
            sig = sig[7:]
        msg = f'{ts_val}.{nonce}.'.encode('utf-8') + raw_body
        expected = hmac.new(dev_secret.encode('utf-8'), msg, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig.lower(), expected.lower()):
            return False, 'invalid_hmac_signature'
        if nonce_cache is not None and not nonce_cache.check_and_add(device_id, nonce):
            return False, 'replay_nonce_detected'
        return True, f'device_hmac:{device_id}'

    # 2. Private Tailscale path: check per-device HMAC first if X-Device-Id is provided
    if device_id and device_lookup:
        dev_secret = device_lookup(device_id)
        if dev_secret and timestamp_header and nonce and signature_header:
            try:
                ts_val = int(float(str(timestamp_header).strip()))
            except ValueError:
                return False, 'invalid_timestamp'
            if abs(int(time.time()) - ts_val) > eff_skew:
                return False, 'timestamp_outside_replay_window'
            sig = signature_header.strip()
            if sig.startswith('sha256='):
                sig = sig[7:]
            msg = f'{ts_val}.{nonce}.'.encode('utf-8') + raw_body
            expected = hmac.new(dev_secret.encode('utf-8'), msg, hashlib.sha256).hexdigest()
            if hmac.compare_digest(sig.lower(), expected.lower()):
                if nonce_cache is not None and not nonce_cache.check_and_add(device_id, nonce):
                    return False, 'replay_nonce_detected'
                return True, f'device_hmac:{device_id}'

    if not secret:
        return False, 'INGEST_SECRET not configured'

    # Check timestamp replay protection if provided by sender
    ts_val = None
    if timestamp_header:
        try:
            ts_val = int(float(str(timestamp_header).strip()))
        except ValueError:
            return False, 'invalid timestamp header'
        if abs(int(time.time()) - ts_val) > eff_skew:
            return False, 'timestamp outside replay window'

    auth = (headers.get('Authorization') or headers.get('authorization') or '').strip()
    token = (headers.get('X-Ingest-Token') or headers.get('x-ingest-token') or '').strip()
    if auth.lower().startswith('bearer '):
        cand = auth[7:].strip()
        if hmac.compare_digest(cand, secret):
            return True, 'bearer'
    if token and hmac.compare_digest(token, secret):
        return True, 'token'

    if signature_header:
        sig = signature_header.strip()
        if sig.startswith('sha256='):
            sig = sig[7:]
        msg = (f'{ts_val}.'.encode('utf-8') + raw_body) if ts_val is not None else raw_body
        expected = hmac.new(secret.encode('utf-8'), msg, hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig.lower(), expected.lower()):
            return True, 'hmac'
        expected_plain = hmac.new(secret.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig.lower(), expected_plain.lower()):
            return True, 'hmac_body'

    return False, 'unauthorized'


def unwrap_tracking_url(url):
    """Unwrap common email/alert redirect URLs safely while preserving destination URL."""
    u = str(url or '').strip()
    if not u:
        return ''
    try:
        sp = urlsplit(u)
        qs = dict(parse_qsl(sp.query, keep_blank_values=True))
        for key in ('url', 'u', 'q', 'dest', 'target', 'mpre', 'redirect', 'rd'):
            cand = qs.get(key, '')
            if cand.startswith(('http://', 'https://')):
                return cand
        return u
    except Exception:
        return u


def _to_dec(val):
    if val is None or val == '':
        return None
    try:
        d = Decimal(str(val).replace('$', '').replace(',', '').strip())
        if d.is_finite() and 0 <= d < 1000000:
            return d.quantize(Decimal('.01'))
    except (InvalidOperation, ValueError, TypeError):
        pass
    return None


def extract_price_and_shipping(text):
    """Conservatively extract price and shipping from short listing text or notification body."""
    s = str(text or '')
    price = None
    m = PRICE_RE.search(s)
    if m:
        price = _to_dec(m.group(1))
    ship = None
    if FREE_SHIP_RE.search(s):
        ship = Decimal('0.00')
    else:
        sm = SHIP_RE.search(s)
        if sm:
            ship = _to_dec(sm.group(1) or sm.group(2))
    return price, ship


def is_sensitive_or_private(text, app_package='', channel=''):
    """Block sensitive OTP, banking, 2FA, or private DM notifications from ingestion."""
    combined = f'{app_package} {text}'
    if SENSITIVE_PRIVACY_RE.search(combined):
        return True, 'blocked_sensitive_otp_banking_or_chat'
    if channel == 'android_notification' and app_package:
        pkg = app_package.strip()
        if pkg in {'com.whatsapp', 'org.thoughtcrime.securesms', 'com.google.android.apps.messaging',
                   'com.facebook.orca', 'org.telegram.messenger', 'com.android.mms', 'com.samsung.android.messaging'}:
            return True, f'blocked_private_messaging_app:{pkg}'
        if re.search(r'\b(?:sent you (?:a |an )?(?:new )?message|replied to your message|new message from|unread messages|chat request)\b', text, re.I):
            return True, 'blocked_private_shopping_chat'
    return False, ''


def extract_first_url(text):
    m = URL_RE.search(str(text or ''))
    return unwrap_tracking_url(m.group(0).rstrip('.,;)')) if m else ''


def build_fingerprint(channel, title, url='', item_id='', message_id='', price=''):
    canon = reporting.canonical(url) if url else ''
    payload = [
        str(channel or '').lower(),
        str(message_id or '').strip(),
        str(item_id or '').strip(),
        canon,
        ' '.join(str(title or '').lower().split()),
        str(price or ''),
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode('utf-8')).hexdigest()


def normalize_ingest_payload(raw, default_channel='webhook', received_at=None):
    """Normalize an incoming webhook/email/android/visual/extension payload into a list of clean item dicts.

    Enforces payload limits (max 20 items, string clamping), privacy guard, and provenance fields.
    Returns (accepted_items, rejected_reasons).
    """
    recv_ts = int(received_at if received_at is not None else time.time())
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict) and isinstance(raw.get('items'), list):
        items = raw['items']
    elif isinstance(raw, dict):
        items = [raw]
    else:
        raise ValueError('Payload must be JSON object or list')

    if len(items) > 20:
        raise ValueError('Batch limit exceeded (max 20 items per ingest request)')

    accepted, rejected = [], []
    for item in items:
        if not isinstance(item, dict):
            rejected.append({'reason': 'non_dict_item'})
            continue
        channel = str(item.get('channel') or default_channel).strip().lower()
        if channel not in ALLOWED_CHANNELS:
            channel = 'webhook'

        app_pkg = str(item.get('package_name') or item.get('app_package') or '').strip()[:120]
        app_name = str(item.get('source_app') or item.get('app_name') or item.get('source_label') or DEFAULT_ANDROID_APP_ALLOWLIST.get(app_pkg, '')).strip()[:80]
        raw_title = str(item.get('title') or '').strip()
        raw_text = str(item.get('text') or item.get('body') or item.get('description') or item.get('notes') or '').strip()[:4000]

        # Android notification payloads often send {title, text, package_name}; handle gracefully
        title = ' '.join(raw_title.split())[:300]
        if not title and raw_text:
            title = raw_text.splitlines()[0][:200]
        if not title and not item.get('image_b64'):
            rejected.append({'reason': 'missing_title_and_image'})
            continue

        sens, sens_reason = is_sensitive_or_private(f'{title}\n{raw_text}', app_package=app_pkg, channel=channel)
        if sens:
            rejected.append({'reason': sens_reason})
            continue

        # Keyword gate for Android allowlisted apps if keyword_filter is passed
        kw_filter = item.get('keywords')
        if kw_filter and isinstance(kw_filter, list):
            low = f'{title} {raw_text}'.lower()
            if not any(str(k).lower() in low for k in kw_filter if k):
                rejected.append({'reason': 'keyword_filter_miss', 'title': title[:80]})
                continue

        url = unwrap_tracking_url(item.get('url') or extract_first_url(f'{raw_title} {raw_text}'))
        if url and not url.lower().startswith(('http://', 'https://')):
            url = ''
        if not url and app_name:
            # Synthesize deterministic non-network placeholder link ONLY as synthetic fallback? No! Keep url or fallback reference
            slug = hashlib.sha1(f'{channel}:{app_pkg}:{title}'.encode()).hexdigest()[:12]
            url = f'https://local-ingest.invalid/{channel}/{slug}'

        price = _to_dec(item.get('price'))
        shipping = _to_dec(item.get('shipping'))
        if price is None:
            ep, es = extract_price_and_shipping(f'{title} {raw_text}')
            price = ep
            if shipping is None:
                shipping = es

        price_type = str(item.get('price_type') or '').strip().lower()
        if not price_type:
            if re.search(r'\b(?:free|curb\s*alert|buy\s*nothing|giveaway)\b', f'{title} {raw_text}', re.I) and (price is None or price == 0):
                price_type = 'free'
                price = Decimal('0.00')
            elif re.search(r'\b(?:current\s*bid|starting\s*bid|auction|bids?)\b', f'{title} {raw_text}', re.I):
                price_type = 'auction_current_bid'
            else:
                price_type = 'fixed_price'
        if price is not None and price == 0:
            price_type = 'free'

        ev_type = str(item.get('evidence_type') or ('auction_current_bid' if price_type == 'auction_current_bid' else 'promo_lead')).strip().lower()
        if ev_type not in ALLOWED_EVIDENCE_TYPES:
            ev_type = 'promo_lead'

        try:
            event_ts = int(item.get('posted_at') or item.get('event_ts') or recv_ts)
        except (ValueError, TypeError):
            event_ts = recv_ts
        if event_ts > 10_000_000_000:  # millis -> seconds
            event_ts //= 1000

        cond = str(item.get('condition') or 'unknown').strip().lower()
        if cond not in {'new', 'open_box', 'used_excellent', 'used_good', 'used_fair', 'refurbished', 'unknown'}:
            cond = 'unknown'

        msg_id = str(item.get('message_id') or '').strip()[:200]
        item_id = str(item.get('item_id') or '').strip()[:120]
        fp = build_fingerprint(channel, title, url=url, item_id=item_id, message_id=msg_id, price=str(price or ''))

        image_b64 = ''
        if isinstance(item.get('image_b64'), str) and len(item['image_b64']) <= 5_500_000:
            image_b64 = item['image_b64']

        accepted.append({
            'channel': channel,
            'synthetic': any(str(item.get(flag, '')).lower() in ('1', 'true', 'yes') for flag in ('synthetic', 'dry_run')),
            'discovery_method': str(item.get('discovery_method') or f'ingest_{channel}')[:60],
            'source_app': app_name or channel,
            'app_package': app_pkg,
            'sender': str(item.get('sender') or '')[:160],
            'title': title,
            'url': url,
            'price': str(price) if price is not None else '',
            'shipping': str(shipping) if shipping is not None else None,
            'currency': str(item.get('currency') or 'USD')[:8],
            'condition': cond,
            'price_type': price_type,
            'evidence_type': ev_type,
            'category_hint': str(item.get('category') or '')[:40],
            'pickup_city': str(item.get('pickup_city') or item.get('location') or '')[:100],
            'item_id': item_id,
            'message_id': msg_id,
            'fingerprint': fp,
            'notes': raw_text[:2000],
            'image_b64': image_b64,
            'event_ts': event_ts,
            'received_ts': recv_ts,
            'ingested_at': int(time.time()),
            'latency_sec': max(0, recv_ts - event_ts) if event_ts else 0,
        })
    return accepted, rejected
