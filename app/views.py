"""Pagine della piattaforma: cruscotto, palestre, campagne, impostazioni, attività."""
from __future__ import annotations

import json
import re
import struct
import unicodedata
import uuid
from datetime import datetime

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request,
                   send_from_directory, url_for)

from . import forms, jobs, storage
from . import meta as metamod
from . import services
from .auth import login_required, current_user
from .db import (DEFAULT_SETTINGS, get_db, get_settings, gym_dict, log_event, now_iso, set_setting,
                 sync_gyms, sync_gyms_from_seed)

bp = Blueprint("views", __name__)

FORM_ID_RE = re.compile(r"^\d{8,20}$")
UPLOAD_NAME_RE = re.compile(r"^[0-9a-f]{32}\.(jpg|png)$")
ALLOWED_IMG = {"jpg", "jpeg", "png"}
REQUIRED_SCOPES = ["ads_management", "ads_read", "business_management", "pages_show_list", "pages_read_engagement"]


# ----------------------------------------------------------------------------- filtri per i template
@bp.app_template_filter("dt")
def _dt(value):
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return value


@bp.app_template_filter("fromjson")
def _fromjson(value):
    try:
        return json.loads(value) if value else {}
    except ValueError:
        return {}


@bp.app_template_filter("prettyjson")
def _prettyjson(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


@bp.app_context_processor
def inject_globals():
    try:
        settings = get_settings(get_db())
    except Exception:
        settings = dict(DEFAULT_SETTINGS)
    return {"app_settings": settings, "STATUS_LABEL": services.STATUS_LABEL, "CTA_LABEL": services.CTA_LABEL,
            "KINDS": services.KINDS, "kind_of": lambda c: services.kind_of(json.loads(c["params_json"]))}


# ----------------------------------------------------------------------------- utilità
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"fitactive", " ", s)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def image_info(path):
    """(larghezza, altezza) di un PNG o JPEG leggendo solo l'intestazione; None se non riconosciuto."""
    with open(path, "rb") as f:
        head = f.read(26)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", head[16:24])
        if head[:2] == b"\xff\xd8":
            f.seek(2)
            while True:
                marker = f.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    return None
                code = marker[1]
                if code in (0xD8, 0x01) or 0xD0 <= code <= 0xD7:
                    continue
                size = f.read(2)
                if len(size) < 2:
                    return None
                length = struct.unpack(">H", size)[0]
                if 0xC0 <= code <= 0xCF and code not in (0xC4, 0xC8, 0xCC):
                    data = f.read(5)
                    h, w = struct.unpack(">HH", data[1:5])
                    return w, h
                f.seek(length - 2, 1)
    return None


def _gyms(conn, where="1=1"):
    return [gym_dict(r) for r in conn.execute("SELECT * FROM gyms WHERE %s ORDER BY standby, name COLLATE NOCASE" % where)]


