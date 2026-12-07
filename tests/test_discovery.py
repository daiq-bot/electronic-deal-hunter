import contextlib, io, json, os, sys, tempfile, threading, unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import hunter as h
from discovery import parse_rows
from risk_ai import evaluate

class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.row={'id':'a','title':'MacBook Pro 14 M4 16GB 512GB','description':'Minor cosmetic wear','condition':'used_good','price':600,'shipping':0,'currency':'USD','url':'https://example.invalid/a','observed_at':datetime.now(timezone.utc).isoformat(),'kind':'fixed_price','availability':'in_stock','authorized':True,'restricted':False,'synthetic':False,'evidence_ref':'test-evidence','allow_ai':True}
    def payload(self,**kw): return {'schema':'edh-listings-v1','listings':[dict(self.row,**kw)]}
    def test_valid(self):self.assertEqual(len(list(parse_rows(self.payload()))),1)
    def test_bad_schema(self):
        with self.assertRaises(ValueError):list(parse_rows({'listings':[]}))
    def test_restricted(self):self.assertEqual(list(parse_rows(self.payload(restricted=True))),[])
    def test_unauthorized(self):self.assertEqual(list(parse_rows(self.payload(authorized=False))),[])
    def test_synthetic(self):self.assertEqual(list(parse_rows(self.payload(synthetic=True))),[])
    def test_auction(self):self.assertEqual(list(parse_rows(self.payload(kind='auction'))),[])
    def test_out_of_stock(self):self.assertEqual(list(parse_rows(self.payload(availability='sold'))),[])
    def test_stale(self):self.assertEqual(list(parse_rows(self.payload(observed_at=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat()))),[])
    def test_future(self):self.assertEqual(list(parse_rows(self.payload(observed_at=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()))),[])
    def test_missing_evidence(self):self.assertEqual(list(parse_rows(self.payload(evidence_ref=''))),[])
    def test_naive_time(self):self.assertEqual(list(parse_rows(self.payload(observed_at=datetime.now().isoformat()))),[])
    def test_currency(self):self.assertEqual(list(parse_rows(self.payload(currency='CAD'))),[])
    def test_permission(self):
        with self.assertRaises(h.FetchError):list(h.structured({'authorized':True}))
    def test_ai_permission(self):
        with patch('hunter.request',return_value=self.payload()):
            d=list(h.structured({'authorized':True,'independent_data':True,'name':'test','url':'http://localhost'}))[0]
        self.assertFalse(d.ai_allowed)
    def test_description_risk(self):
        d=h.Deal('JSON:test','a','MacBook','https://example.invalid/a',h.D('500'),description='for parts')
        self.assertFalse(h.qualifies(d,{'rules':[{'include':['MacBook']}]}))
    def test_http_pipeline(self):
        # Real loopback HTTP requests, simulated external data/provider and notification.
        rows=self.payload();rows['listings'].append(dict(self.row,id='b',description='for parts',price=100));rows['listings'].append(dict(self.row,id='c',price=700))
        received=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def reply(self,obj):
                b=json.dumps(obj).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
            def do_GET(self):self.reply(rows)
            def do_POST(self):
                received.append((self.path,json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                self.reply({'choices':[{'message':{'content':json.dumps({'verdict':'review','risks':[{'code':'damage','evidence':'Minor cosmetic wear'}]})}}]})
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            base=f'http://127.0.0.1:{server.server_port}'
            with tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp);(p/'cat').write_text(json.dumps([{'id':'m4','required':['MacBook Pro',r'\b14\b',r'\bm4\b','16GB','512GB'],'forbidden':['M4 Pro','M4 Max']}]))
                sales=[{'transaction_id':'s'+str(i),'model':'m4','condition':'used_good','date':date.today().isoformat(),'price':v,'shipping':0,'currency':'USD','kind':'completed_sale','authorized':True,'restricted':False,'tax_excluded':True,'evidence_source':'test','evidence_ref':str(i)} for i,v in enumerate([850,880,900,920,950])];(p/'sales').write_text(json.dumps(sales))
                cfg={'sources':[{'type':'json','enabled':True,'authorized':True,'independent_data':True,'allow_ai':True,'url':base+'/listings','name':'test'}],'rules':[{'include':['MacBook'],'require_valuation':True,'min_discount':20}],'max_alerts':1,'valuation':{'enabled':True,'catalog':str(p/'cat'),'sales':str(p/'sales')},'ai':{'enabled':True,'authorized':True,'url':base+'/v1','model':'test-model','max_per_scan':1}}
                ledger=h.Ledger(p/'db')
                try:
                    with patch.dict(os.environ,{'DEAL_AI_KEY':'test-key'}),patch('hunter.send') as send,contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(h.scan(cfg,ledger,h.Ebay(),True),0);send.assert_not_called();self.assertIn('https://example.invalid/a',out.getvalue());self.assertEqual(received,[])
                        self.assertEqual(h.scan(cfg,ledger,h.Ebay(),False),0);send.assert_called_once();msg=send.call_args.args[0];self.assertIn('Minor cosmetic wear',msg);self.assertIn('成交中位数 $900.00',msg);self.assertEqual(received[0][0],'/v1/chat/completions')
                        self.assertEqual(h.scan(cfg,ledger,h.Ebay(),False),0);send.assert_called_once();self.assertEqual(len(received),1)
                finally:ledger.db.close()
        finally:server.shutdown();server.server_close();thread.join()

class AITests(unittest.TestCase):
    def setUp(self):
        self.d=h.Deal('JSON:test','a','MacBook','https://example.invalid/a',h.D('500'),description='Screen flickers',ai_allowed=True,independent=True)
        self.cfg={'enabled':True,'authorized':True,'url':'http://localhost/v1','model':'test'}
    def runai(self,payload):return evaluate(self.d,self.cfg,lambda *a,**k:{'choices':[{'message':{'content':json.dumps(payload)}}]},lambda k:'token')
    def test_clear(self):self.assertEqual(self.runai({'verdict':'clear','risks':[]})['verdict'],'clear')
    def test_evidence(self):self.assertEqual(self.runai({'verdict':'review','risks':[{'code':'damage','evidence':'Screen flickers'}]})['verdict'],'review')
    def test_hallucination(self):
        with self.assertRaises(ValueError):self.runai({'verdict':'review','risks':[{'code':'damage','evidence':'water damage'}]})
    def test_restricted(self):self.d.restricted=True;self.assertIsNone(self.runai({}))
    def test_not_allowed(self):self.d.ai_allowed=False;self.assertIsNone(self.runai({}))
    def test_inconsistent(self):
        with self.assertRaises(ValueError):self.runai({'verdict':'review','risks':[]})
if __name__=='__main__':unittest.main()
