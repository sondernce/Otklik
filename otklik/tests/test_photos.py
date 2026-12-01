"""Scoped photo resources and legacy SQLite storage on disposable databases."""
import base64
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import sqlite3
import struct
import unittest
from unittest.mock import patch
import zlib

import booking
import photos
import server
import test_booking
import test_server


def png(color=0):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b'\0' + bytes([color, 80, 120]))) + chunk(b'IEND', b''))


def data_url(raw):
    return 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')


class PhotoTest(unittest.TestCase):
    setUp = test_server.WorkflowTest.setUp
    tearDown = test_server.WorkflowTest.tearDown
    request = test_server.WorkflowTest.request
    psy = test_server.WorkflowTest.psy
    saved = test_server.WorkflowTest.saved
    submit = test_server.WorkflowTest.submit
    review = test_server.WorkflowTest.review
    slot = test_server.WorkflowTest.slot
    public = test_server.WorkflowTest.public
    ready = test_booking.BookingTest.ready
    client = test_booking.BookingTest.client
    book = test_booking.BookingTest.book

    def replace(self, p, raw, **fields):
        code, body = self.request('psy', 'POST', '/api/psychologist/profile',
                                  {'revision': p['revision'], 'photo': data_url(raw) if raw else '', **fields})
        self.assertEqual(code, 200, body)
        return body['profile']

    def approved(self):
        p = self.replace(self.saved(self.psy()), png())
        return self.review(self.submit(p), 'approve')[1]['profile']

    def image(self, who, path):
        conn = http.client.HTTPConnection('127.0.0.1', server.PORT)
        conn.request('GET', path, headers={'Cookie': self.cookies.get(who, '')})
        response = conn.getresponse()
        code, headers, body = response.status, dict(response.getheaders()), response.read()
        conn.close()
        return code, headers, body

    def test_draft_is_scoped_and_never_in_json(self):
        p = self.replace(self.saved(self.psy()), png())
        owner_url = p['photo']
        self.assertTrue(owner_url.startswith('/api/photos/psychologist/'))
        self.psy('other')
        self.client()
        for who in ('anonymous', 'other', 'client', 'admin'):
            self.assertEqual(self.image(who, owner_url)[0], 404)
        self.assertEqual(self.image('psy', owner_url)[2], png())
        p = self.replace(p, png(255))
        self.assertEqual(self.image('psy', owner_url)[0], 404)
        admin_profile = next(item for item in self.request('admin', 'GET', '/api/admin/profiles')[1]['profiles'] if item['id'] == p['id'])
        admin_url = admin_profile['photo']
        self.assertEqual(self.image('admin', admin_url)[2], png(255))
        self.assertEqual(self.image('psy', admin_url)[0], 404)
        public_url = owner_url.replace('/psychologist/', '/public/')
        self.assertEqual(self.image('anonymous', public_url)[0], 404)
        self.assertNotIn('data:image', json.dumps(self.request('psy', 'GET', '/api/psychologist/me')[1]))
        self.assertNotIn('data:image', json.dumps(admin_profile))

    def test_approval_replacement_removal_and_old_versions(self):
        p = self.approved()
        p = self.request('psy', 'POST', '/api/psychologist/schedule', {'revision': p['revision'], 'slots': [self.slot()]})[1]['profile']
        public = self.public()[0]
        old = public['photo']
        self.assertEqual(self.image('anonymous', old)[2], png())
        p = self.replace(p, png(255))
        self.assertEqual(self.public()[0]['photo'], old)
        self.assertEqual(self.image('psy', p['photo'])[2], png(255))
        self.assertEqual(self.image('anonymous', p['photo'].replace('/psychologist/', '/public/'))[0], 404)
        p = self.review(self.submit(p), 'approve')[1]['profile']
        new = self.public()[0]['photo']
        self.assertNotEqual(old, new)
        self.assertEqual(self.image('anonymous', old)[0], 404)
        self.assertEqual(self.image('anonymous', new)[2], png(255))
        p = self.replace(p, b'')
        self.assertEqual(p['photo'], '')
        self.assertEqual(self.public()[0]['photo'], new)
        self.review(self.submit(p), 'approve')
        self.assertEqual(self.public()[0]['photo'], '')
        self.assertEqual(self.image('anonymous', new)[0], 404)

    def test_hidden_archived_and_blocked_are_not_public_but_client_keeps_approved_photo(self):
        p = self.approved()
        p = self.request('psy', 'POST', '/api/psychologist/schedule', {'revision': p['revision'], 'slots': [self.slot()]})[1]['profile']
        public_url = self.public()[0]['photo']
        client = self.client()
        self.client('other')
        self.assertEqual(self.book(p)[0], 200)
        client_url = self.request('client', 'GET', '/api/client/appointments')[1]['appointments'][0]['psychologist_photo']
        self.assertEqual(self.image('client', client_url)[2], png())
        for who in ('anonymous', 'other', 'psy', 'admin'):
            self.assertEqual(self.image(who, client_url)[0], 404)
        for action in ('hide', 'delete', 'restore'):
            p = self.review(p, action)[1]['profile']
            self.assertEqual(self.image('anonymous', public_url)[0], 200 if action == 'restore' else 404)
            self.assertEqual(self.image('client', client_url)[2], png())
        with server.connection() as db:
            owner = json.loads(db.execute('SELECT data FROM profiles WHERE id=?', (p['id'],)).fetchone()[0])['owner_id']
            db.execute("INSERT INTO account_states VALUES('psychologist',?,'blocked',1,?)", (owner, booking.now()))
        self.assertEqual(self.image('anonymous', public_url)[0], 404)
        self.assertEqual(self.image('psy', p['photo'].replace('/admin/', '/psychologist/'))[0], 404)
        self.assertEqual(self.image('client', client_url)[2], png())
        with server.connection() as db:
            db.execute("INSERT INTO account_states VALUES('client',?,'blocked',1,?)", (client['id'], booking.now()))
        self.assertEqual(self.image('client', client_url)[0], 404)

    def test_logout_revokes_private_photo_and_headers_never_cache(self):
        p = self.replace(self.saved(self.psy()), png())
        code, headers, raw = self.image('psy', p['photo'])
        self.assertEqual((code, raw), (200, png()))
        self.assertEqual(headers['Content-Type'], 'image/png')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(int(headers['Content-Length']), len(raw))
        self.request('psy', 'POST', '/api/psychologist/logout', {})
        self.assertEqual(self.image('psy', p['photo'])[0], 404)

    def test_existing_large_photo_is_preserved_by_edit_submit_schedule_and_admin(self):
        p = self.ready()
        legacy = data_url(png() + b'\0' * (photos.LEGACY_BYTES - len(png())))
        with server.connection() as db:
            stored = json.loads(db.execute('SELECT data FROM profiles WHERE id=?', (p['id'],)).fetchone()[0])
            stored['photo'] = legacy
            server.save_record(db, stored)
            booking.publish(db, stored)
        p = self.request('psy', 'GET', '/api/psychologist/me')[1]['profile']
        self.assertLess(len(json.dumps(p)), 10000)
        self.assertEqual(len(self.image('psy', p['photo'])[2]), photos.LEGACY_BYTES)
        code, body = self.request('psy', 'POST', '/api/psychologist/profile', {'revision': p['revision'], 'name': 'Прежнее фото'})
        self.assertEqual(code, 200, body)
        p = self.review(self.submit(body['profile']), 'approve')[1]['profile']
        code, body = self.request('psy', 'POST', '/api/psychologist/schedule', {'revision': p['revision'], 'slots': [self.slot()]})
        self.assertEqual(code, 200, body)
        p = body['profile']
        code, body = self.request('admin', 'POST', '/api/admin/profiles', {'id': p['id'], 'revision': p['revision'], 'name': 'Имя после проверки'})
        self.assertEqual(code, 200, body)
        with server.connection() as db:
            self.assertEqual(json.loads(db.execute('SELECT data FROM profiles WHERE id=?', (p['id'],)).fetchone()[0])['photo'], legacy)
            self.assertEqual(booking.publication(db, p['id'])['photo'], legacy)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], server.database.SCHEMA_VERSION)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_new_upload_limits_urls_and_bad_data_are_rejected_without_mutation(self):
        p = self.replace(self.saved(self.psy()), png())
        for value in (None, 2, p['photo'], 'https://example.test/photo.png', 'data:image/svg+xml;base64,PHN2Zz4=',
                      'data:image/png;base64,not base64', data_url(b'wrong'), data_url(png()+b'\0'*photos.UPLOAD_BYTES)):
            code, body = self.request('psy', 'POST', '/api/psychologist/profile', {'revision': p['revision'], 'photo': value})
            self.assertEqual(code, 400, body)
            self.assertEqual(body['field'], 'photo')
        current = self.request('psy', 'GET', '/api/psychologist/me')[1]['profile']
        self.assertEqual((current['photo'], current['revision']), (p['photo'], p['revision']))
        self.assertEqual(self.image('psy', p['photo'])[2], png())

    def test_failed_write_and_stale_revision_keep_photo_and_publication(self):
        p = self.approved()
        with patch.object(server, 'save_record', side_effect=sqlite3.OperationalError('secret details')):
            code, body = self.request('psy', 'POST', '/api/psychologist/profile', {'revision': p['revision'], 'photo': data_url(png(255))})
        self.assertEqual(code, 503)
        self.assertNotIn('secret', str(body))
        self.assertEqual(self.image('psy', p['photo'].replace('/admin/', '/psychologist/'))[2], png())
        p = self.replace(p, png(255))
        self.assertEqual(self.request('psy', 'POST', '/api/psychologist/profile', {'revision': p['revision']-1, 'photo': ''})[0], 409)
        self.assertEqual(self.image('psy', p['photo'])[2], png(255))
        with server.connection() as db:self.assertEqual(booking.publication(db, p['id'])['photo'], data_url(png()))

    def test_parallel_replacements_have_one_winner(self):
        p = self.approved()
        def replace(color):
            return self.request('psy', 'POST', '/api/psychologist/profile', {'revision': p['revision'], 'photo': data_url(png(color))})
        with ThreadPoolExecutor(2) as pool:results = list(pool.map(replace, [100, 255]))
        self.assertEqual(sorted(code for code, _ in results), [200, 409])
        current = self.request('psy', 'GET', '/api/psychologist/me')[1]['profile']
        self.assertIn(self.image('psy', current['photo'])[2], [png(100), png(255)])

    def test_profile_erasure_revokes_all_photo_paths(self):
        p = self.approved()
        paths = [p['photo'], p['photo'].replace('/admin/', '/public/'), p['photo'].replace('/admin/', '/psychologist/')]
        code, body = self.request('psy', 'POST', '/api/psychologist/account/delete', {'password': 'test-psychologist-password', 'confirmation': 'УДАЛИТЬ'})
        self.assertEqual(code, 200, body)
        for path in paths:
            for who in ('anonymous', 'psy', 'admin'):
                self.assertEqual(self.image(who, path)[0], 404)

    def test_json_size_does_not_grow_with_photo_and_resource_reads_do_not_write(self):
        p = self.ready()
        client = self.client()
        self.book(p)
        legacy = data_url(png() + b'\0' * 900000)
        with server.connection() as db:
            stored = json.loads(db.execute('SELECT data FROM profiles WHERE id=?', (p['id'],)).fetchone()[0])
            stored['photo'] = legacy
            server.save_record(db, stored)
            booking.publish(db, stored)
        for who, path in [('admin', '/api/admin/profiles'), ('psy', '/api/psychologist/me'), ('client', '/api/client/appointments')]:
            code, body = self.request(who, 'GET', path)
            self.assertEqual(code, 200)
            self.assertNotIn('data:image', json.dumps(body))
            self.assertLess(len(json.dumps(body)), 10000)
        with server.connection() as db:
            projected = photos.present(stored, 'client')
            changes = db.total_changes
            self.assertEqual(photos.read(db, 'client', p['id'], projected['photo'].rsplit('/', 1)[-1], client['id'])[0], png()+b'\0'*900000)
            self.assertEqual(db.total_changes, changes)

    def test_catalog_page_with_twenty_large_legacy_photos_stays_small(self):
        p = self.ready()
        legacy = data_url(png() + b'\0' * 900000)
        with server.connection() as db:
            stored = json.loads(db.execute('SELECT data FROM profiles WHERE id=?', (p['id'],)).fetchone()[0])
            for index in range(20):
                item = stored | {'id': f'photo{index}', 'photo': legacy}
                server.save_record(db, item)
                booking.publish(db, item)
        code, body = self.request('anonymous', 'GET', '/api/profiles')
        self.assertEqual(code, 200)
        self.assertEqual(len(body['profiles']), 20)
        self.assertNotIn('data:image', json.dumps(body))
        self.assertLess(len(json.dumps(body).encode()), 40000)
        self.assertGreater(20*len(legacy), 24000000)

    def test_malformed_and_missing_paths_do_not_reveal_data(self):
        p = self.replace(self.saved(self.psy()), png())
        for path in (p['photo']+'?download=1', p['photo']+'/', p['photo'][:-1],
                     p['photo'].replace(p['id'], 'missing'), '/api/photos/public/../server.py',
                     p['photo'].replace('/psychologist/', '/unknown/')):
            code, _, body = self.image('psy', path)
            self.assertEqual(code, 404, path)
            self.assertNotIn(b'PNG', body)


if __name__ == '__main__':
    unittest.main()
