import json,tempfile,time,unittest
import app
class ActivityTest(unittest.TestCase):
    def test_only_recorded_recent_transitions(self):
        old_db,old_engine=app.DB,app.ENGINE
        try:
            with tempfile.TemporaryDirectory() as d:
                app.DB=d+'/activity.db';app.init()
                now=int(time.time())
                with app.db(write=True) as c:
                    c.execute('INSERT INTO products(id,payload) VALUES(?,?)',('shlii:test',json.dumps({'merchant':'shlii','name':'Retired'})))
                    for key,kind,ts in [('dmit:186','restock',now-100),('dmit:186','soldout',now-10),('dmit:186','restock',now-86401),('dmit:186','restock',now+60),('shlii:test','restock',now-1),('missing:123','restock',now-1)]:
                        c.execute('INSERT INTO events(product,kind,ts,source) VALUES(?,?,?,?)',(key,kind,ts,'stockping'))
                x=app.recent_activity(now)
                self.assertEqual(x['restock_24h'],1);self.assertEqual(x['soldout_24h'],1)
                self.assertEqual([r['kind'] for r in x['events']],['soldout','restock'])
        finally:app.DB=old_db;app.ENGINE=old_engine
