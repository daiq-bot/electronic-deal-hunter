"""P0 Email Collector: Read-only incremental IMAP collector for authorized deal-alert emails.

Supports dedicated forwarding mailboxes or specific IMAP folders/labels with strict sender
allowlists and keyword filters for:
  - eBay Saved Searches
  - Craigslist Search Alerts
  - GovDeals Saved Search / Public Surplus / OSU Surplus
  - Woot Daily Digest / Free Geek / Best Buy / Google Shopping alerts
  - Official retailer clearance / price-drop / back-in-stock emails

NEVER reads unrelated private emails, NEVER executes attachments, and NEVER treats email body
text as trusted instructions.
"""
import base64
import email
import email.header
import email.utils
import html as html_mod
import imaplib
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import ingest

# Known deal-alert sender domains (user-extensible via config/Web UI sender_allowlist)
DEFAULT_SENDER_ALLOWLIST = [
    'ebay.com',
    'craigslist.org',
    'govdeals.com',
    'publicsurplus.com',
    'oregonstate.edu',
    'freegeek.org',
    'woot.com',
    'bestbuy.com',
    'google.com',
    'slickdeals.net',
    'dealnews.com',
    'bhphotovideo.com',
    'adorama.com',
    'microcenter.com',
    'newegg.com',
    'amazon.com',
    'camelcamelcamel.com',
    'dell.com',
    'dellrefurbished.com',
    'lenovo.com',
    'hp.com',
    'apple.com',
    'swappa.com',
    'mpb.com',
    'keh.com',
    'usedphotopro.com',
    'backmarket.com',
    'reebelo.com',
    'jawa.gg',
    'facebookmail.com',
    'offerup.com',
    'mercari.com',
]

# Subject/snippet hints that identify email provider even when user forwards emails to a dedicated inbox
PROVIDER_HINTS = [
    ('eBay Saved Search', re.compile(r'ebay|saved\s*search|new\s+match(?:es)?\s+for', re.I)),
    ('Craigslist Alert', re.compile(r'craigslist|search\s+alert', re.I)),
    ('GovDeals', re.compile(r'govdeals', re.I)),
    ('Public Surplus', re.compile(r'public\s*surplus', re.I)),
    ('OSU Surplus', re.compile(r'oregon\s*state|osu\s*surplus', re.I)),
    ('Free Geek', re.compile(r'free\s*geek', re.I)),
    ('Swappa Alert', re.compile(r'\bswappa\b', re.I)),
    ('MPB Alert', re.compile(r'\bmpb\b', re.I)),
    ('KEH Alert', re.compile(r'\bkeh\b', re.I)),
    ('Back Market', re.compile(r'back\s*market', re.I)),
    ('Reebelo', re.compile(r'\breebelo\b', re.I)),
    ('Jawa', re.compile(r'\bjawa\.gg\b|\bjawa\b', re.I)),
    ('Woot Digest', re.compile(r'\bwoot\b', re.I)),
    ('Best Buy', re.compile(r'best\s*buy', re.I)),
    ('B&H Photo', re.compile(r'b&h|bhphotovideo', re.I)),
    ('Adorama', re.compile(r'\badorama\b', re.I)),
    ('Newegg', re.compile(r'\bnewegg\b', re.I)),
    ('Amazon / Camel', re.compile(r'\bamazon\b|camelcamelcamel', re.I)),
    ('Dell Refurbished', re.compile(r'dell\s*refurbished', re.I)),
    ('Lenovo Outlet', re.compile(r'lenovo\s*outlet|\blenovo\b', re.I)),
    ('Facebook Marketplace', re.compile(r'facebook\s*marketplace', re.I)),
    ('Google Shopping', re.compile(r'google\s*(?:shopping|alerts?|price\s*drop)', re.I)),
]

