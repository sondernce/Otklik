"""Approved catalog, with filtering and ranking before keyset pagination."""
import json

import booking
import pagination
import photos
from publications import PUBLIC_FIELDS

TOPICS={'unknown','anxiety','relationships','self','burnout'}


def listing(db,params):
    if set(params)-{'limit','cursor','id','topic','budget','gender','time','style'}:
        raise ValueError('Неизвестный параметр подбора.')
    if not db.in_transaction:db.execute('BEGIN')
    size=pagination.limit(params)
    topic=params.get('topic','unknown');gender=params.get('gender','any')
    time=params.get('time','any');style=params.get('style','any');budget=params.get('budget','30000')
    if (topic not in TOPICS or gender not in ('any','female','male') or time not in ('any','day','evening')
            or style not in ('any','gentle','structured') or not isinstance(budget,str) or not budget.isascii()
            or not budget.isdecimal() or len(budget)>5 or not 1<=int(budget)<=30000):
        raise ValueError('Проверьте предпочтения подбора.')
    ident=params.get('id')
    if ident is not None and (not ident.isascii() or not ident.isalnum() or len(ident)>50 or set(params)!={'id'}):
        raise ValueError('Выберите одного специалиста без параметров страницы.')
    expected=pagination.scope([size,topic,int(budget),gender,time,style])
    cursor=pagination.decode(params['cursor'],expected) if 'cursor' in params else None
    high=cursor['high'] if cursor else db.execute('SELECT coalesce(max(rowid),0) FROM profiles').fetchone()[0]
    version=list(db.execute("SELECT coalesce(sum(coalesce(json_extract(data,'$.revision'),0)),0),count(*) FROM profiles WHERE rowid<=?",(high,)).fetchone())
    if cursor and version!=cursor['version']:
        raise booking.Conflict('Анкеты изменились. Обновите подбор перед загрузкой следующей страницы.')
    bindings={'high':high,'stamp':booking.now(),'topic':topic,'gender':gender,'budget':int(budget),'style':style,'size':size+1}
    slot_time="strftime('%H:%M',s.start_at,'+3 hours')"
    time_clause={'any':'1=1','day':slot_time+" BETWEEN '12:00' AND '17:00'",'evening':slot_time+" BETWEEN '18:00' AND '21:00'"}[time]
    active=booking.active_clause('b').replace('?',':stamp')
    eligible="""WITH eligible AS (
        SELECT p.rowid position,p.id,pub.data presentation,
               json_extract(pub.data,'$.price') price,
               CASE WHEN json_extract(pub.data,'$.style')=:style THEN 1 ELSE 0 END score,
               coalesce(settings.auto_approve,0) auto_approve
        FROM profiles p JOIN profile_publications pub ON pub.profile_id=p.id
        LEFT JOIN booking_settings settings ON settings.profile_id=p.id
        LEFT JOIN account_states state ON state.role='psychologist' AND state.account_id=json_extract(p.data,'$.owner_id')
        WHERE p.rowid<=:high AND coalesce(json_extract(p.data,'$.hidden'),0)=0
          AND coalesce(json_extract(p.data,'$.deleted'),0)=0 AND coalesce(state.status,'active')='active'
          AND json_extract(pub.data,'$.price')<=:budget
          AND (:gender='any' OR json_extract(pub.data,'$.gender')=:gender)
          AND (:topic='unknown' OR EXISTS(SELECT 1 FROM json_each(pub.data,'$.topics') WHERE value=:topic))
          AND EXISTS(SELECT 1 FROM slots s WHERE s.profile_id=p.id AND s.active=1 AND s.start_at>:stamp AND """+time_clause+"""
            AND NOT EXISTS(SELECT 1 FROM appointments b WHERE b.profile_id=s.profile_id
                AND b.start_at<s.end_at AND b.end_at>s.start_at AND """+active+""")
            AND NOT EXISTS(SELECT 1 FROM appointment_changes c JOIN appointments a ON a.id=c.appointment_id
                WHERE a.profile_id=s.profile_id AND a.cancelled=0 AND a.start_at>:stamp
                AND c.status='pending' AND c.expires_at>:stamp AND c.start_at<s.end_at AND c.end_at>s.start_at))
    ) SELECT * FROM eligible WHERE 1=1"""
    if ident is not None:
        eligible+=' AND id=:id';bindings['id']=ident
    if cursor:
        last=cursor['last']
        if (len(last)!=3 or any(type(n) is not int for n in last) or last[0] not in (0,1)
                or not 1<=last[1]<=30000 or not 1<=last[2]<=high):
            raise ValueError('Страница недействительна. Обновите подбор.')
        bindings.update(score=last[0],price=last[1],position=last[2])
        eligible+=' AND (score<:score OR (score=:score AND price>:price) OR (score=:score AND price=:price AND position<:position))'
    rows=db.execute(eligible+' ORDER BY score DESC,price,position DESC LIMIT :size',bindings).fetchall()
    selected=rows[:size]
    records=[]
    for row in selected:
        record={key:value for key,value in json.loads(row['presentation']).items() if key in PUBLIC_FIELDS}
        record.update(slots=booking.available_slots(db,row['id']),auto_approve=bool(row['auto_approve']))
        records.append(photos.present(record, 'public'))
    following=pagination.encode({'scope':expected,'high':high,'version':version,
                                 'last':[selected[-1]['score'],selected[-1]['price'],selected[-1]['position']]}) if len(rows)>size else None
    return {'profiles':records,'next_cursor':following}
