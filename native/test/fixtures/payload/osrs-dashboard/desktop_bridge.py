import base64
import json
import sys


for line in sys.stdin:
    request = json.loads(line)
    if request['path'] == '/crash':
        sys.exit(7)
    if request['path'] == '/wait':
        continue  # Deliberately omit a reply, independent of host scheduling.
    headers = {'Content-Type': 'application/json'}
    body = json.dumps({k: request[k] for k in ('method', 'path', 'body')}, ensure_ascii=False)
    # Match the DOM/transport shape with no live player state or Python network calls.
    if request['path'] == '/api/desktop-health':
        body = json.dumps(sys.argv[1:])
    if request['path'] in ('/', '/map/'):
        headers['Content-Type'] = 'text/html; charset=utf-8'
        body = ('<!doctype html><meta charset=utf-8><title>Fixture dashboard</title>'
                '<body style="background:#17140f;color:#ddc990;font:25px system-ui">'
                '<h1>OSRS Dashboard</h1><p>Deterministic shell test fixture</p>'
                '<iframe title="Map" src="/map/"></iframe></body>') if request['path'] == '/' else (
                    '<!doctype html><title>Fixture map</title><p>Map fixture</p>')
    print(json.dumps(dict(id=request['id'], status=200, headers=headers,
                          body=base64.b64encode(body.encode('utf-8')).decode('ascii'))), flush=True)
