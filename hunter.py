"""PriceBuddy companion: authorized deal discovery, multi-tier valuation & triage; Python 3.11+, stdlib only."""
import argparse, base64, dataclasses, decimal, email.utils, hashlib, html, ipaddress, json, logging, os, re, socket, sqlite3, statistics, sys, threading, time, urllib.error, urllib.parse, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from discovery import parse_rows
import reporting
from reporting import canonical, format_basis, legacy_listing_key, listing_key, unique, write_report
from risk_ai import evaluate as ai_evaluate
from valuation import Valuator, classify_hardware_role
import email_collector
import freshrss_bridge
import ingest
import backfill
import market_research
import page_monitor
import sources
import visual_collector
import webui

D = decimal.Decimal
LOG = logging.getLogger('hunter')
RISK = re.compile(
    r'\b(?:for parts|not working|broken|activation lock(?:ed)?|icloud lock(?:ed)?|empty box|box only|case only|deposit only|read description|as[- ]is|dummy|replica|repair only|no phone|no console|no laptop|screen only|parts only)\b',
    re.I,
)
ROUNDUP_RE = re.compile(
    r'\b(?:up to\s+[0-9]+%\s+off|save\s+up\s+to\s+\$?[0-9]|deals?\s+(?:from|starting\s+at)\s+\$|from\s+\$[0-9,.]+\s+to\s+\$[0-9,.]+|weekly\b|roundup|deals of the week|top\s+[0-9]+\s+[^:;\n]{0,60}\bdeals\b|sale:\s*up to|best\s+[^:;\n]{0,40}\bdeals\b|black\s+friday\s+deals\b|cyber\s+week\b|deals\s+stick\s+around\b)\b|,\s*more\s*$',
    re.I,
)
RETAILER_PATTERNS = [
    ('Amazon', re.compile(r'\b(?:at|on|via)\s+Amazon\b|\bAmazon\s+(?:has|offers|lists|bonus|all-time)\b', re.I)),
    ('Best Buy', re.compile(r'\b(?:at|via)\s+Best\s*Buy\b|\bBest\s*Buy\s+(?:has|offers|lists)\b', re.I)),
    ('Walmart', re.compile(r'\b(?:at|via)\s+Walmart\b|\bWalmart\s+(?:has|offers|lists)\b', re.I)),
    ('Costco', re.compile(r'\b(?:at|via)\s+Costco\b|\bCostco\s+(?:has|lists|offers)\b', re.I)),
    ('B&H', re.compile(r'\b(?:at|via)\s+B&H\b|\bB&H\s+(?:Photo|slashes|has|offers)\b', re.I)),
    ('Woot', re.compile(r'\b(?:at|via)\s+Woot\b|\bWoot\s+(?:has|offers|dropped)\b', re.I)),
    ('eBay', re.compile(r'\b(?:at|via)\s+eBay\b', re.I)),
    ('Target', re.compile(r'\b(?:at|via)\s+Target\b', re.I)),
    ('Adorama', re.compile(r'\b(?:at|via)\s+Adorama\b', re.I)),
    ('Newegg', re.compile(r'\b(?:at|via)\s+Newegg\b', re.I)),
    ('antonline', re.compile(r'\b(?:at|via)\s+antonline\b', re.I)),
    ('Apple', re.compile(r'\b(?:at|via)\s+Apple(?:\s+Store)?\b', re.I)),
    ('DailySteals', re.compile(r'\b(?:at|via)\s+DailySteals\b', re.I)),
]


def money(x):
    try:
        v = D(str(x))
        return v.quantize(D('.01')) if v.is_finite() and 0 < v < 1000000 else None
    except (decimal.InvalidOperation, ValueError, TypeError):
        return None


def url_ok(u):
    try:
        p = urllib.parse.urlsplit(u)
        return len(u) <= 2048 and p.scheme in ('http', 'https') and bool(p.hostname) and not p.username and not p.password
    except (TypeError, ValueError):
        return False


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(NoRedirect())


class FetchError(Exception):
    pass


