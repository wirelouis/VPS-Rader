#!/usr/bin/env python3
"""Browser smoke test; Playwright is a test-only dependency. No external traffic."""
import argparse,os,pathlib,sys,tempfile,threading,time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright,expect
import app

def check_motion(page):
    """Replay compact snapshots in memory. No events are written to the server."""
    page.emulate_media(reduced_motion='no-preference')
    page.evaluate("""() => {
      clearTimeout(refreshTimer);
      clearFilters();
      scrollTo(0,0);
      const data=structuredClone(lastCompleteDashboard);
      const target=data.products.find(p=>p.id===$('rows').firstElementChild.dataset.product);
      pins=new Set([target.id]);
      data.activity={limit:100,events:[]};
      const events=data.activity.events;
      const push=(id,kind='restock')=>{
        events.unshift({id,kind,ts:data.snapshot_at,product:target.id});
        events.length=Math.min(events.length,100);
        Object.assign(target,{status:kind==='restock'?'in':'out',stock_verified:true,
          stock_checked_at:data.snapshot_at,stock_expires_at:data.snapshot_at+3600});
      };
      const expectSignal=(expected,cached=false)=>{
        data.snapshot_at++;
        applyDashboard(data,cached);
        const badge=document.querySelector('#rows .stock-cell .badge');
        const actual=badge.classList.contains('restock')?'restock':
                     badge.classList.contains('soldout')?'soldout':'';
        if(actual!==expected)throw Error('Expected '+expected+', got '+actual+' at '+events[0]?.id);
        if(expected&&getComputedStyle(badge).animationName!=='inventory-signal')
          throw Error('Missing stock animation');
      };
      signals.reset();
      push(1,'soldout');
      expectSignal('');
      for(let i=0;i<10;i++)expectSignal('');
      if($('tab-activity').hasAttribute('data-unread'))throw Error('Replay notification');
      push(2);
      expectSignal('restock');
      expectSignal('');
      if($('tab-activity').dataset.unread!=='restock')throw Error('Missing unread mark');
      switchTab('activity');
      if($('tab-activity').hasAttribute('data-unread'))throw Error('Unread mark not cleared');
      switchTab('products');
      push(3,'soldout');
      expectSignal('soldout');
      push(4);push(5,'soldout');
      expectSignal('soldout');
      push(6);
      target.stock_expires_at=1;
      expectSignal('');
      expectSignal('',true);
      push(7);
      expectSignal('');
      for(let i=8;i<110;i++)push(i);
      expectSignal('');
      if($('tab-activity').dataset.unread!=='updated')throw Error('Ambiguous event window');
      switchTab('activity');
      const row=$('activity-list').children[12];
      row.scrollIntoView({block:'start'});
      const top=row.getBoundingClientRect().top,id=row.dataset.event;
      push(110);applyDashboard(data);
      const after=document.querySelector('[data-event="'+id+'"]').getBoundingClientRect().top;
      if(Math.abs(top-after)>1||$('activity-jump').hidden)throw Error('Activity reading position');
      switchTab('products');
      scrollTo(0,0);
      stockMode('in');stockMode('out');clearFilters();
      if(!$('quick-all').querySelector('.selection'))throw Error('Stale stock selector');
    }""")
    page.emulate_media(reduced_motion='reduce')
    assert page.evaluate("""() => {
      switchTab('merchants');switchTab('products');
      const d=lastCompleteDashboard;
      d.activity.events.unshift({...d.activity.events[0],id:111});
      applyDashboard(d);
      return !$('rows').querySelector('.restock,.soldout')&&
        $('tab-activity').dataset.unread==='restock'&&!document.getAnimations().length;
    }"""),'reduced motion should retain a static update indicator'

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
     context=browser.new_context(viewport={'width':width,'height':height},timezone_id='America/Los_Angeles');page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
     page.goto(a.url,wait_until='domcontentloaded',timeout=15000);expect(page.locator('#total')).not_to_have_text('—',timeout=15000);expect(page.locator('#app-version')).to_have_text('v'+app.VERSION)
     assert page.locator('#rows tr').count()>0,'no product rows'
     # Force a different viewer time zone and wall clock without changing
     # server time. Absolute time and stock expiry use RadarTime only.
     assert page.evaluate("RadarTime.absolute(1704067200)")== '2024-01-01 08:00:00'
     assert page.evaluate("""()=>{const start=serverEstimate(),original=Date.now;
       try{Date.now=()=>original()+86400000*7;const end=serverEstimate();
       return start!==null&&Math.abs(end-start)<2&&RadarTime.absolute(1704067200)==='2024-01-01 08:00:00'}
       finally{Date.now=original}}"""),'browser clock affected inventory time'
     assert page.evaluate("lastCompleteDashboard.time_contract.timezone==='Asia/Shanghai'")
     assert page.evaluate("lastCompleteDashboard.snapshot_at===lastCompleteDashboard.health.as_of")
     rows=page.evaluate("all")
     for rule in ({'merchant':['dmit'],'keyword_all':['malibu']},{'region':['jp','hk']},
                  {'region':['la'],'route':['cn2gia']},{'route':['as9929','CMIN2']},
                  {'keyword':['lift','malibu'],'min_ram':1024},
                  {'currency':'USD','cycle':'year','max_price':50}):
      expected=sorted(p['id'] for p in rows if app.features.match(rule,p))
      actual=page.evaluate("(rule)=>all.filter(p=>RadarQuery.matches(rule,p)).map(p=>p.id).sort()",rule)
      assert expected==actual,('query mismatch',rule,expected,actual)
     assert page.evaluate("JSON.stringify(RadarContract.stock_labels)===JSON.stringify({in:'有货',out:'缺货'})")


     assert page.evaluate("all.every(p=>['in','out'].includes(p.status)) && countStats(all).total===countStats(all).in+countStats(all).out")
     assert page.locator('#stock option').evaluate_all("els=>els.map(x=>x.value)")==['','in','out']
     mobile=width<=950
     def open_filters():
      if mobile and not page.locator('#filter-drawer').evaluate('(el)=>el.open'):
       page.locator('#filters-toggle').click()
     def close_filters():
      if mobile and page.locator('#filter-drawer').evaluate('(el)=>el.open'):
       page.locator('#close-filters').click()
     def clear_filters():
      open_filters();page.locator('#reset-filters').click();close_filters()
     def open_facet(name):
      open_filters()
      group=page.locator(f'.facet-group[data-facet="{name}"]')
      if not group.evaluate('(el)=>el.open'):group.locator('summary').click()
      return group
     merchants=open_facet('merchant')
     expect(page.locator('#merchant-strip .provider-mark').first).to_be_visible()
     assert page.locator('#merchant-strip button').count()>=len(app.registry.REGISTRY)
     assert page.locator('#merchant-strip').evaluate('(el)=>el.scrollHeight>el.clientHeight && el.scrollWidth<=el.clientWidth')
     merchants.get_by_role('searchbox').fill('DMIT')
     expect(page.locator('#merchant-strip button:visible')).to_have_count(1)
     page.locator('#merchant-strip button[data-value="dmit"]').press('Space')
     expect(page.locator('#merchant-strip button[data-value="dmit"]')).to_be_focused()
     expect(page.locator('#merchant-strip button[data-value="dmit"]')).to_have_attribute('aria-pressed','true')
     expect(merchants.locator('.facet-count')).to_have_text('已选 1')
     clear_filters()
     expect(page.locator('#catalog-view')).to_have_attribute('data-view','cards' if width<=760 else 'table');expect(page.locator('#rows .spec-grid:visible').first).to_be_visible();assert 1<=page.locator('#rows .spec-grid:visible').first.locator('.spec-metric').count()<=5
     page.locator('#view-cards').click();expect(page.locator('#catalog-view')).to_have_attribute('data-view','cards');page.locator('#view-table').click();expect(page.locator('#catalog-view')).to_have_attribute('data-view','table')
     region=open_facet('region');page.locator('#region-presets button[data-value="HK"]').click();expect(page.locator('#region')).to_have_value('HK');page.locator('#region-presets button[data-value="JP"]').click();expect(page.locator('#region')).to_have_value('HK|JP');expect(page.locator('#region-presets button[data-value="HK"]')).to_have_attribute('aria-pressed','true');expect(page.locator('#region-presets button[data-value="JP"]')).to_have_attribute('aria-pressed','true');assert page.evaluate("[...document.querySelectorAll('#rows tr[data-product]')].every(tr=>{let p=all.find(x=>x.id===tr.dataset.product);return ['HK','JP'].includes(p.display.country)})");clear_filters();open_facet('route');page.locator('#route-presets button[data-value="三网优化"]').click();expect(page.locator('#route')).to_have_value('三网优化');expect(page.locator('#rows')).to_contain_text('PPFlight');clear_filters();open_facet('route');page.locator('#route-presets button[data-value="9929"]').click();expect(page.locator('#route')).to_have_value('9929');page.locator('#route-presets button[data-value="CMIN2"]').click();expect(page.locator('#route')).to_have_value('9929|CMIN2');assert page.evaluate("[...document.querySelectorAll('#rows tr[data-product]')].every(tr=>{let p=all.find(x=>x.id===tr.dataset.product);return p.display.route_keys.includes('9929')||p.display.route_keys.includes('cmin2')})");clear_filters()
     city=open_facet('city');city.get_by_role('searchbox').fill('US-LAX')
     expect(city.locator('.facet-option:visible')).to_have_count(1)
     city.locator('.facet-option:visible').click()
     expect(page.locator('#region')).to_have_value('US-LAX')
     expect(city.locator('.facet-count')).to_have_text('已选 1')
     region.locator('button[data-value="JP"]').click()
     expect(page.locator('#region')).to_have_value('US-LAX|JP')
     if a.screenshots:
      a.screenshots.mkdir(parents=True,exist_ok=True)
      if mobile:
       page.keyboard.press('Escape')
       expect(page.locator('#filters-toggle')).to_be_focused()
       open_filters()
       page.locator('#filter-drawer').evaluate('(d)=>Promise.all(d.getAnimations().map(a=>a.finished))')
      page.screenshot(path=str(a.screenshots/f'{width}-filters.png'))
     city.get_by_role('button',name='清除已选机房').click()
     expect(page.locator('#region')).to_have_value('JP')
     clear_filters()
     page.locator('#quick-in').click();expect(page.locator('#quick-in')).to_have_attribute('aria-pressed','true');page.locator('#quick-out').click();expect(page.locator('#stock')).to_have_value('out');assert page.evaluate("[...document.querySelectorAll('#rows tr[data-product]')].every(tr=>tr.dataset.stock==='out')");assert page.locator('.stock-tabs button[aria-pressed=true]').count()==1;page.locator('#quick-all').click();assert page.locator('.stock-tabs button[aria-pressed=true]').count()==1;page.locator('#tab-activity').click();expect(page.locator('#activity-panel')).to_be_visible();expect(page.locator('#unavailable-count')).not_to_have_text('—');page.locator('#events-all').click();page.locator('#tab-products').click();page.locator('#theme-toggle').click();page.locator('#theme-toggle').click();expect(page.locator('html')).to_have_attribute('data-theme','dark');page.locator('#theme-toggle').click()
     page.locator('#query').fill('LIFT S2|S3')
     expect(page.locator('#search-explanation')).to_contain_text('必须包含 lift')
     assert page.evaluate('RadarQuery.keywords("LIFT S2|S3")')=={'keyword_all':['lift'],'keyword':['s2','s3']}
     assert page.evaluate('RadarQuery.keywords("New York | Tokyo")')=={'keyword':['new york','tokyo']}
     assert page.evaluate("RadarQuery.state({status:'in',stock_verified:false,reference_stock:{recent:false}})")== 'out'
     page.locator('#query').fill('DMIT MALIBU');expect(page.locator('#rows')).to_contain_text('MALIBU');assert page.locator('#quick-out-count').inner_text()==page.evaluate("String(all.filter(p=>visibleCatalog(p)&&p.status==='out'&&RadarQuery.matches({keyword_all:['dmit','malibu']},p)).length)");expect(page.locator('#rows .spec-grid').first).to_contain_text('1');expect(page.locator('#rows .provider-mark').first).to_be_visible()
     page.locator('#quick-out').click()
     expect(page.locator('#query')).to_have_value('DMIT MALIBU')
     page.locator('#quick-all').click()
     page.locator('#rows .product-title').first.click()
     expect(page.locator('#history-dialog')).to_be_visible()
     page.evaluate('draw(true)')  # The original trigger is replaced during polling.
     page.keyboard.press('Escape')
     expect(page.locator('#history-dialog')).to_be_hidden()
     expect(page.locator('#rows .product-title').first).to_be_focused()
     page.locator('#rows button').filter(has_text='详情').first.click();expect(page.locator('#history-dialog')).to_be_visible();expect(page.locator('#history-info')).not_to_contain_text('正在');expect(page.locator('#history-specs .spec-grid')).to_be_visible();expect(page.locator('#history-actions')).to_contain_text('订阅补货提醒');expect(page.locator('#history-price')).to_be_visible();expect(page.locator('#history-title')).to_contain_text('MALIBU');assert not page.locator('#history-info').inner_text().startswith('dmit:');page.locator('.detail-raw summary').click();expect(page.locator('#history-raw')).to_contain_text('MALIBU')
     page.locator('#history-close').click();page.locator('#rows tr').filter(has_text='MALIBU').first.locator('.pin').click();page.locator('#quick-pinned').click();expect(page.locator('#rows')).to_contain_text('MALIBU');page.locator('#quick-out').click();expect(page.locator('#stock')).to_have_value('out');page.locator('#quick-special').click();expect(page.locator('#kind')).to_have_value('special');expect(page.locator('#quick-pinned')).to_have_attribute('aria-pressed','true');expect(page.locator('#quick-out')).to_have_attribute('aria-pressed','true');expect(page.locator('#quick-special')).to_have_attribute('aria-pressed','true');assert page.evaluate("lastFiltered.length===1&&lastFiltered[0].kind==='special'&&lastFiltered[0].status==='out'&&pins.has(lastFiltered[0].id)");assert page.evaluate("Number(document.querySelector('#total').textContent.replaceAll(',',''))===all.length");page.locator('#quick-all').click();expect(page.locator('#stock')).to_have_value('');expect(page.locator('#quick-special')).to_have_attribute('aria-pressed','true');expect(page.locator('#quick-pinned')).to_have_attribute('aria-pressed','true');clear_filters();page.locator('#quick-in').click();expect(page.locator('#stock')).to_have_value('in');clear_filters();assert page.locator('#query').input_value()=='' and page.locator('#stock').input_value()=='';page.locator('#quick-special').click();assert page.locator('#quick-special').get_attribute('aria-pressed')=='true';clear_filters();page.locator('#sort-order').select_option('price');assert '币种与账期' in page.locator('#count').inner_text();clear_filters();
     if width<650:expect(page.locator('.catalog-main table')).to_have_css('display','block')
     page.locator('#tab-merchants').click();expect(page.locator('#coverage')).to_be_visible()
     expect(page.locator('#query')).to_be_hidden()
     expect(page.locator('#coverage-query')).to_be_visible()
     assert page.locator('#coverage-rows tr').count()>=len(app.registry.REGISTRY),'merchant coverage missing'
     assert page.evaluate("merchantRows.every(r=>r.products===r.in_stock+r.out_of_stock&&r.fresh<=r.products)")
     assert page.locator('#coverage-rows').get_by_text('历史停售',exact=False).count()==0
     assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1"), 'merchant page horizontal overflow'
     if a.screenshots:page.screenshot(path=str(a.screenshots/f'{width}-merchants.png'),full_page=True)
     page.locator('#coverage-rows button').first.click();expect(page.locator('#merchant-dialog')).to_be_visible();page.locator('#merchant-close').click();page.locator('#tab-products').click();expect(page.locator('#products-panel')).to_be_visible();page.locator('#tab-health').click();expect(page.locator('#diagnostics-download')).to_be_visible();page.locator('#tab-products').click();
     open_filters()
     if not page.locator('#advanced').evaluate('(el)=>el.open'):page.locator('#advanced summary').click()
     expect(page.locator('#source-filter')).to_be_visible();expect(page.locator('#monitor-filter')).to_be_visible();page.locator('#monitor-filter').select_option('archive_only');assert page.evaluate("lastFiltered.length>0&&lastFiltered.every(p=>RadarQuery.observationClass(p)==='archive_only')");page.locator('#monitor-filter').select_option('verified');assert page.evaluate("lastFiltered.every(p=>p.stock_verified)");page.locator('#monitor-filter').select_option('');page.locator('#min-ram').select_option('2048');expect(page.locator('#active-filters')).to_contain_text('2 GB');page.locator('#min-ram').select_option('');page.locator('#budget-presets button').filter(has_text='$50 / 年').click();expect(page.locator('#max-price')).to_have_value('50');expect(page.locator('#currency')).to_have_value('USD');expect(page.locator('#cycle')).to_have_value('year');page.locator('#reset-filters').click();page.locator('#advanced summary').click()
     close_filters()
     page.locator('#query').fill('no-matching-vps-radar-product');page.locator('.empty-reset').click();expect(page.locator('#query')).to_have_value('');expect(page.locator('#query')).to_be_focused()
     cdp=context.new_cdp_session(page)
     def evaluate(expression):return cdp.send('Runtime.evaluate',{'expression':expression,'returnByValue':True})['result'].get('value')
     assert evaluate('document.documentElement.scrollWidth <= innerWidth+1'),'page horizontal overflow'
     if a.screenshots:
      if mobile:page.locator('#view-cards').click()
      page.locator('#query').blur()
      a.screenshots.mkdir(parents=True,exist_ok=True);page.screenshot(path=str(a.screenshots/f'{width}.png'),full_page=True)
     page.locator(".sync-info summary").click();expect(page.locator("#available")).to_be_visible()
     page.route('**/api/dashboard?view=compact',lambda route:route.abort());evaluate('refresh()');expect(page.locator('#status')).to_contain_text('自动重试中',timeout=20000)
     assert page.locator('#available').inner_text()=='0','unverified stock cannot appear available'
     assert evaluate("all.every(r=>r.status==='out'&&!r.stock_verified)"), 'unverified stock promoted'
     assert evaluate("countStats(all).total===countStats(all).in+countStats(all).out"), 'two-state partition broken'
     page.unroute('**/api/dashboard?view=compact');expect(page.locator('#status')).to_have_attribute('data-state','connected',timeout=15000)
     assert page.locator('#available').inner_text()=='0','automatic recovery failed'
     assert not page.locator('#rows').get_by_text('仅档案',exact=True).count()
     check_motion(page)
     assert not errors,errors
     context.close();print(f'PASS: browser {width}x{height}, filters, history, coverage, offline stale-state handling',flush=True)
    browser.close()
  finally:
   if server:server.shutdown();server.server_close()
if __name__=='__main__':main()
