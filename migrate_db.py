#!/usr/bin/env python3
"""Idempotent SQLite schema migration and verification script for ElectronicDealHunter v0.7."""
import argparse
import sqlite3
import sys
from pathlib import Path

SCHEMA_STATEMENTS = [
    'PRAGMA journal_mode=WAL',
    'CREATE TABLE IF NOT EXISTS sent (key TEXT PRIMARY KEY, t INTEGER NOT NULL)',
    'CREATE TABLE IF NOT EXISTS cross_sent (key TEXT PRIMARY KEY, t INTEGER NOT NULL)',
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
    )''',
    'CREATE INDEX IF NOT EXISTS idx_ph_model ON price_history(model_id, condition, observed_at)',
    'CREATE INDEX IF NOT EXISTS idx_ph_url ON price_history(canonical_url, observed_at)',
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
    )''',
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
    )''',
    '''CREATE TABLE IF NOT EXISTS api_usage (
        day TEXT NOT NULL,
        source_type TEXT NOT NULL,
        calls INTEGER NOT NULL DEFAULT 0,
        errors INTEGER NOT NULL DEFAULT 0,
        items INTEGER NOT NULL DEFAULT 0,
        last_call_at INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, source_type)
    )''',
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
    )''',
    '''CREATE TABLE IF NOT EXISTS feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        deal_key TEXT NOT NULL,
        title TEXT NOT NULL,
        source TEXT NOT NULL,
        reason TEXT NOT NULL,
        created_at INTEGER NOT NULL
    )''',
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
    )''',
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
    )''',
    '''CREATE TABLE IF NOT EXISTS homelab_budgets (
        slug TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        ideal_price TEXT NOT NULL,
        max_price TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1
    )''',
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
    )''',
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
    )''',
    'CREATE INDEX IF NOT EXISTS idx_ing_status ON ingest_events(status, ingested_at)',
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
    )''',
    '''CREATE TABLE IF NOT EXISTS channel_telemetry (
        channel TEXT PRIMARY KEY,
        label TEXT NOT NULL DEFAULT '',
        last_active_at INTEGER NOT NULL DEFAULT 0,
        last_client_info TEXT NOT NULL DEFAULT '',
        total_received INTEGER NOT NULL DEFAULT 0,
        valid_items INTEGER NOT NULL DEFAULT 0,
        errors INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT ''
    )''',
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
        observed_at INTEGER NOT NULL
    )''',
    'CREATE INDEX IF NOT EXISTS idx_mrs_model ON market_research_samples(model_id, condition, price_type, observed_at)',
    'CREATE INDEX IF NOT EXISTS idx_mrs_cat ON market_research_samples(category, observed_at)',
    '''CREATE TABLE IF NOT EXISTS category_settings (
        category TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        priority INTEGER NOT NULL DEFAULT 50,
        min_market_discount_pct REAL NOT NULL DEFAULT 15.0,
        instant_discount_pct REAL NOT NULL DEFAULT 22.0,
        notes TEXT NOT NULL DEFAULT ''
    )''',
    '''CREATE TABLE IF NOT EXISTS device_keys (
        device_id TEXT PRIMARY KEY,
        label TEXT NOT NULL DEFAULT '',
        secret TEXT NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL,
        rotated_at INTEGER NOT NULL,
        last_used_at INTEGER NOT NULL DEFAULT 0
    )''',
    'CREATE TABLE IF NOT EXISTS scan_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)',
    '''CREATE TABLE IF NOT EXISTS historical_backfill_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        obs_hash TEXT UNIQUE NOT NULL,
        model_id TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT 'general_tech',
        title TEXT NOT NULL,
        source TEXT NOT NULL,
        retailer TEXT NOT NULL DEFAULT '',
        condition TEXT NOT NULL DEFAULT 'unknown',
        evidence_type TEXT NOT NULL,
        price TEXT NOT NULL,
        shipping TEXT,
        total TEXT,
        currency TEXT NOT NULL DEFAULT 'USD',
        best_offer_status TEXT NOT NULL DEFAULT 'none',
        observed_at INTEGER NOT NULL,
        imported_at INTEGER NOT NULL,
        confidence TEXT NOT NULL DEFAULT 'low',
        quality_flags TEXT NOT NULL DEFAULT '',
        license TEXT NOT NULL DEFAULT '',
        raw_ref TEXT NOT NULL DEFAULT '',
        isolated INTEGER NOT NULL DEFAULT 0
    )''',
    'CREATE INDEX IF NOT EXISTS idx_hbr_model ON historical_backfill_records(model_id, condition, evidence_type, observed_at)',
    'CREATE INDEX IF NOT EXISTS idx_hbr_source ON historical_backfill_records(source, observed_at)',
    '''CREATE TABLE IF NOT EXISTS historical_aggregates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        agg_hash TEXT UNIQUE NOT NULL,
        model_id TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT 'general_tech',
        specs TEXT NOT NULL DEFAULT '',
        condition TEXT NOT NULL DEFAULT 'unknown',
        evidence_type TEXT NOT NULL,
        source TEXT NOT NULL,
        window_label TEXT NOT NULL DEFAULT '',
        date_start TEXT NOT NULL DEFAULT '',
        date_end TEXT NOT NULL DEFAULT '',
        median_price TEXT,
        avg_price TEXT,
        q1_price TEXT,
        q3_price TEXT,
        min_price TEXT,
        max_price TEXT,
        index_value TEXT,
        sample_count INTEGER NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT 'USD',
        confidence TEXT NOT NULL DEFAULT 'low',
        license TEXT NOT NULL DEFAULT '',
        imported_at INTEGER NOT NULL
    )''',
    'CREATE INDEX IF NOT EXISTS idx_ha_model ON historical_aggregates(model_id, condition, evidence_type)',
    '''CREATE TABLE IF NOT EXISTS backfill_quota (
        provider TEXT NOT NULL,
        period_key TEXT NOT NULL,
        calls_used INTEGER NOT NULL DEFAULT 0,
        credits_used INTEGER NOT NULL DEFAULT 0,
        monthly_call_limit INTEGER NOT NULL DEFAULT 0,
        monthly_credit_limit INTEGER NOT NULL DEFAULT 0,
        last_call_at INTEGER NOT NULL DEFAULT 0,
        completed_keys_json TEXT NOT NULL DEFAULT '[]',
        PRIMARY KEY (provider, period_key)
    )''',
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
        reason TEXT NOT NULL DEFAULT ''
    )''',
    'CREATE INDEX IF NOT EXISTS idx_push_log_ts ON push_log(sent_at DESC)',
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
    )''',
    'CREATE INDEX IF NOT EXISTS idx_do_post ON discovery_observations(source_post_id, merchant_sku)',
    'CREATE INDEX IF NOT EXISTS idx_do_last ON discovery_observations(last_seen_at DESC)',
]


