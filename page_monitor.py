"""P2 Page Change Collector, Sitemap/JSON-LD Incremental Discovery, Multi-Format Product Feeds,
and Optional SearXNG Search Lead Collector.

Strictly honors OCI Micro 160 MiB RAM constraint:
  - Light HTTP with ETag / If-Modified-Since (304 short-circuit)
  - Optional delegation to remote BROWSER_WORKER_URL (Windows PC / OCI A1) ONLY when JS rendering is required
  - Pure stdlib CSV / TSV / XML / JSON / JSONL / RSS / Atom / JSON-LD parsing
"""
import csv
import hashlib
import html as html_mod
import io
import json
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import ingest


JSONLD_RE = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.I | re.S)
TAG_RE = re.compile(r'<[^>]+>')
SPACE_RE = re.compile(r'\s+')
IN_STOCK_RE = re.compile(r'instock|in_stock|add\s+to\s+cart|available\s+now|buy\s+now', re.I)
OUT_OF_STOCK_RE = re.compile(r'outofstock|out_of_stock|sold\s*out|currently\s+unavailable', re.I)


def _money_dec(v):
    if v is None or v == '':
        return None
    try:
        d = Decimal(str(v).replace('$', '').replace(',', '').strip())
        if d.is_finite() and 0 <= d < 1000000:
            return d.quantize(Decimal('.01'))
    except (InvalidOperation, ValueError, TypeError):
        pass
    return None


def _extract_json_path(obj, path):
    cur = obj
    for part in str(path or '').split('.'):
        part = part.strip()
        if not part:
            continue
        if isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def extract_jsonld_products(html_text, page_url=''):
    """Extract schema.org Product / Offer JSON-LD blocks cleanly without executing scripts."""
    out = []
    for m in JSONLD_RE.finditer(html_text or ''):
        raw = m.group(1).strip()
        if not raw:
            continue
        try:
            doc = json.loads(raw)
        except Exception:
            continue
        nodes = []
        if isinstance(doc, list):
            nodes.extend(doc)
        elif isinstance(doc, dict):
            if isinstance(doc.get('@graph'), list):
                nodes.extend(doc['@graph'])
            else:
                nodes.append(doc)
        for node in nodes:
            if not isinstance(node, dict):
                continue
            t = str(node.get('@type') or '').lower()
            if 'itemlist' in t and isinstance(node.get('itemListElement'), list):
                for el in node['itemListElement']:
                    if isinstance(el, dict) and isinstance(el.get('item'), dict):
                        nodes.append(el['item'])
                continue
            if 'product' not in t and 'offer' not in t:
                continue
            offers = node.get('offers')
            offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [node])
            for off in offer_list:
                if not isinstance(off, dict):
                    continue
                price = _money_dec(off.get('price') or off.get('lowPrice'))
                curr = str(off.get('priceCurrency') or 'USD').upper()
                if price is None or curr != 'USD':
                    continue
                avail = str(off.get('availability') or '')
                in_stock = ('instock' in avail.lower()) if avail else True
                if 'outofstock' in avail.lower() or 'discontinued' in avail.lower():
                    in_stock = False
                cond_raw = str(off.get('itemCondition') or '').lower()
                cond = 'new'
                if 'refurb' in cond_raw:
                    cond = 'refurbished'
                elif 'used' in cond_raw:
                    cond = 'used_good'
                elif 'openbox' in cond_raw or 'damaged' in cond_raw:
                    cond = 'open_box'
                name = str(node.get('name') or off.get('name') or '').strip()
                sku = str(node.get('sku') or node.get('mpn') or '').strip()
                u = str(off.get('url') or node.get('url') or page_url or '').strip()
                if not name:
                    continue
                out.append({
                    'title': name[:260],
                    'sku': sku[:80],
                    'url': u,
                    'price': price,
                    'currency': curr,
                    'condition': cond,
                    'in_stock': in_stock,
                    'availability_raw': avail[:80],
                })
    return out


