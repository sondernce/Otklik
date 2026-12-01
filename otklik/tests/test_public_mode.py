"""Public-mode HTTP is exercised through a simulated loopback proxy, without TLS/network services."""
import http.client
import json
import os
import re
import selectors
import signal
import socket
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

import access
import server
import test_diagnostics
import test_server
from runtime_config import Runtime


class PublicHTTPTest(unittest.TestCase):
    setUp = test_server.WorkflowTest.setUp
    tearDown = test_server.WorkflowTest.tearDown
    request = test_server.WorkflowTest.request

    def public(self):
        env = patch.dict(os.environ, {'OTKLIK_MODE':'public', 'OTKLIK_PUBLIC_URL':'https://example.test',
                                     'OTKLIK_TRUSTED_PROXIES':'127.0.0.1'})
        env.start(); self.addCleanup(env.stop)
        self.http.runtime = Runtime.from_env()

    def proxy(self, method='GET', path='/api/status', data=None, headers=None, cookie=''):
        supplied = {'Host':'example.test', 'Origin':'https://example.test',
                    'X-Forwarded-For':'203.0.113.1', 'X-Forwarded-Proto':'https', 'Cookie':cookie}
        supplied.update(headers or {})
        supplied = {k:v for k,v in supplied.items() if v is not None}
        if data is not None:
            supplied['Content-Type'] = 'application/json'
        conn = http.client.HTTPConnection('127.0.0.1', server.PORT, timeout=5)
        conn.request(method, path, json.dumps(data) if data is not None else None, supplied)
        response = conn.getresponse()
        raw = response.read()
        result = response.status, json.loads(raw), response.getheader('Set-Cookie')
        conn.close()
        return result

    def test_setup_is_closed_and_all_role_cookies_are_secure(self):
        self.public()
        self.assertEqual(self.proxy()[1], {'setup':False, 'authenticated':False})
        self.assertEqual(self.proxy('POST','/api/setup',{'password':'new-password'})[0],403)
        requests = [('admin','/api/login',{'password':'test-admin-password'},'/api/logout'),
                    ('client','/api/client/register',{'name':'Клиент','email':'client@test.invalid','password':'client-password'},'/api/client/logout'),
                    ('psychologist','/api/psychologist/register',{'email':'psy@test.invalid','password':'psychologist-password'},'/api/psychologist/logout')]
        for role, path, data, logout in requests:
            code, body, cookie = self.proxy('POST',path,data)
            self.assertEqual(code,200,body)
            for flag in ('; Secure','; HttpOnly','; SameSite=Strict','; Path=/'):
                self.assertIn(flag,cookie)
            if body.get('verification_required'):
                pending=cookie.split(';')[0]
                self.assertEqual(self.proxy(path=f'/api/{role}/me',cookie=pending)[0],401)
                self.assertEqual(self.proxy(path=f'/api/{role}/registration/status',cookie=pending)[0],200)
                with server.connection() as db:
                    mail=db.execute('SELECT q.body,q.transport FROM pending_registrations p JOIN mail_outbox q ON q.id=p.mail_id WHERE p.role=? AND p.email=?',(role,data['email'])).fetchone()
                self.assertEqual(mail['transport'],'local')
                code_value=re.search(r'Код подтверждения: (\d{6})',mail['body'])[1]
                code,body,cookie=self.proxy('POST',f'/api/{role}/registration/confirm',{'code':code_value},cookie=pending)
                self.assertEqual(code,200,body)
                for flag in ('; Secure','; HttpOnly','; SameSite=Strict','; Path=/'):self.assertIn(flag,cookie)
                self.assertEqual(self.proxy(path=f'/api/{role}/me',cookie=cookie.split(';')[0])[0],200)
            cleared = self.proxy('POST',logout,{},cookie=cookie.split(';')[0])
            self.assertEqual(cleared[0],200,cleared[1])
            self.assertIn('Max-Age=0',cleared[2]); self.assertIn('; Secure',cleared[2])
        with server.connection() as db:
            mails = db.execute('SELECT body,transport FROM mail_outbox').fetchall()
        self.assertEqual(len(mails),2)
        for mail in mails:
            self.assertEqual(mail[0],'')
            self.assertEqual(mail[1],'local')

    def test_public_requests_require_canonical_host_origin_and_proxy(self):
        self.public()
        for headers in ({'Host':'127.0.0.1:'+str(server.PORT)}, {'Host':'attacker.invalid'},
                        {'X-Forwarded-For':None}, {'X-Forwarded-For':'203.0.113.1, 1.2.3.4'},
                        {'X-Forwarded-Proto':'http'}, {'X-Forwarded-Proto':None}):
            with self.subTest(headers=headers):
                self.assertEqual(self.proxy(headers=headers)[0],403)
        for headers in ({'Origin':None},{'Origin':'null'},{'Origin':'http://example.test'},
                        {'Origin':'https://evil.test'},{'Sec-Fetch-Site':'cross-site'}):
            self.assertEqual(self.proxy('POST','/api/logout',{},headers)[0],403)
        self.http.runtime = Runtime(mode='public',origin='https://example.test',trusted_proxies=('127.0.0.2',))
        self.assertEqual(self.proxy()[0],403)

    def test_rate_limits_use_visitor_ip_and_ignore_untrusted_local_forwarding(self):
        with patch.object(access,'throttle',wraps=access.throttle) as throttle:
            self.proxy('POST','/api/login',{'password':'incorrect-password'}, {'Host':'127.0.0.1:'+str(server.PORT),'Origin':f'http://127.0.0.1:{server.PORT}'})
            self.assertEqual(throttle.call_args.args[2],'127.0.0.1')
        self.public()
        for i in range(60):
            response = self.proxy('POST','/api/psychologist/login',{'email':f'none{i}@test.invalid','password':'incorrect-password'})
            self.assertEqual(response[0],401,response[1])
        payload = {'email':'last@test.invalid','password':'incorrect-password'}
        self.assertEqual(self.proxy('POST','/api/psychologist/login',payload)[0],429)
        self.assertEqual(self.proxy('POST','/api/psychologist/login',payload,{'X-Forwarded-For':'203.0.113.2'})[0],401)

    def test_email_throttling_uses_visitor_ip(self):
        self.public()
        with patch.object(server.email_access,'request_reset',return_value={'ok':True}) as reset:
            self.assertEqual(self.proxy('POST','/api/client/password/request-reset',{'email':'x@test.invalid'})[0],200)
            self.assertEqual(reset.call_args.args[3],'203.0.113.1')

    def test_registration_throttling_uses_visitor_ip(self):
        self.public()
        with patch.object(server.registration,'start',return_value=(200,{'verification_required':True},None)) as start:
            self.assertEqual(self.proxy('POST','/api/client/register',{'email':'new@test.invalid'})[0],200)
            self.assertEqual(start.call_args.args[3],'203.0.113.1')

    def test_overload_and_body_timeout_release_capacity(self):
        self.http.shutdown(); self.http.server_close()
        self.http = server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler,
                                               Runtime(request_timeout=1,max_connections=1))
        server.PORT = self.http.server_port
        threading.Thread(target=self.http.serve_forever,daemon=True).start()
        conn = socket.create_connection(('127.0.0.1',server.PORT),timeout=5)
        self.addCleanup(conn.close)
        # Sending headers and an incomplete body occupies the sole worker.
        conn.sendall((f'POST /api/logout HTTP/1.0\r\nHost: 127.0.0.1:{server.PORT}\r\n'
                      f'Origin: http://127.0.0.1:{server.PORT}\r\nContent-Type: application/json\r\n'
                      'Content-Length: 200\r\n\r\n{').encode())
        import time
        deadline=time.monotonic()+1
        while time.monotonic()<deadline:
            check=http.client.HTTPConnection('127.0.0.1',server.PORT,timeout=5)
            check.request('GET','/api/status'); reply=check.getresponse(); code=reply.status;reply.read();check.close()
            if code==503:break
            time.sleep(.01)
        self.assertEqual(code,503)
        response=http.client.HTTPResponse(conn);response.begin();response.read()
        self.assertEqual(response.status,408)
        self.assertEqual(self.request('admin','GET','/api/admin/profiles')[0],200)


