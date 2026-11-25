import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipelines" / "registry"))
from build_registry import NOT_A_COMPANY, local_only  # noqa: E402

from arsenale.registry import Registry


def test_local_government_buyers_are_not_defence_demand():
    assert local_only("COMUNE DI BERGAMO;PROVINCIA DI GROSSETO")
    assert local_only("CITTA' METROPOLITANA DI MILANO;UNIONE DEI COMUNI VALLI DEL RENO")
    assert not local_only("COMUNE DI COMO;COMANDO LOGISTICO DELL'ESERCITO")    # one national buyer is enough
    assert not local_only("COMANDO REGIONE CARABINIERI UMBRIA")                 # 'REGIONE' in a Carabinieri name
    assert not local_only("")


def test_public_bodies_and_clubs_are_not_companies():
    for name in ("9? REGGIMENTO D'ASSALTO PARACADUTISTI COL. MOSCHIN", "TIRO A SEGNO NAZIONALE SEZIONE DI BERGAMO ASD",
                 "COMANDO BRIGATA ALPINA TAURINENSE", "UNIVERSITA' DI PISA", "A.S.D. TIRO LUNGA DISTANZA"):
        assert NOT_A_COMPANY.search(name), name
    for name in ("FIOCCHI MUNIZIONI S.P.A.", "COMANDOS SRL", "FABBRICA D'ARMI PIETRO BERETTA S.P.A.",
                 "BRIGATTI MECCANICA S.R.L."):
        assert not NOT_A_COMPANY.search(name), name


def test_gun_shops_are_resellers():
    assert Registry.looks_like_distributor("ARMERIA RINALDI S.R.L.")
    assert not Registry.looks_like_distributor("FABBRICA D'ARMI PIETRO BERETTA S.P.A.")
