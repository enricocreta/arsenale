import csv
import subprocess
import sys
from pathlib import Path

from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]


def test_aida_loader_reads_bvd_export(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "pipelines"))
    import terminal_load_aida as m
    monkeypatch.setattr(m, "OUT", tmp_path / "signals.csv")
    wb = Workbook()
    ws = wb.active
    ws.title = "Risultati"
    ws.append([None, "Ragione sociale", "Chiusura bilancio\nUltimo anno disp.",
               "Ricavi delle vendite\nmigl EUR\nUltimo anno disp.", "Dipendenti\nUltimo anno disp.",
               "Codice fiscale", "Partita IVA", "Immobilizzazioni materiali: (Investimenti)\nmigl EUR\nUltimo anno disp.",
               "ATECO 2007\ncodice", "GUO Nome", "GUO Codice ISO del Paese"])
    ws.append(["1.", "LEONARDO SPA", 46022, 11941591, 32776, "00401990585", "00881841001", -450000, "303009",
               "LEONARDO SPA", "IT"])
    ws.append(["2.", "PICCOLA SRL", 46022, "n.d.", "n.d.", "01234567890", "01234567890", "n.d.", "251100", "n.d.", "n.d."])
    wb.save(tmp_path / "x.xlsx")
    m.main(str(tmp_path / "x.xlsx"))
    rows = list(csv.DictReader(open(tmp_path / "signals.csv")))
    assert float(rows[0]["revenue_eur"]) == 11941591000 and rows[0]["revenue_year"] == "2025"
    assert float(rows[0]["capex_eur"]) == 450000000 and rows[0]["vat"] == "00881841001"
    assert rows[1]["revenue_eur"] == "" and rows[1]["guo_country"] == ""


def test_aida_loader_years_shareholders_merge(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "pipelines"))
    import terminal_load_aida as m
    monkeypatch.setattr(m, "OUT", tmp_path / "signals.csv")
    monkeypatch.setattr(m, "UNIVERSE", tmp_path / "universe.csv")
    with open(tmp_path / "signals.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["name", "codice_fiscale", "revenue_eur", "reported_backlog_eur"])
        w.writeheader()
        w.writerow({"name": "PICCOLA SRL", "codice_fiscale": "01234567890", "revenue_eur": "9", "reported_backlog_eur": "77"})
    wb = Workbook()
    ws = wb.active
    ws.title = "Risultati"
    ws.append([None, "Ragione sociale", "Codice fiscale", "Ricavi delle vendite\nmigl EUR\nUltimo anno disp.",
               "Ricavi delle vendite\nmigl EUR\nAnno - 1", "Ricavi delle vendite\nmigl EUR\nAnno - 2",
               "EBITDA\nmigl EUR\nUltimo anno disp.", "Posizione finanziaria netta\nmigl EUR\nUltimo anno disp.",
               "Dipendenti\nUltimo anno disp.", "Dipendenti\nAnno - 1", "Azionisti - Nome", "Azionisti - Tipo",
               "Azionisti - Codice ISO paese", "Azionisti - % diretta", "GUO - Tipo", "Descrizione attività"])
    ws.append(["1.", "PICCOLA SRL", "01234567890", 12000, 10000, 8000, 1500, 4500, 60, 50, "MR ROSSI", "Individuo o famiglia",
               "IT", "60,00", "Individuo o famiglia", "Lavorazioni meccaniche"])
    ws.append([None, None, None, None, None, None, None, None, None, None, "MRS BIANCHI", "Individuo o famiglia", "IT",
               "40,00", None, None])
    wb.save(tmp_path / "x.xlsx")
    m.main(str(tmp_path / "x.xlsx"), universe=True)
    r = list(csv.DictReader(open(tmp_path / "signals.csv")))
    assert len(r) == 1 and float(r[0]["revenue_eur"]) == 12e6 and float(r[0]["revenue_y2_eur"]) == 8e6
    assert float(r[0]["ebitda_eur"]) == 1.5e6 and float(r[0]["net_debt_eur"]) == 4.5e6
    assert r[0]["headcount_y1"] == "50.0" and r[0]["reported_backlog_eur"] == "77"     # merge keeps manual data
    assert r[0]["shareholders"] == "MR ROSSI|Individuo o famiglia|IT|60,00;MRS BIANCHI|Individuo o famiglia|IT|40,00"
    u = list(csv.DictReader(open(tmp_path / "universe.csv")))
    assert u[0]["description"] == "Lavorazioni meccaniche"
