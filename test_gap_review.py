"""Regression coverage for enabled product orders and gap reconciliation."""
import tempfile
import time
import unittest
from unittest.mock import patch
import app
import discovery
import gap_review as gap
import registry

GC='https://www.greencloudvps.com/billing/store/ssd-kvm-vps'
HOSTS=registry.hosts_for('greencloud')

def card(label='', order='Order Now', extra=''):
    return ('<div class="product"><h3>KVM Test 2</h3>'
            '<p>2 CPU / 2GB RAM / 30GB SSD</p>'
            f'<span>{label}</span><a href="{GC}/test-plan" {extra}>{order}</a></div>')

class OrderControls(unittest.TestCase):
    def state(self,html):
        rows,_=discovery.parse_catalog(html,GC,'greencloud',HOSTS)
        self.assertEqual(len(rows),1)
        return rows[0][1]

    def test_zero_orders_overrides_enabled_order(self):
        for label in ('0 Orders','0 Order','0 Available','0 In Stock','库存为0','已售罄'):
            with self.subTest(label=label):
                self.assertEqual(self.state(card(label)), 'out')

    def test_valid_order_without_stock_number(self):
        self.assertEqual(self.state(card()),'in')

    def test_disabled_and_navigation_are_not_stock(self):
        self.assertEqual(self.state(card(extra='aria-disabled="true"')),'unknown')
        self.assertEqual(self.state(card(order='View details')),'unknown')

    def test_nearby_product_does_not_leak_stock(self):
        html=card('0 Orders')+card().replace('test-plan','another-plan').replace('KVM Test 2','KVM Test 3')
        rows,_=discovery.parse_catalog(html,GC,'greencloud',HOSTS)
        self.assertEqual({p['name']:s for p,s in rows},{'KVM Test 2':'out','KVM Test 3':'in'})

    def test_nosla_scoped_orders(self):
        base='https://ccp.nosla.cloud/order/main/packages/lax-winter26/?group_id=64'
        html='<div><h3>Test Plan</h3><table><tr><td>CPU</td><td>2</td></tr><tr><td>内存</td><td>2GB</td></tr><tr><td>硬盘</td><td>30GB</td></tr></table><a href="/order/main/packages/lax-winter26/?group_id=64&amp;package_id=123">立即订购</a></div>'
        rows,_=discovery.nosla_rows(html,base,registry.hosts_for('nosla'))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][1],'in')
        rows,_=discovery.nosla_rows(html.replace('立即订购','立即订购</a><span>售罄</span><a>'),base,registry.hosts_for('nosla'))
        self.assertEqual(rows[0][1],'out')

