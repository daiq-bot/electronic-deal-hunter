#!/usr/bin/env python3
"""ElectronicDealHunter Historical Market Price Data Backfill & Free-Quota Manager.

Core guarantees:
1. Strictly isolates all 9 historical price evidence categories:
   - used_sold / auction_sold (historical completed sales)
   - used_listing (historical normal listings)
   - new_retail (historical regular retail)
   - new_promo (historical promo)
   - oem_refurb / third_party_refurb (historical refurb)
   - dealer_used (historical dealer used)
   - hist_low (historical observed low)
   - aggregate_stats (aggregate-only table; NEVER expanded into individual rows)
   - price_index (aggregate-only table; NEVER expanded into individual rows)
2. Best Offer separation: distinguishes accepted_verified vs asking_unverified.
3. Temporal integrity: preserves original observed_at AND imported_at; old data NEVER pretends to be current market price.
4. Data hygiene: downgrades/isolates rows missing model_id, condition, shipping, USD currency, or exact date.
5. Idempotency: obs_hash / agg_hash UNIQUE + INSERT OR IGNORE; re-running produces 0 duplicates and never overwrites existing DB rows.
6. Free-tier quota enforcement: hard monthly caps with safety buffers; NEVER auto-purchases credits or upgrades plans.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
from statistics import median
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from migrate_db import migrate
from valuation import CONDITIONS, Valuator, amount, summarize_prices

INDIVIDUAL_EVIDENCE_TYPES = {
    'used_sold',
    'auction_sold',
    'used_listing',
    'new_retail',
    'new_promo',
    'oem_refurb',
    'third_party_refurb',
    'dealer_used',
    'hist_low',
}
AGGREGATE_ONLY_TYPES = {'aggregate_stats', 'price_index'}
ALL_EVIDENCE_TYPES = INDIVIDUAL_EVIDENCE_TYPES | AGGREGATE_ONLY_TYPES
BEST_OFFER_STATUSES = {'none', 'accepted_verified', 'asking_unverified'}

EVIDENCE_TO_PRICE_ROLE = {
    'new_retail': 'regular_retail',
    'new_promo': 'promo_listing',
    'oem_refurb': 'outlet_refurb',
    'third_party_refurb': 'outlet_refurb',
    'dealer_used': 'dealer_used',
    'used_listing': 'used_p2p',
    'hist_low': 'promo_listing',
}

# Hard safety caps strictly below each provider's free monthly quota (zero paid spend)
FREE_QUOTA_DEFAULTS = {
    'compsniper': {'monthly_call_limit': 90, 'monthly_credit_limit': 0, 'tier_note': '100 free calls/mo (10-call safety buffer)'},
    'apish_pcpartpicker': {'monthly_call_limit': 0, 'monthly_credit_limit': 900, 'tier_note': '1,000 free credits/mo (100-credit safety buffer)'},
    'waltrack': {'monthly_call_limit': 180, 'monthly_credit_limit': 0, 'tier_note': '200 free REST API calls/mo, 30d history (20-call safety buffer)'},
}

# Previously imported snapshot identifiers. The repository's MIT code license does not license its data.
DOCYX_COMMIT_SNAPSHOTS = [
    ('06ffc8eec0', '2025-07-23T19:28:43Z'),
    ('f810caf26b', '2024-05-14T23:32:01Z'),
    ('81f17f0360', '2024-03-27T23:38:38Z'),
    ('bd84e3fbeb', '2024-02-21T02:04:10Z'),
    ('d7c3d7f603', '2024-01-20T23:31:18Z'),
    ('40f99bb254', '2023-12-17T23:46:04Z'),
    ('7e62fbb545', '2023-11-16T17:29:51Z'),
    ('5bc9f76958', '2023-10-22T00:14:22Z'),
    ('333e9a1cd5', '2023-09-12T16:31:58Z'),
    ('2037a1a167', '2023-08-07T03:22:38Z'),
]

TECHFUEL_ARCHIVES = {
    kind: f'https://techfuelhq.com/data/{kind}-price-observations.csv'
    for kind in ('gpu', 'ram', 'ssd', 'hdd')
}
TECHFUEL_SOURCE = 'techfuelhq_retail_observations'
TECHFUEL_LICENSE = 'CC BY 4.0 - TechFuelHQ (https://techfuelhq.com/data/)'

PRIORITY_BACKFILL_QUERIES = [
    'RTX 3090 24GB',
    'RTX 3090 Ti 24GB',
    'RTX 4090 24GB',
    'RTX 5090 32GB',
    'RX 7900 XTX 24GB',
    'RTX A5000 24GB',
    'RTX A6000 48GB',
    'RTX 6000 Ada 48GB',
    'Radeon PRO W7900 48GB',
    '16GB DDR5 4800 SO-DIMM',
    'Mac Studio 32GB',
    'MacBook Pro 36GB',
    'iPad Pro M4',
    'Sony FE 24-70mm f/2.8 GM II',
    'Sony A7 IV body',
    'DJI Mini 4 Pro',
    'HP T640 thin client',
    'Dell OptiPlex Micro',
]

CONDITION_MAP = {
    'new': 'new',
    'brand new': 'new',
    'brand_new': 'new',
    'open box': 'open_box',
    'open-box': 'open_box',
    'open_box': 'open_box',
    'refurbished': 'refurbished',
    'certified refurbished': 'refurbished',
    'certified - refurbished': 'refurbished',
    'seller refurbished': 'refurbished',
    'manufacturer refurbished': 'refurbished',
    'excellent - refurbished': 'refurbished',
    'very good - refurbished': 'refurbished',
    'good - refurbished': 'refurbished',
    'used - like new': 'used_excellent',
    'like new': 'used_excellent',
    'used_excellent': 'used_excellent',
    'mint': 'used_excellent',
    'used': 'used_good',
    'pre-owned': 'used_good',
    'pre_owned': 'used_good',
    'used - very good': 'used_good',
    'used - good': 'used_good',
    'used_good': 'used_good',
    'used - acceptable': 'used_fair',
    'used_fair': 'used_fair',
    'fair': 'used_fair',
}


def normalize_condition(raw):
    key = ' '.join(str(raw or '').strip().lower().split())
    if key in CONDITIONS:
        return key
    return CONDITION_MAP.get(key, 'unknown')


def parse_timestamp(raw):
    """Parse ISO-8601 date/datetime or unix epoch into UTC integer timestamp. Returns None if invalid."""
    if raw is None or raw == '':
        return None
    if isinstance(raw, (int, float)):
        ts = int(raw)
        if ts > 10_000_000_000:
            ts //= 1000
        return ts if 946684800 <= ts <= 4_102_444_800 else None
    s = str(raw).strip()
    if s.isdigit():
        ts = int(s)
        if ts > 10_000_000_000:
            ts //= 1000
        return ts if 946684800 <= ts <= 4_102_444_800 else None
    try:
        if len(s) == 10 and s[4] == '-' and s[7] == '-':
            dt = datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def http_get_text(url, headers=None, timeout=25):
    """Polite HTTP GET with optional curl fallback on Windows SSL store issues."""
    hdrs = {'User-Agent': 'ElectronicDealHunter/1.0 (historical-backfill)'}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            content = resp.read(8 * 1024 * 1024 + 1)
            if len(content) > 8 * 1024 * 1024:
                raise ValueError('backfill response exceeded byte limit')
            return content.decode('utf-8-sig', 'strict')
    except urllib.error.URLError as e:
        if not headers and 'CERTIFICATE_VERIFY_FAILED' in str(e) and os.name == 'nt':
            cmd = ['curl.exe', '-fsSL', '--max-time', str(timeout), '-A', hdrs['User-Agent']]
            cmd.append(url)
            res = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
            if res.returncode == 0:
                return res.stdout
            raise RuntimeError(f'curl failed ({res.returncode}): {res.stderr.strip()[:200]}') from e
        raise


class FreeQuotaManager:
    """Enforces hard monthly free-tier API caps and one-time-backfill tracking in SQLite."""

    def __init__(self, db_conn):
        self.db = db_conn

    @staticmethod
    def period_key(now_dt=None):
        dt = now_dt or datetime.now(timezone.utc)
        return dt.strftime('%Y-%m')

    def _ensure_row(self, provider, period):
        cfg = FREE_QUOTA_DEFAULTS.get(provider, {'monthly_call_limit': 50, 'monthly_credit_limit': 0})
        self.db.execute(
            '''INSERT OR IGNORE INTO backfill_quota
               (provider, period_key, calls_used, credits_used, monthly_call_limit, monthly_credit_limit, last_call_at, completed_keys_json)
               VALUES (?, ?, 0, 0, ?, ?, 0, '[]')''',
            (provider, period, cfg['monthly_call_limit'], cfg['monthly_credit_limit']),
        )

    def status(self, provider, now_dt=None):
        period = self.period_key(now_dt)
        self._ensure_row(provider, period)
        row = self.db.execute(
            '''SELECT calls_used, credits_used, monthly_call_limit, monthly_credit_limit, last_call_at, completed_keys_json
               FROM backfill_quota WHERE provider=? AND period_key=?''',
            (provider, period),
        ).fetchone()
        completed = json.loads(row[5] or '[]')
        return {
            'provider': provider,
            'period': period,
            'calls_used': row[0],
            'credits_used': row[1],
            'monthly_call_limit': row[2],
            'monthly_credit_limit': row[3],
            'last_call_at': row[4],
            'completed_keys': completed,
        }

    def can_spend(self, provider, calls=1, credits=0, now_dt=None):
        st = self.status(provider, now_dt)
        if st['monthly_call_limit'] > 0 and st['calls_used'] + calls > st['monthly_call_limit']:
            return False, f"{provider} monthly free call cap reached ({st['calls_used']}/{st['monthly_call_limit']})"
        if st['monthly_credit_limit'] > 0 and st['credits_used'] + credits > st['monthly_credit_limit']:
            return False, f"{provider} monthly free credit cap reached ({st['credits_used']}/{st['monthly_credit_limit']})"
        return True, 'ok'

    def is_key_completed(self, provider, key, now_dt=None):
        return key in self.status(provider, now_dt)['completed_keys']

    def record_spend(self, provider, calls=1, credits=0, completed_key=None, now_dt=None):
        period = self.period_key(now_dt)
        st = self.status(provider, now_dt)
        completed = list(st['completed_keys'])
        if completed_key and completed_key not in completed:
            completed.append(completed_key)
        now_ts = int((now_dt or datetime.now(timezone.utc)).timestamp())
        self.db.execute(
            '''UPDATE backfill_quota
               SET calls_used = calls_used + ?,
                   credits_used = credits_used + ?,
                   last_call_at = ?,
                   completed_keys_json = ?
               WHERE provider=? AND period_key=?''',
            (calls, credits, now_ts, json.dumps(completed, ensure_ascii=False), provider, period),
        )
        self.db.commit()

    def reserve_compsniper(self, period, observed_used, now_ts):
        """Reserve against the greater of the provider total and local reservations."""
        with self.db:
            self._ensure_row('compsniper', period)
            result = self.db.execute(
                """UPDATE backfill_quota
                   SET calls_used=max(calls_used, ?)+1, last_call_at=?
                   WHERE provider='compsniper' AND period_key=?
                     AND max(calls_used, ?) < min(monthly_call_limit, ?)""",
                (observed_used, now_ts, period, observed_used, FREE_QUOTA_DEFAULTS['compsniper']['monthly_call_limit']),
            )
        return bool(result.rowcount)


class BackfillStore:
    """Idempotent historical backfill writer with strict evidence-type isolation and hygiene checks."""

    def __init__(self, db_path, catalog_path, sales_path=None):
        self.db_path = Path(db_path)
        self.catalog_path = Path(catalog_path)
        self.sales_path = Path(sales_path) if sales_path else None
        migrate(self.db_path)
        self.db = sqlite3.connect(str(self.db_path), timeout=30.0)
        self.db.execute('PRAGMA busy_timeout=30000')
        self.db.row_factory = sqlite3.Row
        self.quota = FreeQuotaManager(self.db)
        empty_sales = self.sales_path if (self.sales_path and self.sales_path.is_file()) else self.db_path.parent / '_empty_sales.json'
        if not empty_sales.is_file():
            empty_sales.parent.mkdir(parents=True, exist_ok=True)
            empty_sales.write_text('[]\n', encoding='utf8')
        try:
            self.valuator = Valuator({'catalog': str(self.catalog_path), 'sales': str(empty_sales)})
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _compute_obs_hash(self, source, raw_ref, model_id, evidence_type, observed_at, price_str):
        payload = f'{source}|{raw_ref}|{model_id}|{evidence_type}|{observed_at}|{price_str}'
        return hashlib.sha256(payload.encode('utf-8')).hexdigest()

    def insert_record(self, rec, sync_price_history=False):
        """Validate, classify, and idempotently insert a single historical observation."""
        ev_type = str(rec.get('evidence_type') or '').strip().lower()
        if ev_type in AGGREGATE_ONLY_TYPES:
            raise ValueError(f'{ev_type} MUST use insert_aggregate(), NEVER expand into individual rows!')
        if ev_type not in INDIVIDUAL_EVIDENCE_TYPES:
            raise ValueError(f'Unknown individual evidence_type: {ev_type}')

        price = amount(rec.get('price'))
        if price is None:
            return {'status': 'rejected', 'reason': 'invalid_price'}

        shipping = amount(rec.get('shipping'), zero=True) if rec.get('shipping') is not None and rec.get('shipping') != '' else None
        currency = str(rec.get('currency') or 'USD').strip().upper()
        title = ' '.join(str(rec.get('title') or '').split())
        if not title:
            return {'status': 'rejected', 'reason': 'missing_title'}

        model_id = str(rec.get('model_id') or '').strip()
        if not model_id:
            model_id = self.valuator.match(title) or ''
        elif model_id not in self.valuator.catalog:
            model_id = ''

        category = self.valuator.meta.get(model_id, {}).get('category', 'general_tech') if model_id else 'general_tech'
        condition = normalize_condition(rec.get('condition'))
        obs_ts = parse_timestamp(rec.get('observed_at'))
        imp_ts = int(rec.get('imported_at') or datetime.now(timezone.utc).timestamp())

        bo_status = str(rec.get('best_offer_status') or 'none').strip().lower()
        if bo_status not in BEST_OFFER_STATUSES:
            bo_status = 'none'

        flags = []
        isolated = 0
        confidence = str(rec.get('confidence') or 'high').strip().lower()
        if confidence not in ('high', 'medium', 'low'):
            confidence = 'low'

        if not model_id:
            flags.append('unmatched_model')
            isolated = 1
            confidence = 'low'
        if currency != 'USD':
            flags.append(f'non_usd:{currency}')
            isolated = 1
            confidence = 'low'
        if obs_ts is None:
            flags.append('missing_observed_at')
            isolated = 1
            confidence = 'low'
            obs_ts = 0
        if condition not in CONDITIONS:
            flags.append('unknown_condition')
            isolated = 1
            confidence = 'low'
        if shipping is None:
            flags.append('shipping_unknown')
            if confidence == 'high':
                confidence = 'medium'
        if bo_status == 'asking_unverified':
            flags.append('best_offer_asking_unverified')
            isolated = 1
            confidence = 'low'

        extra_flags = [f.strip() for f in str(rec.get('quality_flags') or '').split(';') if f.strip()]
        flags.extend(f for f in extra_flags if f not in flags)

        total = (price + shipping).quantize(Decimal('.01')) if shipping is not None else None
        source = str(rec.get('source') or 'backfill').strip()
        retailer = str(rec.get('retailer') or source).strip()
        raw_ref = str(rec.get('raw_ref') or title).strip()
        obs_hash = self._compute_obs_hash(source, raw_ref, model_id, ev_type, obs_ts, str(price))

        cur = self.db.execute(
            '''INSERT OR IGNORE INTO historical_backfill_records
               (obs_hash, model_id, category, title, source, retailer, condition, evidence_type,
                price, shipping, total, currency, best_offer_status, observed_at, imported_at,
                confidence, quality_flags, license, raw_ref, isolated)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (
                obs_hash, model_id, category, title, source, retailer, condition, ev_type,
                str(price), str(shipping) if shipping is not None else None,
                str(total) if total is not None else None, currency, bo_status,
                obs_ts, imp_ts, confidence, ';'.join(flags),
                str(rec.get('license') or '').strip(), raw_ref, isolated,
            ),
        )
        inserted = cur.rowcount > 0

        ph_inserted = False
        if inserted and sync_price_history and not isolated and ev_type in EVIDENCE_TO_PRICE_ROLE:
            # Never fabricate shipping=$0; store shipping=NULL if unknown and keep original observed_at
            ph_total = str(total) if total is not None else str(price)
            ph_url = raw_ref if raw_ref.startswith('http') else f'https://backfill.local/{source}/{obs_hash[:16]}'
            ph_cur = self.db.execute(
                '''INSERT OR IGNORE INTO price_history
                   (obs_hash, model_id, canonical_url, title, source, retailer, condition,
                    price, shipping, total, currency, promo_reference, observed_at, price_role, official_msrp)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (
                    obs_hash, model_id, ph_url, title, f'Backfill:{source}', retailer, condition,
                    str(price), str(shipping) if shipping is not None else None,
                    ph_total, currency, None, obs_ts, EVIDENCE_TO_PRICE_ROLE[ev_type], None,
                ),
            )
            ph_inserted = ph_cur.rowcount > 0

        return {
            'status': 'inserted' if inserted else 'duplicate',
            'obs_hash': obs_hash,
            'model_id': model_id,
            'isolated': bool(isolated),
            'confidence': confidence,
            'price_history_inserted': ph_inserted,
        }

    def insert_aggregate(self, agg):
        """Store aggregate statistics or price indices WITHOUT expanding into fabricated individual rows."""
        ev_type = str(agg.get('evidence_type') or 'aggregate_stats').strip().lower()
        if ev_type not in AGGREGATE_ONLY_TYPES:
            raise ValueError(f'insert_aggregate only accepts {AGGREGATE_ONLY_TYPES}, got {ev_type}')
        source = str(agg.get('source') or '').strip()
        if not source:
            return {'status': 'rejected', 'reason': 'missing_source'}
        model_id = str(agg.get('model_id') or '').strip()
        if model_id and model_id not in self.valuator.catalog:
            model_id = ''
        category = self.valuator.meta.get(model_id, {}).get('category', 'general_tech') if model_id else str(agg.get('category') or 'general_tech')
        condition = normalize_condition(agg.get('condition'))
        date_start = str(agg.get('date_start') or '').strip()
        date_end = str(agg.get('date_end') or '').strip()
        window_label = str(agg.get('window_label') or '').strip()
        specs = str(agg.get('specs') or '').strip()
        payload = f'{source}|{ev_type}|{model_id}|{specs}|{condition}|{window_label}|{date_start}|{date_end}'
        agg_hash = hashlib.sha256(payload.encode('utf-8')).hexdigest()
        imp_ts = int(agg.get('imported_at') or datetime.now(timezone.utc).timestamp())

        def _opt_amt(v):
            a = amount(v)
            return str(a) if a is not None else None

        cur = self.db.execute(
            '''INSERT OR IGNORE INTO historical_aggregates
               (agg_hash, model_id, category, specs, condition, evidence_type, source,
                window_label, date_start, date_end, median_price, avg_price, q1_price, q3_price,
                min_price, max_price, index_value, sample_count, currency, confidence, license, imported_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (
                agg_hash, model_id, category, specs, condition, ev_type, source,
                window_label, date_start, date_end,
                _opt_amt(agg.get('median_price')), _opt_amt(agg.get('avg_price')),
                _opt_amt(agg.get('q1_price')), _opt_amt(agg.get('q3_price')),
                _opt_amt(agg.get('min_price')), _opt_amt(agg.get('max_price')),
                str(agg.get('index_value')) if agg.get('index_value') is not None else None,
                int(agg.get('sample_count') or 0),
                str(agg.get('currency') or 'USD').upper(),
                str(agg.get('confidence') or 'low').lower(),
                str(agg.get('license') or '').strip(),
                imp_ts,
            ),
        )
        return {'status': 'inserted' if cur.rowcount > 0 else 'duplicate', 'agg_hash': agg_hash}

    def sync_completed_sales_to_json(self, sales_path=None):
        """Export verified, non-isolated historical completed sales (used_sold/auction_sold) to sales.json idempotently."""
        dest = Path(sales_path or self.sales_path)
        existing = json.loads(dest.read_text(encoding='utf8')) if dest.is_file() else []
        seen_ids = {r.get('transaction_id') for r in existing if isinstance(r, dict)}
        seen_ev = {(r.get('evidence_source'), r.get('evidence_ref')) for r in existing if isinstance(r, dict)}
        rows = self.db.execute(
            '''SELECT obs_hash, model_id, condition, price, shipping, observed_at, source, raw_ref
               FROM historical_backfill_records
               WHERE isolated = 0
                 AND evidence_type IN ('used_sold', 'auction_sold')
                 AND best_offer_status != 'asking_unverified'
                 AND shipping IS NOT NULL
                 AND currency = 'USD'
                 AND observed_at > 0'''
        ).fetchall()
        added = 0
        for r in rows:
            tid = f"bf-{r['obs_hash'][:20]}"
            ev = (f"backfill:{r['source']}", r['raw_ref'] or r['obs_hash'][:16])
            if tid in seen_ids or ev in seen_ev:
                continue
            dt_str = datetime.fromtimestamp(int(r['observed_at']), tz=timezone.utc).strftime('%Y-%m-%d')
            existing.append({
                'transaction_id': tid,
                'model': r['model_id'],
                'condition': r['condition'],
                'date': dt_str,
                'price': float(r['price']),
                'shipping': float(r['shipping']),
                'currency': 'USD',
                'kind': 'completed_sale',
                'authorized': True,
                'restricted': False,
                'tax_excluded': True,
                'evidence_source': ev[0],
                'evidence_ref': ev[1],
                'market_representativeness': 'market_wide',
                'synthetic': False,
            })
            seen_ids.add(tid)
            seen_ev.add(ev)
            added += 1
        if added:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + '\n', encoding='utf8')
        return {'added': added, 'total': len(existing)}


def backfill_docyx_pcpartpicker(store, snapshots=None, sync_price_history=True, *, authorized_data=False):
    """Import old PCPartPicker snapshots only with separate upstream data authorization."""
    if not authorized_data:
        return {'source': 'docyx/pc-part-dataset', 'status': 'upstream_data_permission_required', 'inserted': 0}
    snaps = snapshots or DOCYX_COMMIT_SNAPSHOTS
    stats = {
        'source': 'docyx/pc-part-dataset',
        'license': 'separate upstream authorization required',
        'snapshots_fetched': 0,
        'raw_rows': 0,
        'matched_rows': 0,
        'inserted': 0,
        'duplicates': 0,
        'price_history_inserted': 0,
        'models': set(),
        'date_min': None,
        'date_max': None,
    }
    for sha, iso_date in snaps:
        obs_ts = parse_timestamp(iso_date)
        date_only = iso_date[:10]
        if stats['date_min'] is None or date_only < stats['date_min']:
            stats['date_min'] = date_only
        if stats['date_max'] is None or date_only > stats['date_max']:
            stats['date_max'] = date_only
        fetched_any = False
        for fname, kind in (('video-card.json', 'gpu'), ('memory.json', 'ram')):
            url = f'https://raw.githubusercontent.com/docyx/pc-part-dataset/{sha}/data/json/{fname}'
            try:
                rows = json.loads(http_get_text(url, timeout=25))
            except Exception:
                continue
            fetched_any = True
            for idx, item in enumerate(rows):
                stats['raw_rows'] += 1
                price = amount(item.get('price'))
                if price is None:
                    continue
                if kind == 'gpu':
                    chipset = str(item.get('chipset') or '').strip()
                    cl = chipset.lower()
                    if not any(k in cl for k in ('3090', '4090', '5090', '7900', 'a5000', 'a6000', '6000', 'w7900', 'w7800', 'a100', 'l40', 'titan', 'v100', 'p40')):
                        continue
                    name = str(item.get('name') or '').strip()
                    vram = item.get('memory')
                    vram_txt = f'{int(vram)}GB' if isinstance(vram, (int, float)) and vram > 0 else ''
                    title = f'{name} {chipset} {vram_txt}'.strip()
                else:
                    spd = item.get('speed')
                    if not (isinstance(spd, list) and len(spd) >= 2 and spd[0] == 5):
                        continue
                    name = str(item.get('name') or '').strip()
                    nl = name.lower()
                    if not any(k in nl for k in ('so-dimm', 'sodimm', 'laptop', '48c40s5', '48c40s', 'c40s5', 's5')):
                        continue
                    mods = item.get('modules')
                    spd_txt = f'DDR{spd[0]}-{spd[1]}'
                    mod_txt = f'{mods[0]}x{mods[1]}GB' if isinstance(mods, list) and len(mods) >= 2 else ''
                    title = f'{name} {spd_txt} {mod_txt}'.strip()
                model_id = store.valuator.match(title)
                if not model_id:
                    continue
                stats['matched_rows'] += 1
                res = store.insert_record(
                    {
                        'model_id': model_id,
                        'title': title,
                        'source': 'docyx_pcpartpicker',
                        'retailer': 'PCPartPicker US Archive',
                        'condition': 'new',
                        'evidence_type': 'new_retail',
                        'price': str(price),
                        'shipping': None,  # PCPartPicker JSON does not break out shipping
                        'currency': 'USD',
                        'observed_at': obs_ts,
                        'confidence': 'medium',
                        'quality_flags': 'historical_snapshot_archive',
                        'license': 'separate upstream authorization',
                        'raw_ref': f'docyx/{sha}/{fname}#{idx}:{name}',
                    },
                    sync_price_history=sync_price_history,
                )
                if res['status'] == 'inserted':
                    stats['inserted'] += 1
                    stats['models'].add(model_id)
                    if res.get('price_history_inserted'):
                        stats['price_history_inserted'] += 1
                elif res['status'] == 'duplicate':
                    stats['duplicates'] += 1
        if fetched_any:
            stats['snapshots_fetched'] += 1
    store.db.commit()
    stats['matched_models_count'] = len(stats['models'])
    stats['models'] = sorted(stats['models'])
    return stats


def backfill_techfuelhq(store, *, local_dir=None):
    """Archive published USD item quotes as attributed observations, separate from market references."""
    report = {'source': TECHFUEL_SOURCE, 'files': {}, 'inserted': 0, 'duplicates': 0}
    today = datetime.now(timezone.utc).date()
    for kind, url in TECHFUEL_ARCHIVES.items():
        stats = {'rows': 0, 'excluded': {}, 'matched': 0, 'inserted': 0, 'duplicates': 0, 'models': [], 'first': '', 'last': ''}
        report['files'][kind] = stats
        try:
            raw = (Path(local_dir) / f'{kind}.csv').read_text(encoding='utf-8-sig') if local_dir else http_get_text(url)
            reader = csv.DictReader(io.StringIO(raw))
            fields = {'capture_date_utc', 'product_id', 'product_label', 'title', 'seller', 'price_usd', 'verification_status'}
            if not fields <= set(reader.fieldnames or ()):
                raise ValueError('archive columns changed')
        except (OSError, ValueError) as exc:
            stats['error'] = type(exc).__name__
            continue
        models, dates = set(), set()
        with store.db:
            for row in reader:
                stats['rows'] += 1
                day = (row['capture_date_utc'] or '').strip()
                raw_price = amount(row['price_usd'])
                title = (row['title'] or '').strip()
                label = (row['product_label'] or '').strip()
                product_id = (row['product_id'] or '').strip()
                seller = (row['seller'] or '').strip()
                if row['verification_status'] != 'retailer_feed':
                    reason = 'discovery_only'
                elif not title or not label or not product_id or not seller or raw_price is None or not parse_timestamp(day) or day > today.isoformat():
                    reason = 'missing_or_invalid_fields'
                elif re.search(r'\b(?:used|open.box|refurbished|pre.owned|for parts|bundle)\b', title, re.I):
                    reason = 'condition_or_bundle_not_comparable'
                elif kind == 'ram' and not re.search(r'\b(?:so[ -]?dimm|laptop|notebook)\b', title, re.I):
                    reason = 'no_laptop_form_factor'
                else:
                    model = store.valuator.match(label)
                    title_model = store.valuator.match(re.sub(r'\b(\d{2})G(?:D)?\b', r'\1GB', title, flags=re.I))
                    reason = '' if model and model == title_model else 'no_exact_catalog_match'
                if reason:
                    stats['excluded'][reason] = stats['excluded'].get(reason, 0) + 1
                    continue
                stats['matched'] += 1
                models.add(model)
                dates.add(day)
                ref = hashlib.sha256(f'{product_id}|{seller.casefold()}|{title.casefold()}|{day}'.encode()).hexdigest()[:20]
                result = store.insert_record({
                    'model_id': model, 'title': title, 'source': TECHFUEL_SOURCE, 'retailer': seller,
                    'condition': 'new', 'evidence_type': 'new_retail', 'price': raw_price, 'shipping': None,
                    'currency': 'USD', 'observed_at': day, 'confidence': 'low', 'license': TECHFUEL_LICENSE,
                    'quality_flags': 'archive_item_price_only;retailer_feed;stock_unknown', 'raw_ref': f'{url}#{ref}',
                }, sync_price_history=False)
                status = result['status']
                if status in ('inserted', 'duplicate'):
                    key = 'inserted' if status == 'inserted' else 'duplicates'
                    stats[key] += 1
                    report[key] += 1
        stats['models'] = sorted(models)
        if dates:
            stats['first'], stats['last'] = min(dates), max(dates)
    return report


def archive_price_windows(db, now_ts):
    """Exact model and condition archive context for item-only USD prices."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='historical_backfill_records'").fetchone():
        return {}
    by_model = {}
    for model, condition, price, observed in db.execute(
        '''SELECT model_id, condition, price, observed_at FROM historical_backfill_records
           WHERE source=? AND evidence_type='new_retail' AND isolated=0 AND observed_at<=?
           ORDER BY observed_at DESC, obs_hash''', (TECHFUEL_SOURCE, now_ts),
    ):
        by_model.setdefault((model, condition), []).append((observed, float(price)))
    windows = {}
    for key, rows in by_model.items():
        groups = {}
        for days in (7, 30, 90, 180, 365, None):
            prices = [price for observed, price in rows if days is None or observed >= now_ts - days * 86400]
            if prices:
                groups[str(days) if days else 'all'] = {
                    'count': len(prices), 'min': min(prices), 'median': median(prices), 'latest': prices[0],
                }
        windows[key] = {'source': TECHFUEL_SOURCE, 'price_basis': 'item_only_usd', 'windows_days': groups}
    return windows


