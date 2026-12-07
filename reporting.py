"""Independent-data report and conservative cross-feed deduplication."""
import hashlib
import html
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def canonical(url):
    p = urlsplit(url)
    # Only universally recognizable campaign parameters; preserve product/variant selectors.
    query = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if not (k.lower().startswith('utm_') or k.lower() in {'gclid', 'fbclid', 'msclkid', 'tag', 'ref', 'ref_', 'iref', 'fnode'})
    ]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path or '/', urlencode(query), p.fragment))


REPORTABLE_PREFIXES = (
    'Feed:', 'Outlet:', 'Woot:', 'Reddit:', 'PublicSurplus:', 'Manual:',
    'Ingest:', 'Email:', 'Android:', 'Visual:', 'FreshRSS:', 'PageWatch:',
    'Sitemap:', 'ProductFeed:', 'OSU:', 'SearXNG:',
)


def _reportable_source(d):
    return d.independent or d.source == 'Authorized input' or d.source.startswith(REPORTABLE_PREFIXES)


def listing_key(d):
    if d.restricted or not _reportable_source(d):
        return None
    cond = (getattr(d, 'condition', 'unknown') or 'unknown').casefold()
    # Cross-channel merchant + stable SKU dedup (e.g. Amazon ASIN, Best Buy SKU, Walmart Item ID)
    msku = (getattr(d, 'merchant_sku', '') or '').strip().lower()
    mname = (getattr(d, 'merchant', '') or getattr(d, 'retailer', '') or '').strip().lower()
    if msku and mname and d.price is not None:
        return hashlib.sha256(json.dumps(['sku', mname, msku, cond, str(d.price.normalize()), d.currency]).encode()).hexdigest()
    url = urlsplit(d.url)
    host = (url.hostname or '').lower()
    for domain, pattern in (
        ('slickdeals.net', r'/f/(\d+)(?:-|/|(?:\?|$))'),
        ('facebook.com', r'/marketplace/item/(\d+)(?:/|$)'),
        ('ebay.com', r'/itm/(?:[^/]+/)?(\d+)(?:/|$)'),
        ('offerup.com', r'/item/detail/([\w-]+)(?:/|$)'),
        ('craigslist.org', r'/d/(?:[^/]+/)+(\d+)[.]html$'),
    ):
        if host == domain or host.endswith('.' + domain):
            match = re.search(pattern, url.path)
            if match and d.price is not None:
                if domain == 'slickdeals.net':
                    mod = (getattr(d, 'matched_model', None) or '').strip().lower()
                    key_parts = [domain, match.group(1), mod, cond, str(d.price.normalize()), d.currency]
                else:
                    key_parts = [domain, match.group(1), str(d.price.normalize()), d.currency]
                return hashlib.sha256(json.dumps(key_parts).encode()).hexdigest()
    return legacy_listing_key(d)


def legacy_listing_key(d):
    if d.restricted or not _reportable_source(d):
        return None
    title = ' '.join(d.title.casefold().split())
    return hashlib.sha256(
        json.dumps([canonical(d.url), title, d.condition.casefold(), str(d.price), str(d.shipping), d.currency], ensure_ascii=False).encode()
    ).hexdigest()


def unique(candidates):
    out = []
    seen = {}
    for d in candidates:
        k = listing_key(d)
        if k and k in seen:
            winner = seen[k]
            evs = getattr(winner, 'evidence_sources', None)
            if isinstance(evs, list) and d.source not in evs:
                evs.append(d.source)
            continue
        if not hasattr(d, 'evidence_sources') or not getattr(d, 'evidence_sources', None):
            d.evidence_sources = [d.source]
        if k:
            seen[k] = d
        out.append(d)
    return out


