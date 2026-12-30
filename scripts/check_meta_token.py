#!/usr/bin/env python3
"""Controlla il token Meta salvato in .env.

Verifica: validità e scadenza, permessi richiesti dal progetto, account
pubblicitari e Pagine raggiungibili (con ruoli, termini lead ads e Instagram).

Il token non viene mai stampato. Si parla solo con graph.facebook.com.
Solo libreria standard: nessuna dipendenza da installare.

Uso:  python3 scripts/check_meta_token.py              (veloce)
      python3 scripts/check_meta_token.py --dettagli   (per ogni Pagina controlla anche
                                                        termini lead ads e Instagram: lento
                                                        se le Pagine sono centinaia)
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GRAPH = "https://graph.facebook.com"
DETAILS = "--dettagli" in sys.argv[1:]

# Permessi indispensabili per il progetto
REQUIRED = {
    "ads_management": "creare e attivare campagne, gruppi e inserzioni",
    "ads_read": "leggere campagne, anteprime e risultati",
    "business_management": "vedere Business Manager e asset collegati",
    "pages_show_list": "elencare le Pagine",
    "pages_read_engagement": "leggere la Pagina (serve per le inserzioni da Pagina)",
    "pages_manage_ads": "creare i moduli contatti sulla Pagina",
    "leads_retrieval": "leggere i contatti raccolti dai moduli",
}

# Utili ma non bloccanti
OPTIONAL = {
    "instagram_basic": "usare il profilo Instagram nelle inserzioni",
    "pages_manage_metadata": "ricevere i contatti in tempo reale (webhook)",
}

ACCOUNT_STATUS = {
    1: "attivo",
    2: "disabilitato",
    3: "da saldare",
    7: "in revisione rischio",
    8: "in liquidazione",
    9: "periodo di tolleranza",
    100: "chiusura in sospeso",
    101: "chiuso",
    201: "attivo (qualsiasi)",
    202: "chiuso (qualsiasi)",
}


class GraphError(Exception):
    pass


def load_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not os.environ.get(key):
            os.environ[key] = value


def call(path: str, token: str, params: dict | None = None) -> dict:
    version = os.environ.get("META_API_VERSION") or "v26.0"
    url = "%s/%s/%s" % (GRAPH, version, path.lstrip("/"))
    if params:
        url += "?" + urllib.parse.urlencode(params)
    # Il token viaggia nell'header, mai nell'URL
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            err = json.load(exc).get("error", {})
        except Exception:
            err = {}
        code = err.get("code", exc.code)
        raise GraphError("(#%s) %s" % (code, err.get("message", exc.reason))) from None
    except urllib.error.URLError as exc:
        raise GraphError("rete non raggiungibile: %s" % exc.reason) from None


def fetch_all(path: str, token: str, params: dict) -> list:
    items: list = []
    after = None
    while True:
        page_params = dict(params)
        page_params["limit"] = 100
        if after:
            page_params["after"] = after
        data = call(path, token, page_params)
        items.extend(data.get("data", []))
        paging = data.get("paging", {})
        after = paging.get("cursors", {}).get("after")
        if not paging.get("next") or not after:
            return items


def fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M")


def main() -> int:
    load_env()
    token = (os.environ.get("META_ACCESS_TOKEN") or "").strip()
    if not token:
        print("❌ META_ACCESS_TOKEN è vuoto: apri il file .env e incolla il token dopo il segno =.")
        return 1

    problems: list = []

    # 1) Token: validità, scadenza, permessi
    print("=== TOKEN ===")
    try:
        dbg = call("debug_token", token, {"input_token": token}).get("data", {})
    except GraphError as exc:
        print("❌ Token non valido o non verificabile: %s" % exc)
        return 1

    if not dbg.get("is_valid"):
        print("❌ Il token risulta NON valido: %s" % dbg.get("error", {}).get("message", "motivo sconosciuto"))
        return 1

    print("✅ Valido")
    print("   App:       %s (id %s)" % (dbg.get("application", "?"), dbg.get("app_id", "?")))
    print("   Tipo:      %s" % dbg.get("type", "?"))
    expires = dbg.get("expires_at", 0)
    if expires:
        print("⚠️  Scade il: %s" % fmt_ts(expires))
        problems.append("il token scade (meglio un token di Utente di Sistema senza scadenza)")
    else:
        print("   Scadenza:  mai")
    if dbg.get("data_access_expires_at"):
        print("   Accesso ai dati fino al: %s" % fmt_ts(dbg["data_access_expires_at"]))

    scopes = set(dbg.get("scopes", []))
    if not scopes:
        try:
            perms = call("me/permissions", token).get("data", [])
            scopes = {p["permission"] for p in perms if p.get("status") == "granted"}
        except GraphError:
            pass

    print("\n=== PERMESSI ===")
    for name, why in REQUIRED.items():
        ok = name in scopes
        print("%s %-24s %s" % ("✅" if ok else "❌", name, why))
        if not ok:
            problems.append("manca il permesso %s" % name)
    for name, why in OPTIONAL.items():
        print("%s %-24s %s (facoltativo)" % ("✅" if name in scopes else "➖", name, why))

    # 2) Account pubblicitari
    print("\n=== ACCOUNT PUBBLICITARI ===")
    try:
        accounts = fetch_all(
            "me/adaccounts", token,
            {"fields": "id,name,account_status,currency,business{id,name}"},
        )
        print("Trovati: %d" % len(accounts))
        for acc in sorted(accounts, key=lambda a: (a.get("name") or "").lower()):
            biz = acc.get("business") or {}
            status = ACCOUNT_STATUS.get(acc.get("account_status"), str(acc.get("account_status")))
            print("  %-18s %-40s %-14s BM: %s" % (
                acc.get("id"), (acc.get("name") or "")[:40], status,
                "%s (%s)" % (biz.get("name"), biz.get("id")) if biz else "-",
            ))
            if acc.get("account_status") != 1:
                problems.append("account %s (%s) non attivo: %s" % (acc.get("id"), acc.get("name"), status))
        if not accounts:
            problems.append("il token non vede nessun account pubblicitario")
    except GraphError as exc:
        print("❌ Impossibile leggere gli account: %s" % exc)
        problems.append("lettura account pubblicitari fallita")

    # 3) Pagine: ruoli, termini lead ads, Instagram collegato
    print("\n=== PAGINE ===")
    try:
        pages = fetch_all("me/accounts", token, {"fields": "id,name,tasks,access_token"})
        print("Trovate: %d" % len(pages))
        for page in sorted(pages, key=lambda p: (p.get("name") or "").lower()):
            tasks = page.get("tasks") or []
            page_token = page.get("access_token")

            tos = "?"
            ig = "-"
            if page_token and DETAILS:
                try:
                    flag = call(page["id"], page_token, {"fields": "leadgen_tos_accepted"})
                    if "leadgen_tos_accepted" in flag:
                        tos = "sì" if flag["leadgen_tos_accepted"] else "NO"
                    else:
                        tos = "non verificabile"
                except GraphError:
                    tos = "non verificabile"
                try:
                    data = call(page["id"], page_token,
                                {"fields": "instagram_business_account{id,username}"})
                    iga = data.get("instagram_business_account")
                    ig = "@%s" % iga.get("username") if iga else "nessuno"
                except GraphError:
                    ig = "non verificabile"

            print("  %-18s %s" % (page.get("id"), page.get("name")))
            print("      ruoli: %s" % (", ".join(tasks) or "-"))
            if DETAILS:
                print("      termini lead ads accettati: %s | Instagram: %s" % (tos, ig))

            if "ADVERTISE" not in tasks:
                problems.append("Pagina %s: manca il ruolo ADVERTISE" % page.get("name"))
            if tos == "NO":
                problems.append("Pagina %s: termini lead ads non accettati" % page.get("name"))
        if not pages:
            problems.append("il token non vede nessuna Pagina")
    except GraphError as exc:
        print("❌ Impossibile leggere le Pagine: %s" % exc)
        problems.append("lettura Pagine fallita")

    # 4) Riepilogo
    print("\n=== RIEPILOGO ===")
    if problems:
        for p in problems:
            print("❌ %s" % p)
        return 1
    print("✅ Tutto a posto")
    return 0


if __name__ == "__main__":
    sys.exit(main())
