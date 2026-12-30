"""Lettore minimale di file .xlsx con la sola libreria standard (nessuna dipendenza)."""
from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET

_NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"


def _col(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def read_workbook(path: str) -> dict:
    """Restituisce {nome_foglio: [riga, ...]} dove ogni riga è una lista di stringhe."""
    z = zipfile.ZipFile(path)
    shared: list = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root.findall("m:si", _NS):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % _NS["m"])))

    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    targets = {r.get("Id"): r.get("Target") for r in rels.iter(_REL)}

    sheets: dict = {}
    for sheet in wb.find("m:sheets", _NS):
        target = targets[sheet.get("{%s}id" % _NS["r"])].lstrip("/")
        if not target.startswith("xl/"):
            target = "xl/" + target
        root = ET.fromstring(z.read(target))
        rows = []
        for row in root.find("m:sheetData", _NS).findall("m:row", _NS):
            cells: dict = {}
            for c in row.findall("m:c", _NS):
                t = c.get("t")
                v = c.find("m:v", _NS)
                if t == "s" and v is not None:
                    val = shared[int(v.text)]
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter("{%s}t" % _NS["m"]))
                elif v is not None:
                    val = v.text or ""
                else:
                    val = ""
                cells[_col(c.get("r"))] = val.strip()
            if cells and any(cells.values()):
                rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
        sheets[sheet.get("name")] = rows
    return sheets


def read_table(path: str, sheet: str) -> list:
    """Come read_workbook ma restituisce una lista di dict usando la prima riga come intestazione."""
    rows = read_workbook(path)[sheet]
    header = rows[0]
    out = []
    for r in rows[1:]:
        r = r + [""] * (len(header) - len(r))
        out.append({h: r[i] for i, h in enumerate(header) if h})
    return out