LINK_TEXT_RE = re.compile(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)
TAG_RE = re.compile(r'<[^>]+>')
SPACE_RE = re.compile(r'\s+')
AUCTION_END_RE = re.compile(r'(?:ends?|closing|closes|time\s*left)\s*[:\-]?\s*([A-Za-z]{3,9}\s+\d{1,2}(?:,\s*\d{4})?(?:\s+\d{1,2}:\d{2}\s*(?:AM|PM)?)?|\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}\s*(?:AM|PM)?|\d+d\s+\d+h)', re.I)
LOC_RE = re.compile(r'\b(Corvallis|Albany|Salem|Eugene|Springfield|Portland|Beaverton|Hillsboro|Tigard|Lake\s+Oswego|McMinnville|Lebanon|Bend)(?:,?\s*OR)?\b(?:\s*\(?(\d{5})\)?)?', re.I)
COND_RE = re.compile(r'\b(new\s+in\s+box|brand\s+new|open[- ]box|refurbished|pre[- ]owned|used\s*[- ]?(?:excellent|good|fair)|used|for\s+parts)\b', re.I)


def _decode_hdr(raw_val):
    if not raw_val:
        return ''
    parts = []
    for chunk, enc in email.header.decode_header(str(raw_val)):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or 'utf-8', 'replace'))
        else:
            parts.append(str(chunk))
    return SPACE_RE.sub(' ', ''.join(parts)).strip()


def _strip_html(raw_html):
    text = re.sub(r'<(?:script|style)[^>]*>.*?</(?:script|style)>', ' ', raw_html or '', flags=re.I | re.S)
    text = re.sub(r'</(?:tr|p|div|li|h[1-6]|br)>', '\n', text, flags=re.I)
    text = TAG_RE.sub(' ', text)
    return html_mod.unescape(text)


def _sender_domain(from_header):
    _, addr = email.utils.parseaddr(from_header or '')
    if '@' in addr:
        return addr.split('@', 1)[1].lower().strip()
    return ''


def _sender_allowed(from_header, fwd_self_addr, allowlist):
    """Allow messages from allowlisted merchant domains OR self-forwarded deal emails."""
    dom = _sender_domain(from_header)
    _, addr = email.utils.parseaddr(from_header or '')
    addr_low = addr.lower().strip()
    if fwd_self_addr and addr_low == fwd_self_addr.lower().strip():
        return True
    allowed = [str(d).lower().lstrip('@').strip() for d in (allowlist or DEFAULT_SENDER_ALLOWLIST) if d]
    return any(dom == a or dom.endswith('.' + a) for a in allowed if dom)


def _header_rejection(sender, subject, self_addr, allowlist):
    if not _sender_allowed(sender, self_addr, allowlist):
        return 'sender_not_allowlisted'
    sensitive, reason = ingest.is_sensitive_or_private(f'{subject}\n{sender}', channel='email')
    return reason if sensitive else ''


def _detect_provider(sender, subject, body_text):
    joined = f'{sender} {subject} {body_text[:400]}'
    domain = _sender_domain(sender)
    for site, provider in (
        ('ebay.com', 'eBay Saved Search'), ('craigslist.org', 'Craigslist Alert'),
        ('govdeals.com', 'GovDeals'), ('facebookmail.com', 'Facebook Marketplace'),
        ('offerup.com', 'OfferUp'), ('swappa.com', 'Swappa Alert'), ('mpb.com', 'MPB Alert'),
        ('keh.com', 'KEH Alert'), ('backmarket.com', 'Back Market'), ('bestbuy.com', 'Best Buy'),
    ):
        if domain == site or domain.endswith('.' + site):
            return provider
    for label, pat in PROVIDER_HINTS:
        if pat.search(joined):
            return label
    return domain or 'EmailAlert'


