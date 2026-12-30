"""Grafiche caricate.

In locale stanno nella cartella data/uploads. Online il disco del server non è permanente: la copia buona sta nel
database e la cartella (temporanea) fa solo da appoggio."""
from __future__ import annotations

from pathlib import Path

from flask import current_app

from .db import now_iso


def _plain(name: str) -> bool:
    return bool(name) and Path(name).name == name and not name.startswith(".")


def persist(conn, name: str) -> None:
    """Online: copia nel database il file appena salvato nella cartella."""
    if not current_app.config["TURSO_URL"]:
        return
    data = (current_app.config["UPLOADS"] / name).read_bytes()
    conn.execute("INSERT OR REPLACE INTO files(name, data, created_at) VALUES (?, ?, ?)", (name, data, now_iso()))
    conn.commit()


def ensure(conn, names: list) -> None:
    """Rimette nella cartella i file che mancano (server appena acceso o diverso da quello del caricamento)."""
    if not current_app.config["TURSO_URL"]:
        return
    uploads = current_app.config["UPLOADS"]
    for name in names:
        if not _plain(name) or (uploads / name).exists():
            continue
        row = conn.execute("SELECT data FROM files WHERE name=?", (name,)).fetchone()
        if row:
            (uploads / name).write_bytes(row["data"])


def available(conn, names: list) -> set:
    """Quali di questi file esistono, senza scaricarli."""
    uploads = current_app.config["UPLOADS"]
    found = {n for n in names if _plain(n) and (uploads / n).exists()}
    missing = [n for n in set(names) - found if _plain(n)]
    if missing and current_app.config["TURSO_URL"]:
        rows = conn.execute("SELECT name FROM files WHERE name IN (%s)" % ",".join("?" * len(missing)), missing)
        found |= {r["name"] for r in rows}
    return found


def delete(conn, name: str) -> None:
    """Cancella una grafica, a meno che una campagna la stia ancora usando."""
    if not _plain(name):
        return
    if conn.execute("SELECT COUNT(*) FROM campaigns WHERE instr(params_json, ?) > 0", (name,)).fetchone()[0]:
        return
    try:
        (current_app.config["UPLOADS"] / name).unlink()
    except OSError:
        pass
    if current_app.config["TURSO_URL"]:
        conn.execute("DELETE FROM files WHERE name=?", (name,))
        conn.commit()


def campaign_files(ads: list) -> list:
    return [info["file"] for ad in ads for info in (ad.get("images") or {}).values()]
