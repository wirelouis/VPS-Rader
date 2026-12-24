#!/usr/bin/env python3
"""Real Compose named-volume restart/recreate with a persistent browser.
Only a synthetic authorized session is seeded; no external Telegram traffic."""
import argparse
import json
import secrets
import subprocess
import time
from playwright.sync_api import sync_playwright, expect

def compose(*args,**kw):return subprocess.run(['docker','compose',*args],check=True,**kw)
def main():
    ap=argparse.ArgumentParser();ap.add_argument('--url',required=True);args=ap.parse_args()
    token=secrets.token_urlsafe(32)
    seed="""import sys,app,subscriptions as s
token=sys.stdin.read().strip()
with app.db(write=True) as c:
 r=s.issue_session(c,987654321,True,'CI browser',token=token)
 assert r['state']=='connected'
 c.execute('INSERT OR IGNORE INTO subs(chat,product) VALUES(?,?)',(987654321,'dmit:186'))
"""
    compose('exec','-T','radar','python','-c',seed,input=token,text=True,stdout=subprocess.DEVNULL)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        ctx=browser.new_context()
        ctx.add_cookies([{'name':'radar_session','value':token,'url':args.url,'httpOnly':True,'sameSite':'Lax','expires':int(time.time())+90*86400}])
        page=ctx.new_page();page.goto(args.url+'/subscriptions')
        expect(page.locator('#item-list')).to_contain_text('MALIBU',timeout=15000)
        first=page.evaluate('RadarAuth.state.device')
        assert first and page.evaluate("localStorage.getItem('radar.browser.v1').length===64")
        # Simulate an unavailable backend: keep cookie, show recovery, and
        # automatically reconnect on the same loaded page (no click/reload).
        # Settle any in-flight refresh from page load before mocking 503 so
        # the next refresh deterministically exercises the temporary outage path.
        page.evaluate('RadarAuth.refresh()')
        page.route('**/api/subscriptions',lambda route:route.fulfill(status=503,content_type='application/json',body='{"error":"temporary"}'))
        page.evaluate('RadarAuth.refresh()')
        expect(page.locator('#session-recovery')).to_be_visible()
        expect(page.locator('#pair')).to_be_hidden()
        page.unroute('**/api/subscriptions')
        expect(page.locator('#item-list')).to_contain_text('MALIBU',timeout=20000)
        expect(page.locator('#manage')).to_be_visible(timeout=20000)
        assert page.evaluate('RadarAuth.state.device')==first
        state=ctx.storage_state();ctx.close()
        for command in (('restart','radar'),('up','-d','--no-build','--force-recreate','--wait','--wait-timeout','90','radar')):
            compose(*command,stdout=subprocess.DEVNULL)
            # Wait for the actual process, not just container start.
            import urllib.request
            for i in range(30):
                try:
                    with urllib.request.urlopen(args.url+'/healthz',timeout=2) as r:
                        if r.status==200:break
                except Exception:time.sleep(1)
            else:raise AssertionError('Container health timeout')
            ctx=browser.new_context(storage_state=state);page=ctx.new_page()
            page.goto(args.url+'/subscriptions')
            expect(page.locator('#item-list')).to_contain_text('MALIBU',timeout=15000)
            expect(page.locator('#manage')).to_be_visible()
            assert page.evaluate('RadarAuth.state.device')==first
            page.locator('#show-devices').click()
            expect(page.locator('#device-list .entry')).to_have_count(1)
            state=ctx.storage_state();ctx.close()
        browser.close()
    print('PASS: same named volume, browser cookie and device survive restart and force-recreate; automatic temporary failure recovery',flush=True)
if __name__=='__main__':main()
