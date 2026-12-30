"""Finto database Turso per le prove: stessa API HTTP (/v2/pipeline), dati in un file SQLite locale.

Uso da solo (per provare a mano la versione online):  .venv/bin/python tests/fake_turso.py 8099 /tmp/prova.db
"""
from __future__ import annotations

import base64
import json
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "token-di-prova"


def _dec(v):
    kind = v["type"]
    if kind == "null":
        return None
    if kind == "integer":
        assert isinstance(v["value"], str), "gli interi viaggiano come testo"
        return int(v["value"])
    if kind == "blob":
        return base64.b64decode(v["base64"])
    return v["value"]


def _enc(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, bytes):
        return {"type": "blob", "base64": base64.b64encode(v).decode().rstrip("=")}
    return {"type": "text", "value": v}


def serve(path: str, port: int = 0) -> ThreadingHTTPServer:
    db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    lock = threading.Lock()

    def run(req):
        if req["type"] == "close":
            return {"type": "close"}
        if req["type"] == "sequence":
            db.executescript(req["sql"])
            return {"type": "sequence"}
        stmt = req["stmt"]
        if "named_args" in stmt:
            params = {a["name"].lstrip(":@$"): _dec(a["value"]) for a in stmt["named_args"]}
        else:
            params = [_dec(a) for a in stmt.get("args", [])]
        cur = db.execute(stmt["sql"], params)
        rows = [[_enc(v) for v in r] for r in cur.fetchall()]
        return {"type": "execute", "result": {
            "cols": [{"name": d[0]} for d in cur.description or []], "rows": rows,
            "affected_row_count": max(cur.rowcount, 0),
            "last_insert_rowid": str(cur.lastrowid) if cur.lastrowid else None}}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path != "/v2/pipeline" or self.headers.get("Authorization") != "Bearer " + TOKEN:
                return self._reply(401, {"error": "no"})
            results = []
            with lock:
                for req in json.loads(body)["requests"]:
                    try:
                        results.append({"type": "ok", "response": run(req)})
                    except sqlite3.Error as exc:
                        results.append({"type": "error", "error": {"message": str(exc)}})
            self._reply(200, {"baton": None, "base_url": None, "results": results})

        def _reply(self, status, data):
            out = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    serve(sys.argv[2], int(sys.argv[1]))
    print("finto Turso su http://127.0.0.1:%s (token: %s)" % (sys.argv[1], TOKEN))
    threading.Event().wait()