def check_page_watch(watch, fetch_raw_fn, browser_worker_url='', now_ts=None):
    """Evaluate one light HTTP/JSON/regex/JSON-LD page change watch with ETag/Last-Modified support.

    `fetch_raw_fn(url, headers)` should return `(status_code, resp_headers_dict, body_bytes)`.
    Returns {'ok': bool, 'not_modified': bool, 'changed': bool, 'etag': str, 'last_modified': str,
             'content_hash': str, 'last_price': str, 'stock_state': str, 'items': [...], 'note': str}.
    """
    ts = int(now_ts if now_ts is not None else time.time())
    url = str(watch.get('url') or '').strip()
    if not url.lower().startswith(('http://', 'https://')):
        return {'ok': False, 'changed': False, 'items': [], 'note': 'invalid_url'}

    use_browser = bool(watch.get('use_browser_worker')) and bool(browser_worker_url)
    req_hdrs = {}
    if watch.get('etag'):
        req_hdrs['If-None-Match'] = str(watch['etag'])
    if watch.get('last_modified'):
        req_hdrs['If-Modified-Since'] = str(watch['last_modified'])

    try:
        if use_browser:
            target = browser_worker_url.rstrip('/') + '/render'
            payload = json.dumps({'url': url, 'selector': watch.get('selector', '')}).encode('utf-8')
            status, rh, body = fetch_raw_fn(target, {'Content-Type': 'application/json'}, data=payload)
        else:
            status, rh, body = fetch_raw_fn(url, req_hdrs)
    except Exception as exc:
        return {'ok': False, 'changed': False, 'items': [], 'note': f'fetch_error:{str(exc)[:120]}'}

    if status == 304:
        return {
            'ok': True, 'not_modified': True, 'changed': False,
            'etag': watch.get('etag', ''), 'last_modified': watch.get('last_modified', ''),
            'content_hash': watch.get('content_hash', ''), 'last_price': watch.get('last_price', ''),
            'stock_state': watch.get('stock_state', 'unknown'), 'items': [], 'note': 'HTTP 304 Not Modified',
        }

    rh_low = {str(k).lower(): v for k, v in (rh or {}).items()}
    new_etag = str(rh_low.get('etag') or watch.get('etag') or '')[:160]
    new_lm = str(rh_low.get('last-modified') or watch.get('last_modified') or '')[:120]
    text = body.decode('utf-8', 'replace') if isinstance(body, (bytes, bytearray)) else str(body or '')

    # Selector slice (optional regex / json dotted path / CSS tag text)
    mode = str(watch.get('mode') or 'auto').lower()
    sel = str(watch.get('selector') or '').strip()
    focus_text = text
    extracted_price = None
    jsonld_items = []

    if mode == 'json' or (mode == 'auto' and text.lstrip().startswith(('{', '['))):
        try:
            parsed = json.loads(text)
            if sel:
                val = _extract_json_path(parsed, sel)
                focus_text = json.dumps(val, ensure_ascii=False)
                extracted_price = _money_dec(val) if not isinstance(val, (dict, list)) else None
        except Exception:
            pass
    else:
        jsonld_items = extract_jsonld_products(text, page_url=url)
        if sel:
            try:
                m = re.search(sel, text, re.I | re.S)
                focus_text = m.group(1) if (m and m.groups()) else (m.group(0) if m else '')
            except re.error:
                focus_text = ''
        else:
            focus_text = SPACE_RE.sub(' ', html_mod.unescape(TAG_RE.sub(' ', text)))[:12000]

    new_hash = hashlib.sha256(focus_text.encode('utf-8', 'replace')).hexdigest()
    changed = bool(watch.get('content_hash')) and (new_hash != watch.get('content_hash'))

    if extracted_price is None:
        if jsonld_items:
            extracted_price = jsonld_items[0]['price']
        else:
            extracted_price, _ = ingest.extract_price_and_shipping(focus_text)

    if jsonld_items:
        stock_state = 'in_stock' if any(x['in_stock'] for x in jsonld_items) else 'out_of_stock'
    elif OUT_OF_STOCK_RE.search(focus_text[:4000]):
        stock_state = 'out_of_stock'
    elif IN_STOCK_RE.search(focus_text[:4000]):
        stock_state = 'in_stock'
    else:
        stock_state = 'unknown'

    prev_price = _money_dec(watch.get('last_price'))
    prev_stock = str(watch.get('stock_state') or 'unknown')
    price_dropped = (prev_price is not None and extracted_price is not None and extracted_price < prev_price)
    restocked = (prev_stock == 'out_of_stock' and stock_state == 'in_stock')
    first_seen = not bool(watch.get('content_hash'))

    emit_items = []
    if (first_seen or changed or price_dropped or restocked) and stock_state != 'out_of_stock':
        if jsonld_items:
            for idx, jp in enumerate(jsonld_items[:10]):
                if not jp['in_stock']:
                    continue
                emit_items.append({
                    'channel': 'page_change',
                    'discovery_method': 'auto_page_jsonld',
                    'source_app': f"PageWatch:{watch.get('name') or 'Monitor'}",
                    'title': jp['title'],
                    'url': jp['url'] or url,
                    'price': str(jp['price']),
                    'condition': jp['condition'],
                    'item_id': jp['sku'] or f"pw-{watch.get('id',0)}-{idx}",
                    'evidence_type': 'real_listing',
                    'category': watch.get('category') or '',
                    'notes': f"PageWatch change={changed} dropped={price_dropped} restocked={restocked} | {jp['availability_raw']}",
                    'event_ts': ts,
                    'received_ts': ts,
                })
        elif extracted_price is not None:
            emit_items.append({
                'channel': 'page_change',
                'discovery_method': 'auto_page_diff',
                'source_app': f"PageWatch:{watch.get('name') or 'Monitor'}",
                'title': str(watch.get('name') or focus_text[:120] or url),
                'url': url,
                'price': str(extracted_price),
                'condition': str(watch.get('condition') or 'unknown'),
                'item_id': f"pw-{watch.get('id',0)}-{new_hash[:10]}",
                'evidence_type': 'real_listing',
                'category': watch.get('category') or '',
                'notes': f"PageWatch change={changed} dropped={price_dropped} restocked={restocked} stock={stock_state}",
                'event_ts': ts,
                'received_ts': ts,
            })

    norm_items, _ = ingest.normalize_ingest_payload(emit_items, default_channel='page_change', received_at=ts) if emit_items else ([], [])
    return {
        'ok': True,
        'not_modified': False,
        'changed': changed or price_dropped or restocked,
        'price_dropped': price_dropped,
        'restocked': restocked,
        'etag': new_etag,
        'last_modified': new_lm,
        'content_hash': new_hash,
        'last_price': str(extracted_price) if extracted_price is not None else '',
        'stock_state': stock_state,
        'items': norm_items,
        'note': f"status={status} stock={stock_state} price={extracted_price} items={len(norm_items)}",
    }


