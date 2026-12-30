"""Protezioni di base. Non c'è accesso con utente e password: la piattaforma è per l'uso interno dell'agenzia,
in locale (127.0.0.1). Restano la protezione CSRF e il controllo dell'indirizzo con cui viene aperta."""
from __future__ import annotations

import hmac
import secrets

from flask import Blueprint, abort, current_app, request, session

bp = Blueprint("auth", __name__)

OPERATOR = {"id": 0, "email": "Agenzia", "name": "Agenzia"}   # nel registro attività compare come «Agenzia»
LOCAL_HOSTS = {"127.0.0.1", "localhost"}


def csrf_token() -> str:
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


def current_user():
    return OPERATOR


def login_required(view):
    """Compatibilità: nessun login richiesto."""
    return view


@bp.app_context_processor
def inject():
    return {"csrf_token": csrf_token, "user": OPERATOR}


@bp.before_app_request
def guard():
    if request.endpoint in (None, "static"):
        return
    # Senza login, chiunque raggiunga il server può agire: per questo risponde solo se aperto da 127.0.0.1/localhost
    # (protegge anche da pagine web esterne che provano a usare la piattaforma dal tuo browser).
    allowed = current_app.config.get("ALLOWED_HOSTS") or LOCAL_HOSTS
    if request.host.split(":")[0] not in allowed:
        abort(400, "Indirizzo non consentito: apri la piattaforma da http://127.0.0.1:5051")
    if request.method == "POST":
        sent = (request.form.get("_csrf", "") or request.headers.get("X-CSRF", "")).encode("utf-8", "ignore")
        expected = session.get("_csrf")
        if not expected or not hmac.compare_digest(sent, expected.encode()):
            abort(400, "Sessione scaduta o richiesta non valida: ricarica la pagina e riprova.")


@bp.after_app_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp
