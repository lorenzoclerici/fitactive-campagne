"""Coda dei lavori da fare su Meta, una riga per palestra.

In locale la porta avanti un thread. Online il server non può lavorare in sottofondo: la porta avanti la pagina aperta
nel browser, una palestra per richiesta. Se la pagina viene chiusa, ciò che resta NON riparte più tardi da solo: dopo
pochi minuti la coda si annulla (nessuna pubblicazione può avvenire a distanza di ore o giorni dal clic)."""
from __future__ import annotations

import sys
import threading
import time
import traceback

from .db import connect, get_settings

CLAIM_LIMIT = 360      # secondi: un elemento in lavorazione da più tempo è stato interrotto dal server
IDLE_LIMIT = 300       # nessuno porta avanti la coda da così tanto: si annulla
TIME_BUDGET = 150      # online: oltre questi secondi non si iniziano altre richieste a Meta nella stessa chiamata

_handlers: dict = {}


class Postpone(Exception):
    """L'elemento non è finito: resta in coda e si riprende alla chiamata successiva."""


def register(kind: str, handler) -> None:
    """handler: run(app, conn, row, settings, deadline), failed(conn, row, exc),
    abandon(conn, row, reason: "interrotta" | "ferma" | "modo"), finished(conn, row)."""
    _handlers[kind] = handler


def _rows(conn, kind: str, ref_id: int) -> list:
    return conn.execute("SELECT * FROM queue WHERE kind=? AND ref_id=? ORDER BY id", (kind, ref_id)).fetchall()


def _drop(conn, row_id: int) -> None:
    conn.execute("DELETE FROM queue WHERE id=?", (row_id,))
    conn.commit()


def expire(conn, kind: str, ref_id: int) -> list:
    """Toglie dalla coda ciò che è stato interrotto o abbandonato. Restituisce le righe ancora valide."""
    rows = _rows(conn, kind, ref_id)
    if not rows:
        return rows
    now = time.time()
    working = any(r["claimed_at"] and now - r["claimed_at"] <= CLAIM_LIMIT for r in rows)
    idle = not working and now - max(r["touched_at"] for r in rows) > IDLE_LIMIT
    left = []
    for r in rows:
        if r["claimed_at"] and now - r["claimed_at"] > CLAIM_LIMIT:
            reason = "interrotta"
        elif not r["claimed_at"] and idle:
            reason = "ferma"
        else:
            left.append(r)
            continue
        _handlers[kind].abandon(conn, r, reason)
        _drop(conn, r["id"])
    if not left:
        _handlers[kind].finished(conn, rows[-1])
    return left


def running(conn, kind: str, ref_id: int) -> bool:
    return bool(expire(conn, kind, ref_id))


def enqueue(conn, kind: str, ref_id: int, item_ids: list, action: str, mode: str, user: str) -> bool:
    """False se su questa campagna (o sui moduli) c'è già un lavoro in corso."""
    if expire(conn, kind, ref_id):
        return False
    now = time.time()
    values = []
    for item_id in item_ids:
        values += [kind, ref_id, item_id, action, mode, user, now]
    conn.execute("INSERT OR IGNORE INTO queue(kind, ref_id, item_id, action, mode, user, touched_at) VALUES %s"
                 % ",".join(["(?,?,?,?,?,?,?)"] * len(item_ids)), values)
    conn.commit()
    return True


def step(app, conn, kind: str, ref_id: int) -> str:
    """Lavora UN elemento. "done": coda vuota; "busy": ci sta già lavorando qualcun altro; "more": ne restano."""
    rows = expire(conn, kind, ref_id)
    if not rows:
        return "done"
    if any(r["claimed_at"] for r in rows):
        return "busy"
    row, handler, now = rows[0], _handlers[kind], time.time()
    claim = conn.execute("UPDATE queue SET claimed_at=?, touched_at=? WHERE id=? AND claimed_at=0", (now, now, row["id"]))
    conn.commit()
    if claim.rowcount != 1:
        return "busy"
    settings = get_settings(conn)
    if settings["mode"] != row["mode"]:          # richiesto in una modalità, non si esegue nell'altra
        for r in rows:
            handler.abandon(conn, r, "modo")
            _drop(conn, r["id"])
        handler.finished(conn, row)
        return "done"
    deadline = time.monotonic() + TIME_BUDGET if app.config["HOSTED"] else None
    try:
        handler.run(app, conn, row, settings, deadline)
    except Postpone:
        conn.execute("UPDATE queue SET claimed_at=0, touched_at=? WHERE id=?", (time.time(), row["id"]))
        conn.commit()
        return "more"
    except Exception as exc:  # noqa: BLE001 - nessun elemento deve restare bloccato «in corso»
        traceback.print_exc(file=sys.stderr)
        handler.failed(conn, row, exc)
    _drop(conn, row["id"])
    conn.execute("UPDATE queue SET touched_at=? WHERE kind=? AND ref_id=?", (time.time(), kind, ref_id))
    conn.commit()
    if _rows(conn, kind, ref_id):
        return "more"
    handler.finished(conn, row)
    return "done"


def launch(app, kind: str, ref_id: int) -> None:
    """In locale avvia il thread che svuota la coda; online non fa nulla (ci pensa la pagina aperta)."""
    if not app.config["HOSTED"]:
        threading.Thread(target=_drive, args=(app, kind, ref_id), daemon=True).start()


def _drive(app, kind: str, ref_id: int) -> None:
    with app.app_context():
        conn = connect()
        try:
            while True:
                result = step(app, conn, kind, ref_id)
                if result == "done":
                    break
                simulated = get_settings(conn)["mode"] != "reale"
                time.sleep(0.2 if result == "busy" else (0.15 if simulated else 0.5))
        finally:
            conn.close()
