#!/usr/bin/env python3
"""Browser test of real HTTP sessions/rule CRUD, with only Telegram transport mocked."""
import argparse,pathlib,sys,tempfile,threading,urllib.parse
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app,subscriptions
from playwright.sync_api import sync_playwright,expect

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--screenshots',type=pathlib.Path);a=parser.parse_args()
    with tempfile.TemporaryDirectory() as d:
        app.DB=d+'/test.db';app.TOKEN='test-only';app.init()
        server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
        base='http://127.0.0.1:'+str(server.server_port)
        try:
            with patch.object(app,'http_json',side_effect=lambda url,params,**kw:{'ok':True,'result':{'message_id':123,'chat':{'id':params['chat_id']}}}) as transport, sync_playwright() as pw:
                browser=pw.chromium.launch(headless=True)
                for width,height in [(1440,900),(390,844)]:
                    with app.db() as c:code=subscriptions.create_pair(c,width)
                    context=browser.new_context(viewport={'width':width,'height':height});page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                    page.goto(base+'/subscriptions?product=dmit%3A186');expect(page.locator('#pair')).to_be_visible();expect(page.locator('#legacy-pair')).to_be_hidden();page.locator('#method-code').click();expect(page.locator('#legacy-pair')).to_be_visible();expect(page.locator('#pair-form button')).to_be_enabled();page.locator('#pair-code').fill(code);page.locator('#pair-form button').click();expect(page.locator('#manage')).to_be_visible()
                    page.locator('#pick-merchant').select_option('dmit');expect(page.locator('#chosen-merchant')).to_contain_text('DMIT');page.locator('[data-field="keyword"]').fill('MALIBU | CORONA');page.locator('#preview').click();expect(page.locator('#preview-result')).to_be_visible();expect(page.locator('#preview-result')).to_contain_text('MALIBU')
                    page.locator('#pick-kind').select_option('special')
                    expect(page.locator('#preview-result')).to_be_hidden()
                    expect(page.locator('#chosen-kind')).to_contain_text('特价')
                    page.locator('#chosen-kind button').click()
                    expect(page.locator('[data-field="kind"]')).to_have_value('')
                    page.locator('#save-rule').click();expect(page.locator('#rule-list')).to_contain_text('已启用');page.get_by_role('button',name='编辑',exact=True).click();page.locator('[data-field="keyword"]').fill('MALIBU');page.locator('#save-rule').click();expect(page.locator('#rule-list')).not_to_contain_text('CORONA');page.get_by_role('button',name='暂停',exact=True).click();expect(page.locator('#rule-list')).to_contain_text('已暂停');page.get_by_role('button',name='启用',exact=True).click();expect(page.locator('#rule-list')).to_contain_text('已启用')
                    expect(page.locator('#rule-count')).to_have_text('1');expect(page.locator('#enabled-count')).to_have_text('1')
                    page.get_by_role('button',name='编辑',exact=True).click()
                    page.locator('#new-rule').click()
                    expect(page.locator('#editor-title')).to_have_text('新建订阅')
                    expect(page.locator('#editor-title')).to_be_focused()
                    expect(page.locator('[data-field="keyword"]')).to_have_value('')
                    expect(page.locator('#rule-count')).to_have_text('1')
                    page.locator('#follow').click();expect(page.locator('#item-list')).to_contain_text('MALIBU');expect(page.locator('#item-count')).to_have_text('1');page.locator('#test-notification').click();expect(page.locator('#notice')).to_contain_text('测试通知已发送');assert transport.call_args.args[1]['chat_id']==width
                    cdp=context.new_cdp_session(page)
                    assert cdp.send('Runtime.evaluate',{'expression':'document.documentElement.scrollWidth <= innerWidth+1','returnByValue':True})['result']['value'],'subscription page overflow'
                    if a.screenshots:a.screenshots.mkdir(parents=True,exist_ok=True);page.screenshot(path=str(a.screenshots/f'subscriptions-{width}.png'),full_page=True)
                    page.on('dialog',lambda dialog:dialog.accept());page.get_by_role('button',name='删除',exact=True).click();expect(page.locator('#rule-list')).to_contain_text('还没有条件订阅');page.get_by_role('button',name='取消关注',exact=True).click();expect(page.locator('#item-list')).to_contain_text('还没有关注单品');page.locator('#logout').click();expect(page.locator('#pair')).to_be_visible();assert not errors,errors
                    context.close();print(f'PASS: subscription browser {width}x{height}, session, rule CRUD, follow, simulated Telegram transport',flush=True)
                assert transport.call_count==2
                # Public linking through the real browser API, simulated Telegram update only.
                app.BOT='RadarTestBot'
                for width,height in [(1440,900),(390,844)]:
                    context=browser.new_context(viewport={'width':width,'height':height});page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                    page.goto(base+'/subscriptions?product=dmit%3A186&min_cpu=2&merchant=dmit');expect(page.locator('#connect-start')).to_be_enabled()
                    expect(page.locator('#legacy-pair')).to_be_hidden();expect(page.locator('#telegram-waiting')).to_be_hidden()
                    page.locator('#connect-start').click();expect(page.locator('#connect-qr')).to_be_visible()
                    cancelled_key=urllib.parse.parse_qs(urllib.parse.urlsplit(page.locator('#open-bot').get_attribute('href')).query)['start'][0][5:]
                    page.locator('#method-code').click();expect(page.locator('#legacy-pair')).to_be_visible();expect(page.locator('#telegram-waiting')).to_be_hidden()
                    with app.db() as c:assert not c.execute('SELECT 1 FROM bot_links WHERE hash=?',(subscriptions.digest(cancelled_key),)).fetchone()
                    page.locator('#method-telegram').click();expect(page.locator('#connect-start')).to_be_enabled()
                    page.locator('#remember-device').uncheck();expect(page.locator('#remember-hint')).to_contain_text('24 小时');page.locator('#remember-device').check()
                    page.locator('#connect-start').click();expect(page.locator('#connect-code')).to_be_visible();expect(page.locator('#connect-qr')).to_be_visible()
                    expect(page.locator('#remember-device')).to_be_disabled()
                    key=urllib.parse.parse_qs(urllib.parse.urlsplit(page.locator('#open-bot').get_attribute('href')).query)['start'][0][5:]
                    href=page.locator('#open-bot').get_attribute('href');page.reload();expect(page.locator('#connect-qr')).to_be_visible();expect(page.locator('#open-bot')).to_have_attribute('href',href)
                    with patch.object(app,'send'),patch.object(app,'tg'):
                        app.handle({'callback_query':{'id':'test','from':{'id':width+10000},'message':{'chat':{'id':width+10000,'type':'private'}},'data':'link:'+key}})
                    expect(page.locator('#manage')).to_be_visible(timeout=12000);expect(page.locator('#chosen-merchant')).to_contain_text('DMIT');expect(page.locator('[data-field="min_cpu"]')).to_have_value('2')
                    page.locator('#follow').click();expect(page.locator('#item-list')).to_contain_text('MALIBU');page.reload();expect(page.locator('#item-list')).to_contain_text('MALIBU')
                    page.locator('#show-devices').click();expect(page.locator('#device-list')).to_contain_text('当前设备');page.locator('#hide-devices').click()
                    cookies=context.storage_state();assert any(c['name']=='radar_session' and c['httpOnly'] and c['expires']>0 for c in cookies['cookies'])
                    fresh=browser.new_context(storage_state=cookies,viewport={'width':width,'height':height});tab=fresh.new_page();tab.goto(base+'/subscriptions');expect(tab.locator('#item-list')).to_contain_text('MALIBU');fresh.close()
                    # Follow/unfollow on the inventory page without a navigation or confirmation.
                    page.goto(base+'/');page.locator('#query').fill('MALIBU')
                    watch=page.locator('#rows [data-watch-product="dmit:186"]')
                    expect(watch).to_have_attribute('aria-pressed','true',timeout=15000)
                    watch.click();expect(watch).to_have_attribute('aria-pressed','false')
                    assert page.url==base+'/'
                    watch.click();expect(watch).to_have_attribute('aria-pressed','true')
                    assert page.url==base+'/'
                    # IndexedDB restores the last inventory even if the API is unreachable.
                    page.wait_for_function("loadSnapshot().then(x=>Boolean(x?.data?.products?.length))")
                    page.route('**/api/dashboard?view=compact',lambda route:route.abort())
                    page.reload()
                    expect(page.locator('#status')).to_contain_text('上次库存快照',timeout=15000)
                    assert page.evaluate("all.length>0 && cachedView")
                    page.unroute('**/api/dashboard?view=compact')
                    page.goto(base+'/subscriptions');expect(page.locator('#item-list')).to_contain_text('MALIBU')
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1');assert not errors,errors
                    if a.screenshots:page.screenshot(path=str(a.screenshots/f'public-subscriptions-{width}.png'),full_page=True)
                    # The browser installation identifier survives cookie-only loss.
                    # Telegram authorization remains mandatory; the exact old device
                    # must be reused and its old session revoked.
                    old_device=page.evaluate('RadarAuth.state.device')
                    old_token=next(c['value'] for c in context.cookies() if c['name']=='radar_session')
                    installation=page.evaluate("localStorage.getItem('radar.browser.v1')")
                    assert old_device and len(installation)==64
                    context.clear_cookies();page.reload()
                    expect(page.locator('#pair')).to_be_visible(timeout=15000)
                    assert page.evaluate("localStorage.getItem('radar.browser.v1')")==installation
                    with app.db(write=True) as c:code=subscriptions.create_pair(c,width+10000)
                    page.locator('#method-code').click();expect(page.locator('#pair-form button')).to_be_enabled()
                    page.locator('#pair-code').fill(code);page.locator('#pair-form button').click()
                    expect(page.locator('#item-list')).to_contain_text('MALIBU',timeout=15000)
                    assert page.evaluate('RadarAuth.state.device')==old_device
                    with app.db() as c:
                        assert len(subscriptions.devices(c,width+10000))==1
                        assert subscriptions.session_info(c,old_token) is None
                    tab=context.new_page();tab.goto(base+'/subscriptions')
                    expect(tab.locator('#manage')).to_be_visible()
                    assert tab.evaluate('RadarAuth.state.device')==old_device
                    # Account state is synchronized across two live tabs.
                    page.bring_to_front()
                    page.locator('#switch-account').click();expect(page.locator('#pair-title')).to_have_text('切换 Telegram 账号')
                    expect(page.locator('#login-intro')).to_contain_text('才会退出')
                    page.locator('#switch-cancel').click();expect(page.locator('#manage')).to_be_visible()
                    assert page.evaluate('RadarAuth.state.device')==old_device
                    page.locator('#logout').click()
                    expect(page.locator('#pair')).to_be_visible()
                    expect(tab.locator('#pair')).to_be_visible(timeout=15000)
                    context.close();print(f'PASS: public linking browser {width}x{height}, reload, cookie, exact browser reuse and cross-tab logout',flush=True)
                browser.close()
        finally:server.shutdown();server.server_close()
if __name__=='__main__':main()
