"""Read the normal public VMRack pricing page, not the authenticated order API.

One isolated browser per bounded sweep. Never sign in, solve challenges,
submit an order or use an alternate egress. Only the observed read-only
price calculation POST may run; all other non-read requests are blocked.
"""
import os
import re
import shutil
import time
from urllib.parse import urlsplit

URL='https://www.vmrack.net/zh-CN/pricing'
HOSTS={'vmrack.net','www.vmrack.net','api.vmrack.net'}
MODES=('流量计费','固定带宽','无限流量')
DATACENTERS=('LAX-DC2','LAX-DC1')
ROUTES=(('三网精品','3'),('三网优化','2'),('美国原生','1'))
MODEL=re.compile(r'\bL[123]\.B?VPS\d*\.[A-Za-z0-9.]+\b',re.I)
EMPTY=re.compile(r'暂无内容|暫無內容|No content(?: yet)?|No data',re.I)
CHALLENGE=re.compile(r'just a moment|verify you are human|checking your browser|access denied|cloudflare ray id|captcha challenge',re.I)


def allowed_request(url,method):
    try:
        u=urlsplit(url)
        if u.scheme!='https' or u.hostname not in HOSTS or u.username or u.password or u.port not in (None,443):
            return False
        if re.search(r'/(?:checkout|purchase|order|login|register|cart)(?:/|$)',u.path,re.I):
            return False
        if method in ('GET','HEAD','OPTIONS'):
            return True
        return method=='POST' and u.hostname=='api.vmrack.net' and u.path=='/v1/product/price/instance'
    except ValueError:
        return False


def browser_path():
    return os.getenv('VMRACK_CHROMIUM') or shutil.which('chromium') or shutil.which('chromium-browser') or None


def render_catalog(stop=None,timeout=150):
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
    deadline=time.monotonic()+timeout
    groups=[];errors=[];denials=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=browser_path(),headless=True,
                                  args=['--disable-dev-shm-usage'],timeout=15000)
        try:
            ctx=browser.new_context(locale='zh-CN',viewport={'width':1440,'height':1000},service_workers='block',accept_downloads=False)
            def intercept(route):
                request=route.request
                if allowed_request(request.url,request.method):route.continue_()
                else:route.abort()
            ctx.route('**/*',intercept)
            page=ctx.new_page()
            def response(r):
                if r.status in (403,429) and urlsplit(r.url).hostname in HOSTS and r.request.resource_type in ('document','xhr','fetch'):
                    denials.append(r.status)
            page.on('response',response)
            response=page.goto(URL,wait_until='domcontentloaded',timeout=25000)
            if not response or response.status!=200 or not allowed_request(page.url,'GET'):
                raise ValueError('VMRack public page unavailable')
            # The default active section is not guaranteed to be the VPS tab.
            # Use only the explicitly named public navigation control.
            cloud=page.get_by_role('button',name='云服务器',exact=True)
            cloud.wait_for(state='visible',timeout=12000)
            cloud.click(timeout=5000)
            page.wait_for_timeout(500)
            table=page.locator('table:visible').filter(has_text=re.compile(r'vCPU|核心',re.I)).filter(has_text=re.compile(r'内存|RAM|memory',re.I)).filter(has_text=re.compile(r'存储|硬盘|SSD|storage',re.I)).first
            try:table.wait_for(state='visible',timeout=25000)
            except PWTimeout:
                tables=page.locator('table:visible');summaries=[tables.nth(i).inner_text(timeout=2000)[:200] for i in range(min(tables.count(),6))]
                raise ValueError('VMRack visible table not identified: '+repr(summaries))
            # Restrict all clicks to the VPS pricing section, never the order controls.
            if not table.evaluate("""table=>{let e=table;while(e&&e!==document.body){const t=e.innerText||'';if(t.includes('流量计费')&&t.includes('LAX-DC1')&&t.includes('三网精品')){e.setAttribute('data-radar-vps-scope','1');return true}e=e.parentElement}return false}"""):
                raise ValueError('VMRack pricing controls not identified')
            scope=page.locator('[data-radar-vps-scope="1"]')
            def check():
                if stop is not None and stop.is_set():raise ValueError('monitor stopping')
                if time.monotonic()>deadline:raise ValueError('VMRack browser sweep deadline')
                if denials:raise ValueError('VMRack public requests denied HTTP '+str(denials[0]))
                if CHALLENGE.search(page.locator('body').inner_text(timeout=3000)[:6000]):
                    raise ValueError('VMRack challenge; stopped')
            def choose(label):
                check()
                options=scope.get_by_text(label,exact=True)
                visible=[options.nth(i) for i in range(min(options.count(),12)) if options.nth(i).is_visible()]
                if len(visible)!=1:raise ValueError('VMRack filter not uniquely visible: '+label)
                option=visible[0]
                disabled=option.evaluate("""e=>!!e.closest('button:disabled,[aria-disabled="true"],[disabled]')||!!(e.closest('label')?.querySelector('input:disabled'))""")
                if disabled:return False
                option.click(timeout=3000)
                return True
            def read_table():
                check()
                try:page.wait_for_load_state('networkidle',timeout=2200)
                except PWTimeout:pass
                previous=None;stable=0
                for _ in range(16):
                    check()
                    text=table.inner_text(timeout=3000)
                    if text==previous:stable+=1
                    else:previous=text;stable=0
                    if stable>=3 and (MODEL.search(text) or EMPTY.search(text)):
                        return text,table.evaluate("""e=>{const copy=e.cloneNode(true);const a=[e,...e.querySelectorAll('*')],b=[copy,...copy.querySelectorAll('*')];for(let i=b.length-1;i>0;i--){const s=getComputedStyle(a[i]);if(['SCRIPT','STYLE','TEMPLATE','NOSCRIPT'].includes(a[i].tagName)||s.display==='none'||s.visibility==='hidden')b[i].remove()}return copy.outerHTML}""")
                    page.wait_for_timeout(250)
                raise ValueError('VMRack product table did not stabilize')
            for mode in MODES:
                check()
                if not choose(mode):
                    groups.append({'mode':mode,'state':'disabled','reason':'explicit disabled control'});continue
                for dc in DATACENTERS:
                    if not choose(dc):
                        groups.append({'mode':mode,'dc':dc,'state':'disabled','reason':'explicit disabled control'});continue
                    for route,tier in ROUTES:
                        try:
                            if not choose(route):
                                groups.append({'mode':mode,'dc':dc,'route':route,'state':'disabled','reason':'explicit disabled control'});continue
                            text,html=read_table()
                            models=MODEL.findall(text)
                            if any(not name.upper().startswith('L'+tier+'.') or ('DC1' in name.upper() and dc!='LAX-DC1') or ('DC2' in name.upper() and dc!='LAX-DC2') for name in models):
                                raise ValueError('VMRack rendered table does not match selected route/datacenter')
                            groups.append({'mode':mode,'dc':dc,'route':route,'state':'rows' if models else 'empty','observed':int(time.time()),'html':html})
                        except Exception as ex:
                            errors.append({'mode':mode,'dc':dc,'route':route,'error':str(ex)[:180]})
                            if denials or time.monotonic()>deadline or stop is not None and stop.is_set():raise
            return groups,errors
        finally:
            browser.close()
