#!/usr/bin/env python3
"""Costruisce data/seed_gyms.json a partire dai due file Excel e da Meta (SOLO LETTURA).

Cosa fa, per ogni palestra del file "suddivisione account":
  - abbina Pagina Facebook e account pubblicitario (ID reali, non quelli della colonna "ID" del foglio);
  - legge da Meta l'Instagram collegato alla Pagina;
  - legge dal gruppo di inserzioni di riferimento il targeting reale (con coordinate) e lo ripulisce;
  - confronta raggio ed età del file con quelli letti da Meta e segnala le differenze;
  - ricava come suggerimento l'ID del modulo usato nell'ultima campagna (NON viene usato in automatico).

Uso:  .venv/bin/python tools/build_seed.py
Il token si legge da .env (META_ACCESS_TOKEN) e non viene mai stampato.
"""
from __future__ import annotations

import copy
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tools"))

import check_meta_token as meta  # noqa: E402
from xlsx_reader import read_table  # noqa: E402

FILE_SUDDIVISIONE = ROOT / "FITACTIVE_suddivisione_account_ADS (1).xlsx"
FILE_ID = ROOT / "FitActive_ID_Pubblicazione_post.xlsx"
FILE_ID_REALI = ROOT / "verifica_ID_account_ads.csv"
OUT = ROOT / "data" / "seed_gyms.json"

PRINCIPALE_NAME = "PRINCIPALE - 1363357683776479"

# Palestra (nome nel file suddivisione) -> (nome Pagina nel file ID, account proprio nel file ID oppure None)
GYM_MAP = {
    "Arezzo": ("FitActive (Arezzo)", None),
    "Bovisio Masciago": ("FitActive (Bovisio Masciago)", None),
    "Brescia MDE": ("FitActive (Brescia Margherita D'Este)", None),
    "Cascina Pisa": ("FitActive Cascina", None),
    "Castelfranco Veneto": ("FitActive (Castelfranco Veneto)", "FitActive Castelfranco"),
    "Castellanza": ("FitActive (Castellanza)", "FitActive Castellanza"),
    "Cinisello Balsamo": ("FitActive (Cinisello Balsamo)", None),
    "Cislago": ("FitActive (Cislago)", "FitActive Cislago"),
    "Cormano": ("FitActive (Cormano)", None),
    "Firenze Via Mariti (Calenzano)": ("FitActive Firenze Via Mariti", None),
    "Flero": ("FitActive Flero", "FitActive Flero 2"),
    "Fogliano Redipuglia": ("FitActive Fogliano Redipuglia", None),
    "Gallarate": ("FitActive Gallarate", None),
    "Legnano": ("FitActive (Legnano)", None),
    "Livorno (Cimarosa)": ("FitActive (Livorno)", "FitActive Livorno"),
    "Livorno Piazza Grande": ("FitActive Livorno Piazza Grande", None),
    "Marcon": ("FitActive (Marcon)", None),
    "Mercogliano": ("FitActive Mercogliano", "FitActive Mercogliano"),
    "Milano Ripamonti (Attendolo)": ("FitActive Milano Ripamonti", None),
    "Napoli": ("FitActive (Napoli via Brin)", None),
    "Nerviano": ("FitActive (Nerviano)", None),
    "Novara Passalacqua": ("FitActive Novara Passalacqua", "FitActive Novara Passalacqua"),
    "Novara Camoletti": ("FitActive Novara Camoletti (Novara)", "FitActive Novara Passalacqua"),
    "Paderno Dugnano": ("FitActive (Paderno Dugnano)", None),
    "Pistoia (Cascina Pisa)": ("FitActive Pistoia", None),
    "Rho": ("FitActive Rho", None),
    "Salerno": ("FitActive (Salerno)", None),
    "San Vitaliano": ("FitActive San Vitaliano", None),
    "San Vittore Olona": ("FitActive San Vittore Olona", None),
    "Sant'Antimo": ("FitActive Sant'Antimo", None),
    "Saronno": ("FitActive (Saronno)", None),
    "Savona": ("FitActive (Savona)", None),
    "Torre Annunziata": ("FitActive (Torre Annunziata)", None),
    "Verdellino": ("FitActive (Verdellino)", None),
    "Villaricca": ("FitActive Villaricca", None),
}

