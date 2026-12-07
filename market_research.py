"""Independent Automated Market Research Collector & 13-Price-Type Valuation Isolation Engine.

Decouples Market Research (scheduled collection of normal retail, OEM refurb, 3rd-party refurb,
open-box, used listing, enterprise surplus, and completed sales — zero Telegram spam) from
Deal Discovery (bargains, clearance, misprices, freebies).

Strictly enforces separation of 13 price types so trade-in quotes, official MSRP, and live
auction bids NEVER contaminate market reference baselines, and warranty-backed 3rd-party refurb
is never mixed into un-warranted p2p used baselines.
"""
import hashlib
import time
from datetime import datetime, timezone
from decimal import Decimal

PRICE_TYPES = (
    'new_retail',
    'new_promo',
    'oem_refurb',
    'third_party_refurb',
    'dealer_used',
    'open_box',
    'used_listing',
    'used_sold',
    'enterprise_surplus',
    'auction_current_bid',
    'auction_sold',
    'tradein_buyback',
    'official_msrp',
    'hist_low',
)

PRICE_TYPE_LABELS = {
    'new_retail': '全新常态零售价',
    'new_promo': '全新促销价',
    'oem_refurb': '官方翻新价',
    'third_party_refurb': '第三方认证翻新价（含保修）',
    'dealer_used': '专业商家分级二手价（含商家保修）',
    'open_box': 'Open Box 开箱价',
    'used_listing': '个人二手挂牌要价（未成交）',
    'used_sold': '二手已成交价',
    'enterprise_surplus': '企业退役/政府清仓价',
    'auction_current_bid': '拍卖当前出价（非市场价/仅潜在机会）',
    'auction_sold': '拍卖已成交价',
    'tradein_buyback': '回收/Trade-in报价（非市场价）',
    'official_msrp': '厂商官方原价 MSRP（非当前市价）',
    'hist_low': '历史最低观测价',
}

# Active model-research target list: actively queries permitted live channels per target model
# even when Deal Discovery finds 0 bargains!
ACTIVE_RESEARCH_TARGETS = [
    {'category': 'local_ai_gpu', 'label': 'RTX 3090 / 4090 / 5090 / 24GB+ AI GPU', 'model_prefixes': ('rtx-3090', 'rtx-4090', 'rtx-5090', 'rtx-a5000', 'rtx-a6000', 'rx-7900-xtx'), 'queries': ['RTX 3090', 'RTX 4090', 'RTX 5090', 'RTX A5000', 'RTX A6000', 'RTX 6000 Ada', 'Radeon Pro W7900', 'RX 7900 XTX']},
    {'category': 'unified_ai_pc', 'label': '32GB+ Unified Memory AI Systems', 'model_prefixes': ('mac-studio-', 'macbook-pro-', 'mac-mini-', 'hp-zbook-', 'asus-rog-', 'nvidia-dgx-'), 'queries': ['Mac Studio M4 Max', 'MacBook Pro 48GB', 'Ryzen AI Max 395']},
    {'category': 'smartphone', 'label': '2025+ Unlocked Smartphones', 'model_prefixes': ('google-pixel-', 'samsung-galaxy-', 'apple-iphone-', 'oneplus-'), 'queries': ['Galaxy S25 Unlocked', 'Pixel 10 Unlocked', 'iPhone 17']},
    {'category': 'tablet', 'label': 'Tablets (iPad / Tab S / Surface / Android)', 'model_prefixes': ('ipad-', 'tablet-'), 'queries': ['iPad Pro M4', 'Galaxy Tab S10', 'Surface Pro 11']},
    {'category': 'laptop_ram', 'label': '16GB / 2x16GB DDR5-4800 SO-DIMM', 'model_prefixes': ('ram-ddr5-4800', 'ram-ddr5-5200', 'ram-ddr5-5600'), 'queries': ['16GB DDR5 4800 SODIMM', '32GB DDR5 4800 laptop RAM']},
    {'category': 'drone', 'label': 'Drones (DJI / Autel / HoverAir)', 'model_prefixes': ('drone-',), 'queries': ['DJI Mini 4 Pro', 'DJI Air 3S']},
    {'category': 'action_camera', 'label': 'Action / Pocket / 360 Cameras', 'model_prefixes': ('action-',), 'queries': ['GoPro HERO 13', 'DJI Osmo Pocket 3', 'Insta360 X4']},
    {'category': 'mirrorless_camera', 'label': 'Mirrorless Cameras', 'model_prefixes': ('cam-',), 'queries': ['Sony A7 IV', 'Canon EOS R6 II', 'Nikon Z6 III']},
    {'category': 'camera_lens', 'label': 'Camera Lenses', 'model_prefixes': ('lens-',), 'queries': ['Sony 24-70mm f2.8', 'Nikon Z 70-200mm']},
    {'category': 'budget_homelab', 'label': 'Budget Homelab x86-64 Linux Nodes', 'model_prefixes': ('homelab-',), 'queries': ['Dell OptiPlex Micro', 'Lenovo ThinkCentre Tiny', 'HP T630']},
    {'category': 'general_tech', 'label': 'General electronics', 'model_prefixes': (), 'queries': ['Thunderbolt 4 Dock', '2TB NVMe SSD']},
]

