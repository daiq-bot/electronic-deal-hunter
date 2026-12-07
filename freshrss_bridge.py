"""P1 FreshRSS Bridge: Reuse existing self-hosted FreshRSS container without duplicating
a full separate RSS aggregation service.

Supports:
  - Internal Docker HTTP access (e.g. http://freshrss:80) or Tailscale host URL
  - Google Reader API (/api/greader.php) with ClientLogin authentication
  - FreshRSS exported public/token RSS/Atom/JSON feeds (including FreshRSS native HTML+XPath,
    JSON Feed, and JSON Dotted Paths scrapers)
"""
import html as html_mod
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET


def greader_login(base_url, user, api_password, fetch_fn):
    """Obtain FreshRSS Google Reader ClientLogin Auth token."""
    url = base_url.rstrip('/') + '/api/greader.php/accounts/ClientLogin'
    body = urllib.parse.urlencode({'Email': user, 'Passwd': api_password}).encode('utf-8')
    raw = fetch_fn(url, data=body, headers={'Content-Type': 'application/x-www-form-urlencoded'})
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw)
    m = re.search(r'^Auth=(.+)$', text, re.M)
    if not m:
        raise ValueError('FreshRSS Google Reader ClientLogin failed (check api_enabled & API password)')
    return m.group(1).strip()


def fetch_freshrss_greader_items(s, fetch_fn, env_fn, limit=50):
    """Pull latest reading-list items (or specific stream/tag) from existing FreshRSS via Google Reader API."""
    base = str(s.get('url') or 'http://freshrss:80').rstrip('/')
    user = str(s.get('username') or env_fn('FRESHRSS_USER') or 'owner').strip()
    api_pw = str(env_fn(s.get('api_password_env', 'FRESHRSS_API_PASS')) or '').strip()
    if not api_pw:
        raise ValueError('FRESHRSS_API_PASS missing for FreshRSS Google Reader API')
    token = greader_login(base, user, api_pw, fetch_fn)
    stream = urllib.parse.quote(str(s.get('stream') or 'user/-/state/com.google/reading-list'), safe='')
    url = f'{base}/api/greader.php/reader/api/0/stream/contents/{stream}?n={min(100, max(1, int(limit)))}&output=json'
    raw = fetch_fn(url, headers={'Authorization': f'GoogleLogin auth={token}'})
    data = json.loads(raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw))
    items = []
    for it in data.get('items', []):
        title = html_mod.unescape(str(it.get('title') or '').strip())
        href = ''
        for alt in (it.get('canonical') or []) + (it.get('alternate') or []):
            if isinstance(alt, dict) and alt.get('href'):
                href = str(alt['href']).strip()
                break
        summary_html = ((it.get('summary') or {}).get('content') or (it.get('content') or {}).get('content') or '')
        summary_txt = html_mod.unescape(re.sub(r'<[^>]+>', ' ', str(summary_html)))
        origin = ((it.get('origin') or {}).get('title') or 'FreshRSS')
        items.append({
            'id': str(it.get('id') or href or title),
            'title': title,
            'url': href,
            'description': ' '.join(summary_txt.split())[:3000],
            'feed_title': str(origin),
            'published_ts': int(it.get('published') or 0) or None,
        })
    return items


def parse_freshrss_feed_xml(xml_text):
    """Parse an exported FreshRSS RSS/Atom feed (from HTML+XPath / JSON / category URL)."""
    root = ET.fromstring(xml_text)
    out = []
    # RSS 2.0
    for item in root.findall('.//item'):
        title = (item.findtext('title') or '').strip()
        link = (item.findtext('link') or '').strip()
        desc = html_mod.unescape(re.sub(r'<[^>]+>', ' ', item.findtext('description') or ''))
        guid = (item.findtext('guid') or link or title).strip()
        pub = (item.findtext('pubDate') or '').strip()
        if title and link:
            out.append({'id': guid, 'title': title, 'url': link, 'description': ' '.join(desc.split())[:3000], 'feed_title': 'FreshRSS-Feed', 'pub_date': pub})
    if out:
        return out
    # Atom
    ns = {'a': 'http://www.w3.org/2005/Atom'}
    for entry in root.findall('.//a:entry', ns):
        title = (entry.findtext('a:title', '', ns) or '').strip()
        link_el = entry.find('a:link', ns)
        link = (link_el.attrib.get('href', '') if link_el is not None else '').strip()
        desc = html_mod.unescape(re.sub(r'<[^>]+>', ' ', entry.findtext('a:content', '', ns) or entry.findtext('a:summary', '', ns) or ''))
        eid = (entry.findtext('a:id', '', ns) or link or title).strip()
        pub = (entry.findtext('a:updated', '', ns) or entry.findtext('a:published', '', ns) or '').strip()
        if title and link:
            out.append({'id': eid, 'title': title, 'url': link, 'description': ' '.join(desc.split())[:3000], 'feed_title': 'FreshRSS-Feed', 'pub_date': pub})
    return out
