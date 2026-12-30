"""Piattaforma campagne FitActive: bozze in pausa su Meta, poi "Pubblica"."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import tempfile
from datetime import timedelta
from pathlib import Path

from flask import Flask, send_from_directory

MIN_ACCESS_KEY = 24


def create_app(data_dir: str | None = None, hosted: bool = False) -> Flask:
    """data_dir: cartella per database, caricamenti e chiave di sessione (di norma «data»; diversa nei test).
    hosted: piattaforma online (Vercel). Accesso solo con il link, database Turso, nessun disco permanente e nessun
    lavoro in sottofondo: le impostazioni arrivano dalle variabili di ambiente."""
    root = Path(__file__).resolve().parent.parent
    if data_dir:
        data = Path(data_dir)
    else:
        data = Path(tempfile.gettempdir()) / "fitactive" if hosted else root / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "uploads").mkdir(exist_ok=True)

    # Stile e script stanno in public/: su Vercel li serve direttamente la rete di distribuzione, in locale Flask.
    # L'indirizzo «static» va dichiarato comunque: la cartella può mancare dentro il server di Vercel.
    app = Flask(__name__, static_folder=None)
    app.add_url_rule("/static/<path:filename>", "static",
                     lambda filename: send_from_directory(root / "public" / "static", filename))

    app.config.update(
        ROOT=root,
        DATA=data,
        HOSTED=hosted,
        UPLOADS=data / "uploads",
        DATABASE=str(data / "piattaforma.db"),
        SEED_FILE=root / "data" / "seed_gyms.json",
        TURSO_URL="",
        TURSO_TOKEN="",
        MAX_CONTENT_LENGTH=200 * 1024 * 1024,     # fino a 10 inserzioni da 2 grafiche ciascuna
        UPLOAD_LIMIT=30 * 1024 * 1024,            # peso massimo di una grafica inviata dal browser
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        TEMPLATES_AUTO_RELOAD=not hosted,
    )

    if hosted:
        key = os.environ.get("ACCESS_KEY", "").strip()
        url = os.environ.get("TURSO_DATABASE_URL", "").strip()
        token = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
        problems = []
        if len(key) < MIN_ACCESS_KEY:
            problems.append("Manca la variabile ACCESS_KEY (la parte segreta del link), di almeno %d caratteri." % MIN_ACCESS_KEY)
        if not url or not token:
            problems.append("Mancano le variabili TURSO_DATABASE_URL e TURSO_AUTH_TOKEN (il database).")
        app.config.update(
            ACCESS_KEY=key, TURSO_URL=url, TURSO_TOKEN=token, SETUP_PROBLEMS=problems,
            ALLOW_GYM_IMPORT=os.environ.get("ALLOW_GYM_IMPORT", "").strip() == "1",
            MAX_CONTENT_LENGTH=4_500_000,         # limite di Vercel per ogni richiesta: le grafiche salgono una alla volta
            UPLOAD_LIMIT=4_000_000,
            SESSION_COOKIE_SECURE=True,
            PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        )
        # uguale su tutte le copie del server e non ricavabile da chi conosce solo il link
        app.secret_key = (hmac.new(token.encode(), ("sessione:" + key).encode(), hashlib.sha256).hexdigest()
                          if not problems else secrets.token_hex(32))
    else:
        # Chiave di sessione generata una volta sola e tenuta fuori da .env e da qualsiasi repository.
        key_file = data / "secret_key"
        if not key_file.exists():
            key_file.write_text(secrets.token_hex(32))
            key_file.chmod(0o600)
        app.secret_key = key_file.read_text().strip()

    from . import auth, db, forms, services, views

    db.init_app(app)
    if not hosted:
        db.ensure_ready(app)
        with app.app_context():
            conn = db.connect()
            services.recover_interrupted(conn)
            forms.recover_interrupted(conn)
            conn.close()
    app.register_blueprint(auth.bp)
    app.register_blueprint(views.bp)
    return app
