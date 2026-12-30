#!/usr/bin/env python3
"""Prova end-to-end in SIMULAZIONE (non contatta Meta, non tocca il database vero).

Uso:  .venv/bin/python tests/test_flow.py
"""
from __future__ import annotations

import io
import json
import re
import struct
import sys
import tempfile
import time
import zlib
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app import db as dbmod  # noqa: E402


def png(w: int, h: int) -> bytes:
    raw = b"".join(b"\x00" + b"\xed\x8b\x40" * w for _ in range(h))
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def token(html: str) -> str:
    return re.search(r'name="_csrf" value="([0-9a-f]+)"', html).group(1)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="fitactive-test-")
    app = create_app(tmp)
    c = app.test_client()
    ok = 0

    def check(cond, msg):
        nonlocal ok
        if not cond:
            print("✗", msg)
            raise SystemExit(1)
        ok += 1
        print("✓", msg)

    # --- nessun accesso con utente: solo uso locale ------------------------------------------------
    check(c.get("/").status_code == 200, "la piattaforma si apre direttamente, senza login")
    for gone in ("/login", "/setup", "/logout", "/utenti"):
        check(c.get(gone).status_code == 404, "%s non esiste più" % gone)
    check(c.get("/", headers={"Host": "evil.example.com"}).status_code == 400, "indirizzo diverso da 127.0.0.1/localhost rifiutato")
    check(c.get("/", headers={"Host": "127.0.0.1:5051"}).status_code == 200, "127.0.0.1 accettato")
    check(c.post("/impostazioni", data={"action": "mode", "mode": "reale", "confirm": "REALE"}).status_code == 400, "POST senza token CSRF rifiutato")

    # --- pagine ----------------------------------------------------------------
    for path in ("/", "/palestre", "/campagne", "/campagne/nuova", "/impostazioni", "/attivita"):
        check(c.get(path).status_code == 200, "GET %s" % path)
    check(c.get("/palestre/non-esiste").status_code == 404, "palestra inesistente → 404")

    conn = dbmod.connect(str(Path(tmp) / "piattaforma.db"))
    gyms = [dbmod.gym_dict(r) for r in conn.execute("SELECT * FROM gyms")]
    check(len(gyms) == 40, "40 palestre importate (%d)" % len(gyms))
    check(sum(g["standby"] for g in gyms) == 5, "5 palestre in stand-by")
    usable = [g for g in gyms if not g["standby"] and g["targeting"]][:3]
    check(len(usable) >= 2, "almeno 2 palestre con targeting")
    standby = [g for g in gyms if g["standby"]][0]

    # --- ID modulo ---------------------------------------------------------------
    t = token(c.get("/palestre").get_data(as_text=True))
    a, b = usable[0], usable[1]
    r = c.post("/palestre", data={"_csrf": t, "action": "save_forms", "form_%s" % a["slug"]: "4669378606679858"}, follow_redirects=True)
    check(b"1 ID modulo aggiornati" in r.data, "salvataggio ID modulo")
    r = c.post("/palestre", data={"_csrf": t, "action": "save_forms", "form_%s" % a["slug"]: "12ab"}, follow_redirects=True)
    check("non è un ID valido".encode() in r.data, "ID modulo non numerico rifiutato")
    r = c.post("/palestre", data={"_csrf": t, "action": "bulk", "bulk": "%s;4607178022943594\nPalestra Inesistente 123456789012" % b["name"]}, follow_redirects=True)
    check(b"1 palestre aggiornate" in r.data and b"Non applicata" in r.data, "elenco incollato applicato con avviso sulle righe non abbinate")

    # --- nuova campagna ------------------------------------------------------
    t = token(c.get("/campagne/nuova?tipo=contatti").get_data(as_text=True))
    start = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT09:00")
    end = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%dT23:00")

    def data(**over):
        d = {"_csrf": t, "name": "Black Friday 2026", "ad_keys": "1",
             "body_1": "Testo di prova 🖤", "title_1": "Titolo", "description_1": "Desc", "cta_1": "SIGN_UP",
             "budget_eur": "100", "start": start, "end": end,
             "gym_%s" % a["slug"]: "on", "gym_%s" % b["slug"]: "on", "gym_%s" % standby["slug"]: "on",
             "img_feed_1": (io.BytesIO(png(80, 100)), "feed.png"), "img_story_1": (io.BytesIO(png(90, 160)), "story.png")}
        d.update(over)
        return d

    r = c.post("/campagne/nuova", data=data(name=""), content_type="multipart/form-data")
    check(r.status_code == 400 and b"nome della campagna" in r.data, "nome mancante rifiutato")
    r = c.post("/campagne/nuova", data=data(budget_eur="abc"), content_type="multipart/form-data")
    check(r.status_code == 400 and b"Budget" in r.data, "budget non valido rifiutato")
    r = c.post("/campagne/nuova", data=data(end=start), content_type="multipart/form-data")
    check(r.status_code == 400 and b"fine deve essere dopo" in r.data, "fine prima dell'inizio rifiutata")
    r = c.post("/campagne/nuova", data=data(img_feed_1=(io.BytesIO(b"non sono un'immagine"), "x.png")), content_type="multipart/form-data")
    check(r.status_code == 400 and b"non" in r.data and b"valida" in r.data, "file non immagine rifiutato")
    check(b"Inserzione 1:" not in r.data, "con una sola inserzione i messaggi non hanno il prefisso «Inserzione N»")
    r = c.post("/campagne/nuova", data=data(img_feed_1=(io.BytesIO(png(80, 100)), "x.gif")), content_type="multipart/form-data")
    check(r.status_code == 400 and b"formato non valido" in r.data, "formato non JPG/PNG rifiutato")
    r = c.post("/campagne/nuova", data=data(), content_type="multipart/form-data")
    check(r.status_code == 302, "campagna creata")
    cid = int(r.headers["Location"].rsplit("/", 1)[1])
    items = conn.execute("SELECT * FROM campaign_items WHERE campaign_id=?", (cid,)).fetchall()
    check(len(items) == 2, "la palestra in stand-by è stata ignorata (elementi: %d)" % len(items))
    check(not list((Path(tmp) / "uploads").glob("*.tmp")), "nessun file temporaneo")

    page = c.get("/campagne/%d" % cid)
    check(page.status_code == 200 and b"Cosa verr" in page.data, "dettaglio con anteprima delle richieste")

    # --- crea bozze (simulazione) --------------------------------------------------
    def run(action, ids):
        tk = token(c.get("/campagne/%d" % cid).get_data(as_text=True))
        r = c.post("/campagne/%d/azione" % cid, data={"_csrf": tk, "action": action, "item": [str(i) for i in ids]})
        check(r.status_code == 302, "azione %s accettata" % action)
        for _ in range(100):
            if not json.loads(c.get("/campagne/%d/stato.json" % cid).data)["running"]:
                break
            time.sleep(0.1)
        time.sleep(0.3)
        return {r_["id"]: r_["status"] for r_ in conn.execute("SELECT id, status FROM campaign_items WHERE campaign_id=?", (cid,))}

    ids = [i["id"] for i in items]
    st = run("create", ids)
    check(set(st.values()) == {"bozza"}, "bozze create (in pausa): %s" % set(st.values()))
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (ids[0],)).fetchone()
    p = json.loads(row["payload_json"])
    check(p["campagna"]["status"] == "PAUSED" and p["gruppo_inserzioni"]["status"] == "PAUSED" and p["inserzione"]["status"] == "PAUSED",
          "campagna, gruppo e inserzione sono tutti PAUSED")
    check(p["campagna"]["objective"] == "OUTCOME_LEADS" and p["campagna"]["daily_budget"] == 10000, "obiettivo Contatti e budget in centesimi")
    check(p["gruppo_inserzioni"]["optimization_goal"] == "LEAD_GENERATION" and p["gruppo_inserzioni"]["destination_type"] == "ON_AD", "ottimizzazione lead su modulo")
    check(p["gruppo_inserzioni"]["targeting"]["geo_locations"]["custom_locations"], "targeting con zona e raggio")
    afs = p["creativita"]["asset_feed_spec"]
    check(afs["call_to_actions"][0]["value"]["lead_gen_form_id"] in ("4669378606679858", "4607178022943594"), "ID modulo nella creatività")
    check(len(afs["images"]) == 2 and len(afs["asset_customization_rules"]) == 2, "due grafiche con regole per posizionamento")
    check(row["simulated"] == 1, "elemento marcato come simulato")

    # --- pubblica / pausa -----------------------------------------------------------
    st = run("publish", ids)
    check(set(st.values()) == {"attiva"}, "pubblicazione (simulata): %s" % set(st.values()))
    st = run("pause", ids)
    check(set(st.values()) == {"in_pausa"}, "messa in pausa: %s" % set(st.values()))
    st = run("publish", ids[:1])
    check(st[ids[0]] == "attiva" and st[ids[1]] == "in_pausa", "si può ripubblicare solo l'elemento scelto")

    # --- sicurezza e regole ------------------------------------------------------------
    r = c.post("/campagne/%d/azione" % cid, data={"action": "publish"})
    check(r.status_code == 400, "azione senza CSRF rifiutata")
    tk = token(c.get("/impostazioni").get_data(as_text=True))
    r = c.post("/impostazioni", data={"_csrf": tk, "action": "mode", "mode": "reale", "confirm": "no"}, follow_redirects=True)
    check(b"scrivi REALE" in r.data and conn.execute("SELECT value FROM settings WHERE key='mode'").fetchone()[0] == "simulazione",
          "modalità reale NON attivabile senza conferma")
    check(c.get("/media/../secret_key").status_code in (404, 400), "nessun accesso a file fuori dai caricamenti")
    check(len(conn.execute("SELECT * FROM audit_log").fetchall()) >= 6, "registro attività compilato")


    # =====================================================================================
    # Correzioni dopo la revisione indipendente
    # =====================================================================================
    from app import meta as metamod, services  # noqa: E402

    # --- budget: formato rigido e tetto ------------------------------------------------------
    for bad in ("1.000", "1e6", "NaN", "Infinity", "-5", "0", "100,555", ""):
        try:
            services.eur_to_cents(bad, 500)
            check(False, "budget %r doveva essere rifiutato" % bad)
        except ValueError:
            pass
    check(services.eur_to_cents("100", 500) == 10000 and services.eur_to_cents("99,50", 500) == 9950, "budget validi convertiti in centesimi")
    try:
        services.eur_to_cents("600", 500)
        check(False, "tetto del budget")
    except ValueError:
        check(True, "budget sopra il tetto rifiutato")
    r = c.post("/campagne/nuova", data=data(budget_eur="1.000"), content_type="multipart/form-data")
    check(r.status_code == 400 and b"separatore" in r.data, "form: budget «1.000» rifiutato")
    r = c.post("/campagne/nuova", data=data(budget_eur="900"), content_type="multipart/form-data")
    check(r.status_code == 400 and b"tetto" in r.data, "form: budget oltre il tetto rifiutato")

    # --- immagini scambiate o difettose ------------------------------------------------------
    r = c.post("/campagne/nuova", data=data(img_feed_1=(io.BytesIO(png(90, 160)), "scambiata.png")), content_type="multipart/form-data")
    check(r.status_code == 400 and b"scambiato" in r.data, "grafica Feed che sembra Storie rifiutata")
    r = c.post("/campagne/nuova", data=data(img_story_1=(io.BytesIO(png(100, 100)), "scambiata.png")), content_type="multipart/form-data")
    check(r.status_code == 400 and b"scambiato" in r.data, "grafica Storie che sembra Feed rifiutata")
    r = c.post("/campagne/nuova", data=data(img_feed_1=(io.BytesIO(png(10, 0)), "zero.png")), content_type="multipart/form-data")
    check(r.status_code == 400, "immagine con altezza 0 rifiutata senza errore 500")

    # --- targeting copiato: opzioni non più supportate e Advantage+ esplicito -------------------
    t_in = {"geo_locations": {"custom_locations": [{"latitude": 1, "longitude": 2, "radius": 3, "distance_unit": "kilometer"}]},
            "age_min": 18, "age_max": 55, "facebook_positions": ["feed", "video_feeds"], "messenger_positions": ["story"],
            "instagram_positions": ["stream", "explore_home"], "publisher_platforms": ["facebook", "instagram", "messenger"]}
    t_out, removed = services.clean_targeting(t_in)
    check("video_feeds" not in t_out["facebook_positions"] and "messenger_positions" not in t_out and "explore_home" not in t_out["instagram_positions"],
          "posizionamenti non più supportati tolti (%d)" % len(removed))
    check(t_out["targeting_automation"]["advantage_audience"] == 0 and t_out["age_max"] == 55, "Advantage+ dichiarato esplicitamente (spento)")
    t_out, _ = services.clean_targeting({**t_in, "targeting_automation": {"advantage_audience": 1}})
    check(t_out["targeting_automation"]["advantage_audience"] == 1 and t_out["age_max"] == 65, "con Advantage+ acceso l'età massima è 65")

    # --- sicurezza ---------------------------------------------------------------------------
    fresh = app.test_client()
    check(fresh.post("/palestre", data={"_csrf": "x", "action": "bulk", "bulk": ""}).status_code == 400, "token CSRF «x» senza sessione rifiutato")
    fresh.get("/palestre")
    check(fresh.post("/palestre", data={"_csrf": "è-non-ascii", "action": "bulk", "bulk": ""}).status_code == 400, "token non ASCII → 400, non 500")
    h = fresh.get("/palestre").headers
    check(h.get("X-Frame-Options") == "DENY" and h.get("X-Content-Type-Options") == "nosniff", "intestazioni di sicurezza presenti")

    # --- errori di rete e verifica della creatività con un client finto (nessuna rete) -------------
    import urllib.request

    import itertools
    fake_ids = itertools.count(1)       # ID finti unici anche tra client diversi (come quelli veri di Meta)

    class FakeClient:
        simulated = False
        def __init__(self, fail_at=None, saved_form=None, ambiguous=True):
            self.fail_at, self.saved_form, self.ambiguous, self.calls = fail_at, saved_form, ambiguous, []
        def get(self, path, **kw):
            if "currency" in kw.get("fields", ""):
                return {"currency": "EUR", "account_status": 1}
            return {"asset_feed_spec": {"call_to_actions": [{"value": {"lead_gen_form_id": self.saved_form}}]},
                    "degrees_of_freedom_spec": {"creative_features_spec": {"text_translation": {"enroll_status": "OPT_IN"}}}}
        def upload_image(self, acc, path):
            return "HASH-" + acc
        def post(self, path, **kw):
            self.calls.append(path)
            if self.fail_at and path.endswith(self.fail_at):
                raise metamod.MetaError("risposta mancante", ambiguous=self.ambiguous)
            return {"id": "ID%d" % next(fake_ids)}

    t = token(c.get("/campagne/nuova?tipo=contatti").get_data(as_text=True))
    d2 = data(name="Prova client finto")
    d2.pop("gym_%s" % b["slug"], None)
    d2.update({"_csrf": t, "img_feed_1": (io.BytesIO(png(80, 100)), "f.png"), "img_story_1": (io.BytesIO(png(90, 160)), "s.png")})
    r = c.post("/campagne/nuova", data=d2, content_type="multipart/form-data")
    cid2 = int(r.headers["Location"].rsplit("/", 1)[1])
    iid = conn.execute("SELECT id FROM campaign_items WHERE campaign_id=?", (cid2,)).fetchone()["id"]
    uploads = Path(tmp) / "uploads"

    services.create_draft(conn, iid, FakeClient(fail_at="/campaigns"), uploads)
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (iid,)).fetchone()
    check(row["status"] == "errore" and "Esito incerto" in row["error"] and "campaign_id" not in row["meta_json"],
          "timeout su una scrittura → errore con avviso «esito incerto»")
    services.create_draft(conn, iid, FakeClient(saved_form="999"), uploads)
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (iid,)).fetchone()
    check(row["status"] == "errore" and "non ha salvato l'ID del modulo" in row["error"] and "ad_id" not in row["meta_json"],
          "se Meta non salva l'ID modulo, l'inserzione NON viene creata")
    good_form = conn.execute("SELECT form_id FROM gyms WHERE id=(SELECT gym_id FROM campaign_items WHERE id=?)", (iid,)).fetchone()["form_id"]
    fc = FakeClient(saved_form=good_form)
    services.create_draft(conn, iid, fc, uploads)
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (iid,)).fetchone()
    check(row["status"] == "bozza" and "text_translation" in row["note"], "bozza completata dopo l'errore, con avviso sulle opzioni automatiche di Meta")
    acc_id = conn.execute("SELECT ad_account_id FROM gyms WHERE form_id=?", (good_form,)).fetchone()[0]
    check(fc.calls == ["act_%s/ads" % acc_id], "la ripresa crea SOLO l'inserzione mancante, non ricrea campagna, gruppo e creatività (chiamate: %s)" % fc.calls)

    # --- modalità: un elemento creato in una modalità non si gestisce dall'altra --------------------
    ids_ = [i["id"] for i in items]
    conn.execute("UPDATE settings SET value='reale' WHERE key='mode'")
    conn.commit()
    tk = token(c.get("/campagne/%d" % cid).get_data(as_text=True))
    r = c.post("/campagne/%d/azione" % cid, data={"_csrf": tk, "action": "pause", "item": [str(i) for i in ids_]}, follow_redirects=True)
    check("Saltate perché create in modalità simulazione" in r.get_data(as_text=True),
          "elementi simulati non gestibili in modalità reale")
    check(not any(r_["status"] == "in_pausa" and r_["id"] == ids_[0] for r_ in conn.execute("SELECT id, status FROM campaign_items")) ,
          "l'elemento simulato non è stato toccato")
    conn.execute("UPDATE settings SET value='simulazione' WHERE key='mode'")
    conn.commit()

    # --- pausa raggiungibile anche dopo un errore --------------------------------------------------
    conn.execute("UPDATE campaign_items SET status='errore', error='Pubblicazione interrotta' WHERE id=?", (ids_[0],))
    conn.commit()
    st = run("pause", [ids_[0]])
    check(st[ids_[0]] == "in_pausa", "«Metti in pausa» funziona anche da uno stato di errore")
    st = run("sync", [ids_[0]])
    check("solo in modalità reale" in conn.execute("SELECT note FROM campaign_items WHERE id=?", (ids_[0],)).fetchone()["note"], "verifica stato: in simulazione non inventa nulla")

    # --- errori di rete convertiti, senza passare dalla rete -----------------------------------------
    orig = urllib.request.urlopen
    def boom(*a, **k):
        raise ConnectionResetError("reset")
    urllib.request.urlopen = boom
    try:
        try:
            metamod.MetaClient("t", "v26.0").post("123", status="PAUSED")
            check(False, "doveva fallire")
        except metamod.MetaError as e:
            check(e.ambiguous, "errore di rete su scrittura → MetaError con esito incerto")
        try:
            metamod.MetaClient("t", "v26.0")._request("GET", "act_1")
            check(False, "doveva fallire")
        except metamod.MetaError as e:
            check(not e.ambiguous, "errore di rete su lettura → MetaError, non ambiguo")
    finally:
        urllib.request.urlopen = orig
    check(metamod.DEFAULT_API_VERSION != "v23.0", "versione API aggiornata (%s)" % metamod.DEFAULT_API_VERSION)


    # --- eliminazione e messaggi chiari ------------------------------------------------------------
    tkx = token(c.get("/campagne/%d" % cid2).get_data(as_text=True))
    r = c.post("/campagne/%d/azione" % cid2, data={"_csrf": tkx, "action": "delete"}, follow_redirects=True)
    check("creati davvero su Meta".encode() in r.data, "campagna con elementi creati davvero su Meta: NON eliminabile")
    tkx = token(c.get("/campagne/%d" % cid).get_data(as_text=True))
    r = c.post("/campagne/%d/azione" % cid, data={"_csrf": tkx, "action": "create"}, follow_redirects=True)
    check("Prima spunta la casella".encode() in r.data, "azione senza palestre spuntate: messaggio chiaro")
    r = c.post("/campagne/%d/azione" % cid, data={"_csrf": tkx, "action": "create", "item": [str(ids_[0])]}, follow_redirects=True)
    import html as _html
    txt = _html.unescape(r.get_data(as_text=True))      # Jinja scrive l'apostrofo come &#39;
    check("non c'è nulla da creare" in txt and "Nessuna azione possibile" in txt, "bozza già creata: spiega perché non succede nulla")
    r = c.post("/campagne/%d/azione" % cid, data={"_csrf": tkx, "action": "delete"}, follow_redirects=True)
    check(b"Campagna eliminata" in r.data, "campagna creata solo in simulazione: eliminabile")
    check(conn.execute("SELECT COUNT(*) FROM campaign_items WHERE campaign_id=?", (cid,)).fetchone()[0] == 0, "elementi eliminati insieme alla campagna")


    # =====================================================================================
    # Più inserzioni nello stesso gruppo di inserzioni
    # =====================================================================================
    import html as _html

    def ad_fields(k):
        i = int(k)       # misure diverse per ogni inserzione, così anche i file (e gli hash) sono diversi
        return {"body_%s" % k: "Testo %s 🖤" % k, "title_%s" % k: "Titolo %s" % k, "description_%s" % k: "Desc %s" % k,
                "cta_%s" % k: "SIGN_UP",
                "img_feed_%s" % k: (io.BytesIO(png(80 + i, 100)), "f%s.png" % k),
                "img_story_%s" % k: (io.BytesIO(png(90 + i, 160)), "s%s.png" % k)}

    def multi(keys, **over):
        t_ = token(c.get("/campagne/nuova?tipo=contatti").get_data(as_text=True))
        d = {"_csrf": t_, "name": "Campagna multi", "ad_keys": ",".join(keys), "budget_eur": "100", "start": start, "end": end,
             "gym_%s" % a["slug"]: "on"}
        for k in keys:
            d.update(ad_fields(k))
        d.update(over)
        return d

    def post_new(data_):
        return c.post("/campagne/nuova", data=data_, content_type="multipart/form-data")

    def run_c(cid_, action, item_ids):
        tk_ = token(c.get("/campagne/%d" % cid_).get_data(as_text=True))
        c.post("/campagne/%d/azione" % cid_, data={"_csrf": tk_, "action": action, "item": [str(i) for i in item_ids], "confirm_publish": "1"})
        for _ in range(150):
            if not json.loads(c.get("/campagne/%d/stato.json" % cid_).data)["running"]:
                break
            time.sleep(0.1)
        time.sleep(0.3)
        return {x["id"]: x["status"] for x in conn.execute("SELECT id, status FROM campaign_items WHERE campaign_id=?", (cid_,))}

    def item_of(cid_):
        return conn.execute("SELECT id FROM campaign_items WHERE campaign_id=?", (cid_,)).fetchone()["id"]

    page = c.get("/campagne/nuova?tipo=contatti").get_data(as_text=True)
    check(page.count('class="adcard"') == 2 and 'name="body___K__"' in page and 'id="adtpl"' in page and 'name="ad_keys"' in page,
          "la pagina «Nuova campagna» ha la prima inserzione e il modello per aggiungerne altre")

    # --- controlli del modulo con più inserzioni ---
    n_files = len(list(uploads.iterdir()))
    r = post_new(multi(["1", "2"], body_2=""))
    check(r.status_code == 400 and "Inserzione 2: Inserisci il testo principale".encode() in r.data, "errore nella seconda inserzione: indicato con il numero")
    check(len(list(uploads.iterdir())) == n_files, "dopo un errore le grafiche già caricate di TUTTE le inserzioni vengono cancellate")
    check(b'name="body_2"' in r.data and "Testo 1".encode() in r.data, "dopo l'errore il modulo mostra ancora le due inserzioni con i testi scritti")
    r = post_new(multi(["1", "2"], img_feed_2=(io.BytesIO(png(90, 160)), "x.png")))
    check(r.status_code == 400 and "Inserzione 2: Grafica Feed".encode() in r.data and b"scambiato" in r.data, "grafica sbagliata nella seconda inserzione: errore con il numero")
    r = post_new(multi([str(i) for i in range(1, services.MAX_ADS + 2)]))
    check(r.status_code == 400 and b"al massimo %d inserzioni" % services.MAX_ADS in r.data, "oltre il massimo di %d inserzioni rifiutato" % services.MAX_ADS)
    check(len(list(uploads.iterdir())) == n_files, "anche dopo il rifiuto per troppe inserzioni nessun file resta sul disco")
    r = post_new(multi(["1", "2"], ad_name_1="Offerta", ad_name_2="offerta"))
    check(r.status_code == 400 and "già usato da un'altra inserzione" in _html.unescape(r.get_data(as_text=True)), "due inserzioni con lo stesso nome rifiutate")

    # --- 3 inserzioni (numeri 1, 3, 4: toglierne una nel modulo lascia un «buco») ---
    r = post_new(multi(["1", "3", "4"], ad_name_3="Offerta speciale", cta_4="GET_OFFER"))
    check(r.status_code == 302, "campagna con 3 inserzioni creata")
    cid3 = int(r.headers["Location"].rsplit("/", 1)[1])
    stored = json.loads(conn.execute("SELECT params_json FROM campaigns WHERE id=?", (cid3,)).fetchone()[0])
    check([x["body"] for x in stored["ads"]] == ["Testo 1 🖤", "Testo 3 🖤", "Testo 4 🖤"], "le 3 inserzioni sono salvate in ordine, ognuna col proprio testo")
    check(stored["ads"][2]["cta"] == "GET_OFFER" and stored["ads"][1]["name"] == "Offerta speciale", "pulsante e nome propri di ogni inserzione")
    check(len({x["images"]["feed"]["file"] for x in stored["ads"]}) == 3, "ogni inserzione ha le sue grafiche")
    page = c.get("/campagne/%d" % cid3).get_data(as_text=True)
    check("Inserzione 2 · Offerta speciale" in page and "3 inserzioni per palestra" in page and "creativita_3" in page,
          "il dettaglio mostra tutte le inserzioni e la richiesta prevista per ciascuna")
    check(b"<th>Inserzioni</th>" in c.get("/campagne").data, "l'elenco campagne ha la colonna «Inserzioni»")

    item3 = item_of(cid3)
    st = run_c(cid3, "create", [item3])
    check(st[item3] == "bozza", "bozza con 3 inserzioni creata (simulazione)")
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (item3,)).fetchone()
    ids3, sent3 = json.loads(row["meta_json"]), json.loads(row["payload_json"])
    check(len(ids3["ads"]) == 3 and len({x["ad_id"] for x in ids3["ads"]}) == 3 and len({x["creative_id"] for x in ids3["ads"]}) == 3,
          "una campagna, un gruppo, 3 creatività e 3 inserzioni distinte")
    check([k for k in sent3 if k.startswith("inserzione")] == ["inserzione_1", "inserzione_2", "inserzione_3"], "una richiesta di inserzione per ciascuna")
    check(all(sent3["inserzione_%d" % i]["status"] == "PAUSED" for i in (1, 2, 3)) and sent3["gruppo_inserzioni"]["status"] == "PAUSED"
          and sent3["campagna"]["status"] == "PAUSED", "campagna, gruppo e tutte le inserzioni sono PAUSED")
    base_name = "Campagna multi - %s" % a["name"]
    check(sent3["campagna"]["name"] == base_name == sent3["gruppo_inserzioni"]["name"],
          "il nome della palestra viene aggiunto da solo a campagna e gruppo")
    check([sent3["inserzione_%d" % i]["name"] for i in (1, 2, 3)]
          == [base_name + " - Inserzione 1", "Offerta speciale - %s" % a["name"], base_name + " - Inserzione 3"],
          "…e a ogni inserzione: «- Inserzione N» se non ne hai dato uno, altrimenti il tuo nome, sempre con la palestra")
    check({sent3["inserzione_%d" % i]["adset_id"] for i in (1, 2, 3)} == {ids3["adset_id"]}, "tutte le inserzioni stanno nello stesso gruppo di inserzioni")
    afs = [sent3["creativita_%d" % i]["asset_feed_spec"] for i in (1, 2, 3)]
    check([x["bodies"][0]["text"] for x in afs] == ["Testo 1 🖤", "Testo 3 🖤", "Testo 4 🖤"] and afs[2]["call_to_actions"][0]["type"] == "GET_OFFER",
          "ogni creatività ha testo e pulsante della propria inserzione")
    check(len({json.dumps(x["images"]) for x in afs}) == 3, "…e le proprie grafiche")
    check(sent3["campagna"]["daily_budget"] == 10000, "il budget resta uno solo, a livello di campagna")
    st = run_c(cid3, "publish", [item3])
    check(st[item3] == "attiva", "pubblicazione (simulata) di una campagna con 3 inserzioni")
    st = run_c(cid3, "pause", [item3])
    check(st[item3] == "in_pausa", "messa in pausa (simulata) di una campagna con 3 inserzioni")

    # --- campagna di notorietà ---------------------------------------------------------------
    page = c.get("/campagne/nuova").get_data(as_text=True)
    check("?tipo=contatti" in page and "?tipo=notorieta" in page and 'name="body_1"' not in page,
          "«Nuova campagna» chiede prima il tipo: modulo contatti o notorietà")
    page = c.get("/campagne/nuova?tipo=notorieta").get_data(as_text=True)
    check('name="kind" value="notorieta"' in page and "Nessun pulsante" in page and 'name="radius_km"' in page and 'name="frequency"' in page,
          "la pagina della notorietà ha obiettivo, frequenza, raggio e pulsante facoltativo")
    no_form = next(g for g in gyms if not g["standby"] and g["targeting"] and not g["form_id"]
                   and (g["targeting"].get("geo_locations") or {}).get("custom_locations") and g["slug"] != a["slug"])
    zone = no_form["targeting"]["geo_locations"]["custom_locations"]

    def aware(**over):
        t_ = token(c.get("/campagne/nuova?tipo=notorieta").get_data(as_text=True))
        d = {"_csrf": t_, "kind": "notorieta", "name": "Notorietà di prova", "ad_keys": "1", "body_1": "Testo notorietà 🧡",
             "cta_1": "", "goal": "REACH", "frequency": "2", "radius_km": "", "budget_eur": "10", "start": start, "end": end,
             "gym_%s" % no_form["slug"]: "on",
             "img_feed_1": (io.BytesIO(png(80, 100)), "feed.png"), "img_story_1": (io.BytesIO(png(90, 160)), "story.png")}
        d.update(over)
        return d

    r = post_new(aware(cta_1="SEE_DETAILS", link_1="fitactive"))
    check(r.status_code == 400 and b"serve un link" in r.data, "notorietà: pulsante senza un link valido rifiutato")
    r = post_new(aware(cta_1="SIGN_UP"))
    check(r.status_code == 400 and "Scegli il pulsante".encode() in r.data, "notorietà: i pulsanti del modulo contatti non sono ammessi")
    r = post_new(aware(frequency="50"))
    check(r.status_code == 400 and b"Frequenza massima" in r.data, "notorietà: frequenza fuori misura rifiutata")
    r = post_new(aware(radius_km="500"))
    check(r.status_code == 400 and b"Raggio" in r.data, "notorietà: raggio fuori misura rifiutato")
    r = c.post("/campagne/nuova", data=aware(kind="altro"), content_type="multipart/form-data")
    check(r.status_code == 400, "tipo di campagna sconosciuto rifiutato")

    r = post_new(aware(title_1="Titolo senza pulsante", description_1="Desc"))
    check(r.status_code == 302, "notorietà: campagna preparata anche per una palestra senza ID modulo")
    cid_n = int(r.headers["Location"].rsplit("/", 1)[1])
    page = c.get("/campagne/%d" % cid_n).get_data(as_text=True)
    check("Notorietà" in page and "Manca l&#39;ID del modulo" not in page and "Modulo:" not in page,
          "il dettaglio di una notorietà non parla di moduli")
    item_n = item_of(cid_n)
    st = run_c(cid_n, "create", [item_n])
    check(st[item_n] == "bozza", "notorietà: bozza creata (simulazione)")
    sent_n = json.loads(conn.execute("SELECT payload_json FROM campaign_items WHERE id=?", (item_n,)).fetchone()[0])
    camp_n, set_n, cr_n = sent_n["campagna"], sent_n["gruppo_inserzioni"], sent_n["creativita"]
    check(camp_n["objective"] == "OUTCOME_AWARENESS" and camp_n["daily_budget"] == 1000 and camp_n["status"] == "PAUSED",
          "campagna: obiettivo Notorietà, 10 € al giorno, in pausa")
    check(set_n["optimization_goal"] == "REACH" and set_n["status"] == "PAUSED" and "destination_type" not in set_n
          and set_n["frequency_control_specs"] == [{"event": "IMPRESSIONS", "interval_days": 7, "max_frequency": 2}],
          "gruppo: copertura, al massimo 2 volte in 7 giorni, nessuna destinazione da modulo")
    check(set_n["targeting"]["geo_locations"]["custom_locations"] == zone, "senza raggio la zona è quella delle campagne contatti")
    afs_n = cr_n["asset_feed_spec"]
    check(not any(k in afs_n for k in ("call_to_actions", "call_to_action_types", "link_urls", "titles"))
          and afs_n["ad_formats"] == ["AUTOMATIC_FORMAT"] and len(afs_n["images"]) == 2 and afs_n["bodies"][0]["text"] == "Testo notorietà 🧡",
          "creatività: due grafiche e un testo, senza pulsante, link, titolo né modulo")
    check(afs_n["asset_customization_rules"][0]["customization_spec"]["audience_network_positions"] == ["classic"]
          and all("link_url_label" not in r_ for r_ in afs_n["asset_customization_rules"]), "regole dei posizionamenti senza link")
    st = run_c(cid_n, "publish", [item_n])
    check(st[item_n] == "attiva", "notorietà: pubblicazione (simulata)")

    r = post_new(aware(name="Con pulsante", cta_1="SEE_DETAILS", link_1="https://fitactive.it/landing/app", title_1="Scarica l'app",
                       goal="AD_RECALL_LIFT", radius_km="7"))
    check(r.status_code == 302, "notorietà con pulsante, link e raggio preparata")
    cid_n2 = int(r.headers["Location"].rsplit("/", 1)[1])
    item_n2 = item_of(cid_n2)
    run_c(cid_n2, "create", [item_n2])
    sent_n2 = json.loads(conn.execute("SELECT payload_json FROM campaign_items WHERE id=?", (item_n2,)).fetchone()[0])
    set_n2, afs_n2 = sent_n2["gruppo_inserzioni"], sent_n2["creativita"]["asset_feed_spec"]
    check(set_n2["optimization_goal"] == "AD_RECALL_LIFT" and "frequency_control_specs" not in set_n2,
          "ricordo dell'inserzione: nessun limite di frequenza")
    check([p_["radius"] for p_ in set_n2["targeting"]["geo_locations"]["custom_locations"]] == [7] * len(zone), "il raggio scelto vale per ogni punto")
    stored_zone = conn.execute("SELECT targeting_json FROM gyms WHERE id=?", (no_form["id"],)).fetchone()[0]
    check(json.loads(stored_zone) == no_form["targeting"], "il raggio non modifica i dati della palestra")
    check(afs_n2["call_to_action_types"] == ["SEE_DETAILS"] and afs_n2["link_urls"][0]["website_url"] == "https://fitactive.it/landing/app"
          and "call_to_actions" not in afs_n2 and afs_n2["titles"][0]["text"] == "Scarica l'app",
          "con il pulsante: link e titolo presenti, mai un modulo")
    check(set(services.kind_of(json.loads(x[0])) for x in conn.execute("SELECT params_json FROM campaigns WHERE id IN (?,?)", (cid3, cid_n)))
          == {"contatti", "notorieta"}, "i due tipi convivono; le campagne senza tipo restano a modulo contatti")
    check(services.kind_of({"name": "vecchia"}) == "contatti", "le campagne preparate prima restano a modulo contatti")
    check(b"<th>Tipo</th>" in c.get("/campagne").data and "Notorietà".encode() in c.get("/campagne").data, "l'elenco campagne mostra il tipo")

    def aware2(**over):
        d = aware(name="Due inserzioni", ad_keys="1,2", cta_2="", body_2="Secondo testo",
                  img_feed_2=(io.BytesIO(png(81, 100)), "f2.png"), img_story_2=(io.BytesIO(png(91, 160)), "s2.png"))
        d.update(over)
        return d

    r = post_new(aware2())
    check(r.status_code == 302, "notorietà con due inserzioni senza pulsante: accettata")
    r = post_new(aware2(cta_2="SEE_DETAILS", link_2=""))
    check(r.status_code == 400 and "Inserzione 2: Con il pulsante serve un link".encode() in r.data,
          "notorietà: il link viene chiesto anche dalla seconda inserzione")
    r = post_new(aware2(title_1="Senza pulsante", cta_2="LEARN_MORE", link_2="https://fitactive.it/landing/app", title_2="Scopri"))
    check(r.status_code == 302, "notorietà: seconda inserzione con pulsante e link accettata")
    two = json.loads(conn.execute("SELECT params_json FROM campaigns WHERE id=?",
                                  (int(r.headers["Location"].rsplit("/", 1)[1]),)).fetchone()[0])["ads"]
    check(two[0]["title"] == "" and two[1]["title"] == "Scopri" and two[1]["link"] == "https://fitactive.it/landing/app",
          "ogni inserzione tiene i propri pulsante, link e titolo")

    class LikeMeta(FakeClient):
        """Come Meta: su una creatività senza pulsante rifiuta la lettura di call_to_actions."""
        def get(self, path, **kw):
            if "call_to_actions" in kw.get("fields", ""):
                raise metamod.MetaError("(#100) You do not have permission to access this field.", ambiguous=False)
            return super().get(path, **kw)
    r = post_new(aware2())
    item_real = item_of(int(r.headers["Location"].rsplit("/", 1)[1]))
    fake = LikeMeta()
    services.create_draft(conn, item_real, fake, uploads)
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (item_real,)).fetchone()
    check(row["status"] == "bozza" and len([x for x in fake.calls if x.endswith("/ads")]) == 2,
          "notorietà «reale» (client finto): la rilettura non chiede il modulo e le 2 inserzioni vengono create (%s)" % row["error"])
    check("text_translation" in row["note"], "notorietà: l'avviso sulle opzioni automatiche di Meta resta")

    # --- con un client «reale» finto: ordine delle chiamate, ripresa, interruzioni ---
    class FailOn(FakeClient):
        """Rifiuta le scritture sull'ID indicato."""
        def __init__(self, bad):
            super().__init__()
            self.bad = bad
        def post(self, path, **kw):
            if path == self.bad:
                self.calls.append(path)
                raise metamod.MetaError("rifiutato da Meta", ambiguous=False)
            return super().post(path, **kw)

    class FailNth(FakeClient):
        """La n-esima scrittura il cui percorso finisce con `suffix` va in timeout."""
        def __init__(self, suffix, nth, **kw):
            super().__init__(**kw)
            self.suffix, self.nth, self.seen = suffix, nth, 0
        def post(self, path, **kw):
            if path.endswith(self.suffix):
                self.seen += 1
                if self.seen == self.nth:
                    self.calls.append(path)
                    raise metamod.MetaError("risposta mancante", ambiguous=True)
            return super().post(path, **kw)

    form_a = "4669378606679858"
    acc_a = a["ad_account_id"]
    cid4 = int(post_new(multi(["1", "2", "3"], name="Campagna multi reale")).headers["Location"].rsplit("/", 1)[1])
    item4 = item_of(cid4)
    fc4 = FakeClient(saved_form=form_a)
    services.create_draft(conn, item4, fc4, uploads)
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (item4,)).fetchone()
    check(row["status"] == "bozza", "client finto: bozza con 3 inserzioni completata")
    check(fc4.calls == ["act_%s/campaigns" % acc_a, "act_%s/adsets" % acc_a] + ["act_%s/adcreatives" % acc_a, "act_%s/ads" % acc_a] * 3,
          "ordine: campagna, gruppo, poi creatività e inserzione di ognuna (%s)" % fc4.calls)
    ids4 = json.loads(row["meta_json"])
    ad_ids4 = [x["ad_id"] for x in ids4["ads"]]
    fc_pub = FakeClient()
    services.set_delivery(conn, item4, fc_pub, "ACTIVE")
    check(fc_pub.calls == ad_ids4 + [ids4["adset_id"], ids4["campaign_id"]],
          "pubblicazione: prima le inserzioni, poi il gruppo, per ultima la campagna")
    check(conn.execute("SELECT status FROM campaign_items WHERE id=?", (item4,)).fetchone()[0] == "attiva", "campagna con 3 inserzioni attiva")
    fc_pause = FakeClient()
    services.set_delivery(conn, item4, fc_pause, "PAUSED")
    check(fc_pause.calls == [ids4["campaign_id"], ids4["adset_id"]] + ad_ids4, "pausa: prima la campagna, così la spesa si ferma subito")
    services.set_delivery(conn, item4, FailOn(ids4["campaign_id"]), "ACTIVE")
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (item4,)).fetchone()
    check(row["status"] == "errore" and "interrotta dopo 4 di 5 passaggi" in row["error"] and "Verifica stato" in row["error"],
          "pubblicazione interrotta all'ultimo passo: la campagna resta in pausa e l'errore lo spiega (%s)" % row["error"][:60])

    cid5 = int(post_new(multi(["1", "2", "3"], name="Campagna multi ripresa")).headers["Location"].rsplit("/", 1)[1])
    item5 = item_of(cid5)
    services.create_draft(conn, item5, FailNth("/adcreatives", 2, saved_form=form_a), uploads)
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (item5,)).fetchone()
    ids5 = json.loads(row["meta_json"])
    check(row["status"] == "errore" and "creatività 2 di 3" in row["error"] and "Campagna multi ripresa - %s - Inserzione 2" % a["name"] in row["error"] and "Esito incerto" in row["error"],
          "errore sulla creatività della 2ª inserzione: dice quale e cosa cercare in Ads Manager")
    check("ad_id" in ids5["ads"][0] and "creative_id" not in ids5["ads"][1] and "campaign_id" in ids5 and "adset_id" in ids5,
          "restano salvati campagna, gruppo e la 1ª inserzione completa")
    fc6 = FakeClient(saved_form=form_a)
    services.create_draft(conn, item5, fc6, uploads)
    row = conn.execute("SELECT * FROM campaign_items WHERE id=?", (item5,)).fetchone()
    ids6 = json.loads(row["meta_json"])
    check(row["status"] == "bozza" and fc6.calls == ["act_%s/adcreatives" % acc_a, "act_%s/ads" % acc_a] * 2,
          "la ripresa crea SOLO la 2ª e la 3ª inserzione (chiamate: %s)" % fc6.calls)
    check(ids6["campaign_id"] == ids5["campaign_id"] and ids6["ads"][0] == ids5["ads"][0] and len({x["ad_id"] for x in ids6["ads"]}) == 3,
          "campagna, gruppo e 1ª inserzione non sono stati ricreati")

    # --- campagne create prima di questa funzione: un'unica inserzione con testo e grafiche nei parametri ---
    legacy = {"name": "Vecchia campagna", "body": "Testo vecchio", "title": "T", "description": "", "cta": "SIGN_UP",
              "budget_eur": "50", "start": start, "end": end, "append_gym": False,
              "images": {"feed": {"file": "vecchia_feed.png", "original": "f.png", "w": 80, "h": 100},
                         "story": {"file": "vecchia_story.png", "original": "s.png", "w": 90, "h": 160}}}
    (uploads / "vecchia_feed.png").write_bytes(png(80, 100))
    (uploads / "vecchia_story.png").write_bytes(png(90, 160))
    old_ids = {"campaign_id": "SIM-1", "adset_id": "SIM-2", "creative_id": "SIM-3", "ad_id": "SIM-4", "hash_feed": "h1", "hash_story": "h2",
               "budget_level": "campagna"}
    cid_old = conn.execute("INSERT INTO campaigns(name, params_json, created_by, created_at) VALUES (?,?,?,?)",
                           ("Vecchia campagna", json.dumps(legacy), "t", dbmod.now_iso())).lastrowid
    conn.execute("INSERT INTO campaign_items(campaign_id, gym_id, status, simulated, meta_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                 (cid_old, a["id"], "bozza", 1, json.dumps(old_ids), dbmod.now_iso(), dbmod.now_iso()))
    conn.commit()
    check(len(services.get_ads(legacy)) == 1 and services.is_complete(old_ids, 1) and services.is_created(old_ids), "una bozza creata con la versione precedente si riconosce come completa")
    check(services.normalize_ids({"campaign_id": "1", "ad_id": "2"})["ads"] == [{"ad_id": "2"}] and services.normalize_ids({})["ads"] == [] and not services.is_created({}),
          "ID salvati nel formato vecchio e vuoti letti correttamente")
    check(services.delivery_targets(old_ids, 1, "ACTIVE") == [("inserzione", "SIM-4"), ("gruppo", "SIM-2"), ("campagna", "SIM-1")], "ordine di pubblicazione anche per le vecchie bozze")
    check(c.get("/campagne/%d" % cid_old).status_code == 200, "una campagna preparata con la versione precedente si apre ancora")
    st = run_c(cid_old, "publish", [item_of(cid_old)])
    check(set(st.values()) == {"attiva"}, "…e si può ancora pubblicare")

    # =====================================================================================
    # Moduli contatti: modello uguale per tutte le Pagine, ID diverso per ognuna
    # =====================================================================================
    from app import forms  # noqa: E402

    check(c.get("/moduli").status_code == 200 and b"Moduli contatti" in c.get("/moduli").data, "pagina «Moduli» raggiungibile")
    check(b">Moduli</a>" in c.get("/").data, "«Moduli» è nel menu")
    spec0 = forms.get_spec(dbmod.get_settings(conn))
    check(forms.validate_spec(spec0) == [] and [q["type"] for q in spec0["questions"]] == ["CHOICE", "FULL_NAME", "PHONE", "EMAIL"],
          "il modello di partenza (copia del modulo «bf standard») è valido")
    body0 = forms.payload(spec0)
    check(body0["questions"][0] == {"type": "CUSTOM", "key": "come_preferisci_essere_contattato", "label": "Come preferisci essere contattato?",
                                    "options": [{"key": "whatsapp", "value": "Whatsapp"}, {"key": "chiamata", "value": "Chiamata"}]}
          and body0["questions"][1:] == [{"type": "FULL_NAME"}, {"type": "PHONE"}, {"type": "EMAIL"}],
          "richiesta a Meta: domanda a scelta con chiavi pulite + domande standard")
    check(body0["privacy_policy"]["url"].startswith("https://") and body0["thank_you_page"]["button_type"] == "VIEW_WEBSITE", "privacy e schermata finale presenti")

    # --- controlli sul modello ---
    def spec_with(**over):
        s = json.loads(json.dumps(spec0))
        s.update(over)
        return s
    bad_cases = [
        (spec_with(questions=[]), "almeno una domanda"),
        (spec_with(questions=[{"type": "FULL_NAME"}]), "telefono o l'email"),
        (spec_with(questions=[{"type": "PHONE"}, {"type": "PHONE"}]), "una sola volta"),
        (spec_with(questions=[{"type": "PHONE"}, {"type": "CHOICE", "label": "Scegli", "options": ["Solo una"]}]), "almeno 2 risposte"),
        (spec_with(questions=[{"type": "PHONE"}, {"type": "TEXT", "label": ""}]), "testo della domanda"),
        (spec_with(name=" "), "nome al modulo"),
        (spec_with(privacy_url="www.fitactive.it"), "http"),
    ]
    for s_, needle in bad_cases:
        errs = forms.validate_spec(s_)
        check(any(needle in e for e in errs), "modello non valido rifiutato: «%s»" % needle)
    check(forms._unique("a", {"a"}) == "a_2" and forms.slug("Come preferisci essere contattato?") == "come_preferisci_essere_contattato"
          and forms.slug("Perché è già così!") == "perche_e_gia_cosi", "chiavi delle domande: senza accenti né simboli, mai duplicate")

    # --- salvataggio del modello dal modulo ---
    t = token(c.get("/moduli").get_data(as_text=True))
    spec_form = {"_csrf": t, "action": "save_spec", "name": "Modulo di prova", "headline": "Solo per ricontattarti", "q_keys": "1,2,5",
                 "q_type_1": "TEXT", "q_label_1": "Qual è il tuo obiettivo?", "q_type_2": "PHONE", "q_type_5": "CHOICE",
                 "q_label_5": "Quando?", "q_options_5": "Subito\nQuesta settimana\n\n",
                 "privacy_url": "https://example.com/privacy", "privacy_text": "Privacy", "thank_title": "Grazie", "thank_body": "",
                 "thank_button": "Vai al sito", "thank_url": "https://example.com/", "optimized": "1"}
    r = c.post("/moduli", data=spec_form, follow_redirects=True)
    saved = forms.get_spec(dbmod.get_settings(conn))
    check(b"Modello del modulo salvato" in r.data and saved["name"] == "Modulo di prova" and [q["type"] for q in saved["questions"]] == ["TEXT", "PHONE", "CHOICE"]
          and saved["questions"][2]["options"] == ["Subito", "Questa settimana"], "modello salvato (domande, ordine e risposte, righe vuote ignorate)")
    r = c.post("/moduli", data={**spec_form, "q_keys": "2"}, follow_redirects=False)
    check(r.status_code == 302, "modello con solo il telefono valido")
    r = c.post("/moduli", data={**spec_form, "q_keys": "1", "name": ""})
    check(r.status_code == 400 and b"Dai un nome" in r.data and b"telefono o l" in r.data, "modello non valido: errori mostrati, nulla salvato")
    check(forms.get_spec(dbmod.get_settings(conn))["name"] == "Modulo di prova", "il modello non valido non ha sovrascritto quello salvato")
    r = c.post("/moduli", data={k: v for k, v in spec_form.items() if k != "_csrf"})
    check(r.status_code == 400, "salvataggio del modello senza CSRF rifiutato")
    # si rimette il modello standard per i test seguenti
    c.post("/moduli", data={"_csrf": token(c.get("/moduli").get_data(as_text=True)), "action": "save_spec", "name": forms.DEFAULT_SPEC["name"],
                            "headline": forms.DEFAULT_SPEC["headline"], "q_keys": "1,2,3,4", "q_type_1": "CHOICE",
                            "q_label_1": "Come preferisci essere contattato?", "q_options_1": "Whatsapp\nChiamata",
                            "q_type_2": "FULL_NAME", "q_type_3": "PHONE", "q_type_4": "EMAIL",
                            "privacy_url": forms.DEFAULT_SPEC["privacy_url"], "privacy_text": forms.DEFAULT_SPEC["privacy_text"],
                            "thank_title": forms.DEFAULT_SPEC["thank_title"], "thank_body": forms.DEFAULT_SPEC["thank_body"],
                            "thank_button": forms.DEFAULT_SPEC["thank_button"], "thank_url": forms.DEFAULT_SPEC["thank_url"], "optimized": "1"})
    check(forms.payload(forms.get_spec(dbmod.get_settings(conn))) == body0, "modello standard ripristinato identico")

    # --- creazione in SIMULAZIONE: nessun ID salvato ---
    nof = [g for g in (dbmod.gym_dict(r_) for r_ in conn.execute("SELECT * FROM gyms")) if not g["standby"] and g["page_id"] and not g["form_id"]]
    check(len(nof) >= 3, "ci sono palestre senza ID modulo su cui provare (%d)" % len(nof))
    g1, g2 = nof[0], nof[1]

    def create_forms(slugs, confirm=False):
        tk_ = token(c.get("/moduli").get_data(as_text=True))
        d_ = {"_csrf": tk_, "action": "create"}
        d_.update({"gym_%s" % s: "on" for s in slugs})
        if confirm:
            d_["confirm_create"] = "1"
        r_ = c.post("/moduli", data=d_, follow_redirects=True)
        for _ in range(100):
            if not json.loads(c.get("/moduli/stato.json").data)["running"]:
                break
            time.sleep(0.1)
        time.sleep(0.3)
        return r_

    def job(g):
        return conn.execute("SELECT * FROM form_jobs WHERE gym_id=?", (g["id"],)).fetchone()

    def gym_form(g):
        return conn.execute("SELECT form_id FROM gyms WHERE id=?", (g["id"],)).fetchone()[0]

    r = create_forms([g1["slug"]])
    check(b"solo una prova" in r.data and job(g1)["status"] == "simulato" and gym_form(g1) == "", "simulazione: stato «Simulato» e NESSUN ID salvato")
    check(any("moduli: INIZIO" in x[0] for x in conn.execute("SELECT action FROM audit_log")), "registro attività: inizio creazione moduli")
    r = create_forms([])
    check(b"Spunta almeno una palestra" in r.data, "nessuna palestra spuntata: messaggio chiaro")
    r = c.post("/moduli", data={"_csrf": token(c.get("/moduli").get_data(as_text=True)), "action": "create", "gym_%s" % standby["slug"]: "on"}, follow_redirects=True)
    check(b"Spunta almeno una palestra" in r.data, "una palestra in stand-by non è creabile")

    # --- creazione «reale» con un client finto (nessuna rete) ---
    class FormClient:
        simulated = False
        def __init__(self, existing=None, fail=None, ambiguous=False):
            self.existing, self.fail, self.ambiguous, self.posts, self.gets = existing or [], fail, ambiguous, [], []
        def with_token(self, token_):
            return self
        def get(self, path, **kw):
            self.gets.append(path)
            if path.endswith("/leadgen_forms"):
                return {"data": self.existing}
            if kw.get("fields") == "access_token":
                return {"access_token": "TOKEN-DI-PAGINA"}
            return {"id": path, "status": "ACTIVE", "questions": [{"type": "CUSTOM"}, {"type": "FULL_NAME"}, {"type": "PHONE"}, {"type": "EMAIL"}]}
        def post(self, path, **kw):
            self.posts.append((path, kw))
            if self.fail:
                raise metamod.MetaError(self.fail, ambiguous=self.ambiguous)
            return {"id": "9%016d" % next(fake_ids)}

    spec_now = forms.get_spec(dbmod.get_settings(conn))
    fcl = FormClient()
    res = forms.create_form(fcl, g1, spec_now)
    check(res["form_id"].isdigit() and not res["adopted"] and fcl.posts[0][0] == "%s/leadgen_forms" % g1["page_id"] and fcl.posts[0][1] == body0,
          "creazione: richiesta alla Pagina giusta con il modello standard")
    check(forms.create_form(FormClient(existing=[{"id": "555", "name": spec_now["name"].upper(), "status": "ACTIVE"}]), g1, spec_now)["form_id"] == "555",
          "se sulla Pagina c'è già un modulo attivo con lo stesso nome, lo collega (maiuscole ignorate)")
    fc_ex = FormClient(existing=[{"id": "555", "name": spec_now["name"], "status": "ARCHIVED"}, {"id": "556", "name": "Altro nome", "status": "ACTIVE"}])
    forms.create_form(fc_ex, g1, spec_now)
    check(len(fc_ex.posts) == 1, "un modulo archiviato o con un altro nome NON viene riusato: se ne crea uno nuovo")
    check(forms.create_form(forms.metamod.SimClient(), g1, spec_now)["simulated"], "con il client di simulazione non si scrive nulla")

    conn.execute("UPDATE settings SET value='reale' WHERE key='mode'")
    conn.commit()
    orig_make = services.make_client
    services.make_client = lambda app_, settings_: FORM_CLIENT[0]
    try:
        FORM_CLIENT = [FormClient()]
        r = c.post("/moduli", data={"_csrf": token(c.get("/moduli").get_data(as_text=True)), "action": "create", "gym_%s" % g1["slug"]: "on"})
        check(r.status_code == 400, "modalità reale: senza conferma esplicita la creazione è rifiutata")
        r = create_forms([g1["slug"], g2["slug"]], confirm=True)
        check(job(g1)["status"] == "creato" and job(g2)["status"] == "creato" and gym_form(g1).isdigit() and gym_form(g2).isdigit() and gym_form(g1) != gym_form(g2),
              "modalità reale (client finto): modulo creato per ogni Pagina, con ID diverso, salvato nella palestra")
        check(job(g1)["form_id"] == gym_form(g1), "l'esito registra l'ID creato")
        page_ids = [p[0].split("/")[0] for p in FORM_CLIENT[0].posts]
        check(sorted(page_ids) == sorted([g1["page_id"], g2["page_id"]]), "un modulo per Pagina, ognuna sulla propria (%s)" % page_ids)
        check(any("modulo creato per" in x[0] for x in conn.execute("SELECT action FROM audit_log")), "registro attività: modulo creato")
        old = gym_form(g1)
        before = len(FORM_CLIENT[0].posts)
        r = create_forms([g1["slug"]], confirm=True)
        check(b"Spunta almeno una palestra" in r.data and len(FORM_CLIENT[0].posts) == before and gym_form(g1) == old,
              "una palestra che ha già un ID modulo non viene toccata né ricreata")
        page = c.get("/moduli").get_data(as_text=True)
        check(g1["name"] + ";" + old in page, "l'elenco per Relatia contiene palestra e ID")

        # errore di Meta: la palestra resta senza ID e l'errore è mostrato
        FORM_CLIENT[0] = FormClient(fail="Permesso mancante (codice 200)")
        r = create_forms([nof[2]["slug"]], confirm=True)
        j = job(nof[2])
        check(j["status"] == "errore" and "Permesso mancante" in j["error"] and gym_form(nof[2]) == "", "errore di Meta: nessun ID salvato, errore spiegato")
        # esito incerto (timeout): messaggio che dice di controllare, e il nuovo tentativo ricollega invece di duplicare
        FORM_CLIENT[0] = FormClient(fail="Connessione interrotta", ambiguous=True)
        create_forms([nof[2]["slug"]], confirm=True)
        check("Esito incerto" in job(nof[2])["error"] and "senza crearne un altro" in job(nof[2])["error"], "timeout: avviso «esito incerto»")
        FORM_CLIENT[0] = FormClient(existing=[{"id": "777000111222", "name": spec_now["name"], "status": "ACTIVE"}])
        create_forms([nof[2]["slug"]], confirm=True)
        check(job(nof[2])["status"] == "adottato" and gym_form(nof[2]) == "777000111222" and FORM_CLIENT[0].posts == [],
              "nuovo tentativo dopo un timeout: collega il modulo già creato, senza duplicarlo")
    finally:
        services.make_client = orig_make
        conn.execute("UPDATE settings SET value='simulazione' WHERE key='mode'")
        conn.commit()

    print("\nTutti i controlli superati (%d)." % ok)
    return 0


if __name__ == "__main__":
    sys.exit(main())