def parse_sitemap_urls(xml_text, keywords=None, since_ts=0, max_urls=15):
    """Parse sitemap.xml / urlset incrementally by lastmod and optional URL keyword filter."""
    root = ET.fromstring(xml_text)
    urls = []
    kws = [str(k).lower().strip() for k in (keywords or []) if k]
    for el in root.iter():
        tag = el.tag.split('}')[-1].lower()
        if tag != 'url':
            continue
        loc = ''
        lastmod_ts = 0
        for child in el:
            ctag = child.tag.split('}')[-1].lower()
            if ctag == 'loc' and child.text:
                loc = child.text.strip()
            elif ctag == 'lastmod' and child.text:
                try:
                    dt = datetime.fromisoformat(child.text.strip().replace('Z', '+00:00'))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    lastmod_ts = int(dt.timestamp())
                except Exception:
                    lastmod_ts = 0
        if not loc or not loc.startswith(('http://', 'https://')):
            continue
        if since_ts and lastmod_ts and lastmod_ts < int(since_ts):
            continue
        if kws and not any(k in loc.lower() for k in kws):
            continue
        urls.append({'url': loc, 'lastmod_ts': lastmod_ts})
        if len(urls) >= max_urls:
            break
    return urls


def parse_structured_feed(raw_text, fmt='auto', source_name='ProductFeed', default_price_role='regular_retail'):
    """Parse CSV, TSV, XML, JSON, or JSONL authorized product/affiliate/retailer data feeds.

    Does NOT elevate affiliate feed prices into Tier 1 completed sales. Preserves price_role separately.
    """
    text = (raw_text or '').strip()
    if not text:
        return []
    f = (fmt or 'auto').lower()
    if f == 'auto':
        if text.startswith('<'):
            f = 'xml'
        elif text.startswith('['):
            f = 'json'
        elif text.startswith('{'):
            lines = [ln for ln in text.splitlines() if ln.strip()]
            f = 'jsonl' if len(lines) > 1 and all(ln.lstrip().startswith('{') for ln in lines[:3]) else 'json'
        elif '\t' in text.splitlines()[0]:
            f = 'tsv'
        else:
            f = 'csv'

    rows = []
    if f in ('csv', 'tsv'):
        delim = '\t' if f == 'tsv' else ','
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        for r in reader:
            rows.append({str(k).strip().lower(): v for k, v in r.items() if k})
    elif f == 'jsonl':
        for ln in text.splitlines():
            ln = ln.strip()
            if ln:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    rows.append({str(k).strip().lower(): v for k, v in obj.items()})
    elif f == 'json':
        obj = json.loads(text)
        items = obj if isinstance(obj, list) else (obj.get('products') or obj.get('items') or obj.get('data') or [])
        for r in items:
            if isinstance(r, dict):
                rows.append({str(k).strip().lower(): v for k, v in r.items()})
    elif f == 'xml':
        root = ET.fromstring(text)
        for node in root.iter():
            tag = node.tag.split('}')[-1].lower()
            if tag in ('product', 'item', 'entry'):
                rec = {}
                for ch in node:
                    ck = ch.tag.split('}')[-1].lower()
                    if ch.text and ch.text.strip():
                        rec[ck] = ch.text.strip()
                if rec:
                    rows.append(rec)

    out = []
    for idx, r in enumerate(rows[:2000]):
        title = str(r.get('title') or r.get('name') or r.get('product_name') or '').strip()
        url = str(r.get('url') or r.get('link') or r.get('aw_deep_link') or r.get('merchant_deep_link') or '').strip()
        price = _money_dec(r.get('sale_price') or r.get('price') or r.get('search_price') or r.get('store_price'))
        if not (title and url and url.startswith(('http://', 'https://')) and price is not None):
            continue
        msrp = _money_dec(r.get('msrp') or r.get('rrp_price') or r.get('retail_price') or r.get('list_price'))
        ship = _money_dec(r.get('shipping') or r.get('delivery_cost'))
        cond = str(r.get('condition') or 'new').lower()
        role = str(r.get('price_role') or default_price_role)
        out.append({
            'id': str(r.get('id') or r.get('sku') or r.get('aw_product_id') or f'pf-{idx}'),
            'title': title[:260],
            'url': url,
            'price': price,
            'shipping': ship,
            'official_msrp': msrp,
            'condition': cond if cond in ('new', 'open_box', 'refurbished', 'used_excellent', 'used_good', 'used_fair') else 'unknown',
            'retailer': str(r.get('merchant_name') or r.get('retailer') or source_name)[:60],
            'price_role': role,
        })
    return out