class GapMigration(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=app.DB
        app.DB=self.tmp.name+'/radar.db'
        app.init()
        self.e=app.ENGINE
        self.now=int(time.time())-2

    def tearDown(self):
        self.e.stop.set()
        app.DB=self.db
        self.tmp.cleanup()

    def item(self,pid=''):
        url=GC+'/test-plan' if not pid else 'https://www.greencloudvps.com/billing/cart.php?a=add&pid='+pid
        key=discovery.product_link(url,'greencloud',HOSTS)[0]
        return dict(id=key,merchant='greencloud',pid=pid,name='Unique Gap Test 99887',region='US-LAX',url=url,kind='unclassified',price='$10/month',specs='2 CPU / 2GB RAM / 30GB SSD',traffic='1TB / 1Gbps',spec_structured=dict(cpu=2,ram_mb=2048,disk_gb=30,traffic_gb=1000,port_mbps=1000))

    def test_unique_match_preserves_stock_and_subscription(self):
        old,new=self.item(),self.item('99887')
        with app.db(write=True) as c:
            self.e.ingest(c,'catalog',old,old['id'],'unknown',None,self.now)
            self.e.ingest(c,'stockping',new,'test-99887','out',self.now,self.now,notify=False)
            c.execute('INSERT INTO subs VALUES(?,?)',(42,old['id']))
            self.assertEqual(gap.reconcile_aggregate(self.e,c,'stockping',[({},new,'test-99887')],{new['id']},self.now),1)
            self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],new['id'])
            self.assertEqual(c.execute('SELECT product FROM product_aliases WHERE old_id=?',(old['id'],)).fetchone()[0],new['id'])
            self.assertFalse(c.execute('SELECT 1 FROM products WHERE id=?',(old['id'],)).fetchone())
        row=next(p for p in self.e.products() if p['id']==new['id'])
        self.assertEqual(row['status'],'out')
        self.assertEqual(row['observed'],self.now)

    def test_no_merge_when_price_conflicts(self):
        old,new=self.item(),dict(self.item('99887'),price='$20/month')
        self.assertFalse(gap.compatible(old,new,True))

    def test_gap_observation_removed_when_aggregate_takes_over(self):
        p=self.item('99887')
        with app.db(write=True) as c:
            self.e.ingest(c,'gap',p,p['id'],'in',self.now,self.now,ttl=3600,notify=False)
            self.e.ingest(c,'stockping',p,'test-99887','out',self.now+1,self.now+1,notify=False)
            self.assertFalse(c.execute("SELECT 1 FROM observations WHERE source='gap' AND product=?",(p['id'],)).fetchone())
        self.assertEqual(next(x for x in self.e.products() if x['id']==p['id'])['status'],'out')


    def test_three_state_partition_and_fallback_is_not_observation(self):
        p=self.item('99887')
        with app.db(write=True) as c:
            self.e.ingest(c,'catalog',p,p['id'],'unknown',None,self.now)
        rows=self.e.products(now=self.now)
        self.assertEqual(len(rows),sum(sum(r['status']==state for r in rows) for state in ('in','out','archived')))
        row=next(r for r in rows if r['id']==p['id'])
        self.assertEqual(row['status'],'out')
        self.assertFalse(row['stock_verified'])
        self.assertEqual(row['observed'],0)
        with app.db(write=True) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events WHERE product=?",(p['id'],)).fetchone()[0],0)
            self.e.ingest(c,'stockping',p,p['id'],'in',self.now,self.now,ttl=30)
        row=next(r for r in self.e.products(now=self.now+31) if r['id']==p['id'])
        self.assertEqual(row['status'],'out')
        self.assertFalse(row['stock_verified'])
        self.assertEqual(row['last_known_stock']['status'],'in')
        with app.db(write=True) as c:
            self.e.ingest(c,'stockping',p,p['id'],'in',self.now+32,self.now+32,ttl=30)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events WHERE product=?",(p['id'],)).fetchone()[0],0)

    def test_archive_survives_expiry_and_reopens_without_false_restock(self):
        p=self.item('99887')
        with app.db(write=True) as c:
            self.e.ingest(c,'catalog',p,p['id'],'unknown',None,self.now)
            self.e.archive_product(c,p['id'],'reviewed_unlisted',p['url'],self.now)
            self.e.ingest(c,'stockping',p,p['id'],'out',self.now+1,self.now+1,ttl=30)
        self.assertEqual(next(r for r in self.e.products(now=self.now+2) if r['id']==p['id'])['status'],'archived')
        self.assertEqual(next(r for r in self.e.products(now=self.now+86401) if r['id']==p['id'])['status'],'archived')
        with app.db(write=True) as c:
            self.e.migrate_lifecycle(c,self.now+86401)
            self.assertTrue(c.execute("SELECT 1 FROM product_lifecycle WHERE product=?",(p['id'],)).fetchone())
            self.e.ingest(c,'stockping',p,p['id'],'in',self.now+86402,self.now+86402,ttl=30)
            self.assertFalse(c.execute("SELECT 1 FROM product_lifecycle WHERE product=?",(p['id'],)).fetchone())
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events WHERE product=?",(p['id'],)).fetchone()[0],0)
        row=next(r for r in self.e.products(now=self.now+86402) if r['id']==p['id'])
        self.assertEqual(row['status'],'in')
        self.assertTrue(row['stock_verified'])

if __name__=='__main__':
    unittest.main()
