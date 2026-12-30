"""Logica delle campagne: regole fisse, costruzione delle richieste a Meta, creazione in pausa, pubblicazione."""
from __future__ import annotations

import copy
import json
import re
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask

from . import jobs, storage
from . import meta as metamod
from .db import get_db, get_settings, gym_dict, log_event, now_iso

# ----------------------------------------------------------------------------- regole fisse
CTA_CHOICES = [
    ("SIGN_UP", "Iscriviti"), ("APPLY_NOW", "Candidati ora"), ("LEARN_MORE", "Scopri di più"),
    ("GET_OFFER", "Ottieni offerta"), ("CONTACT_US", "Contattaci"), ("GET_QUOTE", "Richiedi preventivo"),
    ("SUBSCRIBE", "Abbonati"),
]
CTA_LABEL = dict(CTA_CHOICES)

# Le stesse opzioni che compaiono sulle inserzioni attuali (lette da Meta): nessuna modifica automatica della
# grafica e del testo, commenti attivi. Dopo la creazione la piattaforma rilegge cosa ha salvato Meta e avvisa
# se qualche opzione automatica risulta comunque attiva.
CREATIVE_FEATURES = {"creative_features_spec": {
    "ads_with_benefits": {"enroll_status": "OPT_OUT"},
    "advantage_plus_creative": {"enroll_status": "OPT_OUT"},
    "cv_transformation": {"enroll_status": "OPT_OUT"},
    "enhance_cta": {"enroll_status": "OPT_OUT"},
    "image_animation": {"enroll_status": "OPT_OUT"},
    "image_templates": {"enroll_status": "OPT_OUT"},
    "image_touchups": {"enroll_status": "OPT_OUT"},
    "inline_comment": {"enroll_status": "OPT_IN"},
    "pac_relaxation": {"enroll_status": "OPT_OUT"},
    "show_destination_blurbs": {"enroll_status": "OPT_OUT"},
    # «standard_enhancements» NON va inviato: Meta lo rifiuta (errore 100/3858504, «non più supportato, imposta le singole funzioni»)
    "text_optimizations": {"enroll_status": "OPT_OUT"},
    "text_translation": {"enroll_status": "OPT_OUT"},
}}

# Come le campagne attuali: la grafica 9:16 va su Storie, Reel e simili; tutto il resto usa la grafica per il feed.
STORY_RULE_SPEC = {
    "age_max": 65, "age_min": 13,
    "publisher_platforms": ["facebook", "instagram", "audience_network"],
    "facebook_positions": ["story", "facebook_reels"],
    "instagram_positions": ["story", "reels", "ig_search"],
    "audience_network_positions": ["classic", "rewarded_video"],
}
DEFAULT_RULE_SPEC = {"age_max": 65, "age_min": 13}

# ----------------------------------------------------------------------------- tipi di campagna
# Il tipo sta nei parametri della campagna: quelle preparate prima della scelta del tipo sono a modulo contatti.
KINDS = {"contatti": "Modulo contatti", "notorieta": "Notorietà"}

# Notorietà: impostazioni riprese dalle campagne fatte a mano.
AWARENESS_GOALS = [("REACH", "Copertura (mostra a più persone possibile)"),
                   ("AD_RECALL_LIFT", "Ricordo dell'inserzione (chi è più probabile la ricordi)")]
AWARENESS_GOAL_LABEL = {"REACH": "Copertura", "AD_RECALL_LIFT": "Ricordo dell'inserzione"}
AWARENESS_CTA_CHOICES = [("", "Nessun pulsante"), ("SEE_DETAILS", "Vedi dettagli"), ("LEARN_MORE", "Scopri di più")]
CTA_LABEL.update({"": "Nessuno", "SEE_DETAILS": "Vedi dettagli"})
AWARENESS_LINK = "https://fitactive.it/landing/app"
AWARENESS_FREQUENCY = 2          # volte in 7 giorni per persona (solo con «Copertura»)
AWARENESS_STORY_RULE_SPEC = dict(STORY_RULE_SPEC, audience_network_positions=["classic"])
MAX_RADIUS_KM = 80


def kind_of(params: dict) -> str:
    return params.get("kind") or "contatti"


def with_radius(targeting: dict, radius_km) -> dict:
    """La stessa zona con un raggio diverso attorno a ogni punto (vuoto: resta quella delle campagne contatti)."""
    if not radius_km:
        return targeting
    t = copy.deepcopy(targeting)
    for point in (t.get("geo_locations") or {}).get("custom_locations", []):
        point["radius"] = int(radius_km)
        point["distance_unit"] = "kilometer"
    return t


