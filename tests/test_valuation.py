import unittest,tempfile,json,sys,io,contextlib
from pathlib import Path
from datetime import date,timedelta
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import hunter as h
from valuation import Valuator
D=h.D
class ValuationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.root=Path(self.tmp.name)
        self.cat=[{'id':'m4-14-16-512','required':[r'macbook pro',r'\b14\b',r'\bm4\b',r'\b16\s*gb\b',r'\b512\s*gb\b'],'forbidden':[r'm4\s*(pro|max)',r'\b1\s*tb\b']}]
        self.rows=[{'transaction_id':str(i),'model':'m4-14-16-512','condition':'used_good','date':date.today().isoformat(),'price':p,'shipping':0,'currency':'USD','kind':'completed_sale','authorized':True,'restricted':False,'tax_excluded':True,'evidence_source':'synthetic test','evidence_ref':str(i),'synthetic':True} for i,p in enumerate([850,880,900,920,950])]
    def val(self,**kw):
        (self.root/'catalog.json').write_text(json.dumps(self.cat));(self.root/'sales.json').write_text(json.dumps(self.rows));return Valuator(dict(catalog=str(self.root/'catalog.json'),sales=str(self.root/'sales.json'),allow_synthetic=True,**kw))
    def deal(self,**kw):
        p=dict(source='Authorized input',id='candidate',title='MacBook Pro 14 M4 16GB 512GB',url='https://example.invalid/1',price=D('600'),shipping=D('20'),condition='used_good');p.update(kw);return h.Deal(**p)
    def test_estimate(self):
        e=self.val().estimate(self.deal());self.assertEqual(e['reference'],D('900'));self.assertEqual(e['lower'],D('865'));self.assertEqual(e['n'],5);self.assertAlmostEqual(float(e['discount']),31.111111,5)
    def test_missing_variant(self):self.assertIsNone(self.val().estimate(self.deal(title='MacBook Pro M4 16GB 512GB')))
    def test_other_chip(self):self.assertIsNone(self.val().estimate(self.deal(title='MacBook Pro 14 M4 Pro 16GB 512GB')))
    def test_ambiguous(self):self.cat.append(dict(self.cat[0],id='other'));self.assertIsNone(self.val().estimate(self.deal()))
    def test_wrong_condition(self):self.assertIsNone(self.val().estimate(self.deal(condition='new')))
    def test_shipping_unknown(self):self.assertIsNone(self.val().estimate(self.deal(shipping=None)))
    def test_restricted(self):self.assertIsNone(self.val().estimate(self.deal(restricted=True)))
    def test_other_source(self):self.assertIsNone(self.val().estimate(self.deal(source='PriceBuddy')))
    def test_duplicate(self):self.rows.append(dict(self.rows[0]));self.assertIsNone(self.val().estimate(self.deal()))
    def test_stale(self):self.rows[0]['date']=(date.today()-timedelta(days=91)).isoformat();self.assertIsNone(self.val().estimate(self.deal()))
    def test_future(self):self.rows[0]['date']=(date.today()+timedelta(days=1)).isoformat();self.assertIsNone(self.val().estimate(self.deal()))
    def test_asking_price(self):self.rows[0]['kind']='listing';self.assertIsNone(self.val().estimate(self.deal()))
    def test_unlicensed(self):self.rows[0]['authorized']=False;self.assertIsNone(self.val().estimate(self.deal()))
    def test_restricted_sample(self):self.rows[0]['restricted']=True;self.assertIsNone(self.val().estimate(self.deal()))
    def test_wide_spread(self):
        for r,p in zip(self.rows,[200,400,900,2000,3000]):r['price']=p
        self.assertIsNone(self.val().estimate(self.deal()))
    def test_self_comparison(self):self.assertIsNone(self.val().estimate(self.deal(id='0')))
    def test_synthetic_default_off(self):
        self.val();v=Valuator({'catalog':str(self.root/'catalog.json'),'sales':str(self.root/'sales.json')});self.assertIsNone(v.estimate(self.deal()))
    def test_discount_uses_lower_quartile(self):
        d=self.deal();d.valuation=self.val().estimate(d);self.assertFalse(h.qualifies(d,{'rules':[{'include':['MacBook'],'min_discount':30,'require_valuation':True}]}));self.assertTrue(h.qualifies(d,{'rules':[{'include':['MacBook'],'min_discount':25,'require_valuation':True}]}))
    def test_require_valuation(self):self.assertFalse(h.qualifies(self.deal(),{'rules':[{'include':['MacBook'],'require_valuation':True}]}))
    def test_rank_end_to_end(self):
        self.val();cfg={'max_alerts':1,'sources':[{'type':'manual','enabled':True,'path':'x'}],'rules':[{'include':['MacBook'],'require_valuation':True}],'valuation':{'enabled':True,'catalog':str(self.root/'catalog.json'),'sales':str(self.root/'sales.json'),'allow_synthetic':True}}
        ledger=h.Ledger(self.root/'db');self.addCleanup(ledger.db.close)
        a=self.deal(id='a',price=D('700'));b=self.deal(id='b',price=D('500'),url='https://example.invalid/b')
        out=io.StringIO()
        with patch('hunter.manual',return_value=iter([a,b])),contextlib.redirect_stdout(out):self.assertEqual(h.scan(cfg,ledger,h.Ebay(),True),0)
        self.assertIn('https://example.invalid/b',out.getvalue());self.assertNotIn('https://example.invalid/1',out.getvalue())
        with self.assertRaises(ValueError):h.scan(cfg,ledger,h.Ebay(),False)
if __name__=='__main__':unittest.main()