class RecentCompSniperSales:
    """Use one exact-model query per eight hours. Retain only quota metadata between scans."""

    def __init__(self, ledger, request, api_key, now_ts, valid_title):
        self.ledger = ledger
        self.request = request
        self.headers = {'Authorization': f'Bearer {api_key}'}
        self.now_ts = now_ts
        self.today = datetime.fromtimestamp(now_ts, timezone.utc).date()
        self.valid_title = valid_title
        self.model = None
        self.attempted = False
        self.rows = {}
        self.counts = {'discovered': 0, 'qualified': 0, 'instant': 0, 'blocked': 0, 'errors': 0, 'evaluated': 0, 'valued': 0}

    def _load(self, model):
        self.attempted = True
        last = int(self.ledger.get_meta('last_compsniper_attempt') or 0)
        if self.now_ts - last < 8 * 3600:
            return
        self.ledger.set_meta('last_compsniper_attempt', str(self.now_ts))
        base_url = 'https://api.compsniper.com/v1'
        account = self.request(f'{base_url}/account/usage', headers=self.headers)
        limit, used, remaining = (account.get(k) for k in ('quota', 'used', 'remaining'))
        start = parse_timestamp(account.get('periodStart'))
        end = parse_timestamp(account.get('periodEnd'))
        if (account.get('plan') != 'basic' or limit != 100 or type(used) is not int or type(remaining) is not int
                or not 0 <= used < 90 or not 10 < remaining <= 100 or not start or not end
                or not start <= self.now_ts < end):
            return
        with self.ledger.lock:
            reserved = FreeQuotaManager(self.ledger.db).reserve_compsniper(str(start), used, self.now_ts)
        if not reserved:
            return
        self.model = model
        self.ledger.set_meta('last_compsniper_catalog_model', model)
        model_terms = re.sub(r'\b(?:desktop|standard|ram)\b', '', model.replace('-', ' ')).strip()
        cutoff = self.today - timedelta(days=90)
        data = self.request(f'{base_url}/scrape', {
            'keyword': model_terms, 'count': 80, 'ebaySite': 'ebay.com', 'sold': 'true',
            'bestOfferPrice': 'true', 'soldAfter': cutoff.isoformat(),
        }, headers=self.headers)
        items = data.get('items', [])
        self.counts['discovered'] = len(items)
        if data.get('matchQuality') == 'similar':
            return
        for item in items:
            condition = normalize_condition(item.get('condition'))
            title = item.get('title') or ''
            item_id = str(item.get('itemId') or '')
            seller = str(item.get('sellerUsername') or '').strip().casefold()
            ended = item.get('endedAt')
            if (not seller or condition == 'unknown' or not re.fullmatch(r'[0-9]{8,15}', item_id)
                    or item.get('listingType') != 'sold' or item.get('soldCurrency') != 'USD'
                    or not isinstance(ended, str) or not cutoff.isoformat() <= ended <= self.today.isoformat()
                    or not parse_timestamp(ended) or not self.valid_title(title, model)):
                continue
            ship = amount(item.get('shippingPrice'), True) if item.get('shippingCurrency') == 'USD' and item.get('shippingType') in ('free', 'paid') else None
            if ship is None:
                continue
            price = amount(item.get('soldPrice'))
            if item.get('bestOfferAccepted') is True:
                offer = amount(item.get('acceptedOfferPrice'))
                if item.get('acceptedOfferPriceStatus') != 'found' or offer is None or price is None or offer > price:
                    continue
                price = offer
            elif (item.get('bestOfferAccepted') not in (False, None) or
                  item.get('buyingFormat') not in ('buyItNow', 'auction') or
                  (item.get('buyingFormat') == 'auction' and not (isinstance(item.get('bidCount'), int) and item['bidCount'] > 0))):
                continue
            if price is not None:
                self.rows.setdefault(item_id, (seller, condition, price + ship, ended))
        self.counts['qualified'] = len(self.rows)

    def reference(self, deal):
        if not deal.matched_model or deal.total is None or deal.price_type != 'fixed_price' or deal.currency != 'USD':
            return None
        if not self.attempted:
            self._load(deal.matched_model)
        if deal.matched_model != self.model:
            return None
        self.counts['evaluated'] += 1
        by_seller, dates = {}, set()
        own_seller = str(getattr(deal, 'seller_id', '') or '').strip().casefold()
        own_item = str(deal.id).split('|')[1] if str(deal.id).count('|') >= 2 else str(deal.id)
        for item_id, (seller, condition, total, ended) in self.rows.items():
            if item_id == own_item or seller == own_seller or condition != (deal.condition or '').lower():
                continue
            by_seller.setdefault(seller, []).append(total)
            dates.add(ended)
        if len(by_seller) < 5 or len(dates) < 3:
            return None
        stats = summarize_prices([median(prices) for prices in by_seller.values()], deal.total)
        if stats['spread'] > Decimal('.35'):
            return None
        self.counts['valued'] += 1
        return {**stats, 'distinct_sellers': len(by_seller), 'first_sale': min(dates), 'last_sale': max(dates)}


