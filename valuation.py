"""Multi-tier conservative valuation with 4-signal separation & strict anti-bias controls:
1. market_discount: Real completed-sale market discount (Tier 1 sales.json).
2. history_discount: Accumulated observed-history / cross-retailer discount (Tier 2 / Tier 3).
3. msrp_discount: Official MSRP / retailer original-price discount (auxiliary only; routine refurb off-MSRP is NOT market advantage).
4. anomaly_signal: Suspected pricing-error / deep anomaly flag.

Confidence strictly incorporates independent retailers, distinct observed days, effective deduplicated
samples, and freshness. Single-day single-retailer batch inventory NEVER qualifies as long-term history.
"""
import json
import re
import statistics
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from reporting import canonical

CONDITIONS = {'new', 'open_box', 'used_excellent', 'used_good', 'used_fair', 'refurbished'}


def amount(v, zero=False):
    try:
        n = Decimal(str(v))
        return n.quantize(Decimal('.01')) if n.is_finite() and (0 <= n if zero else 0 < n) and n < 1000000 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def summarize_prices(values, current_total):
    ordered = sorted(values)
    n = len(ordered)
    median = statistics.median(ordered)
    q1 = statistics.median(ordered[: n // 2]) if n >= 2 else ordered[0]
    q3 = statistics.median(ordered[(n + 1) // 2 :]) if n >= 2 else ordered[0]
    low = ordered[0]
    high = ordered[-1]
    spread = (q3 - q1) / median if median > 0 else Decimal('1')
    disc_med = (1 - current_total / median) * 100 if median > 0 else None
    disc_q1 = (1 - current_total / q1) * 100 if q1 > 0 else None
    return {
        'median': median,
        'lower': q1,
        'upper': q3,
        'min_price': low,
        'max_price': high,
        'spread': spread,
        'discount': disc_med,
        'conservative_discount': disc_q1,
    }


class Valuator:
    def __init__(self, cfg, today=None):
        self.today = today or date.today()
        self.days = int(cfg.get('max_age_days', 90))
        self.minimum = int(cfg.get('min_samples', 5))
        self.history_days = int(cfg.get('history_max_age_days', 90))
        self.history_minimum = int(cfg.get('history_min_samples', 3))
        self.catalog = {}
        self.meta = {}
        self.hints = {}
        self.samples = {}
        self.sample_sources = {}
        self.sample_scopes = {}
        if not 1 <= self.days <= 365 or not 5 <= self.minimum <= 1000:
            raise ValueError('valuation sample limits')
        if not 1 <= self.history_days <= 365 or not 2 <= self.history_minimum <= 100:
            raise ValueError('history valuation sample limits')
        catalog_list = json.loads(Path(cfg['catalog']).read_text(encoding='utf8'))
        records = json.loads(Path(cfg['sales']).read_text(encoding='utf8'))
        for entry in catalog_list:
            self._register_entry(entry, use_hint=True)
        self._base_catalog = dict(self.catalog)
        self._base_meta = dict(self.meta)
        self._base_hints = dict(self.hints)
        counts = {}
        evidence_counts = {}
        for row in records:
            if not isinstance(row, dict):
                continue
            k = row.get('transaction_id')
            e = (row.get('evidence_source'), row.get('evidence_ref'))
            if not isinstance(k, str) or not all(isinstance(x, str) for x in e):
                continue
            counts[k] = counts.get(k, 0) + 1
            evidence_counts[e] = evidence_counts.get(e, 0) + 1
        for row in records:
            if not isinstance(row, dict):
                continue
            key = row.get('transaction_id')
            model = row.get('model')
            cond = row.get('condition')
            source = row.get('evidence_source')
            provenance = row.get('evidence_ref')
            if not all(isinstance(x, str) for x in (key, model, cond, source, provenance)):
                continue
            if evidence_counts.get((source, provenance)) != 1:
                continue
            if not key or counts.get(key) != 1 or model not in self.catalog or cond not in CONDITIONS:
                continue
            if (
                row.get('authorized') is not True
                or row.get('restricted') is not False
                or row.get('kind') != 'completed_sale'
                or row.get('currency') != 'USD'
                or row.get('tax_excluded') is not True
                or not source
                or not provenance
            ):
                continue
            if row.get('synthetic', False) and not cfg.get('allow_synthetic', False):
                continue
            try:
                age = (self.today - date.fromisoformat(row['date'])).days
            except (KeyError, TypeError, ValueError):
                continue
            if not 0 <= age <= self.days:
                continue
            p = amount(row.get('price'))
            ship = amount(row.get('shipping'), True)
            if p is None or ship is None:
                continue
            scope = row.get('market_representativeness') or (
                'personal_seller_account_only' if source == 'ebay_seller_account_orders' else 'market_wide'
            )
            self.samples.setdefault((model, cond), []).append((p + ship, key))
            self.sample_sources.setdefault((model, cond), set()).add(source)
            self.sample_scopes.setdefault((model, cond), set()).add(scope)

    def _register_entry(self, entry, use_hint=True):
        key = entry['id']
        required = entry['required']
        forbidden = entry.get('forbidden', [])
        if not key or not isinstance(required, list) or not required:
            raise ValueError('invalid catalog entry')
        self.catalog[key] = (
            tuple(re.compile(p, re.I) for p in required),
            tuple(re.compile(p, re.I) for p in forbidden),
        )
        self.meta[key] = {
            'category': entry.get('category', 'general_tech'),
            'release_date': entry.get('release_date', ''),
            'default_max_price': entry.get('default_max_price'),
            'region_variant': entry.get('region_variant', ''),
            'kit_variant': entry.get('kit_variant', ''),
            'connectivity': entry.get('connectivity', ''),
            'sticks': entry.get('sticks'),
            'speed_mts': entry.get('speed_mts'),
            'compat_status': entry.get('compat_status', ''),
            'mount': entry.get('mount', ''),
            'hardware': entry.get('hardware'),
            'spec_source': entry.get('spec_source', ''),
        }
        if not use_hint:
            self.hints.pop(key, None)
            return
        kl = key.lower()
        for prefix, h_tup in [
            ('macbook-', ('macbook',)), ('mac-mini-', ('mini',)), ('mac-studio-', ('studio',)),
            ('ipad-pro-', ('ipad pro',)), ('ipad-air-', ('ipad air',)), ('ipad-mini-', ('ipad mini',)), ('ipad-', ('ipad',)),
            ('tablet-samsung-', ('galaxy tab',)), ('tablet-ms-', ('surface',)), ('tablet-lenovo-', ('legion', 'yoga tab')),
            ('tablet-xiaomi-', ('xiaomi',)), ('tablet-oneplus-', ('oneplus',)), ('tablet-google-', ('pixel tablet',)),
            ('tablet-honor-', ('magicpad', 'magic pad')), ('tablet-oppo-', ('oppo',)), ('tablet-huawei-', ('matepad', 'mate pad')),
            ('tablet-redmagic-', ('redmagic', 'red magic')),
            ('rtx-', ('rtx',)), ('quadro-', ('rtx',)), ('titan-', ('titan',)),
            ('tesla-', ('p40', 'v100')), ('nvidia-a100', ('a100',)), ('nvidia-l40', ('l40',)),
            ('rx-7900', ('7900',)), ('radeon-pro-', ('radeon pro', 'w7800', 'w7900')),
            ('hp-zbook', ('zbook',)), ('hp-z2', ('z2 mini',)), ('asus-rog', ('z13',)),
            ('framework-', ('framework',)), ('gmktec-', ('gmktec',)), ('minisforum-', ('minisforum',)),
            ('beelink-', ('beelink',)), ('ryzen-ai-max', ('ryzen ai max',)), ('nvidia-dgx', ('dgx spark',)),
            ('google-pixel', ('pixel',)), ('samsung-galaxy', ('galaxy', 's25', 's26', 'fold', 'flip', 'a36', 'a56')),
            ('apple-iphone', ('iphone',)), ('oneplus-', ('oneplus',)), ('motorola-', ('edge', 'razr')),
            ('nothing-', ('nothing',)), ('xiaomi-', ('xiaomi',)), ('honor-', ('honor',)),
            ('homelab-', ('t520', 't620', 't630', 't640', 't740', '5060', '5070', 'optiplex', 'thinkcentre', 'elitedesk', 'prodesk', 'nuc', 'n100', 'n150', 'n95', 'n97', 'proliant', 'industrial', 'fanless', 'pfsense', 'opnsense', 'j4125', 'n5105', 'broken screen', 'cracked screen', 'cracked lcd', 'no screen', 'bad lcd')),
            ('drone-dji-', ('dji',)), ('drone-autel-', ('autel',)), ('drone-hoverair-', ('hoverair', 'hover air')),
            ('action-gopro-', ('gopro',)), ('action-dji-', ('osmo',)), ('action-insta360-', ('insta360',)),
            ('cam-sony-', ('sony',)), ('cam-canon-', ('canon',)), ('cam-nikon-', ('nikon',)),
            ('cam-fuji-', ('fuji',)), ('cam-panasonic-', ('panasonic', 'lumix')), ('cam-om-', ('om-1', 'om1', 'olympus')),
            ('lens-sony-', ('sony',)), ('lens-canon-', ('canon',)), ('lens-nikon-', ('nikon', 'nikkor')),
            ('lens-fuji-', ('fuji',)), ('lens-sigma-', ('sigma',)), ('lens-tamron-', ('tamron',)),
            ('ram-', ('ddr5', 'pc5')),
            ('ps5-', ('ps5', 'playstation')),
        ]:
            if kl.startswith(prefix):
                self.hints[key] = h_tup
                return
        if 'airpods' in kl:
            self.hints[key] = ('airpods',)
        elif 'studio-display' in kl:
            self.hints[key] = ('studio display',)
        elif 'steam-deck' in kl:
            self.hints[key] = ('steam deck',)
        elif 'switch' in kl:
            self.hints[key] = ('switch',)

    def reload_dynamic_catalog(self, dynamic_rows):
        """Merge enabled dynamic_catalog rows into active matching catalog cleanly."""
        import catalog as cat_mod
        self.catalog = dict(self._base_catalog)
        self.meta = dict(self._base_meta)
        self.hints = dict(self._base_hints)
        for row in dynamic_rows or []:
            if not row.get('enabled', True):
                continue
            try:
                entry = cat_mod.compile_dynamic_entry(row)
                self._register_entry(entry, use_hint=False)
            except (ValueError, re.error):
                continue

    def _history_windows(self, history_rows, cur_url, condition, now_ts):
        """Extract genuine 30d, 90d, and all-time min price metrics (no single-day inflation)."""
        if not history_rows:
            return {'hist_30d_ref': None, 'hist_90d_ref': None, 'hist_min_all': None}
        ded30, ded90, vals_all = {}, {}, []
        days30, days90 = set(), set()
        cut30 = now_ts - 30 * 86400
        cut90 = now_ts - 90 * 86400
        for row in history_rows:
            if (row.get('condition') or '').lower() != condition:
                continue
            if row.get('canonical_url') == cur_url:
                continue
            val = amount(row.get('total')) or amount(row.get('price'))
            if val is None:
                continue
            obs_ts = int(row.get('observed_at', 0))
            vendor = (row.get('retailer') or row.get('source') or '').strip().casefold()
            role = row.get('price_role') or 'promo_listing'
            bucket = obs_ts // (3 * 86400)
            dkey = (vendor or row.get('source', ''), str(val), bucket, role)
            day_str = datetime.fromtimestamp(obs_ts, tz=timezone.utc).strftime('%Y-%m-%d')
            vals_all.append(val)
            if obs_ts >= cut90:
                days90.add(day_str)
                ded90.setdefault(dkey, val)
            if obs_ts >= cut30:
                days30.add(day_str)
                ded30.setdefault(dkey, val)
        h30 = statistics.median(sorted(ded30.values())) if len(days30) >= 2 and len(ded30) >= 2 else None
        h90 = statistics.median(sorted(ded90.values())) if len(days90) >= 2 and len(ded90) >= 2 else None
        hmin = min(vals_all) if vals_all else None
        return {'hist_30d_ref': h30, 'hist_90d_ref': h90, 'hist_min_all': hmin}

    def match(self, title):
        low = title.lower()
        found = [
            k
            for k, (req, forbid) in self.catalog.items()
            if (k not in self.hints or any(h in low for h in self.hints[k]))
            and all(p.search(title) for p in req)
            and not any(p.search(title) for p in forbid)
        ]
        return found[0] if len(found) == 1 else None

    def match_deal(self, deal):
        m = self.match(deal.title)
        if m:
            return m
        if getattr(deal, 'description', ''):
            return self.match(f'{deal.title} {deal.description}')
        return None

    def estimate(self, deal):
        from reporting import REPORTABLE_PREFIXES
        allowed_src = deal.source == 'Authorized input' or deal.independent or str(deal.source or '').startswith(REPORTABLE_PREFIXES)
        if deal.restricted or not allowed_src or deal.currency != 'USD' or deal.total is None:
            return None
        model = self.match_deal(deal)
        condition = deal.condition.lower()
        if not model or condition not in CONDITIONS:
            return None
        values = sorted(p for p, k in self.samples.get((model, condition), []) if k != deal.id)
        if len(values) < self.minimum:
            return None
        stats = summarize_prices(values, deal.total)
        if stats['spread'] > Decimal('.35'):
            return None
        sources = sorted(self.sample_sources.get((model, condition), set()))
        scopes = self.sample_scopes.get((model, condition), {'market_wide'})
        account_only = scopes == {'personal_seller_account_only'}
        cons_disc = stats['conservative_discount']
        anomaly = bool(not account_only and cons_disc is not None and cons_disc >= Decimal('35'))
        return {
            'tier': 'completed_sales',
            'tier_rank': 1,
            'label': '仅个人账户已售订单参考（非全市场成交样本，代表性有限）' if account_only else '授权历史成交估值',
            'model': model,
            'condition': condition,
            'reference': stats['median'],
            'lower': stats['lower'],
            'upper': stats['upper'],
            'min_price': stats['min_price'],
            'n': len(values),
            'source_count': len(sources),
            'sources': sources,
            'days': self.days,
            'distinct_days': len(values),
            'observed_span_days': self.days,
            'freshness_days': 0,
            'discount': stats['discount'],
            'conservative_discount': cons_disc,
            'market_discount': None if account_only else cons_disc,
            'history_discount': None,
            'msrp_discount': None,
            'anomaly_signal': anomaly,
            'confidence': 'low' if account_only else 'high',
            'account_orders_only': account_only,
            'is_hist_low': deal.total <= stats['min_price'],
            'price_role': 'account_order' if account_only else 'completed_sale',
        }

    def evaluate_research(self, deal, research_rows=None, model=None, condition='unknown', current_total=None, msrp_disc=None, kw_anomaly=False):
        """Evaluate manual Product Research benchmark entries without fabricating missing fields."""
        if not research_rows or current_total is None or condition not in CONDITIONS:
            return None
        matches = []
        title_l = f'{deal.title} {getattr(deal, "description", "")}'.lower()
        for r in research_rows:
            if (r.get('condition') or '').lower() != condition:
                continue
            r_mod = (r.get('model_id') or '').strip()
            if r_mod and model and r_mod != model:
                continue
            if r_mod and not model:
                continue
            if not r_mod:
                specs_kw = [tok for tok in str(r.get('specs') or '').lower().replace(',', ' ').split() if len(tok) >= 2]
                if not specs_kw or not all(tok in title_l for tok in specs_kw):
                    continue
            avg_p = amount(r.get('avg_price'))
            if avg_p is None:
                continue
            matches.append(r)
        if not matches:
            return None
        best = max(matches, key=lambda x: (1 if x.get('median_price') is not None else 0, int(x.get('sample_count') or 0), int(x.get('created_at') or 0)))
        avg_p = amount(best.get('avg_price'))
        med_p = amount(best.get('median_price'))
        min_p = amount(best.get('min_price'))
        max_p = amount(best.get('max_price'))
        ref = med_p if med_p is not None else avg_p
        n = max(1, int(best.get('sample_count') or 1))
        spread = ((max_p - min_p) / ref) if (min_p and max_p and ref and max_p >= min_p) else None
        if spread is not None and spread > Decimal('.55'):
            conf = 'low'
        elif n >= 5 and med_p is not None:
            conf = 'medium'
        else:
            conf = 'low'
        disc = ((1 - current_total / ref) * 100) if ref > 0 else Decimal('0')
        ev_src = str(best.get('evidence_source') or 'Product Research (manual)')
        dt_range = str(best.get('date_range') or '-')
        return {
            'tier': 'completed_sales',
            'tier_rank': 1,
            'label': f"人工录入市场成交调研 ({ev_src} | {dt_range})" + ('' if med_p is not None else ' [无中位数, 均价参考]'),
            'model': model or str(best.get('specs') or 'matched-specs'),
            'condition': condition,
            'reference': ref,
            'avg_price': avg_p,
            'median_price': med_p,
            'lower': min_p if min_p is not None else ref,
            'upper': max_p if max_p is not None else ref,
            'min_price': min_p if min_p is not None else ref,
            'max_price': max_p,
            'n': n,
            'source_count': 1,
            'sources': [ev_src],
            'days': dt_range,
            'distinct_days': n,
            'observed_span_days': dt_range,
            'freshness_days': 0,
            'discount': disc,
            'conservative_discount': disc,
            'market_discount': disc,
            'history_discount': None,
            'msrp_discount': msrp_disc,
            'anomaly_signal': kw_anomaly or bool(n >= 5 and disc >= Decimal('35')),
            'confidence': conf,
            'account_orders_only': False,
            'benchmark_kind': 'manual_product_research',
            'date_range': dt_range,
            'evidence_source': ev_src,
            'is_hist_low': bool(min_p is not None and current_total <= min_p),
            'price_role': 'completed_sale',
        }

    def evaluate_marketplace_listings(self, deal, peer_deals=None, acquired_cost=None):
        """4th independent valuation dimension: Single-Platform Multi-Seller Live Listing Benchmark
        (`marketplace_listing_ref`) computed strictly in memory (e.g. eBay Browse API, zero SQLite persistence).

        Anti-bias & compliance rules:
        - Exact same model_id & condition; fixed_price only (excludes auction_current_bid).
        - Strictly excludes current deal (self-exclusion by id & canonical URL).
        - Requires explicitly known shipping (unknown shipping is NEVER treated as $0).
        - Deduplicates by independent seller_id (1 median quote per seller so bulk listers cannot dominate).
        - Separately marks `outlier_candidate` when evidence is limited (<5 sellers) vs `medium` confidence (>=5 sellers).
        - NEVER claims to be completed-sale price or cross-market price.
        """
        if deal.currency != 'USD' or not peer_deals:
            return None
        model = deal.matched_model or self.match_deal(deal)
        condition = (deal.condition or 'unknown').lower()
        if not model or condition not in CONDITIONS:
            return None
        # Require known shipping on target item before computing landed-cost discount
        if getattr(deal, 'shipping', None) is None and acquired_cost is None:
            return None
        current_total = acquired_cost if acquired_cost is not None else deal.total
        if current_total is None or current_total <= 0:
            return None
        cur_url = canonical(deal.url)
        cur_id = str(deal.id or '')
        cur_seller = (getattr(deal, 'seller_id', '') or '').strip().casefold()

        by_seller = {}
        comparable_items = 0
        for p in peer_deals:
            if p is deal or str(getattr(p, 'id', '')) == cur_id or canonical(p.url) == cur_url:
                continue
            if getattr(p, '_blocked_reason', '') or getattr(p, 'currency', 'USD') != 'USD':
                continue
            if getattr(p, 'price_type', 'fixed_price') == 'auction_current_bid':
                continue
            if (getattr(p, 'condition', 'unknown') or '').lower() != condition:
                continue
            p_mod = getattr(p, 'matched_model', None) or self.match_deal(p)
            if p_mod != model:
                continue
            # Unknown shipping MUST NOT be assumed $0!
            if getattr(p, 'shipping', None) is None or p.total is None or p.total <= 0:
                continue
            seller = (getattr(p, 'seller_id', '') or '').strip().casefold()
            if not seller:
                seller = f'anon:{canonical(p.url)}'
            if cur_seller and seller == cur_seller:
                continue
            comparable_items += 1
            by_seller.setdefault(seller, []).append(p.total)

        distinct_sellers = len(by_seller)
        if distinct_sellers < 2:
            return None

        # Collapse each independent seller's multiple listings to 1 representative median quote
        seller_quotes = [statistics.median(sorted(vals)) for vals in by_seller.values()]
        stats = summarize_prices(seller_quotes, current_total)
        disc_med = stats['discount']
        disc_q1 = stats['conservative_discount']
        src_name = getattr(deal, 'retailer', '') or deal.source
        degrade_reasons = ['单平台挂牌价（非真实成交价/非全市场价）']
        if distinct_sellers < 5:
            degrade_reasons.append(f'独立卖家数量偏少（排除当前卖家后仅 {distinct_sellers} 家，建议 >=5 家）')
        if stats['spread'] > Decimal('.40'):
            degrade_reasons.append(f"样本价差过大（IQR/Med={stats['spread']:.2f} > 0.40）")

        if distinct_sellers >= 5 and stats['spread'] <= Decimal('.40'):
            conf = 'medium'
            label = f'单平台多卖家实时挂牌基准 ({src_name} | 排除当前卖家后 {distinct_sellers} 独立卖家 | 非成交价/非全市场价)'
            outlier_cand = False
        elif distinct_sellers >= 3 and stats['spread'] <= Decimal('.45'):
            conf = 'low'
            label = f'单平台多卖家实时挂牌参考 ({src_name} | 排除当前卖家后 {distinct_sellers} 独立卖家，样本偏少 | 非成交价)'
            outlier_cand = bool(disc_med is not None and disc_med >= Decimal('25'))
        else:
            # Insufficient sellers (2) or wide spread -> Unvalued, optionally flag outlier_candidate
            outlier_cand = bool(disc_med is not None and disc_med >= Decimal('30'))
            return {
                'tier': 'unvalued',
                'tier_rank': 4,
                'label': f'Unvalued | 单平台样本不足 ({src_name} 排除当前卖家后仅 {distinct_sellers} 独立卖家或价差过大)',
                'model': model,
                'condition': condition,
                'reference': None,
                'marketplace_listing_ref': stats['median'] if outlier_cand else None,
                'completed_sale_ref': None,
                'historical_ref': None,
                'live_listing_ref': None,
                'market_ref': None,
                'lower': stats['lower'],
                'upper': stats['upper'],
                'min_price': stats['min_price'],
                'max_price': stats['max_price'],
                'n': comparable_items,
                'distinct_sellers': distinct_sellers,
                'source_count': 1,
                'sources': [f'{src_name} ({distinct_sellers} peer sellers)'],
                'discount': disc_med,
                'conservative_discount': disc_q1,
                'marketplace_discount': disc_q1,
                'market_discount': None,
                'history_discount': None,
                'degrade_reasons': degrade_reasons,
                'outlier_candidate': outlier_cand,
                'anomaly_signal': False,
                'confidence': 'unvalued',
                'is_hist_low': False,
            }

        savings = (stats['median'] - current_total).quantize(Decimal('.01')) if stats['median'] > current_total else None
        return {
            'tier': 'marketplace_live_listing',
            'tier_rank': 3,
            'label': label,
            'model': model,
            'condition': condition,
            'reference': stats['median'],
            'marketplace_listing_ref': stats['median'],
            'completed_sale_ref': None,
            'historical_ref': None,
            'live_listing_ref': None,
            'market_ref': stats['median'] if conf == 'medium' else None,
            'market_range_low': stats['lower'],
            'market_range_high': stats['upper'],
            'lower': stats['lower'],
            'upper': stats['upper'],
            'min_price': stats['min_price'],
            'max_price': stats['max_price'],
            'n': comparable_items,
            'distinct_items': comparable_items,
            'distinct_sellers': distinct_sellers,
            'source_count': 1,
            'sources': [f'{src_name} ({distinct_sellers} independent peer sellers)'],
            'days': 1,
            'distinct_days': 1,
            'observed_span_days': 1,
            'freshness_days': 0,
            'discount': disc_med,
            'conservative_discount': disc_q1,
            'marketplace_discount': disc_q1,
            'market_discount': None,
            'history_discount': None,
            'degrade_reasons': degrade_reasons,
            'savings_vs_market': savings,
            'discount_vs_market': disc_med if savings is not None else None,
            'outlier_candidate': outlier_cand,
            'anomaly_signal': bool(conf == 'medium' and disc_q1 is not None and disc_q1 >= Decimal('35')),
            'confidence': conf,
            'is_hist_low': False,
            'single_platform_only': True,
        }

    def evaluate_tiers(self, deal, history_rows=None, peer_rows=None, research_rows=None, acquired_cost=None, now_ts=None):
        """Evaluate Tier 1 -> Tier 2 -> Tier 3 -> Tier 4 (Unvalued) with full multi-window & hardware fields."""
        now_ts = int(now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp())
        raw_total = deal.total if deal.total is not None else deal.price
        current_total = acquired_cost if acquired_cost is not None else raw_total
        msrp = getattr(deal, 'official_msrp', None) or getattr(deal, 'promo_reference', None)
        msrp_disc = ((1 - current_total / msrp) * 100) if (msrp and current_total is not None and current_total >= 0 and msrp > current_total) else None
        model = self.match_deal(deal)
        condition = (deal.condition or 'unknown').lower()
        cur_url = canonical(deal.url)
        cur_retailer = (getattr(deal, 'retailer', '') or '').strip().casefold()
        kw_anomaly = bool(re.search(r'\b(?:price\s+mistake|pricing\s+error|glitched?\s+price)\b', f'{deal.title} {getattr(deal, "description", "")}', re.I))
        mod_meta = self.meta.get(model, {}) if model else {}
        win = self._history_windows(history_rows, cur_url, condition, now_ts)

        def _enrich(res):
            tier = res.get('tier', 'unvalued')
            # Explicitly populate the 3 independent valuation dimensions:
            # 1) completed_sale_ref (Tier 1)
            # 2) historical_ref (Tier 2 multi-day cross-retailer history)
            # 3) live_listing_ref (Tier 3 same-day/recent multi-retailer live asking benchmark)
            res.setdefault('completed_sale_ref', res['reference'] if (tier == 'completed_sales' and not res.get('account_orders_only')) else None)
            res.setdefault('historical_ref', res['reference'] if (tier == 'observed_history' and not res.get('promo_biased') and not res.get('single_source_bias')) else None)
            res.setdefault('live_listing_ref', res['reference'] if tier == 'cross_retailer_live' else None)
            res.setdefault(
                'market_ref',
                res['reference']
                if (
                    (tier == 'completed_sales' and not res.get('account_orders_only'))
                    or (tier == 'observed_history' and not res.get('single_source_bias'))
                    or (tier == 'cross_retailer_live' and res.get('source_count', 0) >= 2)
                )
                else None,
            )
            mref = res.get('market_ref')
            res.setdefault('market_range_low', res.get('lower') if mref is not None else None)
            res.setdefault('market_range_high', res.get('upper') if mref is not None else None)
            res.setdefault('recent_sold_avg', res.get('avg_price'))
            res.setdefault('recent_sold_median', res.get('median_price') if 'median_price' in res else (res.get('reference') if res.get('tier') == 'completed_sales' and not res.get('account_orders_only') else None))
            res['hist_30d_ref'] = win['hist_30d_ref']
            res['hist_90d_ref'] = win['hist_90d_ref']
            res['hist_min_all'] = win['hist_min_all'] if win['hist_min_all'] is not None else res.get('min_price')
            if mref is not None and current_total is not None and current_total >= 0 and mref > current_total:
                res['savings_vs_market'] = (mref - current_total).quantize(Decimal('.01'))
                res['discount_vs_market'] = ((1 - current_total / mref) * 100)
            else:
                res['savings_vs_market'] = None
                res['discount_vs_market'] = None
            res['official_msrp'] = msrp
            res['category'] = mod_meta.get('category', getattr(deal, 'category', 'general_tech'))
            res['release_date'] = mod_meta.get('release_date', '')
            res['hardware'] = mod_meta.get('hardware')
            res['default_max_price'] = mod_meta.get('default_max_price')
            res['kit_variant'] = mod_meta.get('kit_variant', '')
            res['compat_status'] = mod_meta.get('compat_status', '')
            sticks = mod_meta.get('sticks')
            res['sticks'] = sticks
            if sticks and current_total is not None and current_total >= 0:
                res['per_stick_price'] = (current_total / Decimal(str(sticks))).quantize(Decimal('.01'))
            else:
                res['per_stick_price'] = None
            return res

        # Ensure estimate() sees acquired cost cleanly only if provided
        tier1 = self.estimate(deal)
        if tier1 is not None:
            tier1['msrp_discount'] = msrp_disc
            return _enrich(tier1)

        if not deal.restricted and deal.currency == 'USD':
            res_bm = self.evaluate_research(deal, research_rows=research_rows, model=model, condition=condition, current_total=current_total, msrp_disc=msrp_disc, kw_anomaly=kw_anomaly)
            if res_bm is not None:
                return _enrich(res_bm)

        def _unvalued():
            return _enrich({
                'tier': 'unvalued',
                'tier_rank': 4,
                'label': 'Unvalued | 市场参考价暂不可用（暂无足够独立多天历史或市场成交样本）',
                'model': model,
                'condition': condition,
                'reference': None,
                'lower': None,
                'upper': None,
                'min_price': None,
                'n': 0,
                'source_count': 0,
                'sources': [],
                'days': 0,
                'distinct_days': 0,
                'observed_span_days': 0,
                'freshness_days': None,
                'discount': None,
                'conservative_discount': None,
                'market_discount': None,
                'history_discount': None,
                'msrp_discount': msrp_disc,
                'anomaly_signal': kw_anomaly,
                'confidence': 'unvalued',
                'is_hist_low': False,
            })

        if deal.restricted or deal.currency != 'USD' or current_total is None or condition not in CONDITIONS:
            return _unvalued()

        # Tier 2: Accumulated SQLite observed price history (strictly same condition, self-excluded).
        # CRITICAL ANTI-BIAS: Separate price persistence (days observed) from market representativeness
        # (independent items / independent retailers). Observing the SAME canonical_url across multiple days
        # is 1 item with multi-day persistence, NEVER multiple independent market price samples!
        if history_rows:
            cur_role = (getattr(deal, 'price_role', '') or '').lower()
            by_item = {}
            all_timestamps = []
            cutoff_recent = now_ts - 30 * 86400
            for row in history_rows:
                if (row.get('condition') or '').lower() != condition:
                    continue
                rc_url = row.get('canonical_url') or ''
                if rc_url == cur_url:
                    continue
                row_pt = (row.get('price_type') or '').lower()
                if row_pt in ('auction_current_bid', 'tradein_buyback', 'official_msrp'):
                    continue
                role = (row.get('price_role') or 'promo_listing').lower()
                # Strictly separate dealer_used from used_p2p and outlet_refurb
                if cur_role == 'dealer_used' and role != 'dealer_used':
                    continue
                if cur_role == 'used_p2p' and role == 'dealer_used':
                    continue
                val = amount(row.get('total')) or amount(row.get('price'))
                if val is None:
                    continue
                obs_ts = int(row.get('observed_at', 0))
                vendor = (row.get('retailer') or row.get('source') or '').strip()
                vnorm = vendor.casefold()
                if cur_retailer and vnorm == cur_retailer and val == current_total and abs(now_ts - obs_ts) <= 3 * 86400:
                    continue
                all_timestamps.append(obs_ts)
                # Deduplicate by canonical_url so the same listing across days counts as 1 independent item
                item_key = rc_url if rc_url else (vnorm or row.get('source', ''), str(val), role)
                prev = by_item.get(item_key)
                if prev is None or obs_ts > prev[2]:
                    by_item[item_key] = (val, vendor or row.get('source', 'history'), obs_ts, role, rc_url)

            all_obs = list(by_item.values())
            non_promo = [x for x in all_obs if x[3] in ('regular_retail', 'outlet_refurb', 'dealer_used', 'used_p2p')]
            use_obs = non_promo if len(non_promo) >= self.history_minimum else all_obs
            is_promo_biased = not (len(non_promo) >= self.history_minimum)

            if len(use_obs) >= self.history_minimum:
                hist_vals = [x[0] for x in use_obs]
                hist_sources = sorted({x[1] for x in use_obs if x[1]})
                obs_timestamps = [x[2] for x in use_obs]
                distinct_items = len(use_obs)
                distinct_retailers = len(hist_sources)
                # Price persistence measured across all matching observations
                day_set = {datetime.fromtimestamp(t, tz=timezone.utc).strftime('%Y-%m-%d') for t in (all_timestamps or obs_timestamps)}
                distinct_utc_days = len(day_set)
                span_days = max(1, (max(all_timestamps or obs_timestamps) - min(all_timestamps or obs_timestamps)) // 86400 + 1)
                freshness_days = max(0, (now_ts - max(obs_timestamps)) // 86400)
                # Single-platform concentration check
                vendor_counts = {}
                for x in use_obs:
                    vendor_counts[x[1]] = vendor_counts.get(x[1], 0) + 1
                max_share = max(vendor_counts.values()) / max(1, distinct_items)
                single_source_bias = distinct_retailers < 2 or max_share > 0.85

                # Strictly separate multi-day history from same-day cross-retailer quotes!
                if distinct_utc_days >= 2:
                    recent_vals = [x[0] for x in use_obs if x[2] >= cutoff_recent]
                    stats = summarize_prices(hist_vals, current_total)
                    if stats['spread'] <= Decimal('.45') and freshness_days <= 60:
                        recent_med = statistics.median(sorted(recent_vals)) if recent_vals else stats['median']
                        if is_promo_biased:
                            conf = 'low'
                            label = '本库促销观测历史价（含促销选择偏差，非常态零售价）'
                        elif single_source_bias:
                            conf = 'low'
                            label = '本库单一平台/卖家观测历史价（市场代表性不足，仅供参考）'
                        elif distinct_items >= 8 and distinct_retailers >= 2 and span_days >= 14 and freshness_days <= 14:
                            conf = 'high'
                            label = '本库多平台独立样本常态观测历史价'
                        elif distinct_items >= 5 and distinct_retailers >= 2 and distinct_utc_days >= 3 and freshness_days <= 30:
                            conf = 'medium'
                            label = '本库跨平台独立样本常态观测历史价'
                        else:
                            conf = 'low'
                            label = '本库短期/少样本观测历史价'
                        cons_disc = stats['conservative_discount']
                        anomaly = kw_anomaly or bool(not is_promo_biased and not single_source_bias and cons_disc is not None and cons_disc >= Decimal('35') and distinct_utc_days >= 3)
                        return _enrich({
                            'tier': 'observed_history',
                            'tier_rank': 2,
                            'label': label,
                            'model': model or row_model_label(history_rows),
                            'condition': condition,
                            'reference': stats['median'],
                            'lower': stats['lower'],
                            'upper': stats['upper'],
                            'min_price': stats['min_price'],
                            'recent_reference': recent_med,
                            'n': distinct_items,
                            'distinct_items': distinct_items,
                            'source_count': distinct_retailers,
                            'sources': hist_sources,
                            'days': self.history_days,
                            'distinct_days': distinct_utc_days,
                            'observed_span_days': span_days,
                            'freshness_days': freshness_days,
                            'single_source_bias': single_source_bias,
                            'discount': stats['discount'],
                            'conservative_discount': cons_disc,
                            'market_discount': None,
                            'history_discount': cons_disc,
                            'msrp_discount': msrp_disc,
                            'anomaly_signal': anomaly,
                            'confidence': conf,
                            'is_hist_low': current_total <= stats['min_price'],
                            'promo_biased': is_promo_biased,
                        })

        # Tier 3: Current Market Listing Benchmark (same-day / recent multi-retailer comparable listings;
        # forms an immediate current-market asking baseline when >=2 distinct retailers exist without waiting
        # multiple calendar days, while clearly marking evidence type as live asking, NOT completed sale or history).
        if model and peer_rows and cur_retailer:
            dedup_peers = {}
            peer_ts = []
            for row in peer_rows:
                if (row.get('condition') or '').lower() != condition:
                    continue
                if row.get('canonical_url') == cur_url:
                    continue
                row_pt = (row.get('price_type') or '').lower()
                if row_pt in ('auction_current_bid', 'tradein_buyback', 'official_msrp'):
                    continue
                val = amount(row.get('total')) or amount(row.get('price'))
                if val is None:
                    continue
                vendor = (row.get('retailer') or '').strip()
                vnorm = vendor.casefold()
                if not vnorm or vnorm == cur_retailer:
                    continue
                dedup_peers[(vnorm, row.get('canonical_url') or str(val))] = (val, vendor, row.get('price_role') or 'promo_listing')
                peer_ts.append(int(row.get('observed_at', now_ts)))
            if dedup_peers:
                peer_vals = [x[0] for x in dedup_peers.values()]
                peer_vendors = sorted({x[1] for x in dedup_peers.values()})
                all_roles = {x[2] for x in dedup_peers.values()}
                stats = summarize_prices(peer_vals, current_total)
                if len(peer_vals) == 1 or stats['spread'] <= Decimal('.45'):
                    # Distinct retailers >=2 (or >=3 listings across >=2 retailers) yields medium live-listing confidence
                    is_multi_retailer = len(peer_vendors) >= 2
                    conf = 'medium' if (is_multi_retailer and len(peer_vals) >= 2) else 'low'
                    role_txt = (
                        '同型号跨零售商多商家常态挂牌市价基准（非成交价/非长期历史）'
                        if (is_multi_retailer and all_roles <= {'regular_retail', 'outlet_refurb', 'dealer_used'})
                        else ('同型号跨零售商挂牌比价基准（含促销或单日样本，非成交价）' if is_multi_retailer else '同型号跨零售商单对家实时比价（样本有限，非长期历史）')
                    )
                    fresh = max(0, (now_ts - max(peer_ts)) // 86400) if peer_ts else 0
                    cons_disc = stats['conservative_discount']
                    anomaly = kw_anomaly or bool(is_multi_retailer and cons_disc is not None and cons_disc >= Decimal('40'))
                    return _enrich({
                        'tier': 'cross_retailer_live',
                        'tier_rank': 3,
                        'label': role_txt,
                        'model': model,
                        'condition': condition,
                        'reference': stats['median'],
                        'live_listing_ref': stats['median'],
                        'lower': stats['min_price'],
                        'upper': stats['max_price'],
                        'min_price': stats['min_price'],
                        'n': len(peer_vals),
                        'distinct_items': len(peer_vals),
                        'source_count': len(peer_vendors),
                        'sources': peer_vendors,
                        'days': 3,
                        'distinct_days': 1,
                        'observed_span_days': 1,
                        'freshness_days': fresh,
                        'discount': stats['discount'],
                        'conservative_discount': cons_disc,
                        'market_discount': None,
                        'history_discount': None,
                        'peer_discount': cons_disc,
                        'msrp_discount': msrp_disc,
                        'anomaly_signal': anomaly,
                        'confidence': conf,
                        'is_hist_low': current_total < stats['min_price'],
                        'promo_biased': 'promo_listing' in all_roles,
                    })

        return _unvalued()


def classify_hardware_role(title, description='', model_meta=None):
    """Strictly separate discrete >=24GB VRAM, unified >=32GB memory, regular DDR4/DDR5 RAM, and x86 homelab nodes."""
    text = f'{title} {description}'.lower()
    hw = (model_meta or {}).get('hardware') or {}
    cat = (model_meta or {}).get('category', '')
    if hw.get('vram_gb'):
        return {'role': 'vram_discrete', 'verified_inference': False, 'note': f"独立显存 {hw['vram_gb']}GB ({hw.get('architecture','')})"}
    if hw.get('unified_mem_gb') and cat == 'unified_ai_pc':
        return {'role': 'unified_memory', 'verified_inference': False, 'note': f"统一内存 {hw['unified_mem_gb']}GB ({hw.get('architecture','')})"}
    if cat == 'budget_homelab':
        return {'role': 'homelab_x86', 'verified_inference': False, 'note': '低功耗 x86-64 Homelab 节点（非大模型主力）'}
    has_32_plus = bool(re.search(r'\b(?:32|48|64|96|128)\s*gb\b', text))
    is_unified_silicon = bool(re.search(r'\b(?:apple\s+m[1-9]|m[1-9]\s*(?:pro|max|ultra)|ryzen\s+ai\s+max|strix\s+halo|dgx\s+spark|gb10)\b', text))
    if has_32_plus and not is_unified_silicon and re.search(r'\b(?:ddr[45]|so-?dimm|ram|memory|pc|laptop|desktop|workstation|mini)\b', text):
        return {'role': 'regular_ram_excluded', 'verified_inference': False, 'note': '仅具备普通系统内存（非统一内存），不认定可高效运行27B本地模型'}
    return {'role': cat or 'general_tech', 'verified_inference': False, 'note': ''}


def row_model_label(rows):
    for r in rows:
        if r.get('model_id'):
            return r['model_id']
    return 'same-url'
