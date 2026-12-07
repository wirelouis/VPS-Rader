#!/usr/bin/env python3
"""Operator-triggered Telegram transport/outbox acceptance using an isolated database.
Without --send-test it only calls getMe. A real message is explicitly labelled TEST.
"""
import argparse,json,os,pathlib,sys,tempfile,time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app


def verify(chat=None, send_test=False):
    report={'mode':'telegram_outbox' if send_test else 'telegram_authentication','started_at':int(time.time()),'passed':False,'message_sent':False}
    old_db,old_engine,original_send=app.DB,app.ENGINE,app.send
    try:
        if not app.TOKEN:raise ValueError('missing configured TG_BOT_TOKEN')
        if send_test and (type(chat) is not int or chat<=0 or not app.chat_allowed(chat)):raise ValueError('provide an allowed private chat ID')
        me=app.tg('getMe',{})
        if not isinstance(me,dict) or me.get('is_bot') is not True or type(me.get('id')) is not int:raise ValueError('invalid Telegram getMe response')
        report['authenticated']=True
        if not send_test:
            report['passed']=True;return report
        # The isolated test cannot change a user's actual catalogue, subscriptions or pending alerts.
        with tempfile.TemporaryDirectory(prefix='radar-telegram-test-') as d:
            app.DB=os.path.join(d,'isolated.db');app.init();e=app.ENGINE
            e.config={'bindings':{},'disabled_merchants':[]};e.risky=set()
            key='dmit:acceptance:synthetic';item=dict(id=key,merchant='dmit',pid='',name='Synthetic delivery test / 非真实商品',price='',specs='',region='',traffic='',kind='unclassified',url='',source='local acceptance',note='Isolated synthetic event')
            now=int(time.time());app.add_sub(chat,key)
            with app.db() as c:
                e.ingest(c,'stockping',item,key,'out',now-2,now)
                e.ingest(c,'stockping',item,key,'in',now-1,now)
                queued=c.execute('SELECT count(*) FROM outbox WHERE sent=0 AND chat=?',(chat,)).fetchone()[0]
            if queued!=1:raise ValueError('synthetic restock did not queue exactly one notification')
            sent=[];started=time.monotonic()
            def test_send(cid,message,buttons=None):
                if cid!=chat or sent:raise ValueError('unexpected acceptance recipient or duplicate')
                response=original_send(cid,'VPS Radar · 端到端测试\n这是一条隔离环境的模拟库存事件，并非真实补货。\n请忽略，不需要购买或回复。')
                if not isinstance(response,dict) or type(response.get('message_id')) is not int or response.get('chat',{}).get('id')!=chat:
                    raise ValueError('Telegram sendMessage did not confirm recipient/message')
                sent.append(response['message_id']);return response
            app.send=test_send
            app.outbox_once()
            with app.db() as c:status=c.execute('SELECT delivery_state FROM outbox').fetchone()[0]
            report.update(queue_created=queued,delivery_state=status,message_sent=bool(sent),transport_seconds=round(time.monotonic()-started,3),latency=app.delivery_status()['latency'])
            if status!='delivered' or len(sent)!=1:raise ValueError('outbox delivery was not confirmed')
            report['message_id']=sent[0];report['passed']=True
    except Exception as exc:
        # Do not log exception strings, URLs, token or chat ID.
        report['error']=type(exc).__name__;report['telegram_http_code']=exc.code if isinstance(exc,app.TelegramError) else None
    finally:
        app.DB=old_db;app.ENGINE=old_engine;app.send=original_send;report['finished_at']=int(time.time())
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--send-test',action='store_true');p.add_argument('--chat-id',type=int);p.add_argument('--report',type=pathlib.Path);a=p.parse_args()
    if a.send_test!=(a.chat_id is not None):p.error('--send-test and --chat-id must be supplied together')
    report=verify(a.chat_id,a.send_test)
    if a.report:
        a.report.parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(a.report,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,'w') as f:json.dump(report,f,ensure_ascii=False,indent=2);f.write('\n')
    print(json.dumps(report,ensure_ascii=False,indent=2));return 0 if report['passed'] else 1
if __name__=='__main__':raise SystemExit(main())