# Posizionamenti che Meta ha tolto o che danno errore nelle versioni recenti dell'API.
DEPRECATED_POSITIONS = {
    "facebook_positions": {"video_feeds"},
    "messenger_positions": {"story"},
    "instagram_positions": {"explore_home"},
}

STATUS_LABEL = {
    "da_creare": "Da creare", "creazione": "Creazione in corso…", "bozza": "Bozza in pausa",
    "pubblicazione": "Pubblicazione in corso…", "attiva": "Attiva", "in_pausa": "In pausa", "errore": "Errore",
}
ACTION_LABEL = {"create": "creazione bozze", "publish": "PUBBLICAZIONE", "pause": "messa in pausa", "sync": "verifica stato"}

BUDGET_RE = re.compile(r"^\d{1,5}([.,]\d{1,2})?$")

# Quante inserzioni al massimo dentro lo stesso gruppo di inserzioni (Meta ne accetta fino a 50: qui un tetto prudente).
MAX_ADS = 10


# ----------------------------------------------------------------------------- utilità
def final_name(params: dict, gym: dict, settings: dict) -> str:
    base = params["name"].strip()
    if settings.get("append_gym_to_name") == "1" or params.get("append_gym"):
        return "%s - %s" % (base, gym["name"])
    return base


def get_ads(params: dict) -> list:
    """Le inserzioni della campagna. Le campagne preparate quando esisteva una sola inserzione hanno testo, pulsante
    e grafiche direttamente nei parametri: le trattiamo come un'unica inserzione."""
    if params.get("ads"):
        return params["ads"]
    return [{"name": "", "body": params.get("body", ""), "title": params.get("title", ""),
             "description": params.get("description", ""), "cta": params.get("cta", ""),
             "images": params.get("images") or {}}]


def ad_name(params: dict, gym: dict, settings: dict, index: int) -> str:
    """Nome dell'inserzione numero `index` (da 0). Con una sola inserzione e senza nome proprio è uguale a quello della
    campagna, come prima; con più inserzioni senza nome proprio diventa «<campagna> - Inserzione N»."""
    ads = get_ads(params)
    base = final_name(params, gym, settings)
    custom = (ads[index].get("name") or "").strip()
    if custom:
        return "%s - %s" % (custom, gym["name"]) if (settings.get("append_gym_to_name") == "1" or params.get("append_gym")) else custom
    return base if len(ads) == 1 else "%s - Inserzione %d" % (base, index + 1)


def _ad_label(index: int, total: int) -> str:
    return "inserzione" if total == 1 else "inserzione %d" % (index + 1)


def _pk(base: str, index: int, total: int) -> str:
    """Chiave con cui le richieste inviate a Meta vengono salvate: invariata con una sola inserzione."""
    return base if total == 1 else "%s_%d" % (base, index + 1)


# Come sono salvati su Meta gli elementi di ogni palestra (colonna meta_json di campaign_items):
#   {"campaign_id", "adset_id", "budget_level", "ads": [{"hash_feed", "hash_story", "creative_id", "creative_checked", "ad_id"}, ...]}
# Le bozze create quando esisteva una sola inserzione hanno creative_id/ad_id/hash_* al primo livello: le rileggiamo come prima inserzione.
AD_KEYS = ("hash_feed", "hash_story", "creative_id", "creative_checked", "ad_id")


def normalize_ids(ids: dict) -> dict:
    ids = dict(ids or {})
    if "ads" not in ids:
        legacy = {k: ids.pop(k) for k in AD_KEYS if k in ids}
        ids["ads"] = [legacy] if legacy else []
    return ids


def is_created(ids: dict) -> bool:
    """Qualcosa è già stato creato su Meta (le sole immagini caricate non contano)."""
    ids = normalize_ids(ids)
    return any(k in ids for k in ("campaign_id", "adset_id")) or any(
        "creative_id" in a or "ad_id" in a for a in ids["ads"])


def is_complete(ids: dict, n_ads: int) -> bool:
    ids = normalize_ids(ids)
    return ("campaign_id" in ids and "adset_id" in ids and len(ids["ads"]) >= n_ads
            and all("ad_id" in ids["ads"][i] for i in range(n_ads)))


def delivery_targets(ids: dict, n_ads: int, target: str) -> list:
    """(etichetta, ID Meta) degli elementi da attivare o mettere in pausa, nell'ordine giusto.
    Per ATTIVARE si parte dal basso (inserzioni, gruppo) e si accende la campagna per ultima: se qualcosa si interrompe
    a metà, la campagna resta in pausa e nulla spende. Per FERMARE si parte dall'alto (campagna), così la spesa si ferma subito."""
    ids = normalize_ids(ids)
    ads = [(_ad_label(i, n_ads), ids["ads"][i]["ad_id"]) for i in range(n_ads)
           if i < len(ids["ads"]) and "ad_id" in ids["ads"][i]]
    top = [("campagna", ids["campaign_id"])] if "campaign_id" in ids else []
    mid = [("gruppo", ids["adset_id"])] if "adset_id" in ids else []
    return ads + mid + top if target == "ACTIVE" else top + mid + ads