def scan_searxng_leads(s, fetch_fn, now_ts=None):
    """Query self-hosted SearXNG JSON endpoint as search leads ONLY (never verified stock/price)."""
    if not s.get('authorized', False):
        raise ValueError('SearXNG source disabled pending authorization')
    base = str(s.get('url') or '').rstrip('/')
    if not base:
        return []
    ts = int(now_ts if now_ts is not None else time.time())
    queries = s.get('queries') or []
    out = []
    for q in queries[:6]:
        u = f"{base}/search?q={urllib.parse.quote(str(q))}&format=json"
        raw = fetch_fn(u)
        obj = json.loads(raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw))
        for r in obj.get('results', [])[:10]:
            title = str(r.get('title') or '').strip()
            link = str(r.get('url') or '').strip()
            content = str(r.get('content') or '').strip()
            if not (title and link.startswith(('http://', 'https://'))):
                continue
            p, sh = ingest.extract_price_and_shipping(f'{title} {content}')
            if p is None:
                continue
            out.append({
                'channel': 'webhook',
                'discovery_method': 'auto_searxng_lead',
                'source_app': f"SearXNG:{s.get('name', 'search')}",
                'title': title[:240],
                'url': link,
                'price': str(p),
                'shipping': str(sh) if sh is not None else None,
                'evidence_type': 'search_lead',
                'notes': f'[Search Engine Lead - Index Lag Possible / Unverified Stock] {content[:300]}',
                'event_ts': ts,
                'received_ts': ts,
            })
    norm, _ = ingest.normalize_ingest_payload(out, default_channel='webhook', received_at=ts) if out else ([], [])
    return norm
