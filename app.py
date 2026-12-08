"""Small, self-hosted catalogue and Telegram notification application."""
import csv, io, json, os, re, sqlite3, threading, time, gzip, socket, urllib.request, urllib.parse, urllib.error, hashlib, pathlib, sys, logging
from inventory import Engine, Aggregate
import radar_time as rt
import radar_config as policy
import radar_contract as contract
import radar_db
from version import VERSION
import features
import catalog_display
import catalog_quality
import brand_assets
import web_assets
import subscriptions
import bot_link
from http.cookies import SimpleCookie, CookieError
import registry
from contextlib import contextmanager, nullcontext
from db_gate import WriteGate
from dashboard_cache import DashboardCache, DashboardSnapshot, Busy as DashboardBusy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
ROOT=pathlib.Path(__file__).resolve().parent
DB=os.getenv('DB_PATH',str(ROOT/'data'/'radar.db'))
API=policy.api_url('STOCKPING_API')
INTERVAL=policy.env_int('POLL_INTERVAL')
TTL=policy.observation_ttl()
TOKEN=os.getenv('TG_BOT_TOKEN','').strip(); BOT=os.getenv('TG_BOT_USERNAME','').lstrip('@')
PORT=int(os.getenv('PORT','8080'))
ENGINE=None
WRITE_GATE=WriteGate()
DASHBOARD_CACHE=DashboardCache()
DASHBOARD_SNAPSHOT=DashboardSnapshot()
ALIASES=registry.ALIASES

@contextmanager
def db(write=False,priority=False):
 with WRITE_GATE.enter(priority) if write else nullcontext():
  c=sqlite3.connect(DB,timeout=30);c.row_factory=sqlite3.Row
  try:
   with c:
    if write:c.execute('BEGIN IMMEDIATE')
    yield c
  except sqlite3.OperationalError as ex:
   if 'locked' in str(ex).lower() or 'busy' in str(ex).lower():WRITE_GATE.failed()
   raise
  finally:c.close()

def init():
 global ENGINE
 pathlib.Path(DB).parent.mkdir(parents=True,exist_ok=True)
 radar_db.prepare(DB)
 with db() as c:c.execute('PRAGMA journal_mode=WAL')
 engine=Engine(sys.modules[__name__])
 with db(write=True) as c:
  radar_db.statements(c,'''CREATE TABLE IF NOT EXISTS products(id TEXT PRIMARY KEY, payload TEXT NOT NULL, status TEXT DEFAULT 'unknown', observed INTEGER DEFAULT 0); CREATE TABLE IF NOT EXISTS subs(chat INTEGER, product TEXT, PRIMARY KEY(chat,product)); CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, product TEXT, kind TEXT, ts INTEGER); CREATE TABLE IF NOT EXISTS outbox(event INTEGER, chat INTEGER, message TEXT, url TEXT, sent INTEGER DEFAULT 0, PRIMARY KEY(event,chat)); CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);''')
  aliases={r[0] for r in c.execute('SELECT old_id FROM product_aliases')} if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='product_aliases'").fetchone() else set()
  for r in json.loads((ROOT/'data/seed.json').read_text())+json.loads((ROOT/'data/official-seed.json').read_text())+json.loads((ROOT/'data/archive-extra.json').read_text())+json.loads((ROOT/'data/promotion-catalog.json').read_text()):
   if r['id'] not in aliases:c.execute('INSERT OR IGNORE INTO products(id,payload) VALUES(?,?)',(r['id'],json.dumps(r,ensure_ascii=False)))
  engine.init(c);subscriptions.init(c);bot_link.init(c);radar_db.finish(c)
 ENGINE=engine

def http_json(url,data=None,timeout=15):
 headers={'Accept':'application/json','User-Agent':f'VPS-Radar/{VERSION} (self-hosted; public API)'}
 if data is not None: headers['Content-Type']='application/json';data=json.dumps(data).encode()
 with urllib.request.urlopen(urllib.request.Request(url,data=data,headers=headers),timeout=timeout) as r: return json.load(r)

