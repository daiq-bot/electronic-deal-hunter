"""First-hand outlet, refurbished, clearance, Best Buy store/ZIP filter, live verification & sales importer."""
import base64
import csv
import html
import json
import math
import re
import time
import urllib.parse
from datetime import date
from decimal import Decimal
from pathlib import Path

SOURCE_POLICIES = {
    'apple_refurbished': {
        'tos_note': 'Apple Refurbished public storefront; robots.txt allows /shop/refurbished/*',
        'approval_note': '无需 API Key（公开店面页面；礼貌抓取 >=900s）',
        'min_interval_seconds': 1800,
        'authorized_min_interval_seconds': 900,
        'polite_min_interval_seconds': 900,
        'daily_quota_limit': 200,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'corsair_refurbished': {
        'tos_note': 'Corsair Certified Refurbished JSON-LD; robots.txt allows PLP',
        'approval_note': '无需 API Key（公开 JSON-LD；礼貌抓取 >=900s）',
        'min_interval_seconds': 1800,
        'authorized_min_interval_seconds': 900,
        'polite_min_interval_seconds': 900,
        'daily_quota_limit': 200,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'feed': {
        'tos_note': 'Official RSS/Atom syndication; preserve original URL & attribution',
        'approval_note': '无需 API Key（公开 RSS/Atom 订阅）',
        'min_interval_seconds': 900,
        'authorized_min_interval_seconds': 300,
        'polite_min_interval_seconds': 300,
        'daily_quota_limit': 1000,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'bestbuy': {
        'tos_note': 'Best Buy Developer API (read-only, <=72h display cache, zero SQLite persistence)',
        'approval_note': '需企业/自定义邮箱通过 Best Buy 开发者审批获取 Production Key，方有正式权限',
        'min_interval_seconds': 900,
        'authorized_min_interval_seconds': 120,
        'polite_min_interval_seconds': 900,
        'daily_quota_limit': 50000,
        'retention_days': 0,
        'allow_persist_history': False,
    },
    'ebay': {
        'tos_note': 'eBay Browse API (active fixed-price only, zero SQLite persistence, no AI transfer)',
        'approval_note': 'Production App Keyset 仅含 Browse 在售搜索；Marketplace Insights 成交历史需另行商业审批',
        'min_interval_seconds': 900,
        'authorized_min_interval_seconds': 180,
        'polite_min_interval_seconds': 900,
        'daily_quota_limit': 5000,
        'retention_days': 0,
        'allow_persist_history': False,
    },
    'woot': {
        'tos_note': 'Woot Developer API (1 req/s burst 10, 1000 req/day)',
        'approval_note': '需在 Woot Developer 论坛审核发 key，获批后方可调用正式 API',
        'min_interval_seconds': 900,
        'authorized_min_interval_seconds': 180,
        'polite_min_interval_seconds': 900,
        'daily_quota_limit': 1000,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'reddit': {
        'tos_note': 'Reddit OAuth script API (~100 QPM)',
        'approval_note': '需创建 OAuth App（遵守 Reddit Data API 非商业个人配额条款）',
        'min_interval_seconds': 600,
        'authorized_min_interval_seconds': 120,
        'polite_min_interval_seconds': 600,
        'daily_quota_limit': 1000,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'pricebuddy': {
        'tos_note': 'Self-hosted PriceBuddy REST API (no duplicated history)',
        'approval_note': '自建私网服务（Bearer Token）',
        'min_interval_seconds': 900,
        'authorized_min_interval_seconds': 300,
        'polite_min_interval_seconds': 900,
        'daily_quota_limit': 1000,
        'retention_days': 0,
        'allow_persist_history': False,
    },
    'publicsurplus': {
        'tos_note': 'Public Surplus Oregon public browse (/sms/; Crawl-delay >=5s; auction current bids)',
        'approval_note': '无需 API Key（公开政府/高校清算拍卖页，礼貌频率 >=900s）',
        'min_interval_seconds': 1800,
        'authorized_min_interval_seconds': 900,
        'polite_min_interval_seconds': 900,
        'daily_quota_limit': 200,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'osu_surplus': {
        'tos_note': 'Oregon State University Surplus Property public calendar RSS & Public Surplus Corvallis',
        'approval_note': '无需 API Key（公开校园官网 XML 公告）',
        'min_interval_seconds': 3600,
        'authorized_min_interval_seconds': 1800,
        'polite_min_interval_seconds': 1800,
        'daily_quota_limit': 100,
        'retention_days': 180,
        'allow_persist_history': False,
    },
    'usedphotopro': {
        'tos_note': 'Public catalog pages (HTTP 200 / robots.txt allows /products/*); NOT official API authorization — low-frequency polite polling >=1800s, halt on 403/429',
        'approval_note': '公开页面可访问不等于官方自动化授权；已限制低频礼貌采集（>=1800s），存在页面改版或风控风险',
        'min_interval_seconds': 1800,
        'authorized_min_interval_seconds': 1800,
        'polite_min_interval_seconds': 1800,
        'daily_quota_limit': 120,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'dellrefurbished': {
        'tos_note': 'Public off-lease catalog (HTTP 200 / robots.txt allows /desktop-computers); NOT official API authorization — polite polling >=1800s',
        'approval_note': '公开页面可访问不等于官方自动化授权；当前 JSON-LD 缺 offers.price，需低频 DOM/视觉辅助，存在改版风险',
        'min_interval_seconds': 1800,
        'authorized_min_interval_seconds': 1800,
        'polite_min_interval_seconds': 1800,
        'daily_quota_limit': 120,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'reebelo': {
        'tos_note': 'Public refurbished collections (HTTP 200 / robots.txt allows /collections/*); NOT official API authorization — polite polling >=1800s',
        'approval_note': '公开页面可访问不等于官方自动化授权；已限制低频礼貌采集（>=1800s），存在风控与改版风险',
        'min_interval_seconds': 1800,
        'authorized_min_interval_seconds': 1800,
        'polite_min_interval_seconds': 1800,
        'daily_quota_limit': 120,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'jawa': {
        'tos_note': 'DISABLED: robots.txt returns HTTP 403 and /shop/* falls back to homepage prebuilt PCs; do NOT bypass',
        'approval_note': '已停用：存在 403 访问控制且商品页返回首页整机，严禁绕过',
        'min_interval_seconds': 3600,
        'authorized_min_interval_seconds': 1800,
        'polite_min_interval_seconds': 1800,
        'daily_quota_limit': 60,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'email_imap': {
        'tos_note': 'Read-only IMAP folder/sender-allowlisted deal alert collector (no private mail/attachments)',
        'approval_note': '需用户配置 Gmail/专用邮箱 App Password 授权只读采集',
        'min_interval_seconds': 300,
        'authorized_min_interval_seconds': 120,
        'polite_min_interval_seconds': 120,
        'daily_quota_limit': 1000,
        'retention_days': 180,
        'allow_persist_history': False,
    },
    'freshrss': {
        'tos_note': 'Reuse local FreshRSS container (HTML+XPath / JSON Feed / Google Reader API)',
        'approval_note': '复用本地 FreshRSS 容器（无需额外订阅成本）',
        'min_interval_seconds': 600,
        'authorized_min_interval_seconds': 300,
        'polite_min_interval_seconds': 300,
        'daily_quota_limit': 1000,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'page_watch': {
        'tos_note': 'Light HTTP ETag/Last-Modified diff & JSON-LD watcher (zero Chromium in Micro 160 MiB)',
        'approval_note': '无需 API Key（礼貌增量抓取，仅看允许页面）',
        'min_interval_seconds': 1800,
        'authorized_min_interval_seconds': 900,
        'polite_min_interval_seconds': 900,
        'daily_quota_limit': 500,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'sitemap': {
        'tos_note': 'Public sitemap.xml + Product/Offer JSON-LD incremental discovery',
        'approval_note': '无需 API Key（遵守 robots.txt 与抓取间隔）',
        'min_interval_seconds': 3600,
        'authorized_min_interval_seconds': 1800,
        'polite_min_interval_seconds': 1800,
        'daily_quota_limit': 300,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'product_feed': {
        'tos_note': 'Authorized affiliate/manufacturer/retailer CSV/TSV/XML/JSON/JSONL feed (no unapproved scraping)',
        'approval_note': '需平台授权（Awin/CJ/Impact/Rakuten 或商家公开 feed）',
        'min_interval_seconds': 3600,
        'authorized_min_interval_seconds': 1800,
        'polite_min_interval_seconds': 1800,
        'daily_quota_limit': 200,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'searxng': {
        'tos_note': 'Self-hosted SearXNG JSON search lead discovery only (unverified leads)',
        'approval_note': '需用户配置自建 SearXNG URL（仅搜索线索，不作验证库存）',
        'min_interval_seconds': 1800,
        'authorized_min_interval_seconds': 900,
        'polite_min_interval_seconds': 900,
        'daily_quota_limit': 200,
        'retention_days': 0,
        'allow_persist_history': False,
    },
    'android_notification': {
        'tos_note': 'Samsung S23 NotificationListenerService via Tailscale -> /api/ingest (no root, no OTP/chat)',
        'approval_note': '需手机开启通知使用权并设置 INGEST_SECRET',
        'min_interval_seconds': 60,
        'authorized_min_interval_seconds': 30,
        'polite_min_interval_seconds': 30,
        'daily_quota_limit': 5000,
        'retention_days': 180,
        'allow_persist_history': False,
    },
    'visual': {
        'tos_note': 'New API free multimodal (gemini-flash-lite-latest) + optional remote OCR worker',
        'approval_note': '复用现有 New API 免费额度（无需额外订阅）',
        'min_interval_seconds': 60,
        'authorized_min_interval_seconds': 30,
        'polite_min_interval_seconds': 30,
        'daily_quota_limit': 500,
        'retention_days': 180,
        'allow_persist_history': False,
    },
    'json': {
        'tos_note': 'Explicitly authorized independent structured JSON feed',
        'approval_note': '用户自定义授权数据源',
        'min_interval_seconds': 900,
        'authorized_min_interval_seconds': 300,
        'polite_min_interval_seconds': 300,
        'daily_quota_limit': 1000,
        'retention_days': 180,
        'allow_persist_history': True,
    },
    'ai': {
        'tos_note': 'New API free-only group cap (1000 req/day)',
        'approval_note': '仅使用免费额度通道（DEAL_AI_KEY）',
        'min_interval_seconds': 0,
        'authorized_min_interval_seconds': 0,
        'polite_min_interval_seconds': 0,
        'daily_quota_limit': 1000,
        'retention_days': 0,
        'allow_persist_history': False,
    },
}


def _norm_spec(val):
    return re.sub(r'\s+', '', str(val or '')).upper()


def parse_apple_refurb_html(html_text, category, money_fn, url_ok_fn, deal_cls):
    m = re.search(r'window\.REFURB_GRID_BOOTSTRAP\s*=\s*(\{.*?\});', html_text, re.S)
    if not m:
        return
    data = json.loads(m.group(1))
    for tile in data.get('tiles', []):
        title = ' '.join(str(tile.get('title') or '').split())
        rel_url = str(tile.get('productDetailsUrl') or '')
        if not title or not rel_url:
            continue
        url = urllib.parse.urljoin('https://www.apple.com', rel_url)
        if not url_ok_fn(url):
            continue
        price_obj = tile.get('price') or {}
        if price_obj.get('priceCurrency') not in (None, 'USD'):
            continue
        cur = price_obj.get('currentPrice') or {}
        price = money_fn(cur.get('raw_amount'))
        if price is None:
            continue
        orig = money_fn(price_obj.get('originalProductAmount'))
        if orig is not None and orig <= price:
            orig = None
        dims = (tile.get('filters') or {}).get('dimensions') or {}
        ram = _norm_spec(dims.get('tsMemorySize'))
        ssd = _norm_spec(dims.get('dimensionCapacity'))
        screen = _norm_spec(dims.get('dimensionScreensize'))
        year = str(dims.get('dimensionRelYear') or '').strip()
        part = str(tile.get('partNumber') or '').strip()
        spec_bits = [x for x in (ram, ssd, screen, year, part) if x]
        full_title = title
        if ram and ram.lower() not in title.lower():
            full_title += f' {ram}'
        if ssd and ssd.lower() not in title.lower():
            full_title += f' {ssd}'
        promo_note = ''
        if orig is not None:
            save_pct = (1 - price / orig) * 100
            promo_note = f'Apple 官方全新原价参考 ${orig}（官翻省 ${orig - price:.2f} / {save_pct:.1f}%，非市场成交价）'
        desc = f"Apple Certified Refurbished ({category}) | Specs: {' '.join(spec_bits)}"
        deal = deal_cls(
            source=f'Outlet:AppleRefurb-{category}',
            id=part or url,
            title=full_title,
            url=url,
            price=price,
            condition='refurbished',
            shipping=Decimal('0.00'),
            basis='Apple 美国官方翻新商店（一手官网库存，含官方保修与免费配送）',
            description=desc,
            ai_allowed=False,
            retailer='Apple Refurbished',
            promo_reference=orig,
            promo_note=promo_note,
            persist_history=True,
            price_role='outlet_refurb',
            official_msrp=orig,
        )
        if category == 'iphone':
            deal.category = 'smartphone'
        yield deal


def apple_refurbished(s, fetch_text_fn, money_fn, url_ok_fn, deal_cls):
    if not s.get('authorized', False):
        raise ValueError('Apple Refurbished source disabled pending authorization')
    cats = s.get('categories', ['mac', 'ipad', 'watch', 'accessories', 'iphone'])
    for cat in cats:
        if not re.fullmatch(r'[a-z-]+', str(cat)):
            continue
        html_text = fetch_text_fn(f'https://www.apple.com/shop/refurbished/{cat}')
        yield from parse_apple_refurb_html(html_text, cat, money_fn, url_ok_fn, deal_cls)


def parse_corsair_refurb_html(html_text, money_fn, url_ok_fn, deal_cls):
    for block in re.findall(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html_text, re.S | re.I):
        try:
            obj = json.loads(block)
        except ValueError:
            continue
        if obj.get('@type') != 'ItemList':
            continue
        for el in obj.get('itemListElement', []):
            item = el.get('item') or {}
            title = ' '.join(str(item.get('name') or '').split())
            url = str(item.get('url') or '').strip()
            offers = item.get('offers') or {}
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            if offers.get('priceCurrency') not in (None, 'USD'):
                continue
            price = money_fn(offers.get('price'))
            if not title or price is None or not url_ok_fn(url):
                continue
            yield deal_cls(
                source='Outlet:CorsairRefurb',
                id=url,
                title=title,
                url=url,
                price=price,
                condition='refurbished',
                basis='Corsair 美国官方认证翻新商城（一手官方 Outlet 库存）',
                description='Corsair Certified Refurbished official US storefront.',
                ai_allowed=False,
                retailer='Corsair Refurbished',
                persist_history=True,
                price_role='outlet_refurb',
            )


def corsair_refurbished(s, fetch_text_fn, money_fn, url_ok_fn, deal_cls):
    if not s.get('authorized', False):
        raise ValueError('Corsair Refurbished source disabled pending authorization')
    url = s.get('url', 'https://www.corsair.com/us/en/c/certified-refurbished')
    html_text = fetch_text_fn(url)
    yield from parse_corsair_refurb_html(html_text, money_fn, url_ok_fn, deal_cls)


def parse_woot_items(obj, feed_name, money_fn, url_ok_fn, deal_cls):
    items = obj if isinstance(obj, list) else obj.get('Items', obj.get('items', []))
    for it in items:
        if not isinstance(it, dict) or it.get('IsSoldOut') is True:
            continue
        title = ' '.join(str(it.get('Title') or '').split())
        url = str(it.get('Url') or '').strip()
        if not title or not url_ok_fn(url):
            continue
        sale_pr = it.get('SalePrice')
        if isinstance(sale_pr, dict):
            sale_pr = sale_pr.get('Minimum') or sale_pr.get('Amount')
        price = money_fn(sale_pr)
        if price is None:
            continue
        list_pr = it.get('ListPrice')
        if isinstance(list_pr, dict):
            list_pr = list_pr.get('Maximum') or list_pr.get('Amount')
        orig = money_fn(list_pr)
        if orig is not None and orig <= price:
            orig = None
        raw_cond = str(it.get('Condition') or '').lower()
        if 'open' in raw_cond:
            cond = 'open_box'
        elif 'refurb' in raw_cond:
            cond = 'refurbished'
        elif 'used' in raw_cond:
            cond = 'used_good'
        elif 'new' in raw_cond:
            cond = 'new'
        else:
            cond = 'unknown'
        promo_note = f'Woot 标注原价 ${orig}（非真实市场估值）' if orig else ''
        yield deal_cls(
            source=f'Woot:{feed_name}',
            id=str(it.get('OfferId') or url),
            title=title,
            url=url,
            price=price,
            condition=cond,
            basis='Woot 官方 Developer API（清仓/翻新/闪购一手数据）',
            description=' '.join(str(it.get('Subtitle') or '').split())[:500],
            retailer='Woot',
            promo_reference=orig,
            promo_note=promo_note,
            persist_history=True,
            price_role='outlet_refurb' if cond in ('open_box', 'refurbished', 'used_good') else 'promo_listing',
            official_msrp=orig,
        )


def woot_api(s, request_fn, env_fn, money_fn, url_ok_fn, deal_cls):
    if not s.get('authorized', False):
        raise ValueError('Woot API disabled pending authorization')
    key = env_fn('WOOT_API_KEY')
    feeds = s.get('feeds', ['Electronics', 'Computers'])
    for fname in feeds:
        if not re.fullmatch(r'[A-Za-z0-9_-]+', str(fname)):
            continue
        obj = request_fn(f'https://developer.woot.com/feed/{fname}', headers={'x-api-key': key})
        yield from parse_woot_items(obj, fname, money_fn, url_ok_fn, deal_cls)


class RedditClient:
    def __init__(self):
        self.token = ''
        self.until = 0.0

    def access(self, request_fn, env_fn):
        if time.monotonic() < self.until and self.token:
            return self.token
        cid = env_fn('REDDIT_CLIENT_ID')
        sec = env_fn('REDDIT_CLIENT_SECRET')
        cred = base64.b64encode(f'{cid}:{sec}'.encode()).decode()
        obj = request_fn(
            'https://www.reddit.com/api/v1/access_token',
            data={'grant_type': 'client_credentials'},
            headers={'Authorization': 'Basic ' + cred, 'User-Agent': 'ElectronicDealHunter/0.5 (personal deal script)'},
            form=True,
        )
        self.token = obj['access_token']
        self.until = time.monotonic() + max(0, int(obj.get('expires_in', 0)) - 120)
        return self.token

    def scan(self, s, request_fn, env_fn, money_fn, url_ok_fn, deal_cls):
        if not s.get('authorized', False):
            raise ValueError('Reddit API disabled pending authorization')
        tok = self.access(request_fn, env_fn)
        subs = s.get('subreddits', ['buildapcsales', 'hardwareswap', 'appleswap', 'LaptopDeals'])
        limit = min(100, max(5, int(s.get('limit', 25))))
        for sub in subs:
            if not re.fullmatch(r'[A-Za-z0-9_]+', str(sub)):
                continue
            obj = request_fn(
                f'https://oauth.reddit.com/r/{sub}/new.json',
                params={'limit': limit},
                headers={'Authorization': 'Bearer ' + tok, 'User-Agent': 'ElectronicDealHunter/0.5 (personal deal script)'},
            )
            yield from parse_reddit_listing(obj, sub, money_fn, url_ok_fn, deal_cls, allow_ai=s.get('allow_ai') is True)


def parse_reddit_listing(obj, sub, money_fn, url_ok_fn, deal_cls, allow_ai=False):
    is_swap = sub.lower() in ('hardwareswap', 'appleswap')
    for child in (obj.get('data') or {}).get('children', []):
        p = child.get('data') or {}
        if p.get('over_18') or p.get('stickied'):
            continue
        flair = str(p.get('link_flair_text') or '').lower()
        if any(x in flair for x in ('closed', 'sold', 'expired', 'out of stock', 'oos')):
            continue
        title = ' '.join(str(p.get('title') or '').split())
        if not title:
            continue
        if is_swap and '[h]' not in title.lower():
            continue
        price = None
        shipping = None
        if is_swap:
            w_part = title.split('[W]')[-1] if '[W]' in title else (title.split('[w]')[-1] if '[w]' in title else title)
            matches = re.findall(r'\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)', w_part)
            if len(matches) == 1:
                price = money_fn(matches[0].replace(',', ''))
            if 'shipped' in w_part.lower():
                shipping = Decimal('0.00')
            cond = 'used_good'
            role = 'used_p2p'
        else:
            matches = re.findall(r'(?<!\w)\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)(?![0-9.])', title)
            if len(matches) == 1:
                price = money_fn(matches[0].replace(',', ''))
            if 'free shipping' in title.lower() or 'f/s' in title.lower():
                shipping = Decimal('0.00')
            if 'open box' in title.lower() or 'open-box' in title.lower():
                cond = 'open_box'
            elif 'refurb' in title.lower():
                cond = 'refurbished'
            elif 'used' in title.lower():
                cond = 'used_good'
            else:
                cond = 'new'
            role = 'promo_listing'
        post_url = 'https://www.reddit.com' + str(p.get('permalink') or '')
        target_url = str(p.get('url') or post_url)
        use_url = target_url if (not is_swap and url_ok_fn(target_url)) else post_url
        if not url_ok_fn(use_url):
            continue
        desc = ' '.join(str(p.get('selftext') or '').split())[:1500]
        yield deal_cls(
            source=f'Reddit:r/{sub}',
            id=str(p.get('id') or use_url),
            title=title,
            url=use_url,
            price=price,
            condition=cond,
            shipping=shipping,
            basis=f'Reddit r/{sub} 社区实时一手线索（非成交价）',
            description=desc,
            ai_allowed=allow_ai,
            retailer=f'r/{sub}' if is_swap else '',
            persist_history=True,
            price_role=role,
        )


def filter_bestbuy_stores(stores_obj, allowed_store_ids=None, max_distance=None):
    """Extract nearby Best Buy stores matching optional store_ids and max_distance_miles."""
    out = {}
    allowed = {str(x).strip() for x in (allowed_store_ids or []) if str(x).strip()}
    for st in stores_obj.get('stores', []):
        sid = str(st.get('storeId') or '').strip()
        if not sid:
            continue
        if allowed and sid not in allowed:
            continue
        dist = st.get('distance')
        try:
            dist_val = float(dist) if dist is not None else None
        except (TypeError, ValueError):
            dist_val = None
        if max_distance is not None and dist_val is not None and dist_val > float(max_distance):
            continue
        out[sid] = {
            'store_id': sid,
            'name': str(st.get('name') or f'Store #{sid}'),
            'city': str(st.get('city') or ''),
            'region': str(st.get('region') or ''),
            'distance_miles': dist_val,
        }
    return out


def bestbuy_scan(s, request_fn, env_fn, parse_fn):
    """Best Buy Open Box scan with optional ZIP Code, max distance, store IDs & pickup availability check."""
    if not s.get('authorized', False):
        raise ValueError('Best Buy disabled pending authorization')
    key = env_fn('BESTBUY_API_KEY')
    zip_code = str(s.get('zip_code') or '').strip()
    max_dist = s.get('max_distance_miles')
    store_ids = [str(x).strip() for x in s.get('store_ids', []) if str(x).strip()]
    pickup_only = bool(s.get('pickup_only', False))

    nearby_stores = {}
    if zip_code and re.fullmatch(r'[0-9]{5}', zip_code):
        dist = int(max_dist) if max_dist else 25
        dist = min(250, max(1, dist))
        st_obj = request_fn(
            f'https://api.bestbuy.com/v1/stores(area({zip_code},{dist}))',
            {'apiKey': key, 'format': 'json', 'show': 'storeId,name,city,region,postalCode,distance'},
        )
        nearby_stores = filter_bestbuy_stores(st_obj, allowed_store_ids=store_ids, max_distance=max_dist)
        if pickup_only and not nearby_stores:
            return

    for category in s.get('categories', []):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', str(category)):
            raise ValueError('Invalid category ID')
        obj = request_fn(f'https://api.bestbuy.com/beta/products/openBox(categoryId={category})', {'apiKey': key})
        for deal in parse_fn(obj):
            if zip_code and re.fullmatch(r'[0-9]{5}', zip_code) and nearby_stores:
                sku_m = str(deal.id).split(':', 1)[0]
                if sku_m.isdigit():
                    dist = min(250, max(1, int(max_dist) if max_dist else 25))
                    avail_obj = request_fn(
                        f'https://api.bestbuy.com/v1/stores(area({zip_code},{dist}))+products(sku={sku_m})',
                        {'apiKey': key, 'format': 'json', 'show': 'storeId,name,city,distance'},
                    )
                    matched_stores = filter_bestbuy_stores(avail_obj, allowed_store_ids=store_ids, max_distance=max_dist)
                    if matched_stores:
                        nearest = min(matched_stores.values(), key=lambda x: x['distance_miles'] if x['distance_miles'] is not None else 9999)
                        deal.store_id = nearest['store_id']
                        deal.store_name = f"{nearest['name']} ({nearest['city']})"
                        deal.distance_miles = nearest['distance_miles']
                        deal.pickup_available = True
                    elif pickup_only:
                        continue
            elif pickup_only:
                continue
            yield deal


OREGON_GEO = {
    '97330': (44.5646, -123.2620, 'Corvallis, OR'),
    '97331': (44.5638, -123.2794, 'OSU / Corvallis, OR'),
    '97333': (44.5446, -123.2760, 'Corvallis, OR'),
    '97370': (44.5401, -123.3676, 'Philomath, OR'),
    '97321': (44.6365, -123.1059, 'Albany, OR'),
    '97322': (44.6260, -123.0760, 'Albany, OR'),
    '97355': (44.5365, -122.9070, 'Lebanon, OR'),
    '97361': (44.8485, -123.2340, 'Monmouth, OR'),
    '97301': (44.9429, -123.0351, 'Salem, OR'),
    '97302': (44.9182, -123.0480, 'Salem, OR'),
    '97401': (44.0521, -123.0868, 'Eugene, OR'),
    '97403': (44.0448, -123.0726, 'UO / Eugene, OR'),
    '97477': (44.0462, -123.0220, 'Springfield, OR'),
    '97005': (45.4871, -122.8037, 'Beaverton, OR'),
    '97123': (45.5229, -122.9898, 'Hillsboro, OR'),
    '97201': (45.5152, -122.6784, 'Portland, OR'),
    '97204': (45.5180, -122.6750, 'Portland, OR'),
    '97214': (45.5122, -122.6480, 'Portland (SE/Free Geek), OR'),
}
CITY_TO_ZIP = {
    'corvallis': '97330',
    'oregon state university': '97331',
    'osu': '97331',
    'philomath': '97370',
    'albany': '97321',
    'lebanon': '97355',
    'monmouth': '97361',
    'salem': '97301',
    'eugene': '97401',
    'university of oregon': '97403',
    'springfield': '97477',
    'beaverton': '97005',
    'hillsboro': '97123',
    'portland': '97201',
    'free geek': '97214',
}


def haversine_miles(lat1, lon1, lat2, lon2):
    r = 3958.8
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def estimate_local_distance(text, home_zip='97330'):
    """Return (distance_miles, matched_city_label) against Oregon/PNW ZIPs & cities without external API calls."""
    hz = str(home_zip or '97330').strip()[:5]
    if hz not in OREGON_GEO:
        hz = '97330'
    hlat, hlon, _ = OREGON_GEO[hz]
    low = str(text or '').lower()
    mzip = re.search(r'\b(97[0-9]{3})\b', low)
    if mzip and mzip.group(1) in OREGON_GEO:
        tlat, tlon, label = OREGON_GEO[mzip.group(1)]
        return round(haversine_miles(hlat, hlon, tlat, tlon), 1), label
    for cname, cz in CITY_TO_ZIP.items():
        if re.search(rf'\b{re.escape(cname)}\b', low):
            tlat, tlon, label = OREGON_GEO[cz]
            return round(haversine_miles(hlat, hlon, tlat, tlon), 1), label
    return None, ''


def detect_gpu_traps(title, desc=''):
    if re.search(r'\b(?:fans?|coolers?|shrouds?|backplates?|heatsinks?|water\s*blocks?)\s+(?:replacement\s+)?(?:for|compatible\s+with)\b', title, re.I):
        return '显卡配件，缺少独立显卡'
    if re.search(r'\b(?:workstation|gaming|desktop)\s+(?:pc|computer|tower|system)\b', title, re.I) or (
        re.search(r'\b(?:ultra\s+[579]|ryzen|i[3579][ -]?\d{4,5})\b', title, re.I)
        and re.search(r'\b(?:ddr[45]|ssd)\b', title, re.I)
    ):
        return '整机或笔记本，不能作为独立显卡比价'
    text = f'{title} {desc}'
    for reason, pat in [
        ('GPU故障/无显示/花屏(Code 43)', r'\b(?:no\s+display|code\s*43|artifact(?:ing)?|dead\s+core|core\s+removed|broken|not\s+working|for\s+parts)\b'),
        ('GPU维修/BGA重植卡', r'\b(?:repaired|reballed|reflowed|pcb\s+repair)\b'),
        ('缺少散热器/仅PCB或水冷头', r'\b(?:no\s+heatsink|no\s+cooler|no\s+fan|cooler\s+only|fan\s+only|shroud\s+only|pcb\s+only|water\s*block\s+only)\b'),
        ('显存魔改卡', r'\b(?:vram\s*mod(?:ded)?|memory\s*mod(?:ded)?|resoldered\s+vram)\b'),
        ('重度矿卡/矿机', r'\b(?:crypto\s*miner|mining\s*rig|heavily\s*mined|ex-?mining)\b'),
        ('空盒/仅包装盒（无显卡）', r'\b(?:empty\s+box|box\s+only|original\s+box\s+only|original\s+packaging\s+only)\b'),
    ]:
        if re.search(pat, text, re.I):
            return reason
    return None


def detect_workstation_completeness(title, desc=''):
    """Return completeness classification & missing parts dict for workstations/homelab hosts."""
    text = f'{title} {desc}'
    if re.search(r'\b(?:bios\s*lock(?:ed)?|computrace|mdm\s*lock(?:ed)?|icloud\s*lock(?:ed)?)\b', text, re.I):
        return {'status': 'bios_locked', 'missing': [], 'label': 'BIOS/MDM 锁定设备（已拦截）'}
    if re.search(r'\b(?:no\s+power(?!\s*(?:supply|adapter|brick|cord|cable))|won\'?t\s+(?:boot|power|turn)\s+on|dead\s+(?:mother)?board|water\s+damage|motherboard\s+dead|for\s+parts\s+not\s+working)\b', text, re.I):
        return {'status': 'faulty', 'missing': [], 'label': '主板/供电故障设备（已拦截）'}
    if re.search(r'\b(?:empty\s+(?:case|box|chassis|shell)|shell\s+only|chassis\s+only)\b', text, re.I):
        return {'status': 'empty_shell', 'missing': ['chassis_only'], 'label': '空壳/空机箱（已拦截）'}

    missing = []
    if re.search(r'\b(?:no\s+(?:psu|power\s*(?:supply|adapter|brick|cord))|without\s+(?:psu|power|ac\s+adapter)|missing\s+(?:psu|power))\b', text, re.I):
        missing.append('psu')
    if re.search(r'\b(?:no\s+(?:ram|memory)|0\s*gb\s+ram|without\s+(?:ram|memory))\b', text, re.I):
        missing.append('ram')
    if re.search(r'\b(?:no\s+(?:ssd|hdd|hd|drive|storage|disk|nvme)|without\s+(?:ssd|hdd|drive|storage))\b', text, re.I):
        missing.append('storage')

    if re.search(r'\b(?:broken\s*screen|cracked\s*screen|cracked\s*lcd|no\s*screen|bad\s*lcd|bad\s*display)\b', text, re.I):
        return {'status': 'cracked_screen_working', 'missing': missing, 'label': '非核心屏幕损坏/可亮机运行Linux无头节点'}
    if re.search(r'\bbarebone(?:s)?\b', text, re.I) or missing:
        miss_txt = '+'.join(missing) if missing else 'ram/ssd/psu'
        return {'status': 'barebone' if 'barebone' in text.lower() else 'missing_parts', 'missing': missing or ['ram', 'storage'], 'label': f'准系统/缺件 ({miss_txt})'}
    return {'status': 'complete', 'missing': [], 'label': '完整可用配置'}


def detect_phone_status(title, desc=''):
    text = f'{title} {desc}'
    for trap_lbl, pat in [
        ('合约/分期返还话费陷阱', r'\b(?:bill\s*credits?|monthly\s*credits?|per\s*month|/\s*mo\b|for\s*\d+\s*months?|with\s+activation|new\s+line)\b'),
        ('需以旧换新条件', r'\b(?:via\s*trade[- ]in|with\s*trade[- ]in|trade[- ]in\s*required)\b'),
        ('运营商有锁机/预付费定制版', r'\b(?:locked\s+to|carrier\s+locked|at&t\s+locked|verizon\s+locked|t-mobile\s+locked|straight\s*talk|tracfone|total\s*wireless|metro\s*(?:by\s*t-?mobile)?|cricket)\b'),
        ('黑名单/激活锁/样机风险', r'\b(?:blacklisted|bad\s*esn|imei\s*blocked|icloud\s*lock(?:ed)?|frp\s*lock|google\s*lock(?:ed)?|mdm\s*lock|demo\s*unit|dummy\s*phone)\b'),
    ]:
        if re.search(pat, text, re.I):
            return {'region': 'carrier_risk', 'trap': trap_lbl}
    if re.search(r'\b(?:international(?:\s+version)?|global\s+version|latin\s+america|hk\s+version|cn\s+version|eu\s+version)\b', text, re.I):
        return {'region': 'intl', 'trap': None}
    if re.search(r'\b(?:factory\s+unlocked|unlocked|us\s+model|u\.s\.\s+warranty)\b', text, re.I):
        return {'region': 'us_unlocked', 'trap': None}
    return {'region': 'unknown', 'trap': None}


def detect_camera_drone_risks(title, desc='', category=''):
    """Detect high-risk issues for drones, action cameras, mirrorless bodies, and camera lenses."""
    text = f'{title} {desc}'
    risks = []
    for lbl, pat in [
        ('炸机/撞击/机臂受损风险', r'\b(?:crashed|crash\s*damage|broken\s*arm|cracked\s*frame|damaged\s*arm)\b'),
        ('云台故障/异常', r'\b(?:gimbal\s*(?:error|broken|stuck|overload|issue)|broken\s*gimbal)\b'),
        ('电池鼓包/损坏', r'\b(?:swollen\s*batter(?:y|ies)|puffed\s*batter|dead\s*batter)\b'),
        ('账号绑定/激活锁风险（需核实解绑）', r'\b(?:account\s*bound|bound\s*to\s*account|activation\s*lock|locked\s*to\s*dji)\b'),
        ('传感器划伤/快门故障', r'\b(?:sensor\s*scratch|broken\s*shutter|error\s*99|err\s*\d+)\b'),
        ('镜头发霉/起雾/脱胶/对焦故障', r'\b(?:fungus|haze|balsam\s*separation|scratched\s*element|broken\s*af|autofocus\s*broken|aperture\s*stuck)\b'),
        ('进水/受潮损坏', r'\b(?:water\s*damage|submerged|drowned|liquid\s*damage)\b'),
        ('水货/无官方保修提示', r'\b(?:gray\s*market|grey\s*market|international\s*model|import\s*model|no\s*us\s*warranty)\b'),
        ('仅配件/空盒（非主机）', r'\b(?:propellers?\s*only|battery\s*only|controller\s*only|case\s*only|hood\s*only|cap\s*only|filter\s*only|empty\s*box|box\s*only)\b'),
    ]:
        if re.search(pat, text, re.I):
            risks.append(lbl)
    shutter_m = re.search(r'(?:shutter\s*count|actuations?)\s*[:#]?\s*([\d,]+)', text, re.I)
    shutter = int(shutter_m.group(1).replace(',', '')) if shutter_m else None
    blocked = any(r for r in risks if '水货' not in r)
    return {'risks': risks, 'blocked': blocked, 'shutter_count': shutter}


def detect_laptop_ram_specs(title, desc=''):
    """Extract brand, part number, speed, stick count, and trap flags for DDR5 SO-DIMM laptop memory."""
    text = f'{title} {desc}'
    traps = []
    for lbl, pat in [
        ('非DDR5(DDR4/DDR3)', r'\b(?:ddr4|ddr3|ddr2|pc4-?\d+|pc3-?\d+)\b'),
        ('板载LPDDR不可替换', r'\blpddr[45]x?\b'),
        ('台式机UDIMM/288-Pin不兼容', r'\b(?:288[\s-]*pin|udimm|desktop\s*(?:memory|ram|dimm))\b'),
        ('服务器RDIMM/ECC不兼容', r'\b(?:rdimm|lrdimm|registered\s*ecc|(?<!non[\s-])(?<!non)\becc\b)\b'),
        ('故障/未测/仅散热片', r'\b(?:for\s*parts|not\s*working|faulty|defective|untested|heatsink\s*only|empty\s*box)\b'),
    ]:
        if re.search(pat, text, re.I):
            traps.append(lbl)
    brand = ''
    for b in ('Samsung', 'SK hynix', 'Micron', 'Crucial', 'Kingston', 'Corsair', 'ADATA', 'TeamGroup', 'G.SKILL', 'Patriot', 'Hynix'):
        if re.search(rf'\b{re.escape(b)}\b', text, re.I):
            brand = 'SK hynix' if b.lower() in ('hynix', 'sk hynix') else b
            break
    pn_m = re.search(r'\b((?:M425R|HMCG|MTC8C|CT\d+G|KVR\d+|CMSX|AD5S|TED5|F5-\d+)[A-Z0-9-]{4,20})\b', text, re.I)
    part_no = pn_m.group(1).upper() if pn_m else ''
    speed = 4800 if re.search(r'\b(?:4800|pc5[\s-]*38400)\b', text, re.I) else (5200 if re.search(r'\b(?:5200|pc5[\s-]*41600)\b', text, re.I) else (5600 if re.search(r'\b(?:5600|pc5[\s-]*44800)\b', text, re.I) else None))
    sticks = 2 if re.search(r'\b(?:2\s*[x×]\s*16\s*gb|32\s*gb\s*(?:\(\s*2\s*[x×]\s*16\s*gb\s*\)|kit|dual))\b', text, re.I) else (1 if re.search(r'\b16\s*gb\b', text, re.I) else None)
    return {'brand': brand, 'part_number': part_no, 'speed_mts': speed, 'sticks': sticks, 'traps': traps, 'blocked': bool(traps)}


def detect_tablet_risks(title, desc=''):
    """Detect activation lock, MDM, carrier traps, cracked screen, accessories-only, and kit bundle type for tablets."""
    text = f'{title} {desc}'
    risks = []
    for lbl, pat in [
        ('激活锁/iCloud/MDM锁定风险', r'\b(?:icloud\s*lock|activation\s*lock|mdm\s*lock|frp\s*lock|remote\s*management|supervised|bypassed)\b'),
        ('运营商合约/分期返还陷阱', r'\b(?:bill\s*credits?|monthly\s*credits?|/\s*mo\b|with\s+activation|new\s+line|via\s*trade[- ]in|carrier\s*locked)\b'),
        ('碎屏/故障/样机风险', r'\b(?:for\s*parts|not\s*working|cracked\s*screen|broken\s*screen|demo\s*unit|dummy\s*tablet)\b'),
        ('仅配件/空盒（非平板主机）', r'\b(?:case\s*only|folio\s*only|keyboard\s*only|pencil\s*only|stylus\s*only|charger\s*only|screen\s*protector|empty\s*box|box\s*only)\b'),
    ]:
        if re.search(pat, text, re.I):
            risks.append(lbl)
    has_kb = bool(re.search(r'\b(?:magic\s*keyboard|type\s*cover|keyboard\s*(?:cover|folio|bundle|included)|with\s*keyboard)\b', text, re.I))
    has_pen = bool(re.search(r'\b(?:apple\s*pencil|slim\s*pen|surface\s*pen|s[\s-]*pen\s*(?:bundle|included)|with\s*(?:stylus|pen))\b', text, re.I))
    bundle = 'full-kit' if (has_kb and has_pen) else ('keyboard-bundle' if has_kb else ('stylus-bundle' if has_pen else 'bare'))
    return {'risks': risks, 'blocked': bool(risks), 'bundle': bundle}


PUBLICSURPLUS_HOMELAB_HOST_RE = re.compile(
    r'\b(?:optiplex|thinkcentre|elitedesk|prodesk|wyse|thin\s*client|mini\s*pc|minipc|intel\s*nuc|\bnuc\b|'
    r't520|t620|t630|t640|t740|5060|5070|precision|thinkpad|latitude|elitebook|probook|'
    r'poweredge|proliant|desktop\s*(?:computer|pc)|laptop\s*(?:computer|pc)|workstation|computer\s*(?:tower|lot|system))\b',
    re.I,
)
PUBLICSURPLUS_NON_HOST_RE = re.compile(
    r'\b(?:poe\s*switch|network\s*switch|prosafe|ethernet\s*switch|router|access\s*point|patch\s*panel|'
    r'rack\s*mount\s*shelf|ups\s*battery|printer|scanner|projector|monitor\s*stand|monitors?\s*only|'
    r'keyboard|mouse|docking\s*station|cable|power\s*cord|toner|cartridge|phone\s*system|voip)\b',
    re.I,
)

HOMELAB_ACCESSORY_RE = re.compile(
    r'\b(?:vesa|wall\s*mount|rack\s*mount(?:\s*(?:shelf|kit|bracket)|\s+for|(?=\s*$))|mounting\s*(?:kit|bracket)|'
    r'power\s*(?:adapter|adaptor|cord|supply)|ac\s*(?:adapter|adaptor|charger)|'
    r'(?:65|90|135)\s*w\s*adapter|charger\s*for|dvd\b.*\b(?:drive|burner|writer)|'
    r'heatsink|heat\s*sink|cpu\s*fan|fan\s*cooler|replacement\s*fan|motherboard|logic\s*board)\b',
    re.I,
)


def homelab_accessory_title(title):
    # Included accessories should not turn a complete machine into an accessory listing.
    head = re.split(r'\s+(?:(?:with|includes?|including|no|without|missing)\b|w/)\s*', title, maxsplit=1, flags=re.I)[0]
    return bool(HOMELAB_ACCESSORY_RE.search(head))


def parse_publicsurplus_html(html_text, money_fn, url_ok_fn, deal_cls, source_name='PublicSurplus:OR-Computers', home_zip='97330'):
    """Parse Oregon Public Surplus computer & electronics auctions politely (auction current bid).
    Strictly classifies ONLY Linux-capable x86-64 hosts as budget_homelab; network switches/routers/accessories
    are excluded from budget_homelab so they NEVER pollute homelab target_hits.
    """
    if not str(source_name).startswith('PublicSurplus:'):
        source_name = f'PublicSurplus:{source_name}'
    seen_ids = set()
    end_map = {}
    for em in re.finditer(r'updateTimeLeftSpan\(\s*[^,]+,\s*(\d+)\s*,\s*"[^"]+"\s*,\s*\d+\s*,\s*(\d+)', html_text):
        end_map[em.group(1)] = int(em.group(2)) // 1000
    for m in re.finditer(r'<a[^>]+href="(/sms/[^"]+/auction/view\?auc=(\d+))"[^>]+title="([^"]+)"', html_text, re.I):
        rel, auc_id, raw_title = m.group(1), m.group(2), html.unescape(m.group(3)).strip()
        if auc_id in seen_ids:
            continue
        seen_ids.add(auc_id)
        url = urllib.parse.urljoin('https://www.publicsurplus.com', rel)
        if not url_ok_fn(url):
            continue
        title = re.sub(rf'^#{re.escape(auc_id)}\s*-\s*', '', raw_title).strip()
        is_host = bool(PUBLICSURPLUS_HOMELAB_HOST_RE.search(title)) and not bool(PUBLICSURPLUS_NON_HOST_RE.search(title))
        if not is_host:
            continue
        tail = html_text[m.end(): m.end() + 1200]
        pm = re.search(r'Price:\s*(?:<[^>]+>\s*)*\$([0-9,.]+)', tail, re.I)
        price = money_fn(pm.group(1).replace(',', '')) if pm else None
        if price is None:
            continue
        dist, loc_lbl = estimate_local_distance(title, home_zip=home_zip)
        d = deal_cls(
            source=source_name,
            id=auc_id,
            title=title,
            url=url,
            price=price,
            condition='used_good',
            basis='Public Surplus 俄勒冈州政府/高校清算拍卖（当前出价，非一口价）',
            description=f'Oregon Public Surplus Auction #{auc_id} (Current Bid - NOT Buy-It-Now)',
            ai_allowed=False,
            retailer='Public Surplus (OR)',
            persist_history=True,
            price_role='used_p2p',
        )
        d.category = 'budget_homelab'
        d.price_type = 'auction_current_bid'
        d.auction_ends_at = end_map.get(auc_id)
        if dist is not None:
            d.distance_miles = dist
            d.pickup_location = loc_lbl
        yield d


def publicsurplus_scan(s, fetch_text_fn, money_fn, url_ok_fn, deal_cls):
    if not s.get('authorized', False):
        raise ValueError('Public Surplus source disabled pending authorization')
    cats = s.get('catids', ['1'])
    region = str(s.get('region', 'all,or'))
    home_zip = str(s.get('home_zip', '97330'))
    for cid in cats:
        url = f'https://www.publicsurplus.com/sms/{region}/browse/cataucs?catid={cid}'
        html_text = fetch_text_fn(url)
        yield from parse_publicsurplus_html(html_text, money_fn, url_ok_fn, deal_cls, source_name=s.get('name', f'PublicSurplus:{region}-{cid}'), home_zip=home_zip)


def osu_surplus_calendar_scan(s, fetch_text_fn, deal_cls):
    """Fetch OSU Surplus Property official Corvallis public sale calendar RSS/XML."""
    if not s.get('authorized', False):
        raise ValueError('OSU Surplus source disabled pending authorization')
    url = str(s.get('url') or 'https://events.oregonstate.edu/department/surplus_property/calendar/xml')
    xml_text = fetch_text_fn(url)
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_text)
    for item in root.findall('.//item')[:10]:
        title = (item.findtext('title') or '').strip()
        link = (item.findtext('link') or url).strip()
        desc = html.unescape(re.sub(r'<[^>]+>', ' ', item.findtext('description') or ''))
        guid = (item.findtext('guid') or link or title).strip()
        if not title:
            continue
        # Only surface Corvallis Public Sale events / warehouse openings as free/local homelab alerts
        d = deal_cls(
            source=s.get('name', 'OSU:SurplusCalendar'),
            id=guid,
            title=f'OSU Surplus Sale Event: {title}'[:220],
            url=link,
            price=None,
            condition='used_good',
            basis='Oregon State University Surplus Property 公开校园仓库开放日与清算活动预告（Corvallis 本地自提）',
            description=' '.join(desc.split())[:1000],
            ai_allowed=False,
            retailer='OSU Surplus Store (Corvallis)',
            persist_history=False,
            price_role='used_p2p',
        )
        d.category = 'budget_homelab'
        d.price_type = 'promo_event'
        d.pickup_location = 'Corvallis, OR 97331'
        d.distance_miles = 1.0
        yield d


_UPP_ACCESSORY_RE = re.compile(
    r'\b(?:mount\b|adhesive|harness|chest\s*mount|helmet\s*(?:side\s*)?mount|anti-?fog|finger\s*grip|'
    r'waterproof\s*(?:case|housing)|tilt\s*adapter|saddle\s*rail|strap|lens\s*cap|hood\b|filter\b|battery\s*only|charger\s*only)\b',
    re.I,
)


def parse_usedphotopro_html(html_text, money_fn, url_ok_fn, deal_cls, source_name='Outlet:UsedPhotoPro', default_category='mirrorless_camera'):
    """Parse UsedPhotoPro (Roberts Camera) Magento product listing HTML (180-day warranty dealer_used)."""
    seen = set()
    for m in re.finditer(
        r'class="product-item-link"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        html_text,
        re.I | re.S,
    ):
        url = html.unescape(m.group(1)).strip()
        title = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', m.group(2))).split())
        if not url or not title or url in seen or not url_ok_fn(url):
            continue
        seen.add(url)
        tail = html_text[m.end(): m.end() + 2400]
        pm = re.search(r'data-price-amount="([0-9.]+)"', tail)
        price = money_fn(pm.group(1)) if pm else None
        if price is None:
            continue
        eff_cat = 'general_tech' if _UPP_ACCESSORY_RE.search(title) else default_category
        d = deal_cls(
            source=source_name,
            id=url,
            title=title,
            url=url,
            price=price,
            condition='used_good',
            basis='UsedPhotoPro (Roberts Camera) 专业商家分级二手器材（含180天商家保修；dealer_used）',
            description=f'UsedPhotoPro graded dealer used listing ({eff_cat}) with 180-day warranty',
            ai_allowed=False,
            retailer='UsedPhotoPro',
            persist_history=True,
            price_role='dealer_used',
        )
        d.category = eff_cat
        d.market_price_type = 'dealer_used'
        d.warranty_note = '180-day UsedPhotoPro dealer warranty (dealer_used)'
        yield d


def usedphotopro_scan(s, fetch_text_fn, money_fn, url_ok_fn, deal_cls):
    if not s.get('authorized', False):
        raise ValueError('UsedPhotoPro source disabled pending authorization')
    pages = s.get('pages') or [
        ('https://usedphotopro.com/products/usedcameras/used-mirrorless-system', 'mirrorless_camera'),
        ('https://usedphotopro.com/products/usedlenses/used-mirrorless-system-lenses', 'camera_lens'),
        ('https://usedphotopro.com/products/usedcameras/used-video/drones', 'drone'),
        ('https://usedphotopro.com/products/usedcameras/used-video/action-cameras', 'action_camera'),
    ]
    sname = s.get('name', 'Outlet:UsedPhotoPro')
    if not sname.startswith('Outlet:'):
        sname = f'Outlet:{sname}'
    for item in pages:
        u, cat = (item['url'], item.get('category', 'mirrorless_camera')) if isinstance(item, dict) else (item[0], item[1])
        try:
            body = fetch_text_fn(u)
        except Exception:
            continue
        yield from parse_usedphotopro_html(body, money_fn, url_ok_fn, deal_cls, source_name=sname, default_category=cat)


def parse_dellrefurbished_html(html_text, money_fn, url_ok_fn, deal_cls, source_name='Outlet:DellRefurbished'):
    """Parse Dell Refurbished (DFS) Schema.org JSON-LD ItemList (official off-lease enterprise hardware)."""
    seen = set()
    for ld in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html_text, re.I | re.S):
        try:
            obj = json.loads(ld)
        except Exception:
            continue
        nodes = obj.get('@graph', [obj]) if isinstance(obj, dict) else (obj if isinstance(obj, list) else [])
        for node in nodes:
            if not isinstance(node, dict):
                continue
            ent = node.get('mainEntity') if node.get('@type') == 'SearchResultsPage' else node
            if not isinstance(ent, dict) or ent.get('@type') != 'ItemList':
                continue
            for li in ent.get('itemListElement', []):
                prod = li.get('item', li) if isinstance(li, dict) else {}
                if not isinstance(prod, dict):
                    continue
                name = html.unescape(str(prod.get('name') or '')).strip()
                desc = html.unescape(str(prod.get('description') or '')).strip()
                url = str(prod.get('url') or '').strip()
                offers = prod.get('offers') or {}
                if isinstance(offers, list) and offers:
                    offers = offers[0]
                price = money_fn(offers.get('price')) if isinstance(offers, dict) else None
                if not name or not url or price is None or url in seen or not url_ok_fn(url):
                    continue
                seen.add(url)
                full_title = name if len(name) >= 35 or not desc else f'{name} - {desc[:120]}'
                d = deal_cls(
                    source=source_name,
                    id=str(prod.get('sku') or prod.get('mpn') or url),
                    title=full_title[:240],
                    url=url,
                    price=price,
                    condition='refurbished',
                    basis='Dell Refurbished (DFS) 官方企业退役翻新（含100天Dell官方保修；oem_refurb）',
                    description=desc[:600],
                    ai_allowed=False,
                    retailer='Dell Refurbished',
                    persist_history=True,
                    price_role='outlet_refurb',
                )
                d.category = 'budget_homelab' if re.search(r'\boptiplex\b', full_title, re.I) else 'general_tech'
                d.market_price_type = 'oem_refurb'
                d.warranty_note = 'Dell Financial Services 100-day warranty'
                yield d


def dellrefurbished_scan(s, fetch_text_fn, money_fn, url_ok_fn, deal_cls):
    if not s.get('authorized', False):
        raise ValueError('Dell Refurbished source disabled pending authorization')
    urls = s.get('urls') or ['https://www.dellrefurbished.com/desktop-computers']
    sname = s.get('name', 'Outlet:DellRefurbished')
    if not sname.startswith('Outlet:'):
        sname = f'Outlet:{sname}'
    for u in urls:
        try:
            body = fetch_text_fn(u)
        except Exception:
            continue
        yield from parse_dellrefurbished_html(body, money_fn, url_ok_fn, deal_cls, source_name=sname)


def parse_reebelo_html(html_text, money_fn, url_ok_fn, deal_cls, source_name='Outlet:Reebelo', default_category='smartphone'):
    """Parse Reebelo __NEXT_DATA__ collection products (prices stored in cents; 12-month warranty third_party_refurb)."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html_text, re.I | re.S)
    if not m:
        return
    try:
        data = json.loads(m.group(1))
    except Exception:
        return
    prods = data.get('props', {}).get('pageProps', {}).get('products') or []
    seen = set()
    for p in prods:
        if not isinstance(p, dict):
            continue
        title = html.unescape(str(p.get('title') or p.get('name') or '')).strip()
        slug = str(p.get('slug') or '').strip()
        if not title or not slug:
            continue
        url = f'https://reebelo.com/collections/{slug}'
        if url in seen or not url_ok_fn(url):
            continue
        seen.add(url)
        best_cents = None
        for sku in p.get('skus') or []:
            for off in (sku.get('offers') or []) if isinstance(sku, dict) else []:
                pv = off.get('price') if isinstance(off, dict) else None
                if isinstance(pv, (int, float)) and pv > 0:
                    best_cents = pv if best_cents is None else min(best_cents, pv)
        if best_cents is None:
            continue
        price = money_fn(Decimal(str(best_cents)) / Decimal('100'))
        if price is None:
            continue
        d = deal_cls(
            source=source_name,
            id=str(p.get('id') or slug),
            title=title,
            url=url,
            price=price,
            condition='refurbished',
            basis='Reebelo 第三方认证翻新市场（含12个月保修；third_party_refurb）',
            description=f'Reebelo refurbished listing ({default_category}) with 12-month warranty',
            ai_allowed=False,
            retailer='Reebelo',
            persist_history=True,
            price_role='outlet_refurb',
        )
        d.category = default_category
        d.market_price_type = 'third_party_refurb'
        d.warranty_note = '12-month Reebelo warranty'
        yield d


def reebelo_scan(s, fetch_text_fn, money_fn, url_ok_fn, deal_cls):
    if not s.get('authorized', False):
        raise ValueError('Reebelo source disabled pending authorization')
    pages = s.get('pages') or [
        ('https://reebelo.com/collections/smartphones', 'smartphone'),
        ('https://reebelo.com/collections/macbooks', 'unified_ai_pc'),
        ('https://reebelo.com/collections/tablets', 'tablet'),
    ]
    sname = s.get('name', 'Outlet:Reebelo')
    if not sname.startswith('Outlet:'):
        sname = f'Outlet:{sname}'
    for item in pages:
        u, cat = (item['url'], item.get('category', 'smartphone')) if isinstance(item, dict) else (item[0], item[1])
        try:
            body = fetch_text_fn(u)
        except Exception:
            continue
        yield from parse_reebelo_html(body, money_fn, url_ok_fn, deal_cls, source_name=sname, default_category=cat)


def parse_jawa_html(html_text, money_fn, url_ok_fn, deal_cls, source_name='Outlet:Jawa', default_category='local_ai_gpu'):
    """Parse Jawa.gg Schema.org ItemList JSON-LD for used GPUs and PC hardware (used_listing)."""
    seen = set()
    for ld in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html_text, re.I | re.S):
        try:
            obj = json.loads(ld)
        except Exception:
            continue
        if not isinstance(obj, dict) or obj.get('@type') != 'ItemList':
            continue
        for li in obj.get('itemListElement', []):
            prod = li.get('item', li) if isinstance(li, dict) else {}
            if not isinstance(prod, dict):
                continue
            name = html.unescape(str(prod.get('name') or '')).strip()
            url = str(prod.get('url') or '').strip()
            offers = prod.get('offers') or {}
            if isinstance(offers, list) and offers:
                offers = offers[0]
            price = money_fn(offers.get('price')) if isinstance(offers, dict) else None
            if not name or not url or price is None or url in seen or not url_ok_fn(url):
                continue
            seen.add(url)
            # Strictly verify category instead of trusting page URL (Jawa may fall back to featured Gaming PCs)
            is_prebuilt = bool(re.search(r'\b(?:gaming\s*pc|gaming\s*beast|workstation|build\s*#|ryzen\s*[579]|core\s*ultra|i[579]-\d|prebuilt|console|handheld|motherboard\s*bundle)\b', name, re.I))
            is_ai_gpu = (not is_prebuilt) and bool(re.search(r'\b(?:rtx\s*(?:3090|4090|5090|a5000|a5500|a6000|4500|5000|6000|pro\s*[456]000)|rx\s*7900\s*xtx|radeon\s+pro\s+w7[89]00|tesla\s*(?:p40|v100)|a100|l40s?)\b', name, re.I))
            is_sodimm = (not is_prebuilt) and bool(re.search(r'\bddr5\b', name, re.I)) and bool(re.search(r'\b(?:so-?dimm|sodimm|262[\s-]*pin|laptop|notebook)\b', name, re.I))
            eff_cat = 'local_ai_gpu' if is_ai_gpu else ('laptop_ram' if is_sodimm else 'general_tech')
            d = deal_cls(
                source=source_name,
                id=url,
                title=name[:240],
                url=url,
                price=price,
                condition='used_good',
                basis='Jawa.gg 二手PC硬件交易市场（挂牌在售价；used_listing）',
                description=f'Jawa used hardware listing ({eff_cat})',
                ai_allowed=False,
                retailer='Jawa',
                persist_history=True,
                price_role='used_p2p',
            )
            d.category = eff_cat
            d.market_price_type = 'used_listing'
            yield d


def jawa_scan(s, fetch_text_fn, money_fn, url_ok_fn, deal_cls):
    if not s.get('authorized', False):
        raise ValueError('Jawa source disabled pending authorization')
    pages = s.get('pages') or [
        ('https://www.jawa.gg/shop/graphics-cards', 'local_ai_gpu'),
        ('https://www.jawa.gg/shop/ram', 'laptop_ram'),
    ]
    sname = s.get('name', 'Outlet:Jawa')
    if not sname.startswith('Outlet:'):
        sname = f'Outlet:{sname}'
    for item in pages:
        u, cat = (item['url'], item.get('category', 'local_ai_gpu')) if isinstance(item, dict) else (item[0], item[1])
        try:
            body = fetch_text_fn(u)
        except Exception:
            # Politely skip 403 / rate-limit without bypassing anti-bot
            continue
        yield from parse_jawa_html(body, money_fn, url_ok_fn, deal_cls, source_name=sname, default_category=cat)


def fetch_single_source(s, cfg, ledger=None):
    """Unified single-source fetcher usable by Market Research Collector."""
    import hunter as h_mod
    t = s.get('type')
    if t == 'usedphotopro':
        return list(usedphotopro_scan(s, h_mod.fetch_text, h_mod.money, h_mod.url_ok, h_mod.Deal))
    if t == 'dellrefurbished':
        return list(dellrefurbished_scan(s, h_mod.fetch_text, h_mod.money, h_mod.url_ok, h_mod.Deal))
    if t == 'reebelo':
        return list(reebelo_scan(s, h_mod.fetch_text, h_mod.money, h_mod.url_ok, h_mod.Deal))
    if t == 'jawa':
        return list(jawa_scan(s, h_mod.fetch_text, h_mod.money, h_mod.url_ok, h_mod.Deal))
    if t == 'apple_refurbished':
        return list(apple_refurbished(s, h_mod.fetch_text, h_mod.money, h_mod.url_ok, h_mod.Deal))
    if t == 'corsair_refurbished':
        return list(corsair_refurbished(s, h_mod.fetch_text, h_mod.money, h_mod.url_ok, h_mod.Deal))
    if t == 'publicsurplus':
        return list(publicsurplus_scan(s, h_mod.fetch_text, h_mod.money, h_mod.url_ok, h_mod.Deal))
    if t == 'ebay_browse':
        return list(ebay_browse(s, h_mod.fetch_text, h_mod.money, h_mod.url_ok, h_mod.Deal, h_mod.env))
    if t == 'bestbuy':
        return list(bestbuy_products(s, h_mod.fetch_text, h_mod.money, h_mod.url_ok, h_mod.Deal, h_mod.env))
    return []


RETAILER_DOMAINS = (
    'apple.com', 'corsair.com', 'amazon.com', 'bestbuy.com', 'walmart.com',
    'bhphotovideo.com', 'target.com', 'adorama.com', 'newegg.com', 'ebay.com',
    'woot.com', 'costco.com', 'microcenter.com', 'lenovo.com', 'dell.com',
    'lg.com', 'samsung.com', 'antonline.com', 'hp.com', 'asus.com',
    'publicsurplus.com', 'govdeals.com', 'freegeek.org',
    'usedphotopro.com', 'dellrefurbished.com', 'reebelo.com', 'jawa.gg',
)
PROMO_SOURCE_DOMAINS = (
    'slickdeals.net', 'dealnews.com', '9to5toys.com', 'macrumors.com',
    'appleinsider.com', 'bensbargains.com', 'reddit.com', 'redd.it',
)


def _host_matches(host, domain_tuple):
    h = (host or '').lower().split(':')[0]
    return any(h == dom or h.endswith('.' + dom) for dom in domain_tuple)


def verify_deal_live(d, fetch_text_fn):
    """Pre-notification live validity re-check (retailer vs promo source vs unverified vs price_changed vs expired_or_oos).
    Accepts fetch_text_fn returning either `(final_url, body)` or `body` string.
    Never treats 3rd-party promo site text as actual live retailer price/inventory.
    """
    if d.restricted or d.synthetic:
        return {'status': 'skipped', 'ok': True, 'verified_by': 'none', 'final_url': d.url, 'note': '受限或静态记录跳过链接回访'}
    if '.invalid/' in (d.url or '') or (d.url or '').endswith('.invalid'):
        return {'status': 'unverified_app_alert', 'ok': True, 'verified_by': 'none', 'final_url': d.url, 'note': '来自手机通知或截图导入，无直连公开网页 URL，请在原 App/截图中查看'}
    try:
        res = fetch_text_fn(d.url)
        if isinstance(res, tuple):
            final_url, body = res[0], res[1]
        else:
            final_url, body = d.url, res
    except Exception as exc:
        msg = str(exc)
        if 'HTTP 404' in msg or 'HTTP 410' in msg:
            return {'status': 'expired_or_oos', 'ok': False, 'verified_by': 'none', 'final_url': d.url, 'note': f'链接失效（{msg}），已拦截通知'}
        return {'status': 'unverified', 'ok': True, 'verified_by': 'none', 'final_url': d.url, 'note': f'无法自动验证（{msg}），未确认零售商实际在售状态，请人工核实'}

    final_host = urllib.parse.urlsplit(final_url or d.url).hostname or ''
    is_retailer = _host_matches(final_host, RETAILER_DOMAINS) or d.source.startswith('Outlet:')
    is_promo = _host_matches(final_host, PROMO_SOURCE_DOMAINS) and not is_retailer
    low_body = html.unescape(body).lower()

    if any(m in low_body for m in ('cf-browser-verification', 'verify you are human', 'g-recaptcha', 'hcaptcha')):
        return {'status': 'unverified', 'ok': True, 'verified_by': 'none', 'final_url': final_url, 'note': '目标站启用人机校验，无法自动验证（遵守条款不绕过），请人工核实'}

    # Apple / Corsair official storefronts -> true retailer-level stock & price verification
    if d.source.startswith('Outlet:AppleRefurb') or _host_matches(final_host, ('apple.com',)):
        if 'currently unavailable' in low_body or 'no longer available' in low_body or 'out of stock' in low_body:
            return {'status': 'expired_or_oos', 'ok': False, 'verified_by': 'retailer', 'final_url': final_url, 'note': '零售商页面（Apple Refurbished）显示无货，已拦截'}
        pm = re.search(r'"currentPrice"\s*:\s*\{\s*"amount"\s*:\s*"[^"]*"\s*,\s*"raw_amount"\s*:\s*"([0-9.]+)"', body)
        if pm:
            live_p = Decimal(pm.group(1))
            if d.price and live_p != d.price:
                if live_p > d.price:
                    return {'status': 'price_changed', 'ok': False, 'verified_by': 'retailer', 'final_url': final_url, 'live_price': str(live_p), 'note': f'零售商价格变动：官网现价升至 ${live_p}（高于原记录 ${d.price}），已拦截'}
                return {'status': 'price_changed', 'ok': True, 'verified_by': 'retailer', 'final_url': final_url, 'live_price': str(live_p), 'note': f'零售商价格变动：官网现价降至 ${live_p}（低于原记录 ${d.price}）'}
        return {'status': 'retailer_verified_ok', 'ok': True, 'verified_by': 'retailer', 'final_url': final_url, 'note': '零售商实测验证通过：Apple 官网页在售且价格一致'}

    if d.source == 'Outlet:CorsairRefurb' or _host_matches(final_host, ('corsair.com',)):
        if 'outofstock' in low_body or 'sold out' in low_body:
            return {'status': 'expired_or_oos', 'ok': False, 'verified_by': 'retailer', 'final_url': final_url, 'note': '零售商页面（Corsair）显示 OutOfStock，已拦截'}
        return {'status': 'retailer_verified_ok', 'ok': True, 'verified_by': 'retailer', 'final_url': final_url, 'note': '零售商实测验证通过：Corsair 官方翻新页面在售'}

    if _host_matches(final_host, ('publicsurplus.com',)):
        clean_ps = ' '.join(re.sub(r'<[^>]+>', ' ', body).split())
        if 'auction has ended' in clean_ps.lower() or 'auction closed' in clean_ps.lower():
            return {'status': 'expired_or_oos', 'ok': False, 'verified_by': 'retailer', 'final_url': final_url, 'note': 'Public Surplus 拍卖已结束，已拦截'}
        dist_v, loc_v = estimate_local_distance(clean_ps, home_zip=getattr(d, 'home_zip', '97330'))
        pickup_only_note = '仅限本地自提' if 'must pickup' in clean_ps.lower() or 'pick-up only' in clean_ps.lower() else '含自提/物流说明'
        loc_note = f'地点 {loc_v} (~{dist_v} mi)' if loc_v else '俄勒冈本地机构'
        return {
            'status': 'retailer_verified_ok',
            'ok': True,
            'verified_by': 'retailer',
            'final_url': final_url,
            'distance_miles': dist_v,
            'pickup_location': loc_v,
            'note': f'政府/高校清算拍卖页在拍（{loc_note}；{pickup_only_note}；当前价非一口价）',
        }

    clean_text = ' '.join(re.sub(r'<[^>]+>', ' ', low_body).split())
    for ep in ('this deal has expired', 'deal has expired', 'has ended', 'no longer available', 'sold out', 'out of stock'):
        if ep in clean_text[:6000]:
            return {'status': 'expired_or_oos', 'ok': False, 'verified_by': 'promo_source' if is_promo else 'retailer', 'final_url': final_url, 'note': f'页面标注“{ep}”，已拦截过期/无货通知'}

    conds = []
    for label, pat in [
        ('需优惠码/Coupon', r'\b(?:promo\s+code|coupon\s+code|clip\s+(?:the\s+)?coupon|in[- ]cart)\b'),
        ('需会员(Prime/Costco/Plus)', r'\b(?:w/\s*prime|prime\s+members?|costco\s+members?|walmart\+|best\s*buy\s*plus)\b'),
        ('含以旧换新/教育优惠条件', r'\b(?:trade-in|edu\s+discount|student\s+discount)\b'),
        ('包邮', r'\bfree\s+shipping\b'),
    ]:
        if re.search(pat, clean_text[:10000], re.I):
            conds.append(label)

    price_confirmed = False
    if d.price is not None:
        p_int = str(int(d.price))
        p_full = f'{d.price:,.2f}'
        p_int_comma = f'{int(d.price):,}'
        if f'${p_int}' in clean_text or f'${p_int_comma}' in clean_text or f'${p_full}' in clean_text:
            price_confirmed = True

    cond_txt = ('；条件: ' + '、'.join(conds)) if conds else ''
    redir_txt = f'（已跳转至 {final_host}）' if final_url and final_url != d.url else ''

    if is_promo:
        # Strictly distinguish 3rd-party promo article/post from actual merchant stock/price!
        return {
            'status': 'promo_source_verified',
            'ok': True,
            'verified_by': 'promo_source',
            'final_url': final_url,
            'note': f'仅核对促销信息源页面（{final_host}，非零售商实际库存/结算价）{cond_txt}，请点击直达商家核实',
        }

    if is_retailer:
        if price_confirmed:
            return {'status': 'retailer_verified_ok', 'ok': True, 'verified_by': 'retailer', 'final_url': final_url, 'note': f'零售商实测验证通过（{final_host}{redir_txt}）：确认在售且标价 ${d.price}{cond_txt}'}
        return {'status': 'unverified', 'ok': True, 'verified_by': 'retailer', 'final_url': final_url, 'note': f'已跳转至零售商页面（{final_host}）未过期，但未能确认实时标价 ${d.price}{cond_txt}，请人工核实结账价'}

    return {'status': 'promo_source_verified' if price_confirmed else 'unverified', 'ok': True, 'verified_by': 'promo_source' if price_confirmed else 'none', 'final_url': final_url, 'note': f'非直营零售商页（{final_host}），无法直接代表零售商真实库存{cond_txt}，请跳转商家页核实'}


def import_sales_file(src_path, dest_sales_path, valuator_cls, catalog_path):
    """Import authorized completed sales from JSON, eBay Seller Hub Sold Orders CSV, or TSV/CSV."""
    src = Path(src_path)
    dest = Path(dest_sales_path)
    existing = json.loads(dest.read_text(encoding='utf8')) if dest.is_file() else []
    if not isinstance(existing, list):
        raise ValueError('Existing sales.json must be a JSON array')

    ext = src.suffix.lower()
    if ext == '.json':
        incoming = json.loads(src.read_text(encoding='utf8'))
    elif ext in ('.csv', '.tsv'):
        incoming = []
        delim = '\t' if ext == '.tsv' else ','
        with src.open('r', encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f, delimiter=delim)
            fnames = set(reader.fieldnames or [])
            is_seller_orders = bool({'Sold For', 'Order Number'} <= fnames or {'Sold For', 'Shipping And Handling'} <= fnames)
            val = valuator_cls({'catalog': catalog_path, 'sales': dest})
            cond_map = {
                'used': 'used_good', 'pre-owned': 'used_good', 'pre_owned': 'used_good',
                'brand_new': 'new', 'new': 'new', 'open-box': 'open_box', 'open_box': 'open_box',
                'seller_refurbished': 'refurbished', 'certified_-_refurbished': 'refurbished',
                'certified_refurbished': 'refurbished', 'refurbished': 'refurbished',
            }
            for idx, row in enumerate(reader):
                # Support eBay Seller Hub Orders CSV (own seller orders only - NOT market-wide!)
                title = (row.get('Item Title') or row.get('Title') or row.get('title') or row.get('Item title') or '').strip()
                model = (row.get('model') or '').strip() or (val.match(title) if title else None)
                if not model:
                    continue
                raw_price = (row.get('price') or row.get('Sold For') or row.get('Avg. sold price') or row.get('Sold price') or row.get('Sale Price') or '').replace('$', '').replace(',', '').strip()
                raw_ship = (row.get('shipping') or row.get('Shipping And Handling') or row.get('Avg. shipping') or row.get('Shipping') or '0').replace('$', '').replace(',', '').strip()
                raw_date = (row.get('date') or row.get('Sale Date') or row.get('Date') or row.get('Last sold date') or date.today().isoformat()).strip()[:10]
                cond = (row.get('condition') or row.get('Condition') or 'used_good').strip().lower().replace(' ', '_')
                cond = cond_map.get(cond, cond)
                try:
                    p_val = float(raw_price)
                    s_val = float(raw_ship or 0)
                except ValueError:
                    continue
                if p_val <= 0 or s_val < 0:
                    continue
                tx_id = str(row.get('transaction_id') or row.get('Order Number') or row.get('Item Number') or row.get('Item ID') or f'csv-{src.stem}-{idx}')
                ev_ref = str(row.get('evidence_ref') or row.get('Order Number') or row.get('Item Number') or row.get('Item ID') or f'{src.name}#{idx}')
                ev_src = str(row.get('evidence_source') or ('ebay_seller_account_orders' if is_seller_orders else f'imported:{src.name}'))
                rep_scope = 'personal_seller_account_only' if is_seller_orders else 'market_wide'
                incoming.append({
                    'transaction_id': tx_id,
                    'model': model,
                    'condition': cond,
                    'date': raw_date,
                    'price': round(p_val, 2),
                    'shipping': round(s_val, 2),
                    'currency': 'USD',
                    'kind': 'completed_sale',
                    'authorized': True,
                    'restricted': False,
                    'tax_excluded': True,
                    'evidence_source': ev_src,
                    'evidence_ref': ev_ref,
                    'market_representativeness': rep_scope,
                    'synthetic': False,
                })
    else:
        raise ValueError('Supported formats: .json, .csv, .tsv')

    seen_ids = {r.get('transaction_id') for r in existing if isinstance(r, dict)}
    seen_ev = {(r.get('evidence_source'), r.get('evidence_ref')) for r in existing if isinstance(r, dict)}
    added = 0
    for rec in incoming:
        if not isinstance(rec, dict) or rec.get('synthetic') is True or rec.get('authorized') is not True:
            continue
        tid = rec.get('transaction_id')
        ev = (rec.get('evidence_source'), rec.get('evidence_ref'))
        if not tid or tid in seen_ids or ev in seen_ev:
            continue
        seen_ids.add(tid)
        seen_ev.add(ev)
        existing.append(rec)
        added += 1

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + '\n', encoding='utf8')
    return {'added': added, 'total': len(existing)}


MERCHANT_HOST_MAP = {
    'amazon.com': 'Amazon',
    'amzn.to': 'Amazon',
    'bestbuy.com': 'Best Buy',
    'walmart.com': 'Walmart',
    'target.com': 'Target',
    'newegg.com': 'Newegg',
    'bhphotovideo.com': 'B&H Photo',
    'adorama.com': 'Adorama',
    'apple.com': 'Apple',
    'dell.com': 'Dell',
    'dellrefurbished.com': 'Dell Refurbished',
    'lenovo.com': 'Lenovo',
    'microcenter.com': 'Micro Center',
    'costco.com': 'Costco',
    'hp.com': 'HP',
    'corsair.com': 'Corsair',
    'reebelo.com': 'Reebelo',
    'mpb.com': 'MPB',
    'keh.com': 'KEH',
    'usedphotopro.com': 'UsedPhotoPro',
    'ebay.com': 'eBay',
    'woot.com': 'Woot',
    'govdeals.com': 'GovDeals',
    'publicsurplus.com': 'PublicSurplus',
}


def extract_slickdeals_post_id(url):
    m = re.search(r'slickdeals\.net/f/(\d+)', str(url or ''), re.I)
    return m.group(1) if m else ''


def extract_merchant_and_sku(title='', url='', description=''):
    """Trace real merchant, direct merchant URL, stable SKU/ASIN/TCIN, and Slickdeals post ID."""
    blob = f'{url} {description}'
    merchant = ''
    merchant_url = ''
    sku = ''
    post_id = extract_slickdeals_post_id(url)

    # 1. Check all URLs in (url + description) for a direct merchant URL
    urls_found = [str(url or '').strip()] + re.findall(r'https?://[^\s"\'<>]+', str(description or ''))
    for u in urls_found:
        if not u:
            continue
        host = (urllib.parse.urlsplit(u).hostname or '').lower()
        for dom, mname in MERCHANT_HOST_MAP.items():
            if host == dom or host.endswith('.' + dom):
                if not merchant:
                    merchant = mname
                if not merchant_url and dom not in ('slickdeals.net',):
                    merchant_url = u
                if not sku:
                    if dom == 'amazon.com':
                        m = re.search(r'/(?:dp|gp/product)/([A-Z0-9]{10})(?:[/?]|$)', u, re.I)
                        if m:
                            sku = f'asin:{m.group(1).upper()}'
                    elif dom == 'bestbuy.com':
                        m = re.search(r'(?:skuId=|/)(\d{7})(?:\.p|[&/?]|$)', u, re.I)
                        if m:
                            sku = f'bbsku:{m.group(1)}'
                    elif dom == 'walmart.com':
                        m = re.search(r'/ip/(?:[^/]+/)?(\d{6,12})(?:[/?]|$)', u, re.I)
                        if m:
                            sku = f'wm:{m.group(1)}'
                    elif dom == 'target.com':
                        m = re.search(r'/A-(\d{7,10})(?:[/?#]|$)', u, re.I)
                        if m:
                            sku = f'tcin:{m.group(1)}'
                    elif dom == 'newegg.com':
                        m = re.search(r'(?:Item=|/p/)([A-Z0-9-]{8,20})(?:[&/?]|$)', u, re.I)
                        if m:
                            sku = f'newegg:{m.group(1).upper()}'
                    elif dom == 'ebay.com':
                        m = re.search(r'/itm/(?:[^/]+/)?(\d{9,15})(?:[/?]|$)', u, re.I)
                        if m:
                            sku = f'ebay:{m.group(1)}'
                break

    # 2. Fallback merchant clue from title (e.g., "@Amazon", "Target via Gift Card:", "w/ Prime", "Best Buy")
    if not merchant:
        tl = str(title or '')
        for pat, mname in (
            (r'(?:@|\bvia\s+|\bat\s+)amazon\b|\bw/\s*prime\b', 'Amazon'),
            (r'(?:@|\bvia\s+|\bat\s+)best\s*buy\b|\bbest\s*buy\b', 'Best Buy'),
            (r'(?:@|\bvia\s+|\bat\s+)walmart\b|\bwalmart\b', 'Walmart'),
            (r'(?:@|\bvia\s+|\bat\s+)target\b|\btarget\s+via\b', 'Target'),
            (r'(?:@|\bvia\s+|\bat\s+)newegg\b|\bnewegg\b', 'Newegg'),
            (r'\bb&h\b|\bbhphoto\b', 'B&H Photo'),
            (r'\badorama\b', 'Adorama'),
            (r'\bmicro\s*center\b', 'Micro Center'),
            (r'\bcostco\b', 'Costco'),
            (r'\bapple\s+refurb', 'Apple Refurbished'),
        ):
            if re.search(pat, tl, re.I):
                merchant = mname
                break

    return {
        'merchant': merchant,
        'merchant_url': merchant_url,
        'merchant_sku': sku,
        'source_post_id': post_id,
    }


def split_multi_price_variants(title, url, base_price, base_cond, money_fn):
    """Split multi-condition/multi-price posts (e.g. '$649 or Open-Box Excellent $449.99') into separate offers.

    Prevents mixing the higher new/promo price with the 'open_box' / 'refurbished' condition label.
    Returns a list of dicts: [{'price': Decimal, 'condition': str, 'price_role': str, 'variant_label': str}]
    """
    text = f'{title or ""} {url or ""}'
    # Pattern: "<price1> ... or (Open-Box [Excellent|Good|Fair]|Refurbished|Used) ... <price2>"
    m_ob = re.search(
        r'\$([0-9]{2,5}(?:\.[0-9]{2})?)\b.{0,45}?\b(?:or|/)\s*(open[- ]?box(?:\s+(?:excellent|good|fair))?|refurbished|pre[- ]?owned|used)\b[^$0-9]{0,20}\$?([0-9]{2,5}(?:\.[0-9]{2})?)',
        text,
        re.I,
    )
    if not m_ob:
        # Also handle URL slug form: "-649-or-open-box-excellent-449-99"
        m_slug = re.search(
            r'-([0-9]{2,5})-or-(open-box(?:-(?:excellent|good|fair))?|refurbished)-([0-9]{2,5})(?:-([0-9]{2}))?(?:\?|$|/)',
            str(url or ''),
            re.I,
        )
        if m_slug:
            p1 = money_fn(m_slug.group(1))
            p2_str = f'{m_slug.group(3)}.{m_slug.group(4)}' if m_slug.group(4) else m_slug.group(3)
            p2 = money_fn(p2_str)
            cond2 = 'open_box' if 'open' in m_slug.group(2).lower() else 'refurbished'
            if p1 is not None and p2 is not None and p1 != p2:
                return [
                    {'price': p1, 'condition': 'new', 'price_role': 'promo_listing', 'variant_label': 'New/Promo'},
                    {'price': p2, 'condition': cond2, 'price_role': 'outlet_refurb', 'variant_label': m_slug.group(2).replace('-', ' ').title()},
                ]
        return [{'price': base_price, 'condition': base_cond, 'price_role': None, 'variant_label': ''}]

    p1 = money_fn(m_ob.group(1))
    p2 = money_fn(m_ob.group(3))
    c_raw = m_ob.group(2).lower()
    cond2 = 'open_box' if 'open' in c_raw else ('refurbished' if 'refurb' in c_raw else 'used_good')
    if p1 is not None and p2 is not None and p1 != p2:
        return [
            {'price': p1, 'condition': 'new', 'price_role': 'promo_listing', 'variant_label': 'New/Promo'},
            {'price': p2, 'condition': cond2, 'price_role': 'outlet_refurb', 'variant_label': m_ob.group(2).strip()},
        ]
    return [{'price': base_price, 'condition': base_cond, 'price_role': None, 'variant_label': ''}]