def migrate(db_path):
    """Apply all non-destructive v0.7 schema migrations preserving all existing rows."""
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p), timeout=30.0)
    db.execute('PRAGMA busy_timeout=30000')
    try:
        for stmt in SCHEMA_STATEMENTS:
            db.execute(stmt)
        ph_cols = {r[1] for r in db.execute('PRAGMA table_info(price_history)').fetchall()}
        if 'price_role' not in ph_cols:
            db.execute("ALTER TABLE price_history ADD COLUMN price_role TEXT NOT NULL DEFAULT 'promo_listing'")
        if 'official_msrp' not in ph_cols:
            db.execute('ALTER TABLE price_history ADD COLUMN official_msrp TEXT')
        for col, ddl in (
            ('first_seen_at', 'INTEGER NOT NULL DEFAULT 0'),
            ('last_seen_at', 'INTEGER NOT NULL DEFAULT 0'),
            ('seen_count', 'INTEGER NOT NULL DEFAULT 1'),
            ('merchant_sku', "TEXT NOT NULL DEFAULT ''"),
            ('merchant_url', "TEXT NOT NULL DEFAULT ''"),
            ('seller_id', "TEXT NOT NULL DEFAULT ''"),
            ('quality_flags', "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in ph_cols:
                db.execute(f'ALTER TABLE price_history ADD COLUMN {col} {ddl}')
        pl_cols = {r[1] for r in db.execute('PRAGMA table_info(push_log)').fetchall()}
        for col, ddl in (
            ('batch_id', "TEXT NOT NULL DEFAULT ''"),
            ('status', "TEXT NOT NULL DEFAULT 'sent'"),
            ('reference_price', "TEXT NOT NULL DEFAULT ''"),
            ('merchant', "TEXT NOT NULL DEFAULT ''"),
            ('merchant_url', "TEXT NOT NULL DEFAULT ''"),
            ('discovery_source', "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in pl_cols:
                db.execute(f'ALTER TABLE push_log ADD COLUMN {col} {ddl}')
        dq_cols = {r[1] for r in db.execute('PRAGMA table_info(digest_queue)').fetchall()}
        if 'score' not in dq_cols:
            db.execute('ALTER TABLE digest_queue ADD COLUMN score REAL NOT NULL DEFAULT 0')
        if 'signal_summary' not in dq_cols:
            db.execute("ALTER TABLE digest_queue ADD COLUMN signal_summary TEXT NOT NULL DEFAULT ''")
        db.commit()
        integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
        tables = {
            t: db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
            for t in (
                'price_history', 'sent', 'cross_sent', 'digest_queue',
                'watchlist', 'api_usage', 'research_benchmarks', 'feedback', 'run_metrics',
                'dynamic_catalog', 'homelab_budgets', 'manual_deals',
                'ingest_events', 'page_watches', 'channel_telemetry',
            )
        }
        return {'db': str(p), 'integrity': integrity, 'tables': tables}
    finally:
        db.close()


def main():
    ap = argparse.ArgumentParser(description='ElectronicDealHunter SQLite migration helper')
    ap.add_argument('--db', default='data/hunter.sqlite', help='Path to hunter.sqlite')
    args = ap.parse_args()
    import json
    print(json.dumps(migrate(args.db), indent=2, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