def local_to_dt(value: str, tz: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=ZoneInfo(tz))


def eur_to_cents(value, max_eur=None) -> int:
    """Formato rigido (100 oppure 100,50, senza separatore delle migliaia) e tetto massimo per palestra."""
    s = str(value).strip()
    if not BUDGET_RE.match(s):
        raise ValueError("scrivi un numero come 100 oppure 100,50 (senza separatore delle migliaia)")
    d = Decimal(s.replace(",", "."))
    if d <= 0:
        raise ValueError("il budget deve essere maggiore di zero")
    if max_eur not in (None, "") and d > Decimal(str(max_eur)):
        raise ValueError("supera il tetto di € %s al giorno per palestra (si cambia in Impostazioni)" % max_eur)
    return int((d * 100).to_integral_value())


def effective_form_id(gym: dict, simulated: bool):
    """In reale serve l'ID modulo confermato. In simulazione si può usare quello suggerito, solo per provare."""
    if gym["form_id"]:
        return gym["form_id"], False
    if simulated and gym["form_id_suggested"]:
        return gym["form_id_suggested"], True
    return "", False


def clean_targeting(t: dict):
    """Prepara il targeting copiato dalle campagne esistenti per la scrittura: toglie i posizionamenti non più
    supportati e dichiara sempre in modo esplicito l'Advantage+ audience. Restituisce (targeting, rimossi)."""
    t = copy.deepcopy(t)
    removed = []
    for key, bad in DEPRECATED_POSITIONS.items():
        if key in t:
            keep = [p for p in t[key] if p not in bad]
            removed += ["%s: %s" % (key.replace("_positions", ""), p) for p in t[key] if p in bad]
            if keep:
                t[key] = keep
            else:
                del t[key]
    ta = dict(t.get("targeting_automation") or {})
    ta["advantage_audience"] = 1 if ta.get("advantage_audience") else 0
    t["targeting_automation"] = ta
    if ta["advantage_audience"] == 1:
        t["age_max"] = 65          # con Advantage+ audience il massimo dell'età deve essere 65
    return t, removed


def preflight(gym: dict, params: dict, simulated: bool, uploads: Path, available=None) -> list:
    """available: nomi dei file presenti, se già noti (online si evita di scaricarli solo per controllare)."""
    problems = []
    if gym["standby"]:
        problems.append("Palestra in stand-by: %s" % (gym["standby_reason"] or "non disponibile"))
    if not gym["active"]:
        problems.append("Palestra disattivata nella piattaforma")
    if not gym["page_id"]:
        problems.append("Manca la Pagina Facebook")
    if not gym["ad_account_id"]:
        problems.append("Manca l'account pubblicitario")
    if not gym["targeting"] or not (gym["targeting"].get("geo_locations") or {}).get("custom_locations"):
        problems.append("Manca il targeting (zona e raggio)")
    if kind_of(params) == "contatti" and not effective_form_id(gym, simulated)[0]:
        problems.append("Manca l'ID del modulo")
    if not simulated and gym["account_status"] not in ("attivo", ""):
        problems.append("L'account pubblicitario risulta «%s»" % gym["account_status"])
    ads = get_ads(params)
    for i, ad in enumerate(ads):
        who = "" if len(ads) == 1 else "Inserzione %d: " % (i + 1)
        for kind in ("feed", "story"):
            f = (ad.get("images") or {}).get(kind)
            if not f or not (f["file"] in available if available is not None else (uploads / f["file"]).exists()):
                problems.append("%sManca la grafica %s" % (who, "Feed" if kind == "feed" else "Storie"))
    return problems


# ----------------------------------------------------------------------------- richieste a Meta
def payload_campaign(name: str, params: dict, settings: dict) -> dict:
    p = {
        "name": name, "objective": "OUTCOME_AWARENESS" if kind_of(params) == "notorieta" else "OUTCOME_LEADS",
        "status": "PAUSED",
        "buying_type": "AUCTION", "special_ad_categories": [],
    }
    if settings["budget_level"] == "campagna":
        p["daily_budget"] = eur_to_cents(params["budget_eur"], settings.get("max_budget_eur"))
        p["bid_strategy"] = "LOWEST_COST_WITHOUT_CAP"
    else:
        p["is_adset_budget_sharing_enabled"] = False
    return p


