"""Piattaforma campagne FitActive: bozze in pausa su Meta, poi "Pubblica"."""
from __future__ import annotations

import secrets
from pathlib import Path

from flask import Flask


def create_app(data_dir: str | None = None) -> Flask:
    """data_dir: cartella per database, caricamenti e chiave di sessione (di norma «data»; diversa nei test)."""
    root = Path(__file__).resolve().parent.parent
    data = Path(data_dir) if data_dir else root / "data"
    data.mkdir(exist_ok=True)
    (data / "uploads").mkdir(exist_ok=True)

    app = Flask(__name__)

    # Chiave di sessione generata una volta sola e tenuta fuori da .env e da qualsiasi repository.
    key_file = data / "secret_key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
        key_file.chmod(0o600)
    app.secret_key = key_file.read_text().strip()

    app.config.update(
        ROOT=root,
        DATA=data,
        UPLOADS=data / "uploads",
        DATABASE=str(data / "piattaforma.db"),
        SEED_FILE=root / "data" / "seed_gyms.json",
        MAX_CONTENT_LENGTH=200 * 1024 * 1024,     # fino a 10 inserzioni da 2 grafiche ciascuna
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        TEMPLATES_AUTO_RELOAD=True,
    )

    from . import auth, db, views

    db.init_app(app)
    from . import forms, services
    with app.app_context():
        conn = db.connect()
        services.recover_interrupted(conn)
        forms.recover_interrupted(conn)
        conn.close()
    app.register_blueprint(auth.bp)
    app.register_blueprint(views.bp)
    return app
