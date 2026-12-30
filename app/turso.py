"""Database online: Turso (SQLite in cloud) usato con la sola libreria standard, tramite la sua API HTTP.

Offre il sottoinsieme di sqlite3 che la piattaforma usa (execute, executescript, commit, close; righe leggibili per
nome o posizione). Ogni istruzione è salvata subito: commit() non fa nulla.
"""
from __future__ import annotations

import base64
import http.client
import json
import time
import urllib.parse


class DBError(Exception):
    pass


class Row:
    __slots__ = ("_index", "_values")

    def __init__(self, index: dict, values: list):
        self._index, self._values = index, values

    def __getitem__(self, key):
        return self._values[self._index[key]] if isinstance(key, str) else self._values[key]

    def keys(self):
        return list(self._index)

    def __len__(self):
        return len(self._values)

    def __iter__(self):
        return iter(self._values)


class Cursor:
    def __init__(self, rows: list, rowcount: int, lastrowid):
        self._rows, self.rowcount, self.lastrowid = iter(rows), rowcount, lastrowid

    def fetchone(self):
        return next(self._rows, None)

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return self._rows


def _encode(v) -> dict:
    if v is None:
        return {"type": "null"}
    if isinstance(v, int):                       # anche True/False
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"type": "blob", "base64": base64.b64encode(bytes(v)).decode("ascii")}
    return {"type": "text", "value": str(v)}


def _decode(v: dict):
    kind = v.get("type")
    if kind == "null":
        return None
    if kind == "integer":
        return int(v["value"])
    if kind == "float":
        return float(v["value"])
    if kind == "blob":
        data = v.get("base64", "")
        return base64.b64decode(data + "=" * (-len(data) % 4))
    return v["value"]


class Connection:
    def __init__(self, url: str, token: str, timeout: int = 30):
        parts = urllib.parse.urlsplit(url.strip().replace("libsql://", "https://", 1))
        if parts.scheme not in ("https", "http") or not parts.netloc:
            raise DBError("TURSO_DATABASE_URL non è un indirizzo valido.")
        if parts.scheme == "http" and parts.hostname not in ("127.0.0.1", "localhost"):
            raise DBError("Il database va raggiunto in modo cifrato (libsql:// o https://).")
        self._scheme, self._netloc, self._token, self._timeout = parts.scheme, parts.netloc, token, timeout
        self._http = None
        self._used_at = 0.0

    # -- trasporto -------------------------------------------------------------
    def _open(self):
        if self._http is not None and time.monotonic() - self._used_at > 5:
            self.close()                         # una connessione rimasta ferma può essere già chiusa dall'altra parte
        if self._http is None:
            cls = http.client.HTTPSConnection if self._scheme == "https" else http.client.HTTPConnection
            self._http = cls(self._netloc, timeout=self._timeout)
        return self._http

    def _send(self, body: bytes):
        conn = self._open()
        conn.request("POST", "/v2/pipeline", body=body,
                     headers={"Authorization": "Bearer " + self._token, "Content-Type": "application/json"})
        resp = conn.getresponse()
        data = resp.read()
        self._used_at = time.monotonic()
        return resp.status, data

    def _pipeline(self, requests: list, read_only: bool = False) -> list:
        body = json.dumps({"requests": requests + [{"type": "close"}]}).encode("utf-8")
        for attempt in (1, 2):
            try:
                status, data = self._send(body)
                break
            except (OSError, http.client.HTTPException) as exc:
                self.close()
                if attempt == 2 or not read_only:        # una scrittura non si ripete alla cieca
                    raise DBError("Connessione con il database interrotta (%s)." % type(exc).__name__) from None
        if status != 200:
            raise DBError("Il database ha risposto con errore %d: controlla TURSO_DATABASE_URL e TURSO_AUTH_TOKEN." % status)
        results = json.loads(data).get("results") or []
        for res in results:
            if res.get("type") == "error":
                raise DBError("Database: %s" % (res.get("error") or {}).get("message", "errore sconosciuto"))
        return results

    # -- interfaccia tipo sqlite3 ------------------------------------------------
    def execute(self, sql: str, params=()) -> Cursor:
        stmt: dict = {"sql": sql}
        if isinstance(params, dict):
            stmt["named_args"] = [{"name": ":" + k, "value": _encode(v)} for k, v in params.items()]
        elif params:
            stmt["args"] = [_encode(v) for v in params]
        read_only = sql.lstrip()[:6].upper() == "SELECT"
        result = self._pipeline([{"type": "execute", "stmt": stmt}], read_only)[0]["response"]["result"]
        index = {c.get("name"): i for i, c in enumerate(result.get("cols") or [])}
        rows = [Row(index, [_decode(v) for v in r]) for r in result.get("rows") or []]
        last = result.get("last_insert_rowid")
        return Cursor(rows, int(result.get("affected_row_count") or 0), int(last) if last is not None else None)

    def executescript(self, sql: str) -> None:
        self._pipeline([{"type": "sequence", "sql": sql}])

    def commit(self) -> None:
        pass

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None
