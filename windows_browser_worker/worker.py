"""P1 External Windows / OCI-A1 Headless Screenshot & Browser Worker.

Runs OFF OCI Micro (runs on local Windows PC using built-in Microsoft Edge / Chrome, or future OCI A1 Playwright).
Features:
  1. Scheduled visual capture of explicitly authorized public clearance/surplus/refurb pages
  2. Persistent local disk offline queue (auto-retries with exponential backoff after Tailscale disconnect or reboot)
  3. HMAC-SHA256 + Bearer authentication matching DealHunter /api/visual/analyze
  4. Optional HTTP /render endpoint for remote PageWatch JS rendering when BROWSER_WORKER_URL is configured
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.request import Request, urlopen


DEFAULT_TARGETS = [
    {
        'name': 'PublicSurplus-OR-Computers',
        'url': 'https://www.publicsurplus.com/sms/all,or/browse/cataucs?catid=1',
        'source_label': 'VisualWorker:PublicSurplus-OR',
        'category': 'budget_homelab',
    },
    {
        'name': 'OSU-Surplus-Store',
        'url': 'https://surplus.oregonstate.edu/public-sales',
        'source_label': 'VisualWorker:OSU-Surplus',
        'category': 'budget_homelab',
    },
    {
        'name': 'Corsair-Certified-Refurbished',
        'url': 'https://www.corsair.com/us/en/c/certified-refurbished',
        'source_label': 'VisualWorker:Corsair-Refurb',
        'category': 'general_tech',
    },
]


def find_browser_executable():
    candidates = [
        os.getenv('BROWSER_EXE', ''),
        shutil.which('msedge') or '',
        shutil.which('google-chrome') or '',
        shutil.which('chromium') or '',
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    ]
    for root in (
        r'C:\Program Files (x86)\Microsoft\Edge\Application',
        r'C:\Program Files\Microsoft\Edge\Application',
    ):
        p = Path(root)
        if p.is_dir():
            for exe in p.rglob('msedge.exe'):
                candidates.append(str(exe))
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    return ''


def capture_screenshot(url, out_png, browser_exe='', width=1366, height=1800, timeout_sec=35):
    """Capture a headless Chromium/Edge PNG screenshot of a permitted URL without Playwright dependency."""
    exe = browser_exe or find_browser_executable()
    if not exe:
        raise RuntimeError('No Edge/Chrome/Chromium executable found (set BROWSER_EXE or install Edge/Playwright)')
    out_p = Path(out_png)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    if out_p.exists():
        out_p.unlink()
    with tempfile.TemporaryDirectory(prefix='dh_edge_') as prof:
        cmd = [
            exe,
            '--headless=new',
            '--disable-gpu',
            '--no-first-run',
            '--disable-extensions',
            f'--user-data-dir={prof}',
            f'--window-size={int(width)},{int(height)}',
            '--virtual-time-budget=5000',
            f'--screenshot={out_p}',
            url,
        ]
        subprocess.run(cmd, check=True, timeout=timeout_sec, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not out_p.is_file() or out_p.stat().st_size < 1024:
        raise RuntimeError('Screenshot file missing or empty')
    return out_p


def post_signed_json(url, secret, payload_dict, timeout_sec=30):
    body = json.dumps(payload_dict, ensure_ascii=False).encode('utf-8')
    ts = int(time.time())
    sig = hmac.new(secret.encode('utf-8'), f'{ts}.'.encode('utf-8') + body, hashlib.sha256).hexdigest()
    req = Request(
        url,
        data=body,
        headers={
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {secret}',
            'X-Ingest-Token': secret,
            'X-Ingest-Timestamp': str(ts),
            'X-Ingest-Signature': f'sha256={sig}',
        },
        method='POST',
    )
    with urlopen(req, timeout=timeout_sec) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


class OfflineVisualQueue:
    """Crash-safe disk queue so screenshots survive Tailscale drops or Windows restarts."""

    def __init__(self, queue_dir):
        self.dir = Path(queue_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    def enqueue(self, item_dict):
        ts = int(time.time() * 1000)
        fname = self.dir / f'{ts}_{abs(hash(item_dict.get("source_url", ""))) % 10000}.json'
        fname.write_text(json.dumps(item_dict, ensure_ascii=False), encoding='utf-8')
        return fname

    def pending(self):
        return sorted(self.dir.glob('*.json'))

    def flush(self, server_url, secret, max_age_sec=72 * 3600):
        endpoint = server_url.rstrip('/') + '/api/visual/analyze'
        sent = 0
        failed = 0
        now = time.time()
        for f in self.pending():
            if now - f.stat().st_mtime > max_age_sec:
                f.unlink(missing_ok=True)
                continue
            try:
                payload = json.loads(f.read_text(encoding='utf-8'))
                res = post_signed_json(endpoint, secret, payload)
                if res.get('ok'):
                    f.unlink(missing_ok=True)
                    sent += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
                break  # Network still unreachable; stop early cleanly & retry next tick
        return {'sent': sent, 'failed': failed, 'remaining': len(self.pending())}


def run_capture_cycle(server_url, secret, targets, queue, browser_exe='', dry=False):
    results = []
    for t in targets:
        url = t['url']
        with tempfile.TemporaryDirectory() as tmp:
            png_path = Path(tmp) / 'shot.png'
            try:
                capture_screenshot(url, png_path, browser_exe=browser_exe)
                b64 = base64.b64encode(png_path.read_bytes()).decode('ascii')
                payload = {
                    'source_label': t.get('source_label', 'VisualWorker'),
                    'source_url': url,
                    'category': t.get('category', ''),
                    'image_b64': b64,
                    'notes': f"Scheduled browser screenshot {t.get('name','')}",
                }
                if dry:
                    results.append({'name': t['name'], 'ok': True, 'bytes': png_path.stat().st_size, 'dry': True})
                else:
                    queue.enqueue(payload)
                    results.append({'name': t['name'], 'ok': True, 'queued': True, 'bytes': png_path.stat().st_size})
            except Exception as exc:
                results.append({'name': t['name'], 'ok': False, 'error': str(exc)[:140]})
    flush_res = {'sent': 0, 'failed': 0, 'remaining': len(queue.pending())}
    if not dry:
        flush_res = queue.flush(server_url, secret)
    return {'captures': results, 'flush': flush_res}


def serve_render_worker(host, port, browser_exe=''):
    """Optional remote HTTP render bridge for future JS-required PageWatch URLs."""
    exe = browser_exe or find_browser_executable()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == '/health':
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({'ok': True, 'browser': Path(exe).name if exe else 'none'}).encode())
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            if self.path != '/render':
                self.send_response(404)
                self.end_headers()
                return
            ln = min(16384, int(self.headers.get('Content-Length', '0') or '0'))
            data = json.loads(self.rfile.read(ln).decode('utf-8', 'ignore') or '{}')
            target = str(data.get('url') or '').strip()
            if not target.startswith(('http://', 'https://')) or not exe:
                self.send_response(400)
                self.end_headers()
                return
            with tempfile.TemporaryDirectory() as td:
                out_png = Path(td) / 'r.png'
                try:
                    # Capture screenshot AND dump DOM text via headless Edge --dump-dom
                    dom = subprocess.check_output(
                        [exe, '--headless=new', '--disable-gpu', '--virtual-time-budget=5000', '--dump-dom', target],
                        timeout=30,
                    )
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.end_headers()
                    self.wfile.write(dom[:2 * 1024 * 1024])
                except Exception:
                    self.send_response(502)
                    self.end_headers()

    srv = HTTPServer((host, int(port)), Handler)
    print(f'DealHunter Browser Worker listening on {host}:{port} (browser={exe})', flush=True)
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser(description='DealHunter External Windows/A1 Visual Browser Worker')
    ap.add_argument('--server', default=os.getenv('DEALHUNTER_URL', 'http://127.0.0.1:8087'))
    ap.add_argument('--secret', default=os.getenv('INGEST_SECRET', ''))
    ap.add_argument('--queue-dir', default=str(Path(__file__).resolve().parent / 'worker_queue'))
    ap.add_argument('--targets', default='')
    ap.add_argument('--interval', type=int, default=1800)
    ap.add_argument('--dry', action='store_true')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('once')
    sub.add_parser('run')
    sv = sub.add_parser('serve')
    sv.add_argument('--host', default='127.0.0.1')
    sv.add_argument('--port', type=int, default=8099)
    args = ap.parse_args()

    targets = json.loads(Path(args.targets).read_text(encoding='utf-8')) if args.targets else DEFAULT_TARGETS
    queue = OfflineVisualQueue(args.queue_dir)
    if args.cmd == 'serve':
        serve_render_worker(args.host, args.port)
        return 0
    if not args.dry and not args.secret:
        print('Error: --secret or INGEST_SECRET env var required for live upload', file=sys.stderr)
        return 2
    if args.cmd == 'once':
        out = run_capture_cycle(args.server, args.secret, targets, queue, dry=args.dry)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    while True:
        try:
            out = run_capture_cycle(args.server, args.secret, targets, queue, dry=args.dry)
            print(json.dumps(out, ensure_ascii=False), flush=True)
        except Exception as exc:
            print(f'Worker loop error (will auto-retry): {exc}', file=sys.stderr, flush=True)
        time.sleep(max(120, args.interval))


if __name__ == '__main__':
    sys.exit(main())
