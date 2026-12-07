"""CubeCloud's public embedded cc-deploy JSON. Parse data, never execute scripts."""
import json
import re
import time
from html.parser import HTMLParser
from discovery import direct_time, stock_value
from features import price_fields
from inventory import Adapter, env_int

URL = 'https://www.cubecloud.net/store/lax-lite?language=chinese'
HOSTS = {'www.cubecloud.net', 'cubecloud.net'}

class CatalogueScript(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.capture = False
        self.blocks = []
        self.matches = 0

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and dict(attrs).get('id') == 'cc-deploy':
            self.matches += 1
            self.capture = True

    def handle_endtag(self, tag):
        if tag == 'script':
            self.capture = False

    def handle_data(self, data):
        if self.capture:
            self.blocks.append(data)


def required_text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise ValueError('missing or invalid CubeCloud catalogue label')
    return ' '.join(value.split())


def quote(plan):
    rates = plan.get('prices')
    if not isinstance(rates, dict):
        return ''
    # The verified Chinese public page uses explicit RMB prices and units.
    # Prefer month, then annual; one source quote per product, never a converted price.
    for field, unit, cycle in (('monthly', '月', 'month'), ('annually', '年', 'year')):
        rate = rates.get(field)
        if not isinstance(rate, dict) or rate.get('unit') != unit:
            continue
        price = rate.get('price')
        if not isinstance(price, str):
            continue
        m = re.fullmatch(r'[￥¥]\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)', price.strip())
        if m:
            text = 'CNY ' + m.group(1).replace(',', '') + ' ' + cycle
            if price_fields(text):
                return text
    return ''


def parse_catalogue(html):
    if len(html) > 5_000_000:
        raise ValueError('CubeCloud page exceeds catalogue size limit')
    parser = CatalogueScript(); parser.feed(html); parser.close()
    if parser.matches != 1:
        raise ValueError('expected exactly one cc-deploy script')
    body = ''.join(parser.blocks)
    if len(body) > 1_000_000:
        raise ValueError('CubeCloud catalogue too large')
    raw = json.loads(body)
    regions = raw.get('regions') if isinstance(raw, dict) else None
    if not isinstance(regions, list) or not 1 <= len(regions) <= 100:
        raise ValueError('invalid CubeCloud regions')
    rows, seen = [], set()
    for region in regions:
        if not isinstance(region, dict):
            raise ValueError('invalid CubeCloud region')
        name = required_text(region.get('label'))
        tiers = region.get('tiers')
        if not isinstance(tiers, list) or not 1 <= len(tiers) <= 100:
            raise ValueError('invalid CubeCloud tiers')
        for tier in tiers:
            if not isinstance(tier, dict):
                raise ValueError('invalid CubeCloud tier')
            route = required_text(tier.get('label'))
            plans = tier.get('plans')
            if not isinstance(plans, list) or len(plans) > 1000:
                raise ValueError('invalid CubeCloud plans')
            for plan in plans:
                if not isinstance(plan, dict):
                    raise ValueError('invalid CubeCloud plan')
                pid = plan.get('pid')
                if type(pid) is not int or not 0 < pid <= 2**63-1 or pid in seen:
                    raise ValueError('invalid or duplicate CubeCloud PID')
                seen.add(pid)
                if len(seen) > 10000:
                    raise ValueError('too many CubeCloud products')
                title = required_text(plan.get('name'))
                stock = plan.get('stock')
                state = stock_value(stock) if isinstance(stock, str) else 'unknown'
                # This is the merchant's displayed plan identity; a configuration-page
                # URL is safer than manufacturing a checkout link from an unknown template.
                # Public cc-deploy publishes a labelled configuration array.
                from catalog_display import explicit_spec_fields
                pairs=plan.get('specs') or []
                typed=explicit_spec_fields(pairs)
                desc=' / '.join(str(x[0])+': '+str(x[1]) for x in pairs if isinstance(x,list) and len(x)==2 and all(isinstance(v,str) for v in x))[:1200]
                from catalog_display import clean_product_url
                product_url=clean_product_url(plan.get('url'),'cubecloud') or URL
                item = dict(id='cubecloud:'+str(pid), merchant='cubecloud', pid=str(pid),
                            name=title, region=name, route=route, specs=desc, traffic='', spec_structured=typed,
                            price=quote(plan), kind='unclassified', url=product_url, source=URL,
                            note='CubeCloud 官方定价配置页；独立 PID 库存，报价优先月付，其次年付。')
                rows.append((item, str(pid), state))
    if not rows:
        raise ValueError('empty CubeCloud catalogue')
    return rows


class CubeCloud(Adapter):
    def __init__(self, engine):
        super().__init__(engine, 'cubecloud', env_int('CUBECLOUD_INTERVAL', 180, 120))

    def snapshot(self):
        requested = int(time.time())
        code, headers, body, _ = self.e.merchant_get('cubecloud', URL,
                {'Accept': 'text/html', 'Cache-Control': 'no-cache'}, timeout=20, allowed_hosts=HOSTS)
        if code != 200 or (headers.get('Content-Type') and 'html' not in headers['Content-Type'].lower()):
            raise ValueError('unexpected CubeCloud HTTP response')
        rows = parse_catalogue(body.decode('utf-8', errors='strict'))
        now = int(time.time()); ttl = max(self.e.ttl, self.interval * 3)
        ts = direct_time(headers, now, ttl)
        if ts is None:
            raise ValueError('stale CubeCloud HTTP response')
        seen = set(); valid = 0
        with self.e.core.db(write=True) as c:
            for item, pid, state in rows:
                key = self.e.identity(c, self.name, item, pid); seen.add(key)
                if state == 'unknown' or not price_fields(item['price']):
                    c.execute('DELETE FROM quotes WHERE product=? AND source=? AND last_seen<=?', (key,self.name,ts))
                self.e.ingest(c,self.name,item,pid,state,ts,now,ttl=ttl,record_quote=state in ('in','out'))
                valid += int(state in ('in','out'))
            self.e.reconcile_snapshot(c,self.name,seen,requested)
        if not valid:
            raise ValueError('CubeCloud catalogue has no valid stock observations')
        return f'{valid}/{len(rows)} 个 CubeCloud 套餐有明确库存（官方配置页）'
