"""Authenticated local TimeTracker API transport; Docker credentials stay in the container."""
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request


# Static program: credentials remain in the container and never cross stdout.
RPC = '''import json,os,sys,urllib.request,urllib.error
p=json.load(sys.stdin)
key=os.environ.get("HERMES_API_KEY")
if not key: raise SystemExit("HERMES_API_KEY unavailable")
req=urllib.request.Request("http://127.0.0.1:8000/api/v1/"+p["path"],method=p["method"],headers={"X-API-Key":key,"Content-Type":"application/json"},data=json.dumps(p["body"]).encode() if p["body"] is not None else None)
try:
 with urllib.request.urlopen(req,timeout=20) as r:
  raw=r.read()
  print(raw.decode() if raw else "null")
except urllib.error.HTTPError as e:
 print(json.dumps({"http_error":e.code,"detail":e.read().decode()}));sys.exit(1)
'''


class ApiError(RuntimeError):
    def __init__(self, status, detail):
        self.status = status
        super().__init__(f'HTTP {status}: {detail}')


class Client:
    def __init__(self, container=False, base='http://localhost:8080/api/v1'):
        self.container, self.base = container, base.rstrip('/')

    def request(self, path, method='GET', body=None):
        if self.container:
            result = subprocess.run(['docker', 'exec', '-i', 'timetracker_backend', 'python', '-c', RPC],
                                    input=json.dumps(dict(path=path,method=method,body=body)),
                                    text=True,capture_output=True,timeout=35)
            if result.returncode:
                try:
                    error = json.loads(result.stdout)
                except ValueError:
                    error = None
                if isinstance(error, dict) and 'http_error' in error:
                    raise ApiError(error['http_error'], error.get('detail', ''))
                raise RuntimeError(result.stdout or result.stderr or 'Container API request failed')
            return json.loads(result.stdout)
        key = os.environ.get('HERMES_API_KEY')
        if not key:
            raise ValueError('Set HERMES_API_KEY or use --container; do not pass credentials as arguments')
        req = urllib.request.Request(self.base+'/'+path,method=method,
              headers={'X-API-Key':key,'Content-Type':'application/json'},
              data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req,timeout=20) as r:
                raw=r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raise ApiError(exc.code, exc.read().decode()) from None

    def list(self, path, **params):
        result, seen = [], set()
        for skip in range(0,100000,100):
            page=self.request(path+'?'+urllib.parse.urlencode(dict(params,limit=100,skip=skip)))
            if not isinstance(page,list): raise ValueError('Expected array response')
            for item in page:
                if item['id'] in seen: raise ValueError('Pagination changed; retry query')
                seen.add(item['id'])
            result.extend(page)
            if len(page)<100: return result
        raise ValueError('Incomplete pagination; no partial result returned')
