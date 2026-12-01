"""Approved catalog, with filtering and ranking before keyset pagination."""
import json

import booking
import pagination
import photos
import catalog_options
from publications import PUBLIC_FIELDS

TOPICS={'unknown',*catalog_options.TOPICS}


def choices(value, allowed, exclusive):
    if not isinstance(value,str) or len(value)>200:
        raise ValueError('Проверьте предпочтения подбора.')
    values=sorted(set(value.split(',')))
    if not values or any(part not in allowed for part in values) or (exclusive in values and len(values)>1):
        raise ValueError('Проверьте предпочтения подбора.')
    return values


def listing(db,params):
    if set(params)-{'limit','cursor','id','topic','topics','budget','gender','time','age','style'} or ('topic' in params and 'topics' in params):
        raise ValueError('Неизвестный параметр подбора.')
    if not db.in_transaction:db.execute('BEGIN')
    size=pagination.limit(params)
    topics=choices(params.get('topics',params.get('topic','unknown')),TOPICS,'unknown')
    periods=choices(params.get('time','any'),{'any',*catalog_options.TIME_RANGES},'any')
    gender=params.get('gender','any');age=params.get('age','any');budget=params.get('budget','30000')
    if (gender not in ('any','female','male') or age not in ('any',*catalog_options.AGE_RANGES)
            or params.get('style','any') not in ('any','gentle','structured') or not isinstance(budget,str) or not budget.isascii()
            or not budget.isdecimal() or len(budget)>5 or not 1<=int(budget)<=30000):
        raise ValueError('Проверьте предпочтения подбора.')
    ident=params.get('id')
    if ident is not None and (not ident.isascii() or not ident.isalnum() or len(ident)>50 or set(params)!={'id'}):
        raise ValueError('Выберите одного специалиста без параметров страницы.')
    expected=pagination.scope([size,topics,int(budget),gender,periods,age])
    cursor=pagination.decode(params['cursor'],expected) if 'cursor' in params else None
    high=cursor['high'] if cursor else db.execute('SELECT coalesce(max(rowid),0) FROM profiles').fetchone()[0]
    version=list(db.execute("SELECT coalesce(sum(coalesce(json_extract(data,'$.revision'),0)),0),count(*) FROM profiles WHERE rowid<=?",(high,)).fetchone())
    if cursor and version!=cursor['version']:
        raise booking.Conflict('Анкеты изменились. Обновите подбор перед загрузкой следующей страницы.')
    bindings={'high':high,'stamp':booking.now(),'topics':json.dumps([] if 'unknown' in topics else topics),
              'gender':gender,'budget':int(budget),'size':size+1}
    slot_time="(cast(strftime('%H',s.start_at,'+3 hours') AS integer)*60+cast(strftime('%M',s.start_at,'+3 hours') AS integer))"
    time_clause='1=1' if 'any' in periods else '('+' OR '.join(
        f'({slot_time}>={catalog_options.TIME_RANGES[period][0]} AND {slot_time}<{catalog_options.TIME_RANGES[period][1]})' for period in periods)+')'
    age_clause='1=1'
    if age!='any':
        bindings['min_age'],bindings['max_age']=catalog_options.AGE_RANGES[age]
        age_clause="json_type(pub.data,'$.age')='integer' AND json_extract(pub.data,'$.age') BETWEEN :min_age AND :max_age"
    active=booking.active_clause('b').replace('?',':stamp')
    eligible="""WITH eligible AS (
        SELECT p.rowid position,p.id,pub.data presentation,
               json_extract(pub.data,'$.price') price,
               0 score,
               coalesce(settings.auto_approve,0) auto_approve
        FROM profiles p JOIN profile_publications pub ON pub.profile_id=p.id
        LEFT JOIN booking_settings settings ON settings.profile_id=p.id
        LEFT JOIN account_states state ON state.role='psychologist' AND state.account_id=json_extract(p.data,'$.owner_id')
        WHERE p.rowid<=:high AND coalesce(json_extract(p.data,'$.hidden'),0)=0
          AND coalesce(json_extract(p.data,'$.deleted'),0)=0 AND coalesce(state.status,'active')='active'
          AND json_extract(pub.data,'$.price')<=:budget
          AND (:gender='any' OR json_extract(pub.data,'$.gender')=:gender)
          AND NOT EXISTS(SELECT 1 FROM json_each(:topics) requested WHERE NOT EXISTS(
              SELECT 1 FROM json_each(pub.data,'$.topics') offered WHERE offered.value=requested.value))
          AND ("""+age_clause+""")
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