def backfill_compsniper(store, api_key, queries=None, start_date=None, end_date=None, limit=80, *, authorized_retention=False):
    """P0 Free-Tier API (100 calls/mo): Pull eBay historical sold comps via CompSniper /v1/scrape?sold=true."""
    if not api_key:
        return {'status': 'needs_user_api_key', 'provider': 'compsniper', 'signup_url': 'https://api.compsniper.com/docs'}
    if not authorized_retention:
        return {'status': 'upstream_retention_permission_required', 'provider': 'compsniper', 'inserted': 0}
    qs = queries or PRIORITY_BACKFILL_QUERIES
    cutoff = start_date or (datetime.now(timezone.utc).date() - timedelta(days=90)).isoformat()
    summary = {
        'provider': 'compsniper', 'calls_made': 0, 'raw_items': 0, 'inserted': 0,
        'duplicates': 0, 'isolated': 0, 'aggregates': 0, 'matched_models': set(),
        'best_offer_accepted': 0, 'best_offer_unverified': 0, 'stopped_reason': '',
    }
    hdrs = {'Authorization': f'Bearer {api_key}'}
    # Re-read live remaining quota before spending
    try:
        acct = json.loads(http_get_text('https://api.compsniper.com/v1/account/usage', headers=hdrs, timeout=20))
        summary['quota_before'] = {'used': acct.get('used'), 'remaining': acct.get('remaining'), 'quota': acct.get('quota')}
        live_used = int(acct.get('used') or 0)
        if live_used >= 90:
            summary['stopped_reason'] = f'live CompSniper free cap reached ({live_used}/90 safe cap)'
            summary['matched_models'] = []
            return summary
    except Exception:
        live_used = 0

    for q in qs:
        key = f'scrape_sold:{q.lower()}'
        if store.quota.is_key_completed('compsniper', key):
            continue
        if live_used + summary['calls_made'] >= 90:
            summary['stopped_reason'] = f'live CompSniper free cap reached ({live_used + summary["calls_made"]}/90)'
            break
        ok, reason = store.quota.can_spend('compsniper', calls=1)
        if not ok:
            summary['stopped_reason'] = reason
            break
        params = {
            'keyword': q, 'ebaySite': 'ebay.com', 'sold': 'true',
            'count': min(240, int(limit)), 'bestOfferPrice': 'true',
            'soldAfter': cutoff, 'relevance': 'true',
        }
        url = 'https://api.compsniper.com/v1/scrape?' + urllib.parse.urlencode(params)
        try:
            data = json.loads(http_get_text(url, headers=hdrs, timeout=75))
        except Exception as exc:
            summary['stopped_reason'] = f'request_error:{type(exc).__name__}'
            break
        store.quota.record_spend('compsniper', calls=1, completed_key=key)
        summary['calls_made'] += 1

        # Store summary ONLY as aggregate_stats (NEVER expand into individual rows!)
        agg = data.get('summary') or {}
        if agg and (agg.get('median') or agg.get('mean')):
            store.insert_aggregate({
                'specs': q,
                'condition': 'used_good',
                'evidence_type': 'aggregate_stats',
                'source': 'compsniper_sold_summary',
                'window_label': f'{cutoff}..{end_date or datetime.now(timezone.utc).date().isoformat()}',
                'date_start': cutoff,
                'date_end': end_date or datetime.now(timezone.utc).date().isoformat(),
                'median_price': agg.get('median'),
                'avg_price': agg.get('mean'),
                'q1_price': agg.get('p25'),
                'q3_price': agg.get('p75'),
                'min_price': agg.get('min'),
                'max_price': agg.get('max'),
                'sample_count': agg.get('count') or agg.get('sampleSize') or 0,
                'confidence': 'medium',
                'license': 'CompSniper Free Tier',
            })
            summary['aggregates'] += 1

        for it in data.get('items') or data.get('results') or []:
            if not isinstance(it, dict):
                continue
            summary['raw_items'] += 1
            title = str(it.get('title') or '').strip()
            bo_acc = it.get('bestOfferAccepted')
            raw_ship = it.get('shippingPrice') if it.get('shippingPrice') is not None else it.get('shipping')
            if raw_ship is None and str(it.get('shippingType') or '').lower() == 'free':
                raw_ship = '0'
            ship_amt = amount(raw_ship, zero=True) if raw_ship is not None and raw_ship != '' else None

            if bo_acc is True:
                acc_offer = amount(it.get('acceptedOfferPrice'))
                if it.get('acceptedOfferPriceStatus') == 'found' and acc_offer is not None:
                    bo_status = 'accepted_verified'
                    use_price = str(acc_offer)
                    summary['best_offer_accepted'] += 1
                else:
                    bo_status = 'asking_unverified'
                    use_price = it.get('soldPrice') or it.get('price') or it.get('totalPrice')
                    summary['best_offer_unverified'] += 1
            else:
                bo_status = 'none'
                use_price = it.get('soldPrice') or it.get('price')
                if use_price is None and it.get('totalPrice') is not None:
                    tot_amt = amount(it.get('totalPrice'))
                    if tot_amt is not None:
                        use_price = str(tot_amt - ship_amt) if (ship_amt is not None and tot_amt > ship_amt) else str(tot_amt)

            buying_fmt = str(it.get('buyingFormat') or it.get('listingType') or '').lower()
            ev_type = 'auction_sold' if ('auction' in buying_fmt or (isinstance(it.get('bidCount'), int) and it['bidCount'] > 0)) else 'used_sold'
            obs_date = it.get('endedAt') or it.get('soldDate') or it.get('dateSold') or it.get('endDate') or it.get('date')
            res = store.insert_record({
                'title': title,
                'source': 'compsniper',
                'retailer': 'eBay Sold',
                'condition': it.get('condition') or 'unknown',
                'evidence_type': ev_type,
                'price': use_price,
                'shipping': str(ship_amt) if ship_amt is not None else None,
                'currency': it.get('soldCurrency') or it.get('currency') or agg.get('currency') or 'USD',
                'best_offer_status': bo_status,
                'observed_at': obs_date,
                'confidence': 'high',
                'license': 'CompSniper Free Tier',
                'raw_ref': str(it.get('itemId') or it.get('url') or title),
            })
            if res['status'] == 'inserted':
                summary['inserted'] += 1
                if res['isolated']:
                    summary['isolated'] += 1
                elif res.get('model_id'):
                    summary['matched_models'].add(res['model_id'])
            elif res['status'] == 'duplicate':
                summary['duplicates'] += 1
    store.db.commit()
    if store.sales_path:
        summary['sales_sync'] = store.sync_completed_sales_to_json()
    try:
        acct2 = json.loads(http_get_text('https://api.compsniper.com/v1/account/usage', headers=hdrs, timeout=20))
        summary['quota_after'] = {'used': acct2.get('used'), 'remaining': acct2.get('remaining'), 'quota': acct2.get('quota')}
    except Exception:
        pass
    summary['matched_models'] = sorted(summary['matched_models'])
    return summary


