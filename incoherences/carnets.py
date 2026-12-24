"""Carnets d'ordres Polymarket (API CLOB, sans clé)."""

from __future__ import annotations

from typing import Iterable

from .catalogue import Marche
from .logique import Offres

CLOB_API = "https://clob.polymarket.com"
LOT = 500       # maximum de carnets par requête


def _niveaux(carnet: list[dict]) -> list[tuple[float, float]]:
    return sorted((float(n["price"]), float(n["size"])) for n in carnet or [])


def lire(client, jetons: Iterable[str]) -> dict[str, dict]:
    jetons, out = list(dict.fromkeys(jetons)), {}
    for i in range(0, len(jetons), LOT):
        r = client.post(f"{CLOB_API}/books", json=[{"token_id": j} for j in jetons[i:i + LOT]])
        r.raise_for_status()
        out.update((c["asset_id"], c) for c in r.json())
    return out


def offres_rapides(client, marches: Iterable[Marche]) -> Offres:
    """Un seul carnet par marché : acheter NO à 1 - p revient à prendre l'acheteur
    de YES à p. Sert au repérage ; `offres_exactes` confirme ensuite."""
    marches = list(marches)
    carnets = lire(client, (m.oui for m in marches))
    out: Offres = {}
    for m in marches:
        if m.oui in carnets:
            c = carnets[m.oui]
            out[m.oui] = _niveaux(c.get("asks"))
            out[m.non] = sorted((round(1 - p, 6), q) for p, q in _niveaux(c.get("bids")))
    return out


def offres_exactes(client, marches: Iterable[Marche]) -> Offres:
    """Vrais prix de vente YES et NO, lus dans une même requête."""
    carnets = lire(client, (j for m in marches for j in (m.oui, m.non)))
    return {j: _niveaux(c.get("asks")) for j, c in carnets.items()}


def offres_gamma(marches: Iterable[Marche], quantite: float = 100) -> Offres:
    """Repli sans carnet : meilleures cotes de Gamma, quantité supposée."""
    out: Offres = {}
    for m in marches:
        if m.ask and 0 < m.ask < 1:
            out[m.oui] = [(m.ask, quantite)]
        if m.bid and 0 < m.bid < 1:
            out[m.non] = [(round(1 - m.bid, 6), quantite)]
    return out
