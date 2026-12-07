#!/usr/bin/env python3
"""Browser smoke test; Playwright is a test-only dependency. No external traffic."""
import argparse,os,pathlib,sys,tempfile,threading,time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright,expect
import app

def main():
 p=argparse.ArgumentParser();p.add_argument('--url');p.add_argument('--executable');p.add_argument('--screenshots',type=pathlib.Path);a=p.parse_args()
 with tempfile.TemporaryDirectory() as d:
  server=None
  if not a.url:
   app.DB=d+'/browser.db';app.init();server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler);threading.Thread(target=server.serve_forever,daemon=True).start();a.url='http://127.0.0.1:'+str(server.server_port)
  try:
   with sync_playwright() as pw:
    browser=pw.chromium.launch(headless=True,executable_path=a.executable,args=['--no-sandbox','--disable-dev-shm-usage'],timeout=10000)
    for width,height in [(1440,900),(390,844)]:
     context=browser.new_context(viewport={'width':width,'height':height});page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
     page.goto(a.url,wait_until='domcontentloaded',timeout=15000);expect(page.locator('#total')).not_to_have_text('—',timeout=15000);expect(page.locator('#app-version')).to_have_text('v'+app.VERSION)
     assert page.locator('#rows tr').count()>0,'no product rows'
     expect(page.locator('#merchant-strip .provider-mark').first).to_be_visible();assert page.locator('#merchant-strip button').count()>=58
     expect(page.locator('#catalog-view')).to_have_attribute('data-view','cards');expect(page.locator('#rows .spec-grid').first).to_be_visible();assert page.locator('#rows .spec-grid').first.locator('.spec-metric').count()==5
     page.locator('#view-cards').click();expect(page.locator('#catalog-view')).to_have_attribute('data-view','cards');page.locator('#view-table').click();expect(page.locator('#catalog-view')).to_have_attribute('data-view','table')
     page.locator('#region-presets button').filter(has_text='香港').click();expect(page.locator('#region')).to_have_value('HK');page.locator('#reset-filters').click();page.locator('#route-presets button').filter(has_text='9929').click();expect(page.locator('#route')).to_have_value('9929');page.locator('#reset-filters').click()
     page.locator('#tab-activity').click();expect(page.locator('#activity-panel')).to_be_visible();expect(page.locator('#restock-count')).not_to_have_text('—');page.locator('#events-all').click();page.locator('#tab-products').click();page.locator('#theme-toggle').click();page.locator('#theme-toggle').click();expect(page.locator('html')).to_have_attribute('data-theme','dark');page.locator('#theme-toggle').click()
     page.locator('#query').fill('DMIT MALIBU');expect(page.locator('#rows')).to_contain_text('MALIBU');expect(page.locator('#rows .spec-grid').first).to_contain_text('1');expect(page.locator('#rows .provider-mark').first).to_be_visible()
     page.locator('#rows button').filter(has_text='详情').first.click();expect(page.locator('#history-dialog')).to_be_visible();expect(page.locator('#history-info')).not_to_contain_text('正在');expect(page.locator('#history-specs .spec-grid')).to_be_visible();page.locator('.detail-raw summary').click();expect(page.locator('#history-raw')).to_contain_text('MALIBU')
     page.locator('#history-close').click();page.locator('#rows tr').filter(has_text='MALIBU').first.locator('.pin').click();page.locator('#quick-pinned').click();expect(page.locator('#rows')).to_contain_text('MALIBU');assert page.locator('#rows tr').filter(has_text='MALIBU').first.locator('.pin').get_attribute('aria-pressed')=='true';page.locator('#quick-pinned').click();page.locator('#stat-unknown').click();expect(page.locator('#stock')).to_have_value('unknown');page.locator('#reset-filters').click();page.locator('#quick-in').click();expect(page.locator('#stock')).to_have_value('in');page.locator('#reset-filters').click();assert page.locator('#query').input_value()=='' and page.locator('#stock').input_value()=='';page.locator('#quick-archive').click();assert page.locator('#quick-archive').get_attribute('aria-pressed')=='true';page.locator('#reset-filters').click();page.locator('#sort-order').select_option('price');assert '币种与账期' in page.locator('#count').inner_text();page.locator('#reset-filters').click();
     if width<650:
      catalog=page.locator('#catalog-view')
      expect(catalog.locator('thead')).to_be_visible()
      assert catalog.evaluate('(el) => el.scrollWidth > el.clientWidth'), 'mobile list must scroll within its container'
      page.locator('#view-cards').click()
      expect(catalog.locator('thead')).to_be_hidden()
      assert catalog.evaluate('(el) => el.scrollWidth <= el.clientWidth + 1'), 'mobile cards must fit their container'
     page.locator('#tab-merchants').click();expect(page.locator('#coverage')).to_be_visible()
     assert page.locator('#coverage-rows tr').count()>=57,'merchant coverage missing'
     page.locator('#coverage-rows button').first.click();expect(page.locator('#merchant-dialog')).to_be_visible();page.locator('#merchant-close').click();page.locator('#tab-products').click();expect(page.locator('#products-panel')).to_be_visible();page.locator('#tab-health').click();expect(page.locator('#diagnostics-download')).to_be_visible();page.locator('#tab-products').click();
     if width<650 and page.locator('#filters-toggle').get_attribute('aria-expanded')=='false':page.locator('#filters-toggle').click()
     if not page.locator('#advanced').evaluate('(el)=>el.open'):page.locator('#advanced summary').click()
     expect(page.locator('#source-filter')).to_be_visible();page.locator('#min-ram').select_option('2048');expect(page.locator('#active-filters')).to_contain_text('2 GB');page.locator('#min-ram').select_option('');page.locator('#budget-presets button').filter(has_text='$50 / 年').click();expect(page.locator('#max-price')).to_have_value('50');expect(page.locator('#currency')).to_have_value('USD');expect(page.locator('#cycle')).to_have_value('year');page.locator('#reset-filters').click();page.locator('#advanced summary').click()
     if width<650 and page.locator('#filters-toggle').get_attribute('aria-expanded')=='true':page.locator('#filters-toggle').click()
     cdp=context.new_cdp_session(page)
     def evaluate(expression):return cdp.send('Runtime.evaluate',{'expression':expression,'returnByValue':True})['result'].get('value')
     assert evaluate('document.documentElement.scrollWidth <= innerWidth+1'),'page horizontal overflow'
     if a.screenshots:
      a.screenshots.mkdir(parents=True,exist_ok=True);page.screenshot(path=str(a.screenshots/f'{width}.png'),full_page=True)
     page.route('**/api/dashboard?view=compact',lambda route:route.abort());evaluate('refresh()');expect(page.locator('#status')).to_contain_text('自动重试中',timeout=20000)
     assert page.locator('#available').inner_text()=='—','unconfirmed stock cannot appear available'
     assert evaluate("all.every(r=>r.status==='unknown')"), 'unconfirmed stock promoted'
     page.unroute('**/api/dashboard?view=compact');expect(page.locator('#status')).to_have_attribute('data-state','connected',timeout=15000)
     assert page.locator('#available').inner_text()=='0','automatic recovery failed'
     assert not page.locator('#rows').get_by_text('仅档案',exact=True).count()
     assert not errors,errors
     context.close();print(f'PASS: browser {width}x{height}, filters, history, coverage, offline stale-state handling',flush=True)
    browser.close()
  finally:
   if server:server.shutdown();server.server_close()
if __name__=='__main__':main()
