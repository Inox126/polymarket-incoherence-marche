"""
Cœur du détecteur : existe-t-il un panier d'achats qui rapporte plus qu'il ne
coûte, quel que soit le résultat ?

On découpe les résultats possibles en états (ex. BTC sous 42 000, entre 42 000 et
44 000, etc.). Dans chaque état, on sait quels YES et quels NO valent 1 $. Un
programme linéaire cherche alors les quantités à acheter, au vu des prix et
quantités réellement proposés à la vente, pour maximiser

    gain garanti = plus petit encaissement sur tous les états - coût - frais

Les trois règles classiques en sont des cas particuliers : seuils décroissants,
somme des tranches égale à 1 $, échéances croissantes.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import linprog

from .catalogue import Groupe, Marche

# Offre de vente : jeton -> [(prix, quantité), ...] du moins cher au plus cher
Offres = dict[str, list[tuple[float, float]]]
MARGE = 0.005           # on exige au moins 0,5 c de gain par dollar garanti


@dataclass
class Jambe:
    marche: Marche
    cote: str           # "YES" ou "NO"
    quantite: float
    cout: float         # hors frais
    prix_max: float     # prix du dernier niveau consommé

    @property
    def prix_moyen(self) -> float:
        return self.cout / self.quantite


@dataclass
class Panier:
    jambes: list[Jambe]
    garanti: float      # encaissement dans le pire des cas
    cout: float
    frais: float

    @property
    def gain(self) -> float:
        return self.garanti - self.cout - self.frais

    @property
    def rendement(self) -> float:
        return self.gain / (self.cout + self.frais)


def paiements(groupe: Groupe) -> np.ndarray:
    """Matrice états × (YES de chaque marché, puis NO de chaque marché)."""
    bornes = sorted({b for m in groupe.marches for b in (m.bas, m.haut) if np.isfinite(b)})
    # un point par intervalle entre deux bornes ; les bornes exactes sont négligées
    pts = np.arange(len(bornes) + 1)
    rang = {b: i + 1 for i, b in enumerate(bornes)}

    def dedans(ms):
        bas = np.array([rang.get(m.bas, 0) for m in ms])
        haut = np.array([rang.get(m.haut, len(pts)) for m in ms])
        return (pts[:, None] >= bas) & (pts[:, None] < haut)

    oui = dedans(groupe.x)
    if groupe.y:
        i, j = np.triu_indices(len(pts))        # états possibles : x <= y
        oui = np.hstack([oui[i], dedans(groupe.y)[j]])
    oui = np.unique(oui, axis=0)
    return np.hstack([oui, ~oui]).astype(float)


def cout_unitaire(groupe: Groupe, A: np.ndarray, offres: Offres, avec_frais=True) -> float:
    """Coût minimal, aux meilleurs prix, d'un panier garantissant 1 $."""
    n = len(groupe.marches)
    prix = np.full(2 * n, np.inf)
    for k, m in enumerate(groupe.marches):
        for c, jeton in ((k, m.oui), (n + k, m.non)):
            if offres.get(jeton):
                p = offres[jeton][0][0]
                prix[c] = p + (m.frais * p * (1 - p) if avec_frais else 0)
    ok = np.isfinite(prix)
    if not ok.any():
        return np.inf
    r = linprog(prix[ok], A_ub=-A[:, ok], b_ub=-np.ones(len(A)), method="highs")
    return float(r.fun) if r.success else np.inf


def meilleur_panier(groupe: Groupe, A: np.ndarray, offres: Offres,
                    marge: float = MARGE) -> Panier | None:
    """Panier au plus grand gain garanti, avec les quantités du carnet."""
    ms = groupe.marches
    n = len(ms)
    exclus: set[int] = set()
    while True:
        niveaux = [(c, m, p, q)
                   for k, m in enumerate(ms)
                   for c, jeton in ((k, m.oui), (n + k, m.non)) if c not in exclus
                   for p, q in offres.get(jeton, []) if 0 < p < 1 and q > 0]
        if not niveaux:
            return None
        col = np.array([c for c, *_ in niveaux])
        prix = np.array([p for _, _, p, _ in niveaux])
        frais = np.array([m.frais * p * (1 - p) for _, m, p, _ in niveaux])
        # variables : quantité à chaque niveau, puis encaissement garanti
        r = linprog(np.append(prix + frais, -(1 - marge)),
                    A_ub=np.hstack([-A[:, col], np.ones((len(A), 1))]), b_ub=np.zeros(len(A)),
                    bounds=[(0, q) for *_, q in niveaux] + [(0, None)], method="highs")
        if not r.success or -r.fun <= 1e-6:
            return None
        q = r.x[:-1]
        par_col = np.bincount(col, q, 2 * n)
        # une jambe sous la taille minimale d'ordre n'est pas achetable : on recommence sans elle
        petites = {c for c in range(2 * n) if 1e-6 < par_col[c] < ms[c % n].taille_min - 1e-6}
        if not petites:
            break
        exclus |= petites
    jambes = []
    for c in np.flatnonzero(par_col > 1e-6):
        ici = (col == c) & (q > 1e-9)
        jambes.append(Jambe(ms[c % n], "YES" if c < n else "NO", float(par_col[c]),
                            float(prix[ici] @ q[ici]), float(prix[ici].max())))
    garanti = float((A[:, col] @ q).min())
    return Panier(jambes, garanti, float(prix @ q), float(frais @ q))