# Price types that MUST NEVER be used to compute a current market reference baseline
EXCLUDED_FROM_MARKET_REF = frozenset({
    'auction_current_bid',
    'tradein_buyback',
    'official_msrp',
})

# Non-promo baseline price types (eligible for reliable Tier 2 multi-day history)
NON_PROMO_PRICE_TYPES = frozenset({
    'new_retail',
    'oem_refurb',
    'third_party_refurb',
    'dealer_used',
    'open_box',
    'used_listing',
    'used_sold',
    'enterprise_surplus',
    'auction_sold',
})

# Completed-sale price types (Tier 1)
COMPLETED_SALE_PRICE_TYPES = frozenset({
    'used_sold',
    'auction_sold',
})

# Strict compatibility groups: dealer_used, third_party_refurb, oem_refurb, and p2p used NEVER mix
PRICE_TYPE_COMPAT_GROUP = {
    'new_retail': 'new',
    'new_promo': 'new',
    'oem_refurb': 'oem_refurb',
    'third_party_refurb': 'third_party_refurb',
    'dealer_used': 'dealer_used',
    'open_box': 'open_box',
    'used_listing': 'used_p2p',
    'used_sold': 'used_p2p',
    'enterprise_surplus': 'enterprise_surplus',
    'auction_sold': 'used_p2p',
}


def normalize_price_type(raw_type, deal=None):
    """Map any legacy price_role / deal attributes cleanly onto one of the 14 canonical price types."""
    rt = str(raw_type or '').strip().lower()
    if rt in PRICE_TYPES:
        return rt
    if deal is not None:
        pt = str(getattr(deal, 'price_type', '') or '').lower()
        if pt == 'auction_current_bid':
            return 'auction_current_bid'
        src = str(getattr(deal, 'source', '') or '').lower()
        cond = str(getattr(deal, 'condition', '') or '').lower()
        role = str(getattr(deal, 'price_role', '') or '').lower()
        if 'usedphotopro' in src or 'mpb' in src or 'keh' in src:
            return 'dealer_used'
        if 'reebelo' in src or 'backmarket' in src:
            return 'third_party_refurb'
        if (src.startswith('outlet:') and any(brand in src for brand in ('apple', 'dellrefurb', 'lenovo', 'dji'))) or role == 'outlet_refurb':
            return 'oem_refurb'
        if 'publicsurplus' in src or 'govdeals' in src or 'surplus' in src or 'discountcomputer' in src:
            return 'enterprise_surplus'
        if 'jawa' in src or role == 'used_p2p':
            return 'used_listing'
        if cond == 'open_box':
            return 'open_box'
        if role == 'regular_retail':
            return 'new_retail'
        if role == 'completed_sale':
            return 'used_sold'
    legacy_map = {
        'regular_retail': 'new_retail',
        'promo_listing': 'new_promo',
        'outlet_refurb': 'oem_refurb',
        'dealer_used': 'dealer_used',
        'used_p2p': 'used_listing',
        'completed_sale': 'used_sold',
        'account_order': 'used_sold',
    }
    return legacy_map.get(rt, 'new_promo')