def _normalize_cond(raw_c):
    c = (raw_c or '').lower()
    if 'parts' in c:
        return 'broken'
    if 'open' in c:
        return 'open_box'
    if 'refurb' in c:
        return 'refurbished'
    if 'new' in c:
        return 'new'
    if 'excellent' in c:
        return 'used_excellent'
    if 'fair' in c:
        return 'used_fair'
    if 'used' in c or 'pre' in c:
        return 'used_good'
    return 'unknown'


def _is_deal_url(url):
    u = ingest.unwrap_tracking_url(url)
    if not u.lower().startswith(('http://', 'https://')):
        return ''
    low = u.lower()
    if any(skip in low for skip in ('unsubscribe', 'preferences', 'privacy', 'facebook.com/tr', 'twitter.com', 'instagram.com', 'mailto:', 'doubleclick', '.png', '.jpg', '.gif', 'manage-alerts')):
        return ''
    if re.search(r'/(?:tracking[-_]?)?pixel(?:[.]\w+)?(?:/|$)', urlsplit(low).path):
        return ''
    return u


def _unpriced_listing_alert(url, subject):
    if not re.search(r'\b(?:back\s+in\s+stock|restocked|now\s+(?:available|ready\s+to\s+buy)|new\s+(?:matches?|listings?)|search\s+alerts?)\b', subject, re.I):
        return False
    u = urlsplit(url)
    host = (u.hostname or '').lower()
    paths = {
        'mpb.com': ('/en-us/product/',), 'keh.com': ('/shop/',), 'backmarket.com': ('/en-us/p/',),
        'swappa.com': ('/listing/view/',), 'ebay.com': ('/itm/',), 'craigslist.org': ('/d/', '/view/d/'),
        'facebook.com': ('/marketplace/item/',), 'offerup.com': ('/item/detail/',),
        'govdeals.com': ('/asset/',), 'bestbuy.com': ('/product/',),
    }
    return any((host == domain or host.endswith('.' + domain)) and u.path.startswith(prefixes)
               for domain, prefixes in paths.items())


def _extract_items_from_html(html_body, base_meta, subject=''):
    """Extract multi-item rows from HTML deal emails (anchors paired with nearby price/location/shipping context)."""
    items = []
    seen_urls = set()
    for m in LINK_TEXT_RE.finditer(html_body):
        raw_href, raw_anchor = m.group(1), m.group(2)
        url = _is_deal_url(raw_href)
        if not url:
            continue
        title = SPACE_RE.sub(' ', _strip_html(raw_anchor)).strip()
        if len(title) < 8 or any(nav in title.lower() for nav in ('unsubscribe', 'view all', 'see all', 'manage', 'help', 'privacy', 'terms', 'logo', 'view in browser')):
            continue
        # Inspect small context window following the link (common in eBay/Woot/Craigslist/PublicSurplus tables)
        ctx_html = html_body[max(0, m.start() - 120): min(len(html_body), m.end() + 450)]
        ctx_text = SPACE_RE.sub(' ', _strip_html(ctx_html)).strip()
        price, ship = ingest.extract_price_and_shipping(f'{title} {ctx_text}')
        if price is None and not _free_listing_text(title, ctx_text):
            if not _unpriced_listing_alert(url, subject):
                continue
            if re.fullmatch(r'(?:view|see|shop|buy)\s+(?:this\s+)?(?:product|listing|item|now)', title, re.I):
                title = subject
        u_canon = urlsplit(url)
        dedup_u = f'{u_canon.netloc.lower()}{u_canon.path}'
        if dedup_u in seen_urls:
            continue
        seen_urls.add(dedup_u)

        cm = COND_RE.search(ctx_text)
        lm = LOC_RE.search(ctx_text)
        loc = f'{lm.group(1)}, OR' + (f' {lm.group(2)}' if lm and lm.group(2) else '') if lm else ''
        am = AUCTION_END_RE.search(ctx_text)
        is_auc = bool(am or re.search(r'\b(?:current\s*bid|starting\s*bid|\d+\s+bids?)\b', ctx_text, re.I))
        pt = 'free' if price == 0 or (price is None and _free_listing_text(title, ctx_text)) else ('auction_current_bid' if is_auc else 'fixed_price')

        items.append({
            **base_meta,
            'title': title[:260],
            'url': url,
            'price': str(price) if price is not None else ('0.00' if pt == 'free' else ''),
            'shipping': str(ship) if ship is not None else None,
            'condition': _normalize_cond(cm.group(1) if cm else ''),
            'price_type': pt,
            'pickup_city': loc,
            'evidence_type': 'auction_current_bid' if pt == 'auction_current_bid' else 'promo_lead',
            'notes': (f'Ends: {am.group(1)} | ' if am else '') + ctx_text[:500],
        })
        if len(items) >= 15:
            break
    return items