def request(url, params=None, data=None, headers=None, form=False, as_xml=False):
    if not url_ok(url):
        raise FetchError('Invalid URL')
    if params:
        url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
    accept = 'application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8' if as_xml else 'application/json'
    h = {'User-Agent': 'ElectronicDealHunter/0.5 (personal authorized data client)', 'Accept': accept}
    h.update(headers or {})
    if data is not None:
        h['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
        data = (urllib.parse.urlencode(data) if form else json.dumps(data)).encode()
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with OPENER.open(req, timeout=25) as r:
            b = r.read(4 * 1024 * 1024 + 1)
            if len(b) > 4 * 1024 * 1024:
                raise FetchError('Response too large')
            if as_xml:
                if re.search(br'<!\s*(?:DOCTYPE|ENTITY)', b, re.I):
                    raise FetchError('XML DTD not permitted')
                return ET.fromstring(b)
            return json.loads(b)
    except urllib.error.HTTPError as e:
        raise FetchError(f'HTTP {e.code}') from None
    except (OSError, ValueError, ET.ParseError) as e:
        raise FetchError(type(e).__name__) from None


def fetch_text(url, headers=None):
    if not url_ok(url):
        raise FetchError('Invalid URL')
    h = {'User-Agent': 'Mozilla/5.0 (compatible; ElectronicDealHunter/0.5)', 'Accept': 'text/html,application/xhtml+xml,*/*;q=0.8'}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with OPENER.open(req, timeout=25) as r:
            b = r.read(4 * 1024 * 1024 + 1)
            if len(b) > 4 * 1024 * 1024:
                raise FetchError('Response too large')
            return b.decode('utf-8', 'ignore')
    except urllib.error.HTTPError as e:
        raise FetchError(f'HTTP {e.code}') from None
    except OSError as e:
        raise FetchError(type(e).__name__) from None


def fetch_raw(url, headers=None, data=None):
    """Fetch raw bytes + status + response headers for ETag / Last-Modified incremental monitors and internal FreshRSS."""
    if not url_ok(url):
        raise FetchError('Invalid URL')
    h = {'User-Agent': 'Mozilla/5.0 (compatible; ElectronicDealHunter/0.9)', 'Accept': '*/*'}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with OPENER.open(req, timeout=20) as r:
            b = r.read(4 * 1024 * 1024 + 1)
            if len(b) > 4 * 1024 * 1024:
                raise FetchError('Response too large')
            return int(getattr(r, 'status', 200)), dict(r.headers.items()), b
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, dict(e.headers.items()) if e.headers else {}, b''
        raise FetchError(f'HTTP {e.code}') from None
    except OSError as e:
        raise FetchError(type(e).__name__) from None


def _fetch_bytes(url, data=None, headers=None):
    _, _, b = fetch_raw(url, headers=headers, data=data)
    return b


def _safe_public_host(u):
    if not url_ok(u):
        return False
    host = (urllib.parse.urlsplit(u).hostname or '').strip().lower()
    if not host or host in ('localhost', 'localhost.localdomain') or host.endswith(('.local', '.internal', '.localhost')):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        for info in infos[:4]:
            addr = info[4][0].split('%')[0]
            ip = ipaddress.ip_address(addr)
            if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return bool(infos)
    except OSError:
        return True


def verify_fetch_text(url, headers=None, max_redirects=5):
    """Safely fetch live product/deal page with explicit, SSRF-guarded HTTP 301/302/303/307/308 redirect following.
    Keeps OPENER (NoRedirect) isolated so no auth credentials or internal hosts are ever leaked across hops.
    Returns (final_url, body).
    """
    cur = url
    h = {'User-Agent': 'Mozilla/5.0 (compatible; ElectronicDealHunter/0.6)', 'Accept': 'text/html,application/xhtml+xml,*/*;q=0.8'}
    h.update(headers or {})
    for _ in range(max_redirects + 1):
        if not _safe_public_host(cur):
            raise FetchError('Unsafe or invalid redirect target')
        req = urllib.request.Request(cur, headers=h)
        try:
            with OPENER.open(req, timeout=8) as r:
                b = r.read(2 * 1024 * 1024 + 1)
                if len(b) > 2 * 1024 * 1024:
                    b = b[:2 * 1024 * 1024]
                return cur, b.decode('utf-8', 'ignore')
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = (e.headers.get('Location') or '').strip() if e.headers else ''
                if not loc:
                    raise FetchError(f'HTTP {e.code}') from None
                cur = urllib.parse.urljoin(cur, loc)
                continue
            raise FetchError(f'HTTP {e.code}') from None
        except OSError as e:
            raise FetchError(type(e).__name__) from None
    raise FetchError('Too many redirects')


@dataclasses.dataclass
class Deal:
    source: str
    id: str
    title: str
    url: str
    price: D | None
    condition: str = 'unknown'
    reference: D | None = None
    basis: str = ''
    shipping: D | None = None
    restricted: bool = False
    currency: str = 'USD'
    valuation: dict | None = None
    description: str = ''
    independent: bool = False
    ai_allowed: bool = False
    ai_result: dict | None = None
    synthetic: bool = False
    retailer: str = ''
    promo_reference: D | None = None
    promo_note: str = ''
    is_roundup: bool = False
    persist_history: bool = False
    matched_model: str | None = None
    price_role: str = 'promo_listing'
    official_msrp: D | None = None
    store_id: str = ''
    store_name: str = ''
    distance_miles: float | None = None
    pickup_available: bool | None = None
    watchlist_hits: list = dataclasses.field(default_factory=list)
    verify_result: dict | None = None
    published_at: int | None = None
    category: str = 'general_tech'
    price_type: str = 'fixed_price'
    completeness: str = 'complete'
    warranty_note: str = ''
    acquired_cost: D | None = None
    cost_breakdown: str = ''
    pickup_location: str = ''
    auction_ends_at: int | None = None
    hardware_info: dict | None = None
    ideal_price: D | None = None
    max_accept_price: D | None = None
    home_zip: str = '97330'
    discovery_method: str = ''
    evidence_type: str = 'promo_lead'
    evidence_sources: list = dataclasses.field(default_factory=list)
    received_at: int | None = None
    ingested_at: int | None = None
    latency_sec: int | None = None
    seller_id: str = ''
    merchant: str = ''
    merchant_url: str = ''
    merchant_sku: str = ''
    source_post_id: str = ''
    _blocked_reason: str = ''

    @property
    def total(self):
        return self.price + self.shipping if self.price is not None and self.shipping is not None else None

    @property
    def discount(self):
        if self.valuation is not None and self.valuation.get('tier') != 'unvalued':
            return self.valuation.get('conservative_discount')
        return (1 - self.price / self.reference) * 100 if self.price and self.reference and self.reference > self.price else None

    @property
    def key(self):
        parts = [self.source, self.id, str(self.price), str(self.shipping)]
        if not self.restricted:
            parts += [canonical(self.url), self.condition, self.title]
        return hashlib.sha256('\0'.join(parts).encode()).hexdigest()


def env(k):
    v = os.environ.get(k, '')
    if not v:
        raise FetchError('Missing environment variable ' + k)
    return v


def auth(s):
    if not s.get('authorized', False):
        raise FetchError('Source disabled pending authorization')


def bestbuy(s):
    auth(s)
    yield from sources.bestbuy_scan(s, request, env, parse_bestbuy)


def parse_bestbuy(obj):
    for p in obj.get('results', []):
        sku = str(p.get('sku', ''))
        title = p.get('names', {}).get('title', '')
        url = p.get('links', {}).get('web', '')
        ref = money(p.get('prices', {}).get('current'))
        if not sku or not title or not url_ok(url):
            continue
        for o in p.get('offers', []):
            condition = str(o.get('condition', 'unknown'))
            price = money(o.get('prices', {}).get('current'))
            if price:
                yield Deal('Best Buy', sku + ':' + condition, title, url, price, condition, ref, 'Best Buy 同 SKU 当前新品价（非历史成交价）', restricted=True, retailer='Best Buy', official_msrp=ref)


class Ebay:
    def __init__(self):
        self.token = ''
        self.until = 0

    def access(self):
        if time.monotonic() < self.until and self.token:
            return self.token
        cred = base64.b64encode((env('EBAY_CLIENT_ID') + ':' + env('EBAY_CLIENT_SECRET')).encode()).decode()
        obj = request(
            'https://api.ebay.com/identity/v1/oauth2/token',
            data={'grant_type': 'client_credentials', 'scope': 'https://api.ebay.com/oauth/api_scope'},
            headers={'Authorization': 'Basic ' + cred},
            form=True,
        )
        self.token = obj['access_token']
        self.until = time.monotonic() + max(0, int(obj.get('expires_in', 0)) - 120)
        return self.token

    def scan(self, s):
        auth(s)
        for q in s.get('queries', []):
            filt = 'buyingOptions:{FIXED_PRICE},deliveryCountry:US'
            obj = request(
                'https://api.ebay.com/buy/browse/v1/item_summary/search',
                {'q': q, 'sort': 'newlyListed', 'limit': min(200, max(1, int(s.get('limit', 50)))), 'filter': filt},
                headers={'Authorization': 'Bearer ' + self.access(), 'X-EBAY-C-MARKETPLACE-ID': 'EBAY_US'},
            )
            yield from parse_ebay(obj)


def parse_ebay(obj):
    for p in obj.get('itemSummaries', []):
        pr = p.get('price', {})
        price = money(pr.get('value'))
        url = p.get('itemWebUrl', '')
        i = p.get('itemId', '')
        title = p.get('title', '')
        if not (i and title and price and pr.get('currency') == 'USD' and url_ok(url) and 'FIXED_PRICE' in p.get('buyingOptions', [])):
            continue
        costs = []
        for o in p.get('shippingOptions', []):
            c = o.get('shippingCost', {})
            v = c.get('value')
            if c.get('currency') == 'USD':
                try:
                    n = D(str(v))
                    if n.is_finite() and n >= 0:
                        costs.append(n)
                except decimal.InvalidOperation:
                    pass
        raw_cond = str(p.get('condition', 'unknown')).strip().lower()
        if raw_cond in ('new', 'brand new', 'new other (see details)'):
            norm_cond = 'new' if raw_cond != 'new other (see details)' else 'open_box'
        elif 'open box' in raw_cond:
            norm_cond = 'open_box'
        elif 'refurbished' in raw_cond:
            norm_cond = 'refurbished'
        elif 'used' in raw_cond or 'pre-owned' in raw_cond:
            norm_cond = 'used_good'
        elif 'for parts' in raw_cond or 'not working' in raw_cond:
            norm_cond = 'for_parts'
        else:
            norm_cond = raw_cond or 'unknown'
        seller_u = str((p.get('seller') or {}).get('username') or '').strip()
        yield Deal('eBay', i, title, url, price, norm_cond, shipping=min(costs) if costs else None, restricted=True, retailer='eBay', seller_id=seller_u)


class PriceBuddy:
    def __init__(self, s):
        self.base = s['url'].rstrip('/')
        self.headers = {'Authorization': 'Bearer ' + env('PRICEBUDDY_TOKEN'), 'Accept': 'application/json'}

    def get(self, path, params=None):
        return request(self.base + path, params, headers=self.headers)

    def scan(self, s):
        for page in range(1, min(20, int(s.get('max_pages', 2))) + 1):
            obj = self.get('/api/products', {'filter[segment]': 'good', 'per_page': 25, 'page': page})
            rows = obj.get('data', [])
            for row in rows:
                item = self.get('/api/products/' + str(int(row['id'])), {'include': 'insights'}).get('data', {})
                yield from parse_pricebuddy(item)
            if len(rows) < 25:
                break

    def attach(self, product_id, url):
        if not url_ok(url):
            raise FetchError('Invalid product URL')
        return request(self.base + '/api/products/' + str(int(product_id)) + '/urls', data={'urls': [url]}, headers=self.headers)


def parse_pricebuddy(p):
    ins = p.get('insights') or {}
    stats = ins.get('stats') or {}
    score = ins.get('dealScore') or {}
    if not ins.get('hasEnoughData') or score.get('lowConfidence') or score.get('verdictKey') not in ('good', 'great'):
        return
    ref = money(stats.get('average'))
    title = p.get('title', '')
    for entry in p.get('price_cache') or []:
        if entry.get('check_failed') is not False or entry.get('currency') != 'USD' or 'availability' not in entry or entry['availability'] is not None:
            continue
        if entry.get('price_factor') != 1 or entry.get('original_currency'):
            continue
        if not entry.get('last_checked'):
            continue
        try:
            checked = datetime.fromisoformat(entry['last_checked'].replace('Z', '+00:00'))
            checked = checked.replace(tzinfo=timezone.utc) if checked.tzinfo is None else checked
            age = (datetime.now(timezone.utc) - checked).total_seconds()
            if age < -300 or age > 86400:
                continue
        except (ValueError, TypeError):
            continue
        price = money(entry.get('price'))
        url = entry.get('url', '')
        if price and url_ok(url):
            yield Deal(
                'PriceBuddy',
                str(p['id']) + ':' + str(entry.get('url_id') or url),
                title,
                url,
                price,
                str(entry.get('condition', 'unknown')),
                ref,
                'PriceBuddy 商品历史平均报价（可能含税费或运费，取决于配置；非成交价）',
            )


def _clean_text(raw):
    if not raw:
        return ''
    txt = html.unescape(raw)
    txt = re.sub(r'<[^>]+>', ' ', txt)
    return ' '.join(txt.split())


def _extract_retailer(title, desc):
    combined = f'{title} {desc}'
    for name, pat in RETAILER_PATTERNS:
        if pat.search(combined):
            return name
    return ''


def _extract_condition(title, desc, default_condition='unknown'):
    combined = f'{title} {desc}'
    if re.search(r'\bopen[- ]box\b', combined, re.I):
        return 'open_box'
    if re.search(r'\b(?:certified\s+)?(?:refurb(?:ished)?|recertified|renewed|b[- ]stock)\b', combined, re.I):
        return 'refurbished'
    if re.search(r'\b(?:used|pre[- ]owned|scratch\s*(?:&|and)\s*dent)\b', combined, re.I):
        return 'used_good'
    return default_condition


def extract_feed_offer(title, desc='', default_condition='unknown'):
    is_roundup = bool(ROUNDUP_RE.search(title))
    shipping = None
    if re.search(r'(?:\+\s*|\bw/\s*|\bwith\s+)?free\s+(?:shipping|s&h)\b|\bshipped\b', title, re.I):
        shipping = D('0.00')
    else:
        sm = re.search(r'\+\s*\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*shipping\b', title, re.I)
        if sm:
            shipping = money(sm.group(1).replace(',', ''))

    price = None
    if not is_roundup:
        clean_title = re.sub(r'\+\s*\$\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?\s*shipping\b', ' ', title, flags=re.I)
        clean_title = re.sub(r'\bw/\s*\$\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?\+?', ' ', clean_title, flags=re.I)
        clean_title = re.sub(r'\b(?:save|saves|extra|drop|drops|cut|cuts|slash|slashes)\s+\$\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?\+?(?!\s+to\b)(?:\s*(?:off|to\s+\$[0-9,.]+))?', ' ', clean_title, flags=re.I)
        clean_title = re.sub(r'\$\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?\+?\s+(?:price\s+drop|drop|discount|savings|off)\b', ' ', clean_title, flags=re.I)
        matches = re.findall(r'(?<!\w)\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)(?![0-9.])', clean_title)
        has_ambiguous = bool(re.search(r'\b(?:save|from|starting at|up to)\b', clean_title, re.I))
        has_bare_off = bool(re.search(r'\boff\b', clean_title, re.I)) and not bool(re.search(r'\b(?:for|at|to)\s+\$[0-9]', clean_title, re.I))
        if len(matches) == 1 and not has_ambiguous and not has_bare_off:
            price = money(matches[0].replace(',', ''))

    promo_ref = None
    promo_note = ''
    combined = f'{title} {desc}'
    pm = re.search(
        r'(?:down\s+from|reg\.|list(?:ed)?\s+price(?:\s+of)?|regular\s+price(?:\s+of)?|originally)\s*\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)',
        combined,
        re.I,
    )
    if pm:
        cand = money(pm.group(1).replace(',', ''))
        if cand and (price is None or cand > price):
            promo_ref = cand
            promo_note = f'商家标注原价 ${cand}（非真实市场估值）'
    else:
        off_m = re.search(r'\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s+(?:off|savings|less)\b', combined, re.I)
        if off_m and price is not None:
            off_val = money(off_m.group(1).replace(',', ''))
            if off_val and off_val < 10000:
                promo_note = f'商家宣传立减 ${off_val}（非真实市场估值）'

    return {
        'price': price,
        'shipping': shipping,
        'condition': _extract_condition(title, desc, default_condition),
        'retailer': _extract_retailer(title, desc),
        'promo_reference': promo_ref,
        'promo_note': promo_note,
        'is_roundup': is_roundup,
    }


def feed(s):
    auth(s)
    root = request(s['url'], as_xml=True)
    atom_ns = '{http://www.w3.org/2005/Atom}'
    for el in root.findall('./channel/item') + root.findall(atom_ns + 'entry'):
        title = _clean_text(el.findtext('title') or el.findtext(atom_ns + 'title') or '')
        link = (el.findtext('link') or '').strip()
        atom = el.find(atom_ns + 'link')
        if not link and atom is not None:
            link = (atom.get('href') or '').strip()
        if not title or not url_ok(link):
            continue
        raw_desc = el.findtext('description') or el.findtext(atom_ns + 'summary') or el.findtext(atom_ns + 'content') or ''
        desc = _clean_text(raw_desc)[:4000]
        offer = extract_feed_offer(title, desc, default_condition=s.get('default_condition', 'unknown'))
        if offer['is_roundup'] and s.get('skip_roundups', False):
            continue
        pub_raw = el.findtext('pubDate') or el.findtext(atom_ns + 'published') or el.findtext(atom_ns + 'updated') or ''
        pub_ts = None
        if pub_raw:
            try:
                pdt = email.utils.parsedate_to_datetime(pub_raw.strip())
                if pdt.tzinfo is None:
                    pdt = pdt.replace(tzinfo=timezone.utc)
                pub_ts = int(pdt.timestamp())
            except (TypeError, ValueError):
                try:
                    pdt = datetime.fromisoformat(pub_raw.strip().replace('Z', '+00:00'))
                    if pdt.tzinfo is None:
                        pdt = pdt.replace(tzinfo=timezone.utc)
                    pub_ts = int(pdt.timestamp())
                except ValueError:
                    pub_ts = None
        trace = sources.extract_merchant_and_sku(title, link, desc)
        variants = sources.split_multi_price_variants(title, link, offer['price'], offer['condition'], money)
        for v_item in variants:
            v_title = f"{title} [{v_item['variant_label']}]" if v_item.get('variant_label') and len(variants) > 1 else title
            v_role = v_item.get('price_role') or str(s.get('price_role', 'promo_listing'))
            v_id = f"{link}#{v_item['condition']}:{v_item['price']}" if len(variants) > 1 else link
            yield Deal(
                'Feed:' + s['name'],
                v_id,
                v_title,
                link,
                v_item['price'],
                condition=v_item['condition'],
                basis='允许读取的优惠信息源；挂牌促销价，非成交价',
                shipping=offer['shipping'],
                description=desc,
                ai_allowed=s.get('allow_ai') is True,
                retailer=offer['retailer'] or trace['merchant'],
                promo_reference=offer['promo_reference'],
                promo_note=offer['promo_note'],
                is_roundup=offer['is_roundup'],
                persist_history=s.get('persist_history') is True,
                price_role=v_role,
                published_at=pub_ts,
                merchant=trace['merchant'] or offer['retailer'],
                merchant_url=trace['merchant_url'],
                merchant_sku=trace['merchant_sku'],
                source_post_id=trace['source_post_id'],
            )


def manual(path):
    for p in json.loads(Path(path).read_text()):
        price = money(p.get('price'))
        url = p.get('url', '')
        title = p.get('title', '')
        if not price or not title or not url_ok(url):
            continue
        ref = money(p.get('reference'))
        basis = str(p.get('basis', ''))
        ship = None
        try:
            raw = D(str(p.get('shipping')))
            if raw.is_finite() and 0 <= raw < 1000000:
                ship = raw.quantize(D('.01'))
        except decimal.InvalidOperation:
            pass
        yield Deal(
            'Authorized input',
            str(p.get('id', url)),
            title,
            url,
            price,
            str(p.get('condition', 'unknown')),
            ref if basis else None,
            basis,
            shipping=ship,
            currency=str(p.get('currency', 'USD')),
            synthetic=p.get('synthetic') is True,
        )


def structured(s):
    auth(s)
    if s.get('independent_data') is not True:
        raise FetchError('Independent data permission required')
    obj = request(s['url'])
    for p in parse_rows(obj, int(s.get('max_age_hours', 24))):
        price = money(p.get('price'))
        url = p['url']
        if price is None or not url_ok(url):
            continue
        ship = None
        try:
            raw = D(str(p.get('shipping')))
            if raw.is_finite() and 0 <= raw < 1000000:
                ship = raw.quantize(D('.01'))
        except decimal.InvalidOperation:
            pass
        yield Deal(
            'JSON:' + s['name'],
            p['id'],
            p['title'],
            url,
            price,
            p['condition'],
            basis='授权独立商品源；挂牌价格，不是成交价',
            shipping=ship,
            description=p['description'],
            independent=True,
            ai_allowed=s.get('allow_ai') is True and p.get('allow_ai') is True,
            persist_history=s.get('persist_history') is True,
            price_role=str(s.get('price_role', 'regular_retail')),
        )


RAM_SPEC_RE = re.compile(r'\b(8|12|16|18|24|32|36|48|64|96|128)\s*GB(?:\s*(?:RAM|Unified\s+Memory|Memory|LPDDR[45]X?|DDR[45]))?(?!\s*(?:SSD|NVMe|M\.2|Storage|VRAM|GDDR|HBM))\b', re.I)
SLASH_SPEC_RE = re.compile(r'\b(8|12|16|18|24|32|36|48|64|96|128)\s*GB\s*/\s*(\d+(?:\.\d+)?)\s*(TB|GB)\b', re.I)
SSD_TB_RE = re.compile(r'\b([1248])\s*TB\s*(?:SSD|NVMe|M\.2|Storage|PCIe|Flash)?\b', re.I)
SSD_GB_RE = re.compile(r'\b(128|256|512)\s*GB\s*(?:SSD|NVMe|M\.2|Storage|PCIe|Flash)?\b', re.I)


def extract_specs(title, description=''):
    """Extract conservative RAM (GB) and SSD (GB) specs from listing text."""
    text = f'{title} {description}'
    ram_gb = None
    ssd_gb = None
    sm = SLASH_SPEC_RE.search(text)
    if sm:
        ram_gb = int(sm.group(1))
        val = int(float(sm.group(2)))
        ssd_gb = val * 1024 if sm.group(3).upper() == 'TB' else val
    rm = RAM_SPEC_RE.search(text)
    if rm and ram_gb is None:
        ram_gb = int(rm.group(1))
    if ssd_gb is None:
        tm = SSD_TB_RE.search(text)
        if tm:
            ssd_gb = int(tm.group(1)) * 1024
        else:
            gm = SSD_GB_RE.search(text)
            if gm:
                ssd_gb = int(gm.group(1))
    return {'ram_gb': ram_gb, 'ssd_gb': ssd_gb}


def match_watchlist(d, rules):
    """Return names/dicts of enabled Watchlist rules satisfied by Deal d."""
    if not rules or d.price is None or d.currency != 'USD' or RISK.search(d.title) or RISK.search(d.condition) or RISK.search(d.description):
        return []
    combined = f'{d.title} {d.description}'.lower()
    specs = extract_specs(d.title, d.description)
    total_price = d.total if d.total is not None else d.price
    hits = []
    for r in rules:
        if not r.get('enabled', True):
            continue
        raw_target = str(r.get('target_price') or '').strip()
        target = money(raw_target) if raw_target else None
        if raw_target and (target is None or total_price > target):
            continue
        kw_raw = str(r.get('keywords') or '').strip().lower()
        model_req = str(r.get('model_id') or '').strip()
        if model_req and d.matched_model:
            kw_ok = (d.matched_model == model_req)
        elif kw_raw:
            phrases = [p.strip() for p in kw_raw.split(',') if p.strip()]
            kw_ok = any(all(tok in combined for tok in ph.split()) for ph in phrases)
        else:
            kw_ok = False
        if not kw_ok:
            continue
        min_ram = int(r.get('min_ram_gb') or 0)
        min_ssd = int(r.get('min_ssd_gb') or 0)
        if min_ram > 0 and (specs['ram_gb'] is None or specs['ram_gb'] < min_ram):
            continue
        if min_ssd > 0 and (specs['ssd_gb'] is None or specs['ssd_gb'] < min_ssd):
            continue
        conds = {c.strip().lower() for c in str(r.get('conditions') or '').split(',') if c.strip()}
        if conds and (d.condition or '').lower() not in conds:
            continue
        rets = [x.strip().lower() for x in str(r.get('retailers') or '').split(',') if x.strip()]
        if rets:
            hay = f"{d.retailer or ''} {d.source or ''}".lower()
            if not any(rt in hay for rt in rets):
                continue
        max_dist = r.get('max_distance_miles')
        if max_dist is not None and d.distance_miles is not None and float(d.distance_miles) > float(max_dist):
            continue
        hits.append({'id': r.get('id'), 'name': r.get('name') or r.get('keywords'), 'target_price': str(target) if target is not None else None})
    return hits


DEFAULT_HOMELAB_BUDGETS = [
    ('homelab-hp-t520', 'HP T520 Thin Client', '15', '25'),
    ('homelab-hp-t620', 'HP T620 Thin Client', '15', '25'),
    ('homelab-dell-wyse-5060', 'Dell Wyse 5060 Thin Client', '15', '25'),
    ('homelab-hp-t630', 'HP T630 Quad-Core Thin Client', '25', '35'),
    ('homelab-hp-t640', 'HP T640 Thin Client', '30', '40'),
    ('homelab-dell-wyse-5070', 'Dell Wyse 5070 Quad-Core', '25', '35'),
    ('homelab-hp-t740', 'HP T740 Ryzen Embedded', '35', '50'),
    ('homelab-dell-optiplex-micro', 'Dell OptiPlex Micro', '30', '45'),
    ('homelab-lenovo-thinkcentre-tiny', 'Lenovo ThinkCentre Tiny', '30', '45'),
    ('homelab-hp-elitedesk-prodesk-mini', 'HP EliteDesk/ProDesk Mini', '30', '45'),
    ('homelab-intel-nuc-x86', 'Intel NUC x86-64', '35', '50'),
    ('homelab-n100-n150-mini', 'Intel N100/N150 Mini PC', '50', '70'),
    ('homelab-enterprise-office-sff', 'Enterprise Office SFF Surplus', '25', '40'),
    ('homelab-industrial-x86-ipc', 'Industrial Fanless x86 IPC', '35', '50'),
    ('homelab-broken-screen-laptop', 'Broken-Screen Working Laptop (Linux)', '20', '35'),
]


ALL_CATEGORIES = (
    'local_ai_gpu',
    'unified_ai_pc',
    'smartphone',
    'tablet',
    'laptop_ram',
    'budget_homelab',
    'drone',
    'action_camera',
    'mirrorless_camera',
    'camera_lens',
    'general_tech',
)

DEFAULT_CATEGORY_SETTINGS = [
    ('local_ai_gpu', '本地AI大模型显卡 (>=24GB VRAM)', 1, 95, 12.0, 20.0, '24GB+独立显存，本地27B-32B量化推理'),
    ('unified_ai_pc', '大容量统一内存AI设备 (>=32GB Unified)', 1, 90, 12.0, 20.0, 'Apple Silicon / Ryzen AI Max / DGX Spark'),
    ('smartphone', '2025+ 无锁智能手机', 1, 85, 15.0, 22.0, '2025-01-01以后发布，排除合约与有锁机'),
    ('tablet', '平板电脑 (iPad/Tab S/Surface/Android)', 1, 85, 15.0, 22.0, '裸机/键盘/触控笔套装分开估值，无固定假定市价'),
    ('laptop_ram', '笔记本内存 (DDR5-4800 16GB/2x16GB SO-DIMM)', 1, 90, 15.0, 22.0, '262-Pin 1.1V Non-ECC，全自动动态市价估值'),
    ('budget_homelab', '超低成本家庭服务器与企业退役设备', 1, 80, 15.0, 25.0, '绝对价格上限触发，含运费与补件成本'),
    ('drone', '无人机 (DJI / Autel / HoverAir)', 1, 80, 15.0, 22.0, '单机/标准版/畅飞套装/带屏控严格分开估值'),
    ('action_camera', '运动/口袋/全景相机 (GoPro/Osmo/Insta360)', 1, 75, 15.0, 22.0, '标准版与Creator/Adventure套装分开估值'),
    ('mirrorless_camera', '微单相机 (Sony/Canon/Nikon/Fuji/Lumix/OM)', 1, 80, 15.0, 22.0, '单机身与套机严格分开估值'),
    ('camera_lens', '可换镜头 (FE/RF/Z/X/Sigma/Tamron)', 1, 75, 15.0, 22.0, '按卡口/焦段/光圈精确匹配，排除发霉/起雾/仅遮光罩'),
    ('general_tech', '其他数码与主机外设', 1, 50, 15.0, 25.0, '主机、耳机、显示器等通用电子产品'),
]


def _infer_category(d, valuator=None):
    if valuator and d.matched_model and d.matched_model in valuator.meta:
        cat = valuator.meta[d.matched_model].get('category')
        if cat:
            return cat
    if getattr(d, 'category', '') and d.category != 'general_tech':
        return d.category
    text = f'{d.title} {d.description}'.lower()
    if re.search(r'\b(?:ddr5[\s-]*(?:4800|5200|5600)|pc5[\s-]*(?:38400|41600|44800|4800))\b', text) and re.search(r'\b(?:so-?dimm|sodimm|262[\s-]*pin|laptop|notebook)\b', text):
        return 'laptop_ram'
    if re.search(r'\b(?:t520|t620|t630|t640|t740|wyse\s*50[67]0|optiplex(?:\s+\w+)?\s*(?:micro|mff|sff)|thinkcentre(?:\s+\w+)?\s*tiny|elitedesk|prodesk|intel\s*nuc|n100|n150|broken\s*screen|cracked\s*screen)\b', text):
        return 'budget_homelab'
    if re.search(r'\b(?:rtx\s*(?:3090|4090|5090|a5000|a5500|a6000|4500|5000|6000|pro\s*[456]000)|radeon\s+pro\s+w7[89]00|rx\s*7900\s*xtx|tesla\s*(?:p40|v100)|a100|l40s?)\b', text):
        return 'local_ai_gpu'
    if re.search(r'\b(?:ryzen\s+ai\s+max|strix\s+halo|dgx\s+spark|mac\s*studio)\b', text):
        return 'unified_ai_pc'
    if re.search(r'\b(?:dji\s*(?:mini|air|mavic|avata|neo|flip)|autel\s+evo|hover\s*air)\b', text):
        return 'drone'
    if re.search(r'\b(?:gopro\s+hero|osmo\s+(?:action|pocket)|insta360\s+(?:x[345]|ace\s*pro|go\s*3))\b', text):
        return 'action_camera'
    if re.search(r'\b(?:nikkor|lens)\b', text) and re.search(r'\b\d+(?:-\d+)?\s*mm\b', text):
        return 'camera_lens'
    if re.search(r'\b(?:sony\s+(?:a7|a6[467]00|zv-?e|alpha\s*7)|canon\s+eos\s*r\d|nikon\s+z\s*[56789f]|fuji(?:film)?\s+x-?[tsh]|x100vi|lumix\s+(?:s5|g9|gh7)|om-?1)\b', text):
        return 'mirrorless_camera'
    if re.search(r'\b(?:ipad(?:\s+(?:pro|air|mini))?|galaxy\s+tab\s+[sfa]|surface\s+(?:pro|go)|legion\s+tab|yoga\s+tab|xiaomi\s+pad|oneplus\s+pad|pixel\s+tablet|magic\s*pad|oppo\s+pad|mate\s*pad|red\s*magic\s*(?:nova|gaming\s*tablet))\b', text):
        return 'tablet'
    if re.search(r'\b(?:pixel\s*(?:9a|10|11)|galaxy\s*(?:s2[56]|z\s*(?:fold|flip)\s*[78]|a[35]6)|iphone\s*(?:16e|17|18)|oneplus\s*1[35]|nothing\s+phone\s*\(?3|motorola\s*(?:edge|razr)\s*202[56])\b', text):
        return 'smartphone'
    return 'general_tech'


def compute_acquired_cost(d, cfg=None, completeness_info=None):
    """Compute realistic total acquired cost including shipping, auction fee, and missing homelab parts."""
    if d.price is None and d.price_type != 'free':
        return None, ''
    base = D('0.00') if d.price_type == 'free' else (d.price or D('0.00'))
    parts = [f'标价 ${base:.2f}' if d.price_type != 'free' else '免费转让 $0.00']
    tot = base

    if d.shipping is not None and d.shipping > 0:
        tot += d.shipping
        parts.append(f'运费 +${d.shipping:.2f}')
    elif getattr(d, 'pickup_location', '') or getattr(d, 'distance_miles', None) is not None:
        parts.append('自提($0运费)')
    elif d.shipping is None and d.price_type != 'free':
        est_ship = D(str((cfg or {}).get('homelab', {}).get('unknown_shipping_estimate', 10))) if d.category == 'budget_homelab' else D('0.00')
        if est_ship > 0:
            tot += est_ship
            parts.append(f'未标运费(预估 +${est_ship:.2f})')
        else:
            parts.append('运费待核实')

    if d.price_type == 'auction_current_bid' and any(x in d.source.lower() for x in ('publicsurplus', 'govdeals')):
        prem_pct = D(str((cfg or {}).get('homelab', {}).get('auction_buyer_premium_pct', 10)))
        fee = (base * prem_pct / D('100')).quantize(D('.01'))
        if fee > 0:
            tot += fee
            parts.append(f'拍卖服务费({prem_pct}%) +${fee:.2f}')

    comp = completeness_info or {'status': 'complete', 'missing': []}
    if d.category == 'budget_homelab' and comp.get('missing'):
        cost_map = {'psu': D('10.00'), 'ram': D('10.00'), 'storage': D('10.00')}
        for miss in comp['missing']:
            add_c = cost_map.get(miss)
            if add_c:
                tot += add_c
                parts.append(f'补齐{miss.upper()} +${add_c:.2f}')
    return tot.quantize(D('.01')), ' | '.join(parts)


def enrich_deal_domain(d, valuator=None, homelab_budgets=None, cfg=None):
    """Apply category identification, trap detection, Oregon distance & acquired cost estimation."""
    d._blocked_reason = ''
    if valuator and not d.matched_model:
        d.matched_model = valuator.match(d.title)
    d.category = _infer_category(d, valuator=valuator)
    if (d.category == 'budget_homelab' or sources.PUBLICSURPLUS_HOMELAB_HOST_RE.search(d.title)) and sources.homelab_accessory_title(d.title):
        d.category = 'general_tech'
        d.matched_model = None
        d._blocked_reason = '配件，非家庭服务器整机'
        return
    if d.condition.lower().replace('_', ' ') in ('for parts', 'not working', 'broken'):
        d._blocked_reason = '故障或零件商品'
        return
    mod_meta = valuator.meta.get(d.matched_model, {}) if (valuator and d.matched_model) else {}
    if mod_meta.get('hardware'):
        d.hardware_info = mod_meta['hardware']
    hw_role = classify_hardware_role(d.title, d.description, model_meta=mod_meta)
    if hw_role['role'] == 'regular_ram_excluded' and d.category == 'unified_ai_pc':
        d.category = 'general_tech'

    # Local distance check (Oregon Willamette Valley + configured home_zip)
    hl_cfg = (cfg or {}).get('homelab', {})
    home_zip = str(hl_cfg.get('home_zip', '97330'))
    max_miles = float(hl_cfg.get('max_pickup_miles', 90))
    d.home_zip = home_zip
    if d.distance_miles is None:
        dist, loc_lbl = sources.estimate_local_distance(f'{d.title} {d.description} {d.pickup_location}', home_zip=home_zip)
        if dist is not None:
            d.distance_miles = dist
            if not d.pickup_location:
                d.pickup_location = loc_lbl

    if d.category == 'local_ai_gpu' or (mod_meta.get('hardware') or {}).get('vram_gb'):
        gpu_trap = sources.detect_gpu_traps(d.title, d.description)
        if gpu_trap:
            d._blocked_reason = gpu_trap
            return

    if d.category in ('unified_ai_pc', 'budget_homelab') or re.search(r'\b(?:workstation|mini pc|thinkcentre|optiplex|elitedesk|prodesk|wyse)\b', d.title, re.I):
        comp = sources.detect_workstation_completeness(d.title, d.description)
        d.completeness = comp['status']
        if comp['status'] in ('bios_locked', 'faulty', 'empty_shell'):
            d._blocked_reason = comp['label']
            return
        if comp['status'] in ('barebone', 'missing_parts') and d.category == 'unified_ai_pc':
            # Prevent unconfigured barebones from distorting full unified-memory AI baselines
            d.matched_model = None
    else:
        comp = {'status': 'complete', 'missing': []}

    if d.category == 'smartphone':
        ph = sources.detect_phone_status(d.title, d.description)
        if ph['trap']:
            d._blocked_reason = ph['trap']
            return
        if ph['region'] == 'intl':
            d.warranty_note = '国际版本（非美版无锁，频段/保修差异需核对）'
        elif ph['region'] == 'us_unlocked':
            d.warranty_note = '美版无锁 (US Unlocked)'
    elif d.category in ('drone', 'action_camera', 'mirrorless_camera', 'camera_lens'):
        cr = sources.detect_camera_drone_risks(d.title, d.description, category=d.category)
        if cr['blocked']:
            d._blocked_reason = '; '.join(cr['risks'])
            return
        if cr['risks'] and not d.warranty_note:
            d.warranty_note = '; '.join(cr['risks'])
        if cr.get('shutter_count') is not None:
            d.warranty_note = (d.warranty_note + ' | ' if d.warranty_note else '') + f"快门次数: {cr['shutter_count']:,}"
    elif d.category == 'laptop_ram':
        rs = sources.detect_laptop_ram_specs(d.title, d.description)
        if rs['blocked']:
            d._blocked_reason = '; '.join(rs['traps'])
            return
        d._ram_specs = rs
        spec_parts = [x for x in (rs.get('brand'), rs.get('part_number'), f"DDR5-{rs['speed_mts']}" if rs.get('speed_mts') else '', f"{rs['sticks']}x16GB" if rs.get('sticks') else '') if x]
        if spec_parts:
            d.warranty_note = ' | '.join(spec_parts)
    elif d.category == 'tablet':
        tr_info = sources.detect_tablet_risks(d.title, d.description)
        if tr_info['blocked']:
            d._blocked_reason = '; '.join(tr_info['risks'])
            return
        if not d.warranty_note:
            d.warranty_note = f"套装形态: {tr_info['bundle']}"

    # Detect free giveaway wording cleanly
    if d.price is not None and d.price == 0:
        d.price_type = 'free'
    elif d.price_type == 'fixed_price' and re.search(r'\b(?:free pickup|buy nothing|curb alert|free giveaway)\b', f'{d.title} {d.description}', re.I):
        if d.price is None:
            d.price = D('0.00')
            d.shipping = D('0.00')
            d.price_type = 'free'

    acq, brk = compute_acquired_cost(d, cfg=cfg, completeness_info=comp)
    d.acquired_cost = acq
    d.cost_breakdown = brk

    if d.category == 'budget_homelab':
        budgets = homelab_budgets or {}
        row = budgets.get(d.matched_model or '') if d.matched_model else None
        if row and row.get('enabled', True):
            d.ideal_price = D(str(row['ideal_price']))
            d.max_accept_price = D(str(row['max_price']))
        elif mod_meta.get('default_max_price') is not None:
            d.max_accept_price = D(str(mod_meta['default_max_price']))
            d.ideal_price = (d.max_accept_price * D('0.65')).quantize(D('.01'))
        else:
            d.ideal_price = D('20.00')
            d.max_accept_price = D(str(hl_cfg.get('default_max_price', 35)))
        # Reject local pickup-only deals exceeding local driving radius
        if d.distance_miles is not None and d.distance_miles > max_miles and (d.shipping is None or 'pickup' in f'{d.basis} {d.description}'.lower()):
            d._blocked_reason = f'超出自提范围（约 {d.distance_miles:.0f} mi > {max_miles:.0f} mi）'


def qualifies(d, cfg):
    if d.currency != 'USD' or not d.title or not url_ok(d.url) or RISK.search(d.title) or RISK.search(d.condition) or RISK.search(d.description):
        return False
    if getattr(d, '_blocked_reason', ''):
        return False
    if getattr(d, 'watchlist_hits', None) and d.price is not None and not d.is_roundup:
        return True
    # Budget Homelab absolute-price trigger (does NOT require Tier 1/2 valuation!)
    if d.category == 'budget_homelab' and d.price is not None and not d.is_roundup:
        eff = d.acquired_cost if d.acquired_cost is not None else (d.total or d.price)
        if d.price_type == 'free':
            return True
        if d.max_accept_price is not None and eff <= d.max_accept_price:
            return True
    for r in cfg.get('rules', []):
        if r.get('sources') and d.source not in r['sources']:
            continue
        if r.get('exclude_roundups') and d.is_roundup:
            continue
        if not any(re.search(p, d.title, re.I) for p in r['include']):
            continue
        if any(re.search(p, d.title, re.I) for p in r.get('exclude', [])):
            continue
        if d.price is None:
            if r.get('allow_unknown_price', False) and not any(r.get(k) for k in ('min_price', 'max_price', 'min_discount', 'require_valuation', 'require_known_shipping')):
                return True
            continue
        if r.get('min_price') and d.price < D(str(r['min_price'])):
            continue
        if r.get('max_price') and (d.total or d.price) > D(str(r['max_price'])):
            continue
        if r.get('require_known_shipping') and d.total is None:
            continue
        is_valued = d.valuation is not None and d.valuation.get('tier') != 'unvalued'
        if r.get('require_valuation') and not is_valued:
            continue
        if r.get('require_completed_sale_valuation') and (not d.valuation or d.valuation.get('tier') != 'completed_sales'):
            continue
        if r.get('min_discount') and (d.discount is None or d.discount < D(str(r['min_discount']))):
            continue
        return True
    return False


def reliable_discount(valuation):
    v = valuation or {}
    if v.get('confidence') not in ('medium', 'high') or v.get('market_ref') is None:
        return None, ''
    tier = v.get('tier')
    if tier == 'completed_sales' and not v.get('account_orders_only'):
        return v.get('market_discount'), '可靠可比成交证据达到折扣阈值'
    if tier == 'observed_history' and not v.get('promo_biased') and not v.get('single_source_bias'):
        return v.get('history_discount'), '独立多日历史证据达到折扣阈值'
    if tier == 'cross_retailer_live' and v.get('source_count', 0) >= 2:
        return v.get('peer_discount'), '独立零售商实时挂牌差价达到阈值'
    return None, ''


def instant_reason(d, cfg, now_ts=None):
    """An instant message needs reliable discount evidence or an explicit exception."""
    tr = cfg.get('triage', {})
    if not tr.get('enabled', False):
        return '即时通知模式'
    if d.is_roundup or d.price is None or d._blocked_reason:
        return ''
    if d.category == 'budget_homelab':
        eff = d.acquired_cost if d.acquired_cost is not None else (d.total if d.total is not None else d.price)
        if d.price_type == 'free':
            return '家庭服务器免费转让'
        if d.price_type == 'auction_current_bid':
            now_ts = int(time.time()) if now_ts is None else now_ts
            if d.auction_ends_at and 0 <= d.auction_ends_at - now_ts <= 86400 and d.max_accept_price is not None and eff <= d.max_accept_price:
                return '家庭服务器拍卖在 24 小时内结束，当前出价估算符合预算'
            return ''
        if d.max_accept_price is not None and eff is not None and eff <= d.max_accept_price:
            return '家庭服务器到手成本符合采购预算'

    if d.price_type != 'fixed_price':
        return ''
    v = d.valuation or {}
    inst_disc = D(str(tr.get('instant_min_discount', 15)))
    if tr.get('instant_on_anomaly', False) and v.get('anomaly_signal'):
        return '已启用异常价候选提醒，需核实'
    if d.total is None and not (d.pickup_location and '自提' in d.cost_breakdown):
        return ''
    if v.get('tier') == 'cross_retailer_live':
        return ''
    discount, reason = reliable_discount(v)
    return reason if discount is not None and discount >= inst_disc else ''


def classify_triage(d, cfg):
    if instant_reason(d, cfg):
        return 'instant'
    if d.restricted or not cfg.get('triage', {}).get('digest_enabled', True):
        return 'suppressed'
    # Digest quality gate: items confirmed AT OR ABOVE reliable market reference (no price advantage,
    # no Watchlist hit, not a budget_homelab target) stay in background price_history, NOT Daily Digest.
    v = d.valuation or {}
    if (
        v.get('tier') in ('completed_sales', 'observed_history', 'marketplace_live_listing', 'cross_retailer_live')
        and not getattr(d, 'watchlist_hits', None)
        and d.category != 'budget_homelab'
        and not v.get('anomaly_signal')
        and not v.get('outlier_candidate')
    ):
        disc = v.get('discount_vs_market')
        if disc is None:
            disc = v.get('discount')
        if disc is not None and disc <= 0:
            return 'suppressed'
    return 'digest'


def _separated_signals_line(d):
    v = d.valuation or {}
    parts = []
    if v.get('market_discount') is not None:
        tag = '市场调研折扣' if v.get('benchmark_kind') == 'manual_product_research' else '真实市场折扣'
        parts.append(f"{tag} {v['market_discount']:.1f}%")
    elif v.get('account_orders_only') and v.get('conservative_discount') is not None:
        parts.append(f"个人订单参考折扣 {v['conservative_discount']:.1f}%（非全市场）")
    if v.get('history_discount') is not None:
        parts.append(f"多天历史折扣 {v['history_discount']:.1f}%")
    if v.get('peer_discount') is not None:
        parts.append(f"跨零售商实时差价 {v['peer_discount']:.1f}%（非长期历史）")
    msrp_d = v.get('msrp_discount')
    if msrp_d is None and d.official_msrp and d.price and d.official_msrp > d.price:
        msrp_d = (1 - (d.total or d.price) / d.official_msrp) * 100
    if msrp_d is not None:
        parts.append(f"官方原价参考折扣 {msrp_d:.1f}%")
    if v.get('anomaly_signal'):
        parts.append('疑似错价/异常低价信号')
    return ' | '.join(parts) if parts else '暂无明确折扣信号'


def _cat_badge(d):
    return {
        'budget_homelab': '[BUDGET HOMELAB]',
        'local_ai_gpu': '[LOCAL AI GPU >=24G]',
        'unified_ai_pc': '[UNIFIED AI PC >=32G]',
        'smartphone': '[SMARTPHONE 2025+]',
        'tablet': '[TABLET]',
        'laptop_ram': '[LAPTOP RAM]',
        'drone': '[DRONE]',
        'action_camera': '[ACTION CAMERA]',
        'mirrorless_camera': '[MIRRORLESS]',
        'camera_lens': '[LENS]',
    }.get(getattr(d, 'category', 'general_tech'), '')


def message(d):
    badge = _cat_badge(d)
    src_label = f'{d.source} | {d.retailer}' if getattr(d, 'retailer', '') and d.retailer not in d.source else d.source
    pt_map = {'free': '免费转让', 'auction_current_bid': '拍卖当前出价（非一口价，需临近截标确认）', 'auction_sold': '拍卖成交价', 'fixed_price': '固定售价'}
    pt_txt = pt_map.get(getattr(d, 'price_type', 'fixed_price'), '固定售价')
    price = '$0.00 (FREE)' if d.price_type == 'free' else (f'${d.price}' if d.price is not None else '未知，需查看原链接')
    head = f'{badge} [{src_label}] {d.title}'.strip()
    lines = [head, f'当前售价: {price}（{pt_txt}）| 成色: {d.condition} | 完整性: {getattr(d, "completeness", "complete")}']
    if getattr(d, 'warranty_note', ''):
        lines.append(f'版本/保修识别: {d.warranty_note}')
    if getattr(d, 'watchlist_hits', None):
        lines.append('命中 Watchlist: ' + ', '.join(w['name'] for w in d.watchlist_hits))
    if getattr(d, '_instant_reason', ''):
        lines.append(f'即时通知原因: {d._instant_reason}')
    if d.acquired_cost is not None:
        ps_txt = ''
        if (d.valuation or {}).get('per_stick_price') is not None and (d.valuation or {}).get('sticks') in (1, 2):
            ps_txt = f" | 单条折合: ${(d.valuation or {})['per_stick_price']:.2f}/条"
        lines.append(f'实际入手成本: ${d.acquired_cost:.2f}（{d.cost_breakdown}；不含税）{ps_txt}')
    elif d.price is not None and d.source != 'PriceBuddy':
        lines.append(f'含已知运费: ${d.total}' if d.total is not None else '运费未知；税费未计入')
    if getattr(d, 'store_name', ''):
        dist_txt = f' · 距设定 ZIP {d.distance_miles:.1f} mi' if d.distance_miles is not None else ''
        lines.append(f'支持取货门店: {d.store_name}{dist_txt}')
    elif getattr(d, 'pickup_location', '') or d.distance_miles is not None:
        dist_txt = f'（距 {d.home_zip} 约 {d.distance_miles:.1f} mi）' if d.distance_miles is not None else ''
        lines.append(f'本地位置: {d.pickup_location or "俄勒冈区域"}{dist_txt}')

    v = d.valuation or {}
    if v.get('outlier_candidate'):
        lines.append('⚠ [异常低价候选 - 单平台样本有限/价差偏大，非高置信度命中，请人工核实卖家与配置]')
    mref = v.get('market_ref')
    mlref = v.get('marketplace_listing_ref')
    if v.get('tier') == 'marketplace_live_listing' and mlref is not None:
        q1_s = f"${v['lower']:.2f}" if v.get('lower') is not None else '-'
        q3_s = f"${v['upper']:.2f}" if v.get('upper') is not None else '-'
        dm_s = f"{v['discount']:.1f}%" if v.get('discount') is not None else '-'
        dq_s = f"{v['conservative_discount']:.1f}%" if v.get('conservative_discount') is not None else '-'
        lines.append(
            f"单平台多卖家挂牌基准 ({d.retailer or d.source} | 排除当前卖家后 {v.get('distinct_sellers', 0)} 独立卖家 | 置信度 {v.get('confidence', '-')})"
            f": 中位价 ${mlref:.2f} | Q1 {q1_s} | Q3 {q3_s}"
        )
        lines.append(f"价格优势拆解: 相对中位价低 {dm_s} | 相对 Q1 低 {dq_s}")
        if v.get('degrade_reasons'):
            lines.append('置信度与限制说明: ' + '；'.join(v['degrade_reasons']))
    elif mref is not None:
        q1_s = f"${v['lower']:.2f}" if v.get('lower') is not None else '-'
        q3_s = f"${v['upper']:.2f}" if v.get('upper') is not None else '-'
        dm_s = f"{v['discount']:.1f}%" if v.get('discount') is not None else (f"{v['discount_vs_market']:.1f}%" if v.get('discount_vs_market') is not None else '-')
        dq_s = f"{v['conservative_discount']:.1f}%" if v.get('conservative_discount') is not None else '-'
        lines.append(
            f"真实市场参考价: 中位价 ${mref:.2f} | 保守基准(Q1) {q1_s} | Q3 {q3_s}"
            f"（{v.get('tier', '-')} | n={v.get('n', 0)} | 置信度 {v.get('confidence', '-')}）"
        )
        sav_txt = f"（相对中位价约省 ${v['savings_vs_market']:.2f}）" if v.get('savings_vs_market') is not None else ''
        lines.append(f"相对市场参考折扣: 相对中位价低 {dm_s}{sav_txt} | 相对保守基准(Q1)低 {dq_s}")
    else:
        lines.append('真实市场参考价: Unvalued | 市场参考价暂不可用（严禁虚构市场价值，亦不将新品原价作市价）')
    if getattr(d, 'merchant_url', '') and d.merchant_url != d.url:
        lines.append(f'实际商家直达: {d.merchant or d.retailer or "商家"} -> {d.merchant_url}')

    if v.get('recent_sold_avg') is not None or v.get('recent_sold_median') is not None:
        parts_s = []
        if v.get('recent_sold_avg') is not None:
            parts_s.append(f"均价 ${v['recent_sold_avg']:.2f}")
        if v.get('recent_sold_median') is not None:
            parts_s.append(f"成交中位数 ${v['recent_sold_median']:.2f}")
        lines.append('近期成交统计: ' + ' / '.join(parts_s))
    evidence = v.get('recent_sale_evidence')
    if evidence:
        lines.append(f"eBay 近期已成交 {evidence['first_sale']} 至 {evidence['last_sale']} | {evidence['distinct_sellers']} 独立卖家"
                     f" | Q1 ${evidence['lower']:.2f} | Q3 ${evidence['upper']:.2f}"
                     f" | 以 Q1 为基准的折扣 {evidence['conservative_discount']:.1f}%")

    wparts = []
    wparts.append(f"30天参考: ${v['hist_30d_ref']:.2f}" if v.get('hist_30d_ref') is not None else '30天参考: 暂无')
    wparts.append(f"90天参考: ${v['hist_90d_ref']:.2f}" if v.get('hist_90d_ref') is not None else '90天参考: 暂无')
    wparts.append(f"历史最低: ${v['hist_min_all']:.2f}" if v.get('hist_min_all') is not None else '历史最低: 暂无')
    lines.append('历史观测窗口: ' + ' | '.join(wparts))

    msrp = v.get('official_msrp') or getattr(d, 'official_msrp', None) or getattr(d, 'promo_reference', None)
    if msrp is not None:
        lines.append(f'厂商官方原价（独立展示）: ${msrp:.2f}')

    watch_target = money(d.watchlist_hits[0].get('target_price')) if getattr(d, 'watchlist_hits', None) else None
    id_p = d.ideal_price or watch_target
    mx_p = d.max_accept_price or watch_target
    if id_p is not None or mx_p is not None:
        lines.append(f"用户目标阈值: 理想入手 <= ${id_p if id_p is not None else '-'} | 最高接受 <= ${mx_p if mx_p is not None else '-'}")

    if v and v.get('tier') not in (None, 'unvalued'):
        srcs_txt = ', '.join(v.get('sources') or []) or 'local'
        lines.append(f"估值来源与可信度: {v.get('label','-')}（{v.get('confidence','unvalued')} | 样本 {v.get('n',0)} | 周期 {v.get('observed_span_days','-')} | 来源 {srcs_txt}）")

    hw = d.hardware_info or v.get('hardware')
    if hw:
        mem_lbl = f"显存 {hw['vram_gb']}GB" if hw.get('vram_gb') else (f"统一内存 {hw['unified_mem_gb']}GB" if hw.get('unified_mem_gb') else hw.get('memory_type', ''))
        bw_lbl = f" | 带宽 {hw['memory_bandwidth_gbs']}GB/s" if hw.get('memory_bandwidth_gbs') else ''
        lines.append(f"硬件规格与AI评估: {mem_lbl}{bw_lbl} | 架构 {hw.get('architecture','-')} | 框架 {hw.get('frameworks','-')}")
        if hw.get('quant_target'):
            lines.append(f"适用范围: {hw['quant_target']} | 数据来源: {hw.get('spec_source','官方资料')}")

    lines.append('折扣拆解: ' + _separated_signals_line(d))
    if getattr(d, 'promo_note', ''):
        lines.append(d.promo_note)
    if d.basis:
        lines.append(d.basis)
    if getattr(d, 'discovery_method', '') or getattr(d, 'evidence_type', '') not in ('', 'promo_lead') or getattr(d, 'latency_sec', None) is not None:
        p_bits = []
        if getattr(d, 'discovery_method', ''):
            p_bits.append(f'发现方式: {d.discovery_method}')
        if getattr(d, 'evidence_type', ''):
            p_bits.append(f'证据类型: {d.evidence_type}')
        if getattr(d, 'latency_sec', None) is not None:
            p_bits.append(f'采集延迟: {d.latency_sec}s')
        if len(getattr(d, 'evidence_sources', None) or []) > 1:
            p_bits.append('多渠道证据: ' + ', '.join(d.evidence_sources))
        if p_bits:
            lines.append('渠道与时效: ' + ' | '.join(p_bits))
    if getattr(d, 'verify_result', None):
        lines.append('实时复核: ' + d.verify_result.get('note', '-'))
    if d.ai_result:
        parts = []
        if d.ai_result.get('detected_model'):
            parts.append('识别型号: ' + d.ai_result['detected_model'])
        if d.ai_result.get('detected_condition') and d.ai_result['detected_condition'] != 'unknown':
            parts.append('成色: ' + d.ai_result['detected_condition'])
        if d.ai_result['verdict'] == 'review':
            lines.append('AI 风险提示（仅文本证据）：' + '; '.join(r['code'] + ': ' + r['evidence'] for r in d.ai_result['risks']))
        else:
            extra = (' | ' + ', '.join(parts)) if parts else ''
            lines.append(f'AI 未发现明确文本风险{extra}（仅辅助识别，不生成价格，不代表商品已验证）')
    lines.append('请核实库存、配置、成色和总价。')
    body = '\n'.join(lines)
    if 'local-ingest.invalid/' in (d.url or ''):
        tail = '商品链接: 暂无公开直连 URL（来自手机 App 通知或截图导入，请在原 App 内查看）'
    else:
        tail = d.url
    return body[: max(0, 3899 - len(tail))] + '\n' + tail


class Ledger:
    def __init__(self, path, history_retention_days=180):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS sent (key TEXT PRIMARY KEY, t INTEGER NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS cross_sent (key TEXT PRIMARY KEY, t INTEGER NOT NULL)')
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                obs_hash TEXT UNIQUE NOT NULL,
                model_id TEXT,
                canonical_url TEXT NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                retailer TEXT NOT NULL,
                condition TEXT NOT NULL,
                price TEXT NOT NULL,
                shipping TEXT,
                total TEXT NOT NULL,
                currency TEXT NOT NULL,
                promo_reference TEXT,
                observed_at INTEGER NOT NULL,
                price_role TEXT NOT NULL DEFAULT 'promo_listing',
                official_msrp TEXT
            )'''
        )
        # Safe online migration preserving all existing rows
        cols = {r[1] for r in self.db.execute('PRAGMA table_info(price_history)').fetchall()}
        if 'price_role' not in cols:
            self.db.execute("ALTER TABLE price_history ADD COLUMN price_role TEXT NOT NULL DEFAULT 'promo_listing'")
        if 'official_msrp' not in cols:
            self.db.execute('ALTER TABLE price_history ADD COLUMN official_msrp TEXT')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_ph_model ON price_history(model_id, condition, observed_at)')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_ph_url ON price_history(canonical_url, observed_at)')
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS digest_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                deal_key TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                retailer TEXT NOT NULL,
                condition TEXT NOT NULL,
                price TEXT NOT NULL,
                url TEXT NOT NULL,
                tier_label TEXT NOT NULL,
                queued_at INTEGER NOT NULL,
                sent_at INTEGER,
                score REAL NOT NULL DEFAULT 0,
                signal_summary TEXT NOT NULL DEFAULT ''
            )'''
        )
        dcols = {r[1] for r in self.db.execute('PRAGMA table_info(digest_queue)').fetchall()}
        if 'score' not in dcols:
            self.db.execute('ALTER TABLE digest_queue ADD COLUMN score REAL NOT NULL DEFAULT 0')
        if 'signal_summary' not in dcols:
            self.db.execute("ALTER TABLE digest_queue ADD COLUMN signal_summary TEXT NOT NULL DEFAULT ''")
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS watchlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                keywords TEXT NOT NULL,
                model_id TEXT NOT NULL DEFAULT '',
                target_price TEXT NOT NULL,
                min_ram_gb INTEGER NOT NULL DEFAULT 0,
                min_ssd_gb INTEGER NOT NULL DEFAULT 0,
                conditions TEXT NOT NULL DEFAULT '',
                retailers TEXT NOT NULL DEFAULT '',
                max_distance_miles REAL,
                scan_interval_seconds INTEGER NOT NULL DEFAULT 900,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL
            )'''
        )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS api_usage (
                day TEXT NOT NULL,
                source_type TEXT NOT NULL,
                calls INTEGER NOT NULL DEFAULT 0,
                errors INTEGER NOT NULL DEFAULT 0,
                items INTEGER NOT NULL DEFAULT 0,
                last_call_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, source_type)
            )'''
        )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS research_benchmarks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                model_id TEXT NOT NULL DEFAULT '',
                specs TEXT NOT NULL,
                condition TEXT NOT NULL,
                avg_price TEXT NOT NULL,
                median_price TEXT,
                min_price TEXT,
                max_price TEXT,
                sample_count INTEGER NOT NULL DEFAULT 1,
                date_range TEXT NOT NULL,
                evidence_source TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )'''
        )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                deal_key TEXT NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )'''
        )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS run_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                mode TEXT NOT NULL,
                discovered INTEGER NOT NULL DEFAULT 0,
                qualified INTEGER NOT NULL DEFAULT 0,
                instant_sent INTEGER NOT NULL DEFAULT 0,
                queued_digest INTEGER NOT NULL DEFAULT 0,
                blocked_stale INTEGER NOT NULL DEFAULT 0,
                errors INTEGER NOT NULL DEFAULT 0,
                avg_latency_sec REAL,
                verify_json TEXT NOT NULL DEFAULT '{}',
                contrib_json TEXT NOT NULL DEFAULT '{}'
            )'''
        )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS dynamic_catalog (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT UNIQUE NOT NULL,
                category TEXT NOT NULL,
                release_date TEXT NOT NULL DEFAULT '',
                required_keywords TEXT NOT NULL,
                forbidden_keywords TEXT NOT NULL DEFAULT '',
                vram_gb INTEGER,
                unified_mem_gb INTEGER,
                memory_type TEXT NOT NULL DEFAULT '',
                memory_bandwidth_gbs REAL,
                architecture TEXT NOT NULL DEFAULT '',
                frameworks TEXT NOT NULL DEFAULT '',
                spec_source TEXT NOT NULL DEFAULT '',
                default_max_price TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL
            )'''
        )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS homelab_budgets (
                slug TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                ideal_price TEXT NOT NULL,
                max_price TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1
            )'''
        )
        for slug, lbl, ip, mp in DEFAULT_HOMELAB_BUDGETS:
            self.db.execute('INSERT OR IGNORE INTO homelab_budgets (slug, label, ideal_price, max_price, enabled) VALUES (?,?,?,?,1)', (slug, lbl, ip, mp))
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS manual_deals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_label TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                price TEXT,
                shipping TEXT,
                price_type TEXT NOT NULL DEFAULT 'fixed_price',
                category TEXT NOT NULL DEFAULT 'budget_homelab',
                condition TEXT NOT NULL DEFAULT 'used_good',
                pickup_city TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at INTEGER NOT NULL
            )'''
        )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS ingest_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT UNIQUE NOT NULL,
                message_id TEXT NOT NULL DEFAULT '',
                item_id TEXT NOT NULL DEFAULT '',
                channel TEXT NOT NULL,
                discovery_method TEXT NOT NULL DEFAULT '',
                source_app TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                price TEXT,
                shipping TEXT,
                condition TEXT NOT NULL DEFAULT 'unknown',
                price_type TEXT NOT NULL DEFAULT 'fixed_price',
                evidence_type TEXT NOT NULL DEFAULT 'promo_lead',
                category_hint TEXT NOT NULL DEFAULT '',
                pickup_city TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                event_ts INTEGER NOT NULL DEFAULT 0,
                received_ts INTEGER NOT NULL DEFAULT 0,
                ingested_at INTEGER NOT NULL DEFAULT 0,
                latency_sec INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending'
            )'''
        )
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_ing_status ON ingest_events(status, ingested_at)')
        if 'verified_origin' not in {row[1] for row in self.db.execute('PRAGMA table_info(ingest_events)')}:
            self.db.execute("ALTER TABLE ingest_events ADD COLUMN verified_origin TEXT NOT NULL DEFAULT ''")
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS market_research_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sample_hash TEXT UNIQUE NOT NULL,
                model_id TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'general_tech',
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                retailer TEXT NOT NULL,
                canonical_url TEXT NOT NULL,
                condition TEXT NOT NULL DEFAULT 'unknown',
                price_type TEXT NOT NULL DEFAULT 'new_retail',
                price TEXT NOT NULL,
                shipping TEXT NOT NULL DEFAULT '0.00',
                total TEXT NOT NULL,
                per_stick_price TEXT NOT NULL DEFAULT '',
                warranty_note TEXT NOT NULL DEFAULT '',
                kit_variant TEXT NOT NULL DEFAULT '',
                published_at INTEGER NOT NULL DEFAULT 0,
                verified_at INTEGER NOT NULL DEFAULT 0,
                observed_at INTEGER NOT NULL
            )'''
        )
        mcols = {r[1] for r in self.db.execute('PRAGMA table_info(market_research_samples)').fetchall()}
        if 'published_at' not in mcols:
            self.db.execute('ALTER TABLE market_research_samples ADD COLUMN published_at INTEGER NOT NULL DEFAULT 0')
        if 'verified_at' not in mcols:
            self.db.execute('ALTER TABLE market_research_samples ADD COLUMN verified_at INTEGER NOT NULL DEFAULT 0')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_mrs_model ON market_research_samples(model_id, condition, price_type, observed_at)')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_mrs_cat ON market_research_samples(category, observed_at)')
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS push_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sent_at INTEGER NOT NULL,
                delivery_type TEXT NOT NULL DEFAULT 'instant',
                deal_key TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                retailer TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'general_tech',
                model_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                price TEXT NOT NULL DEFAULT '',
                shipping TEXT NOT NULL DEFAULT '',
                total TEXT NOT NULL DEFAULT '',
                condition TEXT NOT NULL DEFAULT 'unknown',
                valuation_tier TEXT NOT NULL DEFAULT '',
                confidence TEXT NOT NULL DEFAULT '',
                discount_pct TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                batch_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'sent',
                reference_price TEXT NOT NULL DEFAULT '',
                merchant TEXT NOT NULL DEFAULT '',
                merchant_url TEXT NOT NULL DEFAULT '',
                discovery_source TEXT NOT NULL DEFAULT ''
            )'''
        )
        pl_cols = {r[1] for r in self.db.execute('PRAGMA table_info(push_log)').fetchall()}
        for col, ddl in (
            ('batch_id', "TEXT NOT NULL DEFAULT ''"),
            ('status', "TEXT NOT NULL DEFAULT 'sent'"),
            ('reference_price', "TEXT NOT NULL DEFAULT ''"),
            ('merchant', "TEXT NOT NULL DEFAULT ''"),
            ('merchant_url', "TEXT NOT NULL DEFAULT ''"),
            ('discovery_source', "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in pl_cols:
                self.db.execute(f'ALTER TABLE push_log ADD COLUMN {col} {ddl}')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_push_log_ts ON push_log(sent_at DESC)')
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS discovery_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                obs_key TEXT UNIQUE NOT NULL,
                discovery_source TEXT NOT NULL,
                source_post_id TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL,
                merchant TEXT NOT NULL DEFAULT '',
                merchant_url TEXT NOT NULL DEFAULT '',
                merchant_sku TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                price TEXT NOT NULL DEFAULT '',
                condition TEXT NOT NULL DEFAULT 'unknown',
                first_seen_at INTEGER NOT NULL,
                last_seen_at INTEGER NOT NULL,
                published_at INTEGER NOT NULL DEFAULT 0,
                discovery_count INTEGER NOT NULL DEFAULT 1
            )'''
        )
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_do_post ON discovery_observations(source_post_id, merchant_sku)')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_do_last ON discovery_observations(last_seen_at DESC)')
        ph_cols_ext = {r[1] for r in self.db.execute('PRAGMA table_info(price_history)').fetchall()}
        for col, ddl in (
            ('first_seen_at', 'INTEGER NOT NULL DEFAULT 0'),
            ('last_seen_at', 'INTEGER NOT NULL DEFAULT 0'),
            ('seen_count', 'INTEGER NOT NULL DEFAULT 1'),
            ('merchant_sku', "TEXT NOT NULL DEFAULT ''"),
            ('merchant_url', "TEXT NOT NULL DEFAULT ''"),
            ('seller_id', "TEXT NOT NULL DEFAULT ''"),
            ('quality_flags', "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in ph_cols_ext:
                self.db.execute(f'ALTER TABLE price_history ADD COLUMN {col} {ddl}')
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS category_settings (
                category TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                priority INTEGER NOT NULL DEFAULT 50,
                min_market_discount_pct REAL NOT NULL DEFAULT 15.0,
                instant_discount_pct REAL NOT NULL DEFAULT 22.0,
                notes TEXT NOT NULL DEFAULT ''
            )'''
        )
        for cat, lbl, en, prio, md_pct, id_pct, notes in DEFAULT_CATEGORY_SETTINGS:
            self.db.execute(
                'INSERT OR IGNORE INTO category_settings (category, label, enabled, priority, min_market_discount_pct, instant_discount_pct, notes) VALUES (?,?,?,?,?,?,?)',
                (cat, lbl, en, prio, md_pct, id_pct, notes),
            )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS device_keys (
                device_id TEXT PRIMARY KEY,
                label TEXT NOT NULL DEFAULT '',
                secret TEXT NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                rotated_at INTEGER NOT NULL,
                last_used_at INTEGER NOT NULL DEFAULT 0
            )'''
        )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS page_watches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'auto',
                selector TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'general_tech',
                etag TEXT NOT NULL DEFAULT '',
                last_modified TEXT NOT NULL DEFAULT '',
                content_hash TEXT NOT NULL DEFAULT '',
                last_price TEXT NOT NULL DEFAULT '',
                stock_state TEXT NOT NULL DEFAULT 'unknown',
                use_browser_worker INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_checked_at INTEGER NOT NULL DEFAULT 0,
                last_note TEXT NOT NULL DEFAULT ''
            )'''
        )
        self.db.execute(
            '''CREATE TABLE IF NOT EXISTS channel_telemetry (
                channel TEXT PRIMARY KEY,
                label TEXT NOT NULL DEFAULT '',
                last_active_at INTEGER NOT NULL DEFAULT 0,
                last_client_info TEXT NOT NULL DEFAULT '',
                total_received INTEGER NOT NULL DEFAULT 0,
                valid_items INTEGER NOT NULL DEFAULT 0,
                errors INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT ''
            )'''
        )
        self.db.execute('CREATE TABLE IF NOT EXISTS scan_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)')
        now = int(time.time())
        self.db.execute('DELETE FROM cross_sent WHERE t < ?', (now - 30 * 86400,))
        self.db.execute('DELETE FROM sent WHERE t < ?', (now - 30 * 86400,))
        if int(history_retention_days or 0) > 0:
            self.db.execute('DELETE FROM price_history WHERE observed_at < ?', (now - int(history_retention_days) * 86400,))
        self.db.execute('DELETE FROM digest_queue WHERE queued_at < ?', (now - 14 * 86400,))
        self.db.commit()
        self.ephemeral = {}

    def seen(self, d):
        if d.restricted:
            return self.ephemeral.get(d.key, 0) > time.monotonic()
        k = listing_key(d)
        legacy_key = legacy_listing_key(d)
        cutoff = int(time.time()) - 30 * 86400
        with self.lock:
            return bool(
                self.db.execute('SELECT 1 FROM sent WHERE key=? AND t>=?', (d.key, cutoff)).fetchone()
                or (k and self.db.execute('SELECT 1 FROM cross_sent WHERE key IN (?,?) AND t>=?', (k, legacy_key, cutoff)).fetchone())
            )

    def mark(self, d):
        if d.restricted:
            self.ephemeral = {k: v for k, v in self.ephemeral.items() if v > time.monotonic()}
            self.ephemeral[d.key] = time.monotonic() + 86400
            return
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO sent VALUES (?,?)', (d.key, int(time.time())))
            k = listing_key(d)
            if k:
                self.db.execute('INSERT OR REPLACE INTO cross_sent VALUES (?,?)', (k, int(time.time())))
            self.db.commit()

    def record_push(self, d, delivery_type='instant', reason='', now_ts=None, batch_id='', status='sent'):
        """Log every Telegram notification actually pushed to the user (instant & digest) for personal statistics."""
        ts = int(now_ts if now_ts is not None else time.time())
        v = getattr(d, 'valuation', None) or {}
        disc = v.get('discount_vs_market')
        if disc is None:
            disc = v.get('discount')
        disc_str = f'{disc:.1f}' if disc is not None else ''
        ref_p = v.get('market_ref') or v.get('reference') or v.get('marketplace_listing_ref') or v.get('completed_sale_ref')
        ref_str = f'{ref_p:.2f}' if ref_p is not None else ''
        merch = str(getattr(d, 'merchant', '') or getattr(d, 'retailer', '') or getattr(d, 'source', '') or '')
        murl = str(getattr(d, 'merchant_url', '') or getattr(d, 'url', '') or '')
        with self.lock:
            self.db.execute(
                '''INSERT INTO push_log
                   (sent_at, delivery_type, deal_key, source, retailer, category, model_id,
                    title, url, price, shipping, total, condition, valuation_tier, confidence, discount_pct, reason,
                    batch_id, status, reference_price, merchant, merchant_url, discovery_source)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    ts,
                    str(delivery_type or 'instant'),
                    str(getattr(d, 'key', '') or ''),
                    str(getattr(d, 'source', '') or ''),
                    str(getattr(d, 'retailer', '') or getattr(d, 'source', '') or ''),
                    str(getattr(d, 'category', 'general_tech') or 'general_tech'),
                    str(getattr(d, 'matched_model', '') or v.get('model') or ''),
                    str(getattr(d, 'title', '') or '')[:500],
                    str(getattr(d, 'url', '') or ''),
                    str(d.price) if getattr(d, 'price', None) is not None else '',
                    str(d.shipping) if getattr(d, 'shipping', None) is not None else '',
                    str(d.total) if getattr(d, 'total', None) is not None else '',
                    str(getattr(d, 'condition', 'unknown') or 'unknown'),
                    str(v.get('tier', '') or ''),
                    str(v.get('confidence', '') or ''),
                    disc_str,
                    str(reason or '')[:300],
                    str(batch_id or ''),
                    str(status or 'sent'),
                    ref_str,
                    merch,
                    murl,
                    str(getattr(d, 'source', '') or ''),
                ),
            )
            self.db.commit()

    def record_digest_pushes(self, items, now_ts=None, batch_id=''):
        """Log sent digest items into push_log with a shared batch_id (1 Telegram message = N items)."""
        ts = int(now_ts if now_ts is not None else time.time())
        if not items:
            return
        bid = batch_id or f'digest:{ts}'
        with self.lock:
            for it in items:
                self.db.execute(
                    '''INSERT INTO push_log
                       (sent_at, delivery_type, deal_key, source, retailer, category, model_id,
                        title, url, price, shipping, total, condition, valuation_tier, confidence, discount_pct, reason,
                        batch_id, status, reference_price, merchant, merchant_url, discovery_source)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        ts,
                        'digest',
                        str(it.get('deal_key') or ''),
                        str(it.get('source') or ''),
                        str(it.get('retailer') or it.get('source') or ''),
                        'digest',
                        '',
                        str(it.get('title') or '')[:500],
                        str(it.get('url') or ''),
                        str(it.get('price') or ''),
                        '',
                        str(it.get('price') or ''),
                        str(it.get('condition') or 'unknown'),
                        str(it.get('tier_label') or ''),
                        '',
                        '',
                        str(it.get('signal_summary') or '')[:300],
                        bid,
                        'sent',
                        '',
                        str(it.get('retailer') or ''),
                        str(it.get('url') or ''),
                        str(it.get('source') or ''),
                    ),
                )
            self.db.commit()

    def already_pushed_same_price(self, d):
        """Layer-3 restart-safe notification dedup with price-tier-aware re-evaluation:
        - Low-price (<= $100, e.g. Homelab $20->$16): re-notify on >=10% & >=$2 drop OR crossing personal budget.
        - Mid-price ($100-$500): re-notify on >=5% OR >=$15 drop.
        - High-value (> $500, e.g. $1000->$975): re-notify on >=$20 OR >=3% drop.
        - New reliable valuation evidence (previously unvalued -> now valued): re-notify.
        """
        cur_price = d.total if d.total is not None else d.price
        if cur_price is None:
            return False
        cur_f = float(cur_price)
        with self.lock:
            row = self.db.execute(
                "SELECT total, price, valuation_tier FROM push_log WHERE deal_key=? AND status='sent' ORDER BY sent_at DESC LIMIT 1",
                (str(d.key),),
            ).fetchone()
            if not row and getattr(d, 'url', ''):
                row = self.db.execute(
                    "SELECT total, price, valuation_tier FROM push_log WHERE url=? AND condition=? AND status='sent' ORDER BY sent_at DESC LIMIT 1",
                    (str(d.url), str(getattr(d, 'condition', 'unknown') or 'unknown')),
                ).fetchone()
        if not row:
            return False
        # Re-evaluate if newly gained reliable valuation evidence
        prev_tier = str(row[2] or '').lower()
        cur_tier = str((getattr(d, 'valuation', None) or {}).get('tier', '') or '').lower()
        if prev_tier in ('', 'unvalued') and cur_tier in ('completed_sales', 'observed_history', 'marketplace_live_listing', 'cross_retailer_live'):
            return False
        try:
            prev_f = float(row[0] or row[1])
        except (TypeError, ValueError):
            return True
        if prev_f <= 0:
            return False
        # Re-evaluate if newly crossed into personal Homelab / Watchlist max_accept_price budget
        budget = getattr(d, 'max_accept_price', None) or getattr(d, 'ideal_price', None)
        if budget is not None:
            b_f = float(budget)
            if prev_f > b_f >= cur_f:
                return False
        drop_usd = prev_f - cur_f
        if drop_usd <= 0:
            return True
        drop_pct = (drop_usd / prev_f) * 100.0
        if prev_f <= 100.0:
            return not (drop_pct >= 10.0 and drop_usd >= 2.0)
        if prev_f <= 500.0:
            return not (drop_pct >= 5.0 or drop_usd >= 15.0)
        return not (drop_usd >= 20.0 or drop_pct >= 3.0)

    def record_discoveries_batch(self, deals, now_ts=None):
        """Layer-1 discovery evidence log: preserves per-channel first_seen/last_seen/count & merchant clues."""
        ts = int(now_ts if now_ts is not None else time.time())
        rows = []
        for d in deals:
            if d.restricted or d.synthetic:
                continue
            post_id = getattr(d, 'source_post_id', '') or sources.extract_slickdeals_post_id(d.url)
            merch = getattr(d, 'merchant', '') or d.retailer or ''
            murl = getattr(d, 'merchant_url', '') or ''
            msku = getattr(d, 'merchant_sku', '') or ''
            okey = hashlib.sha256(f'{d.source}|{post_id or canonical(d.url)}|{d.condition}|{d.price}'.encode()).hexdigest()
            rows.append((
                okey, d.source, post_id, canonical(d.url), merch, murl, msku,
                d.title[:500], str(d.price) if d.price is not None else '',
                (d.condition or 'unknown').lower(), ts, ts, int(d.published_at or 0),
            ))
        if not rows:
            return 0
        with self.lock:
            self.db.executemany(
                '''INSERT INTO discovery_observations
                   (obs_key, discovery_source, source_post_id, source_url, merchant, merchant_url, merchant_sku,
                    title, price, condition, first_seen_at, last_seen_at, published_at, discovery_count)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1)
                   ON CONFLICT(obs_key) DO UPDATE SET
                     last_seen_at = excluded.last_seen_at,
                     discovery_count = discovery_count + 1,
                     merchant = CASE WHEN discovery_observations.merchant = '' THEN excluded.merchant ELSE discovery_observations.merchant END,
                     merchant_url = CASE WHEN discovery_observations.merchant_url = '' THEN excluded.merchant_url ELSE discovery_observations.merchant_url END,
                     merchant_sku = CASE WHEN discovery_observations.merchant_sku = '' THEN excluded.merchant_sku ELSE discovery_observations.merchant_sku END''',
                rows,
            )
            self.db.commit()
        return len(rows)

    def recent_pushes(self, limit=20):
        with self.lock:
            rows = self.db.execute(
                '''SELECT id, sent_at, delivery_type, source, retailer, category, model_id,
                          title, url, price, shipping, total, condition, valuation_tier, confidence, discount_pct, reason
                   FROM push_log ORDER BY sent_at DESC, id DESC LIMIT ?''',
                (int(limit),),
            ).fetchall()
        cols = ('id', 'sent_at', 'delivery_type', 'source', 'retailer', 'category', 'model_id',
                'title', 'url', 'price', 'shipping', 'total', 'condition', 'valuation_tier', 'confidence', 'discount_pct', 'reason')
        return [dict(zip(cols, r)) for r in rows]

    def obs_hash(self, d, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        day_bucket = datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y-%m-%d')
        parts = [d.source, canonical(d.url), (d.condition or 'unknown').lower(), str(d.price), str(d.shipping), day_bucket]
        return hashlib.sha256('\0'.join(parts).encode()).hexdigest()

    def record_observation(self, d, model_id=None, now_ts=None):
        if d.restricted or d.synthetic or not d.persist_history or d.price is None or d.currency != 'USD' or d.is_roundup or getattr(d, 'price_type', 'fixed_price') == 'auction_current_bid':
            return None
        ts = int(now_ts if now_ts is not None else time.time())
        oh = self.obs_hash(d, ts)
        total = d.total if d.total is not None else d.price
        with self.lock:
            self.db.execute(
                '''INSERT OR IGNORE INTO price_history
                   (obs_hash, model_id, canonical_url, title, source, retailer, condition, price, shipping, total, currency, promo_reference, observed_at, price_role, official_msrp)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    oh,
                    model_id or getattr(d, 'matched_model', None),
                    canonical(d.url),
                    d.title[:500],
                    d.source,
                    d.retailer or '',
                    (d.condition or 'unknown').lower(),
                    str(d.price),
                    str(d.shipping) if d.shipping is not None else None,
                    str(total),
                    d.currency,
                    str(d.promo_reference) if d.promo_reference is not None else None,
                    ts,
                    d.price_role or 'promo_listing',
                    str(d.official_msrp) if d.official_msrp is not None else None,
                ),
            )
            self.db.commit()
        return oh

    def record_observations_batch(self, items, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        rows = []
        for d, model_id in items:
            if d.restricted or d.synthetic or not d.persist_history or d.price is None or d.currency != 'USD' or d.is_roundup or getattr(d, 'price_type', 'fixed_price') == 'auction_current_bid':
                continue
            oh = self.obs_hash(d, ts)
            total = d.total if d.total is not None else d.price
            rows.append((
                oh,
                model_id,
                canonical(d.url),
                d.title[:500],
                d.source,
                d.retailer or '',
                (d.condition or 'unknown').lower(),
                str(d.price),
                str(d.shipping) if d.shipping is not None else None,
                str(total),
                d.currency,
                str(d.promo_reference) if d.promo_reference is not None else None,
                ts,
                d.price_role or 'promo_listing',
                str(d.official_msrp) if d.official_msrp is not None else None,
                ts,
                ts,
                str(getattr(d, 'merchant_sku', '') or ''),
                str(getattr(d, 'merchant_url', '') or ''),
                str(getattr(d, 'seller_id', '') or ''),
            ))
        if not rows:
            return 0
        with self.lock:
            self.db.executemany(
                '''INSERT INTO price_history
                   (obs_hash, model_id, canonical_url, title, source, retailer, condition, price, shipping, total, currency, promo_reference, observed_at, price_role, official_msrp, first_seen_at, last_seen_at, seen_count, merchant_sku, merchant_url, seller_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)
                   ON CONFLICT(obs_hash) DO UPDATE SET
                     last_seen_at = excluded.last_seen_at,
                     seen_count = seen_count + 1,
                     merchant_sku = CASE WHEN price_history.merchant_sku = '' THEN excluded.merchant_sku ELSE price_history.merchant_sku END,
                     merchant_url = CASE WHEN price_history.merchant_url = '' THEN excluded.merchant_url ELSE price_history.merchant_url END''',
                rows,
            )
            self.db.commit()
        return len(rows)

    def load_history_index(self, max_age_days=90, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        cutoff = ts - int(max_age_days) * 86400
        with self.lock:
            rows = self.db.execute(
                '''SELECT obs_hash, model_id, canonical_url, source, retailer, condition, price, total, observed_at, price_role
                   FROM price_history WHERE observed_at>=? AND source<>'Backfill:docyx_pcpartpicker' ''',
                (cutoff,),
            ).fetchall()
        by_model = {}
        by_url = {}
        for r in rows:
            item = {
                'obs_hash': r[0], 'model_id': r[1], 'canonical_url': r[2],
                'source': r[3], 'retailer': r[4], 'condition': r[5],
                'price': r[6], 'total': r[7], 'observed_at': r[8], 'price_role': r[9],
            }
            if r[1]:
                by_model.setdefault((r[1], r[5]), []).append(item)
            by_url.setdefault(r[2], []).append(item)
        return by_model, by_url

    def load_market_research_index(self, max_age_days, now_ts):
        with self.lock:
            rows = self.db.execute('''SELECT model_id, condition, canonical_url, source, retailer, total, price_type, observed_at
                                      FROM market_research_samples WHERE model_id!='' AND observed_at>=?''',
                                   (now_ts - max_age_days * 86400,)).fetchall()
        index = {}
        for model, condition, url, source, retailer, total, price_type, observed_at in rows:
            index.setdefault((model, condition), []).append({
                'condition': condition, 'canonical_url': url, 'source': source, 'retailer': retailer,
                'total': total, 'price_type': price_type, 'observed_at': observed_at,
                'price_role': market_research.price_type_to_history_role(price_type),
            })
        return index

    def query_history(self, model_id, condition, canonical_url, max_age_days=90, exclude_obs_hash=None, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        cutoff = ts - int(max_age_days) * 86400
        with self.lock:
            if model_id:
                rows = self.db.execute(
                    '''SELECT obs_hash, model_id, canonical_url, source, retailer, condition, price, total, observed_at, price_role
                       FROM price_history WHERE model_id=? AND condition=? AND observed_at>=?''',
                    (model_id, (condition or 'unknown').lower(), cutoff),
                ).fetchall()
            else:
                rows = self.db.execute(
                    '''SELECT obs_hash, model_id, canonical_url, source, retailer, condition, price, total, observed_at, price_role
                       FROM price_history WHERE canonical_url=? AND observed_at>=?''',
                    (canonical_url, cutoff),
                ).fetchall()
        out = []
        for r in rows:
            if exclude_obs_hash and r[0] == exclude_obs_hash:
                continue
            out.append({
                'obs_hash': r[0], 'model_id': r[1], 'canonical_url': r[2],
                'source': r[3], 'retailer': r[4], 'condition': r[5],
                'price': r[6], 'total': r[7], 'observed_at': r[8], 'price_role': r[9],
            })
        return out

    def query_peers(self, model_id, condition, hours=72, now_ts=None):
        if not model_id:
            return []
        ts = int(now_ts if now_ts is not None else time.time())
        cutoff = ts - int(hours) * 3600
        with self.lock:
            rows = self.db.execute(
                '''SELECT obs_hash, model_id, canonical_url, source, retailer, condition, price, total, observed_at, price_role
                   FROM price_history WHERE model_id=? AND condition=? AND observed_at>=?''',
                (model_id, (condition or 'unknown').lower(), cutoff),
            ).fetchall()
        return [
            {
                'obs_hash': r[0], 'model_id': r[1], 'canonical_url': r[2],
                'source': r[3], 'retailer': r[4], 'condition': r[5],
                'price': r[6], 'total': r[7], 'observed_at': r[8], 'price_role': r[9],
            }
            for r in rows
        ]

    def digest_score(self, d):
        v = d.valuation or {}
        tier = v.get('tier', 'unvalued')
        base = {'completed_sales': 100.0, 'observed_history': 70.0, 'cross_retailer_live': 35.0}.get(tier, 10.0)
        if tier == 'observed_history' and v.get('promo_biased'):
            base = 45.0
        conf = {'high': 20.0, 'medium': 10.0, 'low': 3.0}.get(v.get('confidence', 'unvalued'), 0.0)
        disc_val = 0.0
        if v.get('market_discount') is not None:
            disc_val = float(v['market_discount'])
        elif v.get('history_discount') is not None:
            disc_val = float(v['history_discount'])
        elif v.get('msrp_discount') is not None:
            disc_val = float(v['msrp_discount']) * 0.4
        bonus = (25.0 if v.get('is_hist_low') else 0.0) + (30.0 if v.get('anomaly_signal') else 0.0) + (40.0 if getattr(d, 'watchlist_hits', None) else 0.0)
        return round(base + conf + max(0.0, disc_val) + bonus, 2)

    def queue_digest(self, d, tier_label, now_ts=None):
        if d.restricted or d.synthetic:
            return
        ts = int(now_ts if now_ts is not None else time.time())
        sc = self.digest_score(d)
        sig = _separated_signals_line(d)
        with self.lock:
            self.db.execute(
                '''INSERT INTO digest_queue
                   (deal_key, title, source, retailer, condition, price, url, tier_label, queued_at, score, signal_summary)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(deal_key) DO UPDATE SET score=MAX(score, excluded.score), signal_summary=excluded.signal_summary''',
                (d.key, d.title[:240], d.source, d.retailer or '-', d.condition, str(d.price or 'Unknown'), d.url, tier_label, ts, sc, sig[:240]),
            )
            self.db.commit()

    def pending_digest(self, limit=10):
        with self.lock:
            rows = self.db.execute(
                '''SELECT id, title, source, retailer, condition, price, url, tier_label, score, signal_summary
                   FROM digest_queue WHERE sent_at IS NULL
                   ORDER BY score DESC, queued_at DESC LIMIT ?''',
                (int(limit),),
            ).fetchall()
        return [
            {'id': r[0], 'title': r[1], 'source': r[2], 'retailer': r[3], 'condition': r[4], 'price': r[5], 'url': r[6], 'tier_label': r[7], 'score': r[8], 'signal_summary': r[9]}
            for r in rows
        ]

    def recent_digest_items(self, limit=50):
        with self.lock:
            rows = self.db.execute(
                '''SELECT id, title, source, retailer, condition, price, url, tier_label, queued_at, sent_at, score, signal_summary
                   FROM digest_queue ORDER BY COALESCE(sent_at, 9999999999) DESC, score DESC, queued_at DESC LIMIT ?''',
                (int(limit),),
            ).fetchall()
        return [
            {
                'id': r[0], 'title': r[1], 'source': r[2], 'retailer': r[3], 'condition': r[4],
                'price': r[5], 'url': r[6], 'tier_label': r[7],
                'status': 'pending' if r[9] is None else ('archived' if r[9] == 0 else 'sent'),
                'score': r[10], 'signal_summary': r[11],
            }
            for r in rows
        ]

    def mark_digest_sent(self, ids, day_str, now_ts=None, archive_rest=True):
        if not ids:
            return
        ts = int(now_ts if now_ts is not None else time.time())
        with self.lock:
            self.db.executemany('UPDATE digest_queue SET sent_at=? WHERE id=?', [(ts, i) for i in ids])
            if archive_rest:
                self.db.execute('UPDATE digest_queue SET sent_at=0 WHERE sent_at IS NULL')
            self.db.execute('INSERT OR REPLACE INTO scan_meta VALUES (?,?)', ('last_digest_date', day_str))
            self.db.commit()

    def last_digest_date(self):
        with self.lock:
            row = self.db.execute('SELECT v FROM scan_meta WHERE k=?', ('last_digest_date',)).fetchone()
        return row[0] if row else ''

    def list_watchlist(self, enabled_only=False):
        q = '''SELECT id, name, keywords, model_id, target_price, min_ram_gb, min_ssd_gb,
                      conditions, retailers, max_distance_miles, scan_interval_seconds, enabled, created_at
               FROM watchlist'''
        if enabled_only:
            q += ' WHERE enabled=1'
        q += ' ORDER BY id DESC'
        with self.lock:
            rows = self.db.execute(q).fetchall()
        return [
            {
                'id': r[0], 'name': r[1], 'keywords': r[2], 'model_id': r[3], 'target_price': r[4],
                'min_ram_gb': r[5], 'min_ssd_gb': r[6], 'conditions': r[7], 'retailers': r[8],
                'max_distance_miles': r[9], 'scan_interval_seconds': r[10], 'enabled': bool(r[11]), 'created_at': r[12],
            }
            for r in rows
        ]

    def add_watchlist(self, rule, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        name = str(rule.get('name') or rule.get('keywords') or '').strip()[:100]
        keywords = str(rule.get('keywords') or '').strip()[:200]
        raw_target = str(rule.get('target_price') if rule.get('target_price') is not None else '').strip()
        target = money(raw_target) if raw_target else None
        if not name or not keywords or (raw_target and target is None):
            raise ValueError('Watchlist rule requires name and keywords. An optional target price must be numeric.')
        max_dist = rule.get('max_distance_miles')
        max_dist_val = float(max_dist) if str(max_dist or '').strip() else None
        with self.lock:
            cur = self.db.execute(
                '''INSERT INTO watchlist (name, keywords, model_id, target_price, min_ram_gb, min_ssd_gb, conditions, retailers, max_distance_miles, scan_interval_seconds, enabled, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,1,?)''',
                (
                    name,
                    keywords,
                    str(rule.get('model_id') or '').strip()[:80],
                    str(target) if target is not None else '',
                    max(0, int(rule.get('min_ram_gb') or 0)),
                    max(0, int(rule.get('min_ssd_gb') or 0)),
                    str(rule.get('conditions') or '').strip()[:120],
                    str(rule.get('retailers') or '').strip()[:160],
                    max_dist_val,
                    max(120, int(rule.get('scan_interval_seconds') or 900)),
                    ts,
                ),
            )
            self.db.commit()
            return cur.lastrowid

    def toggle_watchlist(self, wid, enabled=None):
        with self.lock:
            row = self.db.execute('SELECT enabled FROM watchlist WHERE id=?', (int(wid),)).fetchone()
            if not row:
                return False
            new_val = (1 if enabled else 0) if enabled is not None else (0 if row[0] else 1)
            self.db.execute('UPDATE watchlist SET enabled=? WHERE id=?', (new_val, int(wid)))
            self.db.commit()
            return bool(new_val)

    def delete_watchlist(self, wid):
        with self.lock:
            cur = self.db.execute('DELETE FROM watchlist WHERE id=?', (int(wid),))
            self.db.commit()
            return cur.rowcount > 0

    def record_api_usage(self, source_type, calls=1, errors=0, items=0, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        day = datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y-%m-%d')
        with self.lock:
            self.db.execute(
                '''INSERT INTO api_usage (day, source_type, calls, errors, items, last_call_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(day, source_type) DO UPDATE SET
                   calls = calls + excluded.calls,
                   errors = errors + excluded.errors,
                   items = items + excluded.items,
                   last_call_at = MAX(last_call_at, excluded.last_call_at)''',
                (day, str(source_type), int(calls), int(errors), int(items), ts),
            )
            self.db.commit()

    def api_usage_summary(self, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        day = datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y-%m-%d')
        with self.lock:
            rows = self.db.execute(
                'SELECT source_type, calls, errors, items, last_call_at FROM api_usage WHERE day=?',
                (day,),
            ).fetchall()
        used = {r[0]: {'calls': r[1], 'errors': r[2], 'items': r[3], 'last_call_at': r[4]} for r in rows}
        out = []
        for stype, pol in sources.SOURCE_POLICIES.items():
            u = used.get(stype, {'calls': 0, 'errors': 0, 'items': 0, 'last_call_at': 0})
            lim = int(pol['daily_quota_limit'])
            out.append({
                'source_type': stype,
                'calls_today': u['calls'],
                'errors_today': u['errors'],
                'items_today': u['items'],
                'daily_quota_limit': lim,
                'quota_remaining': max(0, lim - u['calls']),
                'min_interval_seconds': pol['min_interval_seconds'],
                'retention_days': pol['retention_days'],
                'tos_note': pol['tos_note'],
                'last_call_utc': datetime.fromtimestamp(u['last_call_at'], tz=timezone.utc).strftime('%H:%M:%S') if u['last_call_at'] else '-',
            })
        return out

    def last_poll_time(self, sid):
        with self.lock:
            row = self.db.execute('SELECT v FROM scan_meta WHERE k=?', (f'last_poll:{sid}',)).fetchone()
        if not row:
            return None
        try:
            return int(row[0])
        except ValueError:
            return None

    def should_poll_source(self, sid, min_interval_seconds, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        lp = self.last_poll_time(sid)
        if lp is None:
            return True
        return (ts - lp) >= int(min_interval_seconds)

    def mark_source_polled(self, sid, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO scan_meta VALUES (?,?)', (f'last_poll:{sid}', str(ts)))
            self.db.commit()

    def add_research_benchmark(self, data, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        specs = str(data.get('specs') or '').strip()[:200]
        model_id = str(data.get('model_id') or '').strip()[:100]
        cond = str(data.get('condition') or '').strip().lower()
        avg_p = money(data.get('avg_price'))
        med_p = money(data.get('median_price')) if str(data.get('median_price') or '').strip() else None
        min_p = money(data.get('min_price')) if str(data.get('min_price') or '').strip() else None
        max_p = money(data.get('max_price')) if str(data.get('max_price') or '').strip() else None
        date_range = str(data.get('date_range') or '').strip()[:80]
        ev_src = str(data.get('evidence_source') or 'eBay Product Research (manual)').strip()[:120]
        n = max(1, int(data.get('sample_count') or 1))
        if not (model_id or specs) or cond not in ('new', 'open_box', 'refurbished', 'used_excellent', 'used_good', 'used_fair') or avg_p is None or not date_range or not ev_src:
            raise ValueError('Research benchmark requires specs/model, valid condition, avg_price, date_range, and evidence_source')
        if min_p and max_p and min_p > max_p:
            raise ValueError('min_price cannot exceed max_price')
        with self.lock:
            cur = self.db.execute(
                '''INSERT INTO research_benchmarks
                   (model_id, specs, condition, avg_price, median_price, min_price, max_price, sample_count, date_range, evidence_source, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                (model_id, specs, cond, str(avg_p), str(med_p) if med_p else None, str(min_p) if min_p else None, str(max_p) if max_p else None, n, date_range, ev_src, ts),
            )
            self.db.commit()
            return cur.lastrowid

    def list_research_benchmarks(self, limit=100):
        with self.lock:
            rows = self.db.execute(
                '''SELECT id, model_id, specs, condition, avg_price, median_price, min_price, max_price, sample_count, date_range, evidence_source, created_at
                   FROM research_benchmarks ORDER BY id DESC LIMIT ?''',
                (int(limit),),
            ).fetchall()
        return [
            {
                'id': r[0], 'model_id': r[1], 'specs': r[2], 'condition': r[3],
                'avg_price': r[4], 'median_price': r[5], 'min_price': r[6], 'max_price': r[7],
                'sample_count': r[8], 'date_range': r[9], 'evidence_source': r[10], 'created_at': r[11],
            }
            for r in rows
        ]

    def delete_research_benchmark(self, bid):
        with self.lock:
            cur = self.db.execute('DELETE FROM research_benchmarks WHERE id=?', (int(bid),))
            self.db.commit()
            return cur.rowcount > 0

    def add_feedback(self, deal_key, title, source, reason='false_positive', now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        with self.lock:
            cur = self.db.execute(
                'INSERT INTO feedback (deal_key, title, source, reason, created_at) VALUES (?,?,?,?,?)',
                (str(deal_key)[:120], str(title)[:240], str(source)[:80], str(reason)[:120], ts),
            )
            self.db.commit()
            return cur.lastrowid

    def feedback_summary(self, limit=25):
        with self.lock:
            total = self.db.execute('SELECT COUNT(*) FROM feedback').fetchone()[0]
            rows = self.db.execute(
                'SELECT id, deal_key, title, source, reason, created_at FROM feedback ORDER BY id DESC LIMIT ?',
                (int(limit),),
            ).fetchall()
        return {
            'total': total,
            'items': [{'id': r[0], 'deal_key': r[1], 'title': r[2], 'source': r[3], 'reason': r[4], 'ts': datetime.fromtimestamp(r[5], tz=timezone.utc).strftime('%m-%d %H:%M')} for r in rows],
        }

    def record_run_metrics(self, m, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        with self.lock:
            self.db.execute(
                '''INSERT INTO run_metrics (ts, mode, discovered, qualified, instant_sent, queued_digest, blocked_stale, errors, avg_latency_sec, verify_json, contrib_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    ts,
                    str(m.get('mode', 'LIVE')),
                    int(m.get('discovered', 0)),
                    int(m.get('qualified', 0)),
                    int(m.get('instant_sent', 0)),
                    int(m.get('queued_digest', 0)),
                    int(m.get('blocked_stale', 0)),
                    int(m.get('errors', 0)),
                    m.get('avg_latency_sec'),
                    json.dumps(m.get('verify_breakdown', {}), ensure_ascii=False),
                    json.dumps(m.get('source_contributions', {}), ensure_ascii=False),
                ),
            )
            self.db.execute('DELETE FROM run_metrics WHERE id NOT IN (SELECT id FROM run_metrics ORDER BY id DESC LIMIT 200)')
            self.db.commit()

    def metrics_summary(self, hours=24, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        cutoff = ts - int(hours) * 3600
        with self.lock:
            rows = self.db.execute(
                '''SELECT discovered, qualified, instant_sent, queued_digest, blocked_stale, errors, avg_latency_sec, verify_json, contrib_json
                   FROM run_metrics WHERE ts>=? ORDER BY id DESC''',
                (cutoff,),
            ).fetchall()
            fb_total = self.db.execute('SELECT COUNT(*) FROM feedback').fetchone()[0]
        if not rows:
            return {
                'runs_24h': 0, 'discovered_24h': 0, 'qualified_24h': 0, 'instant_24h': 0,
                'digest_24h': 0, 'blocked_24h': 0, 'errors_24h': 0, 'avg_latency_sec': None,
                'false_positives_total': fb_total, 'verify_breakdown': {}, 'source_contributions': {},
            }
        lat_vals = [r[6] for r in rows if r[6] is not None]
        v_tot = {}
        c_tot = {}
        for r in rows:
            try:
                for k, v in json.loads(r[7] or '{}').items():
                    v_tot[k] = v_tot.get(k, 0) + int(v)
                for src, cs in json.loads(r[8] or '{}').items():
                    cur = c_tot.setdefault(src, {'discovered': 0, 'qualified': 0, 'instant': 0, 'blocked': 0, 'errors': 0})
                    for k in cur:
                        cur[k] += int(cs.get(k, 0))
            except ValueError:
                pass
        return {
            'runs_24h': len(rows),
            'discovered_24h': sum(r[0] for r in rows),
            'qualified_24h': sum(r[1] for r in rows),
            'instant_24h': sum(r[2] for r in rows),
            'digest_24h': sum(r[3] for r in rows),
            'blocked_24h': sum(r[4] for r in rows),
            'errors_24h': sum(r[5] for r in rows),
            'avg_latency_sec': round(sum(lat_vals) / len(lat_vals), 1) if lat_vals else None,
            'false_positives_total': fb_total,
            'verify_breakdown': v_tot,
            'source_contributions': c_tot,
        }

    def add_dynamic_catalog(self, data, now_ts=None):
        import catalog as cat_mod
        ts = int(now_ts if now_ts is not None else time.time())
        cat_mod.compile_dynamic_entry(data)
        slug = str(data.get('slug') or '').strip()[:100]
        if not slug:
            raise ValueError('slug is required')
        with self.lock:
            cur = self.db.execute(
                '''INSERT INTO dynamic_catalog
                   (slug, category, release_date, required_keywords, forbidden_keywords, vram_gb, unified_mem_gb, memory_type, memory_bandwidth_gbs, architecture, frameworks, spec_source, default_max_price, enabled, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)
                   ON CONFLICT(slug) DO UPDATE SET
                   category=excluded.category, release_date=excluded.release_date,
                   required_keywords=excluded.required_keywords, forbidden_keywords=excluded.forbidden_keywords,
                   vram_gb=excluded.vram_gb, unified_mem_gb=excluded.unified_mem_gb,
                   memory_type=excluded.memory_type, memory_bandwidth_gbs=excluded.memory_bandwidth_gbs,
                   architecture=excluded.architecture, frameworks=excluded.frameworks,
                   spec_source=excluded.spec_source, default_max_price=excluded.default_max_price, enabled=1''',
                (
                    slug,
                    str(data.get('category') or 'general_tech').strip()[:40],
                    str(data.get('release_date') or '').strip()[:20],
                    str(data.get('required_keywords') or '').strip()[:300],
                    str(data.get('forbidden_keywords') or '').strip()[:300],
                    int(data['vram_gb']) if str(data.get('vram_gb') or '').strip() else None,
                    int(data['unified_mem_gb']) if str(data.get('unified_mem_gb') or '').strip() else None,
                    str(data.get('memory_type') or '').strip()[:80],
                    float(data['memory_bandwidth_gbs']) if str(data.get('memory_bandwidth_gbs') or '').strip() else None,
                    str(data.get('architecture') or '').strip()[:80],
                    str(data.get('frameworks') or '').strip()[:120],
                    str(data.get('spec_source') or '').strip()[:240],
                    str(data.get('default_max_price') or '').strip()[:20] or None,
                    ts,
                ),
            )
            self.db.commit()
            return cur.lastrowid

    def list_dynamic_catalog(self, enabled_only=False):
        q = '''SELECT id, slug, category, release_date, required_keywords, forbidden_keywords, vram_gb, unified_mem_gb,
                      memory_type, memory_bandwidth_gbs, architecture, frameworks, spec_source, default_max_price, enabled, created_at
               FROM dynamic_catalog'''
        if enabled_only:
            q += ' WHERE enabled=1'
        q += ' ORDER BY id DESC'
        with self.lock:
            rows = self.db.execute(q).fetchall()
        return [
            {
                'id': r[0], 'slug': r[1], 'category': r[2], 'release_date': r[3],
                'required_keywords': r[4], 'forbidden_keywords': r[5],
                'vram_gb': r[6], 'unified_mem_gb': r[7], 'memory_type': r[8],
                'memory_bandwidth_gbs': r[9], 'architecture': r[10], 'frameworks': r[11],
                'spec_source': r[12], 'default_max_price': r[13], 'enabled': bool(r[14]), 'created_at': r[15],
            }
            for r in rows
        ]

    def toggle_dynamic_catalog(self, did, enabled=None):
        with self.lock:
            row = self.db.execute('SELECT enabled FROM dynamic_catalog WHERE id=?', (int(did),)).fetchone()
            if not row:
                return False
            nv = (1 if enabled else 0) if enabled is not None else (0 if row[0] else 1)
            self.db.execute('UPDATE dynamic_catalog SET enabled=? WHERE id=?', (nv, int(did)))
            self.db.commit()
            return bool(nv)

    def delete_dynamic_catalog(self, did):
        with self.lock:
            cur = self.db.execute('DELETE FROM dynamic_catalog WHERE id=?', (int(did),))
            self.db.commit()
            return cur.rowcount > 0

    def list_homelab_budgets(self):
        with self.lock:
            rows = self.db.execute('SELECT slug, label, ideal_price, max_price, enabled FROM homelab_budgets ORDER BY slug').fetchall()
        return {r[0]: {'slug': r[0], 'label': r[1], 'ideal_price': r[2], 'max_price': r[3], 'enabled': bool(r[4])} for r in rows}

    def upsert_homelab_budget(self, slug, ideal_price, max_price, label=None, enabled=True):
        s = str(slug or '').strip()[:80]
        ip = money(ideal_price)
        mp = money(max_price)
        if not s or ip is None or mp is None or ip > mp:
            raise ValueError('Invalid budget parameters (ideal_price <= max_price required)')
        with self.lock:
            old = self.db.execute('SELECT label FROM homelab_budgets WHERE slug=?', (s,)).fetchone()
            use_lbl = str(label or (old[0] if old else s))[:120]
            self.db.execute(
                '''INSERT INTO homelab_budgets (slug, label, ideal_price, max_price, enabled) VALUES (?,?,?,?,?)
                   ON CONFLICT(slug) DO UPDATE SET label=excluded.label, ideal_price=excluded.ideal_price, max_price=excluded.max_price, enabled=excluded.enabled''',
                (s, use_lbl, str(ip), str(mp), 1 if enabled else 0),
            )
            self.db.commit()

    def add_manual_deal(self, data, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        title = str(data.get('title') or '').strip()[:240]
        url = str(data.get('url') or '').strip()
        if not title or not url_ok(url):
            raise ValueError('Manual deal requires title and valid HTTP(S) url')
        ptype = str(data.get('price_type') or 'fixed_price').strip()
        raw_p = str(data.get('price') or '').strip()
        if ptype == 'free' or raw_p in ('0', '0.0', '0.00', 'free', 'FREE'):
            p_str, ptype = '0.00', 'free'
        else:
            pm = money(raw_p)
            p_str = str(pm) if pm is not None else ''
        raw_s = str(data.get('shipping') or '').strip()
        sm = money(raw_s) if raw_s not in ('', '0', '0.0', '0.00') else (D('0.00') if raw_s in ('0', '0.0', '0.00') else None)
        with self.lock:
            cur = self.db.execute(
                '''INSERT INTO manual_deals (source_label, title, url, price, shipping, price_type, category, condition, pickup_city, notes, status, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?, 'pending', ?)''',
                (
                    str(data.get('source_label') or 'ManualLink').strip()[:60],
                    title, url, p_str, str(sm) if sm is not None else None,
                    ptype,
                    str(data.get('category') or 'budget_homelab').strip()[:40],
                    str(data.get('condition') or 'used_good').strip()[:40],
                    str(data.get('pickup_city') or '').strip()[:80],
                    str(data.get('notes') or '').strip()[:400],
                    ts,
                ),
            )
            self.db.commit()
            return cur.lastrowid

    def list_manual_deals(self, limit=30):
        with self.lock:
            rows = self.db.execute(
                '''SELECT id, source_label, title, url, price, shipping, price_type, category, condition, pickup_city, notes, status, created_at
                   FROM manual_deals ORDER BY id DESC LIMIT ?''',
                (int(limit),),
            ).fetchall()
        return [
            {
                'id': r[0], 'source_label': r[1], 'title': r[2], 'url': r[3], 'price': r[4], 'shipping': r[5],
                'price_type': r[6], 'category': r[7], 'condition': r[8], 'pickup_city': r[9], 'notes': r[10], 'status': r[11], 'created_at': r[12],
            }
            for r in rows
        ]

    def mark_manual_deals_processed(self, ids):
        if not ids:
            return
        with self.lock:
            self.db.executemany("UPDATE manual_deals SET status='processed' WHERE id=?", [(int(i),) for i in ids])
            self.db.commit()

    def enqueue_ingest_items(self, items, client_info='', verified_origin='', record_telemetry=True):
        """Insert normalized multi-channel items into ingest_events with fingerprint & message_id deduplication."""
        accepted_ids = []
        dups = 0
        now_ts = int(time.time())
        with self.lock:
            for it in items or []:
                if it.get('synthetic'):
                    continue
                msg_id = str(it.get('message_id') or '').strip()
                channel = it['channel']
                if msg_id and channel != 'email':
                    exists_msg = self.db.execute('SELECT id FROM ingest_events WHERE channel=? AND message_id=? LIMIT 1', (channel, msg_id)).fetchone()
                    if exists_msg:
                        dups += 1
                        continue
                origin = ''
                if verified_origin == 'imap' and channel == 'email':
                    origin = 'imap'
                elif verified_origin == 'device' and channel == 'android_notification' and it.get('app_package') in ingest.DEFAULT_ANDROID_APP_ALLOWLIST:
                    origin = 'device'
                cur = self.db.execute(
                    '''INSERT OR IGNORE INTO ingest_events
                       (fingerprint, message_id, item_id, channel, discovery_method, source_app, title, url, price, shipping, condition, price_type, evidence_type, category_hint, pickup_city, notes, event_ts, received_ts, ingested_at, latency_sec, status, verified_origin)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        it['fingerprint'], msg_id, it.get('item_id', ''), it['channel'], it.get('discovery_method', ''),
                        it.get('source_app', it['channel']), it['title'], it['url'], it.get('price', ''),
                        str(it['shipping']) if it.get('shipping') is not None else None,
                        it.get('condition', 'unknown'), it.get('price_type', 'fixed_price'),
                        it.get('evidence_type', 'promo_lead'), it.get('category_hint', ''),
                        it.get('pickup_city', ''), it.get('notes', ''),
                        int(it.get('event_ts') or now_ts), int(it.get('received_ts') or now_ts),
                        int(it.get('ingested_at') or now_ts), int(it.get('latency_sec') or 0), 'pending', origin,
                    ),
                )
                if cur.rowcount == 0:
                    dups += 1
                else:
                    accepted_ids.append(cur.lastrowid)
                if not record_telemetry:
                    continue
                self.db.execute(
                    '''INSERT INTO channel_telemetry (channel, label, last_active_at, last_client_info, total_received, valid_items, errors, last_error)
                       VALUES (?,?,?,?,1,?,0,'')
                       ON CONFLICT(channel) DO UPDATE SET
                         last_active_at=excluded.last_active_at,
                         last_client_info=CASE WHEN excluded.last_client_info!='' THEN excluded.last_client_info ELSE channel_telemetry.last_client_info END,
                         total_received=channel_telemetry.total_received+1,
                         valid_items=channel_telemetry.valid_items+excluded.valid_items''',
                    (channel, it.get('source_app', channel), now_ts, client_info[:120], 1 if cur.rowcount else 0),
                )
            self.db.commit()
        return {'accepted': len(accepted_ids), 'duplicates': dups, 'ids': accepted_ids}

    def list_ingest_events(self, status='', limit=40):
        q = '''SELECT id, fingerprint, message_id, item_id, channel, discovery_method, source_app, title, url, price, shipping, condition, price_type, evidence_type, category_hint, pickup_city, notes, event_ts, received_ts, ingested_at, latency_sec, status, verified_origin
               FROM ingest_events'''
        params = []
        if status:
            q += ' WHERE status=?'
            params.append(status)
        q += ' ORDER BY id ASC LIMIT ?' if status == 'pending' else ' ORDER BY id DESC LIMIT ?'
        params.append(int(limit))
        with self.lock:
            rows = self.db.execute(q, params).fetchall()
        keys = ('id', 'fingerprint', 'message_id', 'item_id', 'channel', 'discovery_method', 'source_app', 'title', 'url', 'price', 'shipping', 'condition', 'price_type', 'evidence_type', 'category_hint', 'pickup_city', 'notes', 'event_ts', 'received_ts', 'ingested_at', 'latency_sec', 'status', 'verified_origin')
        return [dict(zip(keys, r)) for r in rows]

    def mark_ingest_processed(self, ids, first_events=None):
        if not ids:
            return
        with self.lock:
            self.db.executemany("UPDATE ingest_events SET status='processed' WHERE id=?", [(int(i),) for i in ids])
            for channel, evidence in (first_events or {}).items():
                self.db.execute('INSERT OR IGNORE INTO scan_meta VALUES (?,?)', (f'first_business_event:{channel}', json.dumps(evidence, ensure_ascii=False)))
            self.db.commit()

    def update_channel_telemetry(self, channel, label='', received=0, valid=0, errors=0, last_error='', client_info=''):
        now_ts = int(time.time())
        with self.lock:
            self.db.execute(
                '''INSERT INTO channel_telemetry (channel, label, last_active_at, last_client_info, total_received, valid_items, errors, last_error)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(channel) DO UPDATE SET
                     label=CASE WHEN excluded.label!='' THEN excluded.label ELSE channel_telemetry.label END,
                     last_active_at=excluded.last_active_at,
                     last_client_info=CASE WHEN excluded.last_client_info!='' THEN excluded.last_client_info ELSE channel_telemetry.last_client_info END,
                     total_received=channel_telemetry.total_received+excluded.total_received,
                     valid_items=channel_telemetry.valid_items+excluded.valid_items,
                     errors=channel_telemetry.errors+excluded.errors,
                     last_error=excluded.last_error''',
                (channel, label[:80], now_ts, client_info[:120], int(received), int(valid), int(errors), str(last_error)[:180]),
            )
            self.db.commit()

    def get_meta(self, key, default=''):
        return self.get_scan_meta(key, default)

    def set_meta(self, key, value):
        return self.set_scan_meta(key, value)

    def save_market_sample(self, row):
        with self.lock:
            cur = self.db.execute(
                '''INSERT OR IGNORE INTO market_research_samples
                   (sample_hash, model_id, category, title, source, retailer, canonical_url, condition, price_type, price, shipping, total, per_stick_price, warranty_note, kit_variant, published_at, verified_at, observed_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    row['sample_hash'], row.get('model_id', ''), row.get('category', 'general_tech'),
                    row['title'], row['source'], row['retailer'], row['canonical_url'],
                    row.get('condition', 'unknown'), row.get('price_type', 'new_retail'),
                    row['price'], row.get('shipping', '0.00'), row['total'],
                    row.get('per_stick_price', ''), row.get('warranty_note', ''),
                    row.get('kit_variant', ''), int(row.get('published_at') or 0),
                    int(row.get('verified_at') or 0), int(row['observed_at']),
                ),
            )
            self.db.commit()
            return cur.rowcount > 0

    def market_research_summary(self, limit=30):
        with self.lock:
            total = self.db.execute('SELECT COUNT(*) FROM market_research_samples').fetchone()[0]
            distinct_items = self.db.execute('SELECT COUNT(DISTINCT canonical_url) FROM market_research_samples').fetchone()[0]
            distinct_sources = self.db.execute('SELECT COUNT(DISTINCT source) FROM market_research_samples').fetchone()[0]
            distinct_retailers = self.db.execute('SELECT COUNT(DISTINCT retailer) FROM market_research_samples').fetchone()[0]
            distinct_quotes = self.db.execute('SELECT COUNT(*) FROM (SELECT DISTINCT canonical_url, total FROM market_research_samples)').fetchone()[0]
            distinct_days = self.db.execute("SELECT COUNT(DISTINCT strftime('%Y-%m-%d', observed_at, 'unixepoch')) FROM market_research_samples").fetchone()[0]
            models = self.db.execute("SELECT COUNT(DISTINCT model_id) FROM market_research_samples WHERE model_id!=''").fetchone()[0]
            by_pt_rows = dict(self.db.execute('SELECT price_type, COUNT(*) FROM market_research_samples GROUP BY price_type').fetchall())
            by_pt = dict(self.db.execute('SELECT price_type, COUNT(DISTINCT canonical_url) FROM market_research_samples GROUP BY price_type').fetchall())
            by_cat = dict(self.db.execute('SELECT category, COUNT(DISTINCT canonical_url) FROM market_research_samples GROUP BY category').fetchall())
            by_src = dict(self.db.execute('SELECT source, COUNT(DISTINCT canonical_url) FROM market_research_samples GROUP BY source').fetchall())
            all_models = [r[0] for r in self.db.execute("SELECT DISTINCT model_id FROM market_research_samples WHERE model_id!=''").fetchall()]
            recent = self.db.execute(
                '''SELECT model_id, category, title, source, retailer, condition, price_type, total, per_stick_price, observed_at, canonical_url
                   FROM market_research_samples ORDER BY id DESC LIMIT ?''',
                (int(limit),),
            ).fetchall()
        active_targets = []
        for t in market_research.ACTIVE_RESEARCH_TARGETS:
            matched_m = [m for m in all_models if any(m.startswith(p) for p in t['model_prefixes'])]
            active_targets.append({
                'category': t['category'],
                'label': t['label'],
                'unique_items': by_cat.get(t['category'], 0),
                'matched_models': len(matched_m),
            })
        last_ts = int(self.get_scan_meta('last_market_research_ts', '0') or 0)
        try:
            last_probes = json.loads(self.get_scan_meta('last_active_research_probes', '[]') or '[]')
        except Exception:
            last_probes = []
        return {
            'total_samples': total,
            'distinct_items': distinct_items,
            'distinct_sources': distinct_sources,
            'distinct_retailers': distinct_retailers,
            'distinct_quotes': distinct_quotes,
            'distinct_days': distinct_days,
            'distinct_models': models,
            'by_price_type_rows': by_pt_rows,
            'by_price_type': by_pt,
            'by_category': by_cat,
            'by_source': by_src,
            'active_targets': active_targets,
            'last_active_probes': last_probes,
            'last_run_ts': last_ts,
            'recent': [
                {
                    'model_id': r[0], 'category': r[1], 'title': r[2], 'source': r[3], 'retailer': r[4],
                    'condition': r[5], 'price_type': r[6], 'total': r[7], 'per_stick_price': r[8],
                    'observed_at': r[9], 'url': r[10],
                }
                for r in recent
            ],
        }

    def list_category_settings(self):
        with self.lock:
            rows = self.db.execute(
                'SELECT category, label, enabled, priority, min_market_discount_pct, instant_discount_pct, notes FROM category_settings ORDER BY priority DESC, category ASC'
            ).fetchall()
        return [
            {
                'category': r[0], 'label': r[1], 'enabled': bool(r[2]), 'priority': int(r[3]),
                'min_market_discount_pct': float(r[4]), 'instant_discount_pct': float(r[5]), 'notes': r[6],
            }
            for r in rows
        ]

    def upsert_category_setting(self, data):
        cat = str(data.get('category') or '').strip()
        if cat not in ALL_CATEGORIES:
            raise ValueError(f'Unknown category: {cat}')
        en = 1 if str(data.get('enabled', 'true')).lower() in ('1', 'true', 'yes', 'on') else 0
        prio = max(0, min(100, int(data.get('priority', 50))))
        md = max(0.0, min(80.0, float(data.get('min_market_discount_pct', 15.0))))
        id_pct = max(0.0, min(80.0, float(data.get('instant_discount_pct', 22.0))))
        lbl = str(data.get('label') or cat).strip()[:80]
        notes = str(data.get('notes') or '').strip()[:200]
        with self.lock:
            self.db.execute(
                '''INSERT INTO category_settings (category, label, enabled, priority, min_market_discount_pct, instant_discount_pct, notes)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(category) DO UPDATE SET
                     label=CASE WHEN excluded.label!='' THEN excluded.label ELSE category_settings.label END,
                     enabled=excluded.enabled, priority=excluded.priority,
                     min_market_discount_pct=excluded.min_market_discount_pct,
                     instant_discount_pct=excluded.instant_discount_pct,
                     notes=CASE WHEN excluded.notes!='' THEN excluded.notes ELSE category_settings.notes END''',
                (cat, lbl, en, prio, md, id_pct, notes),
            )
            self.db.commit()
        return cat

    def create_or_rotate_device_key(self, device_id, label='', secret=None):
        import secrets as _sec
        did = re.sub(r'[^a-zA-Z0-9._-]', '', str(device_id or '').strip())[:48]
        if not did:
            raise ValueError('device_id required')
        new_secret = str(secret or _sec.token_hex(32)).strip()
        if len(new_secret) < 24:
            raise ValueError('device secret must be >= 24 chars')
        now_ts = int(time.time())
        lbl = str(label or did).strip()[:80]
        with self.lock:
            self.db.execute(
                '''INSERT INTO device_keys (device_id, label, secret, revoked, created_at, rotated_at, last_used_at)
                   VALUES (?,?,?,0,?,?,0)
                   ON CONFLICT(device_id) DO UPDATE SET
                     label=CASE WHEN excluded.label!='' THEN excluded.label ELSE device_keys.label END,
                     secret=excluded.secret, revoked=0, rotated_at=excluded.rotated_at''',
                (did, lbl, new_secret, now_ts, now_ts),
            )
            self.db.commit()
        return {'device_id': did, 'label': lbl, 'secret': new_secret, 'rotated_at': now_ts}

    def revoke_device_key(self, device_id):
        did = str(device_id or '').strip()
        with self.lock:
            cur = self.db.execute('UPDATE device_keys SET revoked=1 WHERE device_id=?', (did,))
            self.db.commit()
            return cur.rowcount > 0

    def get_active_device_secret(self, device_id):
        did = str(device_id or '').strip()
        if not did:
            return None
        with self.lock:
            row = self.db.execute('SELECT secret FROM device_keys WHERE device_id=? AND revoked=0', (did,)).fetchone()
        if row:
            return row[0]
        # Optional fallback to INGEST_DEVICE_KEYS env ("dev1:sec1,dev2:sec2")
        for pair in str(os.getenv('INGEST_DEVICE_KEYS', '')).split(','):
            if ':' in pair:
                k, v = pair.split(':', 1)
                if k.strip() == did and v.strip():
                    return v.strip()
        return None

    def touch_device_key(self, device_id):
        now_ts = int(time.time())
        with self.lock:
            self.db.execute('UPDATE device_keys SET last_used_at=? WHERE device_id=?', (now_ts, str(device_id or '').strip()))
            self.db.commit()

    def list_device_keys(self):
        with self.lock:
            rows = self.db.execute(
                'SELECT device_id, label, revoked, created_at, rotated_at, last_used_at FROM device_keys ORDER BY created_at DESC'
            ).fetchall()
        return [
            {'device_id': r[0], 'label': r[1], 'revoked': bool(r[2]), 'created_at': r[3], 'rotated_at': r[4], 'last_used_at': r[5]}
            for r in rows
        ]

    def list_channel_telemetry(self):
        with self.lock:
            rows = self.db.execute(
                'SELECT channel, label, last_active_at, last_client_info, total_received, valid_items, errors, last_error FROM channel_telemetry ORDER BY last_active_at DESC'
            ).fetchall()
        return [
            {
                'channel': r[0], 'label': r[1], 'last_active_at': r[2], 'last_client_info': r[3],
                'total_received': r[4], 'valid_items': r[5], 'errors': r[6], 'last_error': r[7],
                'last_active_str': datetime.fromtimestamp(r[2], tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC') if r[2] else '-',
            }
            for r in rows
        ]

    def get_scan_meta(self, key, default=''):
        with self.lock:
            row = self.db.execute('SELECT v FROM scan_meta WHERE k=?', (str(key),)).fetchone()
        return row[0] if row else default

    def set_scan_meta(self, key, val):
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO scan_meta VALUES (?,?)', (str(key), str(val)))
            self.db.commit()

    def list_page_watches(self, enabled_only=False):
        q = 'SELECT id, name, url, mode, selector, category, etag, last_modified, content_hash, last_price, stock_state, use_browser_worker, enabled, last_checked_at, last_note FROM page_watches'
        if enabled_only:
            q += ' WHERE enabled=1'
        q += ' ORDER BY id DESC'
        with self.lock:
            rows = self.db.execute(q).fetchall()
        keys = ('id', 'name', 'url', 'mode', 'selector', 'category', 'etag', 'last_modified', 'content_hash', 'last_price', 'stock_state', 'use_browser_worker', 'enabled', 'last_checked_at', 'last_note')
        out = []
        for r in rows:
            d = dict(zip(keys, r))
            d['enabled'] = bool(d['enabled'])
            d['use_browser_worker'] = bool(d['use_browser_worker'])
            out.append(d)
        return out

    def add_page_watch(self, data):
        name = str(data.get('name') or '').strip()[:120]
        url = str(data.get('url') or '').strip()
        if not name or not url_ok(url):
            raise ValueError('PageWatch requires name and valid HTTP(S) url')
        mode = str(data.get('mode') or 'auto').lower()
        if mode not in ('auto', 'json', 'regex', 'jsonld'):
            mode = 'auto'
        with self.lock:
            cur = self.db.execute(
                '''INSERT INTO page_watches (name, url, mode, selector, category, use_browser_worker, enabled)
                   VALUES (?,?,?,?,?,?,1)''',
                (name, url, mode, str(data.get('selector') or '')[:300], str(data.get('category') or 'general_tech')[:40], 1 if str(data.get('use_browser_worker', '')).lower() in ('1', 'true', 'yes', 'on') else 0),
            )
            self.db.commit()
            return cur.lastrowid

    def toggle_page_watch(self, wid):
        with self.lock:
            row = self.db.execute('SELECT enabled FROM page_watches WHERE id=?', (int(wid),)).fetchone()
            if not row:
                return None
            nv = 0 if row[0] else 1
            self.db.execute('UPDATE page_watches SET enabled=? WHERE id=?', (nv, int(wid)))
            self.db.commit()
            return bool(nv)

    def delete_page_watch(self, wid):
        with self.lock:
            cur = self.db.execute('DELETE FROM page_watches WHERE id=?', (int(wid),))
            self.db.commit()
            return cur.rowcount > 0

    def update_page_watch_state(self, wid, res, now_ts=None):
        ts = int(now_ts if now_ts is not None else time.time())
        with self.lock:
            self.db.execute(
                '''UPDATE page_watches SET etag=?, last_modified=?, content_hash=?, last_price=?, stock_state=?, last_checked_at=?, last_note=?
                   WHERE id=?''',
                (res.get('etag', ''), res.get('last_modified', ''), res.get('content_hash', ''), res.get('last_price', ''), res.get('stock_state', 'unknown'), ts, res.get('note', '')[:180], int(wid)),
            )
            self.db.commit()

    def price_curve(self, key_or_model, condition=None, days=90, now_ts=None):
        """Return chronological SQLite price curve + 30d/90d/min stats for Web UI SVG plotting."""
        ts = int(now_ts if now_ts is not None else time.time())
        cutoff90 = ts - int(days) * 86400
        cutoff30 = ts - 30 * 86400
        with self.lock:
            if condition:
                rows = self.db.execute(
                    '''SELECT observed_at, total, retailer, source, condition
                       FROM price_history WHERE (model_id=? OR canonical_url=?) AND condition=? AND observed_at>=?
                       ORDER BY observed_at ASC''',
                    (key_or_model, key_or_model, condition.lower(), cutoff90),
                ).fetchall()
            else:
                rows = self.db.execute(
                    '''SELECT observed_at, total, retailer, source, condition
                       FROM price_history WHERE (model_id=? OR canonical_url=?) AND observed_at>=?
                       ORDER BY observed_at ASC''',
                    (key_or_model, key_or_model, cutoff90),
                ).fetchall()
        pts, vals30, vals90 = [], [], []
        for obs_ts, tot_s, ret, src, cond in rows:
            try:
                v = float(tot_s)
            except (TypeError, ValueError):
                continue
            pts.append({'ts': obs_ts, 'day': datetime.fromtimestamp(obs_ts, tz=timezone.utc).strftime('%m-%d'), 'price': v, 'retailer': ret or src, 'condition': cond})
            vals90.append(v)
            if obs_ts >= cutoff30:
                vals30.append(v)
        return {
            'key': key_or_model,
            'points': pts[-120:],
            'n': len(pts),
            'min_price': min(vals90) if vals90 else None,
            'max_price': max(vals90) if vals90 else None,
            'med_30d': round(statistics.median(sorted(vals30)), 2) if len(vals30) >= 2 else None,
            'med_90d': round(statistics.median(sorted(vals90)), 2) if len(vals90) >= 2 else None,
        }

    def history_summary(self, limit=30):
        with self.lock:
            rows = self.db.execute(
                '''SELECT COALESCE(model_id, canonical_url) AS k, condition, total, observed_at
                   FROM price_history ORDER BY observed_at DESC LIMIT 2000'''
            ).fetchall()
        grouped = {}
        for k, cond, tot, ts in rows:
            try:
                val = D(str(tot))
            except decimal.InvalidOperation:
                continue
            bucket = grouped.setdefault((k, cond), {'vals': [], 'last': ts})
            bucket['vals'].append(val)
            if ts > bucket['last']:
                bucket['last'] = ts
        items = []
        for (k, cond), b in grouped.items():
            vals = sorted(b['vals'])
            items.append({
                'key': k[:90],
                'condition': cond,
                'n': len(vals),
                'min_price': f'{vals[0]:.2f}',
                'median_price': f'{statistics.median(vals):.2f}',
                'last_seen': datetime.fromtimestamp(b['last'], tz=timezone.utc).strftime('%Y-%m-%d %H:%M'),
                '_ts': b['last'],
            })
        items.sort(key=lambda x: (x['n'], x['_ts']), reverse=True)
        for it in items:
            it.pop('_ts', None)
        return items[:limit]

    def counts(self):
        with self.lock:
            ph = self.db.execute('SELECT COUNT(*) FROM price_history').fetchone()[0]
            sc = self.db.execute('SELECT COUNT(*) FROM sent').fetchone()[0]
            dp = self.db.execute('SELECT COUNT(*) FROM digest_queue WHERE sent_at IS NULL').fetchone()[0]
        return {'history_count': ph, 'sent_count': sc, 'digest_pending': dp}

    def save_scan_state(self, state):
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO scan_meta VALUES (?,?)', ('latest_state', json.dumps(state, ensure_ascii=False)))
            self.db.commit()

    def load_scan_state(self):
        with self.lock:
            row = self.db.execute('SELECT v FROM scan_meta WHERE k=?', ('latest_state',)).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None


def send(text):
    token = env('TELEGRAM_BOT_TOKEN')
    chat = env('TELEGRAM_CHAT_ID')
    if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
        raise FetchError('Invalid Telegram token format')
    result = request(
        'https://api.telegram.org/bot' + token + '/sendMessage',
        data={'chat_id': chat, 'text': text[:3900], 'link_preview_options': {'is_disabled': True}},
    )
    if not result.get('ok'):
        raise FetchError('Telegram rejected message')


def maybe_send_digest(cfg, ledger, dry=True, force=False, now_dt=None):
    tr = cfg.get('triage', {})
    if not tr.get('enabled') or not tr.get('digest_enabled', True):
        return 0
    dt = now_dt or datetime.now(timezone.utc)
    today = dt.strftime('%Y-%m-%d')
    if not force:
        if dt.hour != int(tr.get('digest_hour_utc', 2)) or ledger.last_digest_date() == today:
            return 0
    max_items = max(1, min(10, int(tr.get('digest_max_items', 10))))
    total_pending = ledger.counts().get('digest_pending', 0)
    items = ledger.pending_digest(max_items)
    if not items:
        return 0
    lines = [f'[每日优惠汇总 | {today} UTC | 队列共 {total_pending} 条，精选 Top {len(items)} 条（其余保留在 Web UI 与数据库）]']
    for i, it in enumerate(items, 1):
        sig = f" | {it['signal_summary']}" if it.get('signal_summary') else ''
        lines.append(f"{i}. [{it['source']}] {it['title'][:90]} | ${it['price']} ({it['condition']}) | {it['tier_label']}{sig}\n{it['url']}")
    text = '\n'.join(lines)
    if dry:
        print(text[:3900], flush=True)
        return len(items)
    buf = ''
    for line in lines:
        if len(buf) + len(line) + 1 > 3800:
            send(buf)
            buf = line
        else:
            buf = (buf + '\n' + line) if buf else line
    if buf:
        send(buf)
    ledger.mark_digest_sent([it['id'] for it in items], today, archive_rest=True)
    ledger.record_digest_pushes(items)
    return len(items)


def test_source_credentials(src, ledger=None):
    """Test API credentials / endpoint reachability for a configured source without leaking secrets."""
    stype = src.get('type', '')
    readiness = webui.env_readiness(src)
    if not readiness['ready']:
        return {'ok': False, 'status': 'missing_credentials', 'missing': readiness['missing'], 'message': '缺少环境变量: ' + ', '.join(readiness['missing'])}
    if not src.get('authorized', stype in ('pricebuddy',)):
        return {'ok': False, 'status': 'unauthorized', 'missing': [], 'message': '数据源尚未在配置中标记 authorized=true'}
    try:
        if stype == 'bestbuy':
            key = env('BESTBUY_API_KEY')
            zip_code = str(src.get('zip_code') or '').strip()
            if zip_code and re.fullmatch(r'[0-9]{5}', zip_code):
                dist = min(250, max(1, int(src.get('max_distance_miles') or 25)))
                obj = request(f'https://api.bestbuy.com/v1/stores(area({zip_code},{dist}))', {'apiKey': key, 'format': 'json', 'pageSize': 3})
                if ledger:
                    ledger.record_api_usage('bestbuy', calls=1)
                return {'ok': True, 'status': 'connected', 'message': f"Best Buy Stores API 正常（ZIP {zip_code} 命中 {len(obj.get('stores', []))} 家门店）"}
            obj = request('https://api.bestbuy.com/beta/products/openBox(categoryId=abcat0400000)', {'apiKey': key})
            if ledger:
                ledger.record_api_usage('bestbuy', calls=1)
            return {'ok': True, 'status': 'connected', 'message': f"Best Buy Open Box API 正常（返回 {len(obj.get('results', []))} 条样本）"}
        if stype == 'ebay':
            Ebay().access()
            if ledger:
                ledger.record_api_usage('ebay', calls=1)
            return {'ok': True, 'status': 'connected', 'message': 'eBay OAuth Token 获取成功'}
        if stype == 'woot':
            key = env('WOOT_API_KEY')
            request('https://developer.woot.com/feed/Electronics', headers={'x-api-key': key})
            if ledger:
                ledger.record_api_usage('woot', calls=1)
            return {'ok': True, 'status': 'connected', 'message': 'Woot Developer API 连接正常'}
        if stype == 'reddit':
            sources.RedditClient().access(env)
            if ledger:
                ledger.record_api_usage('reddit', calls=1)
            return {'ok': True, 'status': 'connected', 'message': 'Reddit OAuth Token 获取成功'}
        if stype == 'apple_refurbished':
            html_doc = fetch_text('https://www.apple.com/shop/refurbished/mac')
            ok = 'REFURB_GRID_BOOTSTRAP' in html_doc
            if ledger:
                ledger.record_api_usage('apple_refurbished', calls=1)
            return {'ok': ok, 'status': 'connected' if ok else 'parse_changed', 'message': 'Apple Refurbished 商店页面可正常解析' if ok else '未检测到 REFURB_GRID_BOOTSTRAP'}
        if stype == 'corsair_refurbished':
            html_doc = fetch_text(src.get('url', 'https://www.corsair.com/us/en/c/certified-refurbished'))
            ok = 'ItemList' in html_doc
            if ledger:
                ledger.record_api_usage('corsair_refurbished', calls=1)
            return {'ok': ok, 'status': 'connected' if ok else 'parse_changed', 'message': 'Corsair Refurbished JSON-LD 可正常解析' if ok else '未检测到 ItemList'}
        if stype == 'publicsurplus':
            region = str(src.get('region', 'all,or'))
            cid = str((src.get('catids') or ['1'])[0])
            html_doc = fetch_text(f'https://www.publicsurplus.com/sms/{region}/browse/cataucs?catid={cid}')
            ok = 'auction/view?auc=' in html_doc
            if ledger:
                ledger.record_api_usage('publicsurplus', calls=1)
            return {'ok': ok, 'status': 'connected' if ok else 'parse_changed', 'message': 'Public Surplus 俄勒冈拍卖列表可正常解析' if ok else '未解析到拍卖条目'}
        if stype == 'feed':
            request(src['url'], as_xml=True)
            if ledger:
                ledger.record_api_usage('feed', calls=1)
            return {'ok': True, 'status': 'connected', 'message': 'RSS/Atom Feed 请求并解析成功'}
        if stype == 'osu_surplus':
            xml_doc = fetch_text(src.get('url', 'https://events.oregonstate.edu/department/surplus_property/calendar/xml'))
            ok = '<rss' in xml_doc.lower() or '<feed' in xml_doc.lower() or '<item' in xml_doc.lower()
            if ledger:
                ledger.record_api_usage('osu_surplus', calls=1)
            return {'ok': ok, 'status': 'connected' if ok else 'parse_changed', 'message': 'OSU Surplus Corvallis 开放日活动 RSS 连接正常' if ok else 'XML 格式异常'}
        if stype == 'usedphotopro':
            h = fetch_text('https://usedphotopro.com/products/usedlenses/used-mirrorless-system-lenses')
            ok = 'product-item-link' in h
            return {'ok': ok, 'status': 'connected' if ok else 'parse_changed', 'message': 'UsedPhotoPro 二手相机/镜头目录可正常解析' if ok else '未检测到商品列表'}
        if stype == 'dellrefurbished':
            h = fetch_text('https://www.dellrefurbished.com/desktop-computers')
            ok = 'ItemList' in h
            return {'ok': ok, 'status': 'connected' if ok else 'parse_changed', 'message': 'Dell Refurbished 官方企业翻新 JSON-LD 可正常解析' if ok else '未检测到 ItemList'}
        if stype == 'reebelo':
            h = fetch_text('https://reebelo.com/collections/smartphones')
            ok = '__NEXT_DATA__' in h
            return {'ok': ok, 'status': 'connected' if ok else 'parse_changed', 'message': 'Reebelo 第三方认证翻新目录可正常解析' if ok else '未检测到 __NEXT_DATA__'}
        if stype == 'jawa':
            h = fetch_text('https://www.jawa.gg/shop/graphics-cards')
            ok = 'ItemList' in h
            return {'ok': ok, 'status': 'connected' if ok else 'parse_changed', 'message': 'Jawa.gg 二手显卡 JSON-LD 可正常解析' if ok else '未检测到 ItemList'}
        if stype == 'email_imap':
            res = email_collector.test_imap_connection(src, os.getenv)
            if ledger:
                ledger.update_channel_telemetry('email', label='IMAP', errors=0 if res['ok'] else 1, last_error=res.get('error', ''))
            return {'ok': res['ok'], 'status': 'connected' if res['ok'] else 'error', 'message': f"IMAP 连通成功（{res.get('folder')} 共 {res.get('messages')} 封）" if res['ok'] else res.get('error', 'IMAP 连接失败')}
        if stype == 'freshrss':
            if src.get('feed_url'):
                txt = _fetch_bytes(src['feed_url']).decode('utf-8', 'replace')
                items = freshrss_bridge.parse_freshrss_feed_xml(txt)
                return {'ok': True, 'status': 'connected', 'message': f'FreshRSS 订阅输出正常（读取 {len(items)} 条）'}
            items = freshrss_bridge.fetch_freshrss_greader_items(src, _fetch_bytes, os.getenv, limit=5)
            return {'ok': True, 'status': 'connected', 'message': f'FreshRSS Google Reader API 连接正常（读取 {len(items)} 条）'}
        if stype in ('sitemap', 'product_feed', 'searxng'):
            if src.get('url'):
                _fetch_bytes(src['url'])
            return {'ok': True, 'status': 'connected', 'message': f'{stype} 端点响应正常'}
        return {'ok': True, 'status': 'configured', 'message': '本地/自建源已配置'}
    except (FetchError, ValueError, OSError) as exc:
        if ledger:
            ledger.record_api_usage(stype, calls=1, errors=1)
        return {'ok': False, 'status': 'error', 'missing': [], 'message': f'测试失败: {exc}'}


def compute_effective_source_interval(src, watchlist_rules, ready_dict=None):
    """Compute differentiated poll interval per source driven by active Watchlist rules and official API caps."""
    stype = src.get('type', '')
    sname = (src.get('name') or stype).lower()
    pol = sources.SOURCE_POLICIES.get(stype, {})
    base_int = int(src.get('min_interval_seconds', pol.get('min_interval_seconds', 900)))
    is_auth_api = bool(src.get('authorized') and (ready_dict or {}).get('ready', False) and stype in ('bestbuy', 'ebay', 'woot', 'reddit'))
    floor = int(pol.get('authorized_min_interval_seconds', 120) if is_auth_api else pol.get('polite_min_interval_seconds', 300))

    matching_wl_ints = []
    for r in watchlist_rules or []:
        if not r.get('enabled', True):
            continue
        rets = [x.strip().lower() for x in str(r.get('retailers') or '').split(',') if x.strip()]
        applies = (not rets) or (stype in ('feed', 'reddit', 'pricebuddy'))
        if not applies:
            brand_tag = 'best buy' if stype == 'bestbuy' else ('apple' if 'apple' in stype else ('corsair' if 'corsair' in stype else stype))
            applies = any(rt in sname or rt in stype or rt in brand_tag or brand_tag in rt for rt in rets)
        if applies:
            matching_wl_ints.append(int(r.get('scan_interval_seconds') or base_int))

    if not matching_wl_ints:
        return max(floor, base_int)
    return max(floor, min(base_int, min(matching_wl_ints)))


def next_wakeup_seconds(cfg, ledger, now_ts=None):
    """Compute scheduler sleep timeout so fast Watchlist intervals wake up on time without busy-looping."""
    ts = int(now_ts if now_ts is not None else time.time())
    wl_rules = ledger.list_watchlist(enabled_only=True)
    base_loop = max(120, int(cfg.get('interval_seconds', 900)))
    waits = [base_loop]
    for idx, src in enumerate(cfg.get('sources', [])):
        if not src.get('enabled'):
            continue
        sid = webui.source_id(src, idx)
        ready = webui.env_readiness(src)
        eff = compute_effective_source_interval(src, wl_rules, ready_dict=ready)
        lp = ledger.last_poll_time(sid)
        rem = eff if lp is None else max(60, eff - max(0, ts - lp))
        waits.append(rem)
    return max(60, min(waits))


def _ingest_dict_to_deal(ir, sid='ingest'):
    """Convert normalized ingest dict (Email / Android / Visual / BrowserExt / FreshRSS / PageWatch / SearXNG) into standard Deal."""
    ch = ir.get('channel') or 'webhook'
    prefix = {
        'email': 'Email',
        'android_notification': 'Android',
        'visual': 'Visual',
        'page_change': 'PageWatch',
        'browser_ext': 'BrowserExt',
        'android_share': 'AndroidShare',
        'freshrss': 'FreshRSS',
    }.get(ch, 'Ingest')
    src_app = ir.get('source_app') or ch
    src = src_app if ':' in src_app else f'{prefix}:{src_app}'
    ptype = ir.get('price_type') or 'fixed_price'
    raw_p = str(ir.get('price') or '').strip()
    p_val = D('0.00') if ptype == 'free' else (money(raw_p) if raw_p else None)
    s_val = D(str(ir['shipping'])) if ir.get('shipping') is not None else None
    ev_type = ir.get('evidence_type') or 'promo_lead'
    basis_map = {
        'real_listing': '实采/直连商品页面数据（非成交价）',
        'auction_current_bid': '拍卖当前出价（非一口价，需临近截标确认）',
        'completed_sale': '成交记录参考',
        'search_lead': '搜索引擎线索（索引可能滞后，未验证库存）',
        'promo_lead': '多渠道采集线索（邮件/通知/视觉/订阅；需核实库存）',
    }
    d = Deal(
        source=src,
        id=str(ir.get('item_id') or ir.get('fingerprint') or ir.get('id') or ir['url'])[:120],
        title=ir['title'],
        url=ir['url'],
        price=p_val,
        condition=ir.get('condition') or 'unknown',
        shipping=s_val,
        basis=basis_map.get(ev_type, basis_map['promo_lead']),
        description=ir.get('notes', ''),
        retailer=src_app,
        persist_history=False,
        price_role='used_p2p' if ch in ('android_notification', 'android_share', 'visual', 'browser_ext') else 'promo_listing',
        published_at=ir.get('event_ts') or None,
    )
    if ir.get('category_hint'):
        d.category = ir['category_hint']
    d.price_type = ptype
    d.pickup_location = ir.get('pickup_city', '')
    d.discovery_method = ir.get('discovery_method', ch)
    d.evidence_type = ev_type
    d.received_at = ir.get('received_ts')
    d.ingested_at = ir.get('ingested_at')
    d.latency_sec = ir.get('latency_sec')
    d._sid = sid
    return d


BUSINESS_CHANNELS = {'email': 'Gmail IMAP', 'android_notification': 'Android 购物通知'}


def notify_first_business_events(ledger):
    for channel, label in BUSINESS_CHANNELS.items():
        key = f'first_business_event:{channel}'
        raw = ledger.get_scan_meta(key)
        if not raw:
            continue
        event = json.loads(raw)
        if event.get('confirmed_at'):
            continue
        valuation = event['valuation']
        valuation_label = '样本不足，待估值' if valuation == 'unvalued' else valuation
        dedup = {'duplicate': '已发现同一挂牌的去重记录', 'new': '暂未发现同一挂牌', 'unavailable': '缺少可用的商品链接'}[event['dedup']]
        send(f'ElectronicDealHunter 接入成功 · {label}\n已通过隐私过滤并识别商品类别 {event["category"]}。'
             f'\n估值：{valuation_label}。跨渠道去重：{dedup}。')
        event['confirmed_at'] = int(time.time())
        ledger.set_scan_meta(key, json.dumps(event, ensure_ascii=False))


def scan(cfg, ledger, ebay, dry=True, reddit=None, respect_intervals=False):
    reddit = reddit or sources.RedditClient()
    count = 0
    errors = 0
    blocked_stale = 0
    discovered_total = 0
    verify_breakdown = {}
    notify_latencies = []
    src_contrib = {}
    max_alerts = int(cfg.get('max_alerts', 15))
    dry_keys = set()
    non_restricted = []
    restricted_buffer = []
    report_candidates = []
    valcfg = cfg.get('valuation', {})
    valuator = Valuator(valcfg) if valcfg.get('enabled') else None
    if valuator and not dry and valcfg.get('allow_synthetic'):
        raise ValueError('synthetic valuation is dry-run only')

    now_ts = int(time.time())
    if valuator:
        valuator.reload_dynamic_catalog(ledger.list_dynamic_catalog(enabled_only=True))
    with ledger.lock:
        archive_prices = backfill.archive_price_windows(ledger.db, now_ts) if valuator else {}
    homelab_budgets = ledger.list_homelab_budgets()
    watchlist_rules = ledger.list_watchlist(enabled_only=True)

    # Consume pending manual link imports (Facebook Marketplace, Buy Nothing, Craigslist, Free Geek)
    processed_manual_ids = []
    for mr in ledger.list_manual_deals(limit=50):
        if mr['status'] != 'pending':
            continue
        p_val = D('0.00') if mr['price_type'] == 'free' else (money(mr['price']) if mr['price'] else None)
        s_val = D(str(mr['shipping'])) if mr['shipping'] is not None else None
        md = Deal(
            source=f"Manual:{mr['source_label']}",
            id=f"manual-{mr['id']}",
            title=mr['title'],
            url=mr['url'],
            price=p_val,
            condition=mr['condition'],
            shipping=s_val,
            basis='用户手工导入合规外部链接（Facebook/Buy Nothing/Craigslist/Free Geek）',
            description=mr['notes'],
            retailer=mr['source_label'],
            persist_history=False,
            price_role='used_p2p',
        )
        md.category = mr['category'] or 'budget_homelab'
        md.price_type = mr['price_type']
        md.pickup_location = mr['pickup_city']
        md._sid = 'manual_import'
        non_restricted.append(md)
        processed_manual_ids.append(mr['id'])
    if processed_manual_ids and not dry:
        ledger.mark_manual_deals_processed(processed_manual_ids)

    # Evaluate enabled light HTTP Page Change Watches (ETag / Last-Modified / JSON-LD / regex)
    bw_url = os.getenv('BROWSER_WORKER_URL', '').strip() or str(cfg.get('browser_worker_url') or '').strip()
    for pw in ledger.list_page_watches(enabled_only=True):
        pw_sid = f"page_watch:{pw['name']}"
        pw_rec = src_contrib.setdefault(pw_sid, {'discovered': 0, 'qualified': 0, 'instant': 0, 'blocked': 0, 'errors': 0})
        res_pw = page_monitor.check_page_watch(pw, fetch_raw, browser_worker_url=bw_url, now_ts=now_ts)
        if not dry:
            ledger.update_page_watch_state(pw['id'], res_pw, now_ts=now_ts)
        if not res_pw.get('ok'):
            errors += 1
            pw_rec['errors'] += 1
            continue
        for p_item in res_pw.get('items', []):
            dpw = _ingest_dict_to_deal(p_item, sid=pw_sid)
            dpw.persist_history = not dry
            non_restricted.append(dpw)
            discovered_total += 1
            pw_rec['discovered'] += 1

    for idx, s in enumerate(cfg['sources']):
        if not s.get('enabled'):
            continue
        if s.get('type') == 'manual' and not dry and not s.get('allow_live', False):
            continue
        kind = s['type']
        sid = webui.source_id(s, idx)
        ready = webui.env_readiness(s)
        if respect_intervals:
            eff_int = compute_effective_source_interval(s, watchlist_rules, ready_dict=ready)
            if not ledger.should_poll_source(sid, eff_int, now_ts=now_ts):
                continue
        src_items = 0
        c_rec = src_contrib.setdefault(sid, {'discovered': 0, 'qualified': 0, 'instant': 0, 'blocked': 0, 'errors': 0})
        try:
            if kind == 'bestbuy':
                stream = bestbuy(s)
            elif kind == 'ebay':
                stream = ebay.scan(s)
            elif kind == 'pricebuddy':
                stream = PriceBuddy(s).scan(s)
            elif kind == 'feed':
                stream = feed(s)
            elif kind == 'manual':
                stream = manual(s['path'])
            elif kind == 'json':
                stream = structured(s)
            elif kind == 'apple_refurbished':
                stream = sources.apple_refurbished(s, fetch_text, money, url_ok, Deal)
            elif kind == 'corsair_refurbished':
                stream = sources.corsair_refurbished(s, fetch_text, money, url_ok, Deal)
            elif kind == 'publicsurplus':
                stream = sources.publicsurplus_scan(s, fetch_text, money, url_ok, Deal)
            elif kind == 'osu_surplus':
                stream = sources.osu_surplus_calendar_scan(s, fetch_text, Deal)
            elif kind == 'usedphotopro':
                stream = sources.usedphotopro_scan(s, fetch_text, money, url_ok, Deal)
            elif kind == 'dellrefurbished':
                stream = sources.dellrefurbished_scan(s, fetch_text, money, url_ok, Deal)
            elif kind == 'reebelo':
                stream = sources.reebelo_scan(s, fetch_text, money, url_ok, Deal)
            elif kind == 'jawa':
                stream = sources.jawa_scan(s, fetch_text, money, url_ok, Deal)
            elif kind == 'email_imap':
                last_uid = int(ledger.get_scan_meta(f'email_uid_{sid}', '0') or 0)
                e_items, new_uid, e_stats = email_collector.poll_imap(s, os.getenv, last_uid=last_uid)
                ledger.update_channel_telemetry(
                    'email', label='IMAP',
                    received=e_stats.get('scanned_emails', 0), valid=len(e_items),
                    errors=e_stats.get('errors', 0), last_error=e_stats.get('error', ''),
                )
                if not dry:
                    ledger.enqueue_ingest_items(e_items, verified_origin='imap', record_telemetry=False)
                    if new_uid > last_uid:
                        ledger.set_scan_meta(f'email_uid_{sid}', str(new_uid))
                stream = (_ingest_dict_to_deal(it, sid=sid) for it in e_items) if dry else ()
            elif kind == 'freshrss':
                if s.get('feed_url'):
                    f_items = freshrss_bridge.parse_freshrss_feed_xml(_fetch_bytes(s['feed_url']).decode('utf-8', 'replace'))
                else:
                    f_items = freshrss_bridge.fetch_freshrss_greader_items(s, _fetch_bytes, os.getenv, limit=int(s.get('limit', 40)))
                def _freshrss_gen(items_list):
                    for fi in items_list:
                        title = fi['title']
                        link = fi['url']
                        if not url_ok(link):
                            continue
                        ep, es = ingest.extract_price_and_shipping(f"{title} {fi.get('description','')}")
                        if ep is None and not s.get('allow_unknown_price', False):
                            continue
                        fd = Deal(
                            'FreshRSS:' + fi.get('feed_title', 'Feed'), fi.get('id', link), title, link, ep,
                            shipping=es, basis='本地 FreshRSS 复用订阅；需核实库存与成色',
                            description=fi.get('description', ''), retailer=fi.get('feed_title', 'FreshRSS'),
                            ai_allowed=s.get('allow_ai') is True, persist_history=s.get('persist_history') is True,
                            published_at=fi.get('published_ts'),
                        )
                        fd.discovery_method = 'freshrss_bridge'
                        yield fd
                stream = _freshrss_gen(f_items)
            elif kind == 'sitemap':
                if not s.get('authorized', False):
                    raise FetchError('Sitemap source disabled pending authorization')
                since_ts = int(ledger.get_scan_meta(f'sitemap_ts_{sid}', '0') or 0)
                sm_urls = page_monitor.parse_sitemap_urls(fetch_text(s['url']), keywords=s.get('keywords'), since_ts=since_ts, max_urls=int(s.get('max_urls', 10)))
                def _sitemap_gen(urows):
                    for ur in urows:
                        page_html = fetch_text(ur['url'])
                        for jp in page_monitor.extract_jsonld_products(page_html, page_url=ur['url']):
                            if not jp['in_stock']:
                                continue
                            sd = Deal(
                                'Sitemap:' + s.get('name', 'site'), jp['sku'] or ur['url'], jp['title'], jp['url'], jp['price'],
                                condition=jp['condition'], basis='公开 Sitemap + Product/Offer JSON-LD 实采',
                                retailer=s.get('name', ''), persist_history=s.get('persist_history') is True,
                                price_role='regular_retail',
                            )
                            sd.discovery_method = 'auto_sitemap_jsonld'
                            sd.evidence_type = 'real_listing'
                            yield sd
                if not dry and sm_urls:
                    mx = max([u.get('lastmod_ts') or now_ts for u in sm_urls])
                    ledger.set_scan_meta(f'sitemap_ts_{sid}', str(mx))
                stream = _sitemap_gen(sm_urls)
            elif kind == 'product_feed':
                if not s.get('authorized', False):
                    raise FetchError('Product feed disabled pending authorization')
                pf_raw = _fetch_bytes(s['url']).decode('utf-8', 'replace')
                pf_rows = page_monitor.parse_structured_feed(pf_raw, fmt=s.get('format', 'auto'), source_name=s.get('name', 'ProductFeed'), default_price_role=s.get('price_role', 'regular_retail'))
                def _pf_gen(prows):
                    for pr in prows:
                        if not url_ok(pr['url']):
                            continue
                        pfd = Deal(
                            'ProductFeed:' + s.get('name', pr['retailer']), pr['id'], pr['title'], pr['url'], pr['price'],
                            condition=pr['condition'], shipping=pr['shipping'],
                            basis='授权商品数据 Feed（独立区分零售/促销/成交角色）',
                            retailer=pr['retailer'], persist_history=s.get('persist_history') is True,
                            price_role=pr['price_role'], official_msrp=pr['official_msrp'],
                        )
                        pfd.discovery_method = 'auto_product_feed'
                        pfd.evidence_type = 'real_listing'
                        yield pfd
                stream = _pf_gen(pf_rows)
            elif kind == 'searxng':
                sx_items = page_monitor.scan_searxng_leads(s, _fetch_bytes, now_ts=now_ts)
                stream = (_ingest_dict_to_deal(it, sid=sid) for it in sx_items)
            elif kind == 'woot':
                stream = sources.woot_api(s, request, env, money, url_ok, Deal)
            elif kind == 'reddit':
                stream = reddit.scan(s, request, env, money, url_ok, Deal)
            else:
                raise FetchError('Unsupported source')
            for d in stream:
                src_items += 1
                discovered_total += 1
                c_rec['discovered'] += 1
                if not getattr(d, '_sid', ''):
                    d._sid = sid
                if d.synthetic and not dry:
                    continue
                if not d.restricted:
                    if len(non_restricted) >= 10000:
                        raise FetchError('Candidate limit exceeded')
                    non_restricted.append(d)
                    continue
                # Buffer restricted API items (e.g. eBay Browse API) strictly in memory for single-platform
                # multi-seller valuation — ZERO SQLite persistence, ZERO HTML report output!
                d._allow_telegram = bool(s.get('allow_telegram', False))
                restricted_buffer.append(d)
                continue
            if kind == 'email_imap' and not e_stats['ok']:
                raise FetchError(e_stats['error'])
            if not dry or kind != 'manual':
                ledger.record_api_usage(kind, calls=1, items=src_items, now_ts=now_ts)
                ledger.mark_source_polled(sid, now_ts=now_ts)
                if int(ledger.get_scan_meta(f'src_fail_{sid}', '0') or 0) > 0:
                    ledger.set_scan_meta(f'src_fail_{sid}', '0')
        except (FetchError, KeyError, ValueError, TypeError, OSError, AttributeError) as exc:
            errors += 1
            c_rec['errors'] += 1
            err_msg = str(exc) if isinstance(exc, FetchError) else type(exc).__name__
            if not dry or kind != 'manual':
                ledger.record_api_usage(kind, calls=1, errors=1, items=src_items, now_ts=now_ts)
                fails = int(ledger.get_scan_meta(f'src_fail_{sid}', '0') or 0) + 1
                ledger.set_scan_meta(f'src_fail_{sid}', str(fails))
                is_auth_fail = any(t in err_msg.lower() for t in ('401', '403', 'unauthorized', 'invalid', 'token', 'login', 'credentials'))
                last_alert = int(ledger.get_scan_meta(f'src_alert_ts_{sid}', '0') or 0)
                if (fails >= 3 or is_auth_fail) and (now_ts - last_alert) >= 86400:
                    try:
                        send(f'[系统异常告警] 数据源 {sid} 连续失败 {fails} 次或授权失效 ({err_msg})。请检查凭证/上游状态；其余通道正常继续运行。')
                        ledger.set_scan_meta(f'src_alert_ts_{sid}', str(now_ts))
                    except Exception:
                        pass
            LOG.warning('Source %s failed: %s', kind, err_msg)

    queued_events = {}
    for event in ledger.list_ingest_events(status='pending', limit=60):
        sid = f"ingest_{event['channel']}"
        d_ing = _ingest_dict_to_deal(event, sid=sid)
        queued_events[id(d_ing)] = event
        non_restricted.append(d_ing)
        discovered_total += 1
        src_contrib.setdefault(sid, {'discovered': 0, 'qualified': 0, 'instant': 0, 'blocked': 0, 'errors': 0})['discovered'] += 1

    # Evaluate restricted API items strictly in memory (zero SQLite persistence per eBay/BestBuy API ToS!)
    if restricted_buffer:
        cat_settings_r = {c['category']: c for c in ledger.list_category_settings()}
        recent_sales = None
        api_key = os.getenv('COMPSNIPER_API_KEY') if not dry and (cfg.get('market_research') or {}).get('compsniper_recent_sales') else None

        def valid_sold_title(title, model):
            if valuator.match(title) != model or RISK.search(title):
                return False
            hardware = valuator.meta.get(model, {}).get('hardware') or {}
            return not (hardware.get('vram_gb') and sources.detect_gpu_traps(title))

        if valuator and api_key:
            recent_sales = backfill.RecentCompSniperSales(ledger, request, api_key, now_ts, valid_sold_title)
            src_contrib['compsniper_recent_sales'] = recent_sales.counts
        previous_sale_model = ledger.get_meta('last_compsniper_catalog_model') if recent_sales else None
        for d in restricted_buffer:
            if valuator and d.matched_model is None:
                d.matched_model = valuator.match_deal(d)
            enrich_deal_domain(d, valuator=valuator, homelab_budgets=homelab_budgets, cfg=cfg)
            if getattr(d, '_blocked_reason', ''):
                continue
            if valuator:
                d.valuation = valuator.evaluate_marketplace_listings(d, restricted_buffer, acquired_cost=d.acquired_cost)
                archive = archive_prices.get((d.matched_model, (d.condition or 'unknown').lower()))
                if archive:
                    d.valuation = {**(d.valuation or {'tier': 'unvalued'}), 'archive_item_prices': archive}
            d.watchlist_hits = match_watchlist(d, watchlist_rules)

        def valuation_priority(candidate):
            v = candidate.valuation or {}
            discount = v.get('marketplace_discount')
            discount = discount if discount is not None else D('-100')
            return discount >= 15, candidate.matched_model != previous_sale_model, discount, bool(getattr(candidate, 'watchlist_hits', None))

        for d in sorted(restricted_buffer, key=valuation_priority, reverse=True):
            if not qualifies(d, cfg):
                continue
            dsid = getattr(d, '_sid', d.source)
            if dsid in src_contrib:
                src_contrib[dsid]['qualified'] += 1
            if ledger.seen(d) or ledger.already_pushed_same_price(d) or d.key in dry_keys:
                continue
            if not dry and not getattr(d, '_allow_telegram', False):
                continue
            v = d.valuation or {}
            min_disc = D(str(cat_settings_r.get(d.category, {}).get('min_market_discount_pct', 15.0)))
            is_mkt_bargain = bool(
                v.get('tier') == 'marketplace_live_listing'
                and v.get('confidence') == 'medium'
                and v.get('marketplace_discount') is not None
                and v.get('marketplace_discount') >= min_disc
                and d.shipping is not None
            )
            is_outlier = bool(v.get('outlier_candidate') and d.shipping is not None)
            if recent_sales and d.source == 'eBay' and (is_mkt_bargain or is_outlier or d.watchlist_hits):
                try:
                    evidence = recent_sales.reference(d)
                except (FetchError, ValueError, TypeError, AttributeError, sqlite3.Error) as exc:
                    recent_sales.counts['errors'] += 1
                    LOG.warning('Recent completed price lookup failed: %s', type(exc).__name__)
                    evidence = None
                if evidence:
                    discount = evidence['conservative_discount']
                    median_price = evidence['median']
                    d.valuation = {**v, 'tier': 'completed_sales', 'tier_rank': 1, 'confidence': 'medium',
                                   'label': 'eBay 近期同规格已成交参考', 'sources': ['CompSniper'],
                                   'completed_sale_ref': median_price, 'market_ref': median_price,
                                   'market_discount': discount, 'conservative_discount': discount,
                                   'recent_sold_median': median_price, 'recent_sale_evidence': evidence,
                                   'market_range_low': evidence['lower'], 'market_range_high': evidence['upper'],
                                   'n': evidence['distinct_sellers'], 'outlier_candidate': False}
                    if is_mkt_bargain and discount < min_disc:
                        recent_sales.counts['blocked'] += 1
            d._instant_reason = instant_reason(d, cfg, now_ts=now_ts)
            if (d.valuation or {}).get('recent_sale_evidence') and (d.valuation['market_discount'] < min_disc) and d.category != 'budget_homelab':
                d._instant_reason = ''
            if not d._instant_reason:
                continue
            if count >= max_alerts:
                continue
            if dry:
                print(f'[{d.source}] matched (restricted content omitted)', flush=True)
                dry_keys.add(d.key)
            else:
                send(message(d))
                ledger.mark(d)
                ledger.record_push(d, delivery_type='instant', reason=d._instant_reason, now_ts=int(time.time()))
                if recent_sales and (d.valuation or {}).get('recent_sale_evidence'):
                    recent_sales.counts['instant'] += 1
            if dsid in src_contrib:
                src_contrib[dsid]['instant'] += 1
            count += 1

    # Match models and prepare live peer index BEFORE evaluating (strict self-exclusion!).
    in_scan_peers = {}
    first_events = {}
    round_listing_sources = {}
    if queued_events:
        for deal in non_restricted:
            k = listing_key(deal)
            if k:
                round_listing_sources.setdefault(k, set()).add(deal.source)
    for d in non_restricted:
        if valuator:
            d.matched_model = valuator.match_deal(d)
        if d.matched_model and d.price is not None and d.currency == 'USD' and not d.is_roundup and d.retailer:
            in_scan_peers.setdefault((d.matched_model, (d.condition or 'unknown').lower()), []).append({
                'canonical_url': canonical(d.url),
                'source': d.source,
                'retailer': d.retailer,
                'condition': (d.condition or 'unknown').lower(),
                'price': str(d.price),
                'total': str(d.total if d.total is not None else d.price),
                'observed_at': now_ts,
                'price_role': d.price_role,
                'price_type': market_research.normalize_price_type(d.price_role, deal=d),
            })

    # Evaluate tiers against prior DB history + research benchmarks + peers (NEVER self).
    candidates = []
    research_rows = ledger.list_research_benchmarks(100)
    if valuator:
        by_model, by_url = ledger.load_history_index(max_age_days=valuator.history_days, now_ts=now_ts)
        market_index = ledger.load_market_research_index(valuator.history_days, now_ts)
        peer_cutoff = now_ts - 72 * 3600
    for d in non_restricted:
        if valuator and (d.source == 'Authorized input' or d.independent or d.source.startswith(reporting.REPORTABLE_PREFIXES)):
            enrich_deal_domain(d, valuator=valuator, homelab_budgets=homelab_budgets, cfg=cfg)
            oh = ledger.obs_hash(d, now_ts)
            c_url = canonical(d.url)
            cond = (d.condition or 'unknown').lower()
            raw_hist = by_model.get((d.matched_model, cond), []) if d.matched_model else by_url.get(c_url, [])
            hist_rows = [r for r in raw_hist if r['obs_hash'] != oh]
            target_type = market_research.normalize_price_type(d.price_role, deal=d)
            compatible = market_research.compatible_price_types(target_type, cond)
            market_rows = [r for r in market_index.get((d.matched_model, cond), ()) if r['price_type'] in compatible]
            if market_rows:
                hist_rows = market_rows
            db_peers = [r for r in by_model.get((d.matched_model, cond), []) if r['observed_at'] >= peer_cutoff] if d.matched_model else []
            mem_peers = in_scan_peers.get((d.matched_model, cond), [])
            if market_rows:
                db_peers = [r for r in market_rows if r['observed_at'] >= peer_cutoff]
            mem_peers = [r for r in mem_peers if r['price_type'] in compatible]
            d.valuation = valuator.evaluate_tiers(d, history_rows=hist_rows, peer_rows=db_peers + mem_peers, research_rows=research_rows, acquired_cost=d.acquired_cost, now_ts=now_ts)
            # Cross-channel unified valuation: share in-memory eBay multi-seller listing benchmark
            # with non-eBay channels (Slickdeals, Facebook, Craigslist, AppleRefurb, Reebelo, Gmail, Android)
            if restricted_buffer and d.matched_model and d.valuation.get('tier') in ('unvalued', None):
                ml_cross = valuator.evaluate_marketplace_listings(d, restricted_buffer, acquired_cost=d.acquired_cost)
                if ml_cross and ml_cross.get('marketplace_listing_ref') is not None:
                    d.valuation = {**d.valuation, **ml_cross}
            d.valuation['archive_item_prices'] = archive_prices.get((d.matched_model, cond))
        else:
            enrich_deal_domain(d, valuator=valuator, homelab_budgets=homelab_budgets, cfg=cfg)
        d.watchlist_hits = match_watchlist(d, watchlist_rules)
        event = queued_events.get(id(d))
        if event and event['verified_origin'] and (d.matched_model or d.category != 'general_tech') and not d._blocked_reason and not RISK.search(d.title):
            host = (urllib.parse.urlsplit(d.url).hostname or '').lower()
            real_url = bool(host and not host.endswith('.invalid'))
            if d.price is not None or real_url:
                case = 'unavailable'
                if real_url:
                    key = listing_key(d)
                    case = 'duplicate' if ledger.seen(d) or len(round_listing_sources.get(key, ())) > 1 else 'new'
                first_events.setdefault(event['channel'], {
                    'id': event['id'], 'category': d.category,
                    'valuation': (d.valuation or {}).get('tier', 'unvalued'), 'dedup': case,
                })
        if not qualifies(d, cfg):
            continue
        dsid = getattr(d, '_sid', d.source)
        if dsid in src_contrib:
            src_contrib[dsid]['qualified'] += 1
        if cfg.get('report', {}).get('enabled') and (d.independent or d.source == 'Authorized input' or d.source.startswith(reporting.REPORTABLE_PREFIXES)) and len(report_candidates) < 10000:
            report_candidates.append(d)
        if ledger.seen(d) or ledger.already_pushed_same_price(d) or d.key in dry_keys:
            continue
        candidates.append(d)
        dry_keys.add(d.key)

    # Record Layer-1 discovery evidence & Layer-2 price history in 1 batch AFTER valuation completes (zero self-inclusion!).
    if not dry:
        ledger.record_discoveries_batch(non_restricted, now_ts=now_ts)
        ledger.record_observations_batch([(d, d.matched_model) for d in non_restricted], now_ts=now_ts)
        # Mirror eligible market-price observations into independent market_research_samples table (zero alerts!)
        if valuator:
            market_research.record_research_deals(non_restricted, ledger, valuator, now_ts=now_ts)

    def rank_key(d):
        v = d.valuation
        has_wl = bool(getattr(d, 'watchlist_hits', None))
        is_hl_hit = (d.category == 'budget_homelab' and (d.price_type == 'free' or (d.max_accept_price is not None and (d.acquired_cost or d.price) is not None and (d.acquired_cost or d.price) <= d.max_accept_price)))
        has_val = v is not None and v.get('tier') != 'unvalued'
        tier_score = -(v.get('tier_rank', 4) if v else 4)
        disc = d.discount if d.discount is not None else (v.get('msrp_discount') if v and v.get('msrp_discount') is not None else D('-Infinity'))
        return (has_wl, is_hl_hit, has_val, tier_score, disc)

    candidates = unique(sorted(candidates, key=rank_key, reverse=True))
    ranked_report = unique(sorted(report_candidates, key=rank_key, reverse=True))

    ai_cfg = cfg.get('ai', {})
    ai_budget = int(ai_cfg.get('max_per_scan', 5))
    queued_digest = 0
    verify_live = bool(cfg.get('verify_before_notify', True))
    for d in candidates:
        triage = classify_triage(d, cfg)
        if triage == 'suppressed':
            continue
        if triage == 'digest':
            v_lbl = (d.valuation or {}).get('label', 'Unvalued')
            if dry:
                print(f'[DIGEST] {d.source} | {d.title} | ${d.price}', flush=True)
            else:
                ledger.queue_digest(d, v_lbl, now_ts=now_ts)
                ledger.mark(d)
            queued_digest += 1
            continue
        if count >= max_alerts:
            continue
        dsid = getattr(d, '_sid', d.source)
        if not dry and verify_live and not d.synthetic:
            host_l = (urllib.parse.urlsplit(d.url).hostname or '').lower()
            if host_l and not (host_l in ('example.com', 'example.invalid') or host_l.endswith('.invalid')):
                d.verify_result = sources.verify_deal_live(d, verify_fetch_text)
                vst = d.verify_result.get('status', 'unverified')
                verify_breakdown[vst] = verify_breakdown.get(vst, 0) + 1
                if not d.verify_result.get('ok', True):
                    blocked_stale += 1
                    if dsid in src_contrib:
                        src_contrib[dsid]['blocked'] += 1
                    LOG.info('Blocked stale/invalid instant alert [%s]: %s', vst, d.title[:80])
                    ledger.mark(d)
                    continue
        try:
            ai_cd = int(ledger.get_scan_meta('ai_cooldown_until', '0') or 0)
            if not dry and ai_budget > 0 and ai_cfg.get('enabled') and ai_cfg.get('authorized') and d.ai_allowed and now_ts >= ai_cd:
                ai_budget -= 1
                try:
                    d.ai_result = ai_evaluate(d, ai_cfg, request, env)
                    ledger.record_api_usage('ai', calls=1, now_ts=now_ts)
                    if ledger.get_scan_meta('ai_degraded_reason', ''):
                        ledger.set_scan_meta('ai_degraded_reason', '')
                except (FetchError, ValueError, KeyError, TypeError, IndexError, OSError, AttributeError) as ai_exc:
                    ledger.record_api_usage('ai', calls=1, errors=1, now_ts=now_ts)
                    err_s = str(ai_exc)
                    if any(x in err_s.lower() for x in ('429', '500', '502', '503', 'quota', 'rate', 'limit', 'timeout')):
                        ledger.set_scan_meta('ai_cooldown_until', str(now_ts + 900))
                        ledger.set_scan_meta('ai_degraded_reason', f'Free AI degraded ({err_s[:80]}); deterministic fallback active')
                    LOG.warning('AI assessment unavailable (%s); continuing with deterministic rules only (no paid switch)', type(ai_exc).__name__)
            if dry:
                print(message(d), flush=True)
            else:
                d._instant_reason = instant_reason(d, cfg, now_ts=now_ts)
                send(message(d))
                ledger.mark(d)
                ledger.record_push(d, delivery_type='instant', reason=d._instant_reason, now_ts=int(time.time()))
                if d.published_at and 0 <= (int(time.time()) - d.published_at) <= 7 * 86400:
                    notify_latencies.append(int(time.time()) - d.published_at)
                else:
                    notify_latencies.append(max(1, int(time.time()) - now_ts))
            if dsid in src_contrib:
                src_contrib[dsid]['instant'] += 1
            count += 1
        except (FetchError, OSError, ValueError, TypeError, KeyError) as exc:
            errors += 1
            LOG.warning('Notification failed: %s', type(exc).__name__)

    if not dry:
        ledger.mark_ingest_processed([event['id'] for event in queued_events.values()], first_events)
        try:
            notify_first_business_events(ledger)
        except (FetchError, OSError, ValueError, TypeError, KeyError) as exc:
            errors += 1
            LOG.warning('First business event confirmation failed: %s', type(exc).__name__)
        try:
            maybe_send_digest(cfg, ledger, dry=False)
        except (FetchError, OSError, ValueError) as exc:
            errors += 1
            LOG.warning('Digest send failed: %s', type(exc).__name__)

    if cfg.get('report', {}).get('enabled'):
        try:
            write_report(cfg['report']['path'], ranked_report, errors, dry)
        except (OSError, ValueError, KeyError):
            errors += 1
            LOG.warning('Report write failed')

    ui_candidates = []
    for d in ranked_report[:80] if ranked_report else candidates[:80]:
        v = d.valuation or {}
        ai_note = '-'
        if d.ai_result:
            ai_note = d.ai_result.get('verdict', '-')
            if d.ai_result.get('detected_model'):
                ai_note += ' | ' + d.ai_result['detected_model']
            if d.ai_result.get('risks'):
                ai_note += ' | ' + '; '.join(r['code'] + ':' + r['evidence'] for r in d.ai_result['risks'])
        ui_candidates.append({
            'key': d.key,
            'model_id': d.matched_model,
            'title': d.title,
            'url': d.url,
            'source': d.source,
            'retailer': d.retailer,
            'category': d.category,
            'price_type': d.price_type,
            'completeness': d.completeness,
            'warranty_note': d.warranty_note,
            'condition': d.condition,
            'price': str(d.price) if d.price is not None else '-',
            'total': f'${d.total}' if d.total is not None else None,
            'acquired_cost': f'{d.acquired_cost:.2f}' if d.acquired_cost is not None else None,
            'cost_breakdown': d.cost_breakdown,
            'market_ref': f"{v['market_ref']:.2f}" if v.get('market_ref') is not None else None,
            'market_range': f"${v['market_range_low']:.2f}~${v['market_range_high']:.2f}" if v.get('market_range_low') is not None and v.get('market_range_high') is not None else None,
            'recent_sold': f"{v['recent_sold_median'] or v['recent_sold_avg']:.2f}" if (v.get('recent_sold_median') or v.get('recent_sold_avg')) else None,
            'hist_30d_ref': f"{v['hist_30d_ref']:.2f}" if v.get('hist_30d_ref') is not None else None,
            'hist_90d_ref': f"{v['hist_90d_ref']:.2f}" if v.get('hist_90d_ref') is not None else None,
            'hist_min_all': f"{v['hist_min_all']:.2f}" if v.get('hist_min_all') is not None else None,
            'archive_item_prices': v.get('archive_item_prices'),
            'official_msrp': f"{(v.get('official_msrp') or d.official_msrp):.2f}" if (v.get('official_msrp') or d.official_msrp) else None,
            'discount_vs_market': f"{v['discount_vs_market']:.1f}" if v.get('discount_vs_market') is not None else None,
            'savings_vs_market': f"{v['savings_vs_market']:.2f}" if v.get('savings_vs_market') is not None else None,
            'ideal_price': str(d.ideal_price) if d.ideal_price is not None else None,
            'max_accept_price': str(d.max_accept_price) if d.max_accept_price is not None else None,
            'valuation_meta': f"{v.get('confidence','-')} | n={v.get('n',0)} | {','.join(v.get('sources') or [])}" if v and v.get('tier') != 'unvalued' else 'unvalued',
            'hardware': d.hardware_info or v.get('hardware'),
            'pickup_location': d.pickup_location,
            'distance_miles': d.distance_miles,
            'tier_label': v.get('label', '市场参考价暂不可用'),
            'basis_detail': format_basis(d),
            'signals_line': _separated_signals_line(d),
            'watchlist_names': [w['name'] for w in getattr(d, 'watchlist_hits', [])],
            'verify_status': (d.verify_result or {}).get('status', ''),
            'verify_note': (d.verify_result or {}).get('note', ''),
            'promo_note': d.promo_note,
            'ai_note': ai_note,
            'price_role': d.price_role,
            'triage': classify_triage(d, cfg),
        })
    avg_lat = round(sum(notify_latencies) / len(notify_latencies), 1) if notify_latencies else None
    qual_total = len(ranked_report) if ranked_report else len(candidates)

    # Compute Per-Category Market Reference Coverage (all 11 categories, 3 unambiguous ratios, dynamic advantage hits,
    # auction opportunities separated from confirmed target hits, exclusion reasons & pending_review)
    cat_settings_map = {c['category']: c for c in ledger.list_category_settings()}
    cat_cov = {
        c: {
            'category': c, 'discovered': 0, 'unique_valid': 0, 'valued': 0, 'unvalued': 0,
            'tier1_completed': 0, 'tier2_history': 0, 'tier2_reliable': 0, 'tier3_peer': 0,
            'marketplace_eval_total': 0, 'marketplace_valued': 0, 'marketplace_listing_ref_pct': 0.0,
            'marketplace_completed_sale_count': 0,
            'hist_30d_avail': 0, 'hist_90d_avail': 0, 'target_hits': 0, 'potential_auction_hits': 0,
            'dynamic_advantage_hits': 0, 'watchlist_hits': 0, 'anomaly_candidates': 0, 'pending_review': 0,
            'confidence': {'high': 0, 'medium': 0, 'low': 0, 'unvalued': 0},
            'exclusion_reasons': {},
            'any_ref_pct': 0.0, 'reliable_market_ref_pct': 0.0, 'completed_sale_pct': 0.0,
            'market_ref_coverage_pct': 0.0, 'hist_30d_avail_pct': 0.0, 'hist_90d_avail_pct': 0.0,
        }
        for c in ALL_CATEGORIES
    }
    cov_pool = ranked_report if ranked_report else candidates
    valid_keys = {d.key for d in cov_pool}
    for d in non_restricted:
        c = d.category if d.category in cat_cov else 'general_tech'
        row = cat_cov[c]
        row['discovered'] += 1
        if d.key not in valid_keys:
            if getattr(d, '_blocked_reason', ''):
                reason = 'risk_or_trap_blocked'
            elif RISK.search(d.title) or RISK.search(d.condition) or RISK.search(d.description):
                reason = 'risk_keyword_blocked'
            elif d.category == 'budget_homelab' and d.price is not None and d.max_accept_price is not None and (d.acquired_cost or d.price) > d.max_accept_price:
                reason = 'price_over_cap'
                if (d.price or D('999')) <= D('50') and not d.matched_model:
                    row['pending_review'] += 1
            elif d.price is None:
                reason = 'missing_price'
            elif d.is_roundup:
                reason = 'roundup_post'
            else:
                reason = 'rule_unmatched_or_dup'
            row['exclusion_reasons'][reason] = row['exclusion_reasons'].get(reason, 0) + 1
    for d in cov_pool:
        c = d.category if d.category in cat_cov else 'general_tech'
        row = cat_cov[c]
        row['unique_valid'] += 1
        v = d.valuation or {}
        tier = v.get('tier', 'unvalued')
        conf = v.get('confidence', 'unvalued')
        has_any_ref = tier in ('completed_sales', 'observed_history', 'cross_retailer_live') and v.get('reference') is not None
        is_reliable_t2 = (
            tier == 'observed_history'
            and not v.get('promo_biased')
            and not v.get('single_source_bias')
            and conf in ('high', 'medium')
            and v.get('market_ref') is not None
        )
        if has_any_ref:
            row['valued'] += 1
        else:
            row['unvalued'] += 1
        if tier == 'completed_sales' and not v.get('account_orders_only'):
            row['tier1_completed'] += 1
        elif tier == 'observed_history':
            row['tier2_history'] += 1
            if is_reliable_t2:
                row['tier2_reliable'] += 1
        elif tier == 'cross_retailer_live' and v.get('source_count', 0) >= 2:
            row['tier3_peer'] += 1
        if v.get('hist_30d_ref') is not None:
            row['hist_30d_avail'] += 1
        if v.get('hist_90d_ref') is not None:
            row['hist_90d_avail'] += 1
        row['confidence'][conf if conf in row['confidence'] else 'unvalued'] += 1
        # Strictly separate confirmed budget_homelab fixed/free hits from auction current-bid potential opportunities!
        eff_p = d.acquired_cost if d.acquired_cost is not None else d.price
        is_hl_in_cap = (d.category == 'budget_homelab' and (d.price_type == 'free' or (d.max_accept_price is not None and eff_p is not None and eff_p <= d.max_accept_price)))
        if is_hl_in_cap and d.price_type == 'auction_current_bid':
            row['potential_auction_hits'] += 1
        elif is_hl_in_cap:
            row['target_hits'] += 1
        if d.watchlist_hits:
            row['watchlist_hits'] += 1
        if v.get('anomaly_signal'):
            row['anomaly_candidates'] += 1
        # Dynamic price-advantage hit tracking for categories without fixed target prices
        min_disc_pct = D(str(cat_settings_map.get(c, {}).get('min_market_discount_pct', 15.0)))
        dyn_disc, _ = reliable_discount(v)
        if dyn_disc is not None and dyn_disc >= min_disc_pct:
            row['dynamic_advantage_hits'] += 1
    # Aggregate in-memory restricted single-platform multi-seller coverage (counts only; ZERO eBay item persistence!)
    for d in restricted_buffer:
        if getattr(d, '_blocked_reason', '') or not d.matched_model:
            continue
        c = d.category if d.category in cat_cov else 'general_tech'
        cat_cov[c]['marketplace_eval_total'] += 1
        v = d.valuation or {}
        if v.get('marketplace_listing_ref') is not None:
            cat_cov[c]['marketplace_valued'] += 1
        if v.get('completed_sale_ref') is not None:
            cat_cov[c]['marketplace_completed_sale_count'] += 1
    for c, row in cat_cov.items():
        if row['marketplace_eval_total'] > 0:
            row['marketplace_listing_ref_pct'] = round(100.0 * row['marketplace_valued'] / row['marketplace_eval_total'], 1)
        uv = row['unique_valid']
        if uv > 0:
            row['any_ref_pct'] = round(100.0 * row['valued'] / uv, 1)
            row['live_listing_ref_pct'] = round(100.0 * row['tier3_peer'] / uv, 1)
            row['historical_ref_pct'] = round(100.0 * row['tier2_reliable'] / uv, 1)
            row['completed_sale_pct'] = round(100.0 * row['tier1_completed'] / uv, 1)
            row['reliable_market_ref_pct'] = round(100.0 * (row['tier1_completed'] + row['tier2_reliable']) / uv, 1)
            row['market_ref_coverage_pct'] = row['reliable_market_ref_pct']
            row['hist_30d_avail_pct'] = round(100.0 * row['hist_30d_avail'] / uv, 1)
            row['hist_90d_avail_pct'] = round(100.0 * row['hist_90d_avail'] / uv, 1)
        else:
            row['live_listing_ref_pct'] = 0.0
            row['historical_ref_pct'] = 0.0
    if not dry:
        ledger.record_run_metrics({
            'mode': 'LIVE',
            'discovered': discovered_total,
            'qualified': qual_total,
            'instant_sent': count,
            'queued_digest': queued_digest,
            'blocked_stale': blocked_stale,
            'errors': errors,
            'avg_latency_sec': avg_lat,
            'verify_breakdown': verify_breakdown,
            'source_contributions': src_contrib,
        }, now_ts=now_ts)
    ledger.save_scan_state({
        'last_scan': datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC'),
        'mode': 'DRY-RUN' if dry else 'LIVE',
        'discovered': discovered_total,
        'qualified': qual_total,
        'matched': count,
        'blocked_stale': blocked_stale,
        'queued_digest': queued_digest,
        'errors': errors,
        'avg_latency_sec': avg_lat,
        'verify_breakdown': verify_breakdown,
        'candidates': ui_candidates,
        'category_coverage': list(cat_cov.values()),
        'catalog_rules': len(valuator.catalog) if valuator else 0,
        'sales_records': sum(map(len, valuator.samples.values())) if valuator else 0,
    })

    LOG.info('Scan completed: %d discovered, %d instant, %d blocked, %d digest, %d errors', discovered_total, count, blocked_stale, queued_digest, errors)
    return errors


def load(path):
    cfg = json.loads(Path(path).read_text())
    if not isinstance(cfg.get('sources'), list) or not isinstance(cfg.get('rules'), list):
        raise ValueError('sources and rules must be arrays')
    for r in cfg['rules']:
        if not r.get('include'):
            raise ValueError('Rule must have include regex')
        for k in ('min_price', 'max_price', 'min_discount'):
            if k in r:
                if k == 'min_price' and str(r[k]) in ('0', '0.0', '0.00'):
                    continue
                if money(r[k]) is None or (k == 'min_discount' and D(str(r[k])) > 100):
                    raise ValueError('Invalid rule threshold: ' + k)
        for p in r['include'] + r.get('exclude', []):
            re.compile(p)
    if not 1 <= int(cfg.get('max_alerts', 15)) <= 100:
        raise ValueError('max_alerts must be 1..100')
    ai = cfg.get('ai', {})
    if not 0 <= int(ai.get('max_per_scan', 5)) <= 20:
        raise ValueError('AI max_per_scan must be 0..20')
    if ai.get('enabled') and (not ai.get('authorized') or not url_ok(ai.get('url')) or not ai.get('model')):
        raise ValueError('AI requires authorization, API base URL and model')
    for s in cfg['sources']:
        if s.get('type') == 'json' and not 1 <= int(s.get('max_age_hours', 24)) <= 168:
            raise ValueError('JSON max_age_hours must be 1..168')
    return cfg


def build_ui_state(cfg, ledger):
    snap = ledger.load_scan_state() or {}
    counts = ledger.counts()
    wl = ledger.list_watchlist(enabled_only=False)
    rb = ledger.list_research_benchmarks(50)
    dc = ledger.list_dynamic_catalog(enabled_only=False)
    hb = list(ledger.list_homelab_budgets().values())
    md = ledger.list_manual_deals(20)
    ing_ev = ledger.list_ingest_events(limit=30)
    ch_tel = ledger.list_channel_telemetry()
    pw_rows = ledger.list_page_watches(enabled_only=False)
    ops = ledger.metrics_summary(hours=24)
    fb = ledger.feedback_summary(15)
    hist_top = ledger.history_summary(30)
    first_curve = ledger.price_curve(hist_top[0]['key'], hist_top[0]['condition']) if hist_top else {'key': '', 'points': [], 'n': 0, 'min_price': None, 'max_price': None, 'med_30d': None, 'med_90d': None}
    sources_ui = []
    for idx, src in enumerate(cfg.get('sources', [])):
        ready = webui.env_readiness(src)
        stype = src.get('type')
        pol = sources.SOURCE_POLICIES.get(stype, {})
        eff_int = compute_effective_source_interval(src, wl, ready_dict=ready)
        item = {
            'id': webui.source_id(src, idx),
            'type': stype,
            'enabled': bool(src.get('enabled')),
            'authorized': bool(src.get('authorized', stype in ('manual', 'pricebuddy'))),
            'allow_ai': bool(src.get('allow_ai')),
            'persist_history': bool(src.get('persist_history')),
            'ready': ready['ready'],
            'missing': ready['missing'],
            'min_interval_seconds': src.get('min_interval_seconds', pol.get('min_interval_seconds', 900)),
            'effective_interval_seconds': eff_int,
            'approval_note': pol.get('approval_note', ''),
        }
        if stype == 'bestbuy':
            item['zip_code'] = src.get('zip_code', '')
            item['max_distance_miles'] = src.get('max_distance_miles', 25)
            item['store_ids'] = src.get('store_ids', [])
            item['pickup_only'] = bool(src.get('pickup_only', False))
        sources_ui.append(item)
    return {
        'meta': {
            'last_scan': snap.get('last_scan', 'pending'),
            'mode': snap.get('mode', 'STARTING'),
            'discovered': snap.get('discovered', 0),
            'qualified': snap.get('qualified', 0),
            'errors': snap.get('errors', 0),
            'blocked_stale': snap.get('blocked_stale', 0),
            'avg_latency_sec': snap.get('avg_latency_sec'),
            'verify_breakdown': snap.get('verify_breakdown', {}),
            'active_sources': sum(1 for s in sources_ui if s['enabled']),
            'history_count': counts['history_count'],
            'sent_count': counts['sent_count'],
            'digest_pending': counts['digest_pending'],
            'digest_max_items': int(cfg.get('triage', {}).get('digest_max_items', 10)),
            'watchlist_active': sum(1 for w in wl if w['enabled']),
            'research_count': len(rb),
            'dynamic_catalog_count': len(dc),
            'catalog_rules': snap.get('catalog_rules', 0),
            'sales_records': snap.get('sales_records', 0),
            'ai_model': cfg.get('ai', {}).get('model', 'off') if cfg.get('ai', {}).get('enabled') else 'off',
            'homelab_home_zip': cfg.get('homelab', {}).get('home_zip', '97330'),
            'homelab_max_miles': cfg.get('homelab', {}).get('max_pickup_miles', 90),
        },
        'ops_metrics': ops,
        'feedback': fb,
        'research_benchmarks': rb,
        'dynamic_catalog': dc,
        'homelab_budgets': hb,
        'manual_deals': md,
        'ingest_events': ing_ev,
        'first_business_events': {
            channel: json.loads(ledger.get_scan_meta(f'first_business_event:{channel}', '{}'))
            for channel in BUSINESS_CHANNELS
        },
        'channel_telemetry': ch_tel,
        'page_watches': pw_rows,
        'category_coverage': snap.get('category_coverage', []),
        'category_settings': ledger.list_category_settings(),
        'market_research': ledger.market_research_summary(30),
        'ai_degraded_reason': ledger.get_scan_meta('ai_degraded_reason', ''),
        'ingest_secret_set': bool(os.getenv('INGEST_SECRET')),
        'default_curve': first_curve,
        'sources': sources_ui,
        'watchlist': wl,
        'api_usage': ledger.api_usage_summary(),
        'digest_items': ledger.recent_digest_items(50),
        'candidates': snap.get('candidates', []),
        'history_summary': hist_top,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--config', default='config.json')
    ap.add_argument('--db', default='data/hunter.sqlite')
    ap.add_argument('--live', action='store_true')
    ap.add_argument('--serve', action='store_true')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('once')
    sub.add_parser('run')
    sub.add_parser('check')
    sub.add_parser('test-telegram')
    sub.add_parser('send-digest')
    sub.add_parser('market-research')
    imp = sub.add_parser('import-sales')
    imp.add_argument('file')
    a = sub.add_parser('attach')
    a.add_argument('product_id', type=int)
    a.add_argument('url')
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

    overrides_path = Path(args.db).parent / 'overrides.json'
    cfg = webui.apply_overrides(load(args.config), webui.load_overrides(overrides_path))

    if args.cmd == 'check':
        missing = []
        active = []
        secrets = {
            'bestbuy': ['BESTBUY_API_KEY'],
            'ebay': ['EBAY_CLIENT_ID', 'EBAY_CLIENT_SECRET'],
            'pricebuddy': ['PRICEBUDDY_TOKEN'],
            'woot': ['WOOT_API_KEY'],
            'reddit': ['REDDIT_CLIENT_ID', 'REDDIT_CLIENT_SECRET'],
        }
        for src in cfg['sources']:
            if not src.get('enabled'):
                continue
            kind = src['type']
            active.append(kind)
            if kind in ('bestbuy', 'ebay', 'json', 'feed', 'apple_refurbished', 'corsair_refurbished', 'publicsurplus', 'woot', 'reddit') and src.get('authorized') is not True:
                missing.append(kind + ': authorization')
            if kind == 'json' and src.get('independent_data') is not True:
                missing.append(kind + ': independent data permission')
            for key in secrets.get(kind, []):
                if not os.getenv(key):
                    missing.append(key)
            if kind == 'manual' and not Path(src['path']).is_file():
                missing.append('manual input file')
        if args.live:
            for key in ['TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID']:
                if not os.getenv(key):
                    missing.append(key)
            if cfg.get('ai', {}).get('enabled') and not os.getenv('DEAL_AI_KEY'):
                missing.append('DEAL_AI_KEY')
            if cfg.get('valuation', {}).get('allow_synthetic'):
                missing.append('synthetic valuation cannot run live')
        stats = None
        if cfg.get('valuation', {}).get('enabled'):
            v = Valuator(cfg['valuation'])
            stats = {
                'catalog_rules': len(v.catalog),
                'accepted_sale_records': sum(map(len, v.samples.values())),
                'groups_with_minimum_samples': sum(len(x) >= v.minimum for x in v.samples.values()),
            }
        print(json.dumps({'check': 'local configuration only; no network verification', 'active_sources': active, 'missing': missing, 'valuation': stats}, indent=2))
        return 0 if active and not missing else 2

    if args.cmd == 'import-sales':
        vcfg = cfg.get('valuation', {})
        res = sources.import_sales_file(args.file, vcfg.get('sales', 'inputs/sales.json'), Valuator, vcfg.get('catalog', 'inputs/catalog.example.json'))
        print(json.dumps(res))
        return 0

    if args.cmd == 'test-telegram':
        send('Electronic Deal Hunter: notification test (from live deployment)')
        return 0

    if args.cmd == 'attach':
        if not args.live:
            ap.error('attach requires --live; confirm this URL may be tracked under retailer terms')
        s = next(s for s in cfg['sources'] if s['type'] == 'pricebuddy')
        print(json.dumps(PriceBuddy(s).attach(args.product_id, args.url), ensure_ascii=False))
        return 0

    ledger = Ledger(args.db, history_retention_days=int(cfg.get('valuation', {}).get('history_retention_days', 180)))
    ebay = Ebay()
    reddit = sources.RedditClient()

    if args.cmd == 'send-digest':
        n = maybe_send_digest(cfg, ledger, dry=not args.live, force=True)
        print(json.dumps({'sent_digest_items': n, 'dry': not args.live}))
        return 0

    if args.cmd == 'market-research':
        val = Valuator(cfg['valuation']) if cfg.get('valuation', {}).get('enabled') else None
        if val:
            val.reload_dynamic_catalog(ledger.list_dynamic_catalog(enabled_only=True))
        res = market_research.run_market_research(cfg, ledger, val, force=True)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == 'once':
        if not any(s.get('enabled') for s in cfg['sources']):
            LOG.warning('No sources enabled. Edit config.json before starting.')
            return 2
        return int(bool(scan(cfg, ledger, ebay, not args.live, reddit=reddit)))

    wakeup = threading.Event()
    last_trigger = [0.0]
    manual_trigger = [True]

    def trigger_scan():
        now_m = time.monotonic()
        if now_m - last_trigger[0] < 10.0:
            return False
        last_trigger[0] = now_m
        manual_trigger[0] = True
        wakeup.set()
        return True

    def test_source_by_id(sid):
        cur_cfg = webui.apply_overrides(load(args.config), webui.load_overrides(overrides_path))
        for idx, src in enumerate(cur_cfg.get('sources', [])):
            if webui.source_id(src, idx) == sid:
                return test_source_credentials(src, ledger=ledger)
        return {'ok': False, 'status': 'not_found', 'missing': [], 'message': f'未找到数据源: {sid}'}

    def visual_analyze_handler(data):
        cur_cfg = webui.apply_overrides(load(args.config), webui.load_overrides(overrides_path))
        res = visual_collector.analyze_image(
            data.get('image_b64', ''),
            cur_cfg.get('ai', {}),
            request,
            os.getenv,
            source_label=str(data.get('source_label') or 'Visual:Upload'),
            source_url=str(data.get('source_url') or ''),
            category_hint=str(data.get('category') or ''),
            notes=str(data.get('notes') or ''),
            ocr_text=str(data.get('ocr_text') or ''),
        )
        if res.get('ok') and res.get('items'):
            enq = ledger.enqueue_ingest_items(res['items'], client_info=str(data.get('source_label') or 'webui_visual'))
            res['enqueued'] = enq
            ledger.update_channel_telemetry('visual', label=res.get('model_used', 'visual'), received=len(res['items']), valid=enq['accepted'])
        elif not res.get('ok'):
            ledger.update_channel_telemetry('visual', label='visual', errors=1, last_error=res.get('error', ''))
        return res

    research_lock = threading.Lock()

    def run_mr(cur_cfg, force=False):
        if not cur_cfg.get('valuation', {}).get('enabled'):
            return {'skipped': True, 'reason': 'valuation_disabled'}
        if not research_lock.acquire(blocking=False):
            return {'skipped': True, 'reason': 'already_running'}
        try:
            val = Valuator(cur_cfg['valuation'])
            val.reload_dynamic_catalog(ledger.list_dynamic_catalog(enabled_only=True))
            if cur_cfg.get('market_research', {}).get('backfill_open_archives'):
                now_ts = int(time.time())
                last = int(ledger.get_meta('last_open_retail_archive_attempt') or 0)
                if now_ts - last >= 86400:
                    ledger.set_meta('last_open_retail_archive_attempt', now_ts)
                    try:
                        with backfill.BackfillStore(args.db, cur_cfg['valuation']['catalog'], cur_cfg['valuation'].get('sales')) as archive:
                            result = backfill.backfill_techfuelhq(archive)
                        errors = sum('error' in stats for stats in result['files'].values())
                        LOG.info('Retail archive: %d new observations, %d files unavailable', result['inserted'], errors)
                    except (OSError, ValueError, sqlite3.Error) as exc:
                        LOG.warning('Retail archive failed: %s', type(exc).__name__)
            # Automatic scheduled incremental free-API research (API.SH & CompSniper, quota-guarded, once/24h)
            now_ts = int(time.time())
            last_auto = int(ledger.get_meta('last_auto_api_backfill_ts') or 0)
            if now_ts - last_auto >= 86400 and (os.getenv('APISH_API_KEY') or os.getenv('COMPSNIPER_API_KEY')):
                ledger.set_meta('last_auto_api_backfill_ts', now_ts)
                try:
                    with backfill.BackfillStore(args.db, cur_cfg['valuation']['catalog'], cur_cfg['valuation'].get('sales')) as bf_store:
                        if os.getenv('APISH_API_KEY'):
                            ap_r = backfill.backfill_apish_pcpartpicker(bf_store, os.getenv('APISH_API_KEY'), max_parts=3, authorized_retention=True)
                            LOG.info('Auto API.SH refresh: %d new points (%d credits)', ap_r.get('inserted', 0), ap_r.get('credits_used', 0))
                        if os.getenv('COMPSNIPER_API_KEY'):
                            # Reserve 15+ calls below 90/mo cap for real-time bargain verification
                            cs_st = bf_store.quota.status('compsniper')
                            if cs_st['calls_used'] < 75:
                                cs_r = backfill.backfill_compsniper(bf_store, os.getenv('COMPSNIPER_API_KEY'), queries=backfill.PRIORITY_BACKFILL_QUERIES[:1], limit=60, authorized_retention=True)
                                LOG.info('Auto CompSniper refresh: %d new sold rows (%d calls)', cs_r.get('inserted', 0), cs_r.get('calls_made', 0))
                except (OSError, ValueError, sqlite3.Error) as exc:
                    LOG.warning('Auto API research failed: %s', type(exc).__name__)
            return market_research.run_market_research(cur_cfg, ledger, val, force=force)
        finally:
            research_lock.release()

    def run_mr_now():
        cur_cfg = webui.apply_overrides(load(args.config), webui.load_overrides(overrides_path))
        return run_mr(cur_cfg, force=True)

    def run_scheduled_research(cur_cfg):
        try:
            research = run_mr(cur_cfg)
            if not research.get('skipped'):
                LOG.info('Market research: %d new authorized observations', research.get('saved_new', 0) + sum(p['saved_new'] for p in research.get('active_probes', [])))
        except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error) as exc:
            LOG.warning('Market research failed: %s', type(exc).__name__)

    srv_cfg = cfg.get('server', {})
    if args.serve or srv_cfg.get('enabled'):
        host = srv_cfg.get('host', '0.0.0.0')
        port = int(srv_cfg.get('port', 8087))
        webui.start_server(
            host,
            port,
            lambda: build_ui_state(webui.apply_overrides(load(args.config), webui.load_overrides(overrides_path)), ledger),
            overrides_path,
            trigger_scan,
            ledger=ledger,
            test_source_fn=test_source_by_id,
            visual_fn=visual_analyze_handler,
            market_research_fn=run_mr_now,
        )
        LOG.info('Private Web UI listening on %s:%d', host, port)

    while True:
        cfg = webui.apply_overrides(load(args.config), webui.load_overrides(overrides_path))
        force_now = manual_trigger[0]
        manual_trigger[0] = False
        if any(s.get('enabled') for s in cfg['sources']):
            with research_lock:
                scan(cfg, ledger, ebay, not args.live, reddit=reddit, respect_intervals=not force_now)
            mr = cfg.get('market_research') or {}
            last_mr = int(ledger.get_meta('last_market_research_ts') or 0)
            if args.live and mr.get('enabled') and not research_lock.locked() and time.time() - last_mr >= int(mr.get('interval_seconds', 21600)):
                threading.Thread(target=run_scheduled_research, args=(cfg,), daemon=True, name='market-research').start()
        else:
            LOG.warning('No sources enabled; waiting for dynamic enable.')
        wait_secs = next_wakeup_seconds(cfg, ledger)
        wakeup.wait(timeout=wait_secs)
        wakeup.clear()


if __name__ == '__main__':
    sys.exit(main())
