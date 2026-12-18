"""Minimal VSPC REST mock for SDK benchmarks: token, about, companies (offset/limit paging in the data/meta envelope).

Usage: python mock_vspc.py PORT [COMPANIES]
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(sys.argv[1])
COMPANIES = int(sys.argv[2]) if len(sys.argv) > 2 else 200
STATUSES = ["Active", "Active", "Disabled", "Expired"]

COMPANY_LIST = [
    {
        "instanceUid": f"00000000-0000-4000-8000-{i:012d}",
        "name": f"Tenant {i:03d} Holdings",
        "status": STATUSES[i % len(STATUSES)],
        "resellerUid": None if i % 3 else "00000000-0000-4000-9000-000000000001",
        "subscriptionPlanUid": f"00000000-0000-4000-a000-{i % 7:012d}",
        "isRestAccessEnabled": bool(i % 2),
        "isAlarmDetectEnabled": True,
        "companyServices": {"hostedServices": {}, "remoteServices": {}},
        "loginUrl": f"https://vspc.example.com/tenant{i:03d}",
        "ownerCredentials": {"userName": f"tenant{i:03d}\\owner"},
    }
    for i in range(COMPANIES)
]

TOKEN = json.dumps(
    {
        "access_token": "bench-access",
        "token_type": "bearer",
        "refresh_token": "bench-refresh",
        "expires_in": 900,
    }
).encode()

NOT_FOUND = b'{"data":null,"errors":[{"message":"no route","type":"error","code":404}]}'


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002  # quiet
        pass

    def _send(self, code, body=b"", ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _drain(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)

    def do_POST(self):
        self._drain()
        if urlparse(self.path).path == "/api/v3/token":
            return self._send(200, TOKEN)
        self._send(404, NOT_FOUND)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/v3/about":
            if "Authorization" not in self.headers:
                return self._send(401, b'{"errors":[{"message":"Unauthorized","type":"error","code":401}]}')
            return self._send(200, b'{"data":{"serverVersion":"9.3.0.100","installationId":"x"}}')
        if u.path == "/api/v3/organizations/companies":
            q = {k.lower(): v[0] for k, v in parse_qs(u.query).items()}
            offset = int(q.get("offset", "0"))
            limit = min(int(q.get("limit", "100")), 500)
            page = COMPANY_LIST[offset : offset + limit]
            meta = {"pagingInfo": {"total": len(COMPANY_LIST), "count": len(page), "offset": offset}}
            return self._send(200, json.dumps({"data": page, "meta": meta, "errors": None}).encode())
        self._send(404, NOT_FOUND)


ThreadingHTTPServer.daemon_threads = True
ThreadingHTTPServer.request_queue_size = 256
ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
