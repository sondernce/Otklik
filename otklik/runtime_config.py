"""Validated local/public HTTP settings. The backend always binds to loopback."""
from dataclasses import dataclass
import ipaddress
import os
import re
from urllib.parse import urlsplit


def public_origin(value):
    """Return a canonical HTTPS origin, never a path or request-supplied URL."""
    message = 'OTKLIK_PUBLIC_URL должен содержать HTTPS-адрес сайта без пути и параметров.'
    if not isinstance(value, str) or not value or not value.isascii() or any(c.isspace() or ord(c) < 32 for c in value) or '\\' in value:
        raise ValueError(message)
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise ValueError(message) from None
    if (parsed.scheme != 'https' or not host or parsed.username is not None or parsed.password is not None
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment or '?' in value or '#' in value
            or parsed.netloc.endswith(':') or host == 'localhost' or len(host) > 253 or host.endswith('.') or ':' in host
            or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.'))
            or '.' not in host or (port is not None and not 1 <= port <= 65535)):
        raise ValueError(message)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(message)
    # Browsers omit the default HTTPS port from Origin.
    return 'https://' + host + (f':{port}' if port not in (None, 443) else '')


def integer(env, key, default, low, high):
    value = env.get(key, str(default))
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 5 or not low <= int(value) <= high:
        raise ValueError(f'{key} должен быть целым числом от {low} до {high}.')
    return int(value)


@dataclass(frozen=True)
class Runtime:
    mode: str = 'local'
    port: int = 4173
    origin: str = ''
    trusted_proxies: tuple = ()
    request_timeout: int = 10
    max_connections: int = 32

    @property
    def public(self):
        return self.mode == 'public'

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        mode = env.get('OTKLIK_MODE', 'local')
        if mode not in ('local', 'public'):
            raise ValueError('OTKLIK_MODE должен быть local или public.')
        origin, proxies = '', ()
        if mode == 'public':
            origin = public_origin(env.get('OTKLIK_PUBLIC_URL', ''))
            try:
                values = env.get('OTKLIK_TRUSTED_PROXIES', '').split(',')
                if len(values) > 8:
                    raise ValueError()
                if any('%' in value for value in values):
                    raise ValueError()
                proxies = tuple(str(ipaddress.ip_address(value.strip())) for value in values)
            except ValueError:
                raise ValueError('OTKLIK_TRUSTED_PROXIES должен содержать явный список IP-адресов прокси.') from None
        return cls(mode, integer(env, 'OTKLIK_PORT', 4173, 1, 65535), origin, proxies,
                   integer(env, 'OTKLIK_REQUEST_TIMEOUT', 10, 1, 60),
                   integer(env, 'OTKLIK_MAX_CONNECTIONS', 32, 1, 128))

    def hosts(self, port):
        return {urlsplit(self.origin).netloc} if self.public else {f'127.0.0.1:{port}', f'localhost:{port}'}

    def origins(self, port):
        return {self.origin} if self.public else {f'http://127.0.0.1:{port}', f'http://localhost:{port}'}

    def client_ip(self, headers, peer):
        if not self.public:
            # A direct local request cannot select its own rate-limit bucket.
            return peer
        try:
            if str(ipaddress.ip_address(peer)) not in self.trusted_proxies:
                raise ValueError()
            forwarded = headers.get_all('X-Forwarded-For', [])
            if len(forwarded) != 1 or headers.get_all('X-Forwarded-Proto') != ['https']:
                raise ValueError()
            # One proxy must overwrite X-Forwarded-For; chains are deliberately unsupported.
            if '%' in forwarded[0]:
                raise ValueError()
            return str(ipaddress.ip_address(forwarded[0].strip()))
        except ValueError:
            raise ValueError('Недопустимое подключение через прокси.') from None
