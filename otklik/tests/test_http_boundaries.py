"""HTTP framing regressions, checked before any account mutation."""
import http.client
import unittest

import server
import test_server


class HTTPBoundaryTest(unittest.TestCase):
    setUp = test_server.WorkflowTest.setUp
    tearDown = test_server.WorkflowTest.tearDown
    request = test_server.WorkflowTest.request

    def raw(self, extra, body=b'{}', length=None):
        conn = http.client.HTTPConnection('127.0.0.1', server.PORT, timeout=5)
        conn.putrequest('POST', '/api/logout')
        conn.putheader('Cookie', self.cookies['admin'])
        conn.putheader('Origin', f'http://127.0.0.1:{server.PORT}')
        conn.putheader('Content-Type', 'application/json')
        conn.putheader('Content-Length', str(len(body)) if length is None else length)
        for name, value in extra:
            conn.putheader(name, value)
        conn.endheaders(body)
        response = conn.getresponse()
        result = response.status, response.read()
        conn.close()
        return result

    def test_duplicate_content_length_does_not_mutate(self):
        self.assertEqual(self.raw([('Content-Length', '2')])[0], 400)
        self.assertEqual(self.request('admin', 'GET', '/api/admin/profiles')[0], 200)

    def test_transfer_encoding_does_not_mutate(self):
        self.assertEqual(self.raw([('Transfer-Encoding', 'chunked')])[0], 400)
        self.assertEqual(self.request('admin', 'GET', '/api/admin/profiles')[0], 200)

    def test_duplicate_origin_does_not_mutate(self):
        self.assertEqual(self.raw([('Origin', 'https://attacker.invalid')])[0], 403)
        self.assertEqual(self.request('admin', 'GET', '/api/admin/profiles')[0], 200)

    def test_invalid_lengths_and_json_do_not_mutate_or_echo_input(self):
        for length,code in [('-1',400),('2,2',400),('3000001',413),('0',413),('1e2',400)]:
            self.assertEqual(self.raw([],length=length)[0],code)
        for body in (b'PRIVATE-invalid-json',b'\xffPRIVATE-invalid-encoding',b'[]'):
            code,reply=self.raw([],body=body)
            self.assertEqual(code,400)
            self.assertNotIn(b'PRIVATE',reply)
        self.assertEqual(self.request('admin','GET','/api/admin/profiles')[0],200)

    def test_truncated_body_does_not_mutate(self):
        import socket
        sock=socket.create_connection(('127.0.0.1',server.PORT),timeout=5)
        try:
            sock.sendall((f'POST /api/logout HTTP/1.0\r\nHost: 127.0.0.1:{server.PORT}\r\n'
                          f'Origin: http://127.0.0.1:{server.PORT}\r\nCookie: {self.cookies["admin"]}\r\n'
                          'Content-Type: application/json\r\nContent-Length: 20\r\n\r\n{}').encode())
            sock.shutdown(socket.SHUT_WR)
            reply=http.client.HTTPResponse(sock);reply.begin();reply.read()
            self.assertEqual(reply.status,400)
        finally:sock.close()
        self.assertEqual(self.request('admin','GET','/api/admin/profiles')[0],200)


if __name__ == '__main__':
    unittest.main()
