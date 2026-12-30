"""Modulo contatti standard: definizione (uguale per tutte le Pagine), richiesta a Meta e creazione per palestra.

Un modulo di Meta non si può modificare dopo la creazione e ogni modulo ha un ID diverso: la piattaforma lo crea UNA volta
per Pagina e salva l'ID nella palestra (stesso ID usato poi da tutte le campagne). Se sulla Pagina esiste già un modulo
ATTIVO con lo stesso nome, lo riusa invece di crearne un secondo.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
import traceback
import unicodedata

from flask import Flask

from . import meta as metamod
from .db import connect, get_settings, log_event, now_iso, set_setting

# ----------------------------------------------------------------------------- definizione
QUESTION_TYPES = [
    ("FULL_NAME", "Nome e cognome"), ("PHONE", "Telefono"), ("EMAIL", "Email"),
    ("CHOICE", "Domanda a scelta"), ("TEXT", "Domanda a risposta libera"),
]
QUESTION_LABEL = dict(QUESTION_TYPES)
STANDARD_TYPES = {"FULL_NAME", "PHONE", "EMAIL"}
MAX_QUESTIONS = 12
MAX_OPTIONS = 10

# Copia del modulo standard già in uso (letto da Meta su «bf standard», Pagina di Nerviano, 27/11/2026).
DEFAULT_SPEC = {
    "name": "Modulo contatti standard",
    "locale": "it_IT",
    "headline": "I dati saranno usati solo per contattarti.",
    "questions": [
        {"type": "CHOICE", "label": "Come preferisci essere contattato?", "options": ["Whatsapp", "Chiamata"]},
        {"type": "FULL_NAME"}, {"type": "PHONE"}, {"type": "EMAIL"},
    ],
    "privacy_url": "https://www.fitactive.it/Home/Privacy",
    "privacy_text": "Informativa sulla privacy",
    "thank_title": "Abbiamo ricevuto i tuoi dati",
    "thank_body": "Sarai ricontattato quanto prima",
    "thank_button": "Visualizza sito web",
    "thank_url": "https://www.fitactive.it/",
    "optimized_for_quality": True,
}

FORM_STATUS_LABEL = {
    "creazione": "Creazione in corso…", "creato": "Creato", "adottato": "Esistente: collegato",
    "simulato": "Simulato", "errore": "Errore",
}


def get_spec(settings: dict) -> dict:
    spec = json.loads(json.dumps(DEFAULT_SPEC))
    try:
        saved = json.loads(settings.get("form_spec") or "{}")
    except ValueError:
        saved = {}
    spec.update({k: v for k, v in saved.items() if k in spec})
    return spec


def save_spec(conn, spec: dict) -> None:
    set_setting(conn, "form_spec", json.dumps(spec, ensure_ascii=False))


def slug(text: str, maxlen: int = 40) -> str:
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:maxlen] or "campo"


def _unique(base: str, used: set) -> str:
    key, n = base, 2
    while key in used:
        key = "%s_%d" % (base[:36], n)
        n += 1
    used.add(key)
    return key


def validate_spec(spec: dict) -> list:
    errors = []
    if not spec["name"].strip():
        errors.append("Dai un nome al modulo.")
    if len(spec["name"]) > 200:
        errors.append("Il nome del modulo è troppo lungo (massimo 200 caratteri).")
    qs = spec["questions"]
    if not qs:
        errors.append("Aggiungi almeno una domanda.")
    if len(qs) > MAX_QUESTIONS:
        errors.append("Al massimo %d domande." % MAX_QUESTIONS)
    if not any(q["type"] in ("PHONE", "EMAIL") for q in qs):
        errors.append("Serve almeno il telefono o l'email, altrimenti non si può ricontattare nessuno.")
    seen = [q["type"] for q in qs if q["type"] in STANDARD_TYPES]
    if len(seen) != len(set(seen)):
        errors.append("Nome, telefono ed email possono comparire una sola volta ciascuno.")
    labels = set()
    for i, q in enumerate(qs, start=1):
        if q["type"] in STANDARD_TYPES:
            continue
        label = q.get("label", "").strip()
        if not label:
            errors.append("Domanda %d: scrivi il testo della domanda." % i)
        elif len(label) > 100:
            errors.append("Domanda %d: testo troppo lungo (massimo 100 caratteri)." % i)
        elif label.lower() in labels:
            errors.append("Domanda %d: c'è già un'altra domanda con lo stesso testo." % i)
        labels.add(label.lower())
        if q["type"] == "CHOICE":
            opts = q.get("options") or []
            if len(opts) < 2:
                errors.append("Domanda %d: servono almeno 2 risposte possibili (una per riga)." % i)
            if len(opts) > MAX_OPTIONS:
                errors.append("Domanda %d: al massimo %d risposte." % (i, MAX_OPTIONS))
            if len({o.lower() for o in opts}) != len(opts):
                errors.append("Domanda %d: due risposte sono uguali." % i)
    for field, label in (("privacy_url", "Link all'informativa privacy"), ("thank_url", "Link del pulsante finale")):
        if not re.match(r"^https?://\S+$", spec[field].strip()):
            errors.append("%s: deve iniziare con http:// o https://" % label)
    for field, label in (("privacy_text", "Testo del link privacy"), ("thank_title", "Titolo della schermata finale"),
                         ("thank_button", "Testo del pulsante finale")):
        if not spec[field].strip():
            errors.append("%s: non può essere vuoto." % label)
    return errors


def payload(spec: dict, name: str | None = None) -> dict:
    """La richiesta di creazione del modulo (uguale per tutte le Pagine)."""
    qs, used = [], set()
    for q in spec["questions"]:
        if q["type"] in STANDARD_TYPES:
            qs.append({"type": q["type"]})
            continue
        item = {"type": "CUSTOM", "key": _unique(slug(q["label"]), used), "label": q["label"].strip()}
        if q["type"] == "CHOICE":
            ok = set()
            item["options"] = [{"key": _unique(slug(o), ok), "value": o.strip()} for o in q["options"]]
        qs.append(item)
    p = {
        "name": (name or spec["name"]).strip(), "locale": spec["locale"], "questions": qs,
        "privacy_policy": {"url": spec["privacy_url"].strip(), "link_text": spec["privacy_text"].strip()},
        "follow_up_action_url": spec["thank_url"].strip(),
        "thank_you_page": {"title": spec["thank_title"].strip(), "body": spec["thank_body"].strip(),
                           "button_text": spec["thank_button"].strip(), "button_type": "VIEW_WEBSITE",
                           "website_url": spec["thank_url"].strip()},
        "is_optimized_for_quality": bool(spec["optimized_for_quality"]),
    }
    if spec["headline"].strip():
        p["question_page_custom_headline"] = spec["headline"].strip()
    return p


# ----------------------------------------------------------------------------- creazione su Meta
def create_form(client, gym: dict, spec: dict) -> dict:
    """Crea (o ritrova) il modulo standard sulla Pagina della palestra. Restituisce
    {"form_id", "adopted": bool, "note": str, "simulated": bool, "payload": dict}.
    In simulazione non scrive e non legge nulla."""
    body = payload(spec)
    if getattr(client, "simulated", False):
        return {"form_id": "", "adopted": False, "simulated": True, "payload": body,
                "note": "Prova: nessun modulo è stato creato su Meta."}
    page_id = gym["page_id"]
    if not page_id:
        raise ValueError("manca la Pagina Facebook")
    token = client.get(page_id, fields="access_token").get("access_token")
    if not token:
        raise metamod.MetaError("Meta non ha restituito l'accesso alla Pagina: il token non ha il controllo di questa Pagina.")
    pc = client.with_token(token)
    # Un modulo ATTIVO con lo stesso nome c'è già (creato prima, o creazione interrotta): si riusa, non se ne crea un secondo.
    existing = pc.get(page_id + "/leadgen_forms", fields="id,name,status", limit=200).get("data", [])
    same = [f for f in existing if (f.get("name") or "").strip().lower() == body["name"].lower() and f.get("status") == "ACTIVE"]
    if same:
        return {"form_id": str(same[0]["id"]), "adopted": True, "simulated": False, "payload": body,
                "note": "Sulla Pagina c'era già un modulo attivo chiamato «%s»: collegato quello, non ne è stato creato un altro." % body["name"]}
    res = pc.post(page_id + "/leadgen_forms", **body)
    form_id = str(res.get("id") or "")
    if not form_id:
        raise metamod.MetaError("Meta non ha restituito l'ID del modulo creato.")
    note = ""
    try:                                   # controllo non bloccante: l'ID è già stato ottenuto
        back = pc.get(form_id, fields="id,name,status,questions")
        types = [q.get("type") for q in back.get("questions", [])]
        wanted = [("CUSTOM" if q["type"] not in STANDARD_TYPES else q["type"]) for q in spec["questions"]]
        if back.get("status") != "ACTIVE":
            note = "Attenzione: il modulo risulta «%s» su Meta." % back.get("status")
        elif types != wanted:
            note = "Attenzione: le domande lette da Meta (%s) non coincidono con quelle richieste." % ", ".join(types)
    except metamod.MetaError as exc:
        note = "Modulo creato, ma non sono riuscito a rileggerlo per controllo: %s" % exc
    return {"form_id": form_id, "adopted": False, "simulated": False, "payload": body, "note": note}


# ----------------------------------------------------------------------------- lavoro in background
_lock = threading.Lock()
_running = False


def is_running() -> bool:
    with _lock:
        return _running


def start_job(app: Flask, gym_ids: list, user: str) -> bool:
    global _running
    with _lock:
        if _running:
            return False
        _running = True
    threading.Thread(target=_run, args=(app, gym_ids, user), daemon=True).start()
    return True


def _set(conn, gym_id: int, **cols) -> None:
    cols["updated_at"] = now_iso()
    conn.execute("INSERT OR IGNORE INTO form_jobs(gym_id, updated_at) VALUES (?, ?)", (gym_id, cols["updated_at"]))
    sets = ", ".join("%s=?" % k for k in cols)
    conn.execute("UPDATE form_jobs SET %s WHERE gym_id=?" % sets, (*cols.values(), gym_id))
    conn.commit()


def _run(app: Flask, gym_ids: list, user: str) -> None:
    global _running
    try:
        with app.app_context():
            from .db import gym_dict
            from .services import make_client
            conn = connect()
            try:
                settings = get_settings(conn)
                spec = get_spec(settings)
                real = settings["mode"] == "reale"
                gyms = [gym_dict(r) for r in conn.execute(
                    "SELECT * FROM gyms WHERE id IN (%s) ORDER BY name COLLATE NOCASE" % ",".join("?" * len(gym_ids)), gym_ids)]
                for g in gyms:
                    _set(conn, g["id"], status="creazione", error="", note="", form_id="")
                # Il registro si scrive PRIMA di iniziare.
                log_event(conn, user, "moduli: INIZIO creazione (%s, %d Pagine, modulo «%s»)" % (
                    "reale" if real else "simulazione", len(gyms), spec["name"]), "Palestre: " + ", ".join(g["name"] for g in gyms))
                try:
                    client = make_client(app, settings)
                except metamod.MetaError as exc:
                    for g in gyms:
                        _set(conn, g["id"], status="errore", error=str(exc))
                    return
                for g in gyms:
                    try:
                        fresh = conn.execute("SELECT form_id FROM gyms WHERE id=?", (g["id"],)).fetchone()
                        if fresh["form_id"]:
                            _set(conn, g["id"], status="errore", error="Questa palestra ha già un ID modulo: non ne creo un altro.")
                            continue
                        res = create_form(client, g, spec)
                        if res["simulated"]:
                            _set(conn, g["id"], status="simulato", note=res["note"])
                            continue
                        conn.execute("UPDATE gyms SET form_id=?, updated_at=? WHERE id=?", (res["form_id"], now_iso(), g["id"]))
                        conn.commit()
                        log_event(conn, user, "modulo %s per %s: ID %s" % ("collegato (già esistente)" if res["adopted"] else "creato", g["name"], res["form_id"]),
                                  "Nome modulo: %s" % res["payload"]["name"])
                        _set(conn, g["id"], status="adottato" if res["adopted"] else "creato", form_id=res["form_id"], note=res["note"])
                    except (metamod.MetaError, ValueError) as exc:
                        msg = str(exc)
                        if getattr(exc, "ambiguous", False):
                            msg += (" — Esito incerto: il modulo potrebbe essere stato creato. Controlla tra i moduli della Pagina "
                                    "(nome «%s»); riprovando, se esiste già verrà collegato senza crearne un altro." % spec["name"])
                        _set(conn, g["id"], status="errore", error=msg)
                    except Exception as exc:  # noqa: BLE001 - nessuna palestra deve restare «in corso»
                        traceback.print_exc(file=sys.stderr)
                        _set(conn, g["id"], status="errore", error="Errore imprevisto: %s: %s" % (type(exc).__name__, exc))
                    time.sleep(0.5 if not getattr(client, "simulated", False) else 0.1)
                log_event(conn, user, "moduli: FINE creazione")
            finally:
                conn.close()
    finally:
        with _lock:
            _running = False


def recover_interrupted(conn) -> None:
    conn.execute("UPDATE form_jobs SET status='errore', error='Interrotta da un riavvio: riprova (se il modulo esiste già verrà collegato).' "
                 "WHERE status='creazione'")
    conn.commit()
