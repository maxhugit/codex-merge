"""Small authenticated, read-only status service; Python standard library only."""
from collections import defaultdict, deque
import hashlib
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

RUNTIME = Path('/run/codex-merge')
STATIC = Path(__file__).parent / 'web'
SESSION_SECONDS = 8 * 60 * 60


def make_session(key, now=None):
    expiry = str(int(time.time() if now is None else now) + SESSION_SECONDS)
    signature = hmac.new(key, expiry.encode(), hashlib.sha256).hexdigest()
    return expiry + '.' + signature


def valid_session(key, value, now=None):
    try:
        expiry, signature = value.split('.', 1)
        current = time.time() if now is None else now
        expected = hmac.new(key, expiry.encode(), hashlib.sha256).hexdigest()
        return current < int(expiry) <= current + SESSION_SECONDS and hmac.compare_digest(signature, expected)
    except (ValueError, TypeError, AttributeError):
        return False


class StatusServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, key):
        super().__init__(address, Handler)
        self.auth_key = key
        self.failures = defaultdict(deque)
        self.auth_lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = 'CodexMerge'

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_):
        # Never log passwords, request bodies, cookies or client-supplied URLs.
        pass

    def reply(self, status, content, content_type='application/json', cookie=None):
        if isinstance(content, dict):
            content = json.dumps(content).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(content)

    def authenticated(self):
        try:
            cookies = SimpleCookie(self.headers.get('Cookie', ''))
            value = cookies.get('merge_session')
            return bool(value and valid_session(self.server.auth_key, value.value))
        except Exception:
            return False

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ('/healthz', '/api/status'):
            if path == '/api/status' and not self.authenticated():
                self.reply(401, {'error': 'Authentification requise'})
                return
            try:
                status_file = RUNTIME / 'status.json'
                status = json.loads(status_file.read_text())
                fresh = time.time() - status_file.stat().st_mtime < 20
                if path == '/healthz':
                    healthy = status.get('healthy', False) and fresh
                    self.reply(200 if healthy else 503, {'status': 'ok' if healthy else 'unavailable'})
                else:
                    status['fresh'] = fresh
                    self.reply(200, status)
            except (OSError, ValueError):
                self.reply(503, {'error': 'Démarrage en cours'})
            return
        assets = {'/': ('index.html', 'text/html; charset=utf-8'),
                  '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                  '/style.css': ('style.css', 'text/css; charset=utf-8')}
        if path in assets:
            name, content_type = assets[path]
            self.reply(200, (STATIC / name).read_bytes(), content_type)
        else:
            self.reply(404, {'error': 'Introuvable'})

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ('/api/login', '/api/logout'):
            self.reply(404, {'error': 'Introuvable'})
            return
        # All state-changing browser requests must originate from this exact origin.
        origin = self.headers.get('Origin')
        if origin and urlsplit(origin).netloc != self.headers.get('Host'):
            self.reply(403, {'error': 'Origine refusée'})
            return
        if self.headers.get('Sec-Fetch-Site') == 'cross-site':
            self.reply(403, {'error': 'Origine refusée'})
            return
        if path == '/api/logout':
            self.reply(200, {'ok': True}, cookie='merge_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict')
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 4096 or self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                raise ValueError()
        except ValueError:
            self.close_connection = True
            self.reply(400, {'error': 'Requête invalide'})
            return
        address = self.client_address[0]
        now = time.monotonic()
        with self.server.auth_lock:
            failures = self.server.failures[address]
            while failures and now - failures[0] > 60:
                failures.popleft()
            limited = len(failures) >= 5
            # Bound memory even if many different client addresses attempt to log in.
            if len(self.server.failures) > 1024:
                self.server.failures.clear()
        if limited:
            self.close_connection = True
            self.reply(429, {'error': 'Réessaie dans une minute'})
            return
        try:
            body = json.loads(self.rfile.read(size))
            password = body.get('password', '')
            valid = isinstance(password, str) and hmac.compare_digest(
                hashlib.sha256(password.encode()).digest(), self.server.auth_key)
        except (ValueError, AttributeError):
            valid = False
        if not valid:
            with self.server.auth_lock:
                self.server.failures[address].append(now)
            self.reply(401, {'error': 'Mot de passe incorrect'})
            return
        with self.server.auth_lock:
            self.server.failures.pop(address, None)
        cookie = 'merge_session=' + make_session(self.server.auth_key) + '; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800'
        if os.environ.get('DASHBOARD_SECURE_COOKIE', 'false').lower() == 'true':
            cookie += '; Secure'
        self.reply(200, {'ok': True}, cookie=cookie)


if __name__ == '__main__':
    key = bytes.fromhex((RUNTIME / 'auth.key').read_text().strip())
    StatusServer(('0.0.0.0', int(os.environ.get('DASHBOARD_PORT', '8080'))), key).serve_forever()
