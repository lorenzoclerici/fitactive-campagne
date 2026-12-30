#!/usr/bin/env python3
"""Prova della versione ONLINE (Vercel): accesso con il link, database Turso (finto, in locale), grafiche nel database,
coda dei lavori portata avanti dal browser. Tutto in simulazione: Meta non viene mai contattato.

Uso:  .venv/bin/python tests/test_online.py      (serve data/seed_gyms.json)
"""
from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import fake_turso  # noqa: E402
from test_flow import png, token  # noqa: E402

from app import create_app, jobs, meta as metamod, services  # noqa: E402
from app import db as dbmod  # noqa: E402

BASE = "https://fitactive-prova.vercel.app"
KEY = "chiave-di-prova-abcdefghijklmnopqrstuvwxyz"
SEED = ROOT / "data" / "seed_gyms.json"
ENV = ("ACCESS_KEY", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN", "ALLOW_GYM_IMPORT")


class Web:
    """Il client di prova che parla in https, come un browser sul sito pubblicato."""
    def __init__(self, app):
        self.c = app.test_client()

    def get(self, path, **kw):
        return self.c.get(path, base_url=BASE, **kw)

    def post(self, path, **kw):
        return self.c.post(path, base_url=BASE, **kw)

    def csrf(self, path):
        return token(self.get(path).get_data(as_text=True))


def main() -> int:
    ok = 0

    def check(cond, msg):
        nonlocal ok
        if not cond:
            print("✗", msg)
            raise SystemExit(1)
        ok += 1
        print("✓", msg)

    def no_network(*a, **k):
        raise AssertionError("la prova non deve contattare Meta")
    urllib.request.urlopen = no_network

    tmp = Path(tempfile.mkdtemp(prefix="fitactive-online-"))
    for name in ENV:
        os.environ.pop(name, None)

    # --- senza configurazione non si apre nulla --------------------------------------------------
    bare = Web(create_app(str(tmp / "vuoto"), hosted=True))
    r = bare.get("/")
    check(r.status_code == 503 and b"ACCESS_KEY" in r.data and b"TURSO_DATABASE_URL" in r.data, "senza variabili: piattaforma chiusa, dice cosa manca")
    check(bare.post("/impostazioni", data={"action": "mode"}).status_code == 503, "…anche per le scritture")

    server = fake_turso.serve(str(tmp / "online.db"))
    os.environ.update(ACCESS_KEY=KEY, TURSO_DATABASE_URL="http://127.0.0.1:%d" % server.server_address[1], TURSO_AUTH_TOKEN=fake_turso.TOKEN)
    app = create_app(str(tmp / "server"), hosted=True)
    app.config["SEED_FILE"] = tmp / "non-esiste.json"          # su Vercel l'elenco palestre non è nel repository
    web = Web(app)

    os.environ["ACCESS_KEY"] = "corta"
    check(Web(create_app(str(tmp / "corta"), hosted=True)).get("/").status_code == 503, "una chiave troppo corta è rifiutata")
    os.environ["ACCESS_KEY"] = KEY

    # --- accesso solo con il link ------------------------------------------------------------------
    for path in ("/", "/campagne", "/palestre", "/impostazioni", "/media/x.png", "/pagina-inventata"):
        r = web.get(path)
        check(r.status_code == 403 and b"link di accesso" in r.data, "senza link: %s chiuso" % path)
    check(web.post("/impostazioni", data={"action": "mode", "mode": "reale", "confirm": "REALE"}).status_code == 403, "senza link nessuna scrittura")
    check(web.get("/static/style.css").status_code == 200, "lo stile si carica (non contiene dati)")
    check(web.get("/entra/sbagliata").status_code == 403 and web.get("/").status_code == 403, "link sbagliato: resta chiuso")
    r = web.get("/entra/" + KEY)
    cookie = r.headers.get("Set-Cookie", "")
    check(r.status_code == 302 and "Secure" in cookie and "HttpOnly" in cookie and "Expires" in cookie, "link giusto: entra, cookie protetto che dura")
    r = web.get("/")
    check(r.status_code == 200 and "noindex" in r.headers.get("X-Robots-Tag", "") and "no-store" in r.headers.get("Cache-Control", ""),
          "piattaforma aperta, esclusa dai motori di ricerca")
    check(Web(app).get("/").status_code == 403, "un altro visitatore senza link resta fuori")

    # --- elenco palestre ---------------------------------------------------------------------------
    check("elenco delle palestre è vuoto".encode() in r.data, "database nuovo: invita a caricare le palestre")
    t = web.csrf("/impostazioni")
    r = web.post("/impostazioni", data={"_csrf": t, "action": "upload_seed", "seed": (io.BytesIO(b'{"gyms":[{"slug":1}]}'), "x.json")},
                 content_type="multipart/form-data", follow_redirects=True)
    check("File non valido".encode() in r.data, "file palestre sbagliato rifiutato")
    r = web.post("/impostazioni", data={"_csrf": t, "action": "upload_seed", "seed": (io.BytesIO(SEED.read_bytes()), "seed_gyms.json")},
                 content_type="multipart/form-data", follow_redirects=True)
    check(b"40 nuove" in r.data, "elenco palestre caricato dal browser (40)")
    again = {"_csrf": t, "action": "upload_seed", "seed": (io.BytesIO(SEED.read_bytes()), "seed_gyms.json")}
    check(web.post("/impostazioni", data=again, content_type="multipart/form-data").status_code == 400,
          "chi ha il link non può sostituire l'elenco (e quindi gli account) una seconda volta")
    app.config["ALLOW_GYM_IMPORT"] = True
    again["seed"] = (io.BytesIO(SEED.read_bytes()), "seed_gyms.json")
    r = web.post("/impostazioni", data=again, content_type="multipart/form-data", follow_redirects=True)
    check(b"40 aggiornate" in r.data, "con ALLOW_GYM_IMPORT=1 si può aggiornare")
    app.config["ALLOW_GYM_IMPORT"] = False

    # la prova guarda il database direttamente, passando dallo stesso file usato dal finto Turso
    conn = sqlite3.connect(str(tmp / "online.db"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    q = lambda sql, *args: conn.execute(sql, args).fetchall()
    one = lambda sql, *args: conn.execute(sql, args).fetchone()[0]
    gyms = [g for g in q("SELECT * FROM gyms WHERE standby=0 AND targeting_json!='' ORDER BY id")][:2]

    # --- grafiche: una alla volta, conservate nel database -----------------------------------------
    t = web.csrf("/campagne/nuova?tipo=contatti")
    refs = {}
    for kind, size in (("feed", (80, 100)), ("story", (90, 160))):
        r = web.post("/carica", data={"kind": kind, "file": (io.BytesIO(png(*size)), kind + ".png")},
                     content_type="multipart/form-data", headers={"X-CSRF": t})
        check(r.status_code == 200 and r.get_json()["ok"], "grafica %s caricata da sola" % kind)
        refs[kind] = r.get_json()["file"]
    r = web.post("/carica", data={"kind": "feed", "file": (io.BytesIO(png(90, 160)), "x.png")}, content_type="multipart/form-data", headers={"X-CSRF": t})
    check(r.status_code == 400 and "scambiato" in r.get_json()["error"], "grafica sbagliata rifiutata subito, con spiegazione")
    check(web.post("/carica", data={"kind": "feed", "file": (io.BytesIO(png(80, 100)), "x.png")}, content_type="multipart/form-data").status_code == 400,
          "caricamento senza CSRF rifiutato")
    check(one("SELECT COUNT(*) FROM files") == 2, "nel database solo le due grafiche buone")
    cache = tmp / "server" / "uploads"
    for f in cache.iterdir():
        f.unlink()                                             # come su un server appena acceso
    check(web.get("/media/" + refs["feed"]).data == png(80, 100), "la grafica si rilegge dal database, identica")
    for f in cache.iterdir():
        f.unlink()

    start = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT09:00")
    end = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%dT23:00")

    def new_campaign(name):
        d = {"_csrf": web.csrf("/campagne/nuova?tipo=contatti"), "name": name, "ad_keys": "1", "body_1": "Testo 🖤", "title_1": "T", "cta_1": "SIGN_UP",
             "budget_eur": "100", "start": start, "end": end,
             "img_feed_1_ref": refs["feed"], "img_feed_1_name": "feed.png", "img_story_1_ref": refs["story"], "img_story_1_name": "story.png"}
        d.update({"gym_%s" % g["slug"]: "on" for g in gyms})
        r = web.post("/campagne/nuova", data=d, content_type="multipart/form-data")
        check(r.status_code == 302, "campagna «%s» preparata con le grafiche già caricate" % name)
        return int(r.headers["Location"].rsplit("/", 1)[1])

    for g in gyms:
        conn.execute("UPDATE gyms SET form_id=? WHERE id=?", ("4669378606679858", g["id"]))
    cid = new_campaign("Online 1")
    check(b"Manca la grafica" not in web.get("/campagne/%d" % cid).data, "la pagina della campagna vede le grafiche")

    def items(c):
        return q("SELECT * FROM campaign_items WHERE campaign_id=? ORDER BY id", c)

    def ask(c, action):
        r = web.post("/campagne/%d/azione" % c, data={"_csrf": web.csrf("/campagne/%d" % c), "action": action,
                                                        "item": [str(i["id"]) for i in items(c)], "confirm_publish": "1"})
        assert r.status_code == 302

    def advance(c, limit=60):
        calls = 0
        while calls < limit:
            r = web.post("/campagne/%d/avanza" % c, headers={"X-CSRF": web.csrf("/campagne/%d" % c)})
            calls += 1
            if not r.get_json()["running"]:
                break
        return calls

    def statuses(c):
        return {i["status"] for i in items(c)}

    # --- la coda avanza solo con la pagina aperta --------------------------------------------------
    ask(cid, "create")
    time.sleep(0.6)
    check(statuses(cid) == {"creazione"} and one("SELECT COUNT(*) FROM queue") == 2, "nessun lavoro in sottofondo: tutto in coda")
    page = web.get("/campagne/%d" % cid).get_data(as_text=True)
    check('data-drive="1"' in page and 'data-running="1"' in page, "la pagina sa di dover portare avanti la coda")
    check(web.post("/campagne/%d/avanza" % cid).status_code == 400, "avanzamento senza CSRF rifiutato")
    ask(cid, "create")
    check(one("SELECT COUNT(*) FROM queue") == 2, "un secondo clic non raddoppia il lavoro")
    check(advance(cid) == 2 and statuses(cid) == {"bozza"}, "una palestra per richiesta: bozze create")
    check(one("SELECT COUNT(*) FROM queue") == 0 and one("SELECT COUNT(*) FROM audit_log WHERE action LIKE '%FINE creazione bozze'") == 1,
          "coda svuotata e registro chiuso")
    ask(cid, "publish")
    advance(cid)
    check(statuses(cid) == {"attiva"}, "pubblicazione (simulata)")
    ask(cid, "pause")
    advance(cid)
    check(statuses(cid) == {"in_pausa"}, "messa in pausa")

    # --- pagina chiusa: non riparte da sola --------------------------------------------------------
    ask(cid, "publish")
    conn.execute("UPDATE queue SET touched_at=touched_at-1000")
    check(advance(cid) == 1 and statuses(cid) == {"in_pausa"}, "coda abbandonata: nessuna pubblicazione a distanza di tempo")
    check(all("NON pubblicata" in i["error"] for i in items(cid)) and one("SELECT COUNT(*) FROM queue") == 0, "…e lo scrive su ogni palestra")

    # --- server interrotto a metà ------------------------------------------------------------------
    cid2 = new_campaign("Online 2")
    ask(cid2, "create")
    first = items(cid2)[0]["id"]
    conn.execute("UPDATE queue SET claimed_at=? WHERE item_id=?", (time.time() - 1000, first))
    advance(cid2)
    by_id = {i["id"]: i for i in items(cid2)}
    check(by_id[first]["status"] == "errore" and "Interrotta dal server" in by_id[first]["error"], "elemento interrotto segnalato")
    check([i["status"] for i in items(cid2) if i["id"] != first] == ["bozza"], "…e gli altri proseguono")

    # --- modalità cambiata tra il clic e l'esecuzione ----------------------------------------------
    cid3 = new_campaign("Online 3")
    ask(cid3, "create")
    conn.execute("UPDATE settings SET value='reale' WHERE key='mode'")
    advance(cid3)
    check(statuses(cid3) == {"errore"} and all("modalità" in i["error"] for i in items(cid3)) and one("SELECT COUNT(*) FROM queue") == 0,
          "chiesto in simulazione, non viene mai eseguito in reale")
    conn.execute("UPDATE settings SET value='simulazione' WHERE key='mode'")

    # --- tempo massimo di una richiesta: si continua in quella dopo, senza doppioni ----------------
    class Slow(metamod.SimClient):
        log: list = []

        def post(self, path, **kw):
            time.sleep(0.06)
            Slow.log.append(path.rsplit("/", 1)[-1])
            return super().post(path, **kw)

    original_make, original_budget = services.make_client, jobs.TIME_BUDGET
    services.make_client = lambda app_, settings_: Slow()
    jobs.TIME_BUDGET = 0.09
    try:
        cid4 = new_campaign("Online 4")
        ask(cid4, "create")
        calls = advance(cid4)
        check(statuses(cid4) == {"bozza"} and calls > 2, "creazione spezzata in più richieste (%d) e completata" % calls)
        check(sorted(Slow.log) == sorted(["campaigns", "adsets", "adcreatives", "ads"] * 2), "ogni elemento creato una volta sola: %s" % Slow.log)

        # due browser insieme sulla stessa campagna
        jobs.TIME_BUDGET = original_budget
        Slow.log = []
        cid5 = new_campaign("Online 5")
        ask(cid5, "create")

        def browser():
            for _ in range(100):
                with app.app_context():
                    c = dbmod.connect()
                    result = jobs.step(app, c, "campagna", cid5)
                    c.close()
                if result == "done":
                    return
                time.sleep(0.02)

        threads = [threading.Thread(target=browser) for _ in range(3)]
        [t_.start() for t_ in threads]
        [t_.join() for t_ in threads]
        check(statuses(cid5) == {"bozza"} and sorted(Slow.log) == sorted(["campaigns", "adsets", "adcreatives", "ads"] * 2),
              "tre pagine aperte insieme: nessun doppione")
    finally:
        services.make_client, jobs.TIME_BUDGET = original_make, original_budget

    # --- moduli contatti ---------------------------------------------------------------------------
    conn.execute("UPDATE gyms SET form_id='' WHERE id=?", (gyms[0]["id"],))
    web.post("/moduli", data={"_csrf": web.csrf("/moduli"), "action": "create", "gym_%s" % gyms[0]["slug"]: "on"})
    check(web.get("/moduli/stato.json").get_json()["running"], "moduli in coda")
    r = web.post("/moduli/avanza", headers={"X-CSRF": web.csrf("/moduli")})
    check(not r.get_json()["running"] and one("SELECT status FROM form_jobs WHERE gym_id=?", gyms[0]["id"]) == "simulato", "modulo provato (simulazione)")

    # --- eliminazione ------------------------------------------------------------------------------
    for c_ in (cid, cid2, cid3, cid4, cid5):
        web.post("/campagne/%d/azione" % c_, data={"_csrf": web.csrf("/campagne/%d" % c_), "action": "delete"})
        if c_ == cid:
            check(one("SELECT COUNT(*) FROM files") == 2, "grafiche usate da altre campagne: restano")
    check(one("SELECT COUNT(*) FROM campaigns") == 0 and one("SELECT COUNT(*) FROM campaign_items") == 0 and one("SELECT COUNT(*) FROM files") == 0,
          "eliminate le campagne spariscono righe e grafiche")

    # --- cambiare chiave chiude tutti --------------------------------------------------------------
    app.config["ACCESS_KEY"] = KEY + "-nuova"
    check(web.get("/").status_code == 403, "chiave cambiata: il vecchio accesso non vale più")
    check(web.get("/entra/" + KEY).status_code == 403 and web.get("/entra/" + KEY + "-nuova").status_code == 302, "vale solo il link nuovo")

    server.shutdown()
    print("\nTutti i controlli della versione online superati (%d)." % ok)
    return 0


if __name__ == "__main__":
    sys.exit(main())
