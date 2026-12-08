"""Serve the saved register on the project host without the ACORN workspace service."""
import argparse
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from urllib.parse import urlsplit
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser

import api


class RegisterHandler(BaseHTTPRequestHandler):
    def trusted(self):
        if self.server.owner and self.headers.get_all('Tailscale-User-Login') != [self.server.owner]:
            return False
        return self.headers.get('Host') in self.server.hosts and (
            self.headers.get('Sec-Fetch-Site') != 'cross-site'
            or self.headers.get('Sec-Fetch-Mode') == 'navigate'
        )

    def headers_out(self, status, mime, length, extra=None):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(length))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def reply(self, data, status=200):
        body = json.dumps(data).encode()
        self.headers_out(status, 'application/json; charset=utf-8', len(body))
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/' and self.trusted():
            self.headers_out(302, 'text/plain', 0, {'Location': '/js/'})
        elif not api.handle(self, 'GET'):
            self.reply({'error': 'Page not found.'}, 404)

    def do_POST(self):
        if not api.handle(self, 'POST'):
            self.reply({'error': 'Page not found.'}, 404)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--open', action='store_true', help='Open the register in a browser.')
    parser.add_argument('--port', type=int, default=8766, help='Loopback port (default 8766).')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('Port must be between 1 and 65535.')
    if 'JOB_SEARCH_ORIGIN' not in os.environ:
        api.ORIGIN = f'http://127.0.0.1:{args.port}'
    api.check_live_workspace()
    page = api.ORIGIN + '/js/'
    owner = os.environ.get('JOB_SEARCH_OWNER', '').strip()
    origins = api.register_origins()
    remote = any(urlsplit(origin).hostname not in ('127.0.0.1', 'localhost', '::1') for origin in origins)
    if remote and (not owner or urlsplit(api.ORIGIN).scheme != 'https'):
        raise SystemExit('Configure an HTTPS origin and owner login for Tailscale Serve.')
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), RegisterHandler)
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        try:
            with urlopen(api.ORIGIN + '/api/js/state', timeout=5) as response:
                workspace = json.load(response).get('applicationWorkspace', {})
        except (ValueError, OSError, URLError):
            workspace = {}
        if workspace.get('path') != str(api.PROJECT):
            raise SystemExit(f'Port {args.port} is in use by another service.')
        if args.open:
            webbrowser.open(page)
        print('The register is already running at ' + page)
        return
    server.owner = owner
    server.hosts = {urlsplit(origin).netloc for origin in origins} | {f'127.0.0.1:{args.port}'}
    with server:
        if args.open:
            webbrowser.open(page)
        print('Job Search is running at ' + page, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
