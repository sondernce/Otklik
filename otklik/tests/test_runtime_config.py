"""Public mode is explicit, canonical and does not trust arbitrary proxy headers."""
from email.message import Message
import unittest

from runtime_config import Runtime, public_origin


class RuntimeConfigTest(unittest.TestCase):
    def public(self, **env):
        return Runtime.from_env({'OTKLIK_MODE': 'public', 'OTKLIK_PUBLIC_URL': 'https://example.test',
                                 'OTKLIK_TRUSTED_PROXIES': '127.0.0.1', **env})

    def test_defaults_remain_local(self):
        config = Runtime.from_env({})
        self.assertFalse(config.public)
        self.assertEqual(config.port, 4173)
        self.assertEqual(config.hosts(1234), {'127.0.0.1:1234', 'localhost:1234'})
        self.assertEqual(config.client_ip(Message(), '127.0.0.1'), '127.0.0.1')

    def test_invalid_settings_are_rejected_without_echoing_values(self):
        for key in ('OTKLIK_MODE', 'OTKLIK_PORT', 'OTKLIK_REQUEST_TIMEOUT', 'OTKLIK_MAX_CONNECTIONS'):
            with self.subTest(key=key), self.assertRaises(ValueError) as caught:
                Runtime.from_env({key: 'PRIVATE-invalid'})
            self.assertNotIn('PRIVATE', str(caught.exception))
        for key, bad in [('OTKLIK_PORT','0'), ('OTKLIK_PORT','65536'), ('OTKLIK_PORT',' 4173'),
                         ('OTKLIK_MAX_CONNECTIONS','129'), ('OTKLIK_REQUEST_TIMEOUT','61'),
                         ('OTKLIK_REQUEST_TIMEOUT','0'), ('OTKLIK_PORT','４１７３')]:
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                Runtime.from_env({key: bad})

    def test_public_requires_https_origin_and_explicit_proxy(self):
        for value in ('', 'http://example.test', 'https://user:secret@example.test',
                      'https://example.test/path', 'https://example.test?x=1',
                      'https://example.test#secret', 'https://example.test?', 'https://example.test#',
                      'https://localhost', 'https://127.0.0.1', 'https://[::1]',
                      'https://example.test:0', 'https://example.test:65536', 'https://example.test:',
                      'https://example.test.', 'https://-bad.test', 'https://example.test\\evil',
                      'https://пример.рф', 'https://example.test\n'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                public_origin(value)
        for value in ('', '*', '127.0.0.0/8', '127.0.0.1,', 'PRIVATE-setting'):
            with self.subTest(proxy=value), self.assertRaises(ValueError):
                self.public(OTKLIK_TRUSTED_PROXIES=value)

    def test_https_origin_is_canonical_including_default_port(self):
        self.assertEqual(public_origin('https://EXAMPLE.test:443/'), 'https://example.test')
        config = self.public(OTKLIK_PUBLIC_URL='https://example.test:8443/')
        self.assertEqual(config.hosts(4173), {'example.test:8443'})
        self.assertEqual(config.origins(4173), {'https://example.test:8443'})

    def test_forwarding_requires_one_trusted_proxy_and_single_ip(self):
        config = self.public()
        def headers(forwarded='203.0.113.9', proto='https'):
            result = Message()
            result['X-Forwarded-For'] = forwarded
            result['X-Forwarded-Proto'] = proto
            return result
        self.assertEqual(config.client_ip(headers(), '127.0.0.1'), '203.0.113.9')
        for supplied, peer in [(headers(),'127.0.0.2'), (Message(),'127.0.0.1'),
                               (headers(proto='http'),'127.0.0.1'),
                               (headers('203.0.113.9, 1.2.3.4'),'127.0.0.1'),
                               (headers('unknown'),'127.0.0.1')]:
            with self.assertRaises(ValueError):
                config.client_ip(supplied, peer)
        repeated = headers(); repeated['X-Forwarded-For'] = '1.2.3.4'
        with self.assertRaises(ValueError):
            config.client_ip(repeated, '127.0.0.1')
        repeated = headers(); repeated['X-Forwarded-Proto'] = 'https'
        with self.assertRaises(ValueError):
            config.client_ip(repeated, '127.0.0.1')
        self.assertEqual(Runtime().client_ip(repeated, '127.0.0.1'), '127.0.0.1')


if __name__ == '__main__':
    unittest.main()
