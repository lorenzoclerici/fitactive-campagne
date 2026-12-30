"""Client minimale per la Graph API di Meta (solo libreria standard) e client di simulazione.

Il token si legge da .env ogni volta che serve: non viene mai scritto nel database né nei log.
Viaggia nell'header Authorization, mai nell'URL.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import mimetypes
import os
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GRAPH = "https://graph.facebook.com"
DEFAULT_API_VERSION = "v26.0"   # verificata il 25/11/2026 (le versioni più vecchie sono scadute o vengono aggiornate da Meta)
RATE_CODES = {4, 17, 32, 613, 80000, 80001, 80003, 80004, 80005, 80006, 80008, 80014}


class MetaError(Exception):
    """ambiguous=True: la richiesta potrebbe essere stata eseguita da Meta anche se non abbiamo avuto risposta."""
    def __init__(self, message: str, code=None, subcode=None, rate_limited: bool = False, ambiguous: bool = False):
        super().__init__(message)
        self.code, self.subcode, self.rate_limited, self.ambiguous = code, subcode, rate_limited, ambiguous


def read_env(root: Path) -> dict:
    # online non c'è il file .env: i valori arrivano dalle variabili di ambiente del server
    out: dict = {k: os.environ[k].strip() for k in ("META_ACCESS_TOKEN", "META_API_VERSION") if os.environ.get(k)}
    f = Path(root) / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _enc(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    return str(v)


class MetaClient:
    simulated = False

    def __init__(self, token: str, version: str = DEFAULT_API_VERSION, rate_waits=(90, 180, 270), timeout: int = 90):
        if not token:
            raise MetaError("Token Meta mancante (META_ACCESS_TOKEN): va in .env in locale, "
                            "nelle variabili di ambiente del server online.")
        self._token = token
        self.version = version or DEFAULT_API_VERSION
        # online ogni richiesta ha un tempo massimo: si aspetta meno quando Meta chiede una pausa
        self.rate_waits, self.timeout = tuple(rate_waits), timeout

    # -- basso livello ---------------------------------------------------------
    def _request(self, method: str, path: str, params=None, fields=None, files=None):
        url = "%s/%s/%s" % (GRAPH, self.version, path.lstrip("/"))
        headers = {"Authorization": "Bearer " + self._token}
        body = None
        if method == "GET" and params:
            url += "?" + urllib.parse.urlencode({k: _enc(v) for k, v in params.items()})
        elif method == "POST":
            if files:
                boundary = "----fit" + secrets.token_hex(12)
                parts = []
                for k, v in (fields or {}).items():
                    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, _enc(v))).encode())
                for k, (fname, content, ctype) in files.items():
                    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
                                  % (boundary, k, fname, ctype)).encode() + content + b"\r\n")
                parts.append(("--%s--\r\n" % boundary).encode())
                body = b"".join(parts)
                headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
            else:
                body = urllib.parse.urlencode({k: _enc(v) for k, v in (fields or {}).items() if v is not None}).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            try:
                err = json.load(exc).get("error", {})
            except Exception:
                err = {}
            code, sub = err.get("code"), err.get("error_subcode")
            msg = err.get("error_user_msg") or err.get("message") or str(exc.reason)
            title = err.get("error_user_title")
            text = ("%s: %s" % (title, msg)) if title else msg
            raise MetaError("%s (codice %s%s)" % (text, code, "/%s" % sub if sub else ""), code, sub,
                            rate_limited=code in RATE_CODES,
                            ambiguous=(method == "POST" and exc.code >= 500)) from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, http.client.HTTPException, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise MetaError("Connessione con Meta interrotta o troppo lenta (%s)." % reason,
                            ambiguous=(method == "POST")) from None

    def _with_retry(self, method, path, params=None, fields=None, files=None):
        waited = 0
        for attempt in range(4):
            try:
                return self._request(method, path, params, fields, files)
            except MetaError as exc:
                if exc.rate_limited and waited < len(self.rate_waits) and attempt < 3:
                    time.sleep(self.rate_waits[waited])   # limite di richieste di Meta: pausa e nuovo tentativo
                    waited += 1
                    continue
                if method == "GET" and exc.code is None and attempt < 2:
                    time.sleep(3 * (attempt + 1))    # letture: si può riprovare senza rischi
                    continue
                raise

    # -- alto livello ----------------------------------------------------------
    def get(self, path: str, **params):
        return self._with_retry("GET", path, params=params)

    def post(self, path: str, **fields):
        return self._with_retry("POST", path, fields=fields)

    def upload_image(self, account_id: str, filepath: str) -> str:
        p = Path(filepath)
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        res = self._with_retry("POST", "act_%s/adimages" % account_id, fields={},
                               files={"filename": (p.name, p.read_bytes(), ctype)})
        images = res.get("images") or {}
        first = next(iter(images.values()), None)
        if not first or not first.get("hash"):
            raise MetaError("Meta non ha restituito l'identificativo dell'immagine.")
        return first["hash"]

    def debug_token(self) -> dict:
        return self.get("debug_token", input_token=self._token).get("data", {})

    def with_token(self, token: str) -> "MetaClient":
        """Stesso client con un altro token (es. quello di una Pagina). Il token resta solo in memoria."""
        return MetaClient(token, self.version, self.rate_waits, self.timeout)


class SimClient:
    """Non contatta Meta. Restituisce identificativi finti e non scrive nulla da nessuna parte."""
    simulated = True

    def __init__(self):
        self._n = 0

    def _fake(self, prefix: str) -> str:
        self._n += 1
        return "SIM-%s-%s%d" % (prefix, secrets.token_hex(3), self._n)

    def with_token(self, token: str) -> "SimClient":
        return self

    def get(self, path: str, **params):
        return {}

    def post(self, path: str, **fields):
        if path.endswith("/campaigns"):
            return {"id": self._fake("camp")}
        if path.endswith("/adsets"):
            return {"id": self._fake("adset")}
        if path.endswith("/adcreatives"):
            return {"id": self._fake("creative")}
        if path.endswith("/ads"):
            return {"id": self._fake("ad")}
        return {"success": True}

    def upload_image(self, account_id: str, filepath: str) -> str:
        return "SIMHASH" + hashlib.sha1(Path(filepath).read_bytes()).hexdigest()[:12]