def schedule(params: dict, settings: dict, now: datetime | None = None):
    tz = settings["timezone"]
    now = now or datetime.now(ZoneInfo(tz))
    start = local_to_dt(params["start"], tz)
    note = ""
    if start < now + timedelta(minutes=2):
        start = now + timedelta(minutes=2)
        note = "La data di inizio era già passata: spostata a pochi minuti da ora."
    end = local_to_dt(params["end"], tz)
    return start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds"), note


def payload_adset(name: str, campaign_id: str, gym: dict, params: dict, settings: dict) -> dict:
    start, end, _ = schedule(params, settings)
    targeting, _removed = clean_targeting(gym["targeting"])
    p = {
        "name": name, "campaign_id": campaign_id, "status": "PAUSED",
        "billing_event": "IMPRESSIONS", "optimization_goal": "LEAD_GENERATION", "destination_type": "ON_AD",
        "promoted_object": {"page_id": gym["page_id"]},
        "targeting": targeting,
        "start_time": start, "end_time": end,
    }
    if kind_of(params) == "notorieta":
        del p["destination_type"]
        p["optimization_goal"] = params.get("goal") or "REACH"
        p["targeting"] = with_radius(targeting, params.get("radius_km"))
        if p["optimization_goal"] == "REACH" and params.get("frequency"):
            p["frequency_control_specs"] = [{"event": "IMPRESSIONS", "interval_days": 7,
                                             "max_frequency": int(params["frequency"])}]
    if settings["budget_level"] == "gruppo":
        p["daily_budget"] = eur_to_cents(params["budget_eur"], settings.get("max_budget_eur"))
        p["bid_strategy"] = "LOWEST_COST_WITHOUT_CAP"
    return p


def payload_creative(name: str, gym: dict, ad: dict, settings: dict, form_id: str,
                     hash_feed: str, hash_story: str, kind: str = "contatti") -> dict:
    """`name` è il nome dell'inserzione; `ad` ne contiene testo, titolo, descrizione, pulsante e (notorietà) link.
    Nelle campagne di notorietà pulsante e link sono facoltativi: senza pulsante non si invia nessuno dei due."""
    lead = kind != "notorieta"
    cta = ad["cta"]
    body = ad["body"].strip()
    title = (ad.get("title") or "").strip()
    desc = (ad.get("description") or "").strip()
    link = (settings["link_url"] or "http://fb.me/") if lead else (ad.get("link") or "")
    if not lead and not cta:
        title = desc = ""

    def labels(*names):
        return [{"name": n} for n in names]

    afs: dict = {
        "images": [
            {"hash": hash_story, "adlabels": labels("img_story")},
            {"hash": hash_feed, "adlabels": labels("img_feed")},
        ],
        "bodies": [{"text": body, "adlabels": labels("body_story", "body_feed")}],
    }
    rule_story = {"customization_spec": STORY_RULE_SPEC if lead else AWARENESS_STORY_RULE_SPEC,
                  "image_label": {"name": "img_story"}, "body_label": {"name": "body_story"}, "priority": 1}
    rule_feed = {"customization_spec": DEFAULT_RULE_SPEC, "image_label": {"name": "img_feed"},
                 "body_label": {"name": "body_feed"}, "priority": 2}
    if cta:
        afs["link_urls"] = [{"website_url": link, "display_url": "", "adlabels": labels("link_story", "link_feed")}]
        afs["call_to_action_types"] = [cta]
        rule_story["link_url_label"] = {"name": "link_story"}
        rule_feed["link_url_label"] = {"name": "link_feed"}
    if lead:
        afs["call_to_actions"] = [{"type": cta, "value": {"lead_gen_form_id": str(form_id)}}]
    afs["ad_formats"] = ["SINGLE_IMAGE" if lead else "AUTOMATIC_FORMAT"]
    afs["optimization_type"] = "PLACEMENT"
    if title:
        afs["titles"] = [{"text": title, "adlabels": labels("title_story", "title_feed")}]
        rule_story["title_label"] = {"name": "title_story"}
        rule_feed["title_label"] = {"name": "title_feed"}
    if desc or not lead:
        afs["descriptions"] = [{"text": desc}]
    afs["asset_customization_rules"] = [rule_story, rule_feed]

    spec = {"page_id": gym["page_id"]}
    if gym["ig_id"]:
        spec["instagram_user_id"] = gym["ig_id"]
    return {"name": "%s - creatività" % name, "object_story_spec": spec, "asset_feed_spec": afs,
            "degrees_of_freedom_spec": CREATIVE_FEATURES}


def payload_ad(name: str, adset_id: str, creative_id: str) -> dict:
    return {"name": name, "adset_id": adset_id, "creative": {"creative_id": creative_id}, "status": "PAUSED"}


