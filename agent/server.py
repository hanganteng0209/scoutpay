#!/usr/bin/env python3
"""
ScoutPay vetting agent HTTP API — stdlib only (http.server), one command:

    python3 server.py            # listens on $PORT (default 8787)

Endpoints:
    GET  /health          -> {"status": "ok", "anchor": {...}}
    GET  /                -> tiny HTML form (paste a link, get a verdict)
    POST /vet             -> {"url": "..."} or {"input": "...", "chain": "base",
                              "job_id": 1, "anchor": true}
                             returns the verdict JSON; when "anchor": true and
                             "job_id" is given, also anchors the report hash
                             (dry-run unless contract + keys + stellar CLI
                             are configured — see anchor.py).
    GET  /reports/<hash>  -> a previously saved report JSON

No auth, no paid APIs, testnet only. This is a hackathon demo service —
put it behind your own gateway before exposing it publicly.
"""

from __future__ import annotations

import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anchor
import vetting

BASE_DIR = Path(__file__).resolve().parent
PORT = int(os.environ.get("PORT", "8787"))

INDEX_HTML = """<!doctype html><html><head><meta charset="utf-8">
<title>ScoutPay — vet before you ape</title>
<style>body{font-family:system-ui;max-width:720px;margin:40px auto;padding:0 16px}
input{width:100%;padding:10px;font-size:16px}button{padding:10px 18px;font-size:16px}
pre{background:#111;color:#eee;padding:16px;overflow:auto;border-radius:8px}
.badge{display:inline-block;padding:4px 12px;border-radius:999px;color:#fff}
.p{background:#1a7f37}.s{background:#b42318}</style></head><body>
<h1>ScoutPay vetting agent</h1>
<p>Paste a project/token link (X post, site, token page) or a contract
address. Rule-based checklist → <b>Potential</b> / <b>Skip</b> with evidence.
Testnet demo — not financial advice.</p>
<input id="u" placeholder="https://… or 0x…">
<p><button onclick="go()">Vet it</button> <span id="v"></span></p>
<pre id="o">Verdict JSON will appear here.</pre>
<script>
async function go(){
  const u=document.getElementById('u').value.trim();
  document.getElementById('o').textContent='Vetting…';
  const r=await fetch('/vet',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({url:u})});
  const d=await r.json();
  document.getElementById('v').innerHTML='<span class="badge '+(d.verdict==='Potential'?'p':'s')+'">'
    +d.verdict+' · '+d.score+'/100</span>';
  document.getElementById('o').textContent=JSON.stringify(d,null,2);
}
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ScoutPayAgent/0.1"

    def log_message(self, fmt, *args):  # keep logs one-line
        print(f"{self.address_string()} {fmt % args}")

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict):
        self._send(code, json.dumps(obj, indent=2).encode())

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, INDEX_HTML.encode(), "text/html; charset=utf-8")
        elif self.path == "/health":
            self._json(200, {"status": "ok", "service": "scoutpay-vetting",
                             "anchor": anchor.status()})
        elif self.path.startswith("/reports/"):
            h = self.path.rsplit("/", 1)[-1]
            if re.fullmatch(r"[0-9a-f]{64}", h):
                p = BASE_DIR / "reports" / f"{h}.json"
                if p.exists():
                    self._send(200, p.read_bytes())
                    return
            self._json(404, {"error": "report not found"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/vet":
            self._json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._json(400, {"error": "invalid JSON body"})
            return
        raw = payload.get("url") or payload.get("input") or ""
        if not str(raw).strip():
            self._json(400, {"error": "provide {\"url\": \"...\"}"})
            return
        try:
            report = vetting.vet(str(raw), payload.get("chain"))
        except Exception as e:  # noqa: BLE001 — surface, never fake a verdict
            self._json(500, {"error": f"vetting failed: {type(e).__name__}: {e}"})
            return
        if payload.get("anchor") and payload.get("job_id") is not None:
            try:
                report["anchor"] = anchor.anchor_report(
                    report, int(payload["job_id"]),
                    dry_run=bool(payload.get("dry_run", False)))
            except Exception as e:  # noqa: BLE001
                report["anchor"] = {"submitted": False, "error": str(e)}
        self._json(200, report)


def main():
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"ScoutPay vetting agent on http://0.0.0.0:{PORT}  (POST /vet, GET /health)")
    print(f"anchor: {json.dumps(anchor.status())}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
