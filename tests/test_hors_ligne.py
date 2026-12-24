"""Tests sans réseau : lecture des marchés, règles de logique, suivi des écarts."""

from datetime import datetime, timedelta, timezone

import pytest

from incoherences import bilan, catalogue as c, logique as l, releve

NOW = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
INF = c.INF


def marche(id, g, bas, haut, frais=0.0, taille_min=5):
    return c.Marche(id, id, "ev", id + "Y", id + "N", g, bas, haut, frais, taille_min, NOW)


def panier(ms, offres, marge=0.0):
    paniers = []
    for g in c.grouper(ms):
        p = l.meilleur_panier(g, l.paiements(g), offres, marge)
        if p:
            paniers.append(p)
    return max(paniers, key=lambda p: p.gain, default=None)


G = c.Grandeur("cours", "BTC", fin=NOW)


def test_seuils_exemple_du_projet():
    ms = [marche("90", G, 90e3, INF), marche("92", G, 92e3, INF)]
    p = panier(ms, {"90Y": [(.40, 100)], "92N": [(.57, 100)], "90N": [(.61, 100)], "92Y": [(.44, 100)]})
    assert {(j.marche.id, j.cote) for j in p.jambes} == {("90", "YES"), ("92", "NO")}
    assert p.gain == pytest.approx(3.0) and p.garanti == pytest.approx(100)


def test_ordre_normal_sans_ecart():
    ms = [marche("90", G, 90e3, INF), marche("92", G, 92e3, INF)]
    assert panier(ms, {"90Y": [(.45, 100)], "92N": [(.60, 100)],
                       "90N": [(.57, 100)], "92Y": [(.42, 100)]}) is None


def test_tranches_oui_et_trou():
    ms = [marche("a", G, -INF, 10), marche("b", G, 10, 20), marche("c", G, 20, INF)]
    of = {"aY": [(.30, 50)], "bY": [(.40, 80)], "cY": [(.25, 60)]}
    p = panier(ms, of)
    assert p.gain == pytest.approx(50 * .05)
    assert panier(ms[:2], of) is None       # la tranche manquante peut gagner


def test_tranches_toutes_en_non():
    ms = [marche(k, c.Grandeur("partition", "x"), i, i + 1) for i, k in enumerate("abc")]
    p = panier(ms, {"aN": [(.6, 10)], "bN": [(.6, 10)], "cN": [(.7, 10)]})
    assert p.garanti == pytest.approx(20) and p.gain == pytest.approx(1)


def test_frais_profondeur_et_taille_min():
    ms = [marche("90", G, 90e3, INF, .01), marche("92", G, 92e3, INF, .01)]
    p = panier(ms, {"90Y": [(.40, 30), (.42, 30), (.50, 999)], "92N": [(.57, 100)]})
    frais = 30 * .01 * (.4 * .6 + .42 * .58) + 60 * .01 * .57 * .43
    assert p.frais == pytest.approx(frais)
    assert p.gain == pytest.approx(60 - 30 * .82 - 60 * .57 - frais)
    assert panier(ms, {"90Y": [(.40, 4)], "92N": [(.57, 100)]}) is None


def test_periodes_emboitees_et_cours_final():
    jour = c.Grandeur("max", "BTC", NOW, NOW + timedelta(days=1))
    mois = c.Grandeur("max", "BTC", c.ANCIEN, NOW + timedelta(days=8))
    midi = c.Grandeur("cours", "BTC", fin=NOW + timedelta(hours=7))
    assert c.inferieure(jour, mois) and c.inferieure(midi, jour)
    assert not c.inferieure(mois, jour) and not c.inferieure(jour, midi)
    # le cours de minuit appartient à la journée qui finit, pas à celle qui commence
    assert not c.inferieure(c.Grandeur("cours", "BTC", fin=NOW), jour)
    assert c.inferieure(c.Grandeur("cours", "BTC", fin=jour.fin), jour)
    ms = [marche("j", jour, 50, INF), marche("m", mois, 50, INF)]
    assert panier(ms, {"mY": [(.30, 10)], "jN": [(.65, 10)]}).gain == pytest.approx(.5)
    assert panier(ms, {"jY": [(.30, 10)], "mN": [(.65, 10)]}) is None


def test_temperature_min_max():
    ms = [marche("hi", c.Grandeur("temp_max", "NYC"), -INF, 55.5),
          marche("lo", c.Grandeur("temp_min", "NYC"), 55.5, INF)]
    # max <= 55 et min >= 56 ne peuvent pas être vrais ensemble : les deux NO valent au moins 1 $
    assert panier(ms, {"hiN": [(.5, 10)], "loN": [(.45, 10)]}).gain == pytest.approx(.5)


@pytest.mark.parametrize("txt,att", [
    ("55°F or below", (-INF, 55.5, "F")), ("56°F to 57°F", (55.5, 57.5, "F")),
    ("-4°C", (-4.5, -3.5, "C")), ("74°F or higher", (73.5, INF, "F")), ("56-57°F", (55.5, 57.5, "F")),
    ("Other", None)])
def test_tranche_temperature(txt, att):
    assert c.tranche_temperature(txt) == att


