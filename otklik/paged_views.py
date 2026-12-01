"""Private meeting pages, one-meeting lookup and small calendar projections."""
from datetime import timedelta

import access
import booking
import pagination
from timestamps import instant

JOIN='FROM appointments a JOIN profiles p ON p.id=a.profile_id JOIN clients c ON c.id=a.client_id '
STATES={'all','unreported','reported','agreed','disputed','resolved'}


class Missing(ValueError):
    pass


def owner(role,actor):
    if role=='client':return 'a.client_id=?',[actor]
    if role=='psychologist':return "json_extract(p.data,'$.owner_id')=?",[actor]
    if role=='admin':return '1=1',[]
    raise ValueError('Неизвестная роль.')


def identifier(value):
    if not isinstance(value,str) or not value.isascii() or not value.isalnum() or len(value)>50:
        raise ValueError('Выберите встречу.')
    return value


def listing(db,role,actor,params):
    if not db.in_transaction:db.execute('BEGIN')
    if role!='admin':access.ensure_active(db,role,actor)
    allowed={'limit','cursor','id','view','from','to','outcome'}
    if set(params)-allowed:raise ValueError('Неизвестный параметр списка встреч.')
    condition,args=owner(role,actor)
    view=params.get('view','list')
    if view not in ('list','calendar','next','schedule'):raise ValueError('Выберите представление встреч.')
    if view in ('calendar','schedule'):
        if role=='admin' or set(params)-{'view','from','to'}:raise ValueError('Проверьте параметры календаря.')
        return calendar(db,role,condition,args,params,view)
    if view=='next':
        if set(params)!={'view'}:raise ValueError('Проверьте параметры ближайшей встречи.')
        stamp=booking.now()
        row=db.execute('SELECT a.id '+JOIN+'WHERE '+condition+' AND a.start_at>? AND '+booking.active_clause()+
                       ' ORDER BY a.start_at,a.id LIMIT 1',(*args,stamp,stamp,stamp)).fetchone()
        return {'appointments':booking.listings(db,role,actor,[row[0]]) if row else [],'next_cursor':None}
    if 'from' in params or 'to' in params:raise ValueError('Для периода используйте календарь.')
    if 'id' in params:
        if set(params)-{'id'}:raise ValueError('Выберите одну встречу без параметров страницы.')
        ident=identifier(params['id'])
        if not db.execute('SELECT 1 '+JOIN+'WHERE '+condition+' AND a.id=?',(*args,ident)).fetchone():
            raise Missing('Встреча недоступна.')
        return {'appointments':booking.listings(db,role,actor,[ident]),'next_cursor':None}
    size=pagination.limit(params)
    outcome=params.get('outcome','all')
    if outcome not in STATES or ('outcome' in params and role!='admin'):raise ValueError('Проверьте фильтр результата.')
    expected=pagination.scope([role,actor,size,outcome])
    cursor=pagination.decode(params['cursor'],expected) if 'cursor' in params else None
    high=cursor['high'] if cursor else db.execute('SELECT coalesce(max(a.rowid),0) '+JOIN+'WHERE '+condition,args).fetchone()[0]
    where=condition+' AND a.rowid<=?';values=[*args,high]
    version=list(db.execute('SELECT coalesce(sum(a.revision),0),coalesce(sum(o.revision),0) '+JOIN+
                           'LEFT JOIN appointment_outcomes o ON o.appointment_id=a.id WHERE '+where,values).fetchone())
    if cursor and version!=cursor['version']:
        raise booking.Conflict('Встречи изменились. Обновите список перед загрузкой следующей страницы.')
    if outcome!='all':
        where+=" AND coalesce((SELECT state FROM appointment_outcomes o WHERE o.appointment_id=a.id),'unreported')=?"
        values.append(outcome)
    if cursor:
        last=cursor['last']
        if len(last)!=2 or not isinstance(last[0],str) or len(last[0])>40:
            raise ValueError('Страница недействительна. Обновите список.')
        instant(last[0]);identifier(last[1])
        where+=' AND (a.start_at<? OR (a.start_at=? AND a.id<?))';values.extend((last[0],last[0],last[1]))
    rows=db.execute('SELECT a.id,a.start_at '+JOIN+'WHERE '+where+' ORDER BY a.start_at DESC,a.id DESC LIMIT ?',(*values,size+1)).fetchall()
    items=rows[:size]
    following=pagination.encode({'scope':expected,'high':high,'version':version,'last':[items[-1]['start_at'],items[-1]['id']]}) if len(rows)>size else None
    return {'appointments':booking.listings(db,role,actor,[row['id'] for row in items]),'next_cursor':following}


def calendar(db,role,condition,args,params,view):
    stamp=booking.now()
    if view=='schedule':
        if role!='psychologist' or set(params)!={'view'}:raise ValueError('Проверьте параметры расписания.')
        # Only future slots currently in the editable schedule are needed, not its full history.
        period=' AND (a.slot_id IN (SELECT id FROM slots WHERE active=1 AND start_at>?) OR x.slot_id IN (SELECT id FROM slots WHERE active=1 AND start_at>?))'
        times=[stamp,stamp]
    else:
        try:
            start,end=instant(params['from']),instant(params['to'])
            if not timedelta(0)<end-start<=timedelta(days=42):raise ValueError()
        except (KeyError,ValueError,TypeError):
            raise ValueError('Период календаря должен составлять от одного момента до 42 дней.') from None
        period=' AND ((a.start_at>=? AND a.start_at<?) OR (x.start_at>=? AND x.start_at<?))'
        times=[start.isoformat(),end.isoformat(),start.isoformat(),end.isoformat()]
    rows=db.execute('SELECT a.id,a.profile_id,a.start_at,a.end_at,a.psychologist_name,a.status,c.name client_name,'
                    'x.id change_id,x.start_at change_start,x.end_at change_end,x.offered_by,x.expires_at '
                    +JOIN+"LEFT JOIN appointment_changes x ON x.appointment_id=a.id AND x.status='pending' AND x.expires_at>? AND x.start_at>? AND a.start_at>? "
                    'WHERE '+condition+' AND '+booking.active_clause()+period+' ORDER BY a.start_at,a.id',
                    (stamp,stamp,stamp,*args,stamp,stamp,*times)).fetchall()
    result=[]
    for row in rows:
        item={key:row[key] for key in ('id','profile_id','start_at','end_at','psychologist_name','status','client_name')}
        item['change']={'id':row['change_id'],'start_at':row['change_start'],'end_at':row['change_end'],
                        'offered_by':row['offered_by'],'expires_at':row['expires_at']} if row['change_id'] else None
        result.append(item)
    return {'appointments':result,'next_cursor':None}