def price_type_to_history_role(price_type):
    """Map canonical 14 price_type to price_history.price_role for Valuator compatibility."""
    pt = normalize_price_type(price_type)
    if pt in ('new_retail',):
        return 'regular_retail'
    if pt in ('dealer_used',):
        return 'dealer_used'
    if pt in ('oem_refurb', 'third_party_refurb', 'open_box', 'enterprise_surplus'):
        return 'outlet_refurb'
    if pt in ('used_listing',):
        return 'used_p2p'
    if pt in ('used_sold', 'auction_sold'):
        return 'completed_sale'
    return 'promo_listing'


def compatible_price_types(target_price_type, target_condition='unknown'):
    """Return allowed sample price_types for valuing an item without cross-contamination."""
    pt = normalize_price_type(target_price_type)
    if pt in EXCLUDED_FROM_MARKET_REF:
        return frozenset()
    grp = PRICE_TYPE_COMPAT_GROUP.get(pt)
    if grp == 'new':
        return frozenset({'new_retail', 'new_promo'})
    if grp == 'oem_refurb':
        return frozenset({'oem_refurb'})
    if grp == 'third_party_refurb':
        return frozenset({'third_party_refurb'})
    if grp == 'dealer_used':
        return frozenset({'dealer_used'})
    if grp == 'open_box':
        return frozenset({'open_box'})
    if grp == 'enterprise_surplus':
        return frozenset({'enterprise_surplus', 'oem_refurb'})
    if grp == 'used_p2p':
        return frozenset({'used_sold', 'auction_sold', 'used_listing'})
    cond = (target_condition or '').lower()
    if cond == 'new':
        return frozenset({'new_retail', 'new_promo'})
    if cond == 'refurbished':
        return frozenset({'oem_refurb', 'third_party_refurb'})
    if cond == 'open_box':
        return frozenset({'open_box'})
    return frozenset({'used_sold', 'auction_sold', 'used_listing'})


def sample_fingerprint(source, model_id, canonical_url, price_type, total_str, day_str):
    raw = f'{source}|{model_id}|{canonical_url}|{price_type}|{total_str}|{day_str}'
    return hashlib.sha256(raw.encode('utf8')).hexdigest()[:32]


def record_research_deals(deals, ledger, valuator, now_ts=None, matched_only=False, max_promo_age_days=14):
    """Ingest discovered market-research deals into market_research_samples & price_history (zero alerts).
    - Strictly excludes restricted API data (eBay/BestBuy per API ToS: zero SQLite persistence).
    - Strictly excludes auction_current_bid, tradein_buyback, official_msrp.
    - Rejects stale historical promo posts (published_at older than max_promo_age_days) so old Slickdeals
      promos NEVER pose as current market quotes.
    - When matched_only=True (used by active probes), unmatched items are never persisted.
    """
    from reporting import canonical
    now_ts = int(now_ts if now_ts is not None else time.time())
    day_str = datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime('%Y-%m-%d')
    saved = 0
    matched = 0
    skipped_stale_promo = 0
    skipped_unmatched = 0
    by_type = {}
    by_cat = {}
    for d in deals or []:
        if getattr(d, 'restricted', False) or getattr(d, 'synthetic', False) or getattr(d, '_blocked_reason', '') or not getattr(d, 'persist_history', False) or getattr(d, 'currency', 'USD') != 'USD':
            continue
        price_val = getattr(d, 'total', None) if getattr(d, 'total', None) is not None else getattr(d, 'price', None)
        if price_val is None or price_val <= 0:
            continue
        pt = normalize_price_type(getattr(d, 'market_price_type', None) or getattr(d, 'price_role', None), deal=d)
        if pt in EXCLUDED_FROM_MARKET_REF:
            continue
        pub_ts = getattr(d, 'published_at', None)
        if pt == 'new_promo' and pub_ts and (now_ts - int(pub_ts)) > max_promo_age_days * 86400:
            skipped_stale_promo += 1
            continue
        model = valuator.match_deal(d)
        if not model:
            if matched_only:
                skipped_unmatched += 1
                continue
        else:
            matched += 1
        cat = valuator.meta.get(model, {}).get('category') if model else getattr(d, 'category', 'general_tech')
        sticks = valuator.meta.get(model, {}).get('sticks') if model else None
        per_stick = None
        if sticks and int(sticks) > 1:
            per_stick = str((Decimal(str(price_val)) / Decimal(str(sticks))).quantize(Decimal('.01')))
        elif sticks == 1:
            per_stick = str(Decimal(str(price_val)).quantize(Decimal('.01')))
        canon_url = canonical(d.url)
        fp = sample_fingerprint(d.source, model or '', canon_url, pt, str(price_val), day_str)
        row = {
            'sample_hash': fp,
            'model_id': model or '',
            'category': cat or 'general_tech',
            'title': d.title[:300],
            'source': d.source,
            'retailer': d.retailer or d.source,
            'canonical_url': canon_url,
            'condition': (d.condition or 'unknown').lower(),
            'price_type': pt,
            'price': str(d.price),
            'shipping': str(d.shipping) if d.shipping is not None else '0.00',
            'total': str(price_val),
            'per_stick_price': per_stick or '',
            'warranty_note': getattr(d, 'warranty_note', '') or '',
            'kit_variant': valuator.meta.get(model, {}).get('kit_variant', '') if model else '',
            'published_at': int(pub_ts) if pub_ts else 0,
            'verified_at': now_ts if pt in ('oem_refurb', 'third_party_refurb', 'dealer_used', 'new_retail') else 0,
            'observed_at': now_ts,
        }
        if ledger.save_market_sample(row):
            saved += 1
        d.price_role = price_type_to_history_role(pt)
        ledger.record_observation(d, model, now_ts)
        by_type[pt] = by_type.get(pt, 0) + 1
        by_cat[cat] = by_cat.get(cat, 0) + 1
    return {
        'ts': now_ts,
        'scanned': len(deals or []),
        'matched_catalog': matched,
        'saved_new': saved,
        'skipped_stale_promo': skipped_stale_promo,
        'skipped_unmatched': skipped_unmatched,
        'by_price_type': by_type,
        'by_category': by_cat,
    }


