import importlib.util,pathlib,unittest,tempfile,os,json,urllib.request,threading
from unittest.mock import patch
import app
spec=importlib.util.spec_from_file_location('verify_telegram',pathlib.Path(__file__).parent/'tools/verify-telegram.py');verify=importlib.util.module_from_spec(spec);spec.loader.exec_module(verify)

class OperatorTests(unittest.TestCase):
    def test_authentication_no_message(self):
        with patch.object(app,'TOKEN','test-token'),patch.object(app,'tg',return_value={'is_bot':True,'id':1}) as tg:
            self.assertTrue(verify.verify()['passed']);tg.assert_called_once_with('getMe',{})
    def test_isolated_outbox_confirmed(self):
        original=app.DB;engine=app.ENGINE
        with tempfile.TemporaryDirectory() as d:
            app.DB=d+'/production.db';app.init()
            try:
                calls=[]
                def tg(method,params):
                    calls.append((method,params))
                    if method=='getMe':return {'is_bot':True,'id':1}
                    return {'message_id':123,'chat':{'id':456}}
                with patch.object(app,'TOKEN','test-token'),patch.object(app,'tg',side_effect=tg),patch.dict(os.environ,{'TG_ALLOWED_CHAT_IDS':'456'}):
                    r=verify.verify(456,True);self.assertTrue(r['passed'],r);self.assertEqual(r['delivery_state'],'delivered');self.assertEqual(r['message_id'],123)
                self.assertEqual([x[0] for x in calls],['getMe','sendMessage']);self.assertIn('并非真实补货',calls[1][1]['text']);self.assertNotIn('reply_markup',calls[1][1]);self.assertEqual(app.DB,d+'/production.db')
                with app.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM outbox').fetchone()[0],0);self.assertEqual(c.execute('SELECT count(*) FROM subs').fetchone()[0],0)
            finally:app.DB=original;app.ENGINE=engine
    def test_blocked_or_wrong_recipient(self):
        with patch.object(app,'TOKEN','test-token'),patch.object(app,'tg') as tg,patch.dict(os.environ,{'TG_ALLOWED_CHAT_IDS':'456'}):
            self.assertFalse(verify.verify(457,True)['passed']);tg.assert_not_called()
        with patch.object(app,'TOKEN','test-token'),patch.object(app,'tg',side_effect=[{'is_bot':True,'id':1},{'message_id':1,'chat':{'id':999}}]),patch.dict(os.environ,{'TG_ALLOWED_CHAT_IDS':'456'}):
            self.assertFalse(verify.verify(456,True)['passed'])
    def test_summary_omits_product_payload(self):
        old=app.DB;engine=app.ENGINE
        with tempfile.TemporaryDirectory() as d:
            app.DB=d+'/test.db';app.init();server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler);t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                with urllib.request.urlopen('http://127.0.0.1:'+str(server.server_port)+'/api/summary') as r:data=json.load(r)
                self.assertEqual(data['coverage']['target_merchants'],58);self.assertNotIn('products',data);self.assertIn('delivery',data['health'])
            finally:server.shutdown();server.server_close();t.join();app.DB=old;app.ENGINE=engine