# In stand-by su richiesta dell'utente: la Pagina non è ancora sotto il loro BM/token.
STANDBY = {
    "Rovigo est": "Pagina non ancora collegata al nostro Business Manager",
    "Venezia": "Pagina non ancora collegata al nostro Business Manager",
    "Verona Salisburgo": "Pagina non ancora collegata al nostro Business Manager",
    "San Donà di Piave": "Pagina non ancora collegata al nostro Business Manager",
    "Vicenza Palladio": "Pagina non ancora collegata al nostro Business Manager",
}

ADSET_FIELDS = (
    "id,name,status,effective_status,created_time,start_time,end_time,daily_budget,lifetime_budget,"
    "bid_strategy,optimization_goal,destination_type,promoted_object,targeting,"
    "campaign{id,name,objective,daily_budget,lifetime_budget,bid_strategy}"
)


CACHE_FILE = ROOT / "data" / "cache_meta_seed.json"
CACHE_TTL_HOURS = 12
RATE_LIMIT_CODES = ("(#17)", "(#4)", "(#32)", "(#613)", "(#80004)")
_cache: dict = {}


def _load_cache() -> None:
    global _cache
    if CACHE_FILE.exists() and "--refresh" not in sys.argv:
        try:
            _cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            _cache = {}


def _save_cache() -> None:
    CACHE_FILE.parent.mkdir(exist_ok=True)
    CACHE_FILE.write_text(json.dumps(_cache, ensure_ascii=False), encoding="utf-8")


def mcall(path: str, token: str, params: dict | None = None) -> dict:
    """meta.call con cache su disco e pausa/ripetizione quando Meta segnala il limite di richieste."""
    key = path + "?" + json.dumps(params or {}, sort_keys=True, ensure_ascii=False)
    hit = _cache.get(key)
    if hit and (datetime.now().timestamp() - hit["t"]) < CACHE_TTL_HOURS * 3600:
        return hit["v"]
    for attempt in range(8):
        try:
            value = meta.call(path, token, params)
            _cache[key] = {"t": datetime.now().timestamp(), "v": value}
            _save_cache()
            return value
        except meta.GraphError as exc:
            if any(code in str(exc) for code in RATE_LIMIT_CODES) and attempt < 7:
                wait = 120 * (attempt + 1)
                print("   … limite di richieste di Meta, pausa di %d s (tentativo %d)" % (wait, attempt + 1), flush=True)
                import time
                time.sleep(wait)
                continue
            raise
    raise meta.GraphError("troppi tentativi")


