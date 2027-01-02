import pytest

from grundstuecke_app import bewertung as b


def test_ungeprueft_ist_nie_gut():
    k = b.mit_angaben({}, {})
    assert all(v["note"] is None for v in k.values())
    assert b.gesamt(k)["note"] is None
    assert b.starkregen(None)["note"] is None
    assert b.bebaubarkeit(None, None, False, None)["note"] is None


def test_hochwasser_deckelt_gesamtnote():
    gut = {k: b.note(10, "") for k in b.KRITERIEN}
    assert b.gesamt(gut) == {"note": 10, "stufe": "gut", "geprueft": 12, "von": 12, "vorlaeufig": False, "grund": ""}
    g = b.gesamt(gut | {"hochwasser": b.hochwasser(False, True, True)})
    assert g["note"] == 3 and g["stufe"] == "kritisch" and g["grund"] == "Überschwemmungskarte"
    assert b.hochwasser(False, True, True, nur_rand=True)["grenze"] == 6
    assert b.hochwasser(False, False, True)["grenze"] is None


def test_gewichte_ergeben_mittelwert():
    g = b.gesamt({"hochwasser": b.note(10, ""), "laerm": b.note(2, "")})
    assert g["note"] == pytest.approx((10 * 18 + 2 * 14) / 32, abs=0.05) and g["geprueft"] == 2 and g["vorlaeufig"]


def test_auskunft_ueberschreibt_nur_erfragbare_punkte():
    k = b.mit_angaben({"hochwasser": b.hochwasser(False, True, True)},
                      {"auskunft": {"hochwasser": "gut", "altlasten": "kritisch"}})
    assert k["hochwasser"]["note"] == 1
    assert k["altlasten"]["note"] == 0 and b.gesamt(k)["note"] <= 3


@pytest.mark.parametrize("fnp,plan,erwartet", [
    ("Wohnbaufläche (W) Bestand", None, 8), ("Wohnbaufläche (W) Planung", None, 5),
    ("Fläche für die Landwirtschaft Bestand", None, 1), ("Wohnbaufläche (W) Bestand", {"bezeich": "X", "nutzung": "WA"}, 10),
    (None, {"bezeich": "X", "nutzung": "GE"}, 2)])
def test_bebaubarkeit(fnp, plan, erwartet):
    assert b.bebaubarkeit(fnp, plan, False, None)["note"] == erwartet


def test_laerm():
    assert b.laerm(None, None, None, None, None)["note"] == 10
    assert b.laerm(70, None, None, None, None)["note"] == 1
    k = b.laerm(None, None, None, None, None, "", 75)
    assert k["note"] == 7 and "Am Rand" in k["text"]
    assert b.laerm(None, None, None, 60, 100, "Autobahn")["note"] == 2


def test_wind_strom_radon():
    assert b.wind(None, None)["note"] == 10 and b.wind(1700, 749)["note"] == 2
    assert b.strom(0)["grenze"] == 5 and b.strom(None)["note"] == 10
    assert len(b.RADON_GEMEINDEN) == 29 and b.radon(8336087)["note"] == 4 and b.radon(8116019)["note"] == 10


def test_preis_und_kosten():
    assert b.preis(300_000, 500, 600)["note"] == 10
    assert "50 % über" in b.preis(450_000, 500, 600)["text"]
    assert b.kosten({"flaeche": 500}) is None
    k = b.kosten({"flaeche": 500, "richtwert": 600})
    assert k["basis"] == "richtwert" and k["summe"] == 300_000 + 15_000 + 6_000 + 5_000
    k = b.kosten({"flaeche": 500, "richtwert": 600, "kaufpreis": 400_000, "makler": 3.57, "erschliessung": 100, "sonstiges": 0})
    assert k["summe"] == 400_000 + 20_000 + 8_000 + 14_280 + 50_000 and k["nach_richtwert"] == 300_000
