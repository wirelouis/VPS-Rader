#!/usr/bin/env python3
"""One read-only browser observation of the public VMRack product page.
No login, checkout, challenge solving, or alternate egress.
"""
import json,pathlib,re,sys,urllib.parse
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from inventory import VMRack
from playwright.sync_api import sync_playwright
from discovery import CHALLENGE

URL='https://www.vmrack.net/zh-CN/vps'
def allow(url):
    u=urllib.parse.urlsplit(url)
    host=u.hostname or ''
    return u.scheme=='https' and (host=='vmrack.net' or host.endswith('.vmrack.net')) and not u.username and not u.password and u.port in (None,443)

def main():
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        try:
            ctx=browser.new_context(service_workers='block')
            ctx.route('**/*',lambda route:route.continue_() if allow(route.request.url) and route.request.method in ('GET','HEAD') else route.abort())
            page=ctx.new_page();response=page.goto(URL,wait_until='domcontentloaded',timeout=20000)
            if not response or response.status!=200 or not allow(page.url):raise ValueError('public product page unavailable')
            if CHALLENGE.search(page.locator('body').inner_text()[:6000]):raise ValueError('challenge: browser probe stopped')
            page.wait_for_function("document.body.innerText.includes('L3.VPS.')",timeout=12000)
            # Preserve HTML shape, remove nodes hidden by current CSS, do not
            # inspect cookies, private API calls, or account data.
            html=page.evaluate("""() => {
              const copy=document.documentElement.cloneNode(true);
              const orig=[document.documentElement,...document.documentElement.querySelectorAll('*')];
              const nodes=[copy,...copy.querySelectorAll('*')];
              for(let i=nodes.length-1;i>0;i--){
                const s=getComputedStyle(orig[i]);
                if(['SCRIPT','STYLE','NOSCRIPT','TEMPLATE'].includes(orig[i].tagName)||s.display==='none'||s.visibility==='hidden')nodes[i].remove();
              }
              return copy.outerHTML;
            }""")
            worker=VMRack.__new__(VMRack);rows=worker.parse(html)
            result={'merchant':'vmrack','catalogue_rows':len(rows),'verified_stock':sum(st in ('in','out') for _,_,st in rows),'in':sum(st=='in' for _,_,st in rows),'out':sum(st=='out' for _,_,st in rows)}
            print(json.dumps(result),flush=True);return 0 if result['verified_stock'] else 1
        finally:browser.close()
if __name__=='__main__':sys.exit(main())
