"""Protezioni di base. Non ci sono utenti e password.

In locale (run.py) la piattaforma risponde solo se aperta da 127.0.0.1/localhost.
Online (index.py, Vercel) entra chi ha il LINK DI ACCESSO: https://<sito>/entra/<ACCESS_KEY>. Chi conosce solo
l'indirizzo del sito non vede nulla. Cambiando ACCESS_KEY il vecchio link smette di funzionare per tutti.
In entrambi i casi resta la protezione CSRF."""
from __future__ import annotations

import hashlib
import hmac
import secrets

from flask import Blueprint, abort, current_app, redirect, request, session

from . import db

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


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _closed(title: str, lines: list, code: int):
    # senza i «context processor»: a chi non ha il link non si fa nemmeno una lettura dal database
    return current_app.jinja_env.get_template("closed.html").render(title=title, lines=lines), code


@bp.app_context_processor
def inject():
    return {"csrf_token": csrf_token, "user": OPERATOR, "hosted": current_app.config["HOSTED"]}


@bp.before_app_request
def guard():
    if request.endpoint == "static":
        return
    cfg = current_app.config
    if cfg["HOSTED"]:
        problems = cfg["SETUP_PROBLEMS"]
        if problems:
            return _closed("Piattaforma non ancora configurata", problems, 503)
        if request.endpoint == "auth.enter":
            return
        if session.get("access") != _fingerprint(cfg["ACCESS_KEY"]):
            return _closed("Serve il link di accesso",
                           ["Apri la piattaforma dal link completo che ti hanno condiviso."], 403)
        try:
            db.ensure_ready(current_app)
        except db.DBError as exc:
            return _closed("Database non raggiungibile", [str(exc)], 503)
    else:
        if request.endpoint is None:
            return
        # Senza login, chiunque raggiunga il server può agire: per questo risponde solo se aperto da 127.0.0.1/localhost
        # (protegge anche da pagine web esterne che provano a usare la piattaforma dal tuo browser).
        if request.host.split(":")[0] not in LOCAL_HOSTS:
            abort(400, "Indirizzo non consentito: apri la piattaforma da http://127.0.0.1:5051")
    if request.method == "POST":
        sent = (request.headers.get("X-CSRF", "") or request.form.get("_csrf", "")).encode("utf-8", "ignore")
        expected = session.get("_csrf")
        if not expected or not hmac.compare_digest(sent, expected.encode()):
            abort(400, "Sessione scaduta o richiesta non valida: ricarica la pagina e riprova.")


@bp.route("/entra/<key>")
def enter(key):
    cfg = current_app.config
    if not cfg["HOSTED"]:
        abort(404)
    if not hmac.compare_digest(key.encode("utf-8"), cfg["ACCESS_KEY"].encode("utf-8")):
        return _closed("Link non valido", ["Il link è sbagliato o non è più attivo. Chiedi quello aggiornato."], 403)
    session.clear()
    session["access"] = _fingerprint(cfg["ACCESS_KEY"])
    session.permanent = True
    return redirect("/")


@bp.after_app_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    if current_app.config["HOSTED"]:
        resp.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        if request.endpoint != "static":
            resp.headers["Cache-Control"] = "private, no-store"
    return resp