def _free_listing_text(title, context):
    return bool(re.search(r'^free\s+(?!shipping\b|delivery\b|returns?\b)', title, re.I)
                or re.search(r'\b(?:listed for free|curb alert|free giveaway|price:\s*free)\b', context, re.I))


def _extract_items_from_text(text_body, subject, base_meta):
    """Fallback plain-text line/block parser for Craigslist/Google Alerts/simple plain emails."""
    items = []
    seen = set()
    lines = [ln.strip() for ln in (text_body or '').splitlines() if ln.strip()]
    for idx, ln in enumerate(lines):
        url = _is_deal_url(ingest.extract_first_url(ln))
        if not url and idx + 1 < len(lines):
            url = _is_deal_url(ingest.extract_first_url(lines[idx + 1]))
        if not url:
            continue
        window = ' '.join(lines[max(0, idx - 1): min(len(lines), idx + 3)])
        price, ship = ingest.extract_price_and_shipping(window)
        clean_title = re.sub(r'https?://\S+', '', ln).strip(' -:|')
        if len(clean_title) < 8:
            clean_title = subject[:200]
        is_free = price == 0 or (price is None and _free_listing_text(clean_title, window))
        if price is None and not is_free and not _unpriced_listing_alert(url, subject):
            continue
        if url in seen:
            continue
        seen.add(url)
        lm = LOC_RE.search(window)
        loc = f'{lm.group(1)}, OR' if lm else ''
        pt = 'free' if is_free else ('auction_current_bid' if re.search(r'\b(?:current\s*bid|bids?)\b', window, re.I) else 'fixed_price')
        items.append({
            **base_meta,
            'title': clean_title[:260],
            'url': url,
            'price': str(price) if price is not None else ('0.00' if pt == 'free' else ''),
            'shipping': str(ship) if ship is not None else None,
            'condition': 'unknown',
            'price_type': pt,
            'pickup_city': loc,
            'evidence_type': 'auction_current_bid' if pt == 'auction_current_bid' else 'promo_lead',
            'notes': window[:500],
        })
        if len(items) >= 15:
            break
    return items


