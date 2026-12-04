"""Administrator-only profile pages; authorization is enforced by the route."""
import json
import booking
import pagination
import photos


def listing(db, params, decorate):
    if set(params)-{'limit','cursor','status','q','id'}:
        raise ValueError('Неизвестный параметр списка анкет.')
    if not db.in_transaction:db.execute('BEGIN')
    if 'id' in params:
        if set(params)!={'id'} or not 1<=len(params['id'])<=50:
            raise ValueError('Выберите одну анкету без фильтров.')
        row=db.execute('SELECT data FROM profiles WHERE id=?',(params['id'],)).fetchone()
        return {'profiles':[photos.present(decorate(json.loads(row[0]),db),'admin')] if row else [],'next_cursor':None}
    size=pagination.limit(params)
    status=params.get('status','all');query=params.get('q','').strip().casefold()
    if status not in {'all','draft','pending','approved','rejected','hidden','deleted'} or len(query)>200:
        raise ValueError('Проверьте поиск и статус анкеты.')
    scope=pagination.scope(['admin-profiles',size,status,query])
    cursor=pagination.decode(params['cursor'],scope) if 'cursor' in params else None
    high=cursor['high'] if cursor else db.execute('SELECT coalesce(max(rowid),0) FROM profiles').fetchone()[0]
    version=list(db.execute("SELECT coalesce(sum(coalesce(json_extract(data,'$.revision'),0)),0),count(*) FROM profiles WHERE rowid<=?",(high,)).fetchone())
    if cursor and version!=cursor['version']:
        raise booking.Conflict('Анкеты изменились. Обновите список.')
    if cursor and (len(cursor['last'])!=1 or type(cursor['last'][0]) is not int or not 0<cursor['last'][0]<=high):
        raise ValueError('Страница недействительна. Обновите список.')
    db.create_function('casefold',1,lambda value:str(value or '').casefold())
    where=['p.rowid<=?'];args=[high]
    if cursor:where.append('p.rowid<?');args.append(cursor['last'][0])
    deleted="coalesce(json_extract(p.data,'$.deleted'),0)"
    where.append(deleted+('!=0' if status=='deleted' else '=0'))
    if status=='hidden':where.append("coalesce(json_extract(p.data,'$.hidden'),0)!=0")
    elif status not in ('all','deleted'):
        where.append("coalesce(json_extract(p.data,'$.status'),'pending')=?");args.append(status)
    if query:
        where.append("(instr(casefold(json_extract(p.data,'$.name')),?)>0 OR instr(casefold(coalesce(u.email,json_extract(p.data,'$.email'))),?)>0)")
        args.extend([query,query])
    rows=db.execute("SELECT p.rowid,p.data FROM profiles p LEFT JOIN psychologists u ON u.id=json_extract(p.data,'$.owner_id') WHERE "+' AND '.join(where)+' ORDER BY p.rowid DESC LIMIT ?',(*args,size+1)).fetchall()
    page=rows[:size]
    next_cursor=pagination.encode({'scope':scope,'high':high,'version':version,'last':[page[-1][0]]}) if len(rows)>size else None
    return {'profiles':[photos.present(decorate(json.loads(row[1]),db),'admin') for row in page],'next_cursor':next_cursor}
