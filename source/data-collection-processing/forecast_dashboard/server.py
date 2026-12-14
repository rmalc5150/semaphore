"""Private dashboard and bounded worker controls."""
import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
from shutil import copyfileobj
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from urllib.parse import urlsplit

ASSETS={'/':('index.html','text/html; charset=utf-8'),
        '/semaphoreLogo.webp':('semaphoreLogo.webp','image/webp'),
        '/dashboard.css':('dashboard.css','text/css; charset=utf-8'),
        '/cockpit.js':('cockpit.js','text/javascript; charset=utf-8'),
        '/experiment_controls.js':('experiment_controls.js','text/javascript; charset=utf-8'),
        '/batch_controls.js':('batch_controls.js','text/javascript; charset=utf-8'),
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
        from cockpit import Cockpit
        cockpit = Cockpit(control_dir, feed)
    class Handler(BaseHTTPRequestHandler):
        server_version='SemaphoreDashboard'
        sys_version=''
        def headers_for(self,status,size,typ,download=None):
            self.send_response(status)
            self.send_header('Content-Type',typ)
            self.send_header('Content-Length',str(size))
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Security-Policy',CSP)
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('Referrer-Policy','no-referrer')
            if download:
                self.send_header('Content-Disposition',f'attachment; filename="{download}"')
            self.end_headers()
        def output(self,status,data,typ):
            self.headers_for(status,len(data),typ)
            if self.command!='HEAD':self.wfile.write(data)
        def do_GET(self):
            if not host_pattern.fullmatch(self.headers.get('Host','')):
                return self.output(403,b'Connect using the private loopback tunnel.','text/plain; charset=utf-8')
            url=urlsplit(self.path)
            path=url.path
            if path in files:return self.output(200,*files[path])
            if path=='/healthz':return self.output(200,b'{"service":"optima-forecast-dashboard","binding":"loopback"}','application/json')
            if path=='/api/cockpit' and cockpit:
                return self.send_json(200,{'token':token,'jobs':cockpit.jobs()})
            batch=re.fullmatch(r'/api/cockpit/metadata-batch/([a-f0-9]{32})',path)
            if batch and cockpit:
                request=cockpit.file(batch[1])
                result=request.with_name('metadata-results.jsonl')
                if request.is_file() and result.is_file():
                    job=json.loads(request.read_bytes())
                    if job['request']['action']=='metadata_batch' and job['state'] not in {'queued','running','cancelling'}:
                        with result.open('rb') as stream:
                            self.headers_for(200,result.stat().st_size,'application/x-ndjson; charset=utf-8',
                                             f'metadata-batch-{batch[1][:12]}.jsonl')
                            if self.command!='HEAD':
                                copyfileobj(stream,self.wfile,64*1024)
                        return
                return self.send_json(404,{'error':'This batch has no finished results.'})
            if path=='/api/datapoints' and len(self.path)<=1000:
                try:
                    with urlopen('http://127.0.0.1:8797/records?'+url.query,timeout=20) as result:
                        return self.send_json(200,json.loads(result.read(2*1024*1024)))
                except HTTPError as error:
                    with error:
                        return self.send_json(error.code,json.loads(error.read(4096)))
                except (URLError,OSError,ValueError):
                    return self.send_json(503,{'error':'The private record reader is unavailable.'})
            if path=='/api/snapshot':
                try:
                    body=feed.read_bytes()
                    if len(body)>4*1024*1024:raise ValueError('invalid telemetry size')
                    snapshot=json.loads(body)
                    if snapshot['schema_version']!=1:raise ValueError('unrecognized telemetry schema')
                    if cockpit:
                        snapshot=cockpit.snapshot(snapshot)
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
            if not cockpit or self.path not in {'/api/cockpit/jobs','/api/cockpit/cancel','/api/cockpit/configurations'}:
                return self.send_json(404,{'error':'Unknown cockpit endpoint'})
            try:
                size = int(self.headers.get('Content-Length',0))
                limit=32768 if self.path=='/api/cockpit/jobs' else 16384
                if not 0 < size <= limit or self.headers.get_content_type() != 'application/json' or self.headers.get('Transfer-Encoding'):
                    raise ValueError(f'Expected a JSON request of at most {limit//1024} KiB')
                self.connection.settimeout(5)
                request = json.loads(self.rfile.read(size))
                if self.path == '/api/cockpit/configurations':
                    return self.send_json(200,cockpit.configure(request))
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