def backfill_apish_pcpartpicker(store, api_key, queries=None, max_parts=10, *, authorized_retention=False):
    """P0 Free-Tier API (1,000 credits/mo): Pull PCPartPicker per-merchant price history via API.SH."""
    if not api_key:
        return {'status': 'needs_user_api_key', 'provider': 'apish_pcpartpicker', 'signup_url': 'https://api.sh/pcpartpicker-api'}
    if not authorized_retention:
        return {'status': 'upstream_retention_permission_required', 'provider': 'apish_pcpartpicker', 'inserted': 0}
    qs = queries or [
        ('video-card', 'RTX 5090'),
        ('video-card', 'RTX 4090'),
        ('video-card', 'RTX 3090'),
        ('video-card', 'RX 7900 XTX'),
        ('video-card', 'RTX A5000'),
        ('video-card', 'RTX A6000'),
        ('video-card', 'RTX 6000 Ada'),
        ('video-card', 'W7900'),
        ('memory', 'DDR5-4800 SO-DIMM'),
        ('memory', 'CT16G48C40S5'),
    ]
    summary = {
        'provider': 'apish_pcpartpicker', 'credits_used': 0, 'parts_fetched': 0,
        'inserted': 0, 'duplicates': 0, 'price_history_inserted': 0,
        'matched_models': set(), 'stopped_reason': '',
    }
    hdrs = {'Authorization': f'Bearer {api_key}'}
    for cat, q in qs:
        ok, reason = store.quota.can_spend('apish_pcpartpicker', calls=0, credits=1)
        if not ok:
            summary['stopped_reason'] = reason
            break
        url = f'https://api.api.sh/pcpartpicker/v1/products?category={urllib.parse.quote(cat)}&q={urllib.parse.quote(q)}'
        try:
            listing = json.loads(http_get_text(url, headers=hdrs, timeout=30))
        except Exception as exc:
            summary['stopped_reason'] = f'list_error:{type(exc).__name__}'
            continue
        c_list = int(listing.get('credits_used') or 1)
        store.quota.record_spend('apish_pcpartpicker', calls=1, credits=c_list)
        summary['credits_used'] += c_list
        parts = (listing.get('products') or listing.get('items') or [])[:max_parts]
        for part in parts:
            pid = str(part.get('id') or part.get('slug') or '')
            specs = part.get('specs') or {}
            full_title = ' '.join(x for x in (
                str(part.get('name') or ''),
                str(specs.get('Chipset') or ''),
                str(specs.get('Memory') or ''),
                str(specs.get('Speed') or ''),
                str(specs.get('Form Factor') or ''),
                str(specs.get('Modules') or ''),
            ) if x).strip()
            model_id = store.valuator.match(full_title)
            if not pid or not model_id:
                continue
            key = f'part_curve:{pid}'
            if store.quota.is_key_completed('apish_pcpartpicker', key):
                continue
            ok, reason = store.quota.can_spend('apish_pcpartpicker', calls=0, credits=1)
            if not ok:
                summary['stopped_reason'] = reason
                break
            try:
                detail = json.loads(http_get_text(f'https://api.api.sh/pcpartpicker/v1/product?id={urllib.parse.quote(pid)}', headers=hdrs, timeout=30))
            except Exception:
                continue
            c_det = int(detail.get('credits_used') or 1)
            store.quota.record_spend('apish_pcpartpicker', calls=1, credits=c_det, completed_key=key)
            summary['credits_used'] += c_det
            summary['parts_fetched'] += 1
            fetched_at = detail.get('fetched_at') or ''
            hist_pts = detail.get('price_history')
            if isinstance(hist_pts, list):
                for series in hist_pts:
                    if not isinstance(series, dict):
                        continue
                    merchant = str(series.get('merchant') or 'PCPartPicker US')
                    # API.SH format: [{"merchant": "Amazon", "points": [{"date": "2026-08-09", "price": 1999.99}, ...]}]
                    pts = series.get('points')
                    if isinstance(pts, list):
                        # Deduplicate consecutive identical prices per merchant to store meaningful price transitions + endpoints
                        last_p = None
                        for pt in pts:
                            if not isinstance(pt, dict) or pt.get('price') is None:
                                continue
                            p_val = pt.get('price')
                            dt_val = pt.get('date') or pt.get('timestamp')
                            if not dt_val or p_val == last_p:
                                continue
                            last_p = p_val
                            res = store.insert_record({
                                'model_id': model_id, 'title': full_title, 'source': 'apish_pcpartpicker',
                                'retailer': merchant, 'condition': 'new', 'evidence_type': 'new_retail',
                                'price': p_val, 'shipping': None, 'currency': 'USD', 'observed_at': dt_val,
                                'confidence': 'medium', 'quality_flags': 'apish_merchant_history_curve',
                                'license': 'API.SH Free Tier',
                                'raw_ref': f'apish-hist:{pid}:{merchant}:{dt_val}',
                            }, sync_price_history=True)
                            if res['status'] == 'inserted':
                                summary['inserted'] += 1
                                summary['matched_models'].add(model_id)
                                if res.get('price_history_inserted'):
                                    summary['price_history_inserted'] += 1
                            elif res['status'] == 'duplicate':
                                summary['duplicates'] += 1
                    elif series.get('price') or series.get('base') or series.get('total'):
                        res = store.insert_record({
                            'model_id': model_id, 'title': full_title, 'source': 'apish_pcpartpicker',
                            'retailer': merchant, 'condition': 'new', 'evidence_type': 'new_retail',
                            'price': series.get('price') or series.get('base') or series.get('total'),
                            'shipping': series.get('shipping'), 'currency': 'USD',
                            'observed_at': series.get('date') or series.get('timestamp') or fetched_at,
                            'confidence': 'high', 'license': 'API.SH Free Tier',
                            'raw_ref': f'apish:{pid}:{merchant}:{series.get("date") or fetched_at}',
                        }, sync_price_history=True)
                        if res['status'] == 'inserted':
                            summary['inserted'] += 1
                            summary['matched_models'].add(model_id)
                            if res.get('price_history_inserted'):
                                summary['price_history_inserted'] += 1
                        elif res['status'] == 'duplicate':
                            summary['duplicates'] += 1
            for pr in detail.get('prices') or []:
                if not isinstance(pr, dict) or pr.get('availability') not in ('In stock', 'In Stock', None):
                    continue
                res = store.insert_record({
                    'model_id': model_id, 'title': full_title, 'source': 'apish_pcpartpicker',
                    'retailer': str(pr.get('merchant') or 'PCPartPicker US'), 'condition': 'new', 'evidence_type': 'new_retail',
                    'price': pr.get('base') or pr.get('total'), 'shipping': pr.get('shipping'),
                    'currency': 'USD', 'observed_at': fetched_at,
                    'confidence': 'high', 'license': 'API.SH Free Tier',
                    'raw_ref': pr.get('url') or f'apish-live:{pid}:{pr.get("merchant","")}:{fetched_at[:10]}',
                }, sync_price_history=True)
                if res['status'] == 'inserted':
                    summary['inserted'] += 1
                    summary['matched_models'].add(model_id)
                    if res.get('price_history_inserted'):
                        summary['price_history_inserted'] += 1
                elif res['status'] == 'duplicate':
                    summary['duplicates'] += 1
    store.db.commit()
    summary['matched_models'] = sorted(summary['matched_models'])
    return summary