def preview_payloads(gym: dict, params: dict, settings: dict, simulated: bool) -> dict:
    """Le richieste che verrebbero inviate, con segnaposto al posto degli ID che Meta assegna."""
    name = final_name(params, gym, settings)
    form_id, _ = effective_form_id(gym, simulated)
    ads = get_ads(params)
    out = {
        "campagna": payload_campaign(name, params, settings),
        "gruppo_inserzioni": payload_adset(name, "<ID campagna>", gym, params, settings),
    }
    for i, ad in enumerate(ads):
        aname = ad_name(params, gym, settings, i)
        out[_pk("creativita", i, len(ads))] = payload_creative(
            aname, gym, ad, settings, form_id or "<ID modulo>", "<hash feed>", "<hash storie>", kind_of(params))
        out[_pk("inserzione", i, len(ads))] = payload_ad(aname, "<ID gruppo>", "<ID creatività>")
    return out


# ----------------------------------------------------------------------------- esecuzione
def _save(conn, item_id: int, **cols) -> None:
    cols["updated_at"] = now_iso()
    sets = ", ".join("%s=?" % k for k in cols)
    conn.execute("UPDATE campaign_items SET %s WHERE id=?" % sets, (*cols.values(), item_id))
    conn.commit()


def _mode_word(simulated: bool) -> str:
    return "simulazione" if simulated else "reale"


def _mode_conflict(item, ids: dict, client) -> str:
    """Un elemento creato in una modalità non si tocca dall'altra: eviterebbe di dire «in pausa» senza fermare nulla."""
    created = is_created(ids)
    if created and bool(item["simulated"]) != bool(getattr(client, "simulated", False)):
        return ("Questo elemento è stato creato in modalità %s ma ora la piattaforma è in modalità %s: "
                "torna alla modalità %s per gestirlo." % (_mode_word(bool(item["simulated"])),
                                                           _mode_word(bool(getattr(client, "simulated", False))),
                                                           _mode_word(bool(item["simulated"]))))
    return ""


def _ambiguous(exc: Exception) -> bool:
    return bool(getattr(exc, "ambiguous", False))


def verify_creative(client, creative_id: str, form_id: str) -> list:
    """Rilegge la creatività salvata da Meta: nelle campagne a contatti l'ID modulo deve esserci davvero (form_id vuoto:
    notorietà, nessun modulo). Restituisce le opzioni automatiche attive."""
    # Meta rifiuta (errore 100) di leggere call_to_actions quando la creatività non ne ha: si chiede solo se serve
    fields = "degrees_of_freedom_spec"
    if form_id:
        fields = "asset_feed_spec{call_to_actions}," + fields
    info = client.get(creative_id, fields=fields)
    ctas = (info.get("asset_feed_spec") or {}).get("call_to_actions") or []
    saved = [str((c.get("value") or {}).get("lead_gen_form_id")) for c in ctas]
    if form_id and str(form_id) not in saved:
        raise metamod.MetaError("Meta non ha salvato l'ID del modulo nella creatività (letto: %s)." % (", ".join(saved) or "nessuno"))
    wanted = CREATIVE_FEATURES["creative_features_spec"]
    feats = (info.get("degrees_of_freedom_spec") or {}).get("creative_features_spec") or {}
    return sorted(k for k, v in feats.items()
                  if (v or {}).get("enroll_status") == "OPT_IN" and (wanted.get(k) or {}).get("enroll_status") != "OPT_IN")