def format_basis(d):
    v = d.valuation
    if not v or v.get('tier') == 'unvalued':
        model = (v or {}).get('model') or getattr(d, 'matched_model', None)
        prefix = f'Unvalued (model: {model})' if model else 'Unvalued (no verified sale/history basis)'
        if getattr(d, 'promo_reference', None):
            return f'{prefix}; Merchant promo ref ${d.promo_reference} (not market value)'
        return prefix
    tier = v.get('tier', 'completed_sales')
    conf = v.get('confidence', 'high')
    n = v.get('n', 0)
    sc = v.get('source_count', 1)
    if tier == 'completed_sales':
        if v.get('benchmark_kind') == 'manual_product_research':
            med = f"median ${v['median_price']:.2f}" if v.get('median_price') is not None else 'no median'
            return f"Tier 1 Product Research ({conf}): n={n} ({v.get('date_range','-')}); avg ${v['avg_price']:.2f}, {med}; gap {v['conservative_discount']:.1f}%"
        if v.get('account_orders_only'):
            return f"Tier 1 Own Account Orders Only ({conf}): {n} sales; Q1 ${v['lower']:.2f} (NOT market-wide)"
        return f"Tier 1 Completed Sales ({conf}): {n} sales; lower quartile ${v['lower']:.2f}; conservative gap {v['conservative_discount']:.1f}%"
    if tier == 'observed_history':
        dd = v.get('distinct_days', 1)
        sp = v.get('observed_span_days', 1)
        fr = v.get('freshness_days', 0)
        return f"Tier 2 Multi-Day History ({conf}): {n} obs / {sc} retailers / {dd}d (span {sp}d, {fr}d ago); median ${v['reference']:.2f}, low ${v['min_price']:.2f}; diff {v['discount']:.1f}%"
    if tier == 'cross_retailer_live':
        return f"Tier 3 Live Peer Quote Only ({conf}): {n} peers / {sc} retailers (same-day/recent, NOT long-term history); peer med ${v['reference']:.2f}; diff {v['discount']:.1f}%"
    return 'Unvalued'


def write_report(path, candidates, errors, dry):
    # Only permitted non-restricted data; never restricted API or PriceBuddy content.
    rows = []
    for d in candidates:
        if d.restricted or not _reportable_source(d) or (d.synthetic and not dry):
            continue
        esc = lambda x: html.escape(str(x), quote=True)
        basis = format_basis(d)
        retailer = getattr(d, 'retailer', '') or '-'
        ai_txt = '-'
        if d.ai_result:
            ai_txt = d.ai_result.get('verdict', '-')
            if d.ai_result.get('detected_model'):
                ai_txt += f" ({d.ai_result['detected_model']})"
        price_str = f'${d.price}' if d.price is not None else 'Unknown'
        deliv_str = f'${d.total}' if d.total is not None else 'Unknown'
        rows.append(
            f'<tr><td><a rel="noreferrer noopener" href="{esc(d.url)}">{esc(d.title)}</a></td>'
            f'<td>{esc(d.source)}</td><td>{esc(retailer)}</td><td>{esc(d.condition)}</td>'
            f'<td>{esc(price_str)}</td><td>{esc(deliv_str)}</td><td>{esc(basis)}</td><td>{esc(ai_txt)}</td></tr>'
        )
    now = datetime.now(timezone.utc).isoformat()
    mode = 'DRY RUN / MAY CONTAIN SYNTHETIC DATA' if dry else 'LIVE INPUT / NOT PURCHASE VERIFIED'
    output = (
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>Deal Hunter</title><style>body{font:15px system-ui;margin:2rem;max-width:1360px}'
        'table{border-collapse:collapse;width:100%}th,td{text-align:left;border-bottom:1px solid #ddd;padding:10px;vertical-align:top}'
        'th{background:#f3f4f6}a{color:#155b99}small{color:#555}</style>'
        f'<h1>Electronic Deal Hunter</h1><p>{mode} &middot; {now} &middot; {len(rows)} candidates &middot; {errors} collection errors</p>'
        '<p>Permitted non-restricted inputs only; latest scan. USD before tax. Not a purchase recommendation.</p>'
        '<table><thead><tr><th>Listing</th><th>Source</th><th>Retailer</th><th>Condition</th><th>Item price</th><th>Delivered</th><th>Price Basis &amp; Valuation</th><th>AI Screen</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></html>'
    )
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix='.report-')
    try:
        with os.fdopen(fd, 'w', encoding='utf8') as f:
            f.write(output)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
