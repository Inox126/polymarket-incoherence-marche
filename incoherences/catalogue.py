"""
Catalogue : lit les marchés crypto et météo ouverts (API Gamma, sans clé) et
traduit chacun en une condition « telle grandeur tombe dans tel intervalle ».

Exemple : « BTC > 42 000 $ jeudi à midi » devient « le cours de clôture BTC
jeudi à midi est dans [42 000, +inf[ ». Deux marchés sont liés s'ils portent sur la
même grandeur, ou sur deux grandeurs dont l'une ne peut pas dépasser l'autre
(minimum du jour <= cours de midi <= maximum du jour <= maximum du mois).

Un marché que ces règles ne reconnaissent pas avec certitude est ignoré.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

GAMMA_API = "https://gamma-api.polymarket.com"
TAGS = ("crypto", "weather")
NY = ZoneInfo("America/New_York")
INF = math.inf
# Un marché « touche X avant telle date » encore ouvert n'a pas été touché dans le
# passé, sinon il serait déjà résolu. On ne se fie à cet argument qu'au-delà de
# ce délai, le temps que la résolution soit faite.
DELAI_RESOLUTION = timedelta(days=2)
ANCIEN = datetime.min.replace(tzinfo=timezone.utc)   # période commencée depuis longtemps


def _debut(d: datetime, maintenant: datetime) -> datetime:
    return ANCIEN if d <= maintenant - DELAI_RESOLUTION else d


@dataclass(frozen=True)
class Grandeur:
    """Quantité inconnue sur laquelle portent un ou plusieurs marchés."""
    genre: str              # cours, max, min, temp_max, temp_min, date, seuil, partition
    sujet: str              # source de résolution (et date, station...) qui l'identifie
    debut: Optional[datetime] = None    # fenêtre d'observation (max / min)
    fin: Optional[datetime] = None      # fin de fenêtre, ou instant du cours


@dataclass(frozen=True)
class Marche:
    id: str
    question: str
    evenement: str
    oui: str                # jeton YES
    non: str                # jeton NO
    grandeur: Grandeur
    bas: float              # YES gagne si bas <= grandeur < haut
    haut: float
    frais: float            # frais par part = frais * p * (1 - p)
    taille_min: float
    echeance: Optional[datetime]
    bid: Optional[float] = None     # cotes Gamma, sans quantité (mode --gamma)
    ask: Optional[float] = None


# ── Lecture des libellés ──────────────────────────────────────────────────────

MULT = {"": 1, "k": 1e3, "m": 1e6, "b": 1e9, "t": 1e12}
NOMBRE = r"\$?\s*(-?[\d,]*\.?\d+)\s*([kmbt]?)"
MOIS = ("january|february|march|april|may|june|july|august|september|october|"
        "november|december")
DATE = rf"(?:{MOIS})\s+\d{{1,2}}(?:,?\s+\d{{4}})?"


def nombre(txt: str) -> Optional[float]:
    m = re.fullmatch(NOMBRE, txt.strip(), re.I)
    return float(m.group(1).replace(",", "")) * MULT[m.group(2).lower()] if m else None


def tranche_prix(label: str) -> Optional[tuple[float, float]]:
    """'<36,000' ; '36,000-38,000' ; '>54,000'. Une valeur pile sur une borne va
    à la tranche du dessus (règle Polymarket), donc [bas, haut[."""
    s = label.strip()
    if s[:1] in "<>" and s:
        v = nombre(s[1:])
        return None if v is None else ((-INF, v) if s[0] == "<" else (v, INF))
    parts = re.split(r"\s*[-–]\s*", s)
    if len(parts) == 2:
        a, b = map(nombre, parts)
        if a is not None and b is not None and a < b:
            return a, b
    return None


def tranche_temperature(label: str) -> Optional[tuple[float, float, str]]:
    """Degrés entiers : '56°F to 57°F' -> [55,5 ; 57,5[ ; '13°C' -> [12,5 ; 13,5[."""
    s = label.replace("º", "°").replace("−", "-").strip()
    m = re.fullmatch(r"(-?\d+)°([FC]) or (below|higher)", s, re.I)
    if m:
        v = int(m.group(1))
        borne = (-INF, v + .5) if m.group(3).lower() == "below" else (v - .5, INF)
        return *borne, m.group(2).upper()
    m = re.fullmatch(r"(-?\d+)(?:°([FC]))?(?:\s*(?:to|–|-)\s*(-?\d+))?°([FC])", s, re.I)
    if m and (m.group(3) is not None or m.group(2) is None):
        a, b = int(m.group(1)), int(m.group(3) or m.group(1))
        if a <= b:
            return a - .5, b + .5, m.group(4).upper()
    return None


def _dt(x) -> Optional[datetime]:
    if not x:
        return None
    d = datetime.fromisoformat(x.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _minuit(d: datetime) -> datetime:
    """23:59 et 00:00 désignent la même fin de journée."""
    return d + timedelta(minutes=1) if d.minute == 59 else d


def _jl(x) -> list:
    return x if isinstance(x, list) else json.loads(x or "[]")


def _f(x) -> Optional[float]:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ── Traduction d'un événement ─────────────────────────────────────────────────

def _debut_fenetre(slug: str, fin: datetime, m: dict) -> Optional[datetime]:
    """Début de la période « touche X » d'après le type d'événement."""
    ny = fin.astimezone(NY)
    # un seuil déjà touché est souvent remis en vente : seule compte alors la suite
    if re.search(r"creation of this market", m.get("description") or "", re.I):
        return _dt(m.get("startDate"))
    if re.search(rf"-on-(?:{MOIS})-\d+", slug):
        return (ny - timedelta(days=1)).astimezone(timezone.utc)
    if re.search(rf"-(?:{MOIS})-\d+-(?:(?:{MOIS})-)?\d+(?:-\d{{4}})?$", slug):
        return (ny - timedelta(days=7)).astimezone(timezone.utc)
    if re.search(rf"-in-(?:{MOIS})", slug):
        return ((ny - timedelta(days=1)).replace(day=1)).astimezone(timezone.utc)
    return _dt(m.get("startDate"))


def _touche(genre: str, seuil: float) -> tuple[float, float]:
    return (seuil, INF) if genre == "max" else (-INF, seuil)


def _condition(ev: dict, m: dict, rang: int, maintenant: datetime):
    """(grandeur, bas, haut) du marché, ou None s'il n'est pas reconnu."""
    slug, label = ev["slug"], (m.get("groupItemTitle") or "").strip()
    q, desc = m.get("question") or "", m.get("description") or ""
    source = m.get("resolutionSource") or ""
    fin = _dt(m.get("endDate"))
    if fin is None or fin < maintenant - DELAI_RESOLUTION:
        return None     # échéance passée mais marché encore ouvert : litige probable
    binance = "binance.com" in source
    lien = re.search(r"https?://[^\s)\"”]+", desc)
    source = source or (lien.group(0).rstrip(".,") if lien else "")

    # Températures : une grandeur par station, jour et unité
    t = re.match(r"(highest|lowest)-temperature-in-", slug)
    if t:
        tr = tranche_temperature(label)
        if not tr or not source:
            return None
        genre = "temp_max" if t.group(1) == "highest" else "temp_min"
        lieu_jour = slug[t.end():]
        return Grandeur(genre, f"{source}/{lieu_jour} {tr[2]}", fin=fin), tr[0], tr[1]

    # Cours à un instant donné (bougie Binance qui se clôt à cette heure)
    if binance and '"Close" price' in desc and fin.minute == 0:
        g = Grandeur("cours", source, fin=fin)
        if "-price-on-" in slug and "higher range bracket" in desc:
            tr = tranche_prix(label)
            return (g, *tr) if tr else None
        if "-above-on-" in slug and "higher than the price specified" in desc:
            v = nombre(label)
            return (g, v, INF) if v is not None else None

    # « Touche X » : maximum ou minimum sur une période
    if label[:1] in ("↑", "↓") and label:
        genre, v = ("max" if label[0] == "↑" else "min"), nombre(label[1:])
        mot = "High" if genre == "max" else "Low"
        if v is None or not source or not re.search(r"1[- ]minute candle", desc) \
                or not re.search(rf"\b{mot}\b", desc):
            return None
        fin = _minuit(fin)
        debut = _debut_fenetre(slug, fin, m)
        if debut is None:
            return None
        debut = _debut(debut, maintenant)
        return (Grandeur(genre, source, debut, fin), *_touche(genre, v))

    # Échéances : « ... by <date> » au sein d'un même événement
    d = re.fullmatch(rf"(?:by )?({DATE})", label, re.I)
    if d and not ev.get("negRisk"):
        nu = lambda s: re.sub(r"[,\s]+", " ", s).lower()
        if not re.search(rf"\b(?:by|before) {re.escape(nu(d.group(1)))}\b", nu(q)):
            return None
        fin = _minuit(fin)
        fin_ny = (fin - timedelta(minutes=1)).astimezone(NY)
        jour = f"{fin_ny:%B} {fin_ny.day}".lower()
        if not nu(d.group(1)).startswith(jour) or (
                re.search(r"\d{4}", label) and str(fin_ny.year) not in label):
            return None
        k = re.search(r"\bhit \$([\d,.]+[kmb]?) by", q, re.I)
        if k and binance and "High" in desc:
            debut = _dt(ev.get("startDate"))
            if debut is None:
                return None
            debut = _debut(debut, maintenant)
            return (Grandeur("max", source, debut, fin), nombre(k.group(1)), INF)
        regle = re.sub(DATE, "#", desc, flags=re.I)   # mêmes règles, date mise à part
        return Grandeur("date", f"{slug} {hash_court(regle)}"), -INF, fin.timestamp()

    # Seuils chiffrés d'un même événement (« FDV above $300M »)
    if not ev.get("negRisk") and re.search(r"-above(?:-|$)", slug) and re.search(r"\babove\b", q):
        v = nombre(label)
        if v is None:
            return None
        regle = re.sub(NOMBRE, "#", desc, flags=re.I)
        return Grandeur("seuil", f"{slug} {hash_court(regle)}", fin=fin), v, INF

    # Autres événements à gagnant unique : on sait seulement qu'au plus un gagne
    if ev.get("negRisk") and "-price-on-" not in slug:
        return Grandeur("partition", slug), rang, rang + 1
    return None


def hash_court(txt: str) -> str:
    return hashlib.sha1(re.sub(r"\s+", " ", txt).strip().encode()).hexdigest()[:8]


def lire_evenement(ev: dict, maintenant: datetime) -> list[Marche]:
    out = []
    for rang, m in enumerate(ev.get("markets") or []):
        if m.get("closed") or not m.get("acceptingOrders") or not m.get("enableOrderBook"):
            continue
        jetons = _jl(m.get("clobTokenIds"))
        if [str(o).lower() for o in _jl(m.get("outcomes"))] != ["yes", "no"] or len(jetons) != 2:
            continue
        frais = _f((m.get("feeSchedule") or {}).get("rate"))
        if m.get("feesEnabled") is False:
            frais = 0.0
        exposant = (m.get("feeSchedule") or {}).get("exponent", 1)
        if frais is None or exposant != 1:      # barème inconnu : aucun calcul fiable
            continue
        c = _condition(ev, m, rang, maintenant)
        if c is None:
            continue
        out.append(Marche(
            id=str(m["id"]), question=m.get("question") or "", evenement=ev["slug"],
            oui=str(jetons[0]), non=str(jetons[1]), grandeur=c[0], bas=c[1], haut=c[2],
            frais=frais, taille_min=_f(m.get("orderMinSize")) or 5.0,
            echeance=_dt(m.get("endDate")), bid=_f(m.get("bestBid")), ask=_f(m.get("bestAsk"))))
    return out


def telecharger(client) -> list[dict]:
    """Tous les événements ouverts, sans les « Up or Down » de 5 à 15 minutes."""
    vus = {}
    for tag in TAGS:
        curseur = None
        while True:
            params = {"tag_slug": tag, "closed": "false", "limit": 100}
            if curseur:
                params["after_cursor"] = curseur
            r = client.get(f"{GAMMA_API}/events/keyset", params=params)
            r.raise_for_status()
            page = r.json()
            for ev in page["events"]:
                if "-updown-" not in ev["slug"]:
                    vus[ev["id"]] = ev
            curseur = page.get("next_cursor")
            if not curseur or not page["events"]:
                break
    return list(vus.values())


# ── Groupes de marchés liés ───────────────────────────────────────────────────

@dataclass(frozen=True)
class Groupe:
    """Marchés sur une grandeur x, ou sur deux grandeurs avec x <= y certain."""
    cle: str
    famille: str
    x: tuple[Marche, ...]
    y: tuple[Marche, ...] = ()

    @property
    def marches(self) -> tuple[Marche, ...]:
        return self.x + self.y


FAMILLES = {"cours": "seuils et tranches de cours", "max": "cours touché", "min": "cours touché",
            "temp_max": "tranches de température", "temp_min": "tranches de température",
            "date": "échéances", "seuil": "seuils", "partition": "gagnant unique"}


def _contient(a: Grandeur, b: Grandeur) -> bool:
    return a.debut <= b.debut and b.fin <= a.fin


def inferieure(a: Grandeur, b: Grandeur) -> Optional[str]:
    """Famille du lien si a <= b à coup sûr, sinon None."""
    if a.sujet != b.sujet:
        return None
    paire = (a.genre, b.genre)
    if paire == ("temp_min", "temp_max"):
        return "température min / max"
    if paire == ("cours", "max") and b.debut < a.fin <= b.fin:
        return "cours final / cours touché"
    if paire == ("min", "cours") and a.debut < b.fin <= a.fin:
        return "cours final / cours touché"
    if paire == ("max", "max") and a != b and _contient(b, a):
        return "cours touché, périodes emboîtées"
    if paire == ("min", "min") and a != b and _contient(a, b):
        return "cours touché, périodes emboîtées"
    return None


def grouper(marches: Iterable[Marche]) -> list[Groupe]:
    par_grandeur: dict[Grandeur, list[Marche]] = {}
    for m in marches:
        par_grandeur.setdefault(m.grandeur, []).append(m)
    nom = lambda g: " ".join(filter(None, [
        g.genre, g.sujet.rsplit("/", 1)[-1],
        f"{g.debut:%Y-%m-%dT%H}/" if g.debut and g.debut != ANCIEN else "", f"{g.fin:%Y-%m-%dT%H}" if g.fin else ""]))
    out = [Groupe(nom(g), FAMILLES[g.genre], tuple(ms))
           for g, ms in par_grandeur.items() if len(ms) > 1]
    par_sujet: dict[str, list[Grandeur]] = {}
    for g in par_grandeur:
        par_sujet.setdefault(g.sujet, []).append(g)
    for gs in par_sujet.values():
        for a in gs:
            for b in gs:
                fam = inferieure(a, b)
                if fam:
                    out.append(Groupe(f"{nom(a)} <= {nom(b)}", fam,
                                      tuple(par_grandeur[a]), tuple(par_grandeur[b])))
    return out
