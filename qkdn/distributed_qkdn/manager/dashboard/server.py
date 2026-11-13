"""Loopback-only HTTP viewer. All remote telemetry remains on authenticated PQC RPC."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading


class LocalHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, address, handler):
        self.admission = threading.BoundedSemaphore(32)
        super().__init__(address, handler)

    def process_request(self, request, address):
        if not self.admission.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.admission.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.admission.release()

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(3)
        return request, address


class Dashboard:
    def __init__(self, snapshot, port):
        self.snapshot, self.port = snapshot, port
        self.server, self.thread = None, None

    def start(self):
        owner = self
        root = Path(__file__).with_name('static')
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, data, kind='application/json'):
                self.send_response(code)
                self.send_header('Content-Type', kind+'; charset=utf-8')
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'")
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.headers.get('Host') not in (f'127.0.0.1:{owner.port}', f'localhost:{owner.port}'):
                    self.reply(403, b'{"message":"local Host required"}')
                    return
                if self.path == '/api/snapshot':
                    try:
                        data = json.dumps(owner.snapshot(), allow_nan=False).encode()
                        self.reply(200, data)
                    except (ValueError, RuntimeError):
                        self.reply(503, b'{"message":"snapshot unavailable"}')
                    return
                files = {'/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/style.css': ('style.css', 'text/css')}
                if self.path not in files:
                    self.reply(404, b'{"message":"not found"}')
                    return
                filename, kind = files[self.path]
                self.reply(200, (root/filename).read_bytes(), kind)

            def do_POST(self):
                self.reply(405, b'{"message":"read-only dashboard"}')

        self.server = LocalHTTPServer(('127.0.0.1', self.port), Handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .2}, name='dashboard-http')
        self.thread.start()

    def close(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.thread:
            self.thread.join(timeout=3)