def run_active_target_probes(cfg, ledger, valuator, now_ts=None):
    """Actively search permitted live channels for each ACTIVE_RESEARCH_TARGETS model family.
    Executes real model-specific queries via official RSS search (Slickdeals) and authorized APIs
    (eBay Browse / Best Buy when credentials exist) — never passively waits for deal discovery!
    """
    import os
    import urllib.parse
    import hunter as h_mod
    now_ts = int(now_ts if now_ts is not None else time.time())
    api_sources = {s.get('type') for s in cfg.get('sources', []) if s.get('enabled') and s.get('authorized')}
    api_probes = (cfg.get('market_research') or {}).get('restricted_api_probes', False)
    has_ebay = api_probes and 'ebay' in api_sources and bool(os.getenv('EBAY_CLIENT_ID') and os.getenv('EBAY_CLIENT_SECRET'))
    has_bb = api_probes and 'bestbuy' in api_sources and bool(os.getenv('BESTBUY_API_KEY'))
    probe_report = []
    all_deals = []
    for target in ACTIVE_RESEARCH_TARGETS:
        cat = target['category']
        t_deals = []
        channels = []
        q_list = target.get('queries') or []
        offset = (now_ts // max(1, int((cfg.get('market_research') or {}).get('interval_seconds', 21600))) * 2) % len(q_list) if q_list else 0
        queries = (q_list[offset:] + q_list[:offset])[:2]
        for q in queries:
            # 1) Official Slickdeals RSS search (permitted syndication)
            rss_url = f"https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1&q={urllib.parse.quote_plus(q)}"
            try:
                src_def = {
                    'type': 'feed', 'name': f'ActiveMR-SD:{cat}', 'url': rss_url,
                    'authorized': True, 'default_condition': 'unknown', 'skip_roundups': True,
                    'price_role': 'promo_listing', 'persist_history': True,
                }
                items = list(h_mod.feed(src_def))
                for it in items:
                    it.market_price_type = 'new_promo'
                t_deals.extend(items)
                if 'slickdeals_rss' not in channels:
                    channels.append('slickdeals_rss')
            except Exception:
                pass
            # 2) Authorized eBay Browse API active query (memory-only per eBay API ToS; zero SQLite persistence)
            if has_ebay:
                try:
                    eb_src = {'type': 'ebay', 'name': f'ActiveMR-eBay:{cat}', 'authorized': True, 'queries': [q], 'limit': 15}
                    eb_items = list(h_mod.Ebay().scan(eb_src))
                    for it in eb_items:
                        it.market_price_type = 'used_listing' if 'used' in (it.condition or '') else 'new_retail'
                    t_deals.extend(eb_items)
                    if 'ebay_browse_api' not in channels:
                        channels.append('ebay_browse_api')
                except Exception:
                    pass
            # 3) Authorized Best Buy API active query (when user configured key)
            if has_bb:
                try:
                    bb_src = {'type': 'bestbuy', 'name': f'ActiveMR-BB:{cat}', 'authorized': True, 'query': q, 'page_size': 10}
                    bb_items = list(h_mod.bestbuy(bb_src))
                    for it in bb_items:
                        it.market_price_type = 'open_box' if it.condition == 'open_box' else 'new_retail'
                    t_deals.extend(bb_items)
                    if 'bestbuy_api' not in channels:
                        channels.append('bestbuy_api')
                except Exception:
                    pass
        res_t = record_research_deals(t_deals, ledger, valuator, now_ts=now_ts, matched_only=True, max_promo_age_days=14)
        eb_live_matched = sum(1 for x in t_deals if getattr(x, 'restricted', False) and valuator.match_deal(x))
        all_deals.extend(t_deals)
        probe_report.append({
            'category': cat,
            'label': target['label'],
            'queries_executed': queries,
            'channels_used': channels,
            'fetched': len(t_deals),
            'matched_catalog': res_t['matched_catalog'] + eb_live_matched,
            'ebay_live_matched_memory_only': eb_live_matched,
            'saved_new': res_t['saved_new'],
            'skipped_stale_promo': res_t['skipped_stale_promo'],
            'skipped_unmatched': res_t['skipped_unmatched'],
            'probed_at': now_ts,
        })
    return probe_report, all_deals


def run_market_research(cfg, ledger, valuator, force=False):
    """Execute one scheduled or on-demand Market Research pass (catalog sources + active model probes; zero alerts)."""
    import sources as src_mod
    now_ts = int(time.time())
    mr_cfg = cfg.get('market_research') or {}
    if not mr_cfg.get('enabled', True) and not force:
        return {'skipped': True, 'reason': 'disabled'}
    interval = int(mr_cfg.get('interval_seconds', 21600))
    last_ts = int(ledger.get_meta('last_market_research_ts') or 0)
    if not force and last_ts and (now_ts - last_ts) < interval:
        return {'skipped': True, 'reason': 'cooldown', 'next_in_sec': interval - (now_ts - last_ts)}

    mr_sources = mr_cfg.get('sources') or []
    if not mr_sources:
        mr_types = {'usedphotopro', 'dellrefurbished', 'reebelo', 'apple_refurbished'}
        mr_sources = [s for s in cfg.get('sources', []) if s.get('enabled', True) and s.get('type') in mr_types]

    collected = []
    source_stats = {}
    errors = []
    for s in mr_sources:
        if not s.get('enabled', True):
            continue
        sname = s.get('name', s.get('type', 'unknown'))
        try:
            items = src_mod.fetch_single_source(s, cfg, ledger=ledger)
            collected.extend(items)
            source_stats[sname] = {'fetched': len(items), 'error': ''}
        except Exception as e:
            err_msg = str(e)[:180]
            source_stats[sname] = {'fetched': 0, 'error': err_msg}
            errors.append(f'{sname}: {err_msg}')

    summary = record_research_deals(collected, ledger, valuator, now_ts=now_ts)
    # Also execute active model-targeted research probes across all 10 target families!
    active_probes, _ = run_active_target_probes(cfg, ledger, valuator, now_ts=now_ts)
    summary['sources'] = source_stats
    summary['active_probes'] = active_probes
    summary['errors'] = errors
    ledger.set_meta('last_market_research_ts', str(now_ts))
    ledger.set_meta('last_active_research_probes', __import__('json').dumps(active_probes, ensure_ascii=False))
    ledger.set_meta('last_market_research_summary', __import__('json').dumps(summary, ensure_ascii=False))
    return summary
