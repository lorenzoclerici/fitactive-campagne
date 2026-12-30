"""Database (SQLite in locale, Turso online): schema, impostazioni, registro attività e importazione delle palestre."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import current_app, g

from . import turso
from .turso import DBError  # noqa: F401 - usato da chi importa questo modulo

SCHEMA = """
CREATE TABLE IF NOT EXISTS gyms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    standby INTEGER NOT NULL DEFAULT 0,
    standby_reason TEXT NOT NULL DEFAULT '',
    page_id TEXT NOT NULL DEFAULT '',
    page_name TEXT NOT NULL DEFAULT '',
    ig_id TEXT NOT NULL DEFAULT '',
    ig_username TEXT NOT NULL DEFAULT '',
    account_mode TEXT NOT NULL DEFAULT 'principale',
    ad_account_id TEXT NOT NULL DEFAULT '',
    ad_account_name TEXT NOT NULL DEFAULT '',
    account_status TEXT NOT NULL DEFAULT '',
    bm_name TEXT NOT NULL DEFAULT '',
    form_id TEXT NOT NULL DEFAULT '',
    form_id_suggested TEXT NOT NULL DEFAULT '',
    cta_suggested TEXT NOT NULL DEFAULT '',
    targeting_json TEXT NOT NULL DEFAULT '',
    targeting_summary_json TEXT NOT NULL DEFAULT '',
    flags_json TEXT NOT NULL DEFAULT '[]',
    needs_review INTEGER NOT NULL DEFAULT 0,
    reference_json TEXT NOT NULL DEFAULT '{}',
    file_json TEXT NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    params_json TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS campaign_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    gym_id INTEGER NOT NULL REFERENCES gyms(id),
    status TEXT NOT NULL DEFAULT 'da_creare',
    simulated INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Esito dell'ultima creazione del modulo contatti per ogni palestra (la tabella gyms conserva solo l'ID modulo in uso)
CREATE TABLE IF NOT EXISTS form_jobs (
    gym_id INTEGER PRIMARY KEY REFERENCES gyms(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    form_id TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    user TEXT NOT NULL,
    action TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT ''
);

-- Lavori da fare su Meta, uno per palestra (creazione bozze, pubblicazione, pausa, verifica, moduli)
CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    ref_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    mode TEXT NOT NULL,
    user TEXT NOT NULL,
    claimed_at REAL NOT NULL DEFAULT 0,
    touched_at REAL NOT NULL,
    UNIQUE(kind, item_id)
);

