import unittest,tempfile,json,sys,contextlib,io,subprocess
from pathlib import Path
from datetime import date
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import hunter as h
from valuation import Valuator
from reporting import canonical,listing_key,unique,write_report
from catalog import build

class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.addCleanup(self.t.cleanup);p=Path(self.t.name);(p/'c').write_text(json.dumps(build()));(p/'s').write_text('[]');self.v=Valuator({'catalog':p/'c','sales':p/'s'})
    def test_unique_ids(self):
        self.assertGreaterEqual(len(self.v.catalog),57)
        self.assertEqual(len(self.v.catalog),len(set(self.v.catalog)))
    def test_m4(self):self.assertEqual(self.v.match('MacBook Pro 14-inch M4 16GB 512GB SSD'),'macbook-pro-14-m4-16-512')
    def test_air(self):self.assertEqual(self.v.match('MacBook Air 15-inch M3 24GB 1TB SSD'),'macbook-air-15-m3-24-1024')
    def test_air_legacy(self):self.assertEqual(self.v.match('MacBook Air 13 M4 16GB 256GB'),'macbook-air-13-m4-16-256')
    def test_wrong_chip(self):self.assertIsNone(self.v.match('MacBook Pro 14 M4 Pro 16GB 512GB'))
    def test_conflicting_ram(self):self.assertIsNone(self.v.match('MacBook Pro 14 M4 16GB 32GB 512GB'))
    def test_conflicting_storage(self):self.assertIsNone(self.v.match('MacBook Air 13 M4 16GB 256GB 1TB'))
    def test_ambiguous_size(self):self.assertIsNone(self.v.match('MacBook Air M4 16GB 256GB'))
    def test_gpu_suffix(self):self.assertEqual(self.v.match('RTX 4070 Ti Super 16GB Graphics Card'),'rtx-4070-ti-super-16gb-desktop')
    def test_gpu_plain(self):self.assertEqual(self.v.match('RTX 4070 12GB Graphics Card'),'rtx-4070-12gb-desktop')
    def test_gpu_mobile(self):self.assertIsNone(self.v.match('RTX 4070 12GB laptop GPU'))
    def test_gpu_memory(self):self.assertEqual(self.v.match('RTX 5060 Ti 16GB graphics card'),'rtx-5060-ti-16gb-desktop')
    def test_gpu_wrong_memory(self):self.assertIsNone(self.v.match('RTX 5060 16GB graphics card'))
    def test_ps5(self):self.assertEqual(self.v.match('PS5 Slim Disc 1TB'),'ps5-slim-disc-1tb')
    def test_ps5_digital(self):self.assertEqual(self.v.match('PS5 Slim Digital 825GB'),'ps5-slim-digital-825gb')
    def test_ps5_ambiguous(self):self.assertIsNone(self.v.match('PS5 Slim Digital Disc 1TB'))
    def test_no_bundle(self):self.assertIsNone(self.v.match('RTX 4070 12GB Graphics Card gaming PC'))

class DedupReportTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.addCleanup(self.t.cleanup);self.p=Path(self.t.name);self.ledger=h.Ledger(self.p/'db');self.addCleanup(self.ledger.db.close)
    def deal(self,**kw):
        d=dict(source='JSON:a',id='a',title='MacBook Pro',url='https://example.invalid/product?variant=1&utm_source=x',price=h.D('500'),shipping=h.D('0'),condition='used_good',independent=True);d.update(kw);return h.Deal(**d)
    def test_canonical(self):self.assertEqual(canonical(self.deal().url),'https://example.invalid/product?variant=1')
    def test_cross_source(self):
        a=self.deal();b=self.deal(source='JSON:b',id='b',url='https://example.invalid/product?variant=1');self.assertEqual(len(unique([a,b])),1);self.ledger.mark(a);self.assertTrue(self.ledger.seen(b))
    def test_variant(self):self.assertNotEqual(listing_key(self.deal()),listing_key(self.deal(url='https://example.invalid/product?variant=2')))
    def test_same_source_variant(self):
        self.ledger.mark(self.deal());self.assertFalse(self.ledger.seen(self.deal(url="https://example.invalid/product?variant=2")))
    def test_price(self):self.assertNotEqual(listing_key(self.deal()),listing_key(self.deal(price=h.D('400'))))
    def test_condition(self):self.assertNotEqual(listing_key(self.deal()),listing_key(self.deal(condition='new')))
    def test_restricted(self):
        d=self.deal(restricted=True);self.assertIsNone(listing_key(d));self.ledger.mark(d);self.assertEqual(self.ledger.db.execute('select count(*) from cross_sent').fetchone()[0],0)
    def test_other_source(self):self.assertIsNone(listing_key(self.deal(source='PriceBuddy',independent=False)))
    def test_expired_ledger(self):
        d=self.deal();self.ledger.mark(d);self.ledger.db.execute('update sent set t=0');self.ledger.db.execute('update cross_sent set t=0');self.assertFalse(self.ledger.seen(d))
    def test_report_safe(self):
        p=self.p/'report.html';write_report(p,[self.deal(title='<script>alert(1)</script>'),self.deal(title='secret restricted',restricted=True),self.deal(title='secret PB',source='PriceBuddy',independent=False)],0,True);s=p.read_text();self.assertIn('&lt;script&gt;',s);self.assertNotIn('<script>',s);self.assertNotIn('secret',s);self.assertIn('DRY RUN',s)
    def test_live_report_no_synthetic(self):
        p=self.p/'report.html';write_report(p,[self.deal(title='synthetic marker',synthetic=True)],0,False);self.assertNotIn('synthetic marker',p.read_text())
    def test_unknown_price_guard(self):self.assertFalse(h.qualifies(self.deal(price=None),{'rules':[{'include':['MacBook'],'allow_unknown_price':True,'require_valuation':True}]}))
    def test_shipping_guard(self):self.assertFalse(h.qualifies(self.deal(shipping=None),{'rules':[{'include':['MacBook'],'require_known_shipping':True}]}))
    def test_scan_report(self):
        p=self.p/'report.html';cfg={'sources':[{'type':'manual','enabled':True,'path':'x'}],'rules':[{'include':['MacBook']}],'report':{'enabled':True,'path':str(p)}}
        a=self.deal();b=self.deal(source='JSON:b',id='b');self.ledger.mark(a)
        with patch('hunter.manual',return_value=iter([a,b])),contextlib.redirect_stdout(io.StringIO()) as out:self.assertEqual(h.scan(cfg,self.ledger,h.Ebay(),True),0)
        self.assertEqual(out.getvalue(),'');self.assertIn('1 candidates',p.read_text())
    def test_same_evidence(self):
        (self.p/'c').write_text(json.dumps([{'id':'x','required':['MacBook']}]))
        rows=[{'transaction_id':str(i),'model':'x','condition':'used_good','date':date.today().isoformat(),'price':900,'shipping':0,'currency':'USD','kind':'completed_sale','authorized':True,'restricted':False,'tax_excluded':True,'evidence_source':'test','evidence_ref':str(i if i!=4 else 0)} for i in range(5)]
        (self.p/'s').write_text(json.dumps(rows));v=Valuator({'catalog':self.p/'c','sales':self.p/'s'});self.assertIsNone(v.estimate(self.deal()))
    def test_preflight(self):
        root=Path(__file__).resolve().parents[1];p=subprocess.run([sys.executable,'hunter.py','--config','config.demo.json','check'],cwd=root,capture_output=True,text=True);self.assertEqual(p.returncode,0);self.assertEqual(json.loads(p.stdout)['active_sources'],['manual'])
if __name__=='__main__':unittest.main()