def meta(key,val):
 with db(write=True) as c:c.execute('INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,str(val)))

def merchant(v):return registry.canonical_merchant(v)

def pick(r,*keys):
 for k in keys:
  if r.get(k) is not None and r[k]!='':return r[k]
 return None

def scalar(v):return str(v) if isinstance(v,(str,int,float)) and not isinstance(v,bool) else ''

def state(r):
 states=[]
 for key in ('in_stock','inStock','available','is_available','stock','status','stock_status','stockStatus','state'):
  if key not in r or r[key] is None:continue
  v=r[key];vtext=str(v).strip().lower().replace('-','_').replace(' ','_')
  if vtext in ('temporarily_unavailable','unavailable','offline','error','unknown','maintenance','preorder','pre_order','reserved'):return 'unknown'
  if isinstance(v,bool):states.append('in' if v else 'out')
  elif isinstance(v,int) and v>=0 and key=='stock':states.append('in' if v>0 else 'out')
  elif vtext in ('true','in','in_stock','available','有货'):states.append('in')
  elif vtext in ('false','out','out_of_stock','soldout','sold_out','缺货','售罄'):states.append('out')
  elif vtext in ('0','1') and key in ('in_stock','inStock','available','is_available'):states.append('in' if vtext=='1' else 'out')
 return states[0] if states and len(set(states))==1 else 'unknown'

def clean_url(s,merchant=''):
 # For known merchants, use a verified provider host and strip tracking
 # without discarding the SKU identity, billing cycle, or datacenter option.
 if merchant and catalog_display.merchant_hosts(merchant):return catalog_display.clean_product_url(s,merchant)
 if not isinstance(s,str):return ''
 try:
  u=urllib.parse.urlsplit(s)
  if u.scheme!='https' or not u.hostname or u.username or u.password:return ''
  q=urllib.parse.parse_qsl(u.query,keep_blank_values=True)
  if any(k.lower() in ('aff','affid','ref','affiliate','referral','refid','ref_code','refcode','affiliate_id','aff_id','referral_code','invite','invite_code') for k,v in q):
   pid=next((v for k,v in q if k=='pid' and v.isdigit()),None)
   if u.path.endswith('/aff.php') and pid:
    return urllib.parse.urlunsplit((u.scheme,u.netloc,u.path[:-7]+'cart.php',urllib.parse.urlencode({'a':'add','pid':pid}),''))
   return ''
  if u.hostname.lower() in ('aff.af','bit.ly','t.co'):return ''
  return urllib.parse.urlunsplit((u.scheme,u.netloc,u.path,urllib.parse.urlencode(q),''))
 except ValueError:return ''

def aggregate_price(r):
 p=r.get('price')
 if isinstance(p,dict):
  amount=p.get('amount');currency=scalar(p.get('currency')).upper();cycle=features.CYCLES.get(scalar(p.get('cycle')).lower())
  # Unknown billing period does not invalidate the displayed amount.
  # It remains unfilterable by price until a currency+cycle is confirmed.
  if isinstance(amount,bool) or not isinstance(amount,(int,float)) or currency not in features.CURRENCIES.values() or not cycle:
   text=scalar(p.get('text')).strip()
   return text[:250] if text else ''
  try:
   from decimal import Decimal
   value=Decimal(str(amount))
   if not value.is_finite() or value<0 or value>10000000:return ''
   candidate=currency+' '+format(value,'f')+' '+cycle
   return candidate if features.price_fields(candidate) else ''
  except (ValueError,ArithmeticError):return ''
 return scalar(pick(r,'price_text','priceText','price_display','price'))

# Location hints are search aids, not a claim that the selected datacenter is available.
REGION_HINTS=(('US-LAX',r'洛杉矶|洛杉磯|los[ -]angeles|\blax\b'),('US-SJC',r'圣何塞|聖荷西|san[ -]jose|\bsjc\b'),('US-SEA',r'西雅图|西雅圖|seattle|\bsea\b'),('US-NYC',r'纽约|紐約|new[ -]york|\bnyc\b'),('HK',r'香港|hong[ -]kong|\bhkg?\b'),('JP',r'日本|东京|東京|大阪|japan|tokyo|osaka|\b(?:jp|nrt|tyo|kix)\b'),('SG',r'新加坡|singapore|\b(?:sg|sin|sgp)\b'),('TW',r'台湾|臺灣|台灣|taiwan|\b(?:tw|tpe)\b'),('KR',r'韩国|韓國|首尔|首爾|seoul|korea|\b(?:kr|icn)\b'),('DE',r'德国|德國|germany|frankfurt|\b(?:de|fra)\b'),('UK',r'英国|英國|伦敦|倫敦|london|\b(?:uk|gb|lon)\b'),('AU',r'澳大利亚|澳大利亞|澳洲|悉尼|australia|sydney|\b(?:au|syd)\b'),('NL',r'荷兰|荷蘭|netherlands|amsterdam|\b(?:nl|ams)\b'),('US',r'美国|美國|united states|\busa?\b'))

def region_hint(name,line):
 hay=(name+' '+line).replace('_',' ')
 hits=[code for code,pat in REGION_HINTS if re.search(pat,hay,re.I)]
 if any(x.startswith('US-') for x in hits):hits=[x for x in hits if x!='US']
 return hits[0] if len(hits)==1 else ''

def aggregate_spec(r):
 spec=r.get('spec');spec=spec if isinstance(spec,dict) else {}
 text=scalar(pick(r,'spec_text','specs','description'))
 traffic=scalar(pick(r,'traffic','transfer','bandwidth'))
 if not traffic:
  gb=spec.get('traffic_gb');port=spec.get('port_mbps')
  transfer='不限流量' if spec.get('traffic_unlimited') is True else (str(gb)+' GB/月' if isinstance(gb,(int,float)) and not isinstance(gb,bool) and gb>0 else '')
  bandwidth=str(port)+' Mbps' if isinstance(port,(int,float)) and not isinstance(port,bool) and port>0 else ''
  traffic=' · '.join(x for x in (bandwidth,transfer) if x)
 return text,traffic

# Reviewed against both public responses on 2026-12-07. These are live SKU
# identities, NOT equivalence to any annual discount or historical archive.
PPF_PUBLIC_PIDS={
 'LITE S2':'56','LITE M2':'57','LITE L2':'58',
 'PLUS S2':'59','PLUS M2':'60','PLUS L2':'61',
 'GLIDE S3':'70','GLIDE M3':'71','GLIDE L3':'72',
 'LIFT S3':'73','LIFT S3+':'74','LIFT M3':'75','LIFT L3':'76','LIFT XL3':'77',
}
def ppf_public_pid(rid,name):
 prefix,sep,tail=str(rid).partition(':')
 if not sep or merchant(prefix)!='ppflight' or not tail.startswith('US.LAX02 ') or tail!=name:return ''
 return PPF_PUBLIC_PIDS.get(tail[len('US.LAX02 '):],'')

def normalize(r):
 m=merchant(pick(r,'merchant','merchant_id','merchantId','provider','vendor','store'))
 rid=scalar(pick(r,'id','key','product_id','productId','pid'))
 if not m and ':' in rid:m=merchant(rid.split(':',1)[0])
 name=scalar(pick(r,'name','model','title','product_name','productName','plan'))
 if not m or m in registry.RETIRED or not rid or not name:return None
 pid=scalar(pick(r,'pid'))
 if not pid and m=='ppflight':pid=ppf_public_pid(rid,name)
 if not pid and ':' in rid and merchant(rid.split(':',1)[0])==m and rid.split(':',1)[1].isdigit():pid=rid.split(':',1)[1]
 if pid and not pid.isdigit():pid=''
 key=f'{m}:{pid}' if pid else f'{m}:upstream:{rid}'
 url=clean_url(pick(r,'url','order_url','orderUrl','purchase_url','buy_url','link','direct_url'),m)
 price=aggregate_price(r)
 if isinstance(r.get('price'),(int,float)) and not isinstance(r.get('price'),bool):
  price=' '.join(x for x in (scalar(r.get('currency')),str(r['price']),scalar(pick(r,'billing_cycle','cycle','period'))) if x)
 line=scalar(r.get('line'));region=scalar(pick(r,'region','location','city'));hint=region_hint(name,line) if not region else ''
 specs,traffic=aggregate_spec(r)
 return dict(id=key,merchant=m,name=name,pid=pid,kind='unclassified',region=region or hint,region_inferred=bool(hint),price=price,specs=specs,traffic=traffic,spec_structured=catalog_display.structured_spec(r.get('spec')),route_raw=line,category=scalar(pick(r,'category','group')) or line,route=scalar(pick(r,'route','network','routing')) or (line if not line.isdigit() else ''),url=url,source=API+'/products',status=state(r),note='StockPing observation; checkout remains authoritative.')

def extract(payload):
 # Accept arrays, common wrappers and keyed product dictionaries. Unknown schema fails closed.
 obj=payload
 for _ in range(4):
  if isinstance(obj,list):return obj
  if isinstance(obj,dict):
   nxt=next((obj[k] for k in ('products','data','items','results') if isinstance(obj.get(k),(list,dict))),None)
   if nxt is not None:obj=nxt;continue
   if obj and all(isinstance(v,dict) for v in obj.values()):return [dict(v,id=v.get('id',k)) for k,v in obj.items()]
  break
 raise ValueError('Unrecognized products response; inspect API schema before enabling alerts')

def sync_once():
 return Aggregate(ENGINE,'stockping',API,INTERVAL).snapshot()

def products(now=None,include_normalized=False):
 rows=[catalog_display.decorate(p) for p in ENGINE.products(now=now)]
 if include_normalized:
  for p in rows:p['normalized']=contract.normalized_product(p)
 return rows

class TelegramError(RuntimeError):
 def __init__(self,code,retry=0):super().__init__('Telegram HTTP '+str(code));self.code=code;self.retry=retry

def tg(method,params):
 try:r=http_json('https://api.telegram.org/bot'+TOKEN+'/'+method,params,timeout=45)
 except urllib.error.HTTPError as e:
  code=e.code;retry=0
  try:
   body=json.loads(e.read(65536));retry=int(body.get('parameters',{}).get('retry_after',0))
  except Exception:pass
  finally:e.close()
  raise TelegramError(code,max(retry,30 if code==429 else 0)) from None
 if not r.get('ok'):raise TelegramError(int(r.get('error_code',500)),int(r.get('parameters',{}).get('retry_after',0)))
 return r['result']

def send(chat,text,buttons=None):
 params={'chat_id':chat,'text':text[:4000],'link_preview_options':{'is_disabled':True}}
 if buttons:params['reply_markup']={'inline_keyboard':buttons}
 return tg('sendMessage',params)

def token_for(key):return hashlib.sha256(key.encode()).hexdigest()[:24]

def resolve(token):
 if not re.fullmatch(r'[0-9a-f]{24}',token):return None
 with db() as c:
  alias=c.execute('SELECT product FROM product_aliases WHERE token=?',(token,)).fetchone()
 return next((r for r in products() if (alias and r['id']==alias[0]) or token_for(r['id'])==token),None)

def add_sub(chat,key):
 with db(write=True) as c:
  key=contract.resolve_alias(c,key);c.execute('INSERT OR IGNORE INTO subs VALUES(?,?)',(chat,key))

def chat_allowed(chat):
 ids={x.strip() for x in os.getenv('TG_ALLOWED_CHAT_IDS','').split(',') if x.strip()}
 mode=os.getenv('TG_MODE','legacy').strip().lower()
 # Legacy installations retain their previous policy. New installs can
 # explicitly opt into public or allowlist-only operation.
 if mode=='private':return str(chat) in ids
 if mode not in ('legacy','public'):return False
 return not ids or str(chat) in ids

def configured_bot_id():
 m=re.match(r'^(\d+):',TOKEN)
 return m.group(1) if m else ''

def bot_identity_ready(c):
 configured=configured_bot_id()
 row=c.execute("SELECT value FROM meta WHERE key='telegram_bot_id'").fetchone()
 return not configured or bool(row and row[0]==configured)

def bot_service(c):
 if not TOKEN:return 'disabled'
 if not bot_identity_ready(c):return 'starting'
 status=c.execute("SELECT value FROM meta WHERE key='tg_status'").fetchone()
 last=c.execute("SELECT value FROM meta WHERE key='tg_last_ok'").fetchone()
 if status and status[0]=='ok' and last and int(last[0])>=int(time.time())-120:return 'ok'
 return 'starting' if not status else 'error'

def bot_username():
 return BOT if TOKEN and re.fullmatch(r'[A-Za-z0-9_]{5,32}',BOT or '') else ''

def public_url():
 raw=os.getenv('RADAR_PUBLIC_URL','').strip().rstrip('/')
 try:
  u=urllib.parse.urlsplit(raw)
  if u.scheme=='https' and u.hostname and not u.username and not u.password and not u.path and not u.query and not u.fragment:return raw
 except ValueError:pass
 return ''

def bot_menu(chat):
 with db() as c:
  n=c.execute('SELECT count(*) FROM subs WHERE chat=?',(chat,)).fetchone()[0]
  r=c.execute('SELECT count(*) FROM rules WHERE chat=? AND enabled=1',(chat,)).fetchone()[0]
 buttons=[[{'text':'我的订阅','callback_data':'menu:subs'},{'text':'订阅商家','callback_data':'menu:merchants'}],
          [{'text':'当前库存','callback_data':'menu:stock'},{'text':'测试通知','callback_data':'menu:test'}]]
 if public_url():buttons.append([{'text':'打开库存网站','url':public_url()},{'text':'管理提醒','url':public_url()+'/subscriptions'}])
 else:buttons.append([{'text':'连接网页','callback_data':'menu:web'}])
 buttons.append([{'text':'设备管理','callback_data':'menu:devices'},{'text':'连接新设备','callback_data':'menu:web'}])
 return send(chat,'VPS Radar\n找到想要的套餐，订阅后有货时自动提醒。\n\n已关注 '+str(n)+' 个套餐 · '+str(r)+' 组条件',buttons)

def bot_pair(chat):
 with db(write=True) as c:code=subscriptions.create_pair(c,chat)
 buttons=[[{'text':'打开网页','url':public_url()+'/subscriptions'}]] if public_url() else None
 return send(chat,'网页配对码\n\n'+code+'\n\n在 VPS Radar 的订阅管理中选择「配对码」，输入上方代码即可连接。5 分钟内有效，仅可使用一次。请勿分享给他人。',buttons)

def discover_bot():
 global BOT
 try:
  me=tg('getMe',{})
  name=me.get('username','') if isinstance(me,dict) and me.get('is_bot') else ''
  if not re.fullmatch(r'[A-Za-z0-9_]{5,32}',name):raise ValueError('invalid bot identity')
  bot_id=me.get('id')
  if type(bot_id) is not int or bot_id<=0 or configured_bot_id() and str(bot_id)!=configured_bot_id():raise ValueError('invalid bot id')
  with db(write=True) as c:subscriptions.verified_bot(c,bot_id)
  BOT=name
  meta('tg_identity_status','ok')
 except Exception:
  meta('tg_identity_status','unavailable')

def bot_menu_action(cid,arg):
 if arg=='home':return bot_menu(cid)
 if arg=='web':return bot_pair(cid)
 if arg=='devices':
  with db() as c:rows=subscriptions.devices(c,cid)
  buttons=[[{'text':('退出 '+r['label']+' · '+r['id'][-6:].upper()+' · '+('长期' if r['remember'] else '临时'))[:64],'callback_data':'device:'+r['id']}] for r in rows]
  if rows:buttons.append([{'text':'退出全部网页设备','callback_data':'devices:all'}])
  buttons.append([{'text':'返回','callback_data':'menu:home'}])
  return send(cid,'已连接 '+str(len(rows))+' 个浏览器设备。设备尾号用于区分相同浏览器；退出设备不会取消订阅。',buttons)
 if arg=='subs':
  with db() as c:data=subscriptions.list_for(c,cid)
  buttons=[]
  for r in data['items'][:20]:buttons.append([{'text':('取消 · '+r['name'])[:60],'callback_data':'unsub:'+token_for(r['id'])}])
  for r in data['rules'][:20]:buttons.append([{'text':('暂停/启用 · '+features.rule_text(r['filters']))[:60],'callback_data':'toggle:'+str(r['id'])}])
  buttons.append([{'text':'返回','callback_data':'menu:home'}])
  if public_url():buttons.insert(0,[{'text':'网页管理全部订阅','url':public_url()+'/subscriptions'}])
  return send(cid,'已关注 '+str(len(data['items']))+' 个套餐 · '+str(len(data['rules']))+' 组条件',buttons)
 if arg=='merchants':
  return bot_merchant_page(cid,0)
 if arg=='stock':
  rows=products();n=sum(p['status']=='in' for p in rows);out=sum(p['status']=='out' for p in rows)
  buttons=[[{'text':'查看库存','url':public_url()}]] if public_url() else []
  buttons.append([{'text':'返回','callback_data':'menu:home'}])
  return send(cid,f'有货 {n} · 缺货 {out}\n缺货包括当前无有效销售证据的套餐。',buttons)
 if arg=='test':
  with db(write=True) as c:allowed=subscriptions.reserve_test(c,cid)
  return send(cid,'VPS Radar · 测试通知' if allowed else '请稍后再测试。')
 return bot_menu(cid)

def bot_merchant_page(cid,page):
 merchants=sorted(registry.REGISTRY)
 page=max(0,min((len(merchants)-1)//12,page))
 with db() as c:
  existing={tuple(json.loads(r['filters']).get('merchant',[])):r['id'] for r in c.execute('SELECT id,filters FROM rules WHERE chat=? AND enabled=1',(cid,)) if set(json.loads(r['filters']))=={'merchant'}}
 buttons=[]
 for m in merchants[page*12:(page+1)*12]:
  label=('✓ ' if (m,) in existing else '+ ')+registry.REGISTRY[m]['name']
  buttons.append([{'text':label,'callback_data':'merchant:'+m}])
 nav=[]
 if page:nav.append({'text':'上一页','callback_data':'mp:'+str(page-1)})
 if (page+1)*12<len(merchants):nav.append({'text':'下一页','callback_data':'mp:'+str(page+1)})
 if nav:buttons.append(nav)
 buttons.append([{'text':'返回','callback_data':'menu:home'}])
 return send(cid,'选择想关注的商家（点击即可订阅或取消）',buttons)

def handle(update):
 cb=update.get('callback_query')
 if cb:
  chat=cb.get('message',{}).get('chat',{});data=cb.get('data','')
  if chat.get('type')!='private' or not chat_allowed(chat.get('id')) or (cb.get('from',{}).get('id') is not None and cb['from']['id']!=chat.get('id')):return
  tg('answerCallbackQuery',{'callback_query_id':cb['id']})
  op,_,tok=data.partition(':')
  cid=chat['id']
  with db(write=True) as c:c.execute('DELETE FROM telegram_reauth WHERE chat=?',(cid,))
  if op=='device':
   with db(write=True) as c:ok=subscriptions.revoke_device(c,cid,tok)
   return send(cid,'设备已退出。' if ok else '设备不存在或已退出。')
  if op=='devices' and tok=='all':
   with db(write=True) as c:subscriptions.revoke(c,cid)
   return send(cid,'所有网页设备已退出，订阅保留。')
  if op=='link':
   with db(write=True) as c:ok=bot_link.approve(c,tok,cid)
   return send(cid,'已授权。请返回发起连接的网页，页面会自动完成登录。' if ok else '连接已失效，请返回网页重试。')
  if op=='linkreject':
   with db(write=True) as c:ok=bot_link.reject(c,tok)
   return send(cid,'已拒绝此连接请求。' if ok else '连接请求已失效。')
  if op=='menu':return bot_menu_action(cid,tok)
  if op=='mp' and tok.isdigit():return bot_merchant_page(cid,int(tok[:4]))
  if op=='toggle' and tok.isdigit() and len(tok)<=18:
   with db(write=True) as c:n=c.execute('UPDATE rules SET enabled=1-enabled WHERE id=? AND chat=?',(int(tok),cid)).rowcount
   return send(cid,'订阅已更新。' if n else '订阅不存在。',[[{'text':'我的订阅','callback_data':'menu:subs'}]])
  if op=='merchant' and tok in registry.REGISTRY:
   encoded=json.dumps({'merchant':[tok]},ensure_ascii=False,sort_keys=True,separators=(',',':'))
   try:
    with db(write=True) as c:
     row=c.execute('SELECT id,enabled FROM rules WHERE chat=? AND filters=?',(cid,encoded)).fetchone()
     if row:
      enabled=not row['enabled'];c.execute('UPDATE rules SET enabled=? WHERE id=? AND chat=?',(int(enabled),row['id'],cid))
     else:
      features.add_rule(c,cid,{'merchant':[tok]});enabled=True
    return send(cid,('已订阅 ' if enabled else '已暂停 ')+registry.REGISTRY[tok]['name'],[[{'text':'继续选择商家','callback_data':'menu:merchants'}]])
   except ValueError:return send(cid,'订阅数量已达上限。')
  if op=='ruleoff' and tok.isdigit():
   with db(write=True) as c:n=c.execute('DELETE FROM rules WHERE id=? AND chat=?',(int(tok),chat['id'])).rowcount
   return send(chat['id'],'已取消条件订阅。' if n else '未找到该条件订阅。')
  r=resolve(tok)
  if not r:return send(chat['id'],'商品不存在。')
  if op=='sub':add_sub(chat['id'],r['id']);send(chat['id'],'已订阅 '+r['name']+('\n当前仅有第三方参考库存；提醒可能延迟。' if r.get('reference_stock') and not r.get('stock_verified') else '\n已保存订阅意愿；暂无有效库存观测，不能保证补货提醒。' if not r.get('stock_verified') else ''))
  elif op=='unsub':
   with db(write=True) as c:c.execute('DELETE FROM subs WHERE chat=? AND product=?',(chat['id'],r['id']))
   send(chat['id'],'已取消 '+r['name'])
  return
 msg=update.get('message',{});chat=msg.get('chat',{});text=msg.get('text','').strip()
 if chat.get('type')!='private' or not text or not chat_allowed(chat.get('id')):return
 cid=chat['id'];cmd,_,arg=text.partition(' ');cmd=cmd.split('@')[0];arg=arg.strip()
 with db(write=True) as c:c.execute('DELETE FROM telegram_reauth WHERE chat=?',(cid,))
 if cmd=='/devices':return bot_menu_action(cid,'devices')
 if cmd=='/web':return bot_pair(cid)
 if cmd=='/webstop':
  with db(write=True) as c:subscriptions.revoke(c,cid)
  return send(cid,'网页会话已撤销。现有订阅保留。')
 if cmd=='/start':
  if arg.startswith('link_'):
   key=arg[5:]
   with db() as c:details=bot_link.request_details(c,key)
   if not details:return send(cid,'连接已失效，请返回网页重新连接。')
   site=public_url() or 'VPS Radar 网页'
   label=details.get('label') or '浏览器'
   remember='长期登录' if details.get('remember') else '临时登录'
   return send(cid,'连接新设备\n\n网站：'+site+'\n设备：'+label+'\n会话：'+remember+'\n\n授权后该网页可访问你的关注和订阅。仅在你亲自打开可信网站并发起连接时授权；不要批准他人发来的二维码或链接。',[[{'text':'授权连接','callback_data':'link:'+key}],[{'text':'拒绝','callback_data':'linkreject:'+key}]])
  if arg.startswith('sub_'):
   r=resolve(arg[4:]);
   if r:return send(cid,'确认订阅 '+r['name']+'？',[[{'text':'订阅','callback_data':'sub:'+token_for(r['id'])}]])
  return bot_menu(cid)
 if cmd=='/search':
  if not arg:return send(cid,'请输入商品名称，例如 /search MALIBU')
  matches=[r for r in products() if arg.lower() in (r['name']+' '+r['merchant']+' '+r['id']).lower()][:12]
  if not matches:return send(cid,'没有找到相关商品。')
  return send(cid,'选择要订阅的具体商品：',[[{'text':(r['merchant']+' · '+r['name']+' · '+r.get('price',''))[:58],'callback_data':'sub:'+token_for(r['id'])}] for r in matches])
 if cmd=='/watch':
  if not arg:return send(cid,'组合条件订阅（所有条件同时满足，| 表示任选其一）：\n/watch merchant=dmit keyword=MALIBU|CORONA\n/watch merchant=ppflight region=us keyword=LIFT\n/watch currency=USD cycle=year max_price=50 keyword=KVM\n仅使用近期来源报价匹配价格，不使用历史参考价。')
  try:
   rule=features.parse_rule(arg,merchant)
   with db(write=True) as c: rid=features.add_rule(c,cid,rule)
  except ValueError as e:return send(cid,str(e))
  return send(cid,'已添加条件订阅 #'+str(rid)+'\n'+features.rule_text(rule))
 if cmd=='/rules':
  with db() as c: rows=[dict(r) for r in c.execute('SELECT id,filters,enabled FROM rules WHERE chat=? ORDER BY id',(cid,))]
  if not rows:return send(cid,'当前没有条件订阅。')
  for start in range(0,len(rows),20):
   page=rows[start:start+20]
   send(cid,'条件订阅 '+str(start+1)+'–'+str(start+len(page))+' / '+str(len(rows)),[[{'text':(('[暂停] ' if not r['enabled'] else '')+'#'+str(r['id'])+' '+features.rule_text(json.loads(r['filters'])))[:58],'callback_data':'ruleoff:'+str(r['id'])}] for r in page])
  return
 if cmd=='/unwatch':
  if not arg.isdigit():return send(cid,'使用 /unwatch 编号 删除条件订阅。')
  with db(write=True) as c:n=c.execute('DELETE FROM rules WHERE id=? AND chat=?',(int(arg),cid)).rowcount
  return send(cid,'已取消条件订阅。' if n else '未找到该条件订阅。')
 if cmd=='/merchants':
  return send(cid,'商家标识：\n'+' · '.join(sorted(registry.REGISTRY)))
 if cmd=='/subscriptions':
  with db() as c: keys={r['product'] for r in c.execute('SELECT product FROM subs WHERE chat=?',(cid,))}
  rows=[r for r in products() if r['id'] in keys]
  if not rows:return send(cid,'当前没有单品订阅。使用 /rules 查看条件订阅。')
  for start in range(0,len(rows),20):
   page=rows[start:start+20];send(cid,f'单品订阅 {start+1}–{start+len(page)} / {len(rows)}，点击取消：',[[{'text':('取消 '+r['name'])[:60],'callback_data':'unsub:'+token_for(r['id'])}] for r in page])
  return
 if cmd=='/stop':
  with db(write=True) as c:subscriptions.revoke(c,cid); c.execute('DELETE FROM subs WHERE chat=?',(cid,));c.execute('DELETE FROM rules WHERE chat=?',(cid,));c.execute("UPDATE outbox SET sent=1,delivery_state='cancelled',finished_at=? WHERE chat=? AND sent=0",(int(time.time()),cid))
  return send(cid,'已取消全部订阅。')
 send(cid,'使用 /search 搜索套餐，或 /subscriptions 管理订阅。')

def bot_loop():
 discover_bot()
 with db() as c: row=c.execute("SELECT value FROM meta WHERE key='tg_offset'").fetchone();offset=int(row[0]) if row else 0
 while True:
  try:
   with db() as c:ready=bot_identity_ready(c)
   if not bot_username() or not ready:
    discover_bot()
    with db() as c:
     row=c.execute("SELECT value FROM meta WHERE key='tg_offset'").fetchone();offset=int(row[0]) if row else 0
   with db() as c:ready=bot_identity_ready(c)
   if not ready:time.sleep(5);continue
   for u in tg('getUpdates',{'offset':offset,'timeout':25,'allowed_updates':['message','callback_query']}):
    try:handle(u)
    except TelegramError as e:
     if e.code not in (400,403,404):raise
     meta('tg_status','HTTP '+str(e.code))
    offset=u['update_id']+1;meta('tg_offset',offset)
   meta('tg_status','ok');meta('tg_last_ok',str(int(time.time())))
  except Exception as e:meta('tg_status',type(e).__name__);time.sleep(max(5,getattr(e,'retry',0)))

def outbox_once():
 ttl=policy.env_int('NOTIFICATION_TTL')
 with db(write=True,priority=True) as c:
  c.execute("UPDATE outbox SET sent=1,delivery_state='expired',finished_at=? WHERE sent=0 AND event IN (SELECT id FROM events WHERE ts<?)",(int(time.time()),int(time.time())-ttl))
  rows=c.execute('SELECT o.*, e.product, e.ts, e.source, e.kind FROM outbox o JOIN events e ON e.id=o.event WHERE o.sent=0 AND o.next_try<=? ORDER BY o.event LIMIT 30',(int(time.time()),)).fetchall()
 for r in rows:
  now=int(time.time())
  with db() as c:
   if not bot_identity_ready(c):return
   payload_row=c.execute('SELECT payload FROM products WHERE id=?',(r['product'],)).fetchone()
   winner=ENGINE.winner(c,r['product'],now)
   reference=r['kind']=='reference_restock'
   resumed=r['kind']=='monitor_resumed'
   ref=c.execute('SELECT * FROM dmit_reference_stock WHERE product=? AND source=?',(r['product'],r['source'])).fetchone() if reference else None
   ref_ok=bool(ref and ref['status']=='in' and ref['changed_at']==r['ts'] and 0<=now-ref['received_at']<=1800 and (not winner or winner['status']=='in'))
   active=payload_row and chat_allowed(r['chat']) and subscriptions.notification_state(c,r['chat'])!='reauthorize' and r['chat'] in features.eligible_chats(c,json.loads(payload_row['payload']),now,r['source'] if reference else winner['source'] if winner else None)
   if resumed:
    active=active and c.execute('SELECT 1 FROM subs WHERE product=? AND chat=?',(r['product'],r['chat'])).fetchone()
   newer=c.execute("SELECT 1 FROM events WHERE product=? AND id>? AND kind='soldout'",(r['product'],r['event'])).fetchone()
   pending=c.execute('SELECT 1 FROM outbox WHERE event=? AND chat=? AND sent=0',(r['event'],r['chat'])).fetchone()
   payload=json.loads(payload_row['payload']) if payload_row else {}
   message=r['message'] if reference else ENGINE.resume_message(c,payload,now,winner) if resumed and payload and winner else ENGINE.alert_message(c,payload,now,winner['source'],r['ts']) if payload and winner else ''
   url=payload.get('url','')
  outcome='cancelled'
  if not rt.fresh(r['ts'],now,ttl):outcome='expired'
  elif pending and active and not newer and (ref_ok if reference else winner and winner['status']=='in' and winner['source']==r['source'] and now-r['ts']<=winner['ttl']):
   try:
    send(r['chat'],message,[[{'text':'查看商品','url':url}]] if url else None)
    outcome='delivered';meta('tg_delivery_status','ok')
    with db(write=True) as c:subscriptions.delivery(c,r['chat'],'ok')
   except Exception as e:
    error='HTTP '+str(e.code) if isinstance(e,TelegramError) else type(e).__name__
    meta('tg_delivery_status',error)
    permanent=isinstance(e,TelegramError) and e.code in (400,403,404)
    delay=max(min(2**min(r['attempts']+1,6),60),getattr(e,'retry',0))
    with db(write=True,priority=True) as c:
     c.execute('UPDATE outbox SET attempts=attempts+1,next_try=?,sent=?,delivery_state=?,finished_at=?,last_error=? WHERE event=? AND chat=?',(now+delay,int(permanent),'permanent_error' if permanent else 'pending',now if permanent else 0,error,r['event'],r['chat']))
     if permanent:subscriptions.delivery(c,r['chat'],'unreachable')
     if isinstance(e,TelegramError) and e.code==429:c.execute('UPDATE outbox SET next_try=MAX(next_try,?) WHERE sent=0',(now+delay,))
    if isinstance(e,TelegramError) and e.code==429:return
    continue
  finished_ms=int(time.time()*1000)
  with db(write=True,priority=True) as c:c.execute('UPDATE outbox SET sent=1,delivery_state=?,finished_at=?,delivered_at_ms=? WHERE event=? AND chat=?',(outcome,finished_ms//1000,finished_ms if outcome=='delivered' else 0,r['event'],r['chat']))

def recent_activity(now=None):
 now=int(time.time()) if now is None else now
 # Bound the query to the last day and exclude retired/removed catalogue identities.
 where="e.ts>=? AND e.ts<=? AND e.kind IN ('restock','soldout') AND json_extract(p.payload,'$.merchant') NOT IN ("+','.join('?' for _ in registry.RETIRED)+")"
 args=(now-86400,now+5,*sorted(registry.RETIRED))
 with db() as c:
  counts={r['kind']:r['n'] for r in c.execute('SELECT e.kind,COUNT(*) n FROM events e JOIN products p ON p.id=e.product WHERE '+where+' GROUP BY e.kind',args)}
  events=[dict(r) for r in c.execute('SELECT e.id,e.product,e.kind,e.ts,e.source FROM events e JOIN products p ON p.id=e.product WHERE '+where+' ORDER BY e.ts DESC,e.id DESC LIMIT 100',args)]
 return {'restock_24h':counts.get('restock',0),'soldout_24h':counts.get('soldout',0),'events':events,'window_s':86400,'limit':100}

def delivery_status():
 with db() as c:
  counts={r['delivery_state']:r['n'] for r in c.execute('SELECT delivery_state,count(*) n FROM outbox GROUP BY delivery_state')}
  oldest=c.execute('SELECT min(e.ts) FROM outbox o JOIN events e ON e.id=o.event WHERE sent=0').fetchone()[0]
  last=c.execute("SELECT value FROM meta WHERE key='tg_delivery_status'").fetchone()
  recent=c.execute("SELECT o.queued_at_ms,o.delivered_at_ms,e.ts FROM outbox o JOIN events e ON e.id=o.event WHERE o.delivery_state='delivered' AND o.queued_at_ms>0 AND o.delivered_at_ms>=o.queued_at_ms ORDER BY o.delivered_at_ms DESC LIMIT 200").fetchall()
 def stats(values):
  values=sorted(values)
  return {'samples':len(values),'p50_ms':values[(len(values)-1)//2] if values else None,'p95_ms':values[(95*len(values)+99)//100-1] if values else None,'max_ms':values[-1] if values else None}
 latency={'queue_to_delivery':stats([r['delivered_at_ms']-r['queued_at_ms'] for r in recent]),'observation_to_delivery':stats([max(0,r['delivered_at_ms']-1000*r['ts']) for r in recent]),'sample_limit':200}
 terminal=counts.get('delivered',0)+counts.get('permanent_error',0)+counts.get('expired',0)
 return {'enabled':bool(TOKEN),'counts':counts,'delivery_success_rate':counts.get('delivered',0)/terminal if terminal else None,'delivery_success_denominator':terminal,'oldest_pending_age':max(0,int(time.time())-oldest) if oldest else 0,'last_status':last[0] if last else 'not_started','latency':latency}

def outbox_loop():
 while True:
  try:outbox_once()
  except Exception as e:meta('tg_delivery_status',type(e).__name__);time.sleep(5)
  time.sleep(1)

# Compact browser view keeps every raw field used by search/detail/price, but
# omits repeated source observations and quote history (full API unchanged).
BROWSE_FIELDS=frozenset('id merchant name pid kind is_special promotion_evidence promotion_offer region region_raw route route_raw category specs traffic price quote price_filter url status stock_verified stock_checked_at stock_received_at stock_changed_at stock_time_basis last_processed_at price_checked_at classification_reason archived_at archive_reason archive_evidence observed last_checked last_observed inventory_source inventory_source_label inventory_observation inventory_state inventory_reason stock_expires_at quote_expires_at display supplement_key subscribe_url availability_policy availability_reason availability_reference availability_expires_at last_known_stock stock_fallbacks reference_stock'.split())
def public_product_aliases():
 with db() as c:return {r['old_id']:r['product'] for r in c.execute('SELECT old_id,product FROM product_aliases')}

def dashboard_result(compact=False):
 started=rt.now_s();rows=products(started,include_normalized=not compact)
 for r in rows:r['subscribe_url']='https://t.me/'+BOT+'?start=sub_'+token_for(r['id']) if BOT and re.fullmatch(r'[A-Za-z0-9_]+',BOT) else ''
 health=dict(ENGINE.status(rows,now=started),delivery=delivery_status(),database=WRITE_GATE.stats(),clock=ENGINE.clock_status(started))
 cov=registry.coverage(rows,health['sources'],ENGINE.config)
 return {'version':VERSION,'health':health,'coverage':cov,'products':[{k:v for k,v in r.items() if k in BROWSE_FIELDS} for r in rows] if compact else rows,
         'activity':recent_activity(started),'assets':brand_assets.manifest(),'snapshot_at':started,'time_contract':rt.contract(),'contract_version':contract.VERSION,'product_aliases':public_product_aliases()}
def dashboard_snapshot_loop():
 while not ENGINE.stop.is_set():
  ENGINE.scheduler.begin('dashboard.snapshot',rt.DASHBOARD_INTERVAL_S)
  try:DASHBOARD_SNAPSHOT.publish(dashboard_result(True));result='ok'
  except Exception as ex:result='error';logging.getLogger(__name__).warning('Dashboard rebuild failed: %s',type(ex).__name__)
  ENGINE.scheduler.wait(ENGINE.stop,'dashboard.snapshot',result,rt.DASHBOARD_INTERVAL_S)

def product_gaps(rows, engine=None, checks=None, now=None):
 """Every unresolved product has identity, source observations and configuration evidence.
 Old databases have no past per-attempt reason: explicitly label that case.
 No raw HTTP bodies, custom endpoints, credentials, Telegram IDs or env values.
 """
 from collections import Counter,defaultdict
 public=policy.PUBLIC_SOURCES
 byobs=defaultdict(list);bymap=defaultdict(list);bycheck=defaultdict(dict)
 keys={p.get('id') for p in rows}
 now=rt.now_s() if now is None else now
 if engine is not None:
  with engine.core.db() as c:
   for r in c.execute('SELECT * FROM observations'):
    if r['product'] in keys and r['source'] in public:
     byobs[r['product']].append(dict(r))
   for r in c.execute('SELECT product,source,upstream FROM source_ids'):
    if r['product'] in keys and r['source'] in public:
     bymap[r['product']].append({'source':r['source'],'upstream_id':str(r['upstream'])[:300]})
   for r in c.execute('SELECT * FROM product_checks'):
    if r['product'] in keys and r['source'] in public:
     bycheck[r['product']][r['source']]={k:r[k] for k in ('reason','attempted','observed')}
 health={h['name']:h for h in (checks or [])}
 switches=engine.diagnostics()['switches'] if engine is not None else {}
 def public_url(value,merchant):
  # Only official merchant-owned URLs, and known product identity parameters.
  try:
   u=urllib.parse.urlsplit(value or '')
   if u.scheme!='https' or u.hostname not in catalog_display.merchant_hosts(merchant) or u.username or u.password or u.port not in (None,443):return ''
   q=[(k,v) for k,v in urllib.parse.parse_qsl(u.query,keep_blank_values=True) if k in ('a','pid','rp','gid','id','group_id','package_id','pricing_id','planId','areaId','nodeId') and len(v)<=200 and re.fullmatch(r'[A-Za-z0-9_/.-]+',v)]
   return urllib.parse.urlunsplit(('https',u.netloc,u.path,urllib.parse.urlencode(q),''))
  except (ValueError,TypeError):return ''
 def evidence(p):
  key=p.get('id') or '';merchant=p.get('merchant') or ''
  mapped=bymap[key];observations=byobs[key];attempts=bycheck[key]
  entry=registry.REGISTRY.get(merchant,{})
  candidates={x['source'] for x in mapped if x['source']!='catalog'}|{x['source'] for x in observations}|set(attempts)
  if entry.get('aggregate'):candidates.update(('stockping','kunai'))
  if merchant in registry.AGGREGATE_STOCK_ONLY and registry.hosts_for(merchant) and not any(x['source'] in ('stockping','kunai') for x in mapped):candidates.add('gap')
  adapter=entry.get('adapter')
  if adapter in ('whmcs','links','table'):candidates.add('official')
  if entry.get('check_product_pages'):candidates.add('detail')
  if adapter in ('vmrack','ppflight','ovh','akile','cubecloud'):candidates.add(adapter)
  if merchant=='dmit':
   candidates.difference_update(('dmitpid','official','detail','whmcs','gap','custom'))
   if p.get('kind')=='special' and str(p.get('pid')) not in ('209','220'):candidates.update(policy.DMIT_SPECIAL_SOURCES)
  if merchant=='cubecloud':candidates.add('cubecloud')
  if engine is not None:
   if merchant in engine.config.get('whmcs_merchants',[]):candidates.add('whmcs')
   if merchant in engine.config.get('buhuole_merchants',['vmrack','nosla','spartanhost']):candidates.add('buhuole')
   if merchant in engine.config.get('disabled_merchants',[]):candidates.update(x['source'] for x in mapped)
  status_by_source={o['source']:o for o in observations}
  entries=[]
  for source in sorted(candidates):
   refs=[source+'.merchant.'+merchant,('details.' if source=='detail' else source+'.')+merchant,source+'.snapshot']
   h=next((health[x] for x in refs if x in health),{})
   o=status_by_source.get(source);a=attempts.get(source,{})
   disabled=(merchant in registry.AGGREGATE_STOCK_ONLY and source in registry.DIRECT_STOCK_SOURCES) or h.get('status')=='disabled' or (source in ('whmcs','dmitqixi','dmitding','vmrack','ppflight','buhuole','stockping','kunai','spacevps','ovh','akile','cubecloud') and switches.get(source.upper()+'_ENABLED') is False) or (source in ('official','detail','gap') and switches.get('DISCOVERY_ENABLED') is False)
   if disabled:reason='source_disabled'
   elif a and (not o or a['attempted']>=o['received']):reason=a['reason']
   elif o and o['status']=='unknown':reason='unknown_legacy_observation'
   elif o and not o['observed']<=now+5:reason='future_observation'
   elif o and o['observed']+o['ttl']<now:reason='expired_observation'
   elif o:reason='verified'
   elif h.get('status')=='error':reason='source_error_no_product_observation'
   elif not any(x['source']==source for x in mapped):reason='no_product_identity_in_source'
   else:reason='not_observed'
   entries.append(dict(source=source,reason=reason,health_ref=h.get('name',''),health_status=h.get('status','unknown'),
                       observed=o['observed'] if o else None,received=o['received'] if o else None,ttl=o['ttl'] if o else None,
                       observation_state=o['status'] if o else None,last_attempt=a.get('attempted'),attempt_observed=a.get('observed')))
  archive=bool(p.get('archived_at') or (':archive:' in key or p.get('kind')=='historical') and not any(o['status'] in ('in','out') for o in observations))
  reasons={e['reason'] for e in entries}
  if p.get('stock_verified'):group='verified_inventory'
  elif p.get('reference_stock'):group='third_party_reference'
  elif p.get('archived_at'):group='historical_withdrawal'
  elif 'offline' in reasons:group='upstream_merchant_offline'
  elif archive:group='archive_without_live_observation'
  elif 'source_disabled' in reasons and not observations:group='disabled_source_or_unbound_product'
  elif p.get('inventory_state')=='unverified' and not observations:group='no_product_observation'
  elif 'identity_conflict' in reasons:group='identity_conflict'
  elif p.get('inventory_state')=='stale':group='expired_observation'
  else:group='no_valid_stock_signal'
  return {'id':key,'merchant':merchant,'name':p.get('name'),'kind':p.get('kind'),'inventory_state':p.get('inventory_state'),'last_checked':p.get('last_checked'),'last_observed':p.get('last_observed'),'last_known_stock':p.get('last_known_stock'),'pid':p.get('pid'),'region':p.get('region'),'product_url':public_url(p.get('url'),merchant),'archive_reference':archive,'reason_group':group,'source_bindings':mapped,'source_checks':entries}
 missing=[];fallback=[];archives=[]
 for p in rows:
  specs=catalog_display.product_specs(p)
  fields=[k for k in ('cpu','ram_mb','disk_gb','bandwidth_mbps') if specs.get(k) is None]
  if specs.get('traffic_gb') is None and not specs.get('traffic_unlimited'):fields.append('traffic_gb')
  if p.get('stock_verified') and not fields and not p.get('archived_at'):continue
  item=evidence(p)
  if p.get('archived_at'):
   archives.append(dict(item,archive_reason=p.get('archive_reason'),archived_at=p.get('archived_at')))
  if not p.get('stock_verified'):
   fallback.append(dict(item,classification=p['status'],classification_reason=p.get('classification_reason'),reference_stock=p.get('reference_stock')))
  if fields:
   # Structured and descriptive input are necessary to distinguish absent
   # source data from a parsing failure. Custom source strings are omitted.
   raw={} if any(x.get('source')=='custom' for x in p.get('sources',[])) else {'specs':str(p.get('specs') or '')[:1800],'traffic':str(p.get('traffic') or '')[:1000],'structured':catalog_display.structured_spec(p.get('spec_structured'))}
   missing.append(dict(item,fields=fields,raw_configuration=raw,parsed_configuration=specs))
 stats=contract.stock_counts(rows)
 leads=[lead for p in rows if (lead:=catalog_quality.promotion_lead(p))]
 return {'schema_version':5,'classification':{k:stats[k] for k in ('in','out')},'classified_total':len(rows),'fallback_out_total':len(fallback),'fallback_out_by_reason':dict(Counter(p['reason_group'] for p in fallback)),'fallback_out_products':fallback,'archived_total':len(archives),'archived_products':archives,'missing_specs_total':len(missing),'missing_specs_by_field':dict(Counter(f for p in missing for f in p['fields'])),'missing_specs':missing,'promotion_counts':contract.promotion_counts(rows),'promotion_ruleset_revision':catalog_quality.PROMOTION_RULESET_REVISION,'promotion_discovery':{'count':len(leads),'samples':leads[:100]}}

def accepts_gzip(header):
 for item in str(header or '').lower().split(','):
  bits=[p.strip() for p in item.split(';')]
  if bits[0]!='gzip':continue
  try:return not any(p.startswith('q=') and float(p[2:])<=0 for p in bits[1:])
  except ValueError:return False
 return False

class Handler(BaseHTTPRequestHandler):
 def respond(self,data,ctype='application/json; charset=utf-8',status=200,cache='no-store',cookie=None):
  if not isinstance(data,bytes):data=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()
  if cache=='no-store':cache=web_assets.NO_CACHE
  compress=len(data)>1024 and (ctype.startswith('application/json') or ctype.startswith('text/')) and accepts_gzip(self.headers.get('Accept-Encoding'))
  if compress:data=gzip.compress(data,compresslevel=3,mtime=0)
  try:
   self.connection.settimeout(30)
   self.send_response(status);self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Frame-Options','DENY');self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'");self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control',cache)
   self.send_header('Vary','Accept-Encoding');self.send_header('X-Radar-Server-Time-Ms',str(time.time_ns()//1000000))
   if cache==web_assets.NO_CACHE:
    self.send_header('CDN-Cache-Control','no-store');self.send_header('Pragma','no-cache');self.send_header('Expires','0')
   if cookie is not None:self.send_header('Set-Cookie',cookie)
   if compress:self.send_header('Content-Encoding','gzip')
   self.end_headers();self.wfile.write(data)
  except (BrokenPipeError,ConnectionResetError,socket.timeout):
   # Client cancellation does not indicate a source or database failure.
   self.close_connection=True
 def session_token(self):
  try:
   jar=SimpleCookie(self.headers.get('Cookie',''))
   if 'radar_session' in jar:return jar['radar_session'].value,False
  except CookieError:pass
  auth=self.headers.get('Authorization','')
  return (auth[7:],True) if auth.startswith('Bearer ') else ('',False)
 def secure_pairing(self):
  if public_url():return True
  try:host=urllib.parse.urlsplit('//'+self.headers.get('Host','')).hostname
  except ValueError:return False
  return (host in ('localhost','127.0.0.1','::1') and self.client_address[0] in ('127.0.0.1','::1')) or os.getenv('RADAR_ALLOW_INSECURE_HTTP','0')=='1'
 def session_cookie(self,token='',remember=True,expires=0,clear=False):
  return 'radar_session='+token+'; Path=/; HttpOnly; SameSite=Lax'+('; Max-Age=0' if clear else '; Max-Age='+str(max(0,expires)) if remember else '')+('; Secure' if public_url() else '')
 def do_POST(self):
  path=urllib.parse.urlsplit(self.path).path
  if path not in ('/api/session','/api/subscriptions','/api/connect'):return self.send_error(404)
  try:
   origin=self.headers.get('Origin')
   if origin and (origin!=public_url() if public_url() else urllib.parse.urlsplit(origin).netloc!=self.headers.get('Host','')):return self.respond({'error':'不允许跨站请求。'},status=403)
   length=int(self.headers.get('Content-Length','0'))
   if not 0<length<=16384 or self.headers.get('Content-Type','').split(';')[0].strip()!='application/json':raise ValueError('请求格式无效。')
   self.connection.settimeout(10)
   obj=json.loads(self.rfile.read(length))
   if not isinstance(obj,dict):raise ValueError('请求格式无效。')
   action=obj.get('action')
   browser=subscriptions.browser_key(self.headers.get('X-Radar-Device'))
   if path in ('/api/connect','/api/session') and not self.secure_pairing():return self.respond({'error':'请使用已配置 HTTPS 的网站地址连接 Telegram。'},status=403)
   if path=='/api/connect':
    if action=='create':
     with db() as c:ready=bot_identity_ready(c)
     if not bot_username() or not ready:return self.respond({'error':'Telegram 暂不可用，请稍后重试。'},status=503)
     remember=obj.get('remember',True)
     if type(remember) is not bool:raise ValueError('连接设置无效。')
     token,_=self.session_token()
     # Socket peer only; never trust client-supplied forwarding headers.
     peer=hashlib.sha256(self.client_address[0].encode()).hexdigest()
     with db(write=True) as c:result=bot_link.create(c,peer,remember=remember,label=subscriptions.device_label(self.headers.get('User-Agent')),replace_hash=subscriptions.digest(token) if subscriptions.valid(token) else None,browser=browser)
     if not result:return self.respond({'error':'连接请求过多，请稍后重试。'},status=429)
     result['url']='https://t.me/'+bot_username()+'?start=link_'+result['request']
     try:
      import qrcode
      qr=qrcode.QRCode(border=4);qr.add_data(result['url']);qr.make(fit=True);result['qr']=[[int(x) for x in row] for row in qr.get_matrix()]
     except ImportError:pass
     return self.respond(result)
    if action=='cancel':
     with db(write=True) as c:state=bot_link.cancel(c,obj.get('request'),obj.get('proof'))
     return self.respond({'ok':True,'state':state})
    if action=='status':
     # Pending checks use a read transaction; only approved requests acquire
     # the writer gate, so polling users cannot starve inventory.
     key=obj.get('request');proof=obj.get('proof')
     if not bot_link.key_valid(key) or not subscriptions.valid(proof):return self.respond({'state':'expired'})
     with db() as c:row=c.execute('SELECT approved,proof_hash FROM bot_links WHERE hash=? AND expires>?',(subscriptions.digest(key),int(time.time()))).fetchone()
     if not row or not bot_link.hmac.compare_digest(row['proof_hash'],subscriptions.digest(proof)):return self.respond({'state':'expired'})
     if not row['approved']:return self.respond({'state':'pending'})
     with db(write=True,priority=True) as c:
      if not bot_identity_ready(c):return self.respond({'error':'正在核对机器人身份，请稍后重试。'},status=503)
      result=bot_link.claim(c,key,proof,chat_allowed)
     token=result.pop('token',None)
     cookie=None
     if token:cookie=self.session_cookie(token,result.pop('remember',True),result['expires_in'])
     return self.respond(result,cookie=cookie)
    return self.respond({'error':'未知操作。'},status=400)
   if path=='/api/session':
    if not TOKEN:return self.respond({'error':'Telegram 尚未配置。'},status=503)
    remember=obj.get('remember',True);proof=obj.get('proof')
    if type(remember) is not bool:raise ValueError('连接设置无效。')
    token,_=self.session_token()
    peer=hashlib.sha256(self.client_address[0].encode()).hexdigest()
    now=int(time.time())
    with db(write=True) as c:
     if not bot_identity_ready(c):return self.respond({'error':'正在验证机器人身份。'},status=503)
     if not subscriptions.pair_permitted(c,peer,now):return self.respond({'error':'错误尝试过多，请稍后重试。'},status=429)
     result=subscriptions.exchange(c,obj.get('code'),now=now,remember=remember,label=subscriptions.device_label(self.headers.get('User-Agent')),proof=proof,replace_hash=subscriptions.digest(token) if subscriptions.valid(token) else None,allowed=chat_allowed,browser=browser)
     if not result:subscriptions.record_pair_failure(c,peer,now)
    if not result:return self.respond({'error':'配对码无效、已过期或已使用。'},status=401)
    if result['state']=='limit':return self.respond({'error':'已达到设备上限，请在 Telegram 设备管理中退出一个设备。'},status=409)
    token=result.pop('token')
    return self.respond(result,cookie=self.session_cookie(token,result.pop('remember'),result['expires_in']))
   token,legacy=self.session_token()
   if legacy and not self.secure_pairing():return self.respond({'error':'请通过 HTTPS 恢复连接。'},status=403)
   with db() as c:
    info=subscriptions.session_info(c,token)
    service=bot_service(c)
    identity_ready=bot_identity_ready(c)
   chat=info['chat'] if info else None
   if info and not identity_ready and TOKEN:
    return self.respond({'error':'正在核对机器人身份，连接暂时无法验证。'},status=503)
   if chat is None or not chat_allowed(chat):
    # A stale request from another tab must not clear a newer login cookie.
    if action in ('session','touch'):return self.respond({'state':'expired' if token else 'disconnected','service':service,'enabled':bool(TOKEN)})
    return self.respond({'error':'请重新绑定 Telegram。'},status=401)
   expected=obj.get('expected_device')
   if expected is not None and expected!=info['device']:
    return self.respond({'error':'账号或设备已切换，请刷新后重试。'},status=409)
   renewal=None
   active=action=='touch' or action=='session' and obj.get('active') is True or action not in ('list','session','devices')
   needs_binding=bool(browser and not info.get('browser_key'))
   due=bool(active and int(time.time())-(info['used'] or 0)>=subscriptions.TOUCH_INTERVAL)
   if legacy or needs_binding or due:
    with db(write=True) as c:
     if needs_binding:subscriptions.associate_browser(c,token,browser)
     if legacy or due:renewal=subscriptions.renew(c,token,force_cookie=legacy)
   cookie=self.session_cookie(token,renewal['remember'],renewal['expires_in']) if renewal else None
   if action in ('session','touch'):
    with db() as c:
     info=subscriptions.session_info(c,token)
     if not info:return self.respond({'state':'expired','service':service})
     return self.respond({'state':'connected','service':service,'delivery':subscriptions.notification_state(c,chat),'remember':bool(info['remember']),'expires_at':info['expires'],'device':info['device'],'username':bot_username()},cookie=cookie)
   if action=='list':
    with db() as c:return self.respond(subscriptions.list_for(c,chat),cookie=cookie)
   if action=='devices':
    with db() as c:return self.respond({'devices':subscriptions.devices(c,chat,info['hash'])},cookie=cookie)
   if action=='revoke_device':
    with db(write=True) as c:
     current=obj.get('id')==info['device']
     if not subscriptions.revoke_device(c,chat,obj.get('id')):raise ValueError('设备不存在或已退出。')
     rows=subscriptions.devices(c,chat,info['hash'])
    return self.respond({'devices':rows,'signed_out':current},cookie=self.session_cookie(clear=True) if current else cookie)
   if action=='logout_all':
    with db(write=True) as c:subscriptions.revoke(c,chat)
    return self.respond({'ok':True},cookie=self.session_cookie(clear=True))
   if action in ('favorite','unfavorite','merge_favorites'):
    with db(write=True) as c:
     subscriptions.set_favorites(c,chat,obj.get('items') if action=='merge_favorites' else [obj.get('product')],action=='unfavorite')
     result={'favorites':subscriptions.favorites(c,chat)}
    return self.respond(result,cookie=cookie)
   if action=='logout':
    with db(write=True) as c:
     c.execute('DELETE FROM web_sessions WHERE hash=? AND chat=?',(subscriptions.digest(token),chat))
     c.execute('DELETE FROM web_session_meta WHERE hash=?',(subscriptions.digest(token),))
    return self.respond({'ok':True},cookie=self.session_cookie(clear=True))
   if action in ('preview','save'):
    rule=subscriptions.parse_fields(obj.get('filters'),merchant)
    if action=='preview':
     rows=products()
     with db() as c:return self.respond(subscriptions.preview(c,rows,rule),cookie=cookie)
    with db(write=True) as c:subscriptions.save_rule(c,chat,rule,obj)
   elif action in ('toggle','remove'):
    rid=subscriptions.rule_id(obj)
    with db(write=True) as c:
     if action=='toggle':
      if type(obj.get('enabled')) is not bool:raise ValueError('启停状态无效。')
      count=c.execute('UPDATE rules SET enabled=? WHERE id=? AND chat=?',(int(obj['enabled']),rid,chat)).rowcount
     else:count=c.execute('DELETE FROM rules WHERE id=? AND chat=?',(rid,chat)).rowcount
     if not count:raise ValueError('未找到该订阅。')
   elif action in ('follow','unfollow'):
    key=obj.get('product')
    if not isinstance(key,str) or not 0<len(key)<=500:raise ValueError('商品标识无效。')
    with db(write=True) as c:
     key=contract.resolve_alias(c,key)
     if action=='follow':
      if key.split(':',1)[0] in registry.RETIRED:raise ValueError('该商家已停止监控。')
      if not c.execute('SELECT 1 FROM products WHERE id=?',(key,)).fetchone():raise ValueError('商品不存在。')
      if c.execute('SELECT COUNT(*) FROM subs WHERE chat=?',(chat,)).fetchone()[0]>=1000:raise ValueError('单品订阅最多 1000 条。')
      c.execute('INSERT OR IGNORE INTO subs VALUES(?,?)',(chat,key))
     else:c.execute('DELETE FROM subs WHERE chat=? AND product=?',(chat,key))
   elif action=='test':
    if not TOKEN:return self.respond({'error':'Telegram 尚未配置。'},status=503)
    with db(write=True) as c:allowed=subscriptions.reserve_test(c,chat)
    if not allowed:return self.respond({'error':'测试通知间隔至少 60 秒。'},status=429)
    try:
     started=time.monotonic();result=send(chat,'VPS Radar · 测试通知\n这是你主动发起的测试，不是实际补货。')
     if not isinstance(result,dict) or type(result.get('message_id')) is not int or result.get('chat',{}).get('id')!=chat:raise ValueError('unconfirmed Telegram response')
     latency_ms=round((time.monotonic()-started)*1000)
    except Exception as exc:
     if isinstance(exc,TelegramError) and exc.code in (400,403,404):
      with db(write=True) as c:subscriptions.delivery(c,chat,'unreachable')
     return self.respond({'error':'Telegram 投递未确认，请检查机器人配置。'},status=502,cookie=cookie)
    with db(write=True) as c:subscriptions.delivery(c,chat,'ok')
    return self.respond({'ok':True,'transport_ms':latency_ms,'mode':'test_transport_only'},cookie=cookie)
   else:raise ValueError('未知操作。')
   with db() as c:return self.respond(subscriptions.list_for(c,chat),cookie=cookie)
  except (ValueError,TypeError,UnicodeError) as e:return self.respond({'error':str(e)[:180]},status=400)
  except sqlite3.OperationalError as ex:
   if 'locked' in str(ex).lower() or 'busy' in str(ex).lower():return self.respond({'error':'数据库繁忙，请稍后重试。'},status=503)
   raise
  except (TimeoutError,OSError):return self.respond({'error':'请求超时，请重试。'},status=408)
 def do_GET(self):
  path=urllib.parse.urlsplit(self.path).path
  if path=='/favicon.ico':
   # Legacy browser probe; the HTML uses the immutable PNG URL.
   asset=web_assets.bundle(ROOT/'web').assets['logo.png']
   return self.respond(asset.body,asset.content_type,cache='no-store')
  if path.startswith('/assets/') and path not in ('/assets/brand','/assets/flag'):
   asset,versioned=web_assets.bundle(ROOT/'web').resolve(path)
   if asset is None:return self.respond({'error':'静态资源已变更或不存在，请重新加载页面。'},status=404)
   return self.respond(asset.body,asset.content_type,cache=web_assets.IMMUTABLE_CACHE if versioned else 'no-store')
  if path in ('/assets/brand','/assets/flag'):
   key=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('id',[''])[0]
   data=brand_assets.icon('brands' if path=='/assets/brand' else 'flags',key)
   if data is None:return self.send_error(404)
   return self.respond(data,'image/png',cache='public, max-age=86400')
  if path=='/api/telegram':
   with db() as c:
    ready=bool(TOKEN) and bot_identity_ready(c) and self.secure_pairing()
    return self.respond({'enabled':bool(TOKEN),'connect':bool(bot_username()) and ready,'pair':ready,'username':bot_username(),'service':bot_service(c),'secure':self.secure_pairing()})
  if path=='/api/product':
   key=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('id',[''])[0]
   if not 0<len(key)<=500:return self.respond({'error':'套餐不存在。'},status=404)
   with db() as c:
    key=contract.resolve_alias(c,key)
    row=c.execute('SELECT payload FROM products WHERE id=?',(key,)).fetchone()
   if not row:return self.respond({'error':'套餐不存在。'},status=404)
   p=catalog_display.decorate(json.loads(row['payload']));m=p.get('merchant','')
   if m in registry.RETIRED:return self.respond({'error':'套餐已停止监控。'},status=404)
   current=next((r for r in ENGINE.products(merchant=m) if r['id']==key),None)
   if current:p=catalog_display.decorate(current)
   return self.respond({'id':key,'name':p.get('name',''),'merchant_name':registry.REGISTRY.get(m,{}).get('name',m),'display':p['display'],'normalized':contract.normalized_product(p)})
  if path=='/api/subscription-options':
   return self.respond({'merchants':[{'id':k,'name':v['name']} for k,v in registry.REGISTRY.items()],'regions':[{'id':k,'name':v[1]} for k,v in catalog_display.LOCATIONS.items()]+[{'id':'EU','name':'欧洲'},{'id':'OTHER','name':'其他地区'}],'routes':[x[0] for x in catalog_display.NETWORKS]})
  if path=='/api/brand-assets':return self.respond(brand_assets.manifest(),cache='public, max-age=3600')
  if path in web_assets.PAGES:
   return self.respond(web_assets.bundle(ROOT/'web').pages[path],'text/html; charset=utf-8')
  if path=='/api/dashboard':
   compact=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('view',[''])[0]=='compact'
   if compact and self.headers.get('X-Radar-Snapshot')=='1':
    raw=DASHBOARD_SNAPSHOT.get()
    if raw is not None:return self.respond(raw)
   try:data=DASHBOARD_CACHE.get((DB,ENGINE,compact),lambda:dashboard_result(compact))
   except DashboardBusy:return self.respond({'error':'库存正在更新，请稍后重试。'},status=503)
   except sqlite3.OperationalError:return self.respond({'error':'数据库暂时繁忙，请稍后重试。'},status=503)
   return self.respond(data)
  if path in ('/api/products','/api/summary'):
   now=rt.now_s();rows=products(now,include_normalized=path=='/api/products')
   for r in rows:r['subscribe_url']='https://t.me/'+BOT+'?start=sub_'+token_for(r['id']) if BOT and re.fullmatch(r'[A-Za-z0-9_]+',BOT) else ''
   if path=='/api/summary':
    health=dict(ENGINE.status(rows,now=now),delivery=delivery_status(),database=WRITE_GATE.stats(),clock=ENGINE.clock_status(now))
    result={'version':VERSION,'health':health,'coverage':registry.coverage(rows,health['sources'],ENGINE.config),'as_of':now,'time_contract':rt.contract()}
    return self.respond(result)
   return self.respond(rows)
  if path=='/api/diagnostics':
   now=rt.now_s();rows=products(now);health=ENGINE.status(rows,now=now);cov=registry.coverage(rows,health['sources'],ENGINE.config)
   # Only the configured public adapters; no custom URL, environment dump or
   # Telegram/user data is exported. Details are limited to known source names.
   prefixes=policy.PUBLIC_HEALTH_PREFIXES
   def safe_check(h):
    return {k:h.get(k) for k in ('name','status','last_success','last_success_at','reported_at','last_transport_ok_at','interval_s','mode','schedule','schedule_scope','failures','detail')}
   checks=[safe_check(h) for h in health['sources'] if h['name'].split('.')[0] in prefixes]
   return self.respond({'version':VERSION,'server_time':now,'time_contract':rt.contract(),'coverage':{k:v for k,v in cov.items() if k!='merchants'},'sources':checks,'inventory_states':health['inventory_states'],'product_gaps':product_gaps(rows,ENGINE,checks,now),'runtime':dict(ENGINE.diagnostics(),settings=policy.public_settings(),database=WRITE_GATE.stats(),clock=ENGINE.clock_status(now),dashboard=DASHBOARD_CACHE.stats()),'merchants':[{k:m[k] for k in ('id','name','products','fresh','fast_fresh','direct_fresh','monitor_state','sources','catalog_only','check_failed','stale','in_stock','out_of_stock','fallback_out','operation_state','inventory_coverage','last_stock_checked_at')} for m in cov['merchants']]})
  if path=='/api/status':return self.respond(dict(ENGINE.status(),delivery=delivery_status(),database=WRITE_GATE.stats(),clock=ENGINE.clock_status()))
  if path=='/api/merchants':
   now=rt.now_s();rows=products(now);return self.respond(registry.coverage(rows,ENGINE.status(rows,now=now)['sources'],ENGINE.config))
  if path=='/api/history':
   key=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('id',[''])[0]
   with db() as c:
    key=contract.resolve_alias(c,key)
    if not c.execute('SELECT 1 FROM products WHERE id=?',(key,)).fetchone():return self.send_error(404)
    return self.respond(features.history(c,key))
  if path=='/api/contract':return self.respond(contract.public_contract())
  if path=='/api/version':return self.respond({'version':VERSION,'contract_version':contract.VERSION,'database_version':radar_db.SCHEMA_VERSION})
  if path=='/healthz':return self.respond({'ok':True})
  if path=='/readyz':
   health=ENGINE.status();data=json.dumps({'ready':health['fresh']>0,'fresh_products':health['fresh'],'total':health['total']}).encode()
   self.send_response(200 if health['fresh'] else 503);self.send_header('Content-Type','application/json');self.send_header('Cache-Control',web_assets.NO_CACHE);self.send_header('CDN-Cache-Control','no-store');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
  if path=='/api/activity':return self.respond(recent_activity())
  if path=='/api/events':
   with db() as c: return self.respond([dict(r) for r in c.execute('SELECT * FROM events ORDER BY id DESC LIMIT 100')])
  if path=='/api/export.csv':
   rows=products(include_normalized=True);f=io.StringIO();w=csv.DictWriter(f,fieldnames=sorted({k for r in rows for k in r}));w.writeheader()
   for r in rows:w.writerow({k:("'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v) for k,v in r.items()})
   return self.respond(('\ufeff'+f.getvalue()).encode(),'text/csv; charset=utf-8')
  self.send_error(404)

if __name__=='__main__':
 handler=logging.StreamHandler();handler.setFormatter(rt.BeijingFormatter('%(asctime)s %(levelname)s %(name)s: %(message)s'));logging.basicConfig(level=logging.INFO,handlers=[handler])
 init();ENGINE.start()
 threading.Thread(target=dashboard_snapshot_loop,daemon=True,name='dashboard-snapshot').start()
 if TOKEN:
  threading.Thread(target=bot_loop,daemon=True).start();threading.Thread(target=outbox_loop,daemon=True).start()
 ThreadingHTTPServer(('0.0.0.0',PORT),Handler).serve_forever()