def _items(conn, campaign_id):
    rows = conn.execute(
        "SELECT i.*, g.name AS gym_name, g.page_name, g.ig_username, g.ad_account_id, g.ad_account_name, g.account_mode, "
        "g.form_id, g.standby FROM campaign_items i JOIN gyms g ON g.id=i.gym_id WHERE i.campaign_id=? "
        "ORDER BY g.name COLLATE NOCASE", (campaign_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["ids"] = services.normalize_ids(json.loads(d["meta_json"] or "{}"))
        d["created"] = services.is_created(d["ids"])
        d["payload"] = json.loads(d["payload_json"] or "{}")
        acc, adset = d["ad_account_id"], d["ids"].get("adset_id", "")
        d["manager_url"] = ("https://adsmanager.facebook.com/adsmanager/manage/adsets?act=%s&selected_adset_ids=%s" % (acc, adset)
                            if adset and not adset.startswith("SIM-") else "")
        out.append(d)
    return out


# ----------------------------------------------------------------------------- cruscotto
@bp.route("/")
@login_required
def dashboard():
    db = get_db()
    gyms = _gyms(db)
    attive = [g for g in gyms if not g["standby"] and g["active"]]
    stats = {
        "totale": len(gyms), "attive": len(attive), "standby": sum(g["standby"] for g in gyms),
        "senza_modulo": sum(1 for g in attive if not g["form_id"]),
        "da_verificare": sum(1 for g in attive if g["needs_review"]),
        "modulo_suggerito": sum(1 for g in attive if not g["form_id"] and g["form_id_suggested"]),
    }
    campaigns = db.execute(
        "SELECT c.*, (SELECT COUNT(*) FROM campaign_items WHERE campaign_id=c.id) AS n, "
        "(SELECT COUNT(*) FROM campaign_items WHERE campaign_id=c.id AND status='bozza') AS n_bozza, "
        "(SELECT COUNT(*) FROM campaign_items WHERE campaign_id=c.id AND status='attiva') AS n_attive, "
        "(SELECT COUNT(*) FROM campaign_items WHERE campaign_id=c.id AND status='errore') AS n_errori "
        "FROM campaigns c ORDER BY c.id DESC LIMIT 8").fetchall()
    return render_template("dashboard.html", stats=stats, campaigns=campaigns)


# ----------------------------------------------------------------------------- palestre
@bp.route("/palestre", methods=["GET", "POST"])
@login_required
def gyms():
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        if request.form.get("use_suggested"):
            action = "use_suggested"
        who = current_user()["email"]
        if action == "save_forms":
            changed, errors = 0, []
            for g in _gyms(db):
                raw = request.form.get("form_%s" % g["slug"])
                if raw is None:
                    continue
                raw = raw.strip()
                if raw and not FORM_ID_RE.match(raw):
                    errors.append("%s: «%s» non è un ID valido (solo cifre)" % (g["name"], raw))
                    continue
                if raw != g["form_id"]:
                    db.execute("UPDATE gyms SET form_id=?, updated_at=? WHERE id=?", (raw, now_iso(), g["id"]))
                    changed += 1
                    log_event(db, who, "ID modulo %s: %s → %s" % (g["name"], g["form_id"] or "(vuoto)", raw or "(vuoto)"))
            db.commit()
            for e in errors:
                flash(e, "error")
            flash("Salvato: %d ID modulo aggiornati." % changed if changed else "Nessuna modifica da salvare.", "ok")
        elif action == "bulk":
            gyms_ = [g for g in _gyms(db) if not g["standby"]]
            applied, unmatched = 0, []
            for line in request.form.get("bulk", "").splitlines():
                line = line.strip()
                if not line:
                    continue
                m = re.match(r"^(.*?)[\s;,:\t]+(\d{8,20})\s*$", line)
                if not m:
                    unmatched.append(line)
                    continue
                key = _norm(m.group(1))
                exact = [g for g in gyms_ if _norm(g["name"]) == key or _norm(g["page_name"]) == key]
                cand = exact or [g for g in gyms_ if key and (key in _norm(g["name"]) or _norm(g["name"]) in key)]
                if len(cand) != 1:
                    unmatched.append(line + ("  (nome ambiguo)" if cand else "  (palestra non trovata)"))
                    continue
                g = cand[0]
                db.execute("UPDATE gyms SET form_id=?, updated_at=? WHERE id=?", (m.group(2), now_iso(), g["id"]))
                log_event(db, who, "ID modulo %s: %s → %s (incolla elenco)" % (g["name"], g["form_id"] or "(vuoto)", m.group(2)))
                applied += 1
            db.commit()
            flash("Elenco applicato: %d palestre aggiornate." % applied, "ok")
            for u in unmatched[:15]:
                flash("Non applicata: %s" % u, "error")
        elif action == "use_suggested":
            g = db.execute("SELECT * FROM gyms WHERE slug=?", (request.form.get("use_suggested", ""),)).fetchone()
            if g and g["form_id_suggested"]:
                db.execute("UPDATE gyms SET form_id=?, updated_at=? WHERE id=?", (g["form_id_suggested"], now_iso(), g["id"]))
                log_event(db, who, "ID modulo %s confermato dal suggerito: %s" % (g["name"], g["form_id_suggested"]))
                db.commit()
                flash("%s: ID modulo confermato." % g["name"], "ok")
        return redirect(url_for("views.gyms"))
    return render_template("gyms.html", gyms=_gyms(db))


@bp.route("/palestre/<slug>", methods=["GET", "POST"])
@login_required
def gym_detail(slug):
    db = get_db()
    row = db.execute("SELECT * FROM gyms WHERE slug=?", (slug,)).fetchone()
    if not row:
        abort(404)
    if request.method == "POST":
        who = current_user()["email"]
        form_id = request.form.get("form_id", "").strip()
        if form_id and not FORM_ID_RE.match(form_id):
            flash("L'ID del modulo deve contenere solo cifre.", "error")
        else:
            active = 1 if request.form.get("active") else 0
            db.execute("UPDATE gyms SET form_id=?, notes=?, active=?, updated_at=? WHERE id=?",
                       (form_id, request.form.get("notes", "").strip()[:1000], active, now_iso(), row["id"]))
            log_event(db, who, "palestra %s modificata (modulo %s, attiva %s)" % (row["name"], form_id or "(vuoto)", active))
            db.commit()
            flash("Salvato.", "ok")
        return redirect(url_for("views.gym_detail", slug=slug))
    return render_template("gym_detail.html", g=gym_dict(row))


# ----------------------------------------------------------------------------- moduli contatti
def _q_keys(f) -> list:
    keys = []
    for k in f.get("q_keys", "").split(","):
        k = k.strip()
        if re.fullmatch(r"[0-9]{1,3}", k) and k not in keys:
            keys.append(k)
    return keys


def _read_spec(f) -> dict:
    """Legge dal modulo la definizione del modulo contatti standard (senza controllarla)."""
    questions = []
    for k in _q_keys(f):
        t = f.get("q_type_%s" % k, "")
        if t not in forms.QUESTION_LABEL:
            continue
        q = {"type": t}
        if t in ("CHOICE", "TEXT"):
            q["label"] = f.get("q_label_%s" % k, "").strip()
        if t == "CHOICE":
            q["options"] = [o.strip() for o in f.get("q_options_%s" % k, "").splitlines() if o.strip()]
        questions.append(q)
    spec = {"name": f.get("name", "").strip(), "locale": "it_IT", "headline": f.get("headline", "").strip(),
            "questions": questions, "optimized_for_quality": bool(f.get("optimized"))}
    for field in ("privacy_url", "privacy_text", "thank_title", "thank_body", "thank_button", "thank_url"):
        spec[field] = f.get(field, "").strip()
    return spec


def _forms_context(db, spec, errors=None):
    running = forms.is_running()          # prima di leggere gli esiti: può annullare un lavoro abbandonato
    gyms_ = _gyms(db)
    jobs = {r["gym_id"]: dict(r) for r in db.execute("SELECT * FROM form_jobs")}
    for g in gyms_:
        g["job"] = jobs.get(g["id"])
        g["can_create"] = bool(not g["standby"] and g["active"] and g["page_id"] and not g["form_id"])
    try:
        sample = forms.payload(spec) if not forms.validate_spec(spec) else None
    except (KeyError, ValueError):
        sample = None
    return dict(spec=spec, gyms=gyms_, qtypes=forms.QUESTION_TYPES, sample=sample, running=running,
                form_status=forms.FORM_STATUS_LABEL, max_questions=forms.MAX_QUESTIONS)


@bp.route("/moduli", methods=["GET", "POST"])
@login_required
def forms_page():
    db = get_db()
    settings = get_settings(db)
    who = current_user()["email"]
    if request.method == "POST":
        action = request.form.get("action")
        if action == "save_spec":
            spec = _read_spec(request.form)
            errors = forms.validate_spec(spec)
            if errors:
                for e in errors:
                    flash(e, "error")
                ctx = _forms_context(db, spec)
                ctx["q_keys"] = [str(i) for i in range(1, len(spec["questions"]) + 1)]
                return render_template("forms.html", **ctx), 400
            forms.save_spec(db, spec)
            db.commit()
            log_event(db, who, "modulo contatti standard salvato («%s», %d domande)" % (spec["name"], len(spec["questions"])))
            flash("Modello del modulo salvato. I moduli già creati non cambiano: valgono per quelli che crei da ora.", "ok")
        elif action == "create":
            spec = forms.get_spec(settings)
            errors = forms.validate_spec(spec)
            if errors:
                flash("Il modello del modulo non è valido: " + " ".join(errors), "error")
                return redirect(url_for("views.forms_page"))
            chosen = [g for g in _gyms(db) if request.form.get("gym_%s" % g["slug"])
                      and not g["standby"] and g["active"] and g["page_id"] and not g["form_id"]]
            if not chosen:
                flash("Spunta almeno una palestra senza ID modulo.", "warn")
            elif settings["mode"] == "reale" and request.form.get("confirm_create") != "1":
                abort(400, "Conferma di creazione mancante.")
            elif not forms.start_job(current_app._get_current_object(), [g["id"] for g in chosen], who):
                flash("C'è già una creazione di moduli in corso: attendi che finisca.", "warn")
        return redirect(url_for("views.forms_page"))
    spec = forms.get_spec(settings)
    ctx = _forms_context(db, spec)
    ctx["q_keys"] = [str(i) for i in range(1, len(spec["questions"]) + 1)]
    return render_template("forms.html", **ctx)


@bp.route("/moduli/stato.json")
@login_required
def forms_status():
    running = forms.is_running()
    rows = get_db().execute("SELECT j.*, g.slug FROM form_jobs j JOIN gyms g ON g.id=j.gym_id").fetchall()
    return jsonify(running=running, gyms=[{
        "slug": r["slug"], "status": r["status"], "label": forms.FORM_STATUS_LABEL.get(r["status"], r["status"]),
        "error": r["error"], "note": r["note"], "form_id": r["form_id"]} for r in rows])


# ----------------------------------------------------------------------------- campagne
@bp.route("/campagne")
@login_required
def campaigns():
    db = get_db()
    rows = db.execute(
        "SELECT c.*, (SELECT COUNT(*) FROM campaign_items WHERE campaign_id=c.id) AS n, "
        "(SELECT COUNT(*) FROM campaign_items WHERE campaign_id=c.id AND status='bozza') AS n_bozza, "
        "(SELECT COUNT(*) FROM campaign_items WHERE campaign_id=c.id AND status='attiva') AS n_attive, "
        "(SELECT COUNT(*) FROM campaign_items WHERE campaign_id=c.id AND status='errore') AS n_errori "
        "FROM campaigns c ORDER BY c.id DESC").fetchall()
    rows = [dict(r, n_ads=len(services.get_ads(json.loads(r["params_json"])))) for r in rows]
    return render_template("campaigns.html", campaigns=rows)


def _check_image(name: str, original: str, kind: str, prefix: str, errors: list, warnings: list):
    """Controlla il file `name` già nella cartella dei caricamenti; se non va bene lo cancella e spiega perché."""
    label = "Feed" if kind == "feed" else "Storie"
    path = current_app.config["UPLOADS"] / name

    def reject(message):
        storage.delete(get_db(), name)
        errors.append(message)
        return None

    if path.stat().st_size > 30 * 1024 * 1024:
        return reject("%sGrafica %s: supera i 30 MB." % (prefix, label))
    info = image_info(path)
    if not info:
        return reject("%sGrafica %s: il file non è un'immagine JPG/PNG valida." % (prefix, label))
    w, h = info
    if w <= 0 or h <= 0:
        return reject("%sGrafica %s: dimensioni dell'immagine non valide." % (prefix, label))
    ratio = w / h
    if kind == "feed" and ratio < 0.65:
        return reject("%sGrafica Feed: è molto stretta e alta (%d×%d), sembra quella per le Storie. Hai scambiato i due file?" % (prefix, w, h))
    if kind == "story" and ratio > 0.75:
        return reject("%sGrafica Storie: è quasi quadrata o orizzontale (%d×%d), sembra quella per il Feed. Hai scambiato i due file?" % (prefix, w, h))
    ok = (0.77 <= ratio <= 1.02) if kind == "feed" else (0.53 <= ratio <= 0.60)
    if not ok:
        warnings.append("%sGrafica %s: %d×%d px, proporzioni diverse da quelle attese (%s)." % (
            prefix, label, w, h, "4:5 o 1:1" if kind == "feed" else "9:16"))
    if min(w, h) < 600:
        warnings.append("%sGrafica %s: risoluzione bassa (%d×%d px)." % (prefix, label, w, h))
    return {"file": name, "original": original, "w": w, "h": h}


def _store_image(f, kind: str, prefix: str, errors: list, warnings: list):
    ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
    if ext not in ALLOWED_IMG:
        errors.append("%sGrafica %s: formato non valido (usa JPG o PNG)." % (prefix, "Feed" if kind == "feed" else "Storie"))
        return None
    name = "%s.%s" % (uuid.uuid4().hex, "jpg" if ext == "jpeg" else ext)
    f.save(current_app.config["UPLOADS"] / name)
    info = _check_image(name, f.filename, kind, prefix, errors, warnings)
    if info:
        storage.persist(get_db(), name)
    return info


def _save_image(kind: str, key: str, prefix: str, errors: list, warnings: list):
    """La grafica `kind` (feed/story) dell'inserzione `key`: inviata con il modulo, oppure già caricata dal browser
    con /carica (in quel caso arriva solo il nome). `prefix` (es. «Inserzione 2: ») è vuoto con una sola inserzione."""
    f = request.files.get("img_%s_%s" % (kind, key))
    if f and f.filename:
        return _store_image(f, kind, prefix, errors, warnings)
    ref = request.form.get("img_%s_%s_ref" % (kind, key), "")
    if UPLOAD_NAME_RE.match(ref):
        storage.ensure(get_db(), [ref])
        if (current_app.config["UPLOADS"] / ref).exists():
            original = request.form.get("img_%s_%s_name" % (kind, key), ref)[:200]
            return _check_image(ref, original, kind, prefix, errors, warnings)
    errors.append("%sCarica la grafica %s." % (prefix, "Feed" if kind == "feed" else "Storie"))
    return None


@bp.route("/carica", methods=["POST"])
@login_required
def upload_image():
    """Una grafica alla volta: online ogni richiesta può pesare al massimo pochi MB."""
    f = request.files.get("file")
    kind = request.form.get("kind")
    if kind not in ("feed", "story") or not f or not f.filename:
        return jsonify(ok=False, error="File mancante."), 400
    errors: list = []
    info = _store_image(f, kind, "", errors, [])
    if not info:
        return jsonify(ok=False, error=" ".join(errors)), 400
    return jsonify(ok=True, file=info["file"])


def _ad_keys(f) -> list:
    """Le inserzioni inviate dal modulo: i loro numeri arrivano nel campo nascosto ad_keys (es. «1,2,4»)."""
    keys = []
    for k in f.get("ad_keys", "").split(","):
        k = k.strip()
        if re.fullmatch(r"[0-9]{1,3}", k) and k not in keys:
            keys.append(k)
    return keys or ["1"]


def _read_ads(f, keys: list, errors: list, warnings: list, kind: str = "contatti") -> list:
    """Legge e controlla le inserzioni del modulo. Restituisce l'elenco di quelle valide; i file già salvati
    stanno in ogni elemento (images) e vanno cancellati dal chiamante se ci sono errori."""
    ads = []
    n = len(keys)
    names_seen = set()
    for pos, k in enumerate(keys, start=1):
        prefix = "" if n == 1 else "Inserzione %d: " % pos
        body = f.get("body_%s" % k, "").strip()
        if not body:
            errors.append("%sInserisci il testo principale." % prefix)
        cta = f.get("cta_%s" % k, "")
        link = ""
        if kind == "notorieta":
            if cta not in dict(services.AWARENESS_CTA_CHOICES):
                errors.append("%sScegli il pulsante (anche «Nessun pulsante»)." % prefix)
            elif cta:
                link = f.get("link_%s" % k, "").strip()
                if not re.match(r"^https?://\S+\.\S+$", link) or len(link) > 500:
                    errors.append("%sCon il pulsante serve un link che inizi con https://" % prefix)
        elif cta not in dict(services.CTA_CHOICES):
            errors.append("%sScegli il pulsante." % prefix)
        custom = f.get("ad_name_%s" % k, "").strip()
        if len(custom) > 200:
            errors.append("%sIl nome dell'inserzione è troppo lungo (massimo 200 caratteri)." % prefix)
        if custom:
            if custom.lower() in names_seen:
                errors.append("%sIl nome «%s» è già usato da un'altra inserzione: scegline uno diverso." % (prefix, custom))
            names_seen.add(custom.lower())
        images = {}
        for kind in ("feed", "story"):
            info = _save_image(kind, k, prefix, errors, warnings)
            if info:
                images[kind] = info
        ad = {"name": custom, "body": body, "title": f.get("title_%s" % k, "").strip(),
              "description": f.get("description_%s" % k, "").strip(), "cta": cta, "images": images}
        if kind == "notorieta" and not cta:
            ad["title"] = ad["description"] = ""        # senza pulsante non compaiono: non si inviano
        if link:
            ad["link"] = link
        ads.append(ad)
    return ads


def _read_awareness(f, errors: list) -> dict:
    """Le scelte proprie della notorietà: obiettivo, frequenza massima e raggio (vuoto = zona delle campagne contatti)."""
    goal = f.get("goal", "REACH")
    if goal not in services.AWARENESS_GOAL_LABEL:
        errors.append("Scegli l'obiettivo della notorietà.")
    out = {"goal": goal, "frequency": 0, "radius_km": 0}
    freq = f.get("frequency", "").strip()
    if goal == "REACH" and freq:
        if re.fullmatch(r"[0-9]{1,2}", freq) and 1 <= int(freq) <= 20:
            out["frequency"] = int(freq)
        else:
            errors.append("Frequenza massima: scrivi un numero da 1 a 20, oppure lascia vuoto per non mettere limiti.")
    radius = f.get("radius_km", "").strip()
    if radius:
        if re.fullmatch(r"[0-9]{1,2}", radius) and 1 <= int(radius) <= services.MAX_RADIUS_KM:
            out["radius_km"] = int(radius)
        else:
            errors.append("Raggio: scrivi i chilometri come numero intero da 1 a %d, oppure lascia vuoto." % services.MAX_RADIUS_KM)
    return out


def _new_campaign_page(kind: str, **ctx):
    ctas = services.AWARENESS_CTA_CHOICES if kind == "notorieta" else services.CTA_CHOICES
    return render_template("campaign_new.html", kind=kind, ctas=ctas, max_ads=services.MAX_ADS,
                           goals=services.AWARENESS_GOALS, max_radius=services.MAX_RADIUS_KM,
                           link_default=services.AWARENESS_LINK, **ctx)


def _delete_ad_images(ads: list) -> None:
    for name in storage.campaign_files(ads):
        storage.delete(get_db(), name)


@bp.route("/campagne/nuova", methods=["GET", "POST"])
@login_required
def campaign_new():
    db = get_db()
    settings = get_settings(db)
    gyms_ = _gyms(db)
    if request.method == "POST":
        f = request.form
        errors, warnings = [], []
        kind = f.get("kind", "contatti")
        if kind not in services.KINDS:
            abort(400)
        name = f.get("name", "").strip()
        if not name:
            errors.append("Inserisci il nome della campagna.")
        if len(name) > 200:
            errors.append("Il nome della campagna è troppo lungo (massimo 200 caratteri).")
        keys = _ad_keys(f)
        if len(keys) > services.MAX_ADS:
            errors.append("Puoi inserire al massimo %d inserzioni per campagna." % services.MAX_ADS)
            keys = keys[:services.MAX_ADS]
        selected = [g for g in gyms_ if f.get("gym_%s" % g["slug"]) and not g["standby"] and g["active"]]
        if not selected:
            errors.append("Seleziona almeno una palestra.")
        budget = f.get("budget_eur", "").strip()
        try:
            services.eur_to_cents(budget, settings["max_budget_eur"])
        except ValueError as exc:
            errors.append("Budget giornaliero: %s." % exc)
        start, end = f.get("start", ""), f.get("end", "")
        try:
            s_dt, e_dt = services.local_to_dt(start, settings["timezone"]), services.local_to_dt(end, settings["timezone"])
            if e_dt <= s_dt:
                errors.append("La data di fine deve essere dopo quella di inizio.")
        except ValueError:
            errors.append("Controlla data e ora di inizio e di fine.")
        extra = _read_awareness(f, errors) if kind == "notorieta" else {}
        ads = _read_ads(f, keys, errors, warnings, kind)
        if errors:
            _delete_ad_images(ads)
            for e in errors:
                flash(e, "error")
            return _new_campaign_page(kind, gyms=gyms_, form=f, selected_slugs={g["slug"] for g in selected},
                                      settings=settings, ad_keys=keys), 400
        params = {"kind": kind, "name": name, "budget_eur": budget, "start": start, "end": end,
                  "append_gym": bool(f.get("append_gym")), "ads": ads, **extra}
        who = current_user()["email"]
        cur = db.execute("INSERT INTO campaigns(name, params_json, created_by, created_at) VALUES (?,?,?,?)",
                         (name, json.dumps(params, ensure_ascii=False), who, now_iso()))
        cid = cur.lastrowid
        for g in selected:
            db.execute("INSERT INTO campaign_items(campaign_id, gym_id, created_at, updated_at) VALUES (?,?,?,?)",
                       (cid, g["id"], now_iso(), now_iso()))
        db.commit()
        log_event(db, who, "campagna #%d «%s» (%s) preparata per %d palestre con %d %s ciascuna" % (
            cid, name, services.KINDS[kind].lower(), len(selected), len(ads), "inserzione" if len(ads) == 1 else "inserzioni"))
        for w in warnings:
            flash(w, "warn")
        flash("Campagna preparata. Ora crea le bozze su Meta: resteranno in pausa finché non premi Pubblica.", "ok")
        return redirect(url_for("views.campaign_detail", cid=cid))
    kind = request.args.get("tipo", "")
    if kind not in services.KINDS:          # primo passo: si sceglie il tipo di campagna
        return render_template("campaign_type.html")
    form = {"budget_eur": settings["default_budget_eur"],
            "append_gym": "1" if settings["append_gym_to_name"] == "1" else ""}
    if kind == "contatti":
        form["cta_1"] = settings["default_cta"]
    else:
        form.update({"cta_1": "", "goal": "REACH", "frequency": str(services.AWARENESS_FREQUENCY)})
    return _new_campaign_page(kind, gyms=gyms_, form=form, selected_slugs=set(), settings=settings, ad_keys=["1"])


@bp.route("/campagne/<int:cid>")
@login_required
def campaign_detail(cid):
    db = get_db()
    c = db.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
    if not c:
        abort(404)
    params = json.loads(c["params_json"])
    ads = services.get_ads(params)
    settings = get_settings(db)
    running = services.is_running(cid)          # prima di leggere gli elementi: può annullare un lavoro abbandonato
    items = _items(db, cid)
    present = storage.available(db, storage.campaign_files(ads))
    gyms_by_id = {g["id"]: g for g in _gyms(db)}
    for it in items:
        g = gyms_by_id[it["gym_id"]]
        it["final_name"] = services.final_name(params, g, settings)
        it["ad_names"] = [services.ad_name(params, g, settings, i) for i in range(len(ads))]
        it["summary"] = g["summary"]
        it["problems"] = services.preflight(g, params, settings["mode"] != "reale", current_app.config["UPLOADS"], present) \
            if it["status"] in ("da_creare", "errore") else []
        it["preview"] = services.preview_payloads(g, params, settings, settings["mode"] != "reale") \
            if g["targeting"] and not it["payload"] else {}
    totals = {"budget": float(params["budget_eur"].replace(",", ".")) * len(items)}
    can_delete = not any(it["created"] and not it["simulated"] for it in items)
    only_sim = any(it["created"] for it in items) and all(it["simulated"] for it in items if it["created"])
    return render_template("campaign_detail.html", c=c, params=params, ads=ads, items=items, totals=totals,
                           kind=services.kind_of(params), goal_label=services.AWARENESS_GOAL_LABEL,
                           running=running, settings=settings, can_delete=can_delete,
                           sim_banner=only_sim)


@bp.route("/campagne/<int:cid>/stato.json")
@login_required
def campaign_status(cid):
    running = services.is_running(cid)
    items = _items(get_db(), cid)
    return jsonify(running=running, items=[{
        "id": i["id"], "status": i["status"], "label": services.STATUS_LABEL.get(i["status"], i["status"]),
        "error": i["error"], "note": i["note"], "simulated": bool(i["simulated"]),
    } for i in items])


@bp.route("/campagne/<int:cid>/azione", methods=["POST"])
@login_required
def campaign_action(cid):
    db = get_db()
    c = db.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
    if not c:
        abort(404)
    action = request.form.get("action", "")
    who = current_user()["email"]
    if action == "delete":
        if services.is_running(cid):
            flash("C'è un'operazione in corso su questa campagna: attendi che finisca.", "warn")
            return redirect(url_for("views.campaign_detail", cid=cid))
        used = db.execute("SELECT COUNT(*) FROM campaign_items WHERE campaign_id=? AND meta_json!='{}' AND simulated=0", (cid,)).fetchone()[0]
        if used:
            flash("Questa campagna ha già elementi creati davvero su Meta: non si può eliminare da qui (usa Ads Manager).", "error")
            return redirect(url_for("views.campaign_detail", cid=cid))
        db.execute("DELETE FROM campaign_items WHERE campaign_id=?", (cid,))
        db.execute("DELETE FROM campaigns WHERE id=?", (cid,))
        db.commit()
        _delete_ad_images(services.get_ads(json.loads(c["params_json"])))
        log_event(db, who, "campagna #%d «%s» eliminata (nulla creato davvero su Meta)" % (cid, c["name"]))
        flash("Campagna eliminata.", "ok")
        return redirect(url_for("views.campaigns"))
    if action not in ("create", "publish", "pause", "sync"):
        abort(400)
    wanted = {int(x) for x in request.form.getlist("item") if re.fullmatch(r"[0-9]{1,9}", x)}
    settings = get_settings(db)
    sim_now = settings["mode"] != "reale"
    items = _items(db, cid)
    n_ads = len(services.get_ads(json.loads(c["params_json"])))
    allowed = {"create": ("da_creare", "errore"), "publish": ("bozza", "in_pausa", "errore"),
               "pause": ("attiva", "errore"), "sync": ("bozza", "attiva", "in_pausa", "errore")}[action]
    chosen, skipped = [], []
    for it in items:
        if it["id"] not in wanted or it["status"] not in allowed:
            continue
        created = it["created"]
        if action in ("publish", "pause") and not services.is_complete(it["ids"], n_ads):
            continue
        if action == "sync" and not created:
            continue
        if created and bool(it["simulated"]) != sim_now:
            skipped.append(it["gym_name"])
            continue
        chosen.append(it["id"])
    if skipped:
        flash("Saltate perché create in modalità %s mentre ora sei in modalità %s: %s." % (
            "simulazione" if sim_now is False else "reale", "simulazione" if sim_now else "reale", ", ".join(skipped)), "warn")
    if not chosen:
        if not wanted:
            flash("Prima spunta la casella delle palestre su cui vuoi agire.", "warn")
        elif not skipped:
            why = {"create": "non c'è nulla da creare", "publish": "prima va creata la bozza su Meta",
                   "pause": "non è attiva, quindi non c'è nulla da fermare", "sync": "non è stato ancora creato su Meta"}[action]
            parts = ["%s è «%s»: %s" % (it["gym_name"], services.STATUS_LABEL.get(it["status"], it["status"]), why)
                     for it in items if it["id"] in wanted]
            flash("Nessuna azione possibile. " + "; ".join(parts) + ".", "warn")
        return redirect(url_for("views.campaign_detail", cid=cid))
    if action == "publish" and settings["mode"] == "reale" and request.form.get("confirm_publish") != "1":
        abort(400, "Conferma di pubblicazione mancante.")
    if not services.start_job(current_app._get_current_object(), cid, chosen, action, who):
        flash("C'è già un'operazione in corso su questa campagna: attendi che finisca.", "warn")
    return redirect(url_for("views.campaign_detail", cid=cid))


def _advance(kind: str, ref_id: int):
    """Online: lavora un elemento della coda. In locale ci pensa il thread: qui si risponde solo se è in corso."""
    db = get_db()
    if not current_app.config["HOSTED"]:
        return jsonify(running=jobs.running(db, kind, ref_id), busy=True)
    result = jobs.step(current_app._get_current_object(), db, kind, ref_id)
    return jsonify(running=result != "done", busy=result == "busy")


@bp.route("/campagne/<int:cid>/avanza", methods=["POST"])
@login_required
def campaign_advance(cid):
    return _advance(services.JOB, cid)


@bp.route("/moduli/avanza", methods=["POST"])
@login_required
def forms_advance():
    return _advance(forms.JOB, 0)


@bp.route("/media/<path:name>")
@login_required
def media(name):
    storage.ensure(get_db(), [name])
    return send_from_directory(current_app.config["UPLOADS"], name)


# ----------------------------------------------------------------------------- impostazioni
@bp.route("/impostazioni", methods=["GET", "POST"])
@login_required
def settings_page():
    db = get_db()
    who = current_user()["email"]
    if request.method == "POST":
        action = request.form.get("action")
        if action == "save":
            f = request.form
            level = f.get("budget_level")
            cta = f.get("default_cta")
            budget = f.get("default_budget_eur", "").strip()
            max_budget = f.get("max_budget_eur", "").strip() or DEFAULT_SETTINGS["max_budget_eur"]
            if level not in ("campagna", "gruppo") or cta not in dict(services.CTA_CHOICES):
                abort(400)
            try:
                services.eur_to_cents(max_budget)
            except ValueError as exc:
                flash("Tetto massimo del budget non valido: %s." % exc, "error")
                return redirect(url_for("views.settings_page"))
            if budget:
                try:
                    services.eur_to_cents(budget, max_budget)
                except ValueError as exc:
                    flash("Budget predefinito non valido: %s." % exc, "error")
                    return redirect(url_for("views.settings_page"))
            link = f.get("link_url", "").strip() or "http://fb.me/"
            if not re.match(r"^https?://", link):
                flash("Il link deve iniziare con http:// o https://", "error")
                return redirect(url_for("views.settings_page"))
            for k, v in (("budget_level", level), ("default_budget_eur", budget), ("max_budget_eur", max_budget), ("default_cta", cta),
                         ("link_url", link), ("append_gym_to_name", "1" if f.get("append_gym_to_name") else "0")):
                set_setting(db, k, v)
            db.commit()
            log_event(db, who, "impostazioni salvate (budget a livello %s, pulsante %s)" % (level, cta))
            flash("Impostazioni salvate.", "ok")
        elif action == "mode":
            new = request.form.get("mode")
            if new == "reale":
                env = metamod.read_env(current_app.config["ROOT"])
                if request.form.get("confirm", "").strip().upper() != "REALE":
                    flash("Per passare alla modalità reale scrivi REALE nel campo di conferma.", "error")
                elif not env.get("META_ACCESS_TOKEN"):
                    flash("Token Meta mancante (META_ACCESS_TOKEN): impossibile passare alla modalità reale.", "error")
                else:
                    set_setting(db, "mode", "reale")
                    db.commit()
                    log_event(db, who, "MODALITÀ REALE attivata")
                    flash("Modalità reale attiva: le bozze verranno create davvero su Meta (sempre in pausa).", "warn")
            elif new == "simulazione":
                set_setting(db, "mode", "simulazione")
                db.commit()
                log_event(db, who, "modalità simulazione attivata")
                flash("Modalità simulazione attiva: non viene scritto nulla su Meta.", "ok")
        elif action == "check_token":
            env = metamod.read_env(current_app.config["ROOT"])
            try:
                info = metamod.MetaClient(env.get("META_ACCESS_TOKEN", "").strip(), env.get("META_API_VERSION") or metamod.DEFAULT_API_VERSION).debug_token()
                scopes = set(info.get("scopes", []))
                missing = [s for s in REQUIRED_SCOPES if s not in scopes]
                flash("Token %s · app «%s» · scadenza: %s." % (
                    "valido" if info.get("is_valid") else "NON valido", info.get("application", "?"),
                    "mai" if not info.get("expires_at") else datetime.fromtimestamp(info["expires_at"]).strftime("%d/%m/%Y")),
                    "ok" if info.get("is_valid") else "error")
                flash("Permessi per creare bozze: %s." % ("tutti presenti" if not missing else "mancano " + ", ".join(missing)),
                      "ok" if not missing else "error")
                flash("pages_manage_ads: %s." % (
                    "presente" if "pages_manage_ads" in scopes else
                    "non presente. Serve per creare i moduli (fase 2) e potrebbe servire anche per agganciare un modulo "
                    "esistente a un'inserzione: lo verifichiamo con la prova su una palestra pilota"), "warn")
            except metamod.MetaError as exc:
                flash("Verifica token fallita: %s" % exc, "error")
        elif action == "upload_seed":
            _import_gyms(db, who)
        elif action == "reload_seed":
            res = sync_gyms_from_seed(db, current_app.config["SEED_FILE"])
            if not res["file"]:
                flash("File dati palestre non trovato (data/seed_gyms.json).", "error")
            else:
                log_event(db, who, "dati palestre ricaricati dal file (%d nuove, %d aggiornate)" % (res["inserite"], res["aggiornate"]))
                flash("Dati palestre aggiornati: %d nuove, %d aggiornate. ID modulo e note non sono stati toccati." % (
                    res["inserite"], res["aggiornate"]), "ok")
        return redirect(url_for("views.settings_page"))
    env = metamod.read_env(current_app.config["ROOT"])
    return render_template("settings.html", ctas=services.CTA_CHOICES, token_present=bool(env.get("META_ACCESS_TOKEN")),
                           api_version=env.get("META_API_VERSION") or metamod.DEFAULT_API_VERSION,
                           n_gyms=db.execute("SELECT COUNT(*) FROM gyms").fetchone()[0], can_import=_can_import(db))


def _can_import(db) -> bool:
    """Online l'elenco palestre si carica una volta sola: chi ha il link non deve poter aggiungere account pubblicitari.
    Per aggiornarlo si mette ALLOW_GYM_IMPORT=1 nelle variabili di ambiente."""
    if not current_app.config["HOSTED"]:
        return False
    return current_app.config["ALLOW_GYM_IMPORT"] or db.execute("SELECT COUNT(*) FROM gyms").fetchone()[0] == 0


def _import_gyms(db, who: str) -> None:
    if not _can_import(db):
        abort(400, "Il caricamento dell'elenco palestre non è consentito.")
    f = request.files.get("seed")
    try:
        data = json.loads(f.read().decode("utf-8"))
        if not data["gyms"] or not all(g["slug"] and g["name"] and "standby" in g and g["account_mode"] for g in data["gyms"]):
            raise ValueError
        res = sync_gyms(db, data)
    except (AttributeError, KeyError, TypeError, ValueError):
        flash("File non valido: serve il file data/seed_gyms.json della piattaforma.", "error")
        return
    log_event(db, who, "elenco palestre caricato (%d nuove, %d aggiornate)" % (res["inserite"], res["aggiornate"]))
    flash("Elenco palestre caricato: %d nuove, %d aggiornate." % (res["inserite"], res["aggiornate"]), "ok")


# ----------------------------------------------------------------------------- attività
@bp.route("/attivita")
@login_required
def activity():
    rows = get_db().execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 300").fetchall()
    return render_template("activity.html", rows=rows)


# ----------------------------------------------------------------------------- errori
@bp.app_errorhandler(400)
@bp.app_errorhandler(404)
@bp.app_errorhandler(413)
def error_page(e):
    msg = {404: "Pagina non trovata.",
           413: "I file sono troppo grandi (massimo %d MB in totale)." % (current_app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024))}.get(
        e.code, getattr(e, "description", "Richiesta non valida."))
    return render_template("error.html", code=e.code, message=msg), e.code