def create_draft(conn, item_id: int, client, uploads: Path, deadline: float | None = None) -> None:
    """Crea (o completa) campagna, gruppo e, per ogni inserzione, creatività e inserzione, tutto in PAUSA.
    Tutte le inserzioni stanno nello stesso gruppo. Riprendibile dopo un errore: ricrea solo ciò che manca.
    deadline (orologio monotono): oltre quell'istante non inizia altre richieste e solleva jobs.Postpone."""
    def in_time():
        if deadline is not None and time.monotonic() > deadline:
            raise jobs.Postpone()

    item = conn.execute("SELECT * FROM campaign_items WHERE id=?", (item_id,)).fetchone()
    camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (item["campaign_id"],)).fetchone()
    gym = gym_dict(conn.execute("SELECT * FROM gyms WHERE id=?", (item["gym_id"],)).fetchone())
    params = json.loads(camp["params_json"])
    ads = get_ads(params)
    n = len(ads)
    kind = kind_of(params)
    settings = get_settings(conn)
    simulated = bool(getattr(client, "simulated", False))
    ids = normalize_ids(json.loads(item["meta_json"] or "{}"))
    ids["ads"] += [{} for _ in range(n - len(ids["ads"]))]
    sent = json.loads(item["payload_json"] or "{}")

    conflict = _mode_conflict(item, ids, client)
    if conflict:
        _save(conn, item_id, status="errore", error=conflict)
        return
    if ids.get("budget_level") and ids["budget_level"] != settings["budget_level"]:
        _save(conn, item_id, status="errore", error=(
            "Il livello del budget è cambiato dopo la creazione della campagna (era «%s»): rimetti quell'impostazione "
            "per completare questa bozza." % ids["budget_level"]))
        return
    problems = preflight(gym, params, simulated, uploads)
    if problems:
        _save(conn, item_id, status="errore", error="; ".join(problems))
        return

    acc = gym["ad_account_id"]
    name = final_name(params, gym, settings)
    form_id, form_suggested = effective_form_id(gym, simulated) if kind == "contatti" else ("", False)
    notes = []
    if form_suggested:
        notes.append("SIMULAZIONE: usato l'ID modulo suggerito (non ancora confermato).")
    removed = clean_targeting(gym["targeting"])[1]
    if removed:
        notes.append("Posizionamenti non più supportati da Meta, tolti: %s." % ", ".join(removed))
    _save(conn, item_id, status="creazione", error="", simulated=int(simulated))
    step = "controllo account"
    searched = name          # cosa cercare in Ads Manager se l'esito di una scrittura è incerto
    try:
        if not simulated:
            in_time()
            acct = client.get("act_%s" % acc, fields="currency,account_status")
            if acct.get("currency") != "EUR":
                raise ValueError("la valuta dell'account è %s: il budget è calcolato in euro" % acct.get("currency"))
            if acct.get("account_status") != 1:
                raise ValueError("l'account pubblicitario non è attivo su Meta (stato %s)" % acct.get("account_status"))

        def label(base, i):
            return base if n == 1 else "%s %d di %d" % (base, i + 1, n)

        # Prima tutte le immagini: se una è difettosa ci si ferma prima di creare qualsiasi cosa su Meta.
        for i, ad in enumerate(ads):
            slot = ids["ads"][i]
            for fmt in ("feed", "story"):
                if "hash_" + fmt not in slot:
                    step = label("immagini", i)
                    in_time()
                    slot["hash_" + fmt] = client.upload_image(acc, str(uploads / ad["images"][fmt]["file"]))
                    _save(conn, item_id, meta_json=json.dumps(ids))
        step = "campagna"
        if "campaign_id" not in ids:
            in_time()
            sent["campagna"] = payload_campaign(name, params, settings)
            ids["campaign_id"] = client.post("act_%s/campaigns" % acc, **sent["campagna"])["id"]
            ids["budget_level"] = settings["budget_level"]
            _save(conn, item_id, meta_json=json.dumps(ids), payload_json=json.dumps(sent, ensure_ascii=False))
        step = "gruppo di inserzioni"
        if "adset_id" not in ids:
            in_time()
            sent["gruppo_inserzioni"] = payload_adset(name, ids["campaign_id"], gym, params, settings)
            ids["adset_id"] = client.post("act_%s/adsets" % acc, **sent["gruppo_inserzioni"])["id"]
            _save(conn, item_id, meta_json=json.dumps(ids), payload_json=json.dumps(sent, ensure_ascii=False))

        for i, ad in enumerate(ads):
            slot = ids["ads"][i]
            aname = ad_name(params, gym, settings, i)
            searched = aname
            ckey, akey = _pk("creativita", i, n), _pk("inserzione", i, n)
            step = label("creatività", i)
            if "creative_id" not in slot:
                in_time()
                sent[ckey] = payload_creative(aname, gym, ad, settings, form_id, slot["hash_feed"], slot["hash_story"], kind)
                slot["creative_id"] = client.post("act_%s/adcreatives" % acc, **sent[ckey])["id"]
                _save(conn, item_id, meta_json=json.dumps(ids), payload_json=json.dumps(sent, ensure_ascii=False))
            step = label("verifica della creatività", i)
            if not simulated and "creative_checked" not in slot:
                in_time()
                extra = verify_creative(client, slot["creative_id"], form_id)
                slot["creative_checked"] = True
                if extra:          # salvato con l'inserzione: resta anche se la creazione continua in un'altra richiesta
                    slot["warning"] = "Attenzione%s: Meta ha lasciato attive queste opzioni automatiche: %s." % (
                        "" if n == 1 else " (inserzione %d)" % (i + 1), ", ".join(extra))
                _save(conn, item_id, meta_json=json.dumps(ids))
            step = label("inserzione", i)
            if "ad_id" not in slot:
                in_time()
                sent[akey] = payload_ad(aname, ids["adset_id"], slot["creative_id"])
                slot["ad_id"] = client.post("act_%s/ads" % acc, **sent[akey])["id"]
                _save(conn, item_id, meta_json=json.dumps(ids), payload_json=json.dumps(sent, ensure_ascii=False))
        notes += [a["warning"] for a in ids["ads"] if "warning" in a]
        _, _, shift_note = schedule(params, settings)
        if shift_note:
            notes.append(shift_note)
        _save(conn, item_id, status="bozza", error="", note=" ".join(notes),
              meta_json=json.dumps(ids), payload_json=json.dumps(sent, ensure_ascii=False))
    except (metamod.MetaError, ValueError, KeyError) as exc:
        msg = "Passaggio «%s»: %s" % (step, exc)
        if _ambiguous(exc):
            msg += (" — Esito incerto: Meta potrebbe aver creato l'elemento. Controlla in Ads Manager cercando «%s» "
                    "prima di riprovare, per non crearlo due volte." % searched)
        _save(conn, item_id, status="errore", error=msg, note=" ".join(notes),
              meta_json=json.dumps(ids), payload_json=json.dumps(sent, ensure_ascii=False))


