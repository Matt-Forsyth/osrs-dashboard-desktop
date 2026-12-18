"""Optional Tailscale distribution endpoint; not used to run either desktop app."""
from argparse import ArgumentParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
from os import fstat
from pathlib import Path
import re
from shutil import copyfileobj

BASE = '/osrs-dashboard-desktop/'
TAILNET = IPv4Network('100.64.0.0/10')


def routes(root):
    root = root.resolve()
    metadata = root/'update-manifest.json'
    manifest = json.loads(metadata.read_text(encoding='utf-8'))
    version = manifest['version']
    if not re.fullmatch(r'(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}', version):
        raise ValueError('Invalid release version.')
    tag = f'v{version}'
    endpoints = {BASE+'update-manifest.json': metadata, BASE+'update-manifest.sig': root/'update-manifest.sig'}
    for asset in manifest['assets']:
        name = asset['name']
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{3,159}', name):
            raise ValueError('Invalid asset filename.')
        path = root/tag/name
        endpoints[f'{BASE}{tag}/{name}'] = path
        platform, arch = asset['platform'], asset['arch']
        if (platform, arch) == ('win32', 'x64'):
            endpoints['/download'] = path
        elif (platform, arch) == ('darwin', 'arm64'):
            endpoints['/download-mac'] = path
    if any(not path.is_file() or path.resolve() != path for path in endpoints.values()):
        raise ValueError('A release asset is missing or not a regular file in the release tree.')
    return endpoints


def links():
    return b'''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>OSRS Dashboard</title>
<style>html{color-scheme:dark;background:#111315;color:#ece8de;font:1rem/1.6 system-ui}main{max-width:35rem;margin:10vh auto;padding:0 1rem}h1{font-family:Georgia,serif}a{color:#e5ba72}.btn{display:inline-block;background:#e5ba72;color:#111315;padding:.65rem .85rem;margin:.25rem .25rem .25rem 0;border-radius:.35rem;text-decoration:none;font-weight:bold}li+li{margin-top:.5rem}</style>
<main><h1>OSRS Dashboard</h1><p>Desktop apps. No command file or browser needed to run them.</p>
<p><a class="btn" href="/download" download>Download for Windows x64</a>
<a class="btn" href="/download-mac" download>Download for Apple Silicon Mac</a></p>
<ol><li>Install <a href="https://runelite.net/plugin-hub/show/character-snapshot">Character Snapshot</a> from RuneLite's Plugin Hub.</li>
<li>Log in and open your bank once.</li>
<li>Extract the full ZIP; on Windows, open <strong>OSRS Dashboard.exe</strong> inside the extracted folder. On Mac, open <strong>OSRS Dashboard.app</strong>.</li></ol></main></html>'''


class MirrorHandler(BaseHTTPRequestHandler):
    server: 'MirrorServer'
    def respond(self, code, size, mime, filename=None):
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(size))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        if filename:
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
        self.end_headers()

    def reply(self, code, body, mime='text/plain; charset=utf-8'):
        self.respond(code, len(body), mime)
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_GET(self):
        # Actual TCP source only; never trust forwarded addresses.
        if self.client_address[0] not in self.server.allowed:
            return self.reply(403, b'Not shared with this device.')
        if self.path == '/':
            return self.reply(200, links(), 'text/html; charset=utf-8')
        path = self.server.routes.get(self.path)
        if path is None:
            return self.reply(404, b'Not found.')
        try:
            handle = path.open('rb')
        except OSError:
            return self.reply(503, b'Not available.')
        mime = {'.zip': 'application/zip', '.json': 'application/json'}.get(path.suffix, 'application/octet-stream')
        try:
            with handle:
                self.respond(200, fstat(handle.fileno()).st_size, mime, path.name if path.suffix == '.zip' else None)
                if self.command != 'HEAD':
                    copyfileobj(handle, self.wfile, length=256*1024)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    do_HEAD = do_GET


class MirrorServer(ThreadingHTTPServer):
    def __init__(self, address, allowed, endpoints):
        self.allowed = frozenset(allowed)
        self.routes = endpoints
        super().__init__(address, MirrorHandler)


def main():
    cli = ArgumentParser(description=__doc__)
    cli.add_argument('--listen', required=True, type=IPv4Address)
    cli.add_argument('--peer', required=True, type=IPv4Address)
    cli.add_argument('--port', type=int, default=8877)
    cli.add_argument('--release', required=True, type=Path)
    args = cli.parse_args()
    if args.listen not in TAILNET or args.peer not in TAILNET:
        cli.error('Bind only to the intended Tailscale addresses.')
    listen, peer = str(args.listen), str(args.peer)
    with MirrorServer((listen, args.port), {listen, peer}, routes(args.release)) as server:
        print(f'http://{listen}:{server.server_port}/', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
