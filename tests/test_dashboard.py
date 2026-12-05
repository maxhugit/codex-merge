import hashlib
import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'container' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dashboard = load('dashboard')
supervisor = load('supervisor')


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        dashboard.RUNTIME = Path(self.temporary.name)
        (dashboard.RUNTIME / 'status.json').write_text(json.dumps({'healthy': True, 'hostname': 'private-host'}))
        self.password = 'test-only-generated-password-not-a-credential'
        self.key = hashlib.sha256(self.password.encode()).digest()
        self.server = dashboard.StatusServer(('127.0.0.1', 0), self.key)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        payload = json.dumps(body) if body is not None else None
        request_headers = {'Content-Type': 'application/json', **(headers or {})}
        connection.request(method, path, payload, request_headers)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_authentication_and_health_privacy(self):
        status, _, body = self.request('GET', '/healthz')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {'status': 'ok'})
        self.assertEqual(self.request('GET', '/api/status')[0], 401)
        status, headers, body = self.request('POST', '/api/login', {'password': self.password})
        self.assertEqual(status, 200)
        self.assertNotIn(self.password.encode(), body)
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.assertIn('SameSite=Strict', headers['Set-Cookie'])
        cookie = headers['Set-Cookie'].split(';')[0]
        status, _, body = self.request('GET', '/api/status', headers={'Cookie': cookie})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['hostname'], 'private-host')

    def test_cookie_tamper_expiry_and_rotation(self):
        cookie = dashboard.make_session(self.key, now=1000)
        self.assertTrue(dashboard.valid_session(self.key, cookie, now=1001))
        self.assertFalse(dashboard.valid_session(self.key, cookie + 'a', now=1001))
        self.assertFalse(dashboard.valid_session(self.key, cookie, now=1000 + dashboard.SESSION_SECONDS))
        self.assertFalse(dashboard.valid_session(b'changed', cookie, now=1001))

    def test_csrf_traversal_and_login_throttling(self):
        self.assertEqual(self.request('POST', '/api/login', {'password': self.password},
                                     {'Origin': 'https://other.invalid'})[0], 403)
        self.assertEqual(self.request('GET', '/../../config/dashboard.token')[0], 404)
        for _ in range(5):
            self.assertEqual(self.request('POST', '/api/login', {'password': 'wrong'})[0], 401)
        self.assertEqual(self.request('POST', '/api/login', {'password': self.password})[0], 429)

    def test_stale_health_is_unavailable(self):
        import os
        os.utime(dashboard.RUNTIME / 'status.json', (1, 1))
        self.assertEqual(self.request('GET', '/healthz')[0], 503)

    def test_tracks_authenticated_noninteractive_ssh(self):
        rows = [(10, 1, 50, 'sshd: codex [priv]'), (11, 10, 48, 'sshd: codex@notty'),
                (12, 1, 20, 'sshd: unknown [preauth]')]
        sockets = 'ESTAB 0 0 172.17.0.2:22 192.0.2.10:42300 users:(("sshd",pid=10,fd=4))'
        self.assertEqual(supervisor.ssh_sessions(rows, sockets), [
            {'id': 11, 'user': 'codex', 'remote': '192.0.2.10:42300', 'terminal': 'notty', 'seconds': 48}])

    def test_peer_when_docker_hides_socket_processes(self):
        rows = [(10, 1, 50, 'sshd: codex [priv]'), (11, 10, 48, 'sshd: codex@notty'),
                (12, 11, 45, 'node /usr/local/bin/codex app-server')]
        sockets = 'ESTAB 0 0 172.17.0.2:22 192.0.2.10:42300'
        sessions = supervisor.ssh_sessions(rows, sockets, {'12': '192.0.2.10:42300'})
        self.assertEqual(sessions[0]['remote'], '192.0.2.10:42300')

    def test_mobile_status_rejects_malformed_and_private_fields(self):
        path = dashboard.RUNTIME / 'mobile.json'
        for value in ([], 'private', {'state': []}):
            path.write_text(json.dumps(value))
            self.assertIsNone(supervisor.mobile_status(path))
        path.write_text(json.dumps({'enabled': True, 'connected': True,
                                   'state': 'PRIVATE-TOKEN', 'updated_at': 123,
                                   'manualPairingCode': 'PRIVATE-CODE'}))
        result = supervisor.mobile_status(path)
        self.assertTrue(result['connected'])
        self.assertEqual(result['state'], 'error')
        self.assertNotIn('PRIVATE', json.dumps(result))


if __name__ == '__main__':
    unittest.main()