-- Grafiche caricate, usata solo online (in locale stanno in data/uploads)
CREATE TABLE IF NOT EXISTS files (
    name TEXT PRIMARY KEY,
    data BLOB NOT NULL,
    created_at TEXT NOT NULL
);
"""

# Valori di partenza delle impostazioni. Quelli lasciati vuoti vanno scelti da voi.
DEFAULT_SETTINGS = {
    "mode": "simulazione",          # simulazione | reale
    "budget_level": "campagna",     # campagna (CBO) | gruppo (budget sul gruppo di inserzioni)
    "default_budget_eur": "",       # vuoto: va indicato ogni volta
    "max_budget_eur": "500",        # tetto di sicurezza al giorno per palestra: oltre questo la piattaforma rifiuta
    "default_cta": "SIGN_UP",
    "link_url": "http://fb.me/",    # per i moduli contatti Meta richiede un link segnaposto (come nelle campagne attuali)
    "append_gym_to_name": "0",      # 1 = aggiunge « - Nome palestra » al nome campagna
    "timezone": "Europe/Rome",
}


def now_iso() -> str:
    # ora italiana anche quando il server sta altrove (online i server sono in UTC)
    return datetime.now(ZoneInfo("Europe/Rome")).replace(tzinfo=None).isoformat(timespec="seconds")


def connect(path: str | None = None) -> sqlite3.Connection:
    if path is None and current_app.config.get("TURSO_URL"):
        return turso.Connection(current_app.config["TURSO_URL"], current_app.config["TURSO_TOKEN"])
    conn = sqlite3.connect(path or current_app.config["DATABASE"], timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect()
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_app(app) -> None:
    app.teardown_appcontext(close_db)


def ensure_ready(app) -> None:
    """Crea le tabelle che mancano e i valori di partenza. Online viene fatto alla prima richiesta valida."""
    if app.config.get("DB_READY"):
        return
    with app.app_context():
        conn = connect()
        conn.executescript(SCHEMA)
        values = [x for pair in DEFAULT_SETTINGS.items() for x in pair]
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES %s" % ",".join(["(?, ?)"] * len(DEFAULT_SETTINGS)), values)
        conn.commit()
        if conn.execute("SELECT COUNT(*) FROM gyms").fetchone()[0] == 0:
            sync_gyms_from_seed(conn, app.config["SEED_FILE"])
        conn.close()
    app.config["DB_READY"] = True


# ---------------------------------------------------------------- impostazioni
def get_settings(conn: sqlite3.Connection) -> dict:
    s = dict(DEFAULT_SETTINGS)
    s.update({r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")})
    return s


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, value))


# ---------------------------------------------------------------- registro attività
def log_event(conn: sqlite3.Connection, user: str, action: str, details: str = "") -> None:
    conn.execute("INSERT INTO audit_log(ts, user, action, details) VALUES (?, ?, ?, ?)",
                 (now_iso(), user, action, details[:2000]))
    conn.commit()


# ---------------------------------------------------------------- palestre
def sync_gyms_from_seed(conn: sqlite3.Connection, seed_file) -> dict:
    """Aggiunge/aggiorna le palestre dal file seed. NON tocca ID modulo, note e attiva/disattiva."""
    seed_file = Path(seed_file)
    if not seed_file.exists():
        return {"inserite": 0, "aggiornate": 0, "file": False}
    return sync_gyms(conn, json.loads(seed_file.read_text(encoding="utf-8")))


def sync_gyms(conn: sqlite3.Connection, data: dict) -> dict:
    ins = upd = 0
    for g_ in data["gyms"]:
        row = {
            "slug": g_["slug"], "name": g_["name"], "standby": int(g_["standby"]),
            "standby_reason": g_.get("standby_reason", ""),
            "page_id": g_.get("page_id", ""), "page_name": g_.get("page_name", ""),
            "ig_id": g_.get("ig_id", ""), "ig_username": g_.get("ig_username", ""),
            "account_mode": g_["account_mode"], "ad_account_id": g_.get("ad_account_id", ""),
            "ad_account_name": g_.get("ad_account_name", ""), "account_status": g_.get("account_status", ""),
            "bm_name": g_.get("bm_name", ""),
            "form_id_suggested": g_.get("form_id_suggested", ""), "cta_suggested": g_.get("cta_suggested", "") or "",
            "targeting_json": json.dumps(g_["targeting"], ensure_ascii=False) if g_.get("targeting") else "",
            "targeting_summary_json": json.dumps(g_["targeting_summary"], ensure_ascii=False) if g_.get("targeting_summary") else "",
            "flags_json": json.dumps(g_.get("flags", []), ensure_ascii=False),
            "needs_review": int(g_.get("needs_review", False)),
            "reference_json": json.dumps(g_.get("reference", {}), ensure_ascii=False),
            "file_json": json.dumps(g_.get("file", {}), ensure_ascii=False),
            "updated_at": now_iso(),
        }
        exists = conn.execute("SELECT id FROM gyms WHERE slug=?", (row["slug"],)).fetchone()
        if exists:
            sets = ", ".join("%s=:%s" % (k, k) for k in row if k != "slug")
            conn.execute("UPDATE gyms SET %s WHERE slug=:slug" % sets, row)
            upd += 1
        else:
            cols = ", ".join(row)
            vals = ", ".join(":" + k for k in row)
            conn.execute("INSERT INTO gyms(%s) VALUES (%s)" % (cols, vals), row)
            ins += 1
    conn.commit()
    return {"inserite": ins, "aggiornate": upd, "file": True}


def gym_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["flags"] = json.loads(d.get("flags_json") or "[]")
    d["targeting"] = json.loads(d["targeting_json"]) if d.get("targeting_json") else None
    d["summary"] = json.loads(d["targeting_summary_json"]) if d.get("targeting_summary_json") else None
    d["reference"] = json.loads(d.get("reference_json") or "{}")
    return d
