"""Repeatable HTTP load checks. Always creates its own database and loopback server."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import http.client
import json
import math
import os
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import access
import booking
import server
from runtime_config import Runtime


def seed(path, clients, profiles, history, messages):
    """Synthetic fixtures bypass password hashing/mail, while retaining DB triggers/constraints."""
    stamp = datetime.now(timezone.utc).replace(second=0,microsecond=0)
    future = (stamp+timedelta(days=3)).isoformat()
    tokens = []
    with booking.connect(path) as db:
        db.execute('INSERT INTO settings VALUES(?,?)',('password','{}'))
        for i in range(clients):
            db.execute('INSERT INTO clients VALUES(?,?,?,?,?)',
                       (f'client{i}',f'client{i}@load.invalid',f'Тестовый клиент {i}','00','unused'))
            tokens.append(access.cookie('client',access.issue(db,'client',f'client{i}')).split(';')[0])
        for i in range(profiles):
            db.execute('INSERT INTO psychologists VALUES(?,?,?,?)',(f'psy{i}',f'psy{i}@load.invalid','00','unused'))
            profile=dict(id=f'profile{i}',owner_id=f'psy{i}',name=f'Тестовый психолог {i}',
                         initials='Т',price=3000,gender='female',experience=5,topics=['anxiety'],
                         style='gentle',approach='КПТ',bio='Описание для нагрузочной проверки.',
                         education='Тестовые сведения',photo='',status='approved',hidden=False,
                         deleted=False,revision=1,history=[],slots=[future])
            db.execute('INSERT INTO profiles VALUES(?,?)',(profile['id'],json.dumps(profile)))
            booking.publish(db,profile)
            booking.sync_slots(db,profile['id'],[future])
            db.execute('UPDATE booking_settings SET auto_approve=1 WHERE profile_id=?',(profile['id'],))
            db.execute('INSERT OR IGNORE INTO booking_settings VALUES(?,1)',(profile['id'],))
        for i in range(history):
            start=stamp-timedelta(days=2,hours=i)
            profile=f'profile{i%profiles}'; slot=f'history-slot{i}'
            db.execute('INSERT INTO slots VALUES(?,?,?,?,0)',(slot,profile,start.isoformat(),(start+timedelta(minutes=50)).isoformat()))
            db.execute('INSERT INTO appointments(id,slot_id,client_id,profile_id,start_at,end_at,price,psychologist_name,status,created_at,request_key) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       (f'history{i}',slot,f'client{i%clients if i%2 else 0}',profile,start.isoformat(),
                        (start+timedelta(minutes=50)).isoformat(),3000,'Тестовый психолог','confirmed',start.isoformat(),f'load-history-{i:08d}'))
        old=(stamp-timedelta(days=1)).isoformat()
        db.executemany('INSERT INTO appointment_messages(appointment_id,sender_role,sender_id,body,request_key,created_at) VALUES(?,?,?,?,?,?)',
                       [('history0','client','client0','Тестовое сообщение',f'load-seed-message-{i:08d}',old) for i in range(messages)])
        admin=access.cookie('admin',access.issue(db,'admin')).split(';')[0]
    return tokens,admin,future


def measure(name, calls, workers):
    started=time.perf_counter()
    with ThreadPoolExecutor(workers) as pool:
        results=list(pool.map(lambda call:call(),calls))
    elapsed=time.perf_counter()-started
    return summarize(name,results,workers,elapsed),results


def summarize(name,results,workers,elapsed):
    values=sorted(item[2]*1000 for item in results)
    return {'scenario':name,'requests':len(results),'workers':workers,'seconds':round(elapsed,3),
            'requests_per_second':round(len(results)/elapsed,1),'status':dict(Counter(str(item[0]) for item in results)),
            'p50_ms':round(statistics.median(values),1),
            'p95_ms':round(values[math.ceil(.95*len(values))-1],1),'max_ms':round(max(values),1)}


def run(args):
    with tempfile.TemporaryDirectory(prefix='otklik-load-') as folder:
        # Never accept a caller-supplied DB or reuse OTKLIK_DB from the environment.
        path=Path(folder)/'load.sqlite3'
        server.DB=path
        os.environ['OTKLIK_DB']=str(path)
        tokens,admin,future=seed(path,args.clients,args.profiles,args.history,args.messages)
        runtime=Runtime(mode='public',origin='https://load.invalid',trusted_proxies=('127.0.0.1',))
        app_server=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler,runtime)
        server.PORT=app_server.server_port
        thread=threading.Thread(target=app_server.serve_forever,daemon=True); thread.start()
        reports=[]
        def request(route,cookie='',data=None,visitor=0):
            started=time.perf_counter()
            conn=http.client.HTTPConnection('127.0.0.1',app_server.server_port,timeout=15)
            headers={'Host':'load.invalid','Origin':runtime.origin,'X-Forwarded-Proto':'https',
                     'X-Forwarded-For':f'203.0.113.{visitor%200+1}','Cookie':cookie}
            if data is not None:headers['Content-Type']='application/json'
            try:
                conn.request('POST' if data is not None else 'GET',route,json.dumps(data) if data is not None else None,headers)
                response=conn.getresponse();body=json.loads(response.read())
                return response.status,body,time.perf_counter()-started
            except (OSError,http.client.HTTPException,ValueError):
                return 0,{},time.perf_counter()-started
            finally:conn.close()
        def checked(name,calls,expected):
            report,results=measure(name,calls,args.workers);reports.append(report)
            if any(item[0] not in expected for item in results):
                raise AssertionError(f'Unexpected HTTP status in {name}: {report["status"]}')
            return results
        try:
            count=min(args.workers,args.profiles-1,(args.clients-1)//2,20)
            payloads=[{'psychologist_id':'profile0','start_at':future,'request_key':f'load-race-{i:08d}'} for i in range(count)]
            raced=checked('same_slot',[lambda i=i:request('/api/client/appointments',tokens[i+1],payloads[i],i) for i in range(count)],{200,409})
            winners=[i for i,item in enumerate(raced) if item[0]==200]
            assert len(winners)==1,'Exactly one booking must win'
            winner=winners[0];ident=raced[winner][1]['appointment']['id']
            retried=checked('booking_retry',[lambda:request('/api/client/appointments',tokens[winner+1],payloads[winner]) for _ in range(count)],{200})
            assert all(item[1]['appointment']['id']==ident for item in retried)
            checked('independent_bookings',[
                lambda i=i:request('/api/client/appointments',tokens[count+i+1],
                                  {'psychologist_id':f'profile{i+1}','start_at':future,'request_key':f'load-independent-{i:08d}'},i)
                for i in range(count)],{200})
            checked('messages',[
                lambda i=i:request('/api/client/messages',tokens[0],
                                  {'appointment_id':'history0','body':'Проверка параллельной отправки','request_key':f'load-new-message-{i:08d}'})
                for i in range(count)],{200})
            message={'appointment_id':'history0','body':'Проверка повтора','request_key':'load-repeated-message'}
            repeated=checked('message_retry',[lambda:request('/api/client/messages',tokens[0],message) for _ in range(count)],{200})
            assert len({item[1]['message']['id'] for item in repeated})==1
            routes=[('catalog','/api/profiles',''),('client_history','/api/client/appointments',tokens[0]),
                    ('admin_history','/api/admin/appointments',admin),
                    ('message_page','/api/client/messages?appointment_id=history0',tokens[0]),
                    ('admin_overview','/api/admin/overview',admin),
                    ('notifications','/api/client/notifications',tokens[0])]
            # Report endpoints separately: aggregate averages would hide a slow history page.
            for name,route,cookie in routes:
                checked(name,[lambda route=route,cookie=cookie:request(route,cookie) for _ in range(max(1,args.requests//len(routes)))],{200})
            mixed=[lambda i=i:request(routes[i%len(routes)][1],routes[i%len(routes)][2]) for i in range(args.requests)]
            checked('mixed_reads',mixed,{200})
            def walk(name,route,key,cookie,expected_count,size=100):
                seen=set();cursor=None;results=[];started=time.perf_counter()
                while True:
                    query={'limit':str(size)}
                    if cursor:query['cursor']=cursor
                    item=request(route+'?'+urlencode(query),cookie);results.append(item)
                    assert item[0]==200,'Page walk must succeed'
                    records=item[1][key]
                    assert len(records)<=size,'Page size must be bounded'
                    for record in records:
                        assert record['id'] not in seen,'A page must not repeat an existing record'
                        seen.add(record['id'])
                    cursor=item[1].get('next_cursor')
                    if not cursor:break
                assert len(seen)==expected_count,'Page walk must include every expected record'
                reports.append(summarize(name,results,1,time.perf_counter()-started))
            walk('history_all_pages','/api/admin/appointments','appointments',admin,args.history+count+1)
            walk('catalog_all_pages','/api/profiles','profiles','',args.profiles-count-1,20)
            with booking.connect(path) as db:
                assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
                assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
                assert db.execute("SELECT count(*) FROM appointments WHERE profile_id='profile0' AND start_at=? AND cancelled=0",(future,)).fetchone()[0]==1
                assert db.execute("SELECT count(*) FROM appointment_messages WHERE request_key='load-repeated-message'").fetchone()[0]==1
                assert db.execute("SELECT count(*) FROM appointment_messages WHERE request_key LIKE 'load-new-message-%'").fetchone()[0]==count
            return {'checked_at':datetime.now(timezone.utc).isoformat(),'python':platform.python_version(),
                    'machine':platform.machine(),'cpu_count':os.cpu_count(),
                    'dataset':{'clients':args.clients,'profiles':args.profiles,'past_appointments':args.history,'messages':args.messages},
                    'database_bytes':path.stat().st_size,'integrity':'ok','scenarios':reports,
                    'scope':'Loopback HTTP with simulated HTTPS proxy; no TLS, external traffic, password hashing or email delivery.'}
        finally:
            app_server.shutdown();app_server.server_close();thread.join()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name,default in [('clients',80),('profiles',30),('history',2000),('messages',5000),('workers',12),('requests',120)]:
        parser.add_argument('--'+name,type=int,default=default)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if not (4<=args.clients<=1000 and 3<=args.profiles<=1000 and 1<=args.history<=50000
            and 0<=args.messages<=100000 and 2<=args.workers<=24 and 6<=args.requests<=10000):
        parser.error('Параметры выходят за пределы безопасного локального набора.')
    try:
        result=run(args)
    except AssertionError as error:
        print('Нагрузочная проверка не прошла: '+str(error),file=sys.stderr)
        return 1
    except (OSError,ValueError):
        print('Нагрузочная проверка не прошла. Проверьте локальный запуск и повторите с меньшим числом запросов.',file=sys.stderr)
        return 1
    text=json.dumps(result,ensure_ascii=False,indent=2)+'\n'
    if args.output:args.output.write_text(text)
    print(text,end='')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