def backfill_waltrack(store, api_key, item_ids=None, *, authorized_retention=False):
    """P1 Free-Tier API (200 calls/mo, 30-day history): Pull Walmart historical prices via Waltrack."""
    if not api_key:
        return {'status': 'needs_user_api_key', 'provider': 'waltrack', 'signup_url': 'https://www.waltrack.dev/app#api'}
    if not authorized_retention:
        return {'status': 'upstream_retention_permission_required', 'provider': 'waltrack', 'inserted': 0}
    summary = {'provider': 'waltrack', 'calls_made': 0, 'inserted': 0, 'duplicates': 0, 'stopped_reason': ''}
    for item_id in (item_ids or []):
        key = f'walmart:{item_id}'
        if store.quota.is_key_completed('waltrack', key):
            continue
        ok, reason = store.quota.can_spend('waltrack', calls=1)
        if not ok:
            summary['stopped_reason'] = reason
            break
        url = f'https://www.waltrack.dev/api/v1/products/{urllib.parse.quote(str(item_id))}/history'
        data = json.loads(http_get_text(url, headers={'Authorization': f'Bearer {api_key}'}, timeout=30))
        store.quota.record_spend('waltrack', calls=1, completed_key=key)
        summary['calls_made'] += 1
        title = str(data.get('title') or data.get('name') or '')
        for pt in data.get('history') or data.get('prices') or []:
            ev = 'new_promo' if pt.get('rollback') or pt.get('is_promo') else 'new_retail'
            res = store.insert_record(
                {
                    'title': title,
                    'source': 'waltrack',
                    'retailer': 'Walmart',
                    'condition': 'new',
                    'evidence_type': ev,
                    'price': pt.get('price'),
                    'shipping': pt.get('shipping'),
                    'currency': 'USD',
                    'observed_at': pt.get('date') or pt.get('checked_at'),
                    'confidence': 'high',
                    'license': 'Waltrack Free Tier (30d)',
                    'raw_ref': f'walmart:{item_id}:{pt.get("date") or pt.get("checked_at")}',
                },
                sync_price_history=True,
            )
            if res['status'] == 'inserted':
                summary['inserted'] += 1
            elif res['status'] == 'duplicate':
                summary['duplicates'] += 1
    store.db.commit()
    return summary