def _ads_in_campaign(conn, campaign_id: int) -> int:
    row = conn.execute("SELECT params_json FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
    return len(get_ads(json.loads(row["params_json"]))) if row else 1


def set_delivery(conn, item_id: int, client, target: str) -> None:
    """target: ACTIVE (pubblica) oppure PAUSED (rimetti in pausa). Su campagna, gruppo e tutte le inserzioni."""
    item = conn.execute("SELECT * FROM campaign_items WHERE id=?", (item_id,)).fetchone()
    ids = normalize_ids(json.loads(item["meta_json"] or "{}"))
    n = _ads_in_campaign(conn, item["campaign_id"])
    if not is_complete(ids, n):
        _save(conn, item_id, status="errore", error="Bozza incompleta su Meta: crea prima la bozza.")
        return
    conflict = _mode_conflict(item, ids, client)
    if conflict:
        _save(conn, item_id, status="errore", error=conflict)
        return
    verb = "Pubblicazione" if target == "ACTIVE" else "Pausa"
    steps = delivery_targets(ids, n, target)
    _save(conn, item_id, status="pubblicazione" if target == "ACTIVE" else item["status"], error="")
    done = 0
    try:
        for _label, meta_id in steps:
            client.post(meta_id, status=target)
            done += 1
        _save(conn, item_id, status="attiva" if target == "ACTIVE" else "in_pausa", error="",
              note=item["note"] if target == "ACTIVE" else "")
    except (metamod.MetaError, ValueError) as exc:
        msg = "%s interrotta dopo %d di %d passaggi: %s" % (verb, done, len(steps), exc)
        if _ambiguous(exc) or done:
            msg += " — Usa «Verifica stato su Meta» per vedere cosa risulta davvero."
        _save(conn, item_id, status="errore", error=msg)


def sync_status(conn, item_id: int, client) -> None:
    """Rilegge da Meta lo stato reale di campagna, gruppo e inserzioni e allinea la piattaforma."""
    item = conn.execute("SELECT * FROM campaign_items WHERE id=?", (item_id,)).fetchone()
    ids = normalize_ids(json.loads(item["meta_json"] or "{}"))
    if getattr(client, "simulated", False):
        _save(conn, item_id, note="Verifica stato disponibile solo in modalità reale.")
        return
    conflict = _mode_conflict(item, ids, client)
    if conflict:
        _save(conn, item_id, status="errore", error=conflict)
        return
    n = _ads_in_campaign(conn, item["campaign_id"])
    states = {}
    try:
        for label, meta_id in delivery_targets(ids, n, "PAUSED"):
            states[label] = client.get(meta_id, fields="effective_status").get("effective_status", "?")
    except metamod.MetaError as exc:
        _save(conn, item_id, error="Verifica stato fallita: %s" % exc)
        return
    pausedlike = lambda s: s in ("PAUSED", "CAMPAIGN_PAUSED", "ADSET_PAUSED")
    summary = "Stato su Meta: " + " · ".join("%s %s" % (k, v) for k, v in states.items())
    if states and all(pausedlike(s) for s in states.values()):
        status = item["status"] if item["status"] in ("bozza", "in_pausa") else "in_pausa"
    elif states and all(not pausedlike(s) and s not in ("DELETED", "ARCHIVED") for s in states.values()):
        status = "attiva"
    else:
        status = item["status"]
        summary += " (stati misti: controlla in Ads Manager)"
    _save(conn, item_id, status=status, error="", note=summary)


# ----------------------------------------------------------------------------- coda dei lavori
JOB = "campagna"


def make_client(app: Flask, settings: dict):
    if settings["mode"] == "reale":
        env = metamod.read_env(app.config["ROOT"])
        limits = {"rate_waits": (30,), "timeout": 60} if app.config["HOSTED"] else {}
        return metamod.MetaClient(env.get("META_ACCESS_TOKEN", "").strip(),
                                  env.get("META_API_VERSION") or metamod.DEFAULT_API_VERSION, **limits)
    return metamod.SimClient()


def start_job(app: Flask, campaign_id: int, item_ids: list, action: str, user: str) -> bool:
    conn = get_db()
    settings = get_settings(conn)
    if not jobs.enqueue(conn, JOB, campaign_id, item_ids, action, settings["mode"], user):
        return False
    marks = ",".join("?" * len(item_ids))
    names = [r["name"] for r in conn.execute(
        "SELECT g.name FROM campaign_items i JOIN gyms g ON g.id=i.gym_id WHERE i.id IN (%s)" % marks, item_ids)]
    camp = conn.execute("SELECT params_json FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
    cparams = json.loads(camp["params_json"]) if camp else {}
    n_ads = len(get_ads(cparams)) if camp else 1
    # Il registro si scrive PRIMA di iniziare: se qualcosa si interrompe resta comunque traccia.
    log_event(conn, user, "campagna #%d: INIZIO %s (%s, %s, %d palestre, %d %s ciascuna, € %s al giorno per palestra)" % (
        campaign_id, ACTION_LABEL[action], "reale" if settings["mode"] == "reale" else "simulazione",
        KINDS[kind_of(cparams)].lower(), len(item_ids),
        n_ads, "inserzione" if n_ads == 1 else "inserzioni", cparams.get("budget_eur", "?")),
        "Palestre: " + ", ".join(names))
    if action == "create":
        conn.execute("UPDATE campaign_items SET status='creazione', updated_at=? WHERE id IN (%s)" % marks,
                     (now_iso(), *item_ids))
        conn.commit()
    jobs.launch(app, JOB, campaign_id)
    return True


def is_running(campaign_id: int) -> bool:
    return jobs.running(get_db(), JOB, campaign_id)


class _CampaignJob:
    def run(self, app, conn, row, settings, deadline):
        item_id, action = row["item_id"], row["action"]
        try:
            client = make_client(app, settings)
        except metamod.MetaError as exc:
            _save(conn, item_id, status="errore", error=str(exc))
            return
        if action == "create":
            camp = conn.execute("SELECT params_json FROM campaigns WHERE id=?", (row["ref_id"],)).fetchone()
            storage.ensure(conn, storage.campaign_files(get_ads(json.loads(camp["params_json"]))))
            create_draft(conn, item_id, client, app.config["UPLOADS"], deadline)
        elif action == "publish":
            set_delivery(conn, item_id, client, "ACTIVE")
        elif action == "pause":
            set_delivery(conn, item_id, client, "PAUSED")
        elif action == "sync":
            sync_status(conn, item_id, client)

    def failed(self, conn, row, exc):
        _save(conn, row["item_id"], status="errore", error="Errore imprevisto: %s: %s" % (type(exc).__name__, exc))

    def abandon(self, conn, row, reason):
        action = row["action"]
        if reason == "interrotta":
            _save(conn, row["item_id"], status="errore",
                  error="Interrotta dal server a metà: usa «Verifica stato su Meta» o controlla in Ads Manager, poi riprova.")
            return
        why = ("la modalità (simulazione/reale) è cambiata nel frattempo" if reason == "modo"
               else "la pagina è stata chiusa prima che toccasse a questa palestra")
        head = {"create": "Bozza non creata", "publish": "NON pubblicata", "pause": "PAUSA NON ESEGUITA",
                "sync": "Stato non verificato"}[action]
        extra = {"error": "%s: %s. Premi di nuovo il pulsante." % (head, why)}
        if action == "create":
            extra["status"] = "errore"
        _save(conn, row["item_id"], **extra)

    def finished(self, conn, row):
        log_event(conn, row["user"], "campagna #%d: FINE %s" % (row["ref_id"], ACTION_LABEL[row["action"]]))


jobs.register(JOB, _CampaignJob())


def recover_interrupted(conn) -> None:
    """Solo in locale: se il server si è riavviato a metà lavoro, segna gli elementi rimasti in corso come interrotti."""
    conn.execute("DELETE FROM queue")
    conn.execute("UPDATE campaign_items SET status='errore', "
                 "error='Interrotta da un riavvio: usa «Verifica stato su Meta» o riprova.' "
                 "WHERE status IN ('creazione','pubblicazione')")
    conn.commit()
