"""Otklik HTTP backend. Local by default; public mode requires an HTTPS proxy."""
import hashlib
import hmac
import json
import errno
import os
from pathlib import Path
import secrets
import sqlite3
import time
import sys
import threading
import signal
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer as BaseHTTPServer
from urllib.parse import urlsplit, parse_qs
import booking
import communications
import notifications
import client_profiles
import video_links
import web_assets
import access
import database
import diagnostics
import admin_monitor
import email_access
import registration
import catalog_options
import accounts
import outcomes
import catalog
import paged_views
import photos
from runtime_config import Runtime

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get('OTKLIK_DB', ROOT / '.local' / 'otklik.sqlite3'))
PORT = 4173
TOPICS = set(catalog_options.TOPICS)


def connection():
    return booking.connect(DB)


def has_admin():
    with connection() as db:
        return db.execute("SELECT 1 FROM settings WHERE key='password'").fetchone() is not None


def password_hash(password, salt):
    return access.password_hash(password,salt)


def validate(data, previous_photo=None):
    def text(key, minimum, maximum):
        value = data.get(key)
        if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
            raise ValueError(f'Проверьте поле «{key}» (от {minimum} до {maximum} символов).')
        return value.strip()
    p = {k: text(k, a, b) for k, a, b in [('name', 2, 100), ('bio', 20, 1500), ('approach', 3, 150), ('education', 5, 2000)]}
    if data.get('gender') not in {'female', 'male'} or data.get('style') not in {'gentle', 'structured'}:
        raise ValueError('Выберите пол и формат разговора.')
    p.update(gender=data['gender'], style=data['style'])
    price = data.get('price')
    if type(price) is not int or not 500 <= price <= 30000:
        raise ValueError('Цена должна быть целым числом от 500 до 30 000 ₽.')
    p['price'] = price
    experience = data.get('experience')
    if type(experience) is not int or not 0 <= experience <= 70:
        raise ValueError('Опыт должен быть от 0 до 70 лет.')
    p['experience'] = experience
    age=data.get('age')
    if age is not None and (type(age) is not int or not 18<=age<=100):raise ValueError('Укажите возраст психолога от 18 до 100 лет или оставьте поле пустым.')
    p['age']=age
    topics = data.get('topics')
    if not isinstance(topics, list) or not topics or any(t not in TOPICS for t in topics):
        raise ValueError('Выберите хотя бы одну тему работы.')
    p['topics'] = sorted(set(topics))
    if type(data.get('published')) is not bool:
        raise ValueError('Неверный статус публикации.')
    slots = data.get('slots', [])
    if not isinstance(slots, list) or len(slots) > 100:
        raise ValueError('Можно добавить до 100 слотов.')
    normalized = []
    for slot in slots:
        if not isinstance(slot, str):
            raise ValueError('Проверьте дату и время.')
        try:
            dt = datetime.fromisoformat(slot)
            if not dt.tzinfo or dt <= datetime.now(timezone.utc):
                raise ValueError()
            if dt.second or dt.microsecond:
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError('Все слоты должны быть в будущем и содержать часовой пояс.')
        normalized.append(dt.astimezone(timezone.utc))
    dates = sorted(set(normalized))
    if any((b - a).total_seconds() < 3000 for a, b in zip(dates, dates[1:])):
        raise ValueError('Слоты не должны пересекаться: встреча длится 50 минут.')
    p['slots'] = [d.isoformat() for d in dates]
    if data['published'] and not dates:
        raise ValueError('Для публикации добавьте хотя бы один будущий слот.')
    p['published'] = data['published']
    photo = data.get('photo', '')
    photos.validate(photo, previous_photo)
    p['photo'] = photo
    p['id'] = data.get('id') or secrets.token_hex(12)
    if not isinstance(p['id'], str) or len(p['id']) > 50 or not p['id'].isalnum():
        raise ValueError('Неверный идентификатор.')
    p['initials'] = p['name'][0].upper()
    return p


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def future_slots(p, db=None):
    if db is None:
        with connection() as db:
            return booking.available_slots(db, p['id'])
    return booking.available_slots(db, p['id'])


def decorate(p, db=None):
    if db is None:
        with connection() as db:
            return decorate(p, db)
    p = dict(p)
    p.setdefault('status', 'pending')
    p.setdefault('hidden', False)
    p.setdefault('deleted', False)
    p.setdefault('revision', 0)
    p.setdefault('history', [])
    p['has_publication'] = booking.publication(db, p['id']) is not None
    p['account_status'] = accounts.state(db,'psychologist',p.get('owner_id'))['status']
    p['published'] = p['account_status']=='active' and p['has_publication'] and not p['hidden'] and not p['deleted'] and bool(future_slots(p, db))
    setting = db.execute('SELECT auto_approve FROM booking_settings WHERE profile_id=?', (p['id'],)).fetchone()
    p['auto_approve'] = bool(setting and setting[0])
    return p


def event(p, action, actor, note=''):
    p.setdefault('history', []).append(dict(at=now_iso(), action=action, actor=actor, note=note))
    p['revision'] = p.get('revision', 0) + 1
    p['updated_at'] = now_iso()
    return p