def import_ebay_research_csv(store, csv_path, sync_sales=True):
    """P0 Official eBay Product Research / Seller Hub CSV importer with Best Offer & hygiene guards."""
    p = Path(csv_path)
    delim = '\t' if p.suffix.lower() == '.tsv' else ','
    summary = {'file': str(p), 'rows': 0, 'inserted': 0, 'duplicates': 0, 'isolated': 0, 'rejected': 0}
    with p.open('r', encoding='utf-8-sig', newline='') as f:
        for idx, row in enumerate(csv.DictReader(f, delimiter=delim)):
            summary['rows'] += 1
            title = (row.get('Item Title') or row.get('Title') or row.get('title') or '').strip()
            raw_price = (row.get('Sold Price') or row.get('Sold For') or row.get('price') or '').replace('$', '').replace(',', '').strip()
            raw_ship = (row.get('Shipping') or row.get('Shipping And Handling') or row.get('shipping') or '').replace('$', '').replace(',', '').strip()
            raw_date = (row.get('Date Sold') or row.get('Sale Date') or row.get('date') or '').strip()
            bo_raw = (row.get('Best Offer') or row.get('best_offer_status') or '').strip().lower()
            if bo_raw in ('accepted', 'accepted_verified', 'true_accepted'):
                bo_status = 'accepted_verified'
            elif bo_raw in ('yes', 'true', 'asking_unverified', 'unknown_accepted'):
                bo_status = 'asking_unverified'
            else:
                bo_status = 'none'
            fmt = (row.get('Format') or row.get('Buying Format') or '').strip().lower()
            ev_type = 'auction_sold' if 'auction' in fmt else 'used_sold'
            res = store.insert_record({
                'model_id': (row.get('model') or row.get('model_id') or '').strip(),
                'title': title,
                'source': 'ebay_product_research_csv',
                'retailer': 'eBay Sold',
                'condition': row.get('Condition') or row.get('condition') or 'unknown',
                'evidence_type': ev_type,
                'price': raw_price,
                'shipping': raw_ship if raw_ship != '' else None,
                'currency': row.get('Currency') or row.get('currency') or 'USD',
                'best_offer_status': bo_status,
                'observed_at': raw_date,
                'confidence': 'high',
                'license': 'User Authorized eBay Product Research Export',
                'raw_ref': row.get('Item ID') or row.get('Order Number') or f'{p.name}#{idx}',
            })
            if res['status'] == 'inserted':
                summary['inserted'] += 1
                if res['isolated']:
                    summary['isolated'] += 1
            elif res['status'] == 'duplicate':
                summary['duplicates'] += 1
            else:
                summary['rejected'] += 1
    store.db.commit()
    if sync_sales and store.sales_path:
        summary['sales_sync'] = store.sync_completed_sales_to_json()
    return summary


