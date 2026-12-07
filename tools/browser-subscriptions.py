#!/usr/bin/env python3
"""Browser test of real HTTP sessions/rule CRUD, with only Telegram transport mocked."""
import argparse,pathlib,sys,tempfile,threading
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
                    page.goto(base+'/subscriptions?product=dmit%3A186');page.locator('#legacy-pair').evaluate('(e)=>e.open=true');expect(page.locator('#pair-code')).to_be_enabled();page.locator('#pair-code').fill(code);page.locator('#pair-form button').click();expect(page.locator('#manage')).to_be_visible()
                    page.locator('#pick-merchant').select_option('dmit');expect(page.locator('#chosen-merchant')).to_contain_text('DMIT');page.locator('[data-field="keyword"]').fill('MALIBU | CORONA');page.locator('#preview').click();expect(page.locator('#preview-result')).to_be_visible();expect(page.locator('#preview-result')).to_contain_text('MALIBU')
                    page.locator('#save-rule').click();expect(page.locator('#rule-list')).to_contain_text('已启用');page.get_by_role('button',name='编辑',exact=True).click();page.locator('[data-field="keyword"]').fill('MALIBU');page.locator('#save-rule').click();expect(page.locator('#rule-list')).not_to_contain_text('CORONA');page.get_by_role('button',name='暂停',exact=True).click();expect(page.locator('#rule-list')).to_contain_text('已暂停');page.get_by_role('button',name='启用',exact=True).click();expect(page.locator('#rule-list')).to_contain_text('已启用')
                    page.locator('#follow').click();expect(page.locator('#item-list')).to_contain_text('MALIBU');page.locator('#test-notification').click();expect(page.locator('#notice')).to_contain_text('测试通知已发送');assert transport.call_args.args[1]['chat_id']==width
                    cdp=context.new_cdp_session(page)
                    assert cdp.send('Runtime.evaluate',{'expression':'document.documentElement.scrollWidth <= innerWidth+1','returnByValue':True})['result']['value'],'subscription page overflow'
                    if a.screenshots:a.screenshots.mkdir(parents=True,exist_ok=True);page.screenshot(path=str(a.screenshots/f'subscriptions-{width}.png'),full_page=True)
                    page.on('dialog',lambda dialog:dialog.accept());page.get_by_role('button',name='删除',exact=True).click();expect(page.locator('#rule-list')).to_contain_text('还没有条件订阅');page.get_by_role('button',name='取消关注',exact=True).click();expect(page.locator('#item-list')).to_contain_text('还没有关注单品');page.locator('#logout').click();expect(page.locator('#pair')).to_be_visible();assert not errors,errors
                    context.close();print(f'PASS: subscription browser {width}x{height}, session, rule CRUD, follow, simulated Telegram transport',flush=True)
                assert transport.call_count==2;browser.close()
        finally:server.shutdown();server.server_close()
if __name__=='__main__':main()
