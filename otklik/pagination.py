"""Bounded, scope-bound keyset cursors. Cursors never authorize access."""
import base64
import hashlib
import json


def limit(params, default=20):
    value=params.get('limit',str(default))
    if not isinstance(value,str) or not value.isascii() or not value.isdecimal() or len(value)>3 or not 1<=int(value)<=100:
        raise ValueError('Размер страницы должен быть от 1 до 100.')
    return int(value)


def scope(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def encode(value):
    return base64.urlsafe_b64encode(json.dumps(value,separators=(',',':')).encode()).decode().rstrip('=')


def decode(value, expected):
    try:
        if not isinstance(value,str) or not 1<=len(value)<=2048 or not all(c.isascii() and (c.isalnum() or c in '-_') for c in value):
            raise ValueError()
        data=json.loads(base64.b64decode(value+'='*((-len(value))%4),altchars=b'-_',validate=True))
        if not isinstance(data,dict) or set(data)!={'scope','high','version','last'} or data['scope']!=expected:
            raise ValueError()
        if type(data['high']) is not int or not 0<=data['high']<=2**63-1 or not isinstance(data['last'],list):
            raise ValueError()
        if not isinstance(data['version'],list) or len(data['version'])!=2 or any(type(n) is not int or not 0<=n<=2**63-1 for n in data['version']):
            raise ValueError()
        return data
    except (ValueError,TypeError,UnicodeError,RecursionError):
        raise ValueError('Страница недействительна. Обновите список.') from None