def coverage_report(db_path, catalog_path, sales_path=None):
    """Compute per-category (all 11 categories) historical & completed-sale coverage metrics."""
    with BackfillStore(db_path, catalog_path, sales_path=sales_path) as store:
        cats = {}
        for mid, meta in store.valuator.meta.items():
            c = meta.get('category', 'general_tech')
            cats.setdefault(c, {'catalog_models': 0, 'price_history_models': set(), 'backfill_models': set(), 'backfill_rows': 0, 'completed_sale_models': set(), 'live_sample_models': set(), 'aggregate_models': set()})
            cats[c]['catalog_models'] += 1

        for r in store.db.execute("SELECT DISTINCT model_id FROM price_history WHERE model_id IS NOT NULL AND model_id != ''").fetchall():
            mid = r[0]
            c = store.valuator.meta.get(mid, {}).get('category')
            if c in cats:
                cats[c]['price_history_models'].add(mid)

        for r in store.db.execute("SELECT model_id, COUNT(*) FROM historical_backfill_records WHERE isolated = 0 AND model_id != '' GROUP BY model_id").fetchall():
            mid, cnt = r[0], r[1]
            c = store.valuator.meta.get(mid, {}).get('category')
            if c in cats:
                cats[c]['backfill_models'].add(mid)
                cats[c]['backfill_rows'] += cnt

        for r in store.db.execute("SELECT DISTINCT model_id FROM market_research_samples WHERE model_id != ''").fetchall():
            mid = r[0]
            c = store.valuator.meta.get(mid, {}).get('category')
            if c in cats:
                cats[c]['live_sample_models'].add(mid)

        for r in store.db.execute("SELECT DISTINCT model_id FROM historical_aggregates WHERE model_id != ''").fetchall():
            mid = r[0]
            c = store.valuator.meta.get(mid, {}).get('category')
            if c in cats:
                cats[c]['aggregate_models'].add(mid)

        if sales_path and Path(sales_path).is_file():
            for row in json.loads(Path(sales_path).read_text(encoding='utf8')):
                mid = row.get('model') if isinstance(row, dict) else None
                c = store.valuator.meta.get(mid, {}).get('category') if mid else None
                if c in cats:
                    cats[c]['completed_sale_models'].add(mid)

        out = {}
        for c, d in sorted(cats.items()):
            tot = max(1, d['catalog_models'])
            out[c] = {
                'catalog_models': d['catalog_models'],
                'price_history_models': len(d['price_history_models']),
                'price_history_pct': round(len(d['price_history_models']) * 100.0 / tot, 2),
                'backfill_models': len(d['backfill_models']),
                'backfill_rows': d['backfill_rows'],
                'completed_sale_models': len(d['completed_sale_models']),
                'live_sample_models': len(d['live_sample_models']),
                'aggregate_models': len(d['aggregate_models']),
            }
        return out