def parse_email_bytes(raw_bytes, allowlist=None, self_addr='', keyword_filter=None, collected_at=None):
    """Safely parse raw RFC822 email bytes into normalized ingest payloads without executing attachments."""
    now_ts = int(collected_at if collected_at is not None else time.time())
    msg = email.message_from_bytes(raw_bytes)
    sender = _decode_hdr(msg.get('From', ''))
    subject = _decode_hdr(msg.get('Subject', ''))
    msg_id = str(msg.get('Message-ID') or '').strip()[:200]

    # Parse Message Date & IMAP Received timestamp cleanly for delay tracking
    sent_ts = now_ts
    raw_date = msg.get('Date')
    if raw_date:
        try:
            dt = email.utils.parsedate_to_datetime(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            sent_ts = int(dt.timestamp())
        except Exception:
            sent_ts = now_ts

    rejection = _header_rejection(sender, subject, self_addr, allowlist)
    if rejection:
        return [], rejection, []

    html_parts, text_parts, images_b64 = [], [], []
    for part in msg.walk():
        ctype = (part.get_content_type() or '').lower()
        disp = str(part.get('Content-Disposition') or '').lower()
        # NEVER execute or unpack executables/scripts/archives
        if any(bad in ctype for bad in ('application/', 'script', 'zip', 'octet-stream')):
            continue
        if ctype.startswith('image/') and len(images_b64) < 2:
            raw_img = part.get_payload(decode=True)
            if raw_img and 2048 <= len(raw_img) <= 3_500_000:
                images_b64.append(base64.b64encode(raw_img).decode('ascii'))
            continue
        if 'attachment' in disp:
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        charset = part.get_content_charset() or 'utf-8'
        try:
            decoded = payload.decode(charset, 'replace')
        except LookupError:
            decoded = payload.decode('utf-8', 'replace')
        if ctype == 'text/html':
            html_parts.append(decoded)
        elif ctype == 'text/plain':
            text_parts.append(decoded)

    joined_text = '\n'.join(text_parts) if text_parts else '\n'.join(_strip_html(h) for h in html_parts)
    if keyword_filter:
        low_all = f'{subject}\n{joined_text}'.lower()
        if not any(str(k).lower() in low_all for k in keyword_filter if k):
            return [], 'keyword_filter_miss', []

    provider = _detect_provider(sender, subject, joined_text)
    base_meta = {
        'channel': 'email',
        'discovery_method': 'auto_imap_email',
        'source_app': f'Email:{provider}',
        'sender': sender[:160],
        'message_id': msg_id,
        'event_ts': sent_ts,
        'received_ts': now_ts,
    }

    parsed = []
    for hbody in html_parts:
        parsed.extend(_extract_items_from_html(hbody, base_meta, subject))
    if not parsed:
        parsed.extend(_extract_items_from_text(joined_text, subject, base_meta))

    # If still no structured price+url text was found, attach image candidate for optional Visual Collector fallback
    if not parsed and images_b64:
        parsed.append({
            **base_meta,
            'title': subject or f'{provider} Screenshot Alert',
            'url': ingest.extract_first_url(joined_text) or '',
            'image_b64': images_b64[0],
            'notes': joined_text[:400],
            'evidence_type': 'promo_lead',
        })

    normalized, _ = ingest.normalize_ingest_payload(parsed, default_channel='email', received_at=now_ts)
    return normalized, 'ok', images_b64


def test_imap_connection(email_cfg, env_fn):
    """Verify read-only IMAP login and folder selection without downloading mail."""
    host = str(email_cfg.get('imap_host') or env_fn('EMAIL_IMAP_HOST') or '').strip()
    port = int(email_cfg.get('imap_port') or env_fn('EMAIL_IMAP_PORT') or 993)
    user = str(email_cfg.get('username') or env_fn('EMAIL_IMAP_USER') or '').strip()
    pw = str(env_fn(email_cfg.get('password_env', 'EMAIL_IMAP_PASS')) or '').strip()
    folder = str(email_cfg.get('folder') or 'INBOX').strip()
    if not (host and user and pw):
        return {'ok': False, 'error': 'IMAP credentials missing (set EMAIL_IMAP_HOST / EMAIL_IMAP_USER / EMAIL_IMAP_PASS)'}
    conn = None
    try:
        conn = imaplib.IMAP4_SSL(host, port, timeout=12)
        conn.login(user, pw)
        typ, data = conn.select(folder, readonly=True)
        if typ != 'OK':
            return {'ok': False, 'error': f'Cannot select folder {folder}: {data}'}
        msg_count = int((data[0] or b'0').decode('ascii', 'ignore') or 0)
        return {'ok': True, 'host': host, 'folder': folder, 'messages': msg_count}
    except Exception as exc:
        return {'ok': False, 'error': str(exc)[:180]}
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def poll_imap(email_cfg, env_fn, last_uid=0):
    """Fetch new UIDs > last_uid in read-only mode, parse deal alerts, and return (items, new_last_uid, stats)."""
    host = str(email_cfg.get('imap_host') or env_fn('EMAIL_IMAP_HOST') or '').strip()
    port = int(email_cfg.get('imap_port') or env_fn('EMAIL_IMAP_PORT') or 993)
    user = str(email_cfg.get('username') or env_fn('EMAIL_IMAP_USER') or '').strip()
    pw = str(env_fn(email_cfg.get('password_env', 'EMAIL_IMAP_PASS')) or '').strip()
    folder = str(email_cfg.get('folder') or 'INBOX').strip()
    allowlist = email_cfg.get('sender_allowlist') or DEFAULT_SENDER_ALLOWLIST
    kw_filter = email_cfg.get('keywords') or []
    max_per_poll = min(50, max(1, int(email_cfg.get('max_emails_per_poll', 20))))

    if not (host and user and pw):
        return [], last_uid, {'ok': False, 'error': 'credentials_missing', 'scanned_emails': 0, 'items': 0, 'errors': 1}

    conn = None
    collected = []
    cur_max_uid = int(last_uid or 0)
    scanned = 0
    errors = 0
    last_err = ''
    try:
        conn = imaplib.IMAP4_SSL(host, port, timeout=15)
        conn.login(user, pw)
        typ, _ = conn.select(folder, readonly=True)
        if typ != 'OK':
            raise RuntimeError('imap_folder_select_failed')

        search_spec = f'UID {cur_max_uid + 1}:*' if cur_max_uid > 0 else 'ALL'
        typ, uid_data = conn.uid('SEARCH', None, search_spec)
        if typ != 'OK':
            raise RuntimeError('imap_uid_search_failed')
        if not uid_data or not uid_data[0]:
            return [], cur_max_uid, {'ok': True, 'error': '', 'scanned_emails': 0, 'items': 0}

        uids = sorted({int(u) for u in uid_data[0].split() if u.isdigit() and int(u) > cur_max_uid})
        if not uids:
            return [], cur_max_uid, {'ok': True, 'error': '', 'scanned_emails': 0, 'items': 0}

        # On cold start with large mailbox, cap to newest max_per_poll messages so RAM stays tiny
        if cur_max_uid == 0 and len(uids) > max_per_poll:
            uids = uids[-max_per_poll:]
        else:
            uids = uids[:max_per_poll]

        for uid in uids:
            try:
                headers = email.message_from_bytes(
                    _fetch_imap_part(conn, uid, '(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])')
                )
                sender = _decode_hdr(headers.get('From', ''))
                subject = _decode_hdr(headers.get('Subject', ''))
                if not _header_rejection(sender, subject, user, allowlist):
                    items, status, _ = parse_email_bytes(
                        _fetch_imap_part(conn, uid, '(BODY.PEEK[])'),
                        allowlist=allowlist,
                        self_addr=user,
                        keyword_filter=kw_filter,
                    )
                    if status == 'ok':
                        collected.extend(items)
                scanned += 1
                cur_max_uid = uid
            except Exception:
                errors += 1
                last_err = f'imap_message_processing_failed_uid_{uid}'
                break
        return collected, cur_max_uid, {'ok': errors == 0, 'error': last_err, 'scanned_emails': scanned, 'items': len(collected), 'errors': errors}
    except Exception as exc:
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        return collected, cur_max_uid, {'ok': False, 'error': reason, 'scanned_emails': scanned, 'items': len(collected), 'errors': errors + 1}
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def _fetch_imap_part(conn, uid, section):
    status, data = conn.uid('FETCH', str(uid), section)
    part = next((row[1] for row in data or () if isinstance(row, tuple)), None)
    if status != 'OK' or not isinstance(part, bytes):
        raise RuntimeError('imap_message_fetch_failed')
    return part