def slugify(s: str) -> str:
    s = s.lower()
    for a, b in (("à", "a"), ("è", "e"), ("é", "e"), ("ì", "i"), ("ò", "o"), ("ù", "u")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def load_real_accounts() -> dict:
    """nome account nel file -> {id reale, stato, bm}"""
    out = {}
    with open(FILE_ID_REALI, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f, delimiter=";"):
            out[row["Account (nome nel file)"].strip()] = {
                "id": row["ID account pubblicitario REALE (da Meta)"].strip(),
                "stato": row["Stato"].strip(),
                "bm": row["Business Manager"].strip(),
            }
    return out


def sanitize_geo(geo: dict) -> dict:
    """Tiene solo i campi accettati in creazione. Le 'places' diventano punti con raggio."""
    geo = copy.deepcopy(geo or {})
    out: dict = {}
    custom = []
    for loc in geo.get("custom_locations", []) + geo.get("places", []):
        if "latitude" in loc and "longitude" in loc:
            custom.append({
                "latitude": loc["latitude"], "longitude": loc["longitude"],
                "radius": loc.get("radius"), "distance_unit": loc.get("distance_unit", "kilometer"),
            })
    if custom:
        out["custom_locations"] = custom
    for k in ("cities", "regions", "zips", "countries", "geo_markets", "electoral_districts", "neighborhoods"):
        if geo.get(k):
            items = []
            for it in geo[k]:
                if isinstance(it, dict):
                    keep = {kk: it[kk] for kk in ("key", "radius", "distance_unit") if kk in it}
                    items.append(keep or it)
                else:
                    items.append(it)
            out[k] = items
    if geo.get("location_types"):
        out["location_types"] = geo["location_types"]
    return out


def sanitize_targeting(t: dict) -> dict:
    t = copy.deepcopy(t or {})
    out = {}
    for k in ("age_min", "age_max", "age_range", "genders", "flexible_spec", "exclusions",
              "custom_audiences", "excluded_custom_audiences", "locales",
              "brand_safety_content_filter_levels", "targeting_automation",
              "publisher_platforms", "facebook_positions", "instagram_positions",
              "audience_network_positions", "messenger_positions", "threads_positions",
              "device_platforms", "targeting_relaxation_types"):
        if k in t:
            out[k] = t[k]
    out["geo_locations"] = sanitize_geo(t.get("geo_locations"))
    if t.get("excluded_geo_locations"):
        out["excluded_geo_locations"] = sanitize_geo(t["excluded_geo_locations"])
    return out


def summarize_targeting(t: dict) -> dict:
    geo = t.get("geo_locations", {})
    radii = [loc.get("radius") for loc in geo.get("custom_locations", [])]
    exc = t.get("excluded_geo_locations", {})
    excluded = []
    for k, v in exc.items():
        if isinstance(v, list):
            excluded.append("%s: %d" % (k, len(v)))
    adv = (t.get("targeting_automation") or {}).get("advantage_audience")
    manual = [k for k in ("publisher_platforms",) if t.get(k)]
    return {
        "punti": len(geo.get("custom_locations", [])),
        "raggi_km": radii,
        "eta": [t.get("age_min"), t.get("age_max")],
        "generi": t.get("genders") or "tutti",
        "advantage_audience": bool(adv),
        "interessi": bool(t.get("flexible_spec")),
        "esclusioni_geo": excluded,
        "posizionamenti": ("manuali: " + ", ".join(t.get("publisher_platforms", []))) if manual else "automatici",
    }


def parse_age(s: str):
    m = re.match(r"\s*(\d+)\s*-\s*(\d+)", s or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def find_reference_adset(account_id: str, token: str, ref_name: str):
    flt = json.dumps([{"field": "name", "operator": "CONTAIN", "value": ref_name}])
    res = mcall("act_%s/adsets" % account_id, token,
                    {"fields": ADSET_FIELDS, "filtering": flt, "limit": 25}).get("data", [])
    exact = [a for a in res if a["name"].strip().casefold() == ref_name.strip().casefold()]
    pool = exact or res
    pool.sort(key=lambda a: a.get("created_time", ""), reverse=True)
    return (pool[0] if pool else None), len(exact) > 0


def read_form_hint(adset_id: str, token: str):
    ads = mcall("%s/ads" % adset_id, token, {
        "fields": "id,name,created_time,creative{asset_feed_spec{call_to_actions},"
                  "object_story_spec{link_data{call_to_action}},call_to_action_type}",
        "limit": 5,
    }).get("data", [])
    for ad in sorted(ads, key=lambda a: a.get("created_time", ""), reverse=True):
        cr = ad.get("creative") or {}
        for cta in (cr.get("asset_feed_spec") or {}).get("call_to_actions", []):
            fid = (cta.get("value") or {}).get("lead_gen_form_id")
            if fid:
                return str(fid), cta.get("type")
        cta = ((cr.get("object_story_spec") or {}).get("link_data") or {}).get("call_to_action") or {}
        fid = (cta.get("value") or {}).get("lead_gen_form_id")
        if fid:
            return str(fid), cta.get("type")
    return None, None


def main() -> int:
    meta.load_env()
    _load_cache()
    token = (meta.os.environ.get("META_ACCESS_TOKEN") or "").strip()
    if not token:
        print("META_ACCESS_TOKEN mancante in .env")
        return 1

    gyms_file = read_table(str(FILE_SUDDIVISIONE), "Elenco completo")
    pages = {r["Pagina"]: r["ID"] for r in read_table(str(FILE_ID), "Pagine Facebook") if r.get("Pagina")}
    real = load_real_accounts()
    principale = real[PRINCIPALE_NAME]
    page_cache: dict = {}

    out_gyms = []
    for row in gyms_file:
        name = row["Palestra"]
        usato = row["Account usato"].strip().lower()          # principale | suo
        gym = {
            "slug": slugify(name),
            "name": name,
            "standby": name in STANDBY,
            "standby_reason": STANDBY.get(name, ""),
            "account_mode": "principale" if usato == "principale" else "proprio",
            "file": {k: v for k, v in row.items()},
            "flags": [],
        }

        # --- Pagina e account ---------------------------------------------------------
        if gym["standby"]:
            gym.update(page_id="", page_name="", ig_id="", ig_username="")
        else:
            page_name, own_name = GYM_MAP[name]
            page_id = pages[page_name]
            gym["page_id"], gym["page_name"] = page_id, page_name
            try:
                # Il token di Pagina NON va mai nella cache su disco: si memorizza solo l'Instagram letto.
                hit = _cache.get("ig:" + page_id)
                if hit and (datetime.now().timestamp() - hit["t"]) < CACHE_TTL_HOURS * 3600:
                    ig = hit["v"]
                else:
                    ptoken = meta.call(page_id, token, {"fields": "access_token"}).get("access_token")
                    ig = meta.call(page_id, ptoken, {"fields": "instagram_business_account{id,username}"}).get(
                        "instagram_business_account") or {}
                    _cache["ig:" + page_id] = {"t": datetime.now().timestamp(), "v": ig}
                    _save_cache()
            except meta.GraphError as exc:
                ig = {}
                gym["flags"].append("Instagram non letto: %s" % str(exc)[:80])
            gym["ig_id"], gym["ig_username"] = ig.get("id", ""), ig.get("username", "")
            if not gym["ig_id"]:
                gym["flags"].append("Nessun account Instagram collegato alla Pagina")

        if gym["account_mode"] == "principale":
            acc, acc_name = principale, PRINCIPALE_NAME
        else:
            acc_name = GYM_MAP[name][1] if name in GYM_MAP else None
            acc = real.get(acc_name or "")
            if not acc:
                gym["flags"].append("Account proprio non trovato nel file")
                acc, acc_name = {"id": "", "stato": "?", "bm": ""}, acc_name or ""
        gym.update(ad_account_id=acc["id"], ad_account_name=acc_name, account_status=acc["stato"], bm_name=acc["bm"])
        if acc["stato"] != "attivo":
            gym["flags"].append("L'account pubblicitario risulta «%s»" % acc["stato"])

        # --- Targeting di riferimento da Meta ---------------------------------------------
        ref_name = row["Gruppo di inserzioni di riferimento"].strip()
        letto = row["Account Meta letto"].strip()
        if "PRINCIPALE" in letto.upper():
            read_acc = principale["id"]
        else:
            read_acc = (real.get(letto) or {}).get("id") or acc["id"]
        gym["reference"] = {"adset_name": ref_name, "account_letto": letto, "found": False}
        if not gym["standby"] and ref_name and read_acc:
            try:
                adset, exact = find_reference_adset(read_acc, token, ref_name)
                if not adset:
                    # il nome nel file può avere note tra parentesi che su Meta non ci sono
                    short = re.sub(r"\s*\(.*\)\s*$", "", ref_name).strip()
                    if short and short != ref_name:
                        adset, exact = find_reference_adset(read_acc, token, short)
            except meta.GraphError as exc:
                adset, exact = None, False
                gym["flags"].append("Lettura targeting fallita: %s" % str(exc)[:80])
            if adset:
                camp = adset.get("campaign") or {}
                gym["reference"].update(
                    found=True, exact_name=exact, adset_id=adset["id"], created_time=adset.get("created_time"),
                    status=adset.get("effective_status"), start_time=adset.get("start_time"),
                    end_time=adset.get("end_time"), campaign_id=camp.get("id"),
                    campaign_objective=camp.get("objective"),
                    budget_level="campagna" if camp.get("daily_budget") not in (None, "0") else "gruppo",
                    daily_budget=camp.get("daily_budget") if camp.get("daily_budget") not in (None, "0") else adset.get("daily_budget"),
                    bid_strategy=camp.get("bid_strategy") or adset.get("bid_strategy"),
                    optimization_goal=adset.get("optimization_goal"), destination_type=adset.get("destination_type"),
                )
                tg = sanitize_targeting(adset.get("targeting"))
                gym["targeting"] = tg
                gym["targeting_summary"] = summarize_targeting(tg)
                try:
                    fid, cta = read_form_hint(adset["id"], token)
                except meta.GraphError:
                    fid, cta = None, None
                gym["form_id_suggested"], gym["cta_suggested"] = fid or "", cta or ""
                if not exact:
                    gym["flags"].append("Gruppo di riferimento non trovato con il nome esatto: letto un gruppo simile")
            else:
                gym["flags"].append("Gruppo di inserzioni di riferimento non trovato su Meta")

        # --- Confronto file <-> Meta -----------------------------------------------------
        summ = gym.get("targeting_summary")
        if summ:
            age = parse_age(row["Età"].replace("65+", "65"))
            if age and tuple(age) != tuple(summ["eta"]):
                gym["flags"].append("Età nel file %s ≠ Meta %s-%s" % (row["Età"], *summ["eta"]))
            radii = {str(r) for r in summ["raggi_km"]}
            file_radii = set(re.findall(r"\d+", row["Raggio (km)"] or ""))
            if file_radii and radii and not (file_radii <= radii or radii <= file_radii):
                gym["flags"].append("Raggio nel file %s km ≠ Meta %s km" % (row["Raggio (km)"], ", ".join(sorted(radii))))
        note = row["Note targettizzazione"]
        if "Dal loro account non ho accesso" in note or "Ultima campagna trovata" in note or "Località corretta" in note:
            gym["flags"].append("Targeting da verificare (vedi nota nel file)")
        # Altre ragioni per cui il targeting va guardato prima di fidarsi
        ref = gym["reference"]
        if ref.get("found") and ref.get("campaign_objective") not in (None, "OUTCOME_LEADS"):
            gym["flags"].append("Il gruppo di riferimento viene da una campagna non Contatti (%s): controlla che zona ed età siano giuste"
                                % ref.get("campaign_objective"))
        if summ and str(summ["posizionamenti"]).startswith("manuali"):
            gym["flags"].append("Posizionamenti manuali nel riferimento: i valori non più supportati da Meta vengono tolti in automatico")
        if summ and (summ["punti"] > 1 or any((r or 0) >= 10 for r in summ["raggi_km"])):
            gym["flags"].append("Targeting complesso (più punti o raggio ampio): controlla la zona")
        gym["needs_review"] = any(k in f for f in gym["flags"] for k in
                                  ("verificare", "≠", "non Contatti", "Posizionamenti manuali", "complesso", "simile"))
        out_gyms.append(gym)
        print("%-32s %-10s %-10s %s" % (name, gym["account_mode"], "STAND-BY" if gym["standby"] else "ok",
                                          "; ".join(gym["flags"])[:90]))

    OUT.parent.mkdir(exist_ok=True)
    new_ok = sum("targeting" in g for g in out_gyms)
    if OUT.exists():
        try:
            old_ok = sum("targeting" in g for g in json.loads(OUT.read_text(encoding="utf-8"))["gyms"])
        except Exception:
            old_ok = -1
        if old_ok > new_ok:
            alt = OUT.with_name("seed_gyms.incompleto.json")
            alt.write_text(json.dumps({"gyms": out_gyms}, ensure_ascii=False, indent=1), encoding="utf-8")
            print("\nRisultato PEGGIORE di quello già salvato (%d contro %d palestre con targeting): salvato in %s" % (new_ok, old_ok, alt.name))
            return 1
    OUT.write_text(json.dumps({
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "principale": {"account_id": principale["id"], "name": PRINCIPALE_NAME, "bm": principale["bm"]},
        "gyms": out_gyms,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\nSalvato %s (%d palestre)" % (OUT.relative_to(ROOT), len(out_gyms)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