def test_prix():
    assert c.tranche_prix("<36,000") == (-INF, 36e3)
    assert c.tranche_prix("36,000-38,000") == (36e3, 38e3)
    assert c.tranche_prix(">54,000") == (54e3, INF)
    assert c.nombre("$1.5B") == 1.5e9 and c.nombre("150k") == 150e3 and c.nombre("Other") is None


def brut(label, fin, q="", desc="", **k):
    return {"id": label, "groupItemTitle": label, "question": q, "description": desc, "endDate": fin,
            "acceptingOrders": True, "enableOrderBook": True, "outcomes": '["Yes", "No"]',
            "clobTokenIds": f'["{label}Y", "{label}N"]', "feeSchedule": {"rate": .01, "exponent": 1}, **k}


def test_echeances():
    d = 'Resolves "Yes" if X launches a token by {}, 11:59 PM ET.'
    ev = {"slug": "will-x-launch", "markets": [
        brut("June 30, 2027", "2027-07-01T03:59:00Z", "Will X launch by June 30, 2027?", d.format("June 30, 2027")),
        brut("December 31, 2027", "2028-01-01T04:59:00Z", "Will X launch by December 31, 2027?",
             d.format("December 31, 2027")),
        brut("December 31, 2028", "2029-01-01T04:59:00Z", "Will X launch by December 31, 2028?",
             "Autres règles"),
        brut("March 31, 2027", "2027-01-01T04:59:00Z", "Will X launch by March 31, 2027?", d.format("March 31, 2027"))]}
    ms = c.lire_evenement(ev, NOW)
    assert [m.id for m in ms] == ["June 30, 2027", "December 31, 2027", "December 31, 2028"]
    groupes = c.grouper(ms)         # règles différentes : le marché de 2028 reste à part
    assert len(groupes) == 1 and len(groupes[0].x) == 2
    # « avant juin » plus cher que « avant décembre »
    assert panier(ms, {"December 31, 2027Y": [(.2, 10)], "June 30, 2027N": [(.7, 10)]}).gain == pytest.approx(
        1 - .01 * 10 * (.16 + .21))


def test_touche_et_frais_inconnus():
    src = "https://www.binance.com/en/trade/BTC_USDT"
    d = 'any Binance 1-minute candle ... has a final "High" price equal to or greater'
    ev = {"slug": "what-price-will-bitcoin-hit-on-december-24-2026", "markets": [
        brut("↑ 55,000", "2026-12-25T05:00:00Z", desc=d, resolutionSource=src),
        brut("↑ 54,000", "2026-12-25T05:00:00Z", desc=d, resolutionSource=src, feeSchedule=None),
        brut("↑ 1", "2026-12-20T05:00:00Z", desc=d, resolutionSource=src)]}
    ms = c.lire_evenement(ev, NOW)
    assert len(ms) == 1 and (ms[0].bas, ms[0].haut) == (55e3, INF)
    assert ms[0].grandeur.debut == datetime(2026, 12, 24, 5, tzinfo=timezone.utc)


def test_seuil_remis_en_vente():
    """Remis en vente aujourd'hui, le marché du mois ignore ce qui a précédé."""
    src = "https://www.binance.com/en/trade/BTC_USDT"
    d = 'any Binance 1 minute candle {} has a final High price equal to or greater'
    def lire(clause, debut):
        ev = {"slug": "what-price-will-bitcoin-hit-in-december-2026", "markets": [
            brut("↑ 50,000", "2027-01-01T05:00:00Z", desc=d.format(clause), resolutionSource=src, startDate=debut)]}
        return c.lire_evenement(ev, NOW)[0].grandeur
    neuf = lire("from the creation of this market", "2026-12-24T06:00:00Z")
    mois = lire("during the month", "2026-12-24T06:00:00Z")
    assert neuf.debut == datetime(2026, 12, 24, 6, tzinfo=timezone.utc) and mois.debut == c.ANCIEN
    assert c.inferieure(neuf, mois) and not c.inferieure(mois, neuf)


def test_suivi_et_bilan(tmp_path, monkeypatch):
    monkeypatch.setattr(releve, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bilan, "DATA_DIR", tmp_path)
    ms = [marche("90", G, 90e3, INF), marche("92", G, 92e3, INF)]
    of = {"90Y": [(.40, 100)], "92N": [(.57, 100)]}
    monkeypatch.setattr(releve.catalogue, "telecharger", lambda client: [{}])
    monkeypatch.setattr(releve.catalogue, "lire_evenement", lambda ev, now: ms)
    monkeypatch.setattr(releve.carnets, "offres_rapides", lambda client, m: of)
    monkeypatch.setattr(releve.carnets, "offres_exactes", lambda client, m: of)
    releve.boucle(releve.Detecteur(None), minutes=0.002, pause=0.03, enregistrer=True)
    e = bilan.charger("ecarts")
    assert len(e) == 1 and e["gain"][0] == pytest.approx(3) and e["passages"][0] > 1
    txt = bilan.rapport()
    assert "| 31 jours ou moins | 1 | 3.00 $ |" in txt
