"""Photo bytes stay in SQLite; API projections contain versioned, scoped URLs."""
import base64
import hashlib
import json
import re

import access

LEGACY_BYTES = 2 * 1024 * 1024
UPLOAD_BYTES = 256 * 1024
ROUTE = re.compile(r'/api/photos/(public|client|psychologist|admin)/([A-Za-z0-9]{1,50})/([a-f0-9]{64})\Z')
MIME = {'data:image/png;base64': 'image/png', 'data:image/jpeg;base64': 'image/jpeg',
        'data:image/webp;base64': 'image/webp'}


def decode(value, maximum=LEGACY_BYTES):
    if not isinstance(value, str) or len(value) > 40 + 4 * ((maximum + 2) // 3):
        raise ValueError('Неверное фото.')
    try:
        prefix, encoded = value.split(',', 1)
        mime = MIME[prefix]
        raw = base64.b64decode(encoded, validate=True)
        valid = ((mime == 'image/png' and raw.startswith(b'\x89PNG\r\n\x1a\n')) or
                 (mime == 'image/jpeg' and raw.startswith(b'\xff\xd8\xff')) or
                 (mime == 'image/webp' and raw.startswith(b'RIFF') and raw[8:12] == b'WEBP'))
        if not valid or len(raw) > maximum:
            raise ValueError()
    except (KeyError, ValueError, TypeError):
        raise ValueError('Неверное фото.') from None
    return raw, mime


def validate(value, previous=None):
    if value == '':
        return
    try:
        # Existing photographs remain editable/submittable without re-uploading.
        decode(value, LEGACY_BYTES if value == previous else UPLOAD_BYTES)
    except ValueError:
        raise ValueError('Нужно фото PNG, JPEG или WebP до 256 КБ. Выберите файл в анкете для уменьшения.') from None


def url(profile_id, value, view):
    if not value:
        return ''
    try:
        raw, _ = decode(value)
    except ValueError:
        return ''
    return f'/api/photos/{view}/{profile_id}/{hashlib.sha256(raw).hexdigest()}'


def present(profile, view):
    return profile | {'photo': url(profile['id'], profile.get('photo', ''), view)}


def read(db, view, profile_id, digest, actor=None):
    """Authorize and read one current version within the same SQLite snapshot."""
    if not db.in_transaction:
        db.execute('BEGIN')
    row = db.execute('SELECT data FROM profiles WHERE id=?', (profile_id,)).fetchone()
    if not row:
        return None
    profile = json.loads(row[0])
    if view in ('psychologist', 'admin'):
        if actor is None or (view == 'psychologist' and profile.get('owner_id') != actor):
            return None
    else:
        if view == 'public':
            if profile.get('hidden') or profile.get('deleted') or not access.active(db, 'psychologist', profile.get('owner_id')):
                return None
        elif view == 'client':
            if actor is None or not db.execute('SELECT 1 FROM appointments WHERE profile_id=? AND client_id=? LIMIT 1',
                                               (profile_id, actor)).fetchone():
                return None
        else:
            return None
        publication = db.execute('SELECT data FROM profile_publications WHERE profile_id=?', (profile_id,)).fetchone()
        if not publication:
            return None
        profile = json.loads(publication[0])
    try:
        raw, mime = decode(profile.get('photo', ''))
    except ValueError:
        return None
    if hashlib.sha256(raw).hexdigest() != digest:
        return None
    return raw, mime
