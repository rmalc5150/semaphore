"""Private dashboard and bounded worker controls."""
import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

ASSETS={'/':('index.html','text/html; charset=utf-8'),
        '/semaphoreLogo.webp':('semaphoreLogo.webp','image/webp'),
        '/dashboard.css':('dashboard.css','text/css; charset=utf-8'),
        '/cockpit.js':('cockpit.js','text/javascript; charset=utf-8'),
        '/dashboard.js':('dashboard.js','text/javascript; charset=utf-8')}
DIAGRAM = re.compile(r'[1-9]\d{0,5}-r[1-9]\d{0,5}-[a-f0-9]{12}\.(svg|mmd)\Z')
CSP="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"


def serve(feed,port,control_dir=None):
    home=Path(__file__).resolve().parent
    files={p:((home/name).read_bytes(),typ) for p,(name,typ) in ASSETS.items()}
    for diagram in (home/'diagrams').glob('*'):
        if DIAGRAM.fullmatch(diagram.name):
            media = 'image/svg+xml' if diagram.suffix == '.svg' else 'text/plain; charset=utf-8'
            files['/diagrams/'+diagram.name] = (diagram.read_bytes(), media)
    host_pattern=re.compile(r'(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?\Z',re.I)
    cockpit = None
    token = secrets.token_urlsafe(32)
    if control_dir:
        from cockpit import Cockpit, RUNNABLE
        cockpit = Cockpit(control_dir, feed)
    class Handler(BaseHTTPRequestHandler):
        server_version='SemaphoreDashboard'
        sys_version=''
        def output(self,status,data,typ):
            self.send_response(status)
            self.send_header('Content-Type',typ)
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Security-Policy',CSP)
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('Referrer-Policy','no-referrer')
            self.end_headers()
            if self.command!='HEAD':self.wfile.write(data)
        def do_GET(self):
            if not host_pattern.fullmatch(self.headers.get('Host','')):
                return self.output(403,b'Connect using the private loopback tunnel.','text/plain; charset=utf-8')
            path=urlsplit(self.path).path
            if path in files:return self.output(200,*files[path])
            if path=='/healthz':return self.output(200,b'{"service":"optima-forecast-dashboard","binding":"loopback"}','application/json')
            if path=='/api/cockpit' and cockpit:
                return self.send_json(200,{'token':token,'runnable':{key:sorted(stages) for key,stages in RUNNABLE.items()},'jobs':cockpit.jobs()})
            if path=='/api/snapshot':
                try:
                    body=feed.read_bytes()
                    if len(body)>4*1024*1024:raise ValueError('invalid telemetry size')
                    snapshot=json.loads(body)
                    if snapshot['schema_version']!=1:raise ValueError('unrecognized telemetry schema')
                    now=datetime.now(timezone.utc)
                    delta=now-datetime.fromisoformat(snapshot['synced_at'])
                    snapshot.update(component='m7i dashboard',server_at=now.isoformat(timespec='seconds'),
                                    feed_age_seconds=max(0,int(delta.total_seconds())))
                    data=json.dumps(snapshot,ensure_ascii=False,separators=(',',':')).encode('utf-8')
                except (OSError,ValueError,KeyError,TypeError):
                    return self.output(503,b'{"status":"waiting_for_controller_feed"}','application/json')
                return self.output(200,data,'application/json; charset=utf-8')
            return self.output(404,b'Not found','text/plain; charset=utf-8')
        def send_json(self,status,body):
            return self.output(status,json.dumps(body,allow_nan=False).encode(),'application/json; charset=utf-8')
        def do_POST(self):
            host = self.headers.get('Host','')
            if (not host_pattern.fullmatch(host) or self.headers.get('Origin') != 'http://' + host
                    or not secrets.compare_digest(self.headers.get('X-Optima-Cockpit','').encode(),token.encode())):
                return self.send_json(403,{'error':'Open the private dashboard through its localhost tunnel.'})
            if not cockpit or self.path not in {'/api/cockpit/jobs','/api/cockpit/cancel'}:
                return self.send_json(404,{'error':'Unknown cockpit endpoint'})
            try:
                size = int(self.headers.get('Content-Length',0))
                if not 0 < size <= 16384 or self.headers.get_content_type() != 'application/json' or self.headers.get('Transfer-Encoding'):
                    raise ValueError('Expected a JSON request of at most 16 KiB')
                self.connection.settimeout(5)
                request = json.loads(self.rfile.read(size))
                if self.path.endswith('/cancel'):
                    return self.send_json(200,cockpit.cancel(request['id']))
                return self.send_json(202,cockpit.submit(request))
            except (ValueError, TypeError, KeyError, TimeoutError) as error:
                return self.send_json(400,{'error':str(error)[:300]})
        def do_HEAD(self):self.do_GET()
        def log_message(self, fmt, *args):
            if len(args)>1 and str(args[1]) not in {'200','304'}:super().log_message(fmt,*args)
    http=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    print(f'Private dashboard listening on 127.0.0.1:{port}',flush=True)
    http.serve_forever(poll_interval=.25)


if __name__=='__main__':
    arg=argparse.ArgumentParser()
    arg.add_argument('--feed',required=True,type=Path)
    arg.add_argument('--port',type=int,default=8796)
    arg.add_argument('--control-dir',type=Path)
    a=arg.parse_args()
    serve(a.feed,a.port,a.control_dir)