class PublicStartupTest(unittest.TestCase):
    setUp = test_diagnostics.StartupTest.setUp
    launch = test_diagnostics.StartupTest.launch
    free_port = test_diagnostics.StartupTest.free_port
    def test_invalid_public_config_is_rejected_before_creating_database(self):
        for env in ({'OTKLIK_MODE':'public'}, {'OTKLIK_MODE':'public','OTKLIK_PUBLIC_URL':'https://example.test'},
                    {'OTKLIK_MODE':'invalid-private-setting'}):
            result=self.launch(**env)
            self.assertNotEqual(result.returncode,0)
            self.assertFalse((self.root/'app.sqlite3').exists())
            self.assertNotIn('Traceback',result.stderr)
            self.assertNotIn('invalid-private-setting',result.stderr)

    def test_public_start_requires_existing_administrator(self):
        result=self.launch(OTKLIK_MODE='public',OTKLIK_PUBLIC_URL='https://example.test',
                           OTKLIK_TRUSTED_PROXIES='127.0.0.1',OTKLIK_PORT=self.free_port())
        self.assertNotEqual(result.returncode,0)
        self.assertIn('администратора',result.stderr)
        self.assertNotIn('Отклик:',result.stdout)
        records=[json.loads(line) for line in (self.root/'logs'/'otklik.log').read_text().splitlines()]
        self.assertEqual([item['event'] for item in records],['startup_failed'])

    def test_sigterm_restart_preserves_existing_accounts(self):
        path=self.root/'app.sqlite3'
        with server.database.connect(path) as db:
            salt='ab'*16
            db.execute('INSERT INTO settings VALUES(?,?)',('password',json.dumps({'salt':salt,'hash':server.password_hash('test-admin-password',salt)})))
            db.execute('INSERT INTO clients VALUES(?,?,?,?,?)',('client','client@test.invalid','Клиент','salt','hash'))
        env=os.environ|{'OTKLIK_DB':str(path),'OTKLIK_LOG_DIR':str(self.root/'logs'),
                        'OTKLIK_MODE':'public','OTKLIK_PUBLIC_URL':'https://example.test',
                        'OTKLIK_TRUSTED_PROXIES':'127.0.0.1','OTKLIK_MAIL_TRANSPORT':'local'}
        for _ in range(2):
            process=subprocess.Popen([sys.executable,'-B',str(server.ROOT/'server.py')],
                                     env=env|{'OTKLIK_PORT':self.free_port()},stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout,selectors.EVENT_READ)
                    self.assertTrue(selector.select(timeout=10))
                self.assertIn('Отклик: https://example.test/',process.stdout.readline())
                process.send_signal(signal.SIGTERM)
                _,errors=process.communicate(timeout=10)
                self.assertEqual(process.returncode,0,errors)
                self.assertNotIn('Traceback',errors)
            finally:
                if process.poll() is None:process.kill();process.communicate(timeout=5)
        with server.database.connect(path) as db:
            self.assertEqual(db.execute('SELECT name FROM clients').fetchone()[0],'Клиент')
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0],'ok')


if __name__ == '__main__':
    unittest.main()