def save_record(db, p):
    db.execute('INSERT INTO profiles VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET data=excluded.data', (p['id'], json.dumps(p, ensure_ascii=False)))
    booking.sync_slots(db, p['id'], p.get('slots', []))


def owned_profile(db, owner):
    for row in db.execute('SELECT data FROM profiles'):
        p = json.loads(row[0])
        if p.get('owner_id') == owner:
            return decorate(p, db)
    return None


class ThreadingHTTPServer(BaseHTTPServer):
    request_queue_size = 64
    daemon_threads = False

    def __init__(self, address, handler, runtime=None):
        self.runtime = runtime or Runtime()
        self.workers = threading.BoundedSemaphore(self.runtime.max_connections)
        super().__init__(address, handler)

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(self.runtime.request_timeout)
        return request, address

    def process_request(self, request, client_address):
        if not self.workers.acquire(blocking=False):
            try:
                request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\nRetry-After: 1\r\n\r\n')
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.workers.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.workers.release()

    def handle_error(self, request, client_address):
        diagnostics.record('server_thread_error',sys.exc_info()[1])


class Handler(BaseHTTPRequestHandler):
    server_version = 'Otklik'
    sys_version = ''

    @property
    def runtime(self):
        return self.server.runtime

    def request_boundary(self, write=False):
        self.request_id = secrets.token_hex(16)
        if not self.trusted_host():
            self.send(403, {'error': 'Недопустимый адрес сайта.'})
            return False
        try:
            self.remote_ip = self.runtime.client_ip(self.headers, self.client_address[0])
        except ValueError:
            self.send(403, {'error': 'Недопустимое подключение через прокси.'})
            return False
        # Absolute request targets can disagree with Host. Only origin-form is supported.
        if not self.path.startswith('/') or self.path.startswith('//') or '\\' in self.path:
            self.send(400, {'error': 'Неверный адрес запроса.'})
            return False
        if self.headers.get_all('Transfer-Encoding') is not None:
            self.send(400, {'error': 'Неподдерживаемый способ передачи запроса.'})
            return False
        if write:
            origins = self.headers.get_all('Origin', [])
            if (len(origins) != 1 or origins[0] not in self.runtime.origins(self.server.server_port)
                    or self.headers.get_all('Sec-Fetch-Site', []) not in ([], ['same-origin'], ['same-site'], ['none'])):
                self.send(403, {'error': 'Запрос разрешён только с адреса приложения.'})
                return False
        return True

    def log_message(self, *_):
        pass

    def send(self, code, body, cookie=None, content_type='application/json; charset=utf-8'):
        if code in (401,403,429):
            path=urlsplit(self.path).path
            login=path in ('/api/login','/api/client/login','/api/psychologist/login')
            if code!=401 or login or path not in ('/api/client/me','/api/psychologist/me','/api/status'):
                diagnostics.record('security_limited' if code==429 else 'security_login_failed' if login else 'security_denied',request_id=getattr(self,'request_id',None),method=self.command,**self.diagnostic_context())
        raw = json.dumps(body, ensure_ascii=False).encode() if isinstance(body, (dict, list)) else body
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header('Set-Cookie', cookie + ('; Secure' if self.runtime.public else ''))
        self.end_headers()
        self.wfile.write(raw)

    def diagnostic_context(self):
        path=urlsplit(self.path).path
        role='client' if path.startswith('/api/client/') else 'psychologist' if path.startswith('/api/psychologist/') else 'admin'
        operation='login' if path in ('/api/login','/api/client/login','/api/psychologist/login') else 'registration' if path.endswith('/register') else next((part for part in ('appointments','support','notifications','messages','profiles') if part in path.split('/')), 'monitoring' if path in ('/api/admin/overview','/api/admin/events') else 'other')
        return {'role':role,'operation':operation}

    def authorized(self):
        with connection() as db:
            return access.identify(db, 'admin', access.token(self.headers.get('Cookie', ''), 'admin')) is not None

    def psychologist(self):
        with connection() as db:
            return access.identify(db, 'psychologist', access.token(self.headers.get('Cookie', ''), 'psychologist'))

    def client(self):
        token = access.token(self.headers.get('Cookie', ''), 'client')
        if not token:
            return None
        with connection() as db:
            row = db.execute('SELECT c.id,c.name,c.email,d.age FROM clients c JOIN client_sessions s ON s.client_id=c.id LEFT JOIN client_details d ON d.client_id=c.id '
                             'WHERE s.token_hash=? AND s.expires>?', (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
            return dict(row) if row and access.active(db,'client',row['id']) else None

    def do_GET(self):
        if not self.request_boundary():
            return
        try:
            return self.get_request()
        except paged_views.Missing as e:
            return self.send(404, {'error': str(e)})
        except communications.RateLimit as e:
            return self.send(429, {'error': str(e)})
        except booking.Conflict as e:
            return self.send(409, {'error': str(e)})
        except database.UnsupportedSchema as error:
            return self.failed_request(error,503)
        except (ValueError, TypeError) as e:
            return self.send(400, {'error': str(e) or 'Проверьте запрос.'})
        except TimeoutError:
            return self.send(408, {'error': 'Время ожидания запроса истекло.'})
        except (sqlite3.Error, OSError) as error:
            return self.failed_request(error,503)
        except Exception as error:
            return self.failed_request(error,500)

    def get_request(self):
        path = urlsplit(self.path).path
        if path == '/static/js/catalog-options.js':
            return self.send(200,('window.CatalogOptions='+json.dumps(catalog_options.public(),ensure_ascii=False)+';').encode(),content_type='text/javascript; charset=utf-8')
        if path in ('/api/client/registration/status','/api/psychologist/registration/status'):
            return self.registration_request(path)
        if path.startswith('/api/photos/'):
            match = photos.ROUTE.fullmatch(path)
            if not match or urlsplit(self.path).query:
                return self.send(404, {'error': 'Фото недоступно.'})
            view, ident, digest = match.groups()
            with connection() as db:
                db.execute('BEGIN')
                actor = access.identify(db, view, access.token(self.headers.get('Cookie', ''), view)) if view != 'public' else None
                result = photos.read(db, view, ident, digest, actor)
            if result is None:
                return self.send(404, {'error': 'Фото недоступно.'})
            return self.send(200, result[0], content_type=result[1])
        if path == '/api/admin/accounts':
            if not self.authorized():return self.send(401,{'error':'Войдите в кабинет администратора.'})
            with connection() as db:result=accounts.listing(db,{k:v[0] for k,v in parse_qs(urlsplit(self.path).query).items()})
            return self.send(200,result)
        if path in {'/api/client/email/status','/api/psychologist/email/status'}:
            return self.email_request(path,{},write=False)
        if self.is_communication_path(path):
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            return self.communication_request(path, {key: values[0] for key, values in query.items()})
        if path in {'/api/client/me', '/api/client/appointments'}:
            client = self.client()
            if not client:
                return self.send(401, {'error': 'Войдите в кабинет клиента.'})
            if path.endswith('/me'):
                with connection() as db:client['email_verified']=email_access.verified(db,'client',client['id'],client['email'])
                return self.send(200, {'client': client})
            with connection() as db:
                result = paged_views.listing(db, 'client', client['id'], self.query_params())
            return self.send(200, result)
        if path in {'/api/psychologist/appointments', '/api/admin/appointments'}:
            owner = self.psychologist() if path.startswith('/api/psychologist') else None
            if not owner and not (path.startswith('/api/admin') and self.authorized()):
                return self.send(401, {'error': 'Войдите в соответствующий кабинет.'})
            with connection() as db:
                result = paged_views.listing(db, 'psychologist' if owner else 'admin', owner, self.query_params())
            return self.send(200, result)
        if path == '/api/psychologist/me':
            owner = self.psychologist()
            if not owner:
                return self.send(401, {'error': 'Войдите в кабинет психолога.'})
            with connection() as db:
                user = db.execute('SELECT email FROM psychologists WHERE id=?', (owner,)).fetchone()
                p = owned_profile(db, owner)
            with connection() as db:confirmed=email_access.verified(db,'psychologist',owner,user[0])
            return self.send(200, {'email': user[0], 'profile': photos.present(p, 'psychologist'),'email_verified':confirmed})
        if path in {'/api/admin/overview','/api/admin/events'}:
            if not self.authorized():
                return self.send(401, {'error':'Войдите в кабинет администратора.'})
            query=parse_qs(urlsplit(self.path).query,keep_blank_values=True)
            if any(len(values)!=1 for values in query.values()):
                raise ValueError('Параметр должен быть указан один раз.')
            params={key:values[0] for key,values in query.items()}
            log_dir=Path(os.environ.get('OTKLIK_LOG_DIR',DB.parent/'logs'))
            with connection() as db:
                db.execute('BEGIN')
                response=admin_monitor.overview(db,params,DB,log_dir) if path.endswith('/overview') else admin_monitor.journal(db,params,log_dir)
            return self.send(200,response)
        if path == '/api/status':
            return self.send(200, {'setup': not self.runtime.public and not has_admin(), 'authenticated': bool(self.authorized())})
        if path in {'/api/profiles', '/api/admin/profiles'}:
            private = path.startswith('/api/admin')
            if private and not self.authorized():
                return self.send(401, {'error': 'Войдите в кабинет.'})
            with connection() as db:
                if private:
                    result = {'profiles':[photos.present(decorate(json.loads(row[0]), db), 'admin') for row in db.execute('SELECT data FROM profiles ORDER BY rowid DESC')]}
                else:
                    result = catalog.listing(db,self.query_params())
            return self.send(200, result)
        file = web_assets.resolve(path)
        if file is None:
            return self.send(404, {'error': 'Страница не найдена.'})
        return self.send(200, file.read_bytes(), content_type=web_assets.content_type(file))

    def query_params(self):
        query=parse_qs(urlsplit(self.path).query,keep_blank_values=True,max_num_fields=20)
        if any(len(values)!=1 for values in query.values()):
            raise ValueError('Параметр должен быть указан один раз.')
        return {key:values[0] for key,values in query.items()}

    def do_POST(self):
        if not self.request_boundary(write=True):
            return
        if urlsplit(self.path).path == '/api/setup' and self.runtime.public:
            return self.send(403, {'error': 'Первоначальная настройка доступна только при локальном запуске.'})
        types = self.headers.get_all('Content-Type', [])
        if len(types) != 1 or types[0].split(';')[0] != 'application/json':
            return self.send(415, {'error': 'Ожидается JSON.'})
        try:
            lengths = self.headers.get_all('Content-Length', [])
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal() or len(lengths[0]) > 10:
                return self.send(400, {'error': 'Неверная длина запроса.'})
            length = int(lengths[0])
            if not 0 < length <= 3000000:
                return self.send(413, {'error': 'Слишком большой запрос.'})
            raw = self.rfile.read(length)
            if len(raw) != length:
                return self.send(400, {'error': 'Запрос получен не полностью.'})
            try:
                data = json.loads(raw)
            except (ValueError, UnicodeError):
                return self.send(400, {'error': 'Неверный JSON.'})
            if not isinstance(data, dict):
                raise ValueError('Неверный запрос.')
            path = urlsplit(self.path).path
            logout_roles = {'/api/logout': 'admin', '/api/psychologist/logout': 'psychologist', '/api/client/logout': 'client'}
            if path in logout_roles:
                return self.logout(logout_roles[path])
            if self.is_communication_path(path):
                return self.communication_request(path, data, write=True)
            if path in {'/api/admin/accounts/status','/api/admin/appointments/outcome'}:
                if not self.authorized():return self.send(401,{'error':'Войдите в кабинет администратора.'})
                with connection() as db:result=accounts.set_status(db,data) if path.endswith('/status') else outcomes.report(db,'admin','administrator',data)
                return self.send(200,result)
            if path in {f'/api/{role}/account/{action}' for role in ('client','psychologist') for action in ('email-change','confirm-email','delete')}:
                return self.account_request(path,data)
            if path in {f'/api/{role}/{endpoint}' for role in ('client','psychologist') for endpoint in ('email/request-verification','email/confirm','password/request-reset','password/reset')}:
                return self.email_request(path,data)
            if path in {f'/api/{role}/register' for role in ('client','psychologist')} or path in {f'/api/{role}/registration/{action}' for role in ('client','psychologist') for action in ('confirm','resend','change-email')}:
                return self.registration_request(path,data)
            if path.startswith('/api/client/'):
                return self.client_request(path, data)
            if path.startswith('/api/psychologist/appointments/') and path != '/api/psychologist/appointments/decision':
                owner = self.psychologist()
                if not owner:
                    return self.send(401, {'error': 'Войдите в кабинет психолога.'})
                return self.appointment_action('psychologist', owner, path, data)
            if path in {'/api/psychologist/booking-settings', '/api/psychologist/appointments/decision'}:
                owner = self.psychologist()
                if not owner:
                    return self.send(401, {'error': 'Войдите в кабинет психолога.'})
                with connection() as db:
                    if path.endswith('/decision'):
                        appointment = booking.decide(db, owner, data.get('id'), data.get('action'))
                        response = {'appointment': booking.public_appointment(appointment)}
                    else:
                        if type(data.get('auto_approve')) is not bool:
                            raise ValueError('Выберите способ подтверждения записи.')
                        db.execute('BEGIN IMMEDIATE')
                        access.ensure_active(db,'psychologist',owner)
                        p = owned_profile(db, owner)
                        if not p or p['deleted']:
                            return self.send(403, {'error': 'Настройка недоступна.'})
                        db.execute('INSERT INTO booking_settings VALUES(?,?) ON CONFLICT(profile_id) '
                                   'DO UPDATE SET auto_approve=excluded.auto_approve', (p['id'], int(data['auto_approve'])))
                        response = {'auto_approve': data['auto_approve']}
                return self.send(200, response)
            if path in {'/api/setup', '/api/login'}:
                self.check_login_limit('admin')
                password = data.get('password', '')
                if not isinstance(password, str) or not 8 <= len(password) <= 200:
                    raise ValueError('Пароль должен содержать от 8 до 200 символов.')
                with connection() as db:
                    if path == '/api/setup':
                        salt = secrets.token_hex(16)
                        try:
                            db.execute('INSERT INTO settings VALUES (?, ?)', ('password', json.dumps({'salt': salt, 'hash': password_hash(password, salt)})))
                        except sqlite3.IntegrityError:
                            return self.send(409, {'error': 'Кабинет уже настроен. Войдите с паролем.'})
                    else:
                        row = db.execute("SELECT value FROM settings WHERE key='password'").fetchone()
                        if not row:
                            return self.send(409, {'error': 'Сначала настройте кабинет.'})
                        saved = json.loads(row[0])
                        if not hmac.compare_digest(saved['hash'], password_hash(password, saved['salt'])):
                            return self.send(401, {'error': 'Неверный пароль.'})
                    token = access.issue(db, 'admin', previous=access.token(self.headers.get('Cookie', ''), 'admin'))
                return self.send(200, {'ok': True}, access.cookie('admin', token))
            if path == '/api/psychologist/login':
                self.check_login_limit('psychologist',data.get('email'))
                email=email_access.normalize_email(data.get('email'));original=data['email'].strip().lower();password=data.get('password')
                if not isinstance(password,str) or not 8<=len(password)<=200:raise ValueError('Пароль должен содержать от 8 до 200 символов.')
                with connection() as db:
                    row=db.execute('SELECT id,salt,hash FROM psychologists WHERE email=?',(original,)).fetchone() or db.execute('SELECT id,salt,hash FROM psychologists WHERE email=?',(email,)).fetchone()
                    if not row or not hmac.compare_digest(row['hash'],password_hash(password,row['salt'])):
                        return self.send(401,{'error':'Неверная почта или пароль.'})
                    token=access.issue(db,'psychologist',row['id'],access.token(self.headers.get('Cookie',''),'psychologist'))
                return self.send(200,{'ok':True},access.cookie('psychologist',token))
            if path.startswith('/api/psychologist/'):
                owner = self.psychologist()
                if not owner:
                    return self.send(401, {'error': 'Войдите в кабинет психолога.'})
                if path.endswith('/logout'):
                    return self.logout('psychologist')
                if path not in {'/api/psychologist/profile', '/api/psychologist/submit', '/api/psychologist/schedule'}:
                    return self.send(404, {'error': 'Маршрут не найден.'})
                with connection() as db:
                    db.execute('BEGIN IMMEDIATE')
                    access.ensure_active(db,'psychologist',owner)
                    p = owned_profile(db, owner)
                    if not p or p['deleted']:
                        return self.send(403, {'error': 'Профиль удалён администратором. Обратитесь к владельцу сервиса.'})
                    if data.get('revision') != p['revision']:
                        return self.send(409, {'error': 'Анкета изменилась. Обновите страницу и повторите действие.'})
                    if path.endswith('/profile'):
                        if p['status'] == 'pending':
                            return self.send(409, {'error': 'Анкета на рассмотрении. Дождитесь решения администратора.'})
                        fields = {'name', 'gender', 'price', 'experience', 'age', 'style', 'approach', 'bio', 'education', 'topics', 'photo', 'contact', 'education'}
                        supplied = {k: v for k, v in data.items() if k in fields}
                        # A URL is a read projection, never a persisted photograph.
                        # Omit photo to keep it; send an empty string to remove it.
                        proposed = p | supplied
                        # Drafts can be incomplete; validate a completed substitute for shape and limits.
                        check = proposed | {'published': False, 'slots': [], 'name': proposed.get('name') or 'Черновик', 'bio': proposed.get('bio') or 'Незаполненное описание профиля', 'approach': proposed.get('approach') or 'Не заполнено', 'education': proposed.get('education') or 'Не заполнено', 'topics': proposed.get('topics') or ['anxiety']}
                        for field, minimum in [('name',2),('bio',20),('approach',3),('education',5)]:
                            original = proposed.get(field, '')
                            if not isinstance(original, str):
                                raise ValueError('Проверьте текстовые поля анкеты.')
                            check[field] = (original + 'x' * max(0, minimum - len(original))) if original.strip() else check[field]
                        validate(check, p.get('photo', ''))
                        contact = proposed.get('contact', '')
                        if not isinstance(contact, str) or len(contact) > 200:
                            raise ValueError('Контакт — до 200 символов.')
                        p.update(supplied)
                        p['status'] = 'draft'
                        p['review_note'] = ''
                        event(p, 'Анкета сохранена; требуется рассмотрение', 'Психолог')
                    elif path.endswith('/submit'):
                        if p['status'] not in {'draft', 'rejected'}:
                            return self.send(409, {'error': 'Эту анкету сейчас нельзя отправить.'})
                        validate(p | {'published': False, 'slots': []}, p.get('photo', ''))
                        p['initials'] = p['name'][0].upper()
                        p['status'] = 'pending'
                        p['review_note'] = ''
                        event(p, 'Заявка отправлена', 'Психолог')
                    else:
                        if not p['has_publication']:
                            return self.send(403, {'error': 'Расписание доступно после одобрения анкеты.'})
                        publication = booking.publication(db, p['id']) or p
                        p['slots'] = validate(publication | {'slots': data.get('slots'), 'published': False}, publication.get('photo', ''))['slots']
                        event(p, 'Расписание обновлено', 'Психолог')
                    save_record(db, p)
                return self.send(200, {'profile': photos.present(decorate(p), 'psychologist')})
            if not self.authorized():
                return self.send(401, {'error': 'Войдите в кабинет.'})
            if path == '/api/logout':
                return self.logout('admin')
            if path in {'/api/admin/profiles', '/api/admin/review'}:
                with connection() as db:
                    db.execute('BEGIN IMMEDIATE')
                    row = db.execute('SELECT data FROM profiles WHERE id=?', (data.get('id'),)).fetchone()
                    if not row:
                        return self.send(404, {'error': 'Профиль не найден. Психолог заполняет анкету самостоятельно.'})
                    p = decorate(json.loads(row[0]), db)
                    if p['account_status']=='deleted':return self.send(409,{'error':'Аккаунт специалиста удалён. Анкету нельзя восстановить или изменить.'})
                    if data.get('revision') != p['revision']:
                        return self.send(409, {'error': 'Анкета изменилась. Обновите список перед действием.'})
                    if path.endswith('/review'):
                        action = data.get('action')
                        note = data.get('note', '')
                        if not isinstance(note, str) or len(note) > 1500:
                            raise ValueError('Комментарий — до 1500 символов.')
                        if action in {'approve', 'reject'}:
                            if p['status'] != 'pending' or p['deleted']:
                                return self.send(409, {'error': 'Решение можно принять только по заявке на рассмотрении.'})
                            if action == 'reject' and not note.strip():
                                raise ValueError('Укажите причину отказа — её увидит психолог.')
                            validate(p | {'slots': [], 'published': False}, p.get('photo', ''))
                            p['initials'] = p['name'][0].upper()
                            p['status'] = 'approved' if action == 'approve' else 'rejected'
                            p['review_note'] = note.strip()
                            if action == 'approve':
                                booking.publish(db, p)
                        elif action == 'hide':
                            p['hidden'] = True
                        elif action == 'restore':
                            p['deleted'] = False
                            p['hidden'] = False
                        elif action == 'delete':
                            p['deleted'] = True
                            p['hidden'] = True
                        else:
                            raise ValueError('Неизвестное действие.')
                        names = {'approve': 'Заявка одобрена', 'reject': 'Заявка отклонена', 'hide': 'Скрыт из каталога', 'restore': 'Профиль восстановлен / показ разрешён', 'delete': 'Профиль удалён в архив'}
                        event(p, names[action], 'Администратор', note.strip())
                    else:
                        if p['deleted']:
                            return self.send(409, {'error': 'Сначала восстановите профиль из архива.'})
                        clean = validate(p | {k: data[k] for k in ['name','bio','approach','education','gender','style','price','experience','topics','photo'] if k in data} | {'slots': [], 'published': False}, p.get('photo', ''))
                        p.update({k: clean[k] for k in ['name','bio','approach','education','gender','style','price','experience','topics','photo','initials']})
                        event(p, 'Профиль отредактирован', 'Администратор')
                        if p['status'] == 'approved':
                            booking.publish(db, p)
                    save_record(db, p)
                return self.send(200, {'profile': photos.present(decorate(p), 'admin')})
            return self.send(404, {'error': 'Маршрут не найден.'})
        except (communications.RateLimit, access.Limited) as e:
            return self.send(429, {'error': str(e)})
        except booking.Conflict as e:
            return self.send(409, {'error': str(e)})
        except TimeoutError:
            return self.send(408, {'error': 'Время ожидания запроса истекло.'})
        except (sqlite3.Error, OSError, database.UnsupportedSchema) as error:
            return self.failed_request(error,503)
        except (ValueError, TypeError) as e:
            text = str(e) or 'Проверьте данные.'
            field = None
            for key, label in {'name':'Имя и фамилия','bio':'О себе','approach':'Подход','education':'Образование'}.items():
                if f'«{key}»' in text:
                    field = key
                    text = text.replace(f'«{key}»', f'«{label}»')
                    break
            if not field:
                for fragment, key in [('Имя','name'), ('возраст','age'), ('Цена','price'), ('Опыт','experience'), ('тему','topics'), ('фото','photo'), ('фото','photo'), ('Пароль','password'), ('почту','email'), ('Контакт','contact'), ('слот','slots'), ('Слоты','slots')]:
                    if fragment in text:
                        field = key
                        break
            return self.send(400, {'error': text, 'field': field})
        except Exception as error:
            return self.failed_request(error,500)

    def failed_request(self, error, status):
        if isinstance(error,(BrokenPipeError,ConnectionResetError)):
            diagnostics.record('connection_lost',error,self.request_id,self.command)
            return
        diagnostics.record('http_database_error' if status==503 else 'http_unexpected_error',error,self.request_id,self.command,**self.diagnostic_context())
        text='Сервис временно недоступен. Попробуйте ещё раз через несколько секунд.' if status==503 else 'Не удалось обработать запрос. Попробуйте ещё раз.'
        try:
            return self.send(status,{'error':text,'request_id':self.request_id})
        except (BrokenPipeError,ConnectionResetError,TimeoutError):
            pass

    def client_request(self, path, data):
        if path == '/api/client/login':
            self.check_login_limit('client',data.get('email'))
            email=email_access.normalize_email(data.get('email'));original=data['email'].strip().lower();password=data.get('password')
            if not isinstance(password,str) or not 8<=len(password)<=200:raise ValueError('Пароль должен содержать от 8 до 200 символов.')
            with connection() as db:
                row=db.execute('SELECT id,salt,hash FROM clients WHERE email=?',(original,)).fetchone() or db.execute('SELECT id,salt,hash FROM clients WHERE email=?',(email,)).fetchone()
                if not row or not hmac.compare_digest(row['hash'],password_hash(password,row['salt'])):
                    return self.send(401,{'error':'Неверная почта или пароль.'})
                token=access.issue(db,'client',row['id'],access.token(self.headers.get('Cookie',''),'client'))
            return self.send(200,{'ok':True},access.cookie('client',token))
        client = self.client()
        if not client:
            return self.send(401, {'error': 'Войдите в кабинет клиента.'})
        if path == '/api/client/logout':
            return self.logout('client')
        if path == '/api/client/settings':
            with connection() as db:
                client_profiles.update(db, client['id'], data)
            return self.send(200, {'ok': True})
        if path == '/api/client/appointments':
            with connection() as db:
                appointment = booking.create(db, client['id'], data)
            return self.send(200, {'appointment': booking.public_appointment(appointment)})
        if path.startswith('/api/client/appointments/'):
            return self.appointment_action('client', client['id'], path, data)
        return self.send(404, {'error': 'Маршрут не найден.'})

    def account_request(self,path,data):
        role=path.split('/')[2];action=path.rsplit('/',1)[1]
        if action=='confirm-email':
            self.check_email_token_limit(role,data.get('token'))
            with connection() as db:
                result=accounts.confirm_change(db,role,data.get('token'))
                remaining=access.identify(db,role,access.token(self.headers.get('Cookie',''),role))
            return self.send(200,result,None if remaining else access.cookie(role,clear=True))
        with connection() as db:actor=access.identify(db,role,access.token(self.headers.get('Cookie',''),role))
        if not actor:return self.send(401,{'error':'Войдите в соответствующий кабинет.'})
        self.check_login_limit('account-sensitive-'+role,actor)
        with connection() as db:
            result=accounts.erase(db,role,actor,data) if action=='delete' else accounts.request_change(db,role,actor,data,self.remote_ip,self.email_origin())
        return self.send(200,result,access.cookie(role,clear=True) if action=='delete' else None)

    def registration_request(self,path,data=None):
        role=path.split('/')[2];action=path.rsplit('/',1)[-1]
        key=registration.token(self.headers.get('Cookie',''),role)
        if action=='register':self.check_login_limit(role,data.get('email'),True)
        with connection() as db:
            if action=='register':code,result,cookie=registration.start(db,role,data,self.remote_ip,self.email_origin())
            elif action=='status':code,result,cookie=registration.status(db,role,key)
            elif action=='confirm':code,result,cookie=registration.confirm(db,role,key,data.get('code'),access.token(self.headers.get('Cookie',''),role))
            else:code,result,cookie=registration.update(db,role,key,self.remote_ip,self.email_origin(),data.get('email') if action=='change-email' else None)
        return self.send(code,result,cookie)

    def email_origin(self):
        if self.runtime.public:
            return self.runtime.origin
        origin=self.headers.get('Origin')
        port=self.server.server_port
        return origin if origin in self.runtime.origins(port) else f'http://127.0.0.1:{port}'

    def email_request(self,path,data,write=True):
        role=path.split('/')[2]
        endpoint='/'.join(path.split('/')[3:])
        origin=self.email_origin()
        with connection() as db:
            if endpoint=='password/request-reset' and write:
                result=email_access.request_reset(db,role,data.get('email'),self.remote_ip,origin)
            elif endpoint in ('email/confirm','password/reset') and write:
                # Bearer secrets are accepted only in POST JSON, never query parameters.
                self.check_email_token_limit(role,data.get('token'))
                result=email_access.consume(db,role,'verify' if endpoint=='email/confirm' else 'reset',data.get('token'),data.get('password'))
            else:
                actor=access.identify(db,role,access.token(self.headers.get('Cookie',''),role))
                if not actor:return self.send(401,{'error':'Войдите в соответствующий кабинет.'})
                if endpoint=='email/request-verification' and write:
                    result=email_access.request_verification(db,role,actor,self.remote_ip,origin)
                elif endpoint=='email/status' and not write:
                    item=email_access.account(db,role,actor)
                    result={'email_verified':email_access.verified(db,role,actor,item['email']),'transport':email_access.settings(origin)[0]}
                else:return self.send(404,{'error':'Маршрут не найден.'})
        return self.send(200,result)

    def check_email_token_limit(self,role,token):
        with connection() as db:
            access.throttle(db,'email-token-'+role,self.remote_ip,access.digest(token) if isinstance(token,str) and len(token)<=200 else 'invalid',registration=False)

    def trusted_host(self):
        values = self.headers.get_all('Host', [])
        return len(values) == 1 and values[0] in self.runtime.hosts(self.server.server_port)

    def check_login_limit(self, role, identity='', registration=False):
        with connection() as db:
            access.throttle(db, role, self.remote_ip, identity, registration)

    def logout(self, role):
        with connection() as db:
            access.revoke(db, role, access.token(self.headers.get('Cookie', ''), role))
        return self.send(200, {'ok': True}, access.cookie(role, clear=True))

    def appointment_action(self, role, actor, path, data):
        action = path.removeprefix(f'/api/{role}/appointments/')
        functions = {'cancel': booking.cancel, 'reschedule/propose': booking.propose_change, 'reschedule/respond': booking.respond_change}
        with connection() as db:
            if action == 'outcome':
                response = outcomes.report(db,role,actor,data)
            elif action == 'video-link' and role == 'psychologist':
                response = video_links.update(db, actor, data)
            elif action == 'reschedule/options':
                response = booking.change_options(db, role, actor, data.get('id'))
            elif action in functions:
                item = functions[action](db, role, actor, data)
                response = {'appointment': booking.public_appointment(item)}
            else:
                return self.send(404, {'error': 'Маршрут не найден.'})
        return self.send(200, response)

    @staticmethod
    def is_communication_path(path):
        parts = path.split('/')
        return len(parts) >= 4 and parts[1] == 'api' and parts[2] in {'client', 'psychologist', 'admin'} and parts[3] in {'messages', 'support', 'notifications'}

    def communication_request(self, path, data, write=False):
        parts = path.split('/')
        role = parts[2]
        if role == 'client':
            client = self.client()
            actor = client['id'] if client else None
        elif role == 'psychologist':
            actor = self.psychologist()
        else:
            actor = 'administrator' if self.authorized() else None
        if not actor:
            return self.send(401, {'error': 'Войдите в соответствующий кабинет.'})
        endpoint = '/'.join(parts[3:])
        with connection() as db:
            if endpoint == 'notifications' and not write:
                booking.expire(db)
                response = notifications.listing(db, role, actor, data.get('before'))
            elif endpoint == 'notifications/read' and write:
                response = notifications.mark_read(db, role, actor, data)
            elif endpoint == 'messages':
                if role == 'admin':
                    return self.send(403, {'error': 'Переписка встречи доступна только её участникам.'})
                response = communications.send_appointment(db, role, actor, data) if write else communications.appointment_feed(db, role, actor, data.get('appointment_id'), data.get('after', 0))
            elif endpoint == 'support/tickets':
                response = communications.create_ticket(db, role, actor, data) if write else communications.tickets(db, role, actor, data.get('before'))
            elif endpoint == 'support/messages':
                response = communications.send_support(db, role, actor, data) if write else communications.ticket_feed(db, role, actor, data.get('ticket_id'), data.get('after', 0))
            elif endpoint == 'support/status' and write:
                response = communications.ticket_status(db, role, actor, data)
            else:
                return self.send(404, {'error': 'Маршрут не найден.'})
        return self.send(200, response)


def stop_signal(_signum, _frame):
    raise KeyboardInterrupt


def main():
    global PORT, DB
    try:
        runtime = Runtime.from_env()
        if runtime.public:
            email_access.settings(runtime.origin)
    except ValueError as error:
        print('Ошибка запуска: '+str(error),file=sys.stderr)
        return 1
    PORT=runtime.port
    DB=Path(os.environ.get('OTKLIK_DB',ROOT/'.local'/'otklik.sqlite3'))
    directory=Path(os.environ.get('OTKLIK_LOG_DIR',DB.parent/'logs'))
    try:
        for name in ('otklik.log','otklik.log.1','otklik.log.2'):
            path=directory/name
            if DB.resolve()==path.resolve() or (DB.exists() and path.exists() and os.path.samefile(DB,path)):
                raise ValueError('Database and log paths overlap')
        diagnostics.configure(directory)
    except (OSError,ValueError):
        print('Ошибка запуска: не удалось открыть журнал. Проверьте OTKLIK_LOG_DIR и права доступа.',file=sys.stderr)
        return 1
    http=None
    previous_term = None
    try:
        if threading.current_thread() is threading.main_thread():
            previous_term = signal.signal(signal.SIGTERM, stop_signal)
        try:
            http=ThreadingHTTPServer(('127.0.0.1',PORT),Handler,runtime)
        except OSError as error:
            diagnostics.record('startup_failed',error)
            text=f'Порт {PORT} уже занят. Остановите другой сервер или измените OTKLIK_PORT.' if error.errno==errno.EADDRINUSE else 'Не удалось открыть локальный порт. Проверьте OTKLIK_PORT и права доступа.'
            print('Ошибка запуска: '+text,file=sys.stderr)
            return 1
        try:
            connection().close()
        except database.UnsupportedSchema as error:
            diagnostics.record('startup_failed',error)
            print('Ошибка запуска: версия базы новее поддерживаемой. Обновите приложение или выберите совместимую копию через OTKLIK_DB.',file=sys.stderr)
            return 1
        except sqlite3.DatabaseError as error:
            diagnostics.record('startup_failed',error)
            print('Ошибка запуска: не удалось прочитать или обновить базу. Проверьте файл OTKLIK_DB, его целостность и отсутствие блокировки.',file=sys.stderr)
            return 1
        except OSError as error:
            diagnostics.record('startup_failed',error)
            print('Ошибка запуска: не удалось открыть базу. Проверьте путь OTKLIK_DB и права на папку.',file=sys.stderr)
            return 1
        if runtime.public and not has_admin():
            diagnostics.record('startup_failed')
            print('Ошибка запуска: сначала создайте администратора при локальном запуске на той же базе.',file=sys.stderr)
            return 1
        diagnostics.record('startup_ready')
        origin = runtime.origin if runtime.public else f'http://127.0.0.1:{PORT}'
        print(f'Отклик: {origin}/ | Кабинет: {origin}/admin',flush=True)
        http.serve_forever()
    except KeyboardInterrupt:
        diagnostics.record('startup_stopped')
    except Exception as error:
        diagnostics.record('startup_failed',error)
        print('Ошибка запуска: не удалось запустить сервис. Подробности без личных данных сохранены в журнале.',file=sys.stderr)
        return 1
    finally:
        if http is not None:
            http.server_close()
        diagnostics.close()
        if previous_term is not None:
            signal.signal(signal.SIGTERM, previous_term)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
