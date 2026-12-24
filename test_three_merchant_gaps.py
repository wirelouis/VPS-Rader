import json,tempfile,time,unittest
from unittest.mock import patch
import app,discovery,inventory
from registry import REGISTRY

class MerchantGapTests(unittest.TestCase):
    def test_greencloud_slug_and_card(self):
        host='https://www.greencloudvps.com'
        base=host+'/billing/store/budget-kvm-sale'
        html='<section><article><div><h3>BudgetKVMCUK-2</h3><p>4096MB RAM</p><a href="/billing/store/budget-kvm-sale/budgetkvmcuk-2">Order Now</a></div><span>0 Available</span></article><article><h3>BudgetKVMCUK-3 3 Available</h3><p>8192MB RAM</p><a href="/billing/store/budget-kvm-sale/budgetkvmcuk-3">Order Now</a></article></section>'
        rows,_=discovery.parse_catalog(html,base,'greencloud',{'www.greencloudvps.com'})
        self.assertEqual({p['id']:st for p,st in rows},{'greencloud:1243':'out','greencloud:1245':'in'})
        self.assertEqual(len(REGISTRY['greencloud']['pages']),9)
    def test_nosla_stock_below_inner_wrapper(self):
        base='https://ccp.nosla.cloud/order/main/packages/demo/?group_id=99'
        def card(name,pid,stock):
            return '<article><div><h3>'+name+'</h3><input name="package_id" value="'+pid+'"><table><tr><td>CPU</td><td>1 vCPU</td></tr><tr><td>内存</td><td>1 GB</td></tr><tr><td>硬盘</td><td>10 GB</td></tr></table></div><span>'+stock+'</span></article>'
        rows,_=discovery.nosla_rows('<section>'+card('One','71','已售罄')+card('Two','72','立即订购')+'</section>',base,{'ccp.nosla.cloud'})
        self.assertEqual({p['id']:st for p,st in rows},{'nosla:package:71':'out','nosla:package:72':'unknown'})
    def test_greencloud_reviewed_slug_redirect(self):
        hosts={'www.greencloudvps.com'}
        start='https://www.greencloudvps.com/billing/cart.php?a=add&pid=1243'
        end='https://www.greencloudvps.com/billing/store/budget-kvm-sale/budgetkvmcuk-2'
        self.assertEqual(inventory.whmcs_state('<p>We are currently out of stock on this product</p>',end,'1243',hosts,start,'BudgetKVMCUK-2'),'out')
        self.assertEqual(inventory.whmcs_state('<p>We are currently out of stock on this product</p>',end,'1245',hosts,start,'BudgetKVMCUK-3'),'unknown')