def query_push_log(db_path, limit=20, window='all', source='', merchant='', category='', tier=''):
    """Query push_log with time window and source/merchant/category/tier filters + message vs item stats."""
    db = sqlite3.connect(str(db_path), timeout=30.0)
    db.row_factory = sqlite3.Row
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='push_log'").fetchone():
            return {'total_items': 0, 'telegram_messages': 0, 'items': []}
        where = ['1=1']
        params = []
        now_ts = int(datetime.now(timezone.utc).timestamp())
        win_sec = {'24h': 86400, '7d': 7 * 86400, '30d': 30 * 86400}.get(window)
        if win_sec:
            where.append('sent_at >= ?')
            params.append(now_ts - win_sec)
        if source:
            where.append('LOWER(source) LIKE ?')
            params.append(f'%{source.lower()}%')
        if merchant:
            where.append('LOWER(retailer) LIKE ?')
            params.append(f'%{merchant.lower()}%')
        if category:
            where.append('LOWER(category) = ?')
            params.append(category.lower())
        if tier:
            where.append('LOWER(valuation_tier) LIKE ?')
            params.append(f'%{tier.lower()}%')
        clause = ' AND '.join(where)
        cols = {r[1] for r in db.execute('PRAGMA table_info(push_log)').fetchall()}
        has_batch = 'batch_id' in cols
        rows = [dict(r) for r in db.execute(f'SELECT * FROM push_log WHERE {clause} ORDER BY sent_at DESC, id DESC LIMIT ?', (*params, int(limit))).fetchall()]
        total_items = db.execute(f'SELECT COUNT(*) FROM push_log WHERE {clause}', params).fetchone()[0]
        if has_batch:
            tg_msgs = db.execute(f"SELECT COUNT(DISTINCT CASE WHEN batch_id != '' THEN batch_id ELSE 'single:' || id END) FROM push_log WHERE {clause}", params).fetchone()[0]
        else:
            tg_msgs = total_items
        by_src = {r[0]: r[1] for r in db.execute(f'SELECT source, COUNT(*) FROM push_log WHERE {clause} GROUP BY source ORDER BY COUNT(*) DESC', params).fetchall()}
        by_cat = {r[0]: r[1] for r in db.execute(f'SELECT category, COUNT(*) FROM push_log WHERE {clause} GROUP BY category ORDER BY COUNT(*) DESC', params).fetchall()}
        return {
            'window': window,
            'total_items': total_items,
            'telegram_messages': tg_msgs,
            'by_source': by_src,
            'by_category': by_cat,
            'items': rows,
        }
    finally:
        db.close()


def main():
    ap = argparse.ArgumentParser(description='ElectronicDealHunter Historical Price Backfill CLI')
    ap.add_argument('--db', default='data/hunter.sqlite')
    ap.add_argument('--catalog', default='inputs/catalog.example.json')
    ap.add_argument('--sales', default='inputs/sales.json')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('docyx', help='Check the permission status of docyx snapshots')
    p_archive = sub.add_parser('techfuel', help='Import attributed TechFuelHQ item-price observations')
    p_archive.add_argument('--local-dir', help='Directory with the published CSV files')
    p_csv = sub.add_parser('ebay-csv', help='Import eBay Product Research CSV/TSV')
    p_csv.add_argument('file')
    p_cs = sub.add_parser('compsniper', help='Run CompSniper free-tier backfill (requires COMPSNIPER_API_KEY)')
    p_cs.add_argument('--authorized', action='store_true', help='Persist authorized completed sales & aggregates')
    p_cs.add_argument('--max-queries', type=int, default=14, help='Max queries to run this batch')
    p_ap = sub.add_parser('apish', help='Run API.SH PCPartPicker free-tier backfill (requires APISH_API_KEY)')
    p_ap.add_argument('--authorized', action='store_true', help='Persist authorized retail history')
    p_ap.add_argument('--max-parts', type=int, default=8, help='Max parts per query')
    p_wt = sub.add_parser('waltrack', help='Probe Waltrack free-tier account & tracked products')
    p_wt.add_argument('--authorized', action='store_true', help='Persist authorized Walmart history')
    p_pl = sub.add_parser('push-stats', help='Query push_log notifications and stats')
    p_pl.add_argument('--limit', type=int, default=20)
    p_pl.add_argument('--window', choices=['24h', '7d', '30d', 'all'], default='all')
    p_pl.add_argument('--source', default='')
    p_pl.add_argument('--merchant', default='')
    p_pl.add_argument('--category', default='')
    p_pl.add_argument('--tier', default='')
    sub.add_parser('coverage', help='Print per-category historical & completed-sale coverage report')
    args = ap.parse_args()

    if args.cmd == 'coverage':
        print(json.dumps(coverage_report(args.db, args.catalog, args.sales), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == 'push-stats':
        print(json.dumps(query_push_log(args.db, limit=args.limit, window=args.window, source=args.source, merchant=args.merchant, category=args.category, tier=args.tier), indent=2, ensure_ascii=False))
        return 0

    with BackfillStore(args.db, args.catalog, args.sales) as store:
        if args.cmd == 'docyx':
            res = backfill_docyx_pcpartpicker(store)
        elif args.cmd == 'techfuel':
            res = backfill_techfuelhq(store, local_dir=args.local_dir)
        elif args.cmd == 'ebay-csv':
            res = import_ebay_research_csv(store, args.file)
        elif args.cmd == 'compsniper':
            res = backfill_compsniper(store, os.environ.get('COMPSNIPER_API_KEY', ''), queries=PRIORITY_BACKFILL_QUERIES[:args.max_queries], authorized_retention=args.authorized)
        elif args.cmd == 'apish':
            res = backfill_apish_pcpartpicker(store, os.environ.get('APISH_API_KEY', ''), max_parts=args.max_parts, authorized_retention=args.authorized)
        elif args.cmd == 'waltrack':
            res = backfill_waltrack(store, os.environ.get('WALTRACK_API_KEY', ''), authorized_retention=args.authorized)
        else:
            res = {}
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
