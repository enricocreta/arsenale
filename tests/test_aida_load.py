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
