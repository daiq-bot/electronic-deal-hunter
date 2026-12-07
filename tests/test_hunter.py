import unittest, tempfile, json, os, sys, io, contextlib
from unittest.mock import patch
from pathlib import Path
from datetime import datetime, timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import hunter as h
D=h.D
class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup); self.ledger=h.Ledger(Path(self.temp.name)/'db'); self.addCleanup(self.ledger.db.close)
        self.cfg={'rules':[{'include':['MacBook'],'min_price':100,'max_price':800,'min_discount':20}],'max_alerts':5,'sources':[]}
    def deal(self,**kw):
        base=dict(source='Authorized input',id='a',title='MacBook Pro',url='https://example.invalid/a',price=D('600'),reference=D('900'),basis='test');base.update(kw);return h.Deal(**base)
    def test_money(self): self.assertEqual(h.money('19.995'),D('20.00'))
    def test_bad_money(self):
        for x in ['NaN','Infinity',None,0,-1,'abc']: self.assertIsNone(h.money(x))
    def test_url(self):
        for x in ['file:///etc/passwd','javascript:alert(1)','https://user:pass@example.com']: self.assertFalse(h.url_ok(x))
    def test_discount(self): self.assertAlmostEqual(float(self.deal().discount),33.333333,5)
    def test_good(self): self.assertTrue(h.qualifies(self.deal(),self.cfg))
    def test_risk(self): self.assertFalse(h.qualifies(self.deal(title='MacBook Pro for parts'),self.cfg))
    def test_missing_reference(self): self.assertFalse(h.qualifies(self.deal(reference=None),self.cfg))
    def test_shipping(self): self.assertFalse(h.qualifies(self.deal(shipping=D('300')),self.cfg))
    def test_currency(self): self.assertFalse(h.qualifies(self.deal(currency='CAD'),self.cfg))
    def test_unknown_price(self): self.assertFalse(h.qualifies(self.deal(price=None),self.cfg))
    def test_dedup(self):
        d=self.deal(); self.assertFalse(self.ledger.seen(d));self.ledger.mark(d);self.assertTrue(self.ledger.seen(d));self.assertFalse(self.ledger.seen(self.deal(price=D('500'))))
    def test_restricted_memory_only(self):
        d=self.deal(restricted=True);self.ledger.mark(d);self.assertTrue(self.ledger.seen(d));self.assertEqual(self.ledger.db.execute('select count(*) from sent').fetchone()[0],0)
    def test_bestbuy(self):
        obj={'results':[{'sku':'1','names':{'title':'MacBook'},'links':{'web':'https://www.bestbuy.com/x'},'prices':{'current':1000},'offers':[{'condition':'excellent','prices':{'current':700}}]}]};d=list(h.parse_bestbuy(obj))[0];self.assertTrue(d.restricted);self.assertEqual(d.discount,D('30'))
    def test_ebay(self):
        p={'itemId':'v1|1|0','title':'MacBook','itemWebUrl':'https://www.ebay.com/itm/1','price':{'value':'200','currency':'USD'},'buyingOptions':['FIXED_PRICE'],'shippingOptions':[{'shippingCost':{'value':'0','currency':'USD'}}]};d=list(h.parse_ebay({'itemSummaries':[p]}))[0];self.assertEqual(d.total,D('200'));self.assertIsNone(d.reference);p['buyingOptions']=['AUCTION'];self.assertEqual(list(h.parse_ebay({'itemSummaries':[p]})),[])
    def test_ebay_auth(self):
        with self.assertRaises(h.FetchError): list(h.Ebay().scan({'queries':['x']}))
    def test_bestbuy_auth(self):
        with self.assertRaises(h.FetchError): list(h.bestbuy({'categories':['a']}))
    def pb(self):
        return {'id':1,'title':'MacBook','insights':{'hasEnoughData':True,'dealScore':{'verdictKey':'great','lowConfidence':False},'stats':{'average':900}},'price_cache':[{'url_id':2,'url':'https://example.invalid/x','price':600,'currency':'USD','availability':None,'check_failed':False,'price_factor':1,'last_checked':datetime.now(timezone.utc).isoformat()}]}
    def test_pricebuddy(self): self.assertEqual(len(list(h.parse_pricebuddy(self.pb()))),1)
    def test_pricebuddy_unavailable(self):
        p=self.pb();p['price_cache'][0]['availability']='out_of_stock';self.assertEqual(list(h.parse_pricebuddy(p)),[])
    def test_pricebuddy_stale(self):
        p=self.pb();p['price_cache'][0]['last_checked']='2000-01-01T00:00:00Z';self.assertEqual(list(h.parse_pricebuddy(p)),[])
    def test_pricebuddy_low_confidence(self):
        p=self.pb();p['insights']['dealScore']['lowConfidence']=True;self.assertEqual(list(h.parse_pricebuddy(p)),[])
    def test_feed_ambiguity(self):
        root=h.ET.fromstring('<rss><channel><item><title>MacBook save $200</title><link>https://example.invalid/a</link></item><item><title>MacBook $500</title><link>https://example.invalid/b</link></item></channel></rss>')
        with patch('hunter.request',return_value=root): rows=list(h.feed({'authorized':True,'url':'https://example.invalid/rss','name':'x'}));self.assertIsNone(rows[0].price);self.assertEqual(rows[1].price,D('500'))
    def test_dry_never_sends(self):
        self.cfg['sources']=[{'enabled':True,'type':'manual','path':'demo.json'}]
        with patch('hunter.manual',return_value=iter([self.deal()])),patch('hunter.send') as send,contextlib.redirect_stdout(io.StringIO()): self.assertEqual(h.scan(self.cfg,self.ledger,h.Ebay(),True),0);send.assert_not_called()
    def test_live_success(self):
        self.cfg['sources']=[{'enabled':True,'type':'manual','path':'demo.json','allow_live':True}]
        with patch('hunter.manual',return_value=iter([self.deal()])),patch('hunter.send') as send: self.assertEqual(h.scan(self.cfg,self.ledger,h.Ebay(),False),0);send.assert_called_once();self.assertTrue(self.ledger.seen(self.deal()))
    def test_failed_send_retries(self):
        self.cfg['sources']=[{'enabled':True,'type':'manual','path':'demo.json','allow_live':True}]
        with patch('hunter.manual',return_value=iter([self.deal()])),patch('hunter.send',side_effect=h.FetchError('HTTP 429')): self.assertEqual(h.scan(self.cfg,self.ledger,h.Ebay(),False),1);self.assertFalse(self.ledger.seen(self.deal()))
    def test_restricted_no_send_without_permission(self):
        self.cfg['sources']=[{'enabled':True,'type':'bestbuy'}]
        with patch('hunter.bestbuy',return_value=iter([self.deal(restricted=True)])),patch('hunter.send') as send: h.scan(self.cfg,self.ledger,h.Ebay(),False);send.assert_not_called()
    def test_attach(self):
        with patch.dict(os.environ,{'PRICEBUDDY_TOKEN':'x'}),patch('hunter.request',return_value={'data':{'queued':['https://example.invalid/a']}}) as rq: h.PriceBuddy({'url':'http://localhost:8080'}).attach(1,'https://example.invalid/a');self.assertEqual(rq.call_args.kwargs['data'],{'urls':['https://example.invalid/a']})
    def test_template_valid(self): h.load(Path(__file__).resolve().parents[1]/'config.example.json')
if __name__=='__main__': unittest.main()
